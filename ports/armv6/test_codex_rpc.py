"""Exercise stdio against a local stand-in. No login request leaves the machine."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

if __package__:
    from . import codex_rpc as rpc
else:
    import codex_rpc as rpc


FAKE = r'''
import json, os, pathlib, sys, time

def send(**message):
    print(json.dumps(message), flush=True)

def read(method):
    request = json.loads(sys.stdin.readline())
    assert request["method"] == method
    return request

home = pathlib.Path(os.environ["CODEX_HOME"])
assert home == pathlib.Path.home()
assert home.resolve() != pathlib.Path.cwd() and not list(pathlib.Path.cwd().iterdir())
assert home.stat().st_mode & 0o777 == 0o700
assert (home/"config.toml").read_text() == 'cli_auth_credentials_store = "file"\n'
assert (home/"config.toml").stat().st_mode & 0o777 == 0o600
assert not any(key in os.environ for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "CHATGPT_BASE_URL"))
if pathlib.Path(sys.argv[0]).name == "codex-app-server":
    assert sys.argv[1:] == ["--listen", "stdio://"]
else:
    assert sys.argv[1:] == ["-c", 'cli_auth_credentials_store="file"', "app-server", "--listen", "stdio://"]
init = read("initialize")
send(id=init["id"], result={"userAgent": "fixture"})
read("initialized")
request = json.loads(sys.stdin.readline())
method = request["method"]
scenario = home.name
if scenario == "oversize":
    print("x" * 300000, flush=True)
elif scenario == "bad-frame":
    print("this is a private diagnostic", flush=True)
elif scenario == "rpc-error":
    send(id=request["id"], error={"message": "this is a private diagnostic"})
elif scenario == "eof":
    pass
elif scenario == "stall":
    time.sleep(60)
elif scenario.startswith("quota-"):
    count = 0
    while True:
        count += 1
        assert request["id"] == count + 1
        method = request["method"]
        with (home / "requests").open("a") as log:
            print(method, file=log)
        if method == "account/read":
            assert request["params"] == {"refreshToken": True}
            if scenario == "quota-refresh-failed":
                send(id=request["id"], error={"message": "private refresh diagnostic"})
            else:
                identity = None if scenario == "quota-signed-out" else {"type": "chatgpt"}
                send(id=request["id"], result={"account": identity})
        else:
            assert method == "account/rateLimits/read" and "params" not in request
            status = {"quota-forbidden": 403, "quota-busy": 429, "quota-offline": 503}.get(scenario, 401)
            if scenario == "quota-network":
                error = {"message": "error sending request for url https://fixture.invalid/401"}
            elif scenario == "quota-expiry-code" and count == 1:
                error = {"code": -32603, "data": {"code": "access_token_expired"}}
            elif (count == 1 and scenario != "quota-valid") or scenario == "quota-always-401":
                error = {"code": -32603, "message": "failed to fetch codex rate limits: GET "
                         f"https://fixture.invalid/usage failed: {status}; content-type=json; "
                         "body=private diagnostic mentions 401 access_token_expired"}
            else:
                error = None
            if error:
                send(id=request["id"], error=error)
            else:
                send(id=request["id"], result={"rateLimits": {"primary": {"usedPercent": 36, "windowDurationMins": 300}}})
        line = sys.stdin.readline()
        if not line:
            break
        request = json.loads(line)
elif method == "account/login/start":
    assert request["params"] == {"type":"chatgptDeviceCode"}
    url = "https://auth.openai.com/codex/device"
    result = {"type":"chatgptDeviceCode", "userCode":"ABCD-1234", "verificationUrl":url, "loginId":"local-login"}
    if scenario == "bad-url":
        result["verificationUrl"] += "?redirect=evil"
    if scenario == "bad-code":
        result["userCode"] = "ABCD<private>"
    done = {"method":"account/login/completed", "params":{"success":scenario != "declined", "loginId":"local-login"}}
    send(method="irrelevant/notification", params={"new":True})
    send(method="account/login/completed", params={"success":False,"loginId":"other-login"})
    if scenario not in ("bad-url","bad-code","declined","cancel","wait-timeout"):
        (home / "native-login-marker").touch()
    if scenario == "early":
        send(**done)
    send(id=request["id"], result=result)
    if scenario in ("cancel", "wait-timeout"):
        time.sleep(60)
    if scenario != "early":
        send(**done)
elif method == "account/rateLimits/read":
    assert "params" not in request
    assert (home / "native-login-marker").exists()
    send(id=request["id"], result={"rateLimitsByLimitId":{"other":{},
         "codex":{"limitId":"codex","primary":{"usedPercent":9,"windowDurationMins":300},
                   "secondary":{"usedPercent":100,"windowDurationMins":10080}, "newField":"private sample"}},
         "rateLimits":{"limitId":"other"}})
else:
    raise ValueError("Unexpected RPC method")
'''


class CodexRPCTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        binary = self.root / "codex"
        binary.write_text(f"#!{sys.executable}\n" + FAKE)
        binary.chmod(0o700)
        self.addCleanup(patch.stopall)
        self.standalone = self.root / "codex-app-server"
        patch.object(rpc, "BUNDLED_SERVER", str(self.standalone)).start()
        patch.dict(os.environ, {"PATH":str(self.root)}).start()
        patch.dict(os.environ, {"OPENAI_API_KEY":"fixture", "OPENAI_BASE_URL":"untrusted.invalid",
                                "CODEX_HOME":str(self.root / "unrelated")}).start()

    def test_native_login_and_read(self):
        for scenario in ("normal", "early"):
            with self.subTest(scenario=scenario):
                profile = self.root / scenario
                login = rpc.start_login(profile)
                self.addCleanup(login.close)
                self.assertEqual((login.url, login.code), (rpc.DEVICE_URL, "ABCD-1234"))
                self.assertTrue(login.wait())
                self.assertTrue(login.wait())
                self.assertEqual(rpc.read_limits(profile), [{"label":"5h","value":"91%"}, {"label":"7d","value":"0%"}])
        self.assertFalse((self.root / "unrelated").exists())

    def test_declined_or_invalid_prompt(self):
        with self.assertRaisesRegex(rpc.ProviderError, rpc.LOGIN_ERROR):
            rpc.start_login(self.root / "declined").wait()
        for name in ("bad-code", "bad-url"):
            with self.subTest(name=name), self.assertRaisesRegex(rpc.ProviderError, rpc.LOGIN_ERROR):
                rpc.start_login(self.root / name)

    def test_failed_reads_never_expose_diagnostics(self):
        for name in ("oversize", "bad-frame", "rpc-error", "eof"):
            with self.subTest(name=name), self.assertRaises(rpc.ProviderError) as raised:
                rpc.read_limits(self.root / name)
            self.assertIn(str(raised.exception), (rpc.RPC_ERROR, rpc.QUOTA_ERROR))

    def test_quota_refresh_requests_and_retries(self):
        quota, refresh = "account/rateLimits/read", "account/read"
        for name, force, success, calls in (
                ("valid", False, True, [quota]),
                ("expired", False, True, [quota, refresh, quota]),
                ("expiry-code", False, True, [quota, refresh, quota]),
                ("always-401", False, False, [quota, refresh, quota]),
                ("refresh-failed", False, False, [quota, refresh]),
                ("signed-out", False, False, [quota, refresh]),
                ("valid", True, True, [refresh, quota]),
                ("always-401", True, False, [refresh, quota]),
                ("forbidden", False, False, [quota]),
                ("busy", False, False, [quota]),
                ("offline", False, False, [quota]),
                ("network", False, False, [quota])):
            with self.subTest(name=name, force=force):
                profile = self.root / str(force) / ("quota-" + name)
                if success:
                    self.assertEqual(rpc.read_limits(profile, refresh=force),
                                     [{"label": "5h", "value": "64%"}, {"label": "7d", "value": "--"}])
                else:
                    with self.assertRaises(rpc.ProviderError) as raised:
                        rpc.read_limits(profile, refresh=force)
                    self.assertEqual(str(raised.exception), rpc.QUOTA_ERROR)
                self.assertEqual((profile / "requests").read_text().splitlines(), calls)

    def test_recognizes_only_explicit_authentication_errors(self):
        for error in ({"message": "failed to fetch codex rate limits: access token has expired"},
                      {"code": 401}, {"data": {"httpStatus": 401}}):
            self.assertTrue(rpc._access_expired(error))
        for error in (None, [], {"data": {"statusCode": 403, "code": "token_expired"}},
                      {"message": "invalid_grant"}, {"message": "authentication required"},
                      {"message": "401 connections failed"}, {"data": {"code": ["access_token_expired"]}}):
            self.assertFalse(rpc._access_expired(error))

    def test_refresh_and_retry_share_the_initial_deadline(self):
        deadlines = []
        receive = rpc._Session.receive
        def observe(session, deadline):
            deadlines.append(deadline)
            return receive(session, deadline)
        with patch.object(rpc._Session, "receive", observe):
            rpc.read_limits(self.root / "quota-expired")
        self.assertEqual(len(deadlines), 4)  # initialize, failed read, refresh, final read
        self.assertEqual(len(set(deadlines)), 1)

    def test_bounded_timeout_and_cancellation(self):
        with patch.object(rpc, "REQUEST_TIMEOUT", .25), self.assertRaisesRegex(rpc.ProviderError, rpc.TIMEOUT_ERROR):
            rpc.read_limits(self.root / "stall")
        with patch.object(rpc, "LOGIN_TIMEOUT", .10), self.assertRaisesRegex(rpc.ProviderError, rpc.TIMEOUT_ERROR):
            rpc.start_login(self.root / "wait-timeout").wait()
        login = rpc.start_login(self.root / "cancel")
        result = []
        def wait():
            try:
                login.wait()
            except rpc.ProviderError:
                result.append("cancelled")
        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        login.close()
        thread.join(3)
        self.assertEqual(result, ["cancelled"])
        self.assertIsNotNone(login.session.proc.poll())

    def test_quota_bucket_identity_and_windows(self):
        window = {"windowDurationMins": 10080, "usedPercent": 21}
        self.assertEqual(rpc._quota({"rateLimits":{"primary":window}}),
                         [{"label":"5h","value":"--"}, {"label":"7d","value":"79%"}])
        for reply in ({"rateLimits":{"limitId":"other","primary":window}},
                      {"rateLimitsByLimitId":{"spark":{}}, "rateLimits":{"primary":window}},
                      {"rateLimits":{"primary":window,"secondary":window}},
                      {"rateLimits":{"primary":{**window,"usedPercent":True}}},
                      {"rateLimits":{"primary":{**window,"windowDurationMins":60}}}):
            with self.subTest(reply=reply), self.assertRaises(rpc.ProviderError):
                rpc._quota(reply)

    def test_missing_binary_and_profile_symlink(self):
        link = self.root / "linked"
        link.symlink_to(self.root)
        with self.assertRaises(rpc.ProviderError):
            rpc.start_login(link)
        with patch.object(rpc.shutil, "which", return_value=None):
            self.assertFalse(rpc.available())
            with self.assertRaises(rpc.ProviderError):
                rpc.read_limits(self.root / "missing")

    def test_prefers_standalone(self):
        self.standalone.symlink_to(self.root / "codex")
        self.assertEqual(rpc._command(), [str(self.standalone), "--listen", "stdio://"])
        profile = self.root / "standalone"
        self.assertTrue(rpc.start_login(profile).wait())
        self.assertEqual(rpc.read_limits(profile)[0]["value"], "91%")


if __name__ == "__main__":
    unittest.main()
