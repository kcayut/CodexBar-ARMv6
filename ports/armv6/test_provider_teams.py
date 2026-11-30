import base64
import json
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch

import provider_teams as teams


class TeamReportsTests(unittest.TestCase):
    def test_cursor_sums_all_members_uses_fractional_cents_and_never_adds_included_usage(self):
        payloads = []
        def read(req):
            self.assertEqual(req.full_url, "https://api.cursor.com/teams/spend")
            self.assertEqual(req.get_header("Authorization"), "Basic " + base64.b64encode(b"fixture:").decode())
            data = json.loads(req.data)
            payloads.append(data)
            page = data["page"]
            return {"teamMemberSpend": [{"userId": str(page), "spendCents": Decimal("10.31"), "overallSpendCents": 900}],
                    "subscriptionCycleStart": 1708992000000, "totalMembers": 2, "totalPages": 2}
        self.assertEqual(teams.fetch("cursor", "fixture", read), [{"label":"On-demand USD","value":"0.21"}])
        self.assertEqual([p["page"] for p in payloads], [1, 2])
        self.assertEqual(teams.fetch("cursor", "fixture", lambda req: {
            "teamMemberSpend": [], "subscriptionCycleStart": 1, "totalMembers": 0, "totalPages": 0})[0]["value"], "0.00")

    def test_cursor_rejects_truncated_duplicate_and_mixed_billing_cycles(self):
        for override in ({"totalMembers": 3}, {"subscriptionCycleStart": 2},
                         {"teamMemberSpend": []}, {"teamMemberSpend": [{"userId":"a","spendCents":12}]}):
            def read(req):
                page = json.loads(req.data)["page"]
                base = {"teamMemberSpend":[{"userId":"a" if page == 1 else "b","spendCents":22}],
                        "subscriptionCycleStart":1,"totalMembers":2,"totalPages":2}
                return base if page == 1 else base | override
            with self.subTest(override=override), self.assertRaises(ValueError):
                teams.fetch("cursor", "fixture", read)

    def test_anthropic_beta_costs_use_fractional_minor_units_and_pagination(self):
        now = 1788220800  # UTC midnight.
        start = now - 30*86400
        def read(req):
            parts = urlsplit(req.full_url)
            self.assertEqual((parts.netloc, parts.path), ("api.anthropic.com", "/v1/organizations/analytics/cost"))
            self.assertEqual(req.get_header("Anthropic-version"), "2026-10-21")
            self.assertEqual(req.get_header("Anthropic-beta"), "analytics-usage-cost-2026-08-24")
            self.assertEqual(req.get_header("Authorization"), "Bearer fixture")
            q = parse_qs(parts.query)
            self.assertEqual(q["starting_at"], [teams._utc(start)])
            self.assertEqual(q["ending_at"], [teams._utc(now)])
            second = "page" in q
            day = start + 86400 if second else start
            return {"data":[{"cost":{"amount":"123.46","currency":"USD","list_amount":"9000"},
                             "starting_at":teams._utc(day),"ending_at":teams._utc(day+86400)}],
                    "has_more":not second, "next_page":None if second else "next"}
        with patch.object(teams.time, "time", return_value=now + 1800):
            self.assertEqual(teams.fetch("claudeplatform", "fixture", read), [{"label":"30d cost USD","value":"2.47"}])
            for malformed in ({"data":[]}, {"data":[],"has_more":True,"next_page":None},
                              {"data":[],"has_more":True,"next_page":"repeated"}):
                with self.subTest(malformed=malformed), self.assertRaises((ValueError, KeyError)):
                    teams.fetch("claudeplatform", "fixture", lambda _: malformed)

    def test_perplexity_only_complete_org_credits_and_no_member_breakdowns(self):
        now = 1788220800
        days = list(range(now-7*86400, now, 86400))
        def read(req):
            parts = urlsplit(req.full_url)
            self.assertEqual(parts.netloc, "api.perplexity.ai")
            self.assertEqual(parts.path, "/v1/analytics/computer/usage")
            q = parse_qs(parts.query)
            self.assertEqual(q["dataset"], ["credit_usage"])
            self.assertNotIn("user_email", q)
            return {"data":[{"start_time":d,"end_time":d + 86400,"count":10,
                             "by_categories":{"Model":[{"count":350}]}} for d in days],
                    "has_more":False,"next_page":None}
        with patch.object(teams.time, "time", return_value=now + 1):
            self.assertEqual(teams.fetch("perplexity","fixture",read), [{"label":"7d used credits","value":"70"}])
            days.pop()
            with self.assertRaises(ValueError):
                teams.fetch("perplexity","fixture",read)
            days.append(days[-1])
            with self.assertRaises(ValueError):
                teams.fetch("perplexity","fixture",read)
        for key in teams.PROVIDERS:
            with self.assertRaises(ValueError):
                teams.fetch(key, "fixture\nprivate", lambda _: self.fail("invalid key used"))


if __name__ == "__main__":
    unittest.main()
