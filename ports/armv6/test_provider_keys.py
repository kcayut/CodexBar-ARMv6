"""Examples reduced to the quota fields read by the pinned CodexBar providers."""

from decimal import Decimal
import json
import re
import unittest
from urllib.parse import urlsplit

import provider_keys as api
import receive
from provider_catalog import panel_source


CASES = {
    "aiand": ({"current": {"requests": 192, "input_tokens": 5200, "output_tokens": 1300}}, "Req 30d", "192"),
    "warp": (
        {"data": {"local": {"total_credits_spent": "2.38"}, "cloud": {"total_credits_spent": "0.17"}}},
        "Used cr 1d",
        "2.55",
    ),
    "devin": ({"total_acus": "25.5", "consumption_by_date": []}, "Used ACU 30d", "25.5"),
    "groq": (
        {
            "status": "success",
            "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1800000000, "1.125"]}]},
        },
        "Used RPM",
        "67.5",
    ),
    "alibaba": (
        {"data": {"codingPlanQuotaInfo": {"per5HourUsedQuota": 52, "per5HourTotalQuota": 1000}}, "status_code": 0},
        "5h",
        "95%",
    ),
    "aerostack": ({"usage": {"ai_tokens": {"used": 15, "limit": 1200}}}, "Tokens", "1185"),
    "aixy": (
        {
            "object": "key.usage",
            "currency": "USD",
            "budgets": [],
            "usage": {"window": "7d", "requests": 62, "total_tokens": 4500},
        },
        "Requests",
        "62",
    ),
    "clawrouter": ({"budget": {"configured": True, "remainingMicros": 3450000}}, "Cap USD", "3.45"),
    "commandcode": ({"credits": {"monthlyCredits": 7, "purchasedCredits": 3}}, "Plan USD", "7.00"),
    "deepgram": ({"balances": [{"balance_id": "b", "amount": "1.25", "units": "usd"}]}, "USD", "1.25"),
    "exa": ({"credits_usd": Decimal("27.03")}, "USD", "27.03"),
    "futureagi": (
        {
            "status": True,
            "result": {
                "billing_period_start": "2026-02-01",
                "billing_period_end": "2026-03-01",
                "dimensions": [{"key": "ai_credits", "current_usage": 8, "free_allowance": 21}],
            },
        },
        "Credits",
        "13",
    ),
    "ibmbob": (
        {
            "instances": [
                {
                    "instance_id": "i",
                    "user_id": "u",
                    "region_domain": "us-east.bob.ibm.com",
                    "teams": [{"id": "team"}],
                }
            ]
        },
        "Month",
        "75%",
    ),
    "abliteration": ({"total_credits": 11, "total_usage": 1}, "USD", "10.00"),
    "atlascloud": (
        {"object": "balance", "scope": "account", "available": {"currency": "usd", "value": "-2.45"}},
        "USD",
        "-2.45",
    ),
    "chatbox": ({"data": {"unified_token_usage": 10, "unified_token_limit": 51}}, "Tokens", "41"),
    "chutes": ({"monthly": {"used": 25, "limit": 100}}, "Month", "75%"),
    "clinepass": ({"success": True, "data": {"limits": [{"type": "five_hour", "percentUsed": 24}]}}, "5h", "76%"),
    "codebuff": ({"remainingBalance": 12}, "Credits", "12"),
    "cosmic": (
        {"usage": {"ai": {"input_tokens": 10}}, "plan_info": {"ai_tokens": {"max_input": "2k"}}},
        "Input",
        "1990",
    ),
    "deepinfra": ({"stripe_balance": -15, "recent": 2}, "USD", "13.00"),
    "devpass": ({"data": {"devPlan": "pro", "devPlanCreditsRemaining": "30"}}, "USD", "30.00"),
    "elevenlabs": ({"character_count": 5, "character_limit": 100}, "Chars", "95"),
    "factory": (
        {"usesTokenRateLimitsBilling": True, "limits": {"standard": {"fiveHour": {"usedPercent": 36}}}},
        "5h",
        "64%",
    ),
    "fal": ({"credits": {"current_balance": "5.56", "currency": "EUR"}}, "EUR", "5.56"),
    "fireworks": (
        {"lineItems": [{"totalCost": {"currencyCode": "USD", "units": "2", "nanos": 500000000}}]},
        "30d USD",
        "2.50",
    ),
    "flora": ({"available_cost": 3, "currency": "USD"}, "USD", "3.00"),
    "gitkraken": ({"data": {"limit": 105, "used": 5}}, "Week cr", "100"),
    "huggingface": (
        {"usage": {"inferenceProviders": {"usedNanoUsd": 2 * 10**9, "includedNanoUsd": 10**9}}},
        "MTD USD",
        "1.00",
    ),
    "hyper": ({"balance": 17}, "HC", "17"),
    "kilo": ([{"result": {"data": {"json": {"creditBlocks": [{"balance_mUsd": 6250000}]}}}}], "USD", "6.25"),
    "kimi": ({"usages": {"limit_7d": {"used_ratio": Decimal("0.4")}}}, "7d", "60%"),
    "linkup": ({"balance": Decimal("4.73")}, "USD", "4.73"),
    "minimax": (
        {
            "base_resp": {"status_code": 0},
            "model_remains": [{"current_interval_usage_count": 30, "current_interval_total_count": 100}],
        },
        "5h",
        "30%",
    ),
    "moonshot": ({"code": 0, "status": True, "data": {"available_balance": 3}}, "USD", "3.00"),
    "munito": ({"periods": [{"period": "day", "limit_usd": 100, "spent_usd": 10}]}, "Day USD", "90.00"),
    "neuralwatt": ({"balance": {"credits_remaining_usd": 1}}, "USD", "1.00"),
    "ollama": ({"included": {"balance_usd": "0.25"}, "purchased": {"balance_usd": 0}}, "Plan USD", "0.25"),
    "poe": ({"current_point_balance": 2610}, "Points", "2610"),
    "sailresearch": (
        {
            "object": "usage.summary",
            "available": True,
            "balance_unavailable": False,
            "has_metronome_customer": True,
            "balance": 111,
        },
        "USD",
        "1.11",
    ),
    "siliconflow": ({"code": 20000, "status": True, "data": {"totalBalance": "7.8"}}, "USD", "7.80"),
    "sofya": ({"plan_credits": 15, "purchased_credits": 5}, "Plan cr", "15"),
    "soniox": ({"invoice_billing_enabled": False, "available_balance_usd": Decimal("2.80")}, "USD", "2.80"),
    "synthetic": ({"data": {"planWeeklyLimit": {"percentRemaining": Decimal("0.52")}}}, "7d", "1%"),
    "tavily": (
        {"account": {"plan_limit": 100, "plan_usage": 35}, "key": {"limit": None, "usage": 2}},
        "Plan cr",
        "65",
    ),
    "tripo": ({"code": 0, "data": {"balance": 10, "frozen": 3}}, "Credits", "10"),
    "v0": ({"billingType": "token", "data": {"balance": {"total": 100, "remaining": 51}}}, "Plan", "51%"),
    "venice": ({"canConsume": True, "balances": {"usd": 10, "diem": 3}}, "USD", "10.00"),
    "vercel": ({"balance": "2.35"}, "USD", "2.35"),
    "xai": ({"total": {"val": "-5533"}}, "USD", "55.33"),
    "xkiro": ({"object": "usage", "free_tokens": {"remaining": 30}}, "Tokens", "30"),
    "zai": (
        {
            "code": 200,
            "success": True,
            "data": {"limits": [{"type": "TOKENS_LIMIT", "unit": 3, "number": 5, "percentage": 30}]},
        },
        "5h",
        "70%",
    ),
    "zenmux": (
        {
            "success": True,
            "data": {"quota_5_hour": {"usage_percentage": Decimal(".3")}, "quota_7_day": {"usage_percentage": 1}},
        },
        "5h",
        "70%",
    ),
}

