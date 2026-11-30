"""Read-only Alibaba Cloud Team Token Plan and AWS Bedrock budget reports."""
import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote
from urllib.request import Request
from uuid import uuid4

if __package__:
    from .provider_keys import nonnegative, number, row
    from .receive import unique_keys
else:
    from provider_keys import nonnegative, number, row
    from receive import unique_keys


ALI_KEY = "RAM 使用者的 AccessKey ID"
ALI_HINT = "依 Standard、Pro、Max 席別顯示團隊本期剩餘 Credits。個人版仍可在官網查看。"
ALI_SECRET = "填入這個 RAM 使用者對應的 AccessKey Secret。"
AWS_ARN = "Bedrock 月預算的 AWS ARN"
AWS_HINT = "顯示指定預算涵蓋的本月實際費用和預算上限。AWS 可能每天只更新幾次。"
AWS_SECRET = "貼上 AWS CLI process 格式的憑證 JSON。使用臨時角色時請保留 SessionToken 和 Expiration，到期後需重新授權。"
AWS_FILTER = "請選擇只以 Amazon Bedrock 服務篩選的每月費用預算"
AWS_EXPIRED = "AWS 臨時憑證已到期，請更換憑證"
PROVIDERS = {
    "alibabatokenplan": {"name": "Alibaba Token Plan", "credential": ALI_KEY, "hint": ALI_HINT,
                         "scope_label": "AccessKey Secret", "scope_hint": ALI_SECRET, "scope_secret": True},
    "bedrock": {"name": "AWS Bedrock", "credential": AWS_ARN, "hint": AWS_HINT,
                "scope_label": "AWS credentials JSON", "scope_hint": AWS_SECRET, "scope_secret": True, "scope_json": True},
}
ENGLISH = {
    ALI_KEY: "RAM user AccessKey ID", ALI_HINT: "Remaining Team credits this cycle by Standard, Pro, and Max seat group. Personal plans can be checked in the console.",
    ALI_SECRET: "Enter the AccessKey Secret paired with this RAM user's AccessKey ID.",
    AWS_ARN: "AWS ARN of the monthly Bedrock budget", AWS_HINT: "Actual spend and limit for this month's selected budget. AWS may update it just a few times per day.",
    AWS_SECRET: "Paste AWS CLI process-format credentials JSON. For temporary roles include SessionToken and Expiration and renew after expiry.",
    AWS_FILTER: "Choose a monthly cost budget filtered only by Amazon Bedrock service",
    AWS_EXPIRED: "AWS temporary credentials expired. Replace the credentials.",
}
SETUP_GUIDES = {
    "alibabatokenplan": {
        "entry": (("開啟阿里雲 RAM", "Open Alibaba Cloud RAM"), "https://ram.console.aliyun.com/"),
        "steps": (
            ("確認已訂閱 Token Plan 團隊版，以專用 RAM 使用者授予 GetSubscriptionStats 唯讀操作。可參考 AliyunTokenPlanReadOnlyAccess 權限。",
             "For a Team Token Plan, allow a dedicated RAM user to read GetSubscriptionStats. See the AliyunTokenPlanReadOnlyAccess policy."),
            ("將該使用者的 AccessKey ID 與 Secret 分別填入下方。預設查新加坡。北京方案請在 ID 前加 cn:。", "Enter the RAM user's AccessKey ID and Secret separately. Singapore is the default. Prefix the ID with cn: for the Beijing plan."),
        ),
        "docs": ((("新加坡席位點數 API", "Singapore seat credits API"), "https://www.alibabacloud.com/help/en/model-studio/get-subscription-stats"),
                 (("北京席位點數 API", "Beijing seat credits API"), "https://help.aliyun.com/zh/model-studio/get-subscription-stats")),
    },
    "bedrock": {
        "entry": (("開啟 AWS Budgets", "Open AWS Budgets"), "https://console.aws.amazon.com/billing/home#/budgets"),
        "steps": (
            ("選擇僅以 Service = Amazon Bedrock 篩選的每月 COST 預算。AWS Budgets 提供免費監控，Pi 只讀既有預算。", "Select an existing monthly COST budget filtered only by Service = Amazon Bedrock. AWS Budgets offers free monitoring and the Pi reads that budget."),
            ("在第一欄填入預算 ARN；名稱若含空白可用 %20。請將角色或 IAM 使用者的 budgets:ViewBudget 權限限制於此 ARN。", "Enter the budget ARN in the first field. Use %20 for spaces. Grant the role or IAM user budgets:ViewBudget scoped to this ARN."),
            ("在已授權 AWS CLI 的終端機執行 aws configure export-credentials --profile PROFILE --format process，將結果貼入第二欄。臨時憑證到期後需更換。", "In an authorized AWS CLI run aws configure export-credentials --profile PROFILE --format process and paste the result into the second field. Renew temporary credentials after expiry."),
        ),
        "docs": ((("AWS DescribeBudget", "AWS DescribeBudget"), "https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_budgets_DescribeBudget.html"),
                 (("AWS Budgets 定價", "AWS Budgets pricing"), "https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/"),
                 (("AWS CLI 憑證匯出", "AWS CLI credential export"), "https://docs.aws.amazon.com/cli/latest/reference/configure/export-credentials.html")),
    },
}


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _signed_headers(headers):
    names = sorted(headers)
    return "".join(name + ":" + headers[name] + "\n" for name in names), ";".join(names)


