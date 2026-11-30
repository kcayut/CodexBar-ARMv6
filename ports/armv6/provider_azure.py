"""Read Azure OpenAI resource metrics and Mistral Enterprise spending limits."""
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import quote, urlencode

if __package__:
    from .provider_accounts import _get, _number, _percent
    from .provider_keys import row
else:
    from provider_accounts import _get, _number, _percent
    from provider_keys import row


AZURE_HINT = "顯示資源最近 24 小時的推論 token 用量（輸入加輸出）。Microsoft 存取權杖到期後需在此更換。"
MISTRAL_HINT = "顯示企業組織本月已用金額與幣別。設定消費上限時也顯示剩餘百分比。個人方案請在 Mistral Studio 查看。"
AZURE_FIELD = "Microsoft Entra 的 ARM 存取權杖"
MISTRAL_FIELD = "Mistral Enterprise Admin API Key"
SCOPE_FIELD = "Azure OpenAI 資源識別碼"
SCOPE_HINT = "填入 Azure 入口網站的完整 Resource ID，以 /subscriptions/ 開頭。"
PROVIDERS = {
    "azureopenai": dict(name="Azure OpenAI", credential=AZURE_FIELD, hint=AZURE_HINT,
                        scope_label=SCOPE_FIELD, scope_hint=SCOPE_HINT, scope_max=269),
    "mistral": dict(name="Mistral Enterprise", credential=MISTRAL_FIELD, hint=MISTRAL_HINT),
}
ENGLISH = {
    AZURE_FIELD: "Microsoft Entra access token for ARM",
    AZURE_HINT: "Shows inference tokens used (input plus output) in the last 24 hours. Replace the Microsoft access token here when it expires.",
    SCOPE_FIELD: "Azure OpenAI resource ID", SCOPE_HINT: "Enter the full Resource ID from the Azure portal, starting with /subscriptions/.",
    MISTRAL_HINT: "Shows this month's organizational spend and currency. A spending cap also provides a remaining percentage. View personal plans in Mistral Studio.",
}
SETUP_GUIDES = {
    "azureopenai": dict(
        entry=(("登入 Azure 入口網站", "Sign in to the Azure portal"), "https://portal.azure.com/"),
        steps=(
            ("在 Azure OpenAI 資源的「內容」複製「資源識別碼」，填入下方欄位。",
             "Open Properties for the Azure OpenAI resource. Copy its Resource ID into the field below."),
            ("使用在該資源具有 Monitoring Reader 權限的帳號開啟 Azure Cloud Shell。",
             "Open Azure Cloud Shell with an account granted Monitoring Reader on this resource."),
            ("在 Cloud Shell 執行 az account get-access-token --resource https://management.azure.com/ --query accessToken -o tsv，將短效存取權杖填回此頁並儲存。",
             "Run az account get-access-token --resource https://management.azure.com/ --query accessToken -o tsv in Cloud Shell. Enter the short-lived access token below and save.")),
        docs=((("Azure Monitor 指標與單位", "Azure Monitor metrics and units"), "https://learn.microsoft.com/en-us/azure/azure-monitor/reference/supported-metrics/microsoft-cognitiveservices-accounts-metrics"),
              (("Azure Cloud Shell", "Azure Cloud Shell"), "https://shell.azure.com/"),
              (("取得 ARM 存取權杖", "Get an ARM access token"), "https://learn.microsoft.com/en-us/cli/azure/account#az-account-get-access-token"))),
    "mistral": dict(
        entry=(("登入 Mistral Studio", "Sign in to Mistral Studio"), "https://console.mistral.ai/"),
        steps=(
            ("使用企業組織管理員帳號登入，確認組織已開通 Admin API。個人方案可在 Studio 的 Usage 查看。",
             "Sign in as an enterprise organization administrator and confirm Admin API access. For personal plans, open Usage in Studio."),
            ("在 Admin Panel 建立此裝置專用的 Admin API Key。一般模型 API 金鑰沒有組織報表權限。",
             "Create a dedicated Admin API key in the Admin Panel. Standard inference keys lack organization reporting permissions."),
            ("將金鑰填入下方並儲存。Pi 會讀取組織的每月消費上限與已用金額。",
             "Enter the key below and save. The Pi will read your organization's monthly spending limit and current spend.")),
        docs=((("組織用量與權限", "Organization usage and permissions"), "https://docs.mistral.ai/admin/admin-api/usage-metrics"),
              (("消費上限 API 欄位", "Spend limits API fields"), "https://docs.mistral.ai/api/endpoint/beta/admin/billing"))),
}

