import unittest
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, unquote, urlsplit

import provider_azure as reader


RESOURCE = ("/subscriptions/12345678-abcd-4000-8000-123456789abc/resourceGroups/AI-研究(2)"
            "/providers/Microsoft.CognitiveServices/accounts/ai-east")


def azure_fixture(request):
    url = urlsplit(request.full_url)
    query = parse_qs(url.query)
    start = query["timespan"][0].split("/")[0]
    metric = {"id": RESOURCE + "/providers/Microsoft.Insights/metrics/TokenTransaction",
              "name": {"value": "TokenTransaction"}, "unit": "Count", "errorCode": "Success",
              "timeseries": [{"metadatavalues": [], "data": [{"timeStamp": start, "total": 8173}]}]}
    return {"timespan": query["timespan"][0], "value": [metric]}


class AzureUsage(unittest.TestCase):
    def test_exact_resource_and_window(self):
        for expected in (0, 8173):
            def read(request):
                self.assertEqual(request.get_method(), "GET")
                self.assertEqual(request.get_header("Authorization"), "Bearer fixture-token")
                url = urlsplit(request.full_url)
                self.assertEqual((url.scheme, url.netloc), ("https", "management.azure.com"))
                self.assertEqual(unquote(url.path), RESOURCE + "/providers/Microsoft.Insights/metrics")
                params = parse_qs(url.query)
                self.assertEqual(params["metricnamespace"], ["Microsoft.CognitiveServices/accounts"])
                self.assertEqual(params["metricnames"], ["TokenTransaction"])
                self.assertEqual(params["aggregation"], ["Total"])
                self.assertEqual(params["interval"], ["FULL"])
                start, end = (datetime.fromisoformat(x.replace("Z", "+00:00")) for x in params["timespan"][0].split("/"))
                self.assertEqual(end - start, timedelta(days=1))
                data = azure_fixture(request)
                data["value"][0]["timeseries"][0]["data"][0]["total"] = expected
                return data
            self.assertEqual(reader.fetch("azureopenai", "fixture-token", read, RESOURCE),
                             [{"label": "24h used tokens", "value": str(expected)}])

    def test_invalid_resource_never_uses_network(self):
        examples = (None, "", "https://management.azure.com"+RESOURCE, "//example.com"+RESOURCE, RESOURCE+"/metrics",
                    RESOURCE+"?name=x", RESOURCE+"#credential", RESOURCE+"%0a", RESOURCE+"\\",
                    RESOURCE.replace("AI-研究(2)", "%2f.."), RESOURCE.replace("AI-研究(2)", ".."),
                    RESOURCE.replace("AI-研究(2)", "a/b"), RESOURCE.replace("AI-研究(2)", "组?"),
                    RESOURCE.replace("Microsoft.CognitiveServices", "Microsoft.Storage"), RESOURCE.replace("ai-east", "-invalid"),
                    RESOURCE.replace("ai-east", "a"), RESOURCE.replace("12345678-", "bad-"))
        for scope in examples:
            with self.subTest(scope=scope), self.assertRaises(ValueError):
                reader.fetch("azureopenai", "fixture-token", lambda req: self.fail("network"), scope)

    def test_rejects_incomplete_or_wrong_measurement(self):
        for status in ("empty", "empty-series", "mixed-series", "missing-total", "wrong-window", "wrong-point",
                       "wrong-unit", "wrong-resource", "wrong-metric", "error", "dimension", "nan", "bool", "fraction", "negative"):
            def read(req):
                data = azure_fixture(req)
                metric = data["value"][0]
                series = metric["timeseries"][0]
                point = series["data"][0]
                if status == "empty":
                    data["value"] = []
                elif status == "empty-series":
                    metric["timeseries"] = []
                elif status == "mixed-series":
                    metric["timeseries"].append(deepcopy(series))
                elif status == "missing-total":
                    del point["total"]
                elif status == "wrong-window":
                    data["timespan"] = "2000-01-01T00:00:00Z/2000-01-02T00:00:00Z"
                elif status == "wrong-point":
                    point["timeStamp"] = "2000-01-01T00:00:00Z"
                elif status == "wrong-unit":
                    metric["unit"] = "Bytes"
                elif status == "wrong-resource":
                    metric["id"] = metric["id"].replace("ai-east", "ai-west")
                elif status == "wrong-metric":
                    metric["name"]["value"] = "GeneratedTokens"
                elif status == "error":
                    metric["errorCode"] = "InvalidSamplingType"
                elif status == "dimension":
                    series["metadatavalues"] = [{"name": "Deployment", "value": "only-one"}]
                else:
                    point["total"] = {"nan": "NaN", "bool": True, "fraction": Decimal(".1"), "negative": -1}[status]
                return data
            with self.subTest(status=status), self.assertRaises((ValueError, KeyError)):
                reader.fetch("azureopenai", "fixture-token", read, RESOURCE)


class MistralBudget(unittest.TestCase):
    def fetch_limits(self, completion, currency="EUR"):
        def read(req):
            self.assertEqual(req.full_url, "https://api.mistral.ai/v1/admin/spend-limit")
            self.assertEqual(req.get_method(), "GET")
            self.assertEqual(req.get_header("X-api-key"), "fixture-admin")
            self.assertIsNone(req.data)
            return {"limits": {"currency": currency, "completion": completion}}
        return reader.fetch("mistral", "fixture-admin", read)

    def test_budget_and_used_in_original_currency(self):
        used = {"usage_limit": 10, "usage": 1, "total_usage": Decimal("1.23"), "monthly_limit_reached": False}
        self.assertEqual(self.fetch_limits(used),
                         [{"label": "Month left", "value": "88%"}, {"label": "MTD EUR", "value": "1.23"}])
        self.assertEqual(self.fetch_limits(dict(used, no_monthly_limit=True), "USD"), [{"label": "MTD USD", "value": "1.23"}])
        self.assertEqual(self.fetch_limits(dict(used, monthly_limit_reached=True))[0]["value"], "0%")
        self.assertEqual(self.fetch_limits(dict(used, total_usage=0))[0]["value"], "100%")

    def test_missing_parts_are_never_converted_to_zero(self):
        status = {"monthly_limit_reached": False}
        self.assertEqual(self.fetch_limits(dict(status, usage_limit=None, total_usage=20)), [{"label": "MTD EUR", "value": "20"}])
        for bad in (status, dict(status, total_usage=None, usage_limit=10), dict(status, total_usage=-1),
                    dict(status, total_usage=True), dict(status, no_monthly_limit="false", total_usage=1),
                    dict(status, no_monthly_limit=True, monthly_limit_reached=True)):
            with self.subTest(bad=bad), self.assertRaises((ValueError, KeyError)):
                self.fetch_limits(bad)
        with self.assertRaises(ValueError):
            self.fetch_limits(dict(status, total_usage=2), "not a currency")
        with self.assertRaises(ValueError):
            reader.fetch("mistral", "fixture-admin", lambda req: self.fail("network"), "//untrusted.example")