def _public_error(message):
    if __package__:
        from .providers import ProviderError
    else:
        from providers import ProviderError
    return ProviderError(message)


def _alibaba(key, secret, read):
    if not isinstance(key, str) or not re.fullmatch(r"(?:cn:)?[A-Za-z0-9]{8,128}", key):
        raise ValueError
    if not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,256}", secret):
        raise ValueError
    region = "cn-beijing" if key.startswith("cn:") else "ap-southeast-1"
    host = f"modelstudio.{region}.aliyuncs.com"
    path = "/tokenplan/subscription/stats"
    headers = {"host": host, "x-acs-action": "GetSubscriptionStats", "x-acs-version": "2026-02-10",
               "x-acs-content-sha256": _hash(b""), "x-acs-signature-nonce": uuid4().hex,
               "x-acs-date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    canonical, names = _signed_headers(headers)
    request_hash = _hash("\n".join(("GET", path, "", canonical, names, headers["x-acs-content-sha256"])).encode())
    signature = hmac.new(secret.encode("ascii"), ("ACS3-HMAC-SHA256\n" + request_hash).encode("ascii"), hashlib.sha256).hexdigest()
    headers["Authorization"] = f"ACS3-HMAC-SHA256 Credential={key.removeprefix('cn:')},SignedHeaders={names},Signature={signature}"
    data = read(Request("https://" + host + path, headers=headers))
    if data.get("Success") is not True:
        raise ValueError
    items = data["Data"]["Items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 3:
        raise ValueError
    credits = {}
    for item in items:
        tier = item["SeatType"]
        if tier not in ("standard", "pro", "max") or tier in credits:
            raise ValueError
        remaining = nonnegative(item["SeatRemainingCredits"])
        if remaining > nonnegative(item["SeatCredits"]):
            raise ValueError
        credits[tier] = remaining
    return [row(tier.title() + " cr", credits[tier]) for tier in ("standard", "pro", "max") if tier in credits]


def budget_credentials(scope):
    invalid = "請使用 AWS CLI process 格式的有效憑證 JSON"
    if not isinstance(scope, str) or not 1 <= len(scope) <= 16384:
        raise ValueError(invalid)
    try:
        data = json.loads(scope, object_pairs_hook=unique_keys)
    except (ValueError, RecursionError):
        raise ValueError(invalid) from None
    if (not isinstance(data, dict) or set(data) - {"Version", "AccessKeyId", "SecretAccessKey", "SessionToken", "Expiration"}
            or type(data.get("Version")) is not int or data["Version"] != 1
            or not isinstance(data.get("AccessKeyId"), str) or not re.fullmatch(r"(?:AKIA|ASIA)[A-Z0-9]{16}", data["AccessKeyId"])
            or not isinstance(data.get("SecretAccessKey"), str) or not re.fullmatch(r"[A-Za-z0-9/+=]{40}", data["SecretAccessKey"])):
        raise ValueError(invalid)
    if data["AccessKeyId"].startswith("ASIA"):
        if not isinstance(data.get("SessionToken"), str) or not re.fullmatch(r"[!-~]{1,15000}", data["SessionToken"]):
            raise ValueError(invalid)
        if "Expiration" in data:
            try:
                expiry = datetime.fromisoformat(data["Expiration"].replace("Z", "+00:00"))
            except (AttributeError, TypeError, ValueError):
                raise ValueError(invalid) from None
            if expiry.tzinfo is None:
                raise ValueError(invalid)
            if expiry <= datetime.now(timezone.utc):
                raise _public_error(AWS_EXPIRED)
    elif "SessionToken" in data or "Expiration" in data:
        raise ValueError(invalid)
    return json.dumps(data, separators=(",", ":"))


def _bedrock(arn, credentials, read):
    match = re.fullmatch(r"arn:aws:budgets::([0-9]{12}):budget/([^:\\]{1,600})", arn)
    if not match:
        raise ValueError("請填寫 AWS Budgets 的完整 ARN")
    account, name = match.group(1), unquote(match.group(2), errors="strict")
    if not 1 <= len(name) <= 100 or not name.isprintable() or any(s in name for s in ("/action/", ":", "\\")):
        raise ValueError
    creds = json.loads(budget_credentials(credentials))
    host = "budgets.amazonaws.com"
    body = json.dumps({"AccountId": account, "BudgetName": name, "ShowFilterExpression": True}, separators=(",", ":")).encode()
    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    headers = {"host": host, "x-amz-date": stamp, "content-type": "application/x-amz-json-1.1",
               "x-amz-target": "AWSBudgetServiceGateway.DescribeBudget"}
    if "SessionToken" in creds:
        headers["x-amz-security-token"] = creds["SessionToken"]
    canonical, names = _signed_headers(headers)
    request_hash = _hash("\n".join(("POST", "/", "", canonical, names, _hash(body))).encode())
    scope = stamp[:8] + "/us-east-1/budgets/aws4_request"
    signing_key = b"AWS4" + creds["SecretAccessKey"].encode("ascii")
    for part in scope.split("/"):
        signing_key = hmac.digest(signing_key, part.encode("ascii"), "sha256")
    signature = hmac.new(signing_key, f"AWS4-HMAC-SHA256\n{stamp}\n{scope}\n{request_hash}".encode("ascii"), hashlib.sha256).hexdigest()
    headers["Authorization"] = f"AWS4-HMAC-SHA256 Credential={creds['AccessKeyId']}/{scope}, SignedHeaders={names}, Signature={signature}"
    budget = read(Request("https://" + host + "/", data=body, headers=headers))["Budget"]
    if budget["BudgetName"] != name or (budget["BudgetType"], budget["TimeUnit"]) != ("COST", "MONTHLY"):
        raise _public_error(AWS_FILTER)
    expected = ["Amazon Bedrock"]
    legacy = budget.get("CostFilters") or {}
    expr = budget.get("FilterExpression") or {}
    dims = expr.get("Dimensions", {})
    if (not (legacy or expr) or (legacy and legacy != {"Service": expected})
            or (expr and (set(expr) != {"Dimensions"} or dims.get("Key") != "SERVICE" or dims.get("Values") != expected
                          or dims.get("MatchOptions", []) not in ([], ["EQUALS"])))):
        raise _public_error(AWS_FILTER)
    period = budget["TimePeriod"]
    if not number(period["Start"]) <= now.timestamp() < number(period["End"]):
        raise ValueError
    spent = budget["CalculatedSpend"]["ActualSpend"]
    currency = spent["Unit"]
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError
    metrics = [row("MTD " + currency, spent["Amount"], money=True)]
    if budget.get("BudgetLimit"):
        limit = budget["BudgetLimit"]
        if limit["Unit"] != currency:
            raise ValueError
        metrics.append(row("Budget", nonnegative(limit["Amount"]), money=True))
    return metrics


def fetch(provider, secret, read, scope=None):
    if provider == "alibabatokenplan":
        return _alibaba(secret, scope, read)
    if provider == "bedrock" and isinstance(secret, str):
        return _bedrock(secret, scope, read)
    raise ValueError