_SUBSCRIPTION = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.ASCII | re.I)
_ACCOUNT = re.compile(r"[a-z0-9][a-z0-9-]{0,62}[a-z0-9]", re.ASCII | re.I)
_METRIC = "TokenTransaction"
_METRICS_PATH = "/providers/Microsoft.Insights/metrics"


def resource_id(value):
    """Only an ARM resource path on the fixed public-cloud management host is accepted."""
    msg = "請填寫 Azure OpenAI 資源的完整 Resource ID"
    if not isinstance(value, str) or not 1 <= len(value) <= 269:
        raise ValueError(msg)
    parts = value.split("/")
    if len(parts) != 9:
        raise ValueError(msg)
    root, sub, identifier, group, group_name, provider, namespace, kind, account = parts
    if (root or (sub.lower(), group.lower(), provider.lower(), namespace.lower(), kind.lower()) !=
            ("subscriptions", "resourcegroups", "providers", "microsoft.cognitiveservices", "accounts")
            or not _SUBSCRIPTION.fullmatch(identifier) or not _ACCOUNT.fullmatch(account)
            or not 1 <= len(group_name) <= 90 or group_name.endswith(".")
            or any(not (c.isalnum() or c in "._()-") for c in group_name)):
        raise ValueError(msg)
    return f"/subscriptions/{identifier}/resourceGroups/{group_name}/providers/Microsoft.CognitiveServices/accounts/{account}"


def _azure(read, token, scope):
    path = resource_id(scope)
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(days=1)
    window = "/".join(t.strftime("%Y-%m-%dT%H:%M:%SZ") for t in (start, end))
    params = urlencode({"api-version": "2023-10-01", "metricnamespace": "Microsoft.CognitiveServices/accounts",
                        "metricnames": _METRIC, "timespan": window, "interval": "FULL", "aggregation": "Total"})
    url = "https://management.azure.com" + quote(path, safe="/") + _METRICS_PATH + "?" + params
    data = _get(read, url, {"Authorization": "Bearer " + token})
    begin, finish = (datetime.fromisoformat(part.replace("Z", "+00:00")) for part in data["timespan"].split("/"))
    if (begin, finish) != (start, end):
        raise ValueError
    metric, = data["value"]
    if (metric["name"]["value"] != _METRIC or metric["unit"] != "Count"
            or metric.get("errorCode", "Success") != "Success"
            or str(metric["id"]).lower() != (path + _METRICS_PATH + "/" + _METRIC).lower()):
        raise ValueError
    series, = metric["timeseries"]
    if series.get("metadatavalues"):
        raise ValueError
    point, = series["data"]
    when = datetime.fromisoformat(point["timeStamp"].replace("Z", "+00:00"))
    if when != start:
        raise ValueError
    total = _number(point["total"])
    if total < 0 or total != total.to_integral_value():
        raise ValueError
    return [row("24h used tokens", total)]


def _mistral(read, secret):
    # Mistral documents x-api-key for Enterprise Admin endpoints.
    limits = _get(read, "https://api.mistral.ai/v1/admin/spend-limit", {"x-api-key": secret})["limits"]
    usage, currency = limits["completion"], limits["currency"]
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError
    unlimited = usage.get("no_monthly_limit", False)
    reached = usage["monthly_limit_reached"]
    if type(unlimited) is not bool or type(reached) is not bool or (unlimited and reached):
        raise ValueError
    total = usage.get("total_usage")
    metrics = []
    if total is not None:
        total = _number(total)
        if total < 0:
            raise ValueError
        metrics.append(row("MTD " + currency, total))
    if not unlimited:
        if reached:
            metrics.insert(0, {"label": "Month left", "value": "0%"})
        elif total is not None and usage.get("usage_limit") is not None:
            cap = _number(usage["usage_limit"])
            if cap <= 0:
                raise ValueError
            metrics.insert(0, _percent("Month left", 100 - min(total, cap) * 100 / cap))
    if not metrics:
        raise ValueError
    return metrics


def fetch(provider, secret, read, scope=None):
    if not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError
    if provider == "azureopenai":
        return _azure(read, secret, scope)
    if provider == "mistral" and scope in (None, ""):
        return _mistral(read, secret)
    raise ValueError
