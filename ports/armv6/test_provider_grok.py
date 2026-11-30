import unittest
from decimal import Decimal
from unittest.mock import Mock

import provider_grok


class GrokTests(unittest.TestCase):
    def fetch(self, config):
        read = Mock(return_value={"config": config})
        value = provider_grok.fetch("grok", "example.token.value", read)
        req, = read.call_args.args
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.full_url, "https://cli-chat-proxy.grok.com/v1/billing?format=credits")
        self.assertIsNone(req.data)
        self.assertEqual(dict(req.header_items()), {"Accept": "application/json", "User-agent": "QuotaDesk/1",
                         "Authorization": "Bearer example.token.value", "X-xai-token-auth": "xai-grok-cli"})
        self.assertEqual(read.call_count, 1)
        return value

    def test_pool_and_prepaid_use_separate_units(self):
        self.assertEqual(self.fetch({"creditUsagePercent": Decimal("13.25"), "onDemandUsed": {"val": 5},
                                     "onDemandCap": {"val": 20}, "prepaidBalance": {"val": "1446"}}),
                         [{"label": "Pool", "value": "87%"}, {"label": "USD", "value": "14.46"}])
        for used, expected in ((0, "100%"), (100, "0%"), (101, "0%")):
            self.assertEqual(self.fetch({"creditUsagePercent": used}), [{"label": "Pool", "value": expected}])

    def test_on_demand_and_wallet_only(self):
        self.assertEqual(self.fetch({"onDemandUsed": {"val": 5}, "onDemandCap": {"val": 20}}),
                         [{"label": "Extra", "value": "75%"}])
        self.assertEqual(self.fetch({"prepaidBalance": {}}), [{"label": "USD", "value": "0.00"}])
        self.assertEqual(self.fetch({"creditUsagePercent": True, "prepaidBalance": {"val": 11}}),
                         [{"label": "USD", "value": "0.11"}])

    def test_unknown_is_never_synthesized_as_zero(self):
        for config in ({"currentPeriod": {"end": "2027-01-01"}}, {"creditUsagePercent": -1},
                       {"onDemandUsed": {"val": 0}, "onDemandCap": {"val": 0}},
                       *({"prepaidBalance": {"val": value}} for value in
                         (-1, True, "1.5", Decimal("1.5"), None, 2 ** 63)),
                       {"prepaidBalance": {"other": 0}}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                self.fetch(config)

    def test_rejects_other_credential_types_locally(self):
        read = Mock()
        for secret in ("xai-api-key", "Cookie: sid=123", "token=XXX", "unsafe\nheader", ""):
            with self.subTest(secret=secret), self.assertRaises(ValueError):
                provider_grok.fetch("grok", secret, read)
        read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
