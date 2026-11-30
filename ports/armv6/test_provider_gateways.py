import errno
import socket
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

import provider_gateways as gateway


HOST = "quota.example.com"
KEY = "test-fixture"


def fixture(provider, replies):
    seen = []

    def read(request, *, opener):
        seen.append(request.selector)
        expected = "X-bf-vk" if provider == "bifrost" else "Authorization"
        assert request.get_header(expected) == (KEY if provider == "bifrost" else "Bearer " + KEY)
        assert request.host == opener.host == HOST and request.get_method() == "GET"
        response = replies[len(seen) - 1]
        if type(response) is int:
            opener.status = response
            raise ValueError("sanitized read error")
        return response

    return gateway.fetch(provider, KEY, read, HOST), seen


class GatewayTests(unittest.TestCase):
    def test_proxy_min_remainder_and_reported_counts(self):
        data = {"providers": {"alpha": {"quota_groups": {"tier": {"remaining_percent": 32}}},
                              "beta": {"quota_groups": [{"remaining_percent": 14}]}},
                "summary": {"total_requests": 0, "total_tokens": 888}}
        rows, seen = fixture("llmproxy", [data])
        self.assertEqual(seen, ["/v1/quota-stats"])
        self.assertEqual([(r["label"], r["value"]) for r in rows], [("Quota", "14%"), ("Requests", "0"), ("Tokens", "888")])
        with self.assertRaises(ValueError):
            fixture("llmproxy", [{"providers": {}}])

    def test_bifrost_keeps_components_and_override_separate_from_other_billing_scopes(self):
        data = {"budgets": [{"id": "x", "max_limit": 8, "current_usage": 4,
                             "override_amount": 2, "override_mode": "cycles", "override_cycles_remaining": 2}],
                "rate_limits": [{"request_max_limit": 20, "request_current_usage": 12}],
                "rate_limit": {"request_max_limit": 20, "request_current_usage": 19},
                "model_configs": [{"budgets": [{"max_limit": 1, "current_usage": 1}]}]}
        rows, seen = fixture("bifrost", [data])
        self.assertEqual(seen, ["/api/governance/virtual-keys/quota"])
        self.assertEqual(rows, [{"label": "Budget", "value": "60%"}, {"label": "Requests", "value": "40%"}])
        for bad in ({"is_active": False, **data}, {"budgets": [{"max_limit": 8}]}, {}):
            with self.assertRaises(ValueError):
                fixture("bifrost", [bad])

    def test_litellm_identity_and_unscoped_spend_fallback(self):
        key = {"info": {"user_id": "alice", "team_id": "blue", "spend": 1, "max_budget": 10}}
        user = {"user_info": {"user_id": "alice", "spend": 5, "max_budget": 100}}
        team = {"team_info": {"team_id": "blue", "spend": 102}}
        rows, seen = fixture("litellm", [key, user, team])
        self.assertEqual(seen, ["/key/info", "/user/info?user_id=alice", "/team/info?team_id=blue"])
        self.assertEqual([(r["label"], r["value"]) for r in rows],
                         [("Key USD", "9.00"), ("User USD", "95.00"), ("Team used USD", "102.00")])
        for info in ({"user_id": "wrong", "spend": 1}, {"spend": 1}):
            with self.assertRaises(ValueError):
                fixture("litellm", [key, {"user_info": info}])
        rows, seen = fixture("litellm", [403, 404, [{"total_cost": "2.01"}, {"total_cost": 0}]])
        self.assertEqual(rows, [{"label": "User MTD USD", "value": "2.01"}])
        self.assertNotIn("alice", seen[-1])
        self.assertTrue(seen[-1].startswith("/user/spend/report?start_date="))
        for failure in (429, 500):
            with self.assertRaises(ValueError):
                fixture("litellm", [failure])

    def test_sub2api_group_wallet_and_quota_limited_key(self):
        s = {"mode": "unrestricted", "balance": 35, "subscription": {"daily_limit_usd": 10, "daily_usage_usd": 3}}
        rows, seen = fixture("sub2api", [s])
        self.assertEqual(seen, ["/v1/usage"])
        self.assertEqual(rows, [{"label": "Daily", "value": "70%"}])
        rows, _ = fixture("sub2api", [{"mode": "unrestricted", "balance": 35, "unit": "USD"}])
        self.assertEqual(rows, [{"label": "Wallet USD", "value": "35.00"}])
        rows, _ = fixture("sub2api", [{"mode": "quota_limited", "quota": {"limit": 10, "used": 4},
                                        "rate_limits": [{"window": "5h", "limit": 80, "used": 70}]}])
        self.assertEqual(rows, [{"label": "Quota", "value": "60%"}, {"label": "5h", "value": "13%"}])
        with self.assertRaises(ValueError):
            fixture("sub2api", [dict(s, isValid=False)])

    def test_scope_and_addresses_are_checked_before_connecting(self):
        for bad in ("localhost", "db", "foo.localhost", "foo.localdomain", "metadata.google.internal", "q.example:8080",
                    "https://q.example/", "a@q.example", "127.0.0.1", "0x7f.0x1", "::1", "a..b", "a.example."):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gateway.hostname(bad)
        for addr in ("0.0.0.0", "127.0.0.1", "::1", "169.254.169.254", "fd00:ec2::254", "168.63.129.16",
                     "100.100.100.200", "::ffff:7f00:1", "224.0.0.1", "2002:7f00:1::", "64:ff9b::7f00:1"):
            self.assertFalse(gateway._allowed(addr), addr)
        self.assertTrue(gateway._allowed("192.168.1.99"))
        self.assertTrue(gateway._allowed("8.8.8.8"))
        peer = (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.168.1.33", 443))
        with patch.object(socket, "getaddrinfo", return_value=[peer]), patch.object(socket, "socket") as sock:
            with self.assertRaisesRegex(ValueError, "屬於這台裝置"):
                gateway._addresses(HOST)
            sock.return_value.__enter__.return_value.bind.side_effect = OSError(errno.EADDRNOTAVAIL, "not local")
            self.assertEqual(gateway._addresses(HOST), [(socket.AF_INET, ("192.168.1.33", 443))])
        bad = peer[:-1] + (("169.254.169.254", 443),)
        with patch.object(socket, "getaddrinfo", return_value=[bad, peer]), self.assertRaises(ValueError):
            gateway._addresses(HOST)

    def test_pinned_ip_uses_verified_tls_and_does_not_follow_redirects(self):
        target = ("192.168.1.33", 443)
        response = MagicMock(status=302)
        conn = MagicMock()
        conn.getresponse.return_value.__enter__.return_value = response
        req = Request("https://" + HOST + "/v1/usage", headers={"Authorization": "Bearer " + KEY})
        o = gateway.GatewayOpener(HOST)
        with patch.object(gateway, "_addresses", return_value=[(socket.AF_INET, target)]) as resolve, \
                patch.object(socket, "socket") as sock, patch.object(gateway.ssl, "create_default_context") as tls, \
                patch.object(gateway, "HTTPSConnection", return_value=conn):
            with self.assertRaises(HTTPError) as exc, o.open(req, 3):
                self.fail("redirect must not yield a response")
            self.addCleanup(exc.exception.close)
            self.assertEqual(exc.exception.code, 302)
            resolve.assert_called_once_with(HOST)
            raw = sock.return_value.__enter__.return_value
            raw.connect.assert_called_once_with(target)
            tls.return_value.wrap_socket.assert_called_once_with(raw, server_hostname=HOST)
            self.assertEqual(conn.request.call_count, 1)
            with self.assertRaises(ValueError), o.open(Request("https://other.example/v1/usage"), 3):
                self.fail("unexpected host accepted")
            conn.request.reset_mock()
            tls.return_value.wrap_socket.side_effect = gateway.ssl.SSLCertVerificationError("certificate mismatch")
            with self.assertRaises(gateway.ssl.SSLCertVerificationError), o.open(req, 3):
                self.fail("certificate failure accepted")
            conn.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
