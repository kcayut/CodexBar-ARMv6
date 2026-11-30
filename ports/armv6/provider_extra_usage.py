"""First-party balance and usage reports for API keys issued by the account owner."""
import csv
import io
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import urlencode
from urllib.request import Request

if __package__:
    from .provider_accounts import _get
    from .provider_keys import cash, number, row
else:
    from provider_accounts import _get
    from provider_keys import cash, number, row


PROVIDERS = {}
ENGLISH = {}
SETUP_GUIDES = {}


def _register(provider, name, field, hint, portal, steps, docs):
    PROVIDERS[provider] = {"name": name, "credential": field[0], "hint": hint[0]}
    ENGLISH.update((pair[0], pair[1]) for pair in (field, hint))
    SETUP_GUIDES[provider] = {
        "entry": ((f"開啟 {name} 管理頁", f"Open {name} console"), portal),
        "steps": steps,
        "docs": docs,
    }


_register("xapi", "X API", ("X 應用程式 Bearer Token", "X app bearer token"),
          ("顯示 X 開發平台按用量付費帳戶可用的美元餘額。", "Spendable USD balance of the X Developer pay-per-use account."),
          "https://console.x.com/",
          (("登入 X Developer Console，選擇屬於付款帳戶的專案與應用程式。", "Sign in to the X Developer Console and select an app belonging to the payer."),
           ("在應用程式的金鑰設定取得 Bearer Token，填入 Pi 並儲存。", "Obtain the bearer token in the app’s Keys and tokens settings, then save it on the Pi.")),
          ((("X 官方美元餘額 API", "X official USD credit balance API"), "https://docs.x.com/x-api/usage/get-usage-credits"),))

_register("mimo", "Xiaomi MiMo", ("一般或個人 Token Plan API 金鑰", "Platform or personal Token Plan API key"),
          ("一般金鑰顯示可動用金額與幣別，個人 Token Plan 金鑰顯示本期剩餘點數。",
           "Platform keys show available funds by currency. Personal Token Plan keys show remaining credits in the current cycle."),
          "https://platform.xiaomimimo.com/",
          (("開啟 MiMo 平台的 API Keys，一般用量選擇 sk- 金鑰，個人 Token Plan 選擇 tp- 金鑰。", "Open API Keys in the MiMo platform. Select an sk- key for pay-as-you-go or a tp- key for a personal Token Plan."),
           ("把金鑰存入 Pi。計費帳戶的可動用金額包含可用授信，並扣除凍結款。", "Save the key on the Pi. Pay-as-you-go funds include available credit and exclude frozen funds.")),
          ((("MiMo 可用餘額 API", "MiMo balance API"), "https://mimo.mi.com/docs/en-US/api/asset/balance-get"),
           (("MiMo 套餐點數 API", "MiMo Token Plan credits API"), "https://mimo.mi.com/docs/en-US/api/asset/credits-get")))

_register("manus", "Manus", ("Manus API 金鑰", "Manus API key"),
          ("顯示個人可用點數；團隊子帳戶顯示團隊共用點數池。", "Spendable personal credits, or the team’s shared balance for a team sub-account."),
          "https://manus.im/app#settings/developers",
          (("登入 Manus，在設定的 Developers 分頁建立 API key。", "Sign in to Manus and generate an API key under Settings → Developers."),
           ("在 Pi 儲存金鑰。Manus 僅開放 API key 和經核准的 Trusted OAuth client 查餘額。", "Save the key on the Pi. Manus permits API keys and approved trusted OAuth clients to read this balance.")),
          ((("Manus 官方帳戶點數 API", "Manus official credit balance API"), "https://open.manus.ai/docs/v2/usage.availableCredits"),))

_register("opencode", "OpenCode Console", ("具備 Usage Read 的工作區金鑰", "Workspace key with Usage Read"),
          ("顯示工作區近七個 UTC 日的實際模型請求費用，包含今天。", "Model request costs for the workspace over seven UTC days, including today."),
          "https://opencode.ai/auth",
          (("以管理員或擁有者身分登入目標工作區，開立服務帳號金鑰，權限選 Restricted → Usage → Read。", "As the owner or an administrator, open the target workspace and create a service account key with Restricted → Usage → Read."),
           ("將金鑰存入 Pi。報表為工作區模型請求費用，獨立的 OpenCode Go 訂閱額度請在 OpenCode Go 項目設定。", "Save the key on the Pi. The report covers workspace model request costs. Use the OpenCode Go entry for subscription limits.")),
          ((("工作區用量匯出 API", "Workspace usage export API"), "https://opencode.ai/docs/console/api/usage-export/"),))

_register("augment", "Augment Enterprise", ("Analytics 服務帳號權杖", "Analytics service account token"),
          ("顯示企業組織最近七個完整 UTC 日實際已用點數。", "Credits consumed by the enterprise organization during the last seven complete UTC days."),
          "https://app.augmentcode.com/settings/service-accounts",
          (("以企業管理員身分登入 Service Accounts，建立有 Analytics API 存取權的服務帳號。", "Sign in as an enterprise administrator and create a service account with access to the Analytics API."),
           ("產生服務帳號 API token 並存入 Pi。Pi 會把報表彙總成組織已用點數。", "Generate a service account API token and save it on the Pi. The Pi aggregates the reports into a single organization credit total.")),
          ((("企業 Analytics API", "Enterprise Analytics API"), "https://docs.augmentcode.com/analytics/api-reference"),))


