import hashlib
import http.client
import io
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch
from contextlib import redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

if __package__:
    from . import web
else:
    import web


class WebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_tls = tempfile.TemporaryDirectory()
        cls.tls = Path(cls.tmp_tls.name)
        config = cls.tls / "openssl.cnf"
        config.write_text("[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n[dn]\nCN=localhost\n"
                          "[v3]\nsubjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:TRUE\n")
        subprocess.run(["openssl", "req", "-new", "-newkey", "rsa:2048", "-nodes", "-x509",
                        "-days", "1", "-config", str(config), "-out", str(cls.tls / "tls.crt"),
                        "-keyout", str(cls.tls / "tls.key")], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp_tls.cleanup()

    def setUp(self):
        # Device-side tests must never open the production broker socket.
        offline_agy = patch.object(web.agy_service, "call", side_effect=FileNotFoundError)
        offline_agy.start()
        self.addCleanup(offline_agy.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        for name in ("tls.crt", "tls.key"):
            (self.home / name).symlink_to(self.tls / name)
        self.store = web.Store(self.home)
        self.server = web.WebServer(self.home, ("127.0.0.1", 0), lambda: self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = "https://127.0.0.1:" + str(self.server.server_port)
        self.context = ssl.create_default_context(cafile=str(self.tls / "tls.crt"))
        self.cookie = ""

    def request(self, path="/", form=None, method=None, **headers):
        # Password hashing shares a single ARMv6 core with the running display.
        c = http.client.HTTPSConnection("127.0.0.1", self.server.server_port, context=self.context, timeout=90)
        method = method or ("POST" if form is not None else "GET")
        args = {"Cookie": self.cookie}
        if form is not None:
            args.update({"Origin": self.origin, "Content-Type": "application/x-www-form-urlencoded"})
        args.update(headers)
        try:
            c.request(method, path, None if form is None else urlencode(form), args)
            response = c.getresponse()
            raw = response.read()
            body = raw if response.getheader("Content-Type") == "image/png" else raw.decode()
            return response.status, body, dict(response.getheaders())
        finally:
            c.close()

    def test_protocol_errors_are_private_and_keep_protection_headers(self):
        status, body, headers = self.request(method="OPTIONS")
        self.assertEqual(status, 501)
        self.assertEqual(body, "無法處理這個要求。")
        self.assertEqual(headers["Server"], "QuotaDesk")
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertEqual(self.request(method="HEAD")[1], "")

    def test_login_explains_certificate_verification_on_new_browsers(self):
        for lang, term in (("zh-Hant", "憑證變更"), ("en", "certificate change")):
            page = web.Screens({**web.device_settings.DEFAULTS, "language": lang}).auth_page()
            self.assertIn(term, page)
            self.assertIn("SHA-256", page)
            self.assertIn("SSH", page)

    def test_slow_authentication_keeps_workers_and_admin_actions_available(self):
        entered, release = threading.Event(), threading.Event()
        self.server.session = "current-session"
        self.server.expires = time.monotonic() + 60
        self.cookie = web.COOKIE + "=current-session"
        form = {"code": "fixture", "password": "fixture-new-password", "confirm": "fixture-new-password"}

        def slow_pair(*_):
            entered.set()
            return release.wait(15)

        with patch.object(web, "redeem", side_effect=slow_pair) as verify, ThreadPoolExecutor(max_workers=1) as executor:
            login = executor.submit(self.request, "/setup", form)
            try:
                self.assertTrue(entered.wait(10))
                for path, body in (("/login", {"password": "other"}), ("/setup", form), ("/setup", None)):
                    status, text, headers = self.request(path, body)
                    self.assertEqual(status, 429)
                    self.assertIn("正在驗證", text)
                    self.assertGreater(int(headers["Retry-After"]), 0)
                self.assertEqual(self.server.failures, [])
                settings = {"timezone": "UTC", "language": "en", "interval": "10"}
                self.assertEqual(self.request("/settings", settings)[0], 303)
                status, text, _ = self.request("/login", {"password": "other"})
                self.assertEqual(status, 429)
                self.assertIn("being verified", text)
                verify.assert_called_once()
            finally:
                release.set()
            status, _, headers = login.result(timeout=10)
        self.assertEqual(status, 303)
        self.assertNotEqual(headers["Set-Cookie"].split(";", 1)[0], self.cookie)
        self.assertEqual(self.request("/settings", settings)[0], 403)

    def test_only_current_version_of_public_stylesheet_is_cacheable(self):
        status, css, headers = self.request("/web.css")
        self.assertEqual(status, 200)
        self.assertEqual(css, Path(web.__file__).with_name("web.css").read_text(encoding="utf-8"))
        self.assertEqual(headers["Cache-Control"], "no-store")
        versioned = "/web.css?v=" + hashlib.sha256(css.encode()).hexdigest()
        status, actual, headers = self.request(versioned)
        self.assertEqual((status, actual), (200, css))
        self.assertEqual(headers["Content-Type"], "text/css; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "public, max-age=31536000, immutable")
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.request("/web.css?v=old")[2]["Cache-Control"], "no-store")
        self.assertEqual(self.request(versioned, Host="example.invalid")[2]["Cache-Control"], "no-store")

        (self.home / "admin-password.json").write_text("{}")
        for signed_in in (False, True):
            if signed_in:
                self.server.session = "fixture"
                self.server.expires = time.monotonic() + 60
                self.cookie = web.COOKIE + "=fixture"
            status, page, headers = self.request("/")
            self.assertEqual(status, 200)
            self.assertIn(f'<link rel="stylesheet" href="{versioned}">', page)
            self.assertEqual(headers["Cache-Control"], "no-store")

    def test_services_keep_runtime_diagnostics_out_of_the_journal_and_core_files(self):
        for name in ("web", "collect", "claude"):
            unit = Path(web.__file__).with_name(f"quota-desk-{name}.service").read_text().splitlines()
            with self.subTest(name=name):
                for key, value in (("LimitCORE", "0"), ("CoredumpFilter", "0x0"),
                                   ("StandardOutput", "null"), ("StandardError", "null")):
                    self.assertEqual([line for line in unit if line.startswith(key + "=")], [f"{key}={value}"])
                hidden = {path for line in unit if line.startswith("InaccessiblePaths=")
                          for path in line.partition("=")[2].split()}
                self.assertTrue({"-/dev/log", "-/run/systemd/journal"} <= hidden)
                self.assertTrue(any("SSLKEYLOGFILE" in line.partition("=")[2].split()
                                    for line in unit if line.startswith("UnsetEnvironment=")))

    def test_codex_browser_only_approves_and_pi_reads_and_refreshes(self):
        self.store.set_account("codex", "previous-access")
        start = "/codex/start"
        self.assertEqual(self.request(start, {})[0], 403)
        self.server.session = self.cookie = "test-session"
        self.cookie = web.COOKIE + "=" + self.cookie
        self.server.expires = time.monotonic() + 100
        self.assertEqual(self.request(start, {}, Origin="https://unexpected.invalid")[0], 403)
        self.assertEqual(self.request(start, {"usage": "100"})[0], 400)
        page = "/account/codex"
        limits = [{"label": "5h", "value": "80%"}, {"label": "7d", "value": "40%"}]
        completed = threading.Event()
        waiting = threading.Event()
        handle = Mock(url="https://auth.openai.com/codex/device", code="TEST-1234")
        def wait():
            waiting.set()
            if not completed.wait(5):
                raise ValueError
        handle.wait.side_effect = wait
        with patch("web.codex_rpc.available", return_value=True), \
                patch("web.codex_rpc.start_login", return_value=handle) as login, \
                patch("web.codex_rpc.read_limits", return_value=limits) as read:
            self.assertEqual(self.request(start, {})[2]["Location"], page)
            self.assertTrue(waiting.wait(5))
            self.assertEqual(self.request(start, {})[2]["Location"], page)
            login.assert_called_once()
            self.assertIn(handle.code, self.request(page)[1])
            self.assertNotIn(handle.code, self.request(page, Cookie="")[1])
            profile = login.call_args.args[0]
            self.assertEqual(profile.parent, self.home)
            self.assertEqual(profile.stat().st_mode & 0o777, 0o700)
            read.assert_not_called()
            completed.set()
            for _ in range(100):
                if "已連結 Codex" in self.request(page)[1]:
                    break
                time.sleep(0.02)
            else:
                self.fail("Codex login did not finish")
            read.assert_called_once_with(profile)
            self.assertEqual(self.store.list_accounts()[0]["metrics"], limits)
            web.Store(self.home).collect()
            self.assertEqual(read.call_count, 2)
            self.assertNotIn(handle.code, (self.home / "summary.json").read_text())
            self.store.set_enabled("codex", False)
            self.store.collect()
            self.assertEqual(read.call_count, 2)
            self.store.clean_abandoned_logins()
            self.assertTrue(profile.exists())
            self.store.remove_account("codex")
            self.assertFalse(profile.exists())

    def test_codex_cancel_during_verification_preserves_active_account(self):
        self.store.set_account("codex", "test-access")
        self.server.session = "session"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=session"
        reading, release = threading.Event(), threading.Event()
        def verify(_):
            reading.set()
            release.wait(5)
            return [{"label": "5h", "value": "25%"}]
        with patch("web.codex_rpc.available", return_value=True), \
                patch("web.codex_rpc.start_login", return_value=Mock(url="https://auth.openai.com/codex/device", code="TEST-1234")) as login, \
                patch("web.codex_rpc.read_limits", side_effect=verify):
            self.assertEqual(self.request("/codex/start", {})[0], 303)
            self.assertTrue(reading.wait(5))
            self.assertEqual(self.request("/codex/cancel", {})[0], 303)
            self.assertIn("正在清除取消的裝置登入", self.request("/account/codex")[1])
            release.set()
            profile = login.call_args.args[0]
            for _ in range(100):
                if not profile.exists():
                    break
                time.sleep(0.02)
            self.assertFalse(profile.exists())
            self.assertTrue(self.store.list_accounts()[0]["configured"])
            with self.store.connection() as db:
                self.assertEqual(db.execute("SELECT secret,codex_profile FROM accounts").fetchone()[:],
                                 ("test-access", None))

    def test_codex_revoke_retries_failed_temporary_profile_cleanup(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 60
        self.cookie = web.COOKIE + "=fixture"
        waiting, release = threading.Event(), threading.Event()
        def check(_profile):
            waiting.set()
            release.wait(5)
            raise ValueError("fixture")
        with patch("web.codex_rpc.available", return_value=True), \
                patch("web.codex_rpc.start_login", return_value=Mock(url="https://auth.openai.com/codex/device", code="FIXTURE")), \
                patch("web.codex_rpc.read_limits", side_effect=check), \
                patch.object(self.store, "discard_codex_profile", side_effect=PermissionError):
            self.assertEqual(self.request("/codex/start", {})[0], 303)
            self.assertTrue(waiting.wait(5))
            self.assertEqual(self.request("/codex/cancel", {})[0], 303)
            release.set()
            for _ in range(100):
                if self.server.codex_cleanup_errors:
                    break
                time.sleep(.02)
            self.assertTrue(self.server.codex_cleanup_errors)
            self.assertIn("暫存登入清除失敗，可重試", self.request("/account/codex")[1])
        profile = self.home / next(iter(self.server.codex_cleanup_errors))
        self.assertTrue(profile.is_dir())
        self.assertEqual(self.request("/revoke/codex", {})[0], 303)
        self.assertFalse(profile.exists())
        self.assertIn("Pi 未儲存憑證", self.request("/account/codex")[1])

    def test_legacy_password_migrates_once_after_a_successful_login(self):
        path = self.home / "admin-password.json"
        password = "管理密碼-fixture"
        salt = "a1" * 16
        legacy = {"salt": salt, "hash": hashlib.pbkdf2_hmac("sha256", password.encode(),
                                                          bytes.fromhex(salt), 600_000).hex()}
        web.write_private(path, legacy)
        self.assertEqual(self.request("/login", {"password": "wrong"})[0], 401)
        self.assertEqual(web.read_json(path), legacy)
        self.assertEqual(self.request("/login", {"password": password})[0], 303)
        updated = web.read_json(path)
        self.assertEqual(updated["kdf"], web.ADMIN_KDF)
        self.assertNotEqual(updated["salt"], salt)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(password, path.read_text())
        with patch("web.hashlib.pbkdf2_hmac", side_effect=AssertionError("legacy KDF called")):
            self.assertEqual(self.request("/login", {"password": "wrong"})[0], 401)
            self.assertEqual(self.request("/login", {"password": password})[0], 303)
            self.assertEqual(web.read_json(path), updated)
        for damaged in (dict(legacy, kdf="unknown"), dict(updated, salt="!"), dict(updated, hash=None)):
            web.write_private(path, damaged)
            self.assertEqual(self.request("/login", {"password": password})[0], 401)

    def test_failed_migration_preserves_the_working_password(self):
        path = self.home / "admin-password.json"
        password = "a-temporary-fixture"
        salt = "bb" * 16
        legacy = {"salt": salt, "hash": hashlib.pbkdf2_hmac("sha256", password.encode(),
                                                          bytes.fromhex(salt), 600_000).hex()}
        web.write_private(path, legacy)
        with patch("web.write_private", side_effect=OSError("disk full")):
            self.assertTrue(web.verify_admin_password(self.home, password))
        self.assertEqual(web.read_json(path), legacy)
        self.assertTrue(web.verify_admin_password(self.home, password))
        self.assertEqual(web.read_json(path)["kdf"], web.ADMIN_KDF)

    def test_setup_and_lifecycle(self):
        previous = web.read_json(self.home / "pair-display.json")["code"]
        code = web.issue_setup_code(self.home)
        self.assertFalse((self.home / "pair-display.json").exists())
        self.assertNotIn(code, (self.home / "setup-code.json").read_text())
        self.assertEqual((self.home / "setup-code.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.request()[2]["Location"], "/setup")
        self.assertIn("一次性設定碼", self.request("/setup")[1])
        self.assertFalse((self.home / "pair-display.json").exists())
        form = {"code": code, "password": "test-password-01", "confirm": "test-password-01"}
        self.assertEqual(self.request("/setup", {**form, "code": previous})[0], 401)
        self.assertEqual(self.request("/setup", form, Origin="null")[0], 403)
        status, _, headers = self.request("/setup", form)
        self.assertEqual(status, 303)
        self.assertFalse((self.home / "setup-code.json").exists())
        self.assertEqual((self.home / "admin-password.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn(form["password"], (self.home / "admin-password.json").read_text())
        self.assertEqual(self.request("/setup", form)[0], 401)
        with self.assertRaises(ValueError):
            web.issue_setup_code(self.home)
        self.assertIn("Secure; HttpOnly; SameSite=Strict", headers["Set-Cookie"])
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertIn("訂閱管理", self.request()[1])
        self.assertEqual(self.request("/choose?provider=deepseek")[2]["Location"], "/account/deepseek")
        self.assertIn('type="password"', self.request("/account/deepseek")[1])
        self.assertEqual(self.request("/account/deepseek", {"secret": "bad space"})[0], 400)
        with redirect_stderr(io.StringIO()) as logs:
            sample = "fake-web-test-credential"
            self.assertEqual(self.request("/account/deepseek", {"secret": sample})[0], 303)
            self.assertNotIn(sample, self.request()[1] + self.request("/account/deepseek")[1])
        self.assertNotIn(sample, logs.getvalue())
        self.assertEqual(self.request("/disable/deepseek", {})[0], 303)
        self.assertFalse(self.store.list_accounts()[0]["enabled"])
        self.assertEqual(self.request("/enable/deepseek", {}, Origin="https://untrusted.invalid")[0], 403)
        self.assertFalse(self.store.list_accounts()[0]["enabled"])
        self.assertEqual(self.request("/enable/deepseek", {})[0], 303)
        self.assertTrue(self.store.list_accounts()[0]["enabled"])
        self.assertEqual(self.request("/remove/deepseek", {})[0], 303)
        self.assertEqual(self.store.list_accounts(), [])
        self.assertEqual(self.request("/logout", {})[0], 303)
        self.assertEqual(self.request("/account/deepseek", {"secret": sample})[0], 403)
        self.assertIn("管理員登入", self.request()[1])
        self.assertEqual(self.request("/login", {"password": form["password"]})[0], 303)

    def test_physical_pairing(self):
        panel = self.home / "pair-display.json"
        challenge = self.home / "setup-code.json"
        initial = web.read_json(panel)
        self.assertEqual(initial.keys(), {"code", "expires"})
        self.assertRegex(initial["code"], r"^[0-9]{8}$")
        self.assertEqual(panel.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(initial["code"], self.request("/setup")[1])
        self.assertEqual(initial, web.read_json(panel))
        old_hash = web.read_json(challenge)
        web.write_private(challenge, {**old_hash, "expires": int(time.time()) - 1})
        form = {"code": initial["code"], "password": "test-password-03", "confirm": "test-password-03"}
        self.assertEqual(self.request("/setup", form)[0], 401)
        with patch.object(web.secrets, "randbelow", return_value=4258):
            self.assertEqual(self.request("/setup")[0], 200)
        self.assertEqual(web.read_json(panel)["code"], "00004258")
        self.assertNotIn("00004258", self.request("/setup")[1])
        self.assertEqual(self.request("/setup", {**form, "code": "0000 4258"})[0], 303)
        self.assertFalse(challenge.exists())
        self.assertFalse(panel.exists())
        self.assertEqual(self.request("/setup")[0], 303)
        web.issue_setup_code(self.home, display=True)
        self.assertFalse(panel.exists())

    def test_setup_code_expiry_host_and_rate_limit(self):
        self.assertEqual(self.request(Host="untrusted.invalid")[0], 403)
        code = web.issue_setup_code(self.home)
        web.write_private(self.home / "setup-code.json", {"hash": hashlib.sha256(code.encode()).hexdigest(),
                                                         "expires": int(time.time()) - 1})
        form = {"code": code, "password": "testing-pass-02", "confirm": "testing-pass-02"}
        for _ in range(5):
            self.assertEqual(self.request("/setup", form)[0], 401)
        status, _, headers = self.request("/setup", form)
        self.assertEqual(status, 429)
        self.assertEqual(headers["Retry-After"], "60")
        self.assertFalse((self.home / "admin-password.json").exists())
        self.assertEqual(len(web.fingerprint(self.tls / "tls.crt").split(":")), 32)

    def test_device_preferences_and_localized_navigation(self):
        form = {"timezone": "America/Los_Angeles", "language": "en", "interval": "30"}
        self.assertEqual(self.request("/settings", form)[0], 403)
        self.assertEqual(self.request("/settings")[2]["Location"], "/setup")
        password = "only-for-this-test"
        code = web.issue_setup_code(self.home)
        result, _, headers = self.request("/setup", {"code": code, "password": password, "confirm": password})
        self.assertEqual(result, 303)
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertIn('href="/settings" aria-current="page">本機設定', self.request("/settings")[1])
        self.assertEqual(self.request("/settings", form, Origin="null")[0], 403)
        self.assertEqual(self.request("/settings", {**form, "timezone": "../wrong"})[0], 400)
        self.assertEqual(web.device_settings.load(self.home)["language"], "zh-Hant")
        status, _, headers = self.request("/settings", form)
        self.assertEqual(status, 303)
        view = self.request(headers["Location"])[1]
        self.assertIn('lang="en"', view)
        self.assertIn('role="status">Device settings saved.', view)
        self.assertIn('value="30" selected', view)
        self.assertIn('value="America/Los_Angeles"', view)
        self.assertIn('every 30 minutes', self.request()[1])
        for provider, info in web.PROVIDERS.items():
            status, body, _ = self.request("/account/" + provider)
            self.assertEqual(status, 200)
            self.assertIn('aria-label="Setup steps"', body)
            self.assertIn("Official resources", body)
            self.assertNotIn(info["hint"], body)
        self.assertIn("single-line credential", self.request("/account/deepseek", {"secret": "bad value"})[1])
        self.assertIn("Choose a valid", self.request("/settings", {**form, "interval": "7"})[1])
        self.request("/logout", {})
        self.assertIn("Administrator sign-in", self.request("/settings")[1])
        self.assertIn("credentials are incorrect", self.request("/login", {"password": "bad"})[1])
        self.cookie = self.request("/login", {"password": password})[2]["Set-Cookie"].split(";", 1)[0]
        self.assertIn('value="30" selected', self.request("/settings")[1])

    def test_local_time_and_configured_staleness(self):
        timestamp = int(datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc).timestamp())
        view = web.Screens({"language": "en", "timezone": "America/Los_Angeles", "interval": 30})
        row = {"provider": "codex", "configured": True, "enabled": True, "status": "ok",
               "last_success": timestamp, "error": "Google 未回報已授權的配額專案", "metrics": []}
        with patch.object(web.time, "time", return_value=timestamp + 1200):
            text = view.account_row(row)
            self.assertIn("Up to date", text)
            self.assertIn("2026/07/01 05:00 PDT", text)
            self.assertIn("authorized quota project", text)
        with patch.object(web.time, "time", return_value=timestamp + web.device_settings.stale_after(30)):
            self.assertIn("Stale", view.account_row(row))

    def test_one_minute_and_panel_refresh_note(self):
        settings = {"language": "en", "timezone": "UTC", "interval": 1}
        english = web.Screens(settings)
        self.assertIn("every 1 minute.", english.dashboard([]))
        self.assertIn('value="1" selected>1 minute</option>', english.settings_page())
        english_note = english.settings_page()
        self.assertIn("partial refreshes when the displayed content changes", english_note)
        self.assertIn("at startup and periodically to clear ghosting", english_note)
        self.assertIn("Other monochrome versions use full refreshes", english_note)
        chinese = web.Screens({**settings, "language": "zh-Hant"})
        chinese_note = chinese.settings_page()
        self.assertIn("黑白 V4 在畫面內容變動時局部刷新", chinese_note)
        self.assertIn("定期全刷以清除殘影", chinese_note)
        self.assertIn("其他黑白版本採用全刷", chinese_note)

    def test_single_catalog_and_readonly_details(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 60
        self.cookie = web.COOKIE + "=fixture"
        self.store.set_account("codex", "fixture-only")
        with patch.dict(web.UPSTREAM_CATALOG, {"future": "<Future AI>"}, clear=True):
            for language in ("zh-Hant", "en"):
                web.device_settings.save(self.home, "UTC", language, 5)
                _, content, _ = self.request()
                self.assertEqual(content.count('<ul class="provider-list"'), 1)
                for provider in (*web.PROVIDERS, "future"):
                    self.assertEqual(content.count(f'href="/account/{provider}"'), 1)
                    status, detail, _ = self.request("/account/" + provider)
                    self.assertEqual(status, 200)
                    heading = "Pi 目前儲存的帳號狀態" if provider == "antigravity" else "憑證存取狀態"
                    self.assertIn(web.ENGLISH[heading] if language == "en" else heading, detail)
                    self.assertIn("Revoke access on this Pi" if language == "en" else "撤銷此 Pi 的存取權", detail)
                self.assertNotIn("Add a service" if language == "en" else "新增服務", content)
                self.assertIn("&lt;Future AI&gt;", content)
                self.assertNotIn('name="secret"', content)
                self.assertIn("disabled", self.request("/account/future")[1])
            self.assertEqual(self.request("/account/unknown")[0], 404)
            self.assertEqual(self.request("/account/future", {"secret": "fixture-only"})[0], 400)
            self.assertEqual(self.request("/revoke/future", {})[0], 400)

    def test_catalog_search_priority_aliases_and_html_escaping(self):
        self.server.session = "search-fixture"
        self.server.expires = time.monotonic() + 180
        self.cookie = web.COOKIE + "=search-fixture"
        self.store.set_account("openrouter", "fixture-test-key")
        body = self.request("/")[1]
        self.assertLess(body.index('href="/account/openrouter"'), body.index('href="/account/codex"'))
        self.assertLess(body.index('href="/account/claude"'), body.index('href="/account/abacus"'))
        for word, found in (("dEePsEeK", "deepseek"), ("深度求索", "deepseek"), ("ＧｉｔＨｕｂ", "copilot"),
                            ("google 反重力", "antigravity")):
            status, result, _ = self.request("/?" + urlencode({"q": word}))
            self.assertEqual(status, 200)
            self.assertIn(f'href="/account/{found}"', result)
            self.assertNotIn('href="/account/openrouter"', result)
        body = self.request("/?" + urlencode({"q": '<bad>"'}))[1]
        self.assertIn("沒有符合的服務商", body)
        self.assertNotIn('<bad>', body)
        self.assertIn("&lt;bad&gt;&quot;", body)
        self.assertEqual(self.request("/?q=claude&q=cursor")[0], 400)

    def test_display_draft_preview_and_persistent_order(self):
        draft = {"row1": "deepseek", "row2": "", "row3": "codex"}
        query = "?" + urlencode(draft)
        image_path = "/display/preview.png" + query
        self.assertEqual(self.request(image_path)[0], 403)
        self.assertEqual(self.request("/display", draft)[0], 403)
        self.server.session = "display-fixture"
        self.server.expires = time.monotonic() + 180
        self.cookie = web.COOKIE + "=display-fixture"
        original = web.device_settings.load(self.home)
        first = self.request("/display")[1]
        self.assertIn('href="/settings/display" aria-current="page"', first)
        self.assertIn("先到訂閱管理連結帳號", first)
        self.assertNotIn('value="openrouter"', first)
        self.assertEqual(self.request("/display", {"row1":"openrouter"})[0], 400)
        self.store.set_account("openrouter", "fixture-no-network")
        self.assertIn('value="openrouter"', self.request("/display")[1])
        self.assertEqual(self.request("/display?row1=openrouter")[0], 200)
        self.store.set_enabled("openrouter", False)
        self.assertEqual(self.request("/display?row1=openrouter")[0], 400)
        self.assertIn("預覽尚未儲存的排列", self.request("/display" + query)[1])
        status, png, headers = self.request(image_path)
        self.assertEqual((status, headers["Content-Type"], headers["Cache-Control"]), (200, "image/png", "no-store"))
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual((int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")), (250, 122))
        for invalid in ({"row1": "unknown"}, {"row1": "codex", "row2": "codex"}, {"row1": ""}, {"row4": "claude"}):
            self.assertEqual(self.request("/display", invalid)[0], 400)
        with patch.object(self.store, "list_accounts", side_effect=AssertionError("must not open accounts")):
            status, error, headers = self.request(image_path + "&row1=x")
        self.assertEqual((status, error, headers["Content-Type"], headers["Cache-Control"]),
                         (400, web.DISPLAY_ERROR, "text/plain; charset=utf-8", "no-store"))
        self.assertEqual(self.request("/display", draft, Origin="null")[0], 403)
        self.assertEqual(web.device_settings.load(self.home), original)
        self.assertEqual(self.request("/display", draft)[2]["Location"], "/display?saved=1")
        prefs = web.device_settings.load(self.home)
        self.assertEqual(prefs.pop("panel_rows"), ["deepseek", "codex"])
        self.assertEqual(prefs, original)
        self.assertIn("已儲存電子紙顯示設定", self.request("/display?saved=1")[1])

    def test_display_multiple_providers_edit_preview_pages_then_save(self):
        path = "/settings/display"
        image_path = path + "/preview.png"
        self.assertEqual(self.request(image_path)[0], 403)
        self.assertEqual(self.request(path, {"rows": "codex"})[0], 403)
        self.server.session = "panel-test"
        self.server.expires = time.monotonic() + 180
        self.cookie = web.COOKIE + "=panel-test"
        self.store.set_account("openrouter", "fixture-no-network")
        self.store.set_account("mistral", "fixture-no-network")
        original = web.device_settings.load(self.home)
        views = self.request("/settings")[1]
        self.assertIn(f'href="{path}">電子紙顯示', views)
        self.assertNotIn('href="/display"', views)
        rows = "codex,antigravity,deepseek"
        draft = rows + ",openrouter,mistral"
        added = self.request(path + "?" + urlencode({"rows": rows, "add": ["openrouter", "mistral"]}, doseq=True))
        self.assertEqual(added[0], 200)
        self.assertIn("已選 5 家供應商，共 2 頁", added[1])
        self.assertIn("第 2 頁，共 2 頁", added[1])
        self.assertIn(f'name="rows" value="{draft}"', added[1])
        moved = self.request(path + "?" + urlencode({"rows": draft, "page": 2, "edit": "up:openrouter"}))
        reordered = "codex,antigravity,openrouter,deepseek,mistral"
        self.assertIn(f'name="rows" value="{reordered}"', moved[1])
        self.assertIn("第 1 頁，共 2 頁", moved[1])
        second = "?" + urlencode({"rows": reordered, "page": 2})
        page = self.request(path + second)[1]
        self.assertIn('>上一頁</a>', page)
        self.assertNotIn('>下一頁</a>', page)
        self.assertIn("預覽尚未儲存的排列", page)
        self.assertIn(f'name="rows" value="{reordered}"', page)
        if __package__:
            from . import display
        else:
            import display
        with patch.object(display, "preview_png", return_value=b"fixture") as render:
            self.assertEqual(self.request(image_path + second)[0], 200)
            render.assert_called_once_with(self.home, rows=reordered.split(","), page=1)
        removed = self.request(path + "?" + urlencode({"rows": reordered, "page": 2, "edit": "remove:deepseek"}))
        self.assertIn('name="rows" value="codex,antigravity,openrouter,mistral"', removed[1])
        for query in ("rows=codex&edit=remove:codex", "rows=codex&edit=up:codex", "rows=codex&page=0",
                      "rows=codex&page=2", "rows=codex&add=codex", "rows=codex&add=deepseek,openrouter",
                      "rows=codex&add=unknown", "rows=codex&edit=unknown", "rows=codex&rows=deepseek",
                      "rows=codex&add=deepseek&edit=remove:codex", "rows=codex" + "x" * 4096):
            with self.subTest(query=query[:55]):
                self.assertEqual(self.request(path + "?" + query)[0], 400)
        self.assertEqual(self.request(image_path + "?rows=codex&edit=remove:codex")[0], 400)
        form = {"rows": reordered}
        self.assertEqual(self.request(path, form, Origin="null")[0], 403)
        self.assertEqual(web.device_settings.load(self.home), original)
        self.assertEqual(self.request(path, form)[2]["Location"], path + "?saved=1")
        self.assertEqual(web.device_settings.load(self.home)["panel_rows"], reordered.split(","))
        self.assertIn("目前儲存的排列", self.request(path + "?page=2")[1])

    def test_key_with_scope_and_copilot_cancellation(self):
        self.server.session = "provider-fixture"
        self.server.expires = time.monotonic() + 180
        self.cookie = web.COOKIE + "=provider-fixture"
        route = "/account/xai"
        status, page, _ = self.request(route)
        self.assertEqual(status, 200)
        self.assertIn('name="scope"', page)
        secret = "private-test-only"
        self.assertEqual(self.request(route, {"secret": secret})[0], 400)
        self.assertEqual(self.request(route, {"secret": secret, "scope": "x" * 257})[0], 400)
        with patch.object(self.store, "set_account") as setter:
            self.assertEqual(self.request(route, {"secret": secret, "scope": "test-team-id"})[0], 303)
            setter.assert_called_once_with("xai", secret, scope="test-team-id")
        self.assertNotIn(secret, self.request(route)[1])
        self.assertIn('href="/copilot/link"', self.request("/account/copilot")[1])
        self.server.copilot_flow = {"test": True}
        self.assertEqual(self.request("/logout", {})[0], 303)
        self.assertIsNone(self.server.copilot_flow)
        self.assertEqual(self.request("/copilot/check", {"attempt": "test"})[0], 403)

    def test_scoped_credential_and_resource_id_maximums(self):
        self.server.session = "scope-fixture"
        self.server.expires = time.monotonic() + 180
        self.cookie = web.COOKIE + "=scope-fixture"
        for provider, maximum, kind in (("futureagi", 16384, "password"), ("azureopenai", 269, "text")):
            route = "/account/" + provider
            scope = ("sealed-fixture-" * (maximum // 15 + 2))[:maximum]
            self.assertEqual(len(scope), maximum)
            with self.subTest(provider=provider), patch.object(self.store, "set_account") as setter:
                status, page, _ = self.request(route)
                self.assertEqual(status, 200)
                self.assertIn(f'type="{kind}" name="scope" required maxlength="{maximum}"', page)
                self.assertEqual(self.request(route, {"secret": "fixture", "scope": scope+"x"})[0], 400)
                setter.assert_not_called()
                self.assertEqual(self.request(route, {"secret": "fixture", "scope": scope})[0], 303)
                setter.assert_called_once_with(provider, "fixture", scope=scope)
                self.assertNotIn(scope, self.request(route)[1])

    def test_revoke_is_local_authenticated_and_cancels_pending_flows(self):
        self.store.set_account("openrouter", "router-secret-fixture")
        self.store.set_account("deepseek", "ds-secret-fixture")
        route = "/revoke/openrouter"
        self.assertEqual(self.request(route, {})[0], 403)
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 60
        self.cookie = web.COOKIE + "=fixture"
        self.assertEqual(self.request(route)[0], 404)
        self.assertEqual(self.request(route, {}, Origin="null")[0], 403)
        self.assertEqual(self.request(route, {"other": "ignored"})[0], 400)
        self.assertEqual(self.request("/openrouter/start", {})[0], 303)
        self.assertEqual(self.request(route, {})[0], 303)
        self.assertIsNone(self.server.openrouter_flow)
        page = self.request("/account/openrouter")[1]
        self.assertIn("Pi 未儲存憑證", page)
        self.assertNotIn("router-secret-fixture", page)
        self.assertNotIn('action="/revoke/openrouter"', page)
        self.assertTrue(self.store.credential_status("deepseek")[1])

    def test_antigravity_requires_verified_personal_quota_and_discards_late_response(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 60
        self.cookie = web.COOKIE + "=fixture"
        route = "/account/antigravity"
        token = "test-google-access"
        self.assertEqual(self.request(route, {"usage": "99"})[0], 400)
        self.assertEqual(self.request(route, {"secret": token}, Origin="null")[0], 403)
        usage = [{"label": "5h", "value": "0%"}, {"label": "7d", "value": "17%"}]
        with patch("web.fetch", return_value=usage) as fetch:
            self.assertEqual(self.request(route, {"secret": token})[0], 303)
            fetch.assert_called_once_with("antigravity", token)
        self.assertEqual(self.store.list_accounts()[0]["metrics"], usage)
        self.assertIn("最近一次查詢成功", self.request(route)[1])
        with patch("web.fetch", side_effect=web.ProviderError("Google 未授權查詢個人訂閱配額")):
            status, body, _ = self.request(route, {"secret": "invalid-test"})
            self.assertEqual(status, 400)
            self.assertIn("Google 未授權查詢個人訂閱配額", body)
            self.assertNotIn(token, body)
        self.assertEqual(self.store.list_accounts()[0]["metrics"], usage)
        def revoke_before_reply(*_):
            self.assertEqual(self.request("/revoke/antigravity", {})[0], 303)
            return usage
        with patch("web.fetch", side_effect=revoke_before_reply):
            self.assertEqual(self.request(route, {"secret": token})[0], 409)
        with self.store.connection() as db:
            self.assertIsNone(db.execute("SELECT secret FROM accounts WHERE provider='antigravity'").fetchone()[0])
        self.assertIn("Pi 未儲存憑證", self.request(route)[1])

    def test_google_browser_flow_is_owner_bound_and_polls_without_interrupting_input(self):
        account, begin = "/account/antigravity", "/antigravity/start"
        session = "temporary-session"
        expected_owner = hashlib.sha256(session.encode()).hexdigest()
        url = ("https://accounts.google.com/o/oauth2/v2/auth?response_type=code"
               "&client_id=123-ab.apps.googleusercontent.com&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback"
               "&state=fixture-matching-state")
        state = {"phase": "idle", "generation": None}
        metrics = [{"label": "5h", "value": "82%"}, {"label": "7d", "value": "41%"}]
        def broker(op, **args):
            if op == "snapshot":
                return dict(generation=state["generation"], status="ok", last_success=int(time.time()), metrics=metrics)
            if op == "revoke":
                return {}
            self.assertEqual(args.pop("owner"), expected_owner)
            if op == "login_status":
                return dict(state)
            if op == "begin":
                self.assertEqual(state["phase"], "idle")
                state.update(phase="starting", generation=args["generation"])
                return args
            self.assertEqual(args.pop("generation"), state["generation"])
            if op == "submit":
                self.assertEqual(args, {"code": "4/synthetic-ONE"})
                state.update(phase="verifying")
                state.pop("url")
            elif op == "retry_quota":
                self.assertEqual(args, {})
                self.assertEqual(state["phase"], "quota_retry")
                state.update(phase="checking_quota")
            elif op == "cancel":
                state.update(phase="idle", generation=None)
            else:
                self.fail(op)
            return {}
        with patch.object(web.agy_service, "call", side_effect=broker) as call:
            self.assertEqual(self.request(begin, {})[0], 403)
            self.server.session = session
            self.server.expires = time.monotonic() + 100
            self.cookie = web.COOKIE + "=" + session
            self.assertEqual(self.request(begin, {}, Origin="https://elsewhere.invalid")[0], 403)
            call.assert_not_called()
            self.assertIn(begin, self.request(account)[1])
            self.assertNotIn('name="secret"', self.request(account)[1])
            self.assertIn('name="secret"', self.request("/antigravity/token")[1])
            self.assertEqual(self.request(begin, {"usage": "99"})[0], 400)
            self.assertEqual(self.request(begin, {})[0], 303)
            self.assertEqual(self.request(begin, {})[0], 303)
            generation = state["generation"]
            self.assertRegex(generation, "^[a-f0-9]{32}$")
            _, starting, headers = self.request(account)
            self.assertIn("Refresh", headers)
            self.assertNotIn('name="secret"', starting)
            self.assertIn("實測約 4～7 分鐘後會自動顯示", starting)
            state.update(phase="authorize", url=url)
            _, authorizing, headers = self.request(account)
            self.assertIn("accounts.google.com/o/oauth2", authorizing)
            self.assertIn('type="password" name="code"', authorizing)
            self.assertNotIn('name="secret"', authorizing)
            self.assertEqual(self.request("/antigravity/token")[2]["Location"], account)
            with patch("web.fetch") as manual_fetch:
                status, wrong_form, _ = self.request(account, {"secret": "4/wrong-field"})
                self.assertEqual(status, 409)
                self.assertIn('name="code"', wrong_form)
                self.assertNotIn("4/wrong-field", wrong_form)
                self.assertNotIn('name="secret"', wrong_form)
                self.assertNotIn("憑證已失效", wrong_form)
                manual_fetch.assert_not_called()
            self.assertIn('name="generation" value="' + generation + '"', authorizing)
            self.assertNotIn("Refresh", headers)
            self.assertNotIn("accounts.google.com", self.request(account, Cookie="")[1])
            submit = "/antigravity/submit"
            self.assertEqual(self.request(submit, {"generation": "0" * 32, "code": "test"})[0], 409)
            self.assertEqual(self.request(submit, {"generation": generation, "usage": "99"})[0], 400)
            status, form_again, headers = self.request(submit, {"generation": generation, "code": "bad\ninput"})
            self.assertEqual(status, 400)
            self.assertIn('aria-invalid="true"', form_again)
            self.assertIn(f'name="generation" value="{generation}"', form_again)
            self.assertNotIn('value="bad', form_again)
            self.assertNotIn("Refresh", headers)
            callback = "https://antigravity.google/oauth-callback?code=4%2Fsynthetic-ONE&state="
            status, correction, headers = self.request(submit, {"generation": generation, "code": callback + "foreign"})
            self.assertEqual(status, 400)
            self.assertIn(web.AGY_INPUT_ERROR, correction)
            self.assertNotIn("synthetic-ONE", correction)
            self.assertNotIn("Refresh", headers)
            self.assertFalse(any(c.args[0] == "submit" for c in call.call_args_list))
            data = {"generation": generation, "code": callback + "fixture-matching-state"}
            self.assertEqual(self.request(submit, data, Origin="https://elsewhere.invalid")[0], 403)
            self.assertEqual(self.request(submit, data)[0], 303)
            self.assertEqual(self.request(submit, data)[0], 409)
            _, verifying, headers = self.request(account)
            self.assertIn("Refresh", headers)
            self.assertNotIn('name="code"', verifying)
            self.assertIn("正在等待 Google 確認登入", verifying)
            self.assertNotIn("synthetic-ONE", verifying)
            state.update(phase="checking_quota")
            _, checking, headers = self.request(account)
            self.assertIn("Refresh", headers)
            self.assertIn("Google 登入已完成", checking)
            state.update(phase="quota_retry")
            _, retry, headers = self.request(account)
            self.assertNotIn("Refresh", headers)
            self.assertIn("可沿用這次登入", retry)
            self.assertNotIn(begin, retry)
            self.assertNotIn('name="code"', retry)
            retry_url = "/antigravity/retry"
            self.assertEqual(self.request(retry_url, {"generation": generation}, Origin="null")[0], 403)
            self.assertEqual(self.request(retry_url, {"generation": "x"})[0], 409)
            self.assertEqual(self.request(retry_url, {"generation": generation, "code": "4/synthetic-ONE"})[0], 400)
            self.assertEqual(self.request(retry_url, {"generation": generation})[0], 303)
            self.assertEqual(self.request(retry_url, {"generation": generation})[0], 409)
            self.assertEqual([c.args[0] for c in call.call_args_list].count("submit"), 1)
            self.assertEqual([c.args[0] for c in call.call_args_list].count("begin"), 1)
            state.update(phase="done")
            _, done, headers = self.request(account)
            self.assertNotIn("Refresh", headers)
            self.assertIn("已連結 Google", done)
            self.assertEqual(self.store.list_accounts()[0]["metrics"], metrics)
            self.assertIn("Google 登入", self.request("/")[1])
            self.assertNotIn("synthetic-ONE", (self.home / "summary.json").read_text())

    def test_google_cancel_logout_and_revoke_invalidate_pending_generation(self):
        with patch.object(web.agy_service, "call") as api:
            for action in ("/antigravity/cancel", "/logout", "/revoke/antigravity"):
                with self.subTest(action=action):
                    self.server.session = "session-" + action
                    self.server.expires = time.monotonic() + 100
                    self.cookie = web.COOKIE + "=" + self.server.session
                    owner = self.server.agy_owner()
                    generation = web.secrets.token_hex(16)
                    self.store.expect_agy(generation)
                    self.server.agy_generation = generation
                    self.server.agy_submissions = 1
                    self.server.agy_submitted_for = (owner, generation)
                    def answer(op, **args):
                        if op == "login_status":
                            return dict(phase="verifying", generation=generation)
                        return {}
                    api.side_effect = answer
                    form = {"generation": generation} if action == "/antigravity/cancel" else {}
                    self.assertEqual(self.request(action, form)[0], 303)
                    api.assert_any_call("cancel", owner=owner, generation=generation)
                    self.assertIsNone(self.server.agy_generation)
                    self.assertEqual(self.server.agy_submissions, 0)
                    self.assertIsNone(self.server.agy_submitted_for)
                    with self.store.connection() as db:
                        self.assertFalse(db.execute("SELECT 1 FROM agy_logins WHERE role='pending'").fetchone())

    def test_google_code_in_legacy_token_field_stays_on_pi_and_token_errors_name_source(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=fixture"
        route = "/account/antigravity"
        with patch("web.fetch", side_effect=web.ProviderError("憑證已失效或缺少額度查詢權限")) as provider:
            for fixture in ("4/sample", "4%2Fsample", "https://antigravity.google/oauth-callback?code=4%2Fprivate-example"):
                status, page, _ = self.request(route, {"secret": fixture})
                self.assertEqual(status, 400)
                self.assertIn("一次性授權碼", page)
                self.assertIn('href="/account/antigravity"', page)
                self.assertNotIn(fixture, page)
            provider.assert_not_called()
            status, page, _ = self.request(route, {"secret": "opaque-fixture"})
            self.assertEqual(status, 400)
            self.assertIn("手動存取權杖驗證失敗", page)
            self.assertNotIn("憑證已失效或缺少額度查詢權限", page)
            self.assertIn('href="/account/antigravity"', page)
            self.assertEqual(self.store.list_accounts(), [])
        self.store.set_account("antigravity", "offline-example")
        with self.store.connection() as db:
            db.execute("UPDATE accounts SET error=? WHERE provider='antigravity'", ("憑證已失效或缺少額度查詢權限",))
        self.assertIn(web.AGY_TOKEN_DENIED, self.request("/")[1])

    def test_google_error_reason_is_allowlisted_and_uncertain_submission_only_reloads_status(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=fixture"
        gen = self.server.agy_generation = "c" * 32
        state = {"generation": gen}
        def broker(op, **fields):
            if op == "login_status":
                return dict(state)
            self.assertEqual(op, "submit")
            raise TimeoutError("fixture-private-error")
        with patch.object(web.agy_service, "call", side_effect=broker) as calls:
            for phase, labels in (("error", web.AGY_ERRORS), ("quota_retry", web.AGY_QUOTA_ERRORS)):
                for reason, text in labels.items():
                    state.update(phase=phase, reason=reason)
                    page = self.request("/account/antigravity")[1]
                    self.assertIn(text, page)
                    self.assertNotIn('name="secret"', page)
            state.update(phase="error", reason="fixture-private-error")
            self.assertNotIn("fixture-private-error", self.request("/account/antigravity")[1])
            state.update(phase="authorize", url="https://accounts.google.com/o/oauth2/v2/auth?response_type=code"
                         "&client_id=test.apps.googleusercontent.com&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback")
            status, page, headers = self.request("/antigravity/submit", {"generation": gen, "code": "4/example"})
            self.assertEqual(status, 503)
            self.assertTrue(headers["Refresh"].endswith("url=/account/antigravity"))
            self.assertIn("尚未確認這次送碼結果", page)
            self.assertNotIn("fixture-private-error", page)
            self.assertNotIn("4/example", page)
            self.assertNotIn('name="secret"', page)
            self.assertEqual(sum(c.args[0] == "submit" for c in calls.call_args_list), 1)

    def test_google_reopens_only_a_live_code_prompt_and_creates_a_fresh_link_after_exit(self):
        self.server.session = "same-owner"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=" + self.server.session
        old = self.server.agy_generation = "d" * 32
        url = ("https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id=test.apps.googleusercontent.com"
               "&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback")
        state = {"generation": old, "phase": "authorize", "url": url}
        submitted = []
        def broker(op, **fields):
            if op == "login_status":
                return dict(state)
            if op == "submit":
                submitted.append(fields["code"])
                if len(submitted) == 2:
                    state.update(phase="error", reason="exchange_failed")
                raise ValueError("private diagnostic")
            if op == "begin":
                self.assertNotEqual(fields["generation"], old)
                state.update(phase="starting", generation=fields["generation"])
                return {"generation": state["generation"]}
            self.fail(op)
        with patch.object(web.agy_service, "call", side_effect=broker):
            path = "/antigravity/submit"
            status, live, headers = self.request(path, {"generation": old, "code": "4/test-first"})
            self.assertEqual(status, 400)
            self.assertIn('id="google-code"', live)
            self.assertIn(f'name="generation" value="{old}"', live)
            self.assertNotIn("4/test-first", live)
            self.assertNotIn("Refresh", headers)
            self.assertEqual(self.request(path, {"generation": old, "code": "4/test-corrected"})[0], 303)
            _, ended, _ = self.request("/account/antigravity")
            self.assertIn(web.AGY_ERRORS["exchange_failed"], ended)
            self.assertIn("取得新的 Google 登入連結", ended)
            self.assertNotIn('name="code"', ended)
            self.assertNotIn("4/test-corrected", ended)
            self.assertEqual(self.request("/antigravity/start", {})[0], 303)
            self.assertNotEqual(state["generation"], old)
            self.assertEqual(self.request(path, {"generation": old, "code": "4/test-first"})[0], 409)
            self.assertEqual(submitted, ["4/test-first", "4/test-corrected"])

    def test_google_tls_timeout_never_reissues_on_refresh_but_manual_start_still_works(self):
        self.server.session = "fixture-owner"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=" + self.server.session
        old = self.server.agy_generation = "1" * 32
        self.server.agy_submissions = 1
        self.server.agy_submitted_for = (self.server.agy_owner(), old)
        route = "/account/antigravity"
        def broker(op, **fields):
            if op == "login_status":
                return {"phase": "error", "reason": "exchange_tls_timeout", "generation": old}
            self.assertEqual(op, "begin")
            self.assertNotEqual(fields["generation"], old)
            return {"generation": fields["generation"]}
        with patch.object(web.agy_service, "call", side_effect=broker) as ipc:
            for _ in range(2):
                status, body, headers = self.request(route, **{"Sec-Fetch-Site": "same-origin", "Referer": self.origin + route})
                self.assertEqual(status, 200)
                self.assertIn(web.AGY_ERRORS["exchange_tls_timeout"], body)
                self.assertNotIn("Refresh", headers)
            self.assertTrue(all(c.args == ("login_status",) for c in ipc.call_args_list))
            self.assertEqual(self.request("/antigravity/start", {})[0], 303)
            self.assertEqual(sum(c.args == ("begin",) for c in ipc.call_args_list), 1)

    def test_confirmed_google_rejection_reissues_twice_only_for_original_same_origin_flow(self):
        self.server.session = "verified-owner"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=verified-owner"
        page = "/account/antigravity"
        status_page = {"phase": "idle", "generation": None}
        generations, submitted = [], []
        url = ("https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id=test.apps.googleusercontent.com"
               "&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback")
        def broker(op, **fields):
            if op == "login_status":
                return dict(status_page)
            if op == "begin":
                generations.append(fields["generation"])
                status_page.update(phase="starting", generation=generations[-1])
                return {"generation": generations[-1]}
            if op == "submit":
                submitted.append(fields["code"])
                status_page.update(phase="verifying")
            elif op != "revoke":
                self.fail(op)
            return {}
        with patch.object(web.agy_service, "call", side_effect=broker):
            self.assertEqual(self.request("/antigravity/start", {})[0], 303)
            owner_cookie = self.cookie
            for idx, code in enumerate(("4/test-first", "4/test-second", "4/test-third"), start=1):
                self.assertEqual(len(generations), idx)
                previous = generations[-1]
                status_page.update(phase="authorize", url=url)
                fields = {"generation": previous, "code": code}
                self.assertEqual(self.request("/antigravity/submit", fields)[0], 303)
                safe = {"Sec-Fetch-Site": "same-origin", "Referer": self.origin + page}
                for reason in ("login_timeout", "login_cli_failed", "credential_store_failed"):
                    status_page.update(phase="error", reason=reason)
                    self.request(page, **safe)
                    self.assertEqual(len(generations), idx)
                status_page.update(phase="error", reason="exchange_failed" if idx == 1 else "exchange_unconfirmed")
                unsafe = ({}, {"Sec-Fetch-Site": "none"}, {"Sec-Fetch-Site": "cross-site", "Referer": self.origin + page},
                          {"Sec-Fetch-Site": "same-site"}, {"Referer": "https://other.invalid/"},
                          {"Sec-Fetch-Site": "same-origin", "Origin": "https://other.invalid"})
                for headers in unsafe:
                    self.request(page, **headers)
                    self.assertEqual(len(generations), idx)
                self.server.session = "different-owner"
                self.cookie = web.COOKIE + "=different-owner"
                self.request(page, **safe)
                self.assertEqual(len(generations), idx)
                self.server.session, self.cookie = "verified-owner", owner_cookie
                if idx == 2:
                    safe = {"Sec-Fetch-Site": "none", "Referer": self.origin + page}
                with ThreadPoolExecutor(max_workers=2) as exe:
                    replies = [exe.submit(self.request, page, **safe) for _ in range(2)]
                    pages = [result.result()[1] for result in replies]
                self.assertEqual(len(generations), min(idx + 1, 3))
                if idx < 3:
                    for body in pages:
                        self.assertIn("上一次在交換授權碼時失敗，尚未查詢配額", body)
                    self.assertEqual(self.request("/antigravity/submit", fields)[0], 409)
                else:
                    self.assertIn("本輪已自動補發兩次登入連結", pages[0])
                    self.assertIn("取得新的 Google 登入連結", pages[0])
            self.assertEqual(len(set(generations)), 3)
            self.assertEqual(submitted, ["4/test-first", "4/test-second", "4/test-third"])

    def test_google_rejects_untrusted_broker_url_and_preserves_socketless_option(self):
        self.server.session = "test-session"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=" + self.server.session
        self.server.agy_generation = "a" * 32
        account = "/account/antigravity"
        with patch.object(web.agy_service, "call", return_value={"phase": "authorize",
                          "generation": self.server.agy_generation, "url": "https://bad.invalid/private-value"}):
            status, html, _ = self.request(account)
            self.assertEqual(status, 503)
            self.assertNotIn("private-value", html)
        with patch.object(web.agy_service, "call", side_effect=FileNotFoundError):
            status, html, _ = self.request(account)
            self.assertEqual(status, 200)
            self.assertIn('name="secret"', html)
            self.assertNotIn("/antigravity/start", html)
            self.assertEqual(self.request("/antigravity/start", {})[0], 503)
        with patch.object(web.agy_service, "call", side_effect=TimeoutError) as broker:
            status, html, headers = self.request(account)
            self.assertEqual(status, 200)
            self.assertIn("Refresh", headers)
            self.assertIn("登入服務正在啟動", html)
            self.assertNotIn('name="secret"', html)
            self.assertNotIn("/antigravity/start", html)
            for action in ("start", "submit", "cancel"):
                self.assertEqual(self.request("/antigravity/" + action, {})[0], 503)
            self.assertEqual({c.args[0] for c in broker.call_args_list}, {"login_status"})

    def test_logout_keeps_already_verified_google_quota_before_next_browser_refresh(self):
        self.server.session = "fixture"
        self.server.expires = time.monotonic() + 100
        self.cookie = web.COOKIE + "=fixture"
        generation = self.server.agy_generation = "b" * 32
        self.store.expect_agy(generation)
        limits = [{"label": "5h", "value": "58%"}, {"label": "7d", "value": "--"}]
        def answer(op, **args):
            if op == "login_status":
                return dict(phase="done", generation=generation)
            if op == "snapshot":
                return dict(generation=generation, status="ok", last_success=int(time.time()), metrics=limits)
            self.assertEqual(op, "cancel")
            return {}
        with patch.object(web.agy_service, "call", side_effect=answer):
            self.assertEqual(self.request("/logout", {})[0], 303)
        self.assertEqual(self.store.list_accounts()[0]["metrics"], limits)
        self.assertTrue(self.store.list_accounts()[0]["managed_login"])

    def test_claude_official_page_and_blocked_client_usage(self):
        code = web.issue_setup_code(self.home)
        form = {"code": code, "password": "test-claude-pass", "confirm": "test-claude-pass"}
        self.cookie = self.request("/setup", form)[2]["Set-Cookie"].split(";", 1)[0]
        path = "/account/claude"
        old_form = {"five_hour": "12", "seven_day": "0"}
        for language in ("zh-Hant", "en"):
            web.device_settings.save(self.home, "UTC", language, 5)
            status, body, _ = self.request(path)
            self.assertEqual(status, 200)
            self.assertIn('href="https://claude.ai/settings/usage"', body)
            self.assertNotIn('<input', body)
            self.assertNotIn('action="/account/claude"', body)
        self.assertEqual(self.request(path, old_form, Origin="null")[0], 403)
        self.assertEqual(self.request(path, old_form, Cookie="")[0], 403)
        for form in (old_form, {"usage": "30%"}, {"secret": "fixture"}, {}):
            with self.subTest(form=form):
                status, _, headers = self.request(path, form)
                self.assertEqual((status, headers["Allow"]), (405, "GET"))
        self.assertEqual(self.store.list_accounts(), [])
        self.assertEqual(self.request("/claude-saved")[0], 404)

        # This row represents a manual reading saved by an earlier version.
        with self.store.connection() as db:
            db.execute("""INSERT INTO accounts(provider, revision, enabled, last_success, metrics, status)
                          VALUES('claude', '', 1, ?, ?, 'ok')""",
                       (1700000000, '[{"label":"5h","value":"88%"},{"label":"7d","value":"100%"}]'))
        original = self.store.list_accounts()
        for operation in ("enable", "disable", "remove"):
            self.assertEqual(self.request("/" + operation + "/claude", old_form)[0], 400)
        self.assertEqual(self.request(path, old_form)[0], 405)
        self.assertEqual(self.store.list_accounts(), original)
        content = self.request()[1]
        self.assertIn("Historical manual entry (remaining quota) · 5h 88% · 7d 100%", content)
        self.assertIn("Historical data · Manually recorded at 2023/11/14 22:13 UTC", content)
        web.device_settings.save(self.home, "UTC", "zh-Hant", 5)
        self.assertIn("歷史手動記錄（剩餘額度）", self.request()[1])
        self.assertEqual(self.request("/disable/claude", {})[0], 303)
        self.assertIn("已停用 · 手動記錄時間", self.request()[1])
        self.assertEqual(self.request("/enable/claude", {})[0], 303)
        self.assertEqual(self.store.list_accounts()[0]["last_success"], 1700000000)
        self.assertEqual(self.request("/remove/claude", {})[0], 303)
        self.assertEqual(self.store.list_accounts(), [])
        self.assertIn('<a href="/account/claude">Claude</a>', self.request()[1])


if __name__ == "__main__":
    unittest.main()
