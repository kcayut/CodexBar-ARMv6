import json
import unittest
from datetime import date
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from provider_org_usage import fetch


class OrganizationUsageTests(unittest.TestCase):
    def test_invalid_scope_or_credential_never_sends_a_request(self):
        read = Mock()
        for provider in ("windsurf", "coderabbit"):
            for secret, scope in (("", None), (False, None), ("a b", None), ("unsafe\nheader", None),
                                  ("example", "another org"), ("example", 1), ("中文", None), ("x" * 16385, None)):
                with self.assertRaises(ValueError):
                    fetch(provider, secret, read, scope)
        read.assert_not_called()

    def test_windsurf_reads_only_current_cycle_usage_and_seat_allocation(self):
        read = Mock(return_value={"addOnCreditsAvailable": 10000, "addOnCreditsUsed": 3500, "numSeats": 50,
                                  "promptCreditsPerSeat": 500})
        self.assertEqual(fetch("windsurf", "test-key", read), [{"label": "Add-on used", "value": "3500"},
                                                               {"label": "Cr/seat", "value": "500"}])
        req, = read.call_args.args
        self.assertEqual(req.full_url, "https://server.codeium.com/api/v1/GetTeamCreditBalance")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data), {"service_key": "test-key"})
        self.assertEqual(read.call_count, 1)
        self.assertEqual(fetch("windsurf", "k", lambda _: {"addOnCreditsUsed": 0}), [{"label": "Add-on used", "value": "0"}])
        for val in (True, None, -1, "7"):
            with self.assertRaises(ValueError):
                fetch("windsurf", "k", lambda _: {"addOnCreditsUsed": val, "promptCreditsPerSeat": 500})

    def test_coderabbit_complete_pages_dates_and_deduplication(self):
        a, b = {"pr_url": "https://example.org/repo/pull/1"}, {"pr_url": "https://example.org/repo/pull/2"}
        read = Mock(side_effect=[{"data":[a], "next_cursor":"a/b?"}, {"data":[a,b], "next_cursor":None}])
        self.assertEqual(fetch("coderabbit", "key", read), [{"label": "7d review PRs", "value": "2"}])
        for i, call in enumerate(read.call_args_list):
            req, = call.args
            url = urlsplit(req.full_url)
            self.assertEqual((req.get_method(), url.netloc, url.path), ("GET", "api.coderabbit.ai", "/v1/metrics/reviews"))
            self.assertEqual(req.get_header("X-coderabbitai-api-key"), "key")
            params = parse_qs(url.query)
            start, end = (date.fromisoformat(params[field][0]) for field in ("start_date", "end_date"))
            self.assertEqual((end - start).days, 6)
            self.assertEqual(params["status"], ["all"])
            self.assertEqual(params.get("cursor"), ["a/b?"] if i else None)

    def test_coderabbit_zero_and_incomplete_reports(self):
        self.assertEqual(fetch("coderabbit", "k", lambda _: {"data":[]}), [{"label": "7d review PRs", "value": "0"}])
        row = {"pr_url": "https://example.org/repo/pull/1"}
        for page in ({"data":"no records"}, {"data":[{}]}, {"data":[{"pr_url":42}]},
                     {"data":[row]*100}, {"data":[row], "next_cursor":"same"}):
            with self.assertRaises((KeyError, ValueError)):
                fetch("coderabbit", "k", lambda _: page)


if __name__ == "__main__":
    unittest.main()