def _count(value):
    if type(value) is not int or not 0 <= value < 10**18:
        raise ValueError
    return value


def _mimo(secret, read):
    headers = {"api-key": secret}
    if secret.startswith("tp-"):
        data = _get(read, "https://token-plan-cn.xiaomimimo.com/v1/platform/token_plan", headers)
        if data.get("object") != "token_plan":
            raise ValueError
        return [row("Credits", _count(data["quota"]["remaining_credits"]))]
    if not secret.startswith("sk-"):
        raise ValueError("請使用一般或個人 Token Plan 金鑰")
    data = _get(read, "https://api.xiaomimimo.com/v1/platform/balance", headers)
    if data.get("object") != "balance" or not isinstance(data.get("balance_infos"), list):
        raise ValueError
    metrics = {}
    for item in data["balance_infos"]:
        currency = item["currency"]
        if currency in metrics or not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
            raise ValueError
        frozen = number(item["frozen_balance"])
        if frozen < 0:
            raise ValueError
        metrics[currency] = cash(number(item["total_available"]) - frozen, currency)
    if not 1 <= len(metrics) <= 3:
        raise ValueError
    return [metrics[k] for k in sorted(metrics)]


def _opencode(secret, read, today):
    request = Request("https://opencode.ai/console/api/v2/usage/export?range=7d",
                      headers={"Authorization": "Bearer " + secret, "Accept": "text/csv", "User-Agent": "QuotaDesk/1"})
    raw = read(request, raw=True)
    if not isinstance(raw, bytes) or not raw.endswith(b"\n"):
        raise ValueError("用量匯出不完整")
    start = today - timedelta(days=6)
    total = 0
    seen = set()
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        fields = reader.fieldnames or []
        identity = ("day", "user_type", "user_id", "provider", "model")
        if len(fields) != len(set(fields)) or not set(identity + ("cost_micro_cents", "cost_usd")).issubset(fields):
            raise ValueError
        for line in reader:
            key = tuple(line[k] for k in identity)
            if None in line or None in line.values() or not all(key) or key in seen:
                raise ValueError
            seen.add(key)
            stamp = datetime.strptime(key[0], "%Y-%m-%d").date()
            cents = line["cost_micro_cents"]
            if not start <= stamp <= today or not re.fullmatch(r"[0-9]{1,24}", cents):
                raise ValueError
            if Decimal(cents).scaleb(-8) != number(line["cost_usd"]):
                raise ValueError
            total += int(cents)
    except csv.Error:
        raise ValueError("用量匯出格式不符") from None
    return [row("7d cost USD", Decimal(total).scaleb(-8))]


def _augment(headers, read, today):
    start = (today - timedelta(days=7)).isoformat()
    end = (today - timedelta(days=1)).isoformat()
    query = {"start_date": start, "end_date": end, "page_size": 100}
    total = 0
    seen, cursors = set(), set()
    for _ in range(24):
        data = _get(read, "https://api.augmentcode.com/analytics/v0/credit-usage-by-user?" + urlencode(query), headers)
        meta, rows, page = data["metadata"], data["records"], data["pagination"]
        if (meta["effective_start_date"] != start or meta["effective_end_date"] != end
                or not isinstance(rows, list) or len(rows) > 100 or _count(meta["returned_record_count"]) != len(rows)):
            raise ValueError
        for item in rows:
            owners = [(k, item[k]) for k in ("user_email", "service_account_name") if k in item]
            if len(owners) != 1 or not isinstance(owners[0][1], str) or not owners[0][1] or owners[0] in seen:
                raise ValueError
            seen.add(owners[0])
            total += _count(item["credits_consumed"])
        cursor = page.get("next_cursor")
        if page["has_more"] is False and not cursor:
            return [row("7d used credits", total)]
        if page["has_more"] is not True or not rows or not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048 or cursor in cursors:
            raise ValueError
        cursors.add(cursor)
        query["cursor"] = cursor
    raise ValueError("用量報表分頁不完整")


def fetch(provider, secret, read, scope=None):
    if scope not in (None, "") or not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError
    if provider == "mimo":
        return _mimo(secret, read)
    if provider == "manus":
        data = _get(read, "https://api.manus.ai/v2/usage.availableCredits", {"x-manus-api-key": secret})
        if data.get("ok") is not True:
            raise ValueError
        return [row("Credits", _count(data["total_credits"]))]
    headers = {"Authorization": "Bearer " + secret}
    if provider == "xapi":
        data = _get(read, "https://api.x.com/2/usage/credits", headers)
        if data.get("errors") or number(data["data"]["total_balance"]) < 0:
            raise ValueError
        return [cash(data["data"]["total_balance"])]
    today = datetime.now(timezone.utc).date()
    if provider == "opencode":
        return _opencode(secret, read, today)
    if provider == "augment":
        return _augment(headers, read, today)
    raise ValueError("不支援的服務")