SCOPES = {
    "cosmic": "p1",
    "flora": "ws_abc",
    "fireworks": "an-account",
    "xai": "my_team",
    "deepgram": "proj",
    "futureagi": "secret+example",
    **{k: "intl" for k in ("moonshot", "siliconflow", "kimi", "minimax", "zai", "alibaba")},
}


class ProviderKeysTests(unittest.TestCase):
    def test_each_fixed_reader_reports_real_fields_and_rejects_missing_or_error_payloads(self):
        self.assertEqual(set(CASES), set(api.PROVIDERS))
        for provider, (body, label, value) in CASES.items():
            with self.subTest(provider=provider):
                requests = []

                def read(request):
                    self.assertEqual(urlsplit(request.full_url).scheme, "https")
                    self.assertNotIn("credential-FIXTURE", request.full_url)
                    self.assertEqual(
                        request.get_method(), "POST" if provider in ("alibaba", "codebuff") else "GET"
                    )
                    if provider == "codebuff":
                        self.assertTrue(json.loads(request.data)["fingerprintId"])
                    if provider == "alibaba":
                        self.assertEqual(
                            json.loads(request.data)["queryCodingPlanInstanceInfoRequest"]["commodityCode"],
                            "sfm_codingplan_public_intl",
                        )
                    self.assertTrue(any("credential-FIXTURE" in v for _, v in request.header_items()))
                    if provider == "futureagi":
                        self.assertIn(("X-secret-key", "secret+example"), request.header_items())
                        self.assertNotIn("secret+example", request.full_url)
                    requests.append(request)
                    if provider == "ibmbob" and "/teams/" in request.full_url:
                        return {"usage": 25, "budget_limit": 100}
                    return body

                result = api.fetch(provider, "credential-FIXTURE", read, SCOPES.get(provider))
                self.assertEqual(result[0], {"label": label, "value": value})
                self.assertTrue(1 <= len(result) <= 3)
                ident, source = panel_source(provider)
                summary = {
                    "version": 1,
                    "updated_at": 100,
                    "services": [
                        {"id": ident, "source": source, "status": "ok", "last_success": 100, "metrics": result}
                    ],
                }
                self.assertEqual(receive.decode(json.dumps(summary).encode()), summary)
                failed = {"error": "failed"}
                if isinstance(body, list):
                    failed = [dict(body[0], error="failed")]
                else:
                    failed.update(body)
                for bad in ({}, [], failed):
                    with self.assertRaises((KeyError, ValueError, TypeError)):
                        api.fetch(provider, "credential-FIXTURE", lambda _: bad, SCOPES.get(provider))

    def test_scope_cannot_redirect_a_secret(self):
        for p in set(SCOPES) - {"futureagi"}:
            with self.subTest(p):
                with self.assertRaises(ValueError):
                    api.fetch(p, "dummy", self.fail, "https://outside.invalid")
        for bad in ("", "secret\nevil", "a b", "z" * 16385):
            with self.assertRaises(ValueError):
                api.fetch("xai", bad, self.fail, "team")
        observed = []

        def regional(req):
            observed.append(urlsplit(req.full_url).hostname)
            return CASES["moonshot"][0]

        self.assertEqual(api.fetch("moonshot", "dummy", regional, "cn")[0]["label"], "CNY")
        self.assertEqual(observed, ["api.moonshot.cn"])

    def test_all_provider_instructions_have_english_copy(self):
        for provider, info in api.PROVIDERS.items():
            with self.subTest(provider):
                guide = api.SETUP_GUIDES[provider]
                text = [
                    info["hint"],
                    info["credential"],
                    info.get("scope_label", ""),
                    info.get("scope_hint", ""),
                    guide["entry"][0],
                    *guide["steps"],
                    *(label for label, _url in guide["docs"]),
                ]
                for item in text:
                    self.assertIsNone(re.search(r"[\u3400-\u9fff]", api.ENGLISH.get(item, item)))

    def test_bob_rejects_untrusted_regional_host_and_duplicate_budgets(self):
        for host in ("outside.invalid", "api.bob.ibm.com.evil.invalid", "bob.ibm.com/actions", "a@bob.ibm.com"):
            calls = []

            def read(request):
                calls.append(request)
                return {
                    "instances": [
                        {"instance_id": "i", "user_id": "u", "region_domain": host, "teams": [{"id": "x"}]}
                    ]
                }

            with self.assertRaises(ValueError):
                api.fetch("ibmbob", "example", read)
            self.assertEqual(len(calls), 1)

        def duplicate(_):
            return {"balances": [{"balance_id": "same", "amount": 3, "units": "USD"}] * 2}

        with self.assertRaises(ValueError):
            api.fetch("deepgram", "example", duplicate, "project")

    def test_preserves_zero_debt_and_invoice_billing(self):
        self.assertEqual(api.fetch("linkup", "dummy", lambda _: {"balance": 0})[0]["value"], "0.00")
        self.assertEqual(
            api.fetch("deepinfra", "dummy", lambda _: {"stripe_balance": 3, "recent": 1})[0]["value"], "-4.00"
        )
        responses = iter(({"invoice_billing_enabled": True, "available_balance_usd": 0}, {"usage_usd": 12}))
        self.assertEqual(
            api.fetch("soniox", "dummy", lambda _: next(responses)), [{"label": "MTD USD", "value": "12.00"}]
        )
        for invalid in (True, None, "NaN", "1e9999", "4/credential-FAKE"):
            with self.assertRaises(ValueError):
                api.fetch("linkup", "dummy", lambda _: {"balance": invalid})
