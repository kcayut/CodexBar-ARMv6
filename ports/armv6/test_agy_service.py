import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import agy_service as service


OWNER = "a" * 64
OTHER = "b" * 64
FIRST = "1" * 32
SECOND = "2" * 32
URL = "https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id=test.apps.googleusercontent.com"
METRICS = [{"label": "5h", "value": "72%"}, {"label": "7d", "value": "--"}]


class Login:
    def __init__(self, url=URL):
        self.url = url
        self.closed = threading.Event()
        self.finished = threading.Event()

    def wait_url(self):
        return self.url

    def submit(self, code):
        if code != "test-code":
            raise ValueError("private error")
        self.finished.set()

    def wait(self):
        if not self.finished.wait(3) or self.closed.is_set():
            raise ValueError("private terminal data")

    def close(self):
        self.closed.set()
        self.finished.set()


class WorkerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.worker = service.Worker(self.home)
        self.addCleanup(lambda: self.worker.close())
        self.handles = []

        def start(_profile):
            handle = Login()
            self.handles.append(handle)
            return handle

        self.start = patch.object(service.agy_cli, "start_login", side_effect=start).start()
        self.read = patch.object(service.agy_cli, "read_limits", return_value=METRICS).start()
        self.addCleanup(patch.stopall)

    def request(self, op, **fields):
        return self.worker.request(op, **fields)

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            self.assertLess(time.monotonic(), deadline, "worker did not finish")
            time.sleep(0.005)

    def phase(self):
        return self.request("login_status", owner=OWNER)["phase"]

    def begin(self, generation=FIRST):
        self.assertEqual(self.request("begin", owner=OWNER, generation=generation), {"generation": generation})
        self.wait_for(lambda: self.phase() == "authorize")

    def accept(self, generation=FIRST):
        self.begin(generation)
        self.request("submit", owner=OWNER, generation=generation, code="test-code")
        self.wait_for(lambda: self.phase() == "done" and self.worker.running is None)

    def tick_now(self):
        self.worker.attempt = None
        return self.request("tick", generation=FIRST, interval=3)

    def test_authorization_owner_metrics_persistence_and_idempotent_revoke(self):
        self.begin()
        self.assertEqual(self.request("login_status", owner=OTHER), {"phase": "idle", "generation": None})
        self.assertEqual(self.request("login_status", owner=OWNER)["url"], URL)
        with self.assertRaises(ValueError):
            self.request("submit", owner=OTHER, generation=FIRST, code="test-code")
        with self.assertRaisesRegex(ValueError, service.REJECTED):
            self.request("submit", owner=OWNER, generation=FIRST, code="invalid")
        self.assertEqual(self.request("login_status", owner=OWNER), dict(phase="authorize", generation=FIRST, url=URL))
        self.request("cancel", owner=OTHER)
        self.assertEqual(self.request("snapshot"), service.empty_snapshot())
        self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
        self.wait_for(lambda: self.phase() == "done")
        with self.assertRaises(ValueError):
            self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
        snapshot = self.request("snapshot")
        self.assertEqual(snapshot, dict(generation=FIRST, status="ok", last_success=snapshot["last_success"], metrics=METRICS))
        self.assertEqual(self.worker.manifest.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("test-code", self.worker.manifest.read_text())
        self.assertNotIn(URL, self.worker.manifest.read_text())
        self.worker.close()
        scratch = self.home / ("profile-" + FIRST) / ".tmp"
        scratch.mkdir()
        (scratch / "interrupted").write_text("test")
        (self.home / ("profile-" + SECOND)).mkdir(mode=0o700)
        self.worker = service.Worker(self.home)
        self.assertEqual(self.phase(), "idle")
        self.assertEqual(self.request("snapshot"), snapshot)
        self.wait_for(lambda: not (self.home / ("profile-" + SECOND)).exists() and not scratch.exists())
        self.request("revoke", generation=SECOND)
        self.assertEqual(self.request("snapshot"), snapshot)
        for _ in range(2):
            self.request("revoke", generation=FIRST)
        self.assertEqual(self.request("snapshot"), service.empty_snapshot())
        self.wait_for(lambda: not list(self.home.glob("profile-*")))

    def test_failed_replacement_keeps_verified_account_and_periodic_error_marks_stale(self):
        self.accept()
        old = self.request("snapshot")
        self.read.side_effect = ValueError("private diagnostic")
        self.begin(SECOND)
        self.request("submit", owner=OWNER, generation=SECOND, code="test-code")
        self.wait_for(lambda: self.phase() == "quota_retry" and self.worker.running is None)
        self.assertEqual(self.request("snapshot"), old)
        self.assertEqual(self.request("login_status", owner=OWNER), dict(phase="quota_retry", generation=SECOND, reason="quota_unavailable"))
        self.assertTrue((self.home / ("profile-" + SECOND)).is_dir())
        with self.assertRaises(ValueError):
            self.request("retry_quota", owner=OTHER, generation=SECOND)
        with self.assertRaises(ValueError):
            self.request("retry_quota", owner=OWNER, generation=FIRST)
        self.tick_now()
        self.wait_for(lambda: self.request("snapshot")["status"] == "stale")
        self.assertEqual(self.request("snapshot"), dict(old, status="stale"))
        calls = self.read.call_count
        for _ in range(5):
            self.request("tick", generation=FIRST, interval=3)
        self.assertEqual(self.read.call_count, calls)
        self.read.side_effect = None
        self.request("retry_quota", owner=OWNER, generation=SECOND)
        self.wait_for(lambda: self.phase() == "done" and self.worker.running is None)
        self.assertEqual(self.start.call_count, 2)
        self.assertEqual(self.read.call_args.args[0], self.home / ("profile-" + SECOND))
        self.assertEqual(self.request("snapshot")["generation"], SECOND)
        self.assertFalse((self.home / ("profile-" + FIRST)).exists())

    def test_only_allowlisted_cli_diagnostics_leave_quota_retry(self):
        cli = service.agy_cli
        self.begin()
        errors = ((cli.providers.ProviderError(cli.TIMEOUT_ERROR), "quota_timeout"),
                  (cli.providers.ProviderError(cli.USAGE_COMMAND_ERROR), "quota_command_failed"),
                  (cli.providers.ProviderError(cli.USAGE_ERROR), "quota_unavailable"),
                  (cli.providers.ProviderError(cli.TIMEOUT_ERROR + " private upstream text"), "quota_unavailable"),
                  (OSError("private filesystem path"), "quota_unavailable"))
        for index, (error, reason) in enumerate(errors):
            with self.subTest(reason=reason):
                self.read.side_effect = error
                if index == 0:
                    self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
                else:
                    self.request("retry_quota", owner=OWNER, generation=FIRST)
                self.wait_for(lambda: self.phase() == "quota_retry" and self.worker.running is None)
                self.assertEqual(self.request("login_status", owner=OWNER),
                                 dict(generation=FIRST, phase="quota_retry", reason=reason))
                self.assertEqual(self.request("login_status", owner=OTHER), dict(generation=None, phase="idle"))
        self.assertEqual(self.start.call_count, 1)

    def test_retry_can_be_cancelled_and_expired_results_cannot_activate(self):
        entered, release = threading.Event(), threading.Event()

        def late(_profile, *, cancel):
            entered.set()
            release.wait(2)
            return METRICS

        with patch.object(service, "CANDIDATE_TTL", 0.3):
            self.read.side_effect = ValueError("private")
            self.begin()
            self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
            self.wait_for(lambda: self.phase() == "quota_retry")
            self.read.side_effect = late
            self.request("retry_quota", owner=OWNER, generation=FIRST)
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.phase(), "checking_quota")
            self.request("retry_quota", owner=OWNER, generation=FIRST)
            self.wait_for(lambda: self.phase() == "error")
            self.assertEqual(self.request("login_status", owner=OWNER)["reason"], "retry_expired")
            release.set()
            self.wait_for(lambda: self.worker.running is None)
            self.assertFalse((self.home / ("profile-" + FIRST)).exists())
            self.assertEqual(self.request("snapshot"), service.empty_snapshot())
            with self.assertRaises(ValueError):
                self.request("retry_quota", owner=OWNER, generation=FIRST)
            self.assertEqual(self.read.call_count, 2)
            self.assertEqual(self.start.call_count, 1)

    def test_idle_candidate_discarded_on_cancel_revoke_replace_restart_or_expiry(self):
        self.read.side_effect = ValueError("private")
        for action in ("cancel", "revoke", "replace", "restart", "expiry"):
            with self.subTest(action=action), patch.object(service, "CANDIDATE_TTL", 0.15 if action == "expiry" else 30):
                self.begin()
                self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
                self.wait_for(lambda: self.phase() == "quota_retry" and self.worker.running is None)
                profile = self.home / ("profile-" + FIRST)
                self.assertTrue(profile.is_dir())
                if action == "cancel":
                    self.request("cancel", owner=OWNER, generation=FIRST)
                elif action == "revoke":
                    self.request("revoke", generation=FIRST)
                elif action == "replace":
                    self.begin(SECOND)
                    self.assertFalse(profile.exists())
                    self.request("cancel", owner=OWNER, generation=SECOND)
                elif action == "restart":
                    self.worker.close()
                    self.worker = service.Worker(self.home)
                self.wait_for(lambda: not profile.exists())
                self.assertEqual(self.request("snapshot"), service.empty_snapshot())
                with self.assertRaises(ValueError):
                    self.request("retry_quota", owner=OWNER, generation=FIRST)

    def test_cli_terminal_reason_is_visible_before_close_and_never_leaks_raw_errors(self):
        cli = service.agy_cli
        cases = ((False, cli.TIMEOUT_ERROR, "code_timeout"),
                 (True, cli.TIMEOUT_ERROR, "login_timeout"),
                 (True, cli.LOGIN_EXCHANGE_ERROR, "exchange_failed"),
                 (True, cli.LOGIN_EXCHANGE_UNCONFIRMED, "exchange_unconfirmed"),
                 (True, cli.LOGIN_TLS_TIMEOUT, "exchange_tls_timeout"),
                 (True, cli.LOGIN_STORAGE_ERROR, "credential_store_failed"),
                 (True, cli.LOGIN_COMMAND_ERROR, "login_cli_failed"),
                 (True, cli.LOGIN_ERROR, "login_cli_failed"),
                 (True, "private upstream body", "login_cli_failed"))
        for index, (submitted, message, expected) in enumerate(cases, 1):
            with self.subTest(submitted=submitted, expected=expected):
                generation = f"{index:032x}"
                fail, closing, finish = threading.Event(), threading.Event(), threading.Event()
                login = Login()
                def failure():
                    fail.wait(2)
                    raise cli.providers.ProviderError(message)
                def close():
                    closing.set()
                    finish.wait(2)
                login.wait, login.close = failure, close
                self.start.side_effect = lambda _p: login
                self.begin(generation)
                if submitted:
                    self.request("submit", owner=OWNER, generation=generation, code="test-code")
                fail.set()
                try:
                    self.assertTrue(closing.wait(2))
                    self.assertEqual(self.request("login_status", owner=OWNER),
                                     dict(phase="error", generation=generation, reason=expected))
                    with self.assertRaises(ValueError):
                        self.request("submit", owner=OWNER, generation=generation, code="test-code")
                    path = self.home / "last-login-result.json"
                    self.assertEqual(json.loads(path.read_bytes()),
                                     dict(stage="verifying" if submitted else "authorize", reason=expected))
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                finally:
                    finish.set()
                self.wait_for(lambda: self.worker.running is None)
                self.assertFalse((self.home / ("profile-" + generation)).exists())
                self.assertFalse(self.read.called)

    def test_local_activation_write_error_retains_candidate_without_repeating_login(self):
        self.begin()
        with patch.object(self.worker, "_save", side_effect=OSError("private path")):
            self.request("submit", owner=OWNER, generation=FIRST, code="test-code")
            self.wait_for(lambda: self.phase() == "quota_retry")
            self.assertEqual(self.request("login_status", owner=OWNER)["reason"], "activation_store_failed")
            self.assertEqual(self.request("snapshot"), service.empty_snapshot())
            path = self.home / "last-login-result.json"
            self.assertEqual(json.loads(path.read_bytes()), dict(stage="checking_quota", reason="activation_store_failed"))
        self.request("retry_quota", owner=OWNER, generation=FIRST)
        self.wait_for(lambda: self.phase() == "done")
        self.assertEqual(self.start.call_count, 1)
        self.assertEqual(json.loads(path.read_bytes()), dict(stage="checking_quota", reason="ok"))

    def test_cancel_during_candidate_verification_drops_even_a_late_success(self):
        self.accept()
        entered, late = threading.Event(), threading.Event()

        def verify(profile, *, cancel):
            entered.set()
            if not cancel.wait(3):
                raise AssertionError("verification was not cancelled")
            late.set()
            return METRICS

        self.read.side_effect = verify
        self.begin(SECOND)
        self.request("submit", owner=OWNER, generation=SECOND, code="test-code")
        self.assertTrue(entered.wait(3))
        self.request("cancel", owner=OWNER, generation=SECOND)
        self.assertTrue(late.wait(3))
        self.wait_for(lambda: self.worker.running is None)
        self.assertEqual(self.phase(), "idle")
        self.assertEqual(self.request("snapshot")["generation"], FIRST)
        self.assertFalse((self.home / ("profile-" + SECOND)).exists())

    def test_tick_does_not_block_and_pending_login_waits_for_cancelled_reader(self):
        self.accept()
        reading, stopping, release = threading.Event(), threading.Event(), threading.Event()

        def slow_read(profile, *, cancel):
            reading.set()
            if cancel.wait(3):
                stopping.set()
            release.wait(3)
            return METRICS

        self.read.side_effect = slow_read
        self.tick_now()
        self.assertTrue(reading.wait(2))
        self.request("begin", owner=OWNER, generation=SECOND)
        self.assertTrue(stopping.wait(2))
        self.assertEqual(self.start.call_count, 1)
        self.assertEqual(self.phase(), "starting")
        self.request("revoke", generation=FIRST)
        release.set()
        self.wait_for(lambda: self.phase() == "authorize")
        self.assertEqual(self.request("snapshot"), service.empty_snapshot())
        self.request("revoke", generation=SECOND)
        self.assertTrue(self.handles[-1].closed.wait(2))
        self.wait_for(lambda: self.worker.running is None)
        self.assertEqual(self.phase(), "idle")
        self.assertFalse(list(self.home.glob("profile-*")))

    def test_cleanup_error_retries_without_losing_queued_login(self):
        failed = threading.Event()
        prune = self.worker._prune

        def transient():
            if not failed.is_set():
                failed.set()
                raise OSError("read-only mount")
            prune()

        with patch.object(self.worker, "_prune", side_effect=transient):
            self.request("revoke", generation=FIRST)
            self.assertTrue(failed.wait(2))
            self.accept(SECOND)
        self.assertEqual(self.request("snapshot")["generation"], SECOND)

    def test_invalid_url_metrics_or_control_fields_cannot_cross_socket_boundary(self):
        self.start.side_effect = lambda _p: Login("https://example.invalid/?private")
        self.request("begin", owner=OWNER, generation=FIRST)
        self.wait_for(lambda: self.phase() == "error")
        self.assertNotIn("url", self.request("login_status", owner=OWNER))
        self.assertFalse(self.read.called)
        self.start.side_effect = lambda _p: Login()
        self.read.return_value = [{"label": "5h", "value": "private diagnostic"}]
        self.begin(SECOND)
        self.request("submit", owner=OWNER, generation=SECOND, code="test-code")
        self.wait_for(lambda: self.phase() == "quota_retry")
        self.assertEqual(self.request("login_status", owner=OWNER), dict(phase="quota_retry", generation=SECOND, reason="quota_unavailable"))
        self.assertEqual(self.request("snapshot"), service.empty_snapshot())
        for args in ({"op": "revoke", "generation": "../etc"}, {"op": "begin", "owner": "", "generation": FIRST},
                     {"op": "tick", "interval": True, "generation": FIRST}, {"op": "snapshot", "extra": True}):
            with self.assertRaises(ValueError):
                self.worker.request(**args)


class SocketTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "systemd socket activation is Linux-specific")
    def test_socket_activation_in_private_pid_namespace(self):
        with tempfile.TemporaryDirectory() as temp:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                path = str(Path(temp) / "worker.sock")
                listener.bind(path)
                listener.listen(1)
                with patch.dict(service.os.environ, LISTEN_PID="2147483647", LISTEN_FDS="1"), \
                     patch.object(service.os, "umask"), patch.object(service, "SOCKET", path), \
                     patch.object(service, "STATE", temp), patch.object(service.socket, "socket", return_value=listener), \
                     patch.object(service, "serve") as serve:
                    service.main()
                    serve.assert_called_once()

    def test_protocol_rejects_incomplete_and_oversize_frames(self):
        for data in (b"{}", b"[]\n", b" " * service.MAX_FRAME + b"\n"):
            with self.assertRaises(ValueError):
                service.unpack(io.BytesIO(data))
        with self.assertRaises(ValueError):
            service.pack({"large": "x" * service.MAX_FRAME})
        with patch.object(service, "SOCKET", "/no-such-directory/quota-test.sock"), self.assertRaises(OSError):
            service.call("snapshot")

    def test_protocol_round_trip_and_public_error(self):
        class Stub:
            def request(self, op):
                if op == "snapshot":
                    return service.empty_snapshot()
                raise ValueError("private diagnostic")

        for op in ("snapshot", "bad"):
            server, client = socket.socketpair()
            listener = unittest.mock.Mock()
            listener.accept.side_effect = [(server, None), StopIteration()]

            def respond():
                try:
                    service.serve(listener, Stub())
                except StopIteration:
                    pass

            thread = threading.Thread(target=respond)
            thread.start()
            with client:
                client.sendall(service.pack({"op": op}))
                with client.makefile("rb") as stream:
                    response = service.unpack(stream)
            thread.join(2)
            self.assertFalse(thread.is_alive())
            expected = {"result": service.empty_snapshot()} if op == "snapshot" else {"error": "rejected"}
            self.assertEqual(response, expected)


if __name__ == "__main__":
    unittest.main()
