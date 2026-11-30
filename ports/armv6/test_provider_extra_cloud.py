import json
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import UUID

import provider_extra_cloud as cloud
import receive

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
ARN = "arn:aws:budgets::123456789012:budget/Bedrock%20Team"
IAM = {"Version": 1, "AccessKeyId": "AKIA" + "A" * 16, "SecretAccessKey": "X" * 40}
STS = {**IAM, "AccessKeyId": "ASIA" + "A" * 16, "SessionToken": "fake-session-token", "Expiration": "2099-01-01T00:00:00Z"}


def budget():
    return {"BudgetName": "Bedrock Team", "BudgetType": "COST", "TimeUnit": "MONTHLY",
            "FilterExpression": {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"]}},
            "TimePeriod": {"Start": 1750000000, "End": 2000000000},
            "BudgetLimit": {"Amount": "200", "Unit": "USD"},
            "CalculatedSpend": {"ActualSpend": {"Amount": "10.23", "Unit": "USD"},
                                "ForecastedSpend": {"Amount": "101.42", "Unit": "USD"}}}


def item(tier, left, total=200):
    return {"SeatType": tier, "SeatRemainingCredits": left, "SeatCredits": total}


class CloudReports(unittest.TestCase):
    def setUp(self):
        self.clock = self.enterContext(patch.object(cloud, "datetime", wraps=datetime))
        self.clock.now.return_value = NOW

    def validate_feed(self, provider, metrics):
        record = {"id": provider, "source": "api", "last_success": 100, "status": "ok", "metrics": metrics}
        receive.decode(json.dumps({"version": 1, "updated_at": 100, "services": [record]}).encode())

    def test_ali_reports_actual_seat_credits_and_uses_regional_acs3(self):
        read = Mock(return_value={"Success": True, "Data": {"Items": [item("max", 0), item("standard", Decimal("7.5"))]}})
        with patch.object(cloud, "uuid4", return_value=UUID(int=0)):
            metrics = cloud.fetch("alibabatokenplan", "ExampleCloudID", read, "synthetic-alibaba-key")
        self.assertEqual(metrics, [{"label": "Standard cr", "value": "7.5"}, {"label": "Max cr", "value": "0"}])
        self.validate_feed("alibabatokenplan", metrics)
        req = read.call_args.args[0]
        self.assertEqual(req.full_url, "https://modelstudio.ap-southeast-1.aliyuncs.com/tokenplan/subscription/stats")
        self.assertEqual(req.get_method(), "GET")
        self.assertTrue(req.get_header("Authorization").endswith("Signature=244243bb89759f73901d75905896be789c27e0b88d2ade72e4b5a10534530c52"))
        self.assertNotIn("synthetic-alibaba-key", str(req.header_items()))
        cloud.fetch("alibabatokenplan", "cn:ExampleCloudID", read, "synthetic-alibaba-key")
        self.assertEqual(read.call_args.args[0].host, "modelstudio.cn-beijing.aliyuncs.com")

    def test_ali_rejects_invalid_seats_and_untrusted_regions(self):
        for bad in ([], [item("standard", -1)], [item("standard", 201)], [item("pro", 1), item("pro", 2)],
                    [item("future", 1)], [{"SeatType": "pro", "SeatCredits": 8}]):
            with self.subTest(rows=bad), self.assertRaises((ValueError, KeyError)):
                cloud.fetch("alibabatokenplan", "ExampleCloudID", lambda req: {"Success": True, "Data": {"Items": bad}}, "key")
        with self.assertRaises(ValueError):
            cloud.fetch("alibabatokenplan", "external.example:ExampleCloudID", self.fail, "key")

    def test_bedrock_signed_read_reports_actual_cost_and_limit(self):
        read = Mock(return_value={"Budget": budget()})
        metrics = cloud.fetch("bedrock", ARN, read, json.dumps(IAM))
        self.assertEqual(metrics, [{"label": "MTD USD", "value": "10.23"}, {"label": "Budget", "value": "200.00"}])
        self.validate_feed("bedrock", metrics)
        req = read.call_args.args[0]
        self.assertEqual(req.full_url, "https://budgets.amazonaws.com/")
        self.assertEqual(req.get_header("X-amz-target"), "AWSBudgetServiceGateway.DescribeBudget")
        self.assertEqual(json.loads(req.data), {"AccountId": "123456789012", "BudgetName": "Bedrock Team", "ShowFilterExpression": True})
        self.assertTrue(req.get_header("Authorization").endswith("Signature=6bad8ecc5266ea1a7d2f505ba4f1f8e72b0360d73afe16f16e00fc383ccb7608"))
        self.assertNotIn(IAM["SecretAccessKey"], repr(req.header_items()) + str(req.data))
        cloud.fetch("bedrock", ARN, read, json.dumps(STS))
        self.assertEqual(read.call_args.args[0].get_header("X-amz-security-token"), STS["SessionToken"])
        self.assertIn(";x-amz-security-token;", read.call_args.args[0].get_header("Authorization"))

    def test_requires_service_filtered_monthly_cost_for_selected_budget(self):
        b = budget()
        b.pop("FilterExpression")
        b["CostFilters"] = {"Service": ["Amazon Bedrock"]}
        cloud.fetch("bedrock", ARN, lambda req: {"Budget": b}, json.dumps(IAM))
        for changed in ({"CostFilters": {}}, {"BudgetName": "Other"}, {"TimeUnit": "DAILY"}, {"BudgetType": "USAGE"},
                        {"CostFilters": {"Service": ["Amazon Bedrock", "AmazonS3"]}},
                        {"FilterExpression": {"Not": {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"]}}}},
                        {"FilterExpression": {"Dimensions": {"Key": "SERVICE", "Values": ["Amazon Bedrock"], "MatchOptions": ["ABSENT"]}}},
                        {"CalculatedSpend": {}}, {"TimePeriod": {"Start": 100, "End": 200}}):
            with self.subTest(data=changed), self.assertRaises((ValueError, KeyError)):
                cloud.fetch("bedrock", ARN, lambda req: {"Budget": b | changed}, json.dumps(IAM))
        with self.assertRaises(ValueError):
            cloud.fetch("bedrock", "https://not-aws.invalid", self.fail, json.dumps(IAM))

    def test_only_process_credentials_preserved_and_expired_sts_is_not_sent(self):
        self.assertEqual(json.loads(cloud.budget_credentials(json.dumps(STS, indent=2))), STS)
        for data in (IAM | {"Version": True}, IAM | {"role_arn": "anything"}, IAM | {"SessionToken": "..."}, STS | {"SessionToken": "x\ny"},
                     STS | {"Expiration": "2023-01-01T00:00:00Z"}, STS | {"Expiration": "not a date"},
                     STS | {"Expiration": "2026-01-01"}, {k: v for k, v in STS.items() if k != "SessionToken"}):
            with self.subTest(case=tuple(data)), self.assertRaises(ValueError):
                cloud.fetch("bedrock", ARN, self.fail, json.dumps(data))
        for text in ("null", "[1]", '{"Version":1,"Version":1}'):
            with self.assertRaises(ValueError):
                cloud.budget_credentials(text)


if __name__ == "__main__":
    unittest.main()
