import base64
import hashlib
import html
import http.client
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import providers
import web


class OpenRouterLoginTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-addext", "basicConstraints=critical,CA:TRUE", "-keyout", self.home / "tls.key",
                        "-out", self.home / "tls.crt"], check=True, capture_output=True)
        self.store = web.Store(self.home)
        self.server = web.WebServer(self.home, ("127.0.0.1", 0), lambda: self.store)
        self.addCleanup(self.server.server_close)
        thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        self.ctx = ssl.create_default_context(cafile=str(self.home / "tls.crt"))
        self.origin = f"https://127.0.0.1:{self.server.server_port}"
        self.cookie = ""
        password = "test-only-passphrase"
        _, headers, _ = self.request("/setup", {"code": web.issue_setup_code(self.home),
                                               "password": password, "confirm": password})
        self.cookie = headers["Set-Cookie"].split(";", 1)[0]

    def request(self, path, form=None, **extra):
        conn = http.client.HTTPSConnection("127.0.0.1", self.server.server_port, context=self.ctx, timeout=35)
        headers = {"Cookie": self.cookie, "Origin": self.origin,
                   "Content-Type": "application/x-www-form-urlencoded", **extra}
        try:
            conn.request("GET" if form is None else "POST", path,
                         body=None if form is None else urlencode(form), headers=headers)
            result = conn.getresponse()
            return result.status, dict(result.getheaders()), result.read().decode()
        finally:
            conn.close()

    def test_real_routes_pkce_exchange_and_single_use(self):
        start, finish, page = "/openrouter/start", "/openrouter/finish", "/account/openrouter"
        for path, form in ((start, {}), (finish, {"code": "fixture-code"})):
            self.assertEqual(self.request(path, form, Cookie="")[0], 403)
            self.assertEqual(self.request(path, form, Origin="https://elsewhere.invalid")[0], 403)
        status, headers, _ = self.request(start, {})
        self.assertEqual((status, headers["Location"]), (303, page))
        _, _, body = self.request(page)
        target = html.unescape(re.search(r'href="(https://openrouter\.ai/auth\?[^"]*)"', body)[1])
        parsed = urlsplit(target)
        self.assertEqual((parsed.scheme, parsed.netloc, parsed.path), ("https", "openrouter.ai", "/auth"))
        query = parse_qs(parsed.query)
        self.assertEqual(set(query), {"code_challenge", "code_challenge_method", "key_label"})
        self.assertEqual(query["code_challenge_method"], ["S256"])

        key = "synthetic-new-key"
        def exchange(code, verifier):
            self.assertEqual(code, "sample-once")
            self.assertNotIn(verifier, body)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            self.assertEqual(query["code_challenge"], [challenge])
            return key
        with patch("web.exchange_openrouter_code", side_effect=exchange) as send:
            self.assertEqual(self.request(finish, {"code": "sample-once", "unexpected": "x"})[0], 400)
            status, headers, _ = self.request(finish, {"code": "sample-once"})
            self.assertEqual((status, headers["Location"]), (303, "/saved"))
            self.assertEqual(self.request(finish, {"code": "sample-once"})[0], 400)
            send.assert_called_once()
        row, = self.store.list_accounts()
        self.assertEqual((row["provider"], row["configured"]), ("openrouter", True))
        self.assertNotIn(key, self.request("/saved")[2] + self.request(page)[2])

    def test_expired_replaced_and_failed_flows_preserve_existing_key(self):
        self.store.set_account("openrouter", "original-fixture")
        _, _, body = self.request("/account/openrouter")
        self.assertNotIn("code_challenge=", body)
        self.request("/openrouter/start", {})
        old = self.server.openrouter_flow["verifier"]
        self.request("/openrouter/start", {})
        self.assertNotEqual(self.server.openrouter_flow["verifier"], old)
        self.server.openrouter_flow["expires"] = 0
        with patch("web.exchange_openrouter_code") as send:
            self.assertEqual(self.request("/openrouter/finish", {"code": "fixture-expired"})[0], 400)
            send.assert_not_called()
        self.request("/openrouter/start", {})
        with patch("web.exchange_openrouter_code", side_effect=providers.ProviderError("secret-error-detail")) as send:
            status, _, body = self.request("/openrouter/finish", {"code": "marker-from-form"})
            self.assertEqual(status, 400)
            self.assertNotIn("secret-error-detail", body)
            self.assertNotIn("marker-from-form", body)
            self.assertEqual(self.request("/openrouter/finish", {"code": "another"})[0], 400)
            send.assert_called_once()
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT secret FROM accounts WHERE provider='openrouter'").fetchone()[0],
                             "original-fixture")

    def test_logout_during_exchange_cancels_persistence(self):
        entered, proceed = threading.Event(), threading.Event()
        def delayed(code, verifier):
            entered.set()
            self.assertTrue(proceed.wait(4))
            return "cancelled-synthetic-key"
        self.request("/openrouter/start", {})
        with patch("web.exchange_openrouter_code", side_effect=delayed), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(self.request, "/openrouter/finish", {"code": "test-code"})
            try:
                self.assertTrue(entered.wait(4))
                self.assertEqual(self.request("/logout", {})[0], 303)
            finally:
                proceed.set()
            self.assertEqual(pending.result()[0], 403)
        self.assertEqual(self.store.list_accounts(), [])

    def test_manual_key_saved_during_login_wins(self):
        self.request("/openrouter/start", {})
        def manual_change(code, verifier):
            self.assertEqual(self.request("/account/openrouter", {"secret": "manual-fixture-key"})[0], 303)
            return "obsolete-fixture-key"
        with patch("web.exchange_openrouter_code", side_effect=manual_change):
            self.assertEqual(self.request("/openrouter/finish", {"code": "test-code"})[0], 400)
        with self.store.connection() as db:
            key = db.execute("SELECT secret FROM accounts WHERE provider='openrouter'").fetchone()[0]
        self.assertEqual(key, "manual-fixture-key")


class OpenRouterExchangeTest(unittest.TestCase):
    def test_fixed_endpoint_without_bearer_and_bounded_reply(self):
        with patch("providers.build_opener") as opener:
            client = opener.return_value
            client.open.return_value = io.BytesIO(b'{"key":"synthetic-key"}')
            self.assertEqual(providers.exchange_openrouter_code("code", "verifier"), "synthetic-key")
            req = client.open.call_args.args[0]
            self.assertEqual((req.get_method(), req.full_url), ("POST", "https://openrouter.ai/api/v1/auth/keys"))
            self.assertIsNone(req.get_header("Authorization"))
            self.assertEqual(json.loads(req.data), {"code": "code", "code_verifier": "verifier",
                                                   "code_challenge_method": "S256"})
            self.assertIs(opener.call_args.args[0], providers.NoRedirect)
            for raw in (b'{"key":"invalid key"}', b'{}', b'{"key":null}', b'x' * (providers.MAX_BODY + 1)):
                client.open.return_value = io.BytesIO(raw)
                with self.assertRaises(providers.ProviderError):
                    providers.exchange_openrouter_code("code", "verifier")


if __name__ == "__main__":
    unittest.main()
