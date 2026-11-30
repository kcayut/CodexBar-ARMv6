"""Official team and organization reports. Only aggregate figures leave the reader."""
import base64
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode

if __package__:
    from .provider_accounts import _get, _number
else:
    from provider_accounts import _get, _number


PROVIDERS = {}
SETUP_GUIDES = {}
ENGLISH = {}


def _guide(key, name, credential, hint, portal, doc, instruction):
    PROVIDERS[key] = {"name": name, "credential": credential[0], "hint": hint[0]}
    ENGLISH.update((pair[0], pair[1]) for pair in (credential, hint))
    SETUP_GUIDES[key] = {
        "entry": (("開啟官方管理後台", "Open the official admin console"), portal),
        "steps": ((f"以組織管理員帳號登入 {name}。", f"Sign in to {name} as an organization administrator."),
                  instruction, ("將金鑰填入下方，儲存後由 Pi 定期讀取報表。",
                                "Enter the key below and save it. The Pi will read the report on your schedule.")),
        "docs": ((("官方報表與權限說明", "Official report and permissions"), doc),),
    }


_guide("cursor", "Cursor Teams", ("Cursor 團隊 Admin API Key", "Cursor team Admin API key"),
       ("顯示團隊本帳期的隨用隨付金額（USD）。個人訂閱請在 Cursor 帳戶中查看。",
        "Shows this billing cycle’s team on-demand spend in USD. Personal subscriptions are shown in your Cursor account."),
       "https://cursor.com/dashboard", "https://cursor.com/docs/account/teams/admin-api",
       ("在團隊設定建立可讀取團隊消費的 Admin API Key；此功能需要 Cursor 團隊方案。",
        "In team settings, create an Admin API key with access to team spending. A Cursor team plan is required."))
_guide("claudeplatform", "Claude Platform", ("具 read:analytics 權限的組織金鑰", "Organization key with read:analytics"),
       ("顯示組織最近 30 個完整 UTC 日的 API 費用（USD，折扣後、抵用金前）。個人 Pro／Max 配額在 Claude 項目。",
        "Shows organization API costs in USD after discounts and before credits for the last 30 complete UTC days. Use Claude for Pro or Max quotas."),
       "https://platform.claude.com/settings/keys", "https://platform.claude.com/docs/en/api/beta/organization/analytics/cost/list",
       ("建立只有 read:analytics 權限的 API 金鑰，或使用既有 Admin API Key。請確認組織可使用 Cost Analytics。",
        "Create an API key limited to read:analytics or use an existing Admin API key. Your organization must have access to Cost Analytics."))
_guide("perplexity", "Perplexity Enterprise", ("組織唯讀 Analytics API 金鑰", "Organization read-only Analytics API key"),
       ("顯示組織最近 7 個完整 UTC 日已用的點數。個人 Pro 訂閱與 API 預付餘額請在官網查看。",
        "Shows organizational credits consumed during the last seven complete UTC days. View personal Pro and prepaid API balances on the website."),
       "https://www.perplexity.ai/", "https://docs.perplexity.ai/docs/admin/computer-analytics-api",
       ("開啟組織的 Computer 設定 → Analytics → Analytics API。沿用現有金鑰或首次建立金鑰；重新產生會撤銷舊金鑰。",
        "Open your organization’s Computer settings → Analytics → Analytics API. Use the existing key or generate its first one. Regeneration revokes the previous key."))


def _usd(label, cents):
    return [{"label": label, "value": format((cents / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f")}]


def _cursor(read, secret):
    basic = base64.b64encode((secret + ":").encode("ascii")).decode("ascii")
    seen = set()
    total = Decimal(0)
    signature = None
    for page in range(1, 101):
        data = _get(read, "https://api.cursor.com/teams/spend", {"Authorization": "Basic " + basic},
                    {"page": page, "pageSize": 100, "sortBy": "user", "sortDirection": "asc"})
        members, pages, cycle = data["totalMembers"], data["totalPages"], data["subscriptionCycleStart"]
        if (type(members) is not int or members < 0 or type(pages) is not int or not 0 <= pages <= 100
                or type(cycle) is not int or cycle <= 0 or not isinstance(data["teamMemberSpend"], list)
                or signature is not None and signature != (members, pages, cycle)):
            raise ValueError
        signature = (members, pages, cycle)
        for row in data["teamMemberSpend"]:
            user = row["userId"]
            cents = _number(row["spendCents"])
            if not isinstance(user, str) or not 1 <= len(user) <= 128 or user in seen or cents < 0:
                raise ValueError
            seen.add(user)
            total += cents
        if page >= pages:
            if len(seen) != members or pages == 0 and seen:
                raise ValueError
            return _usd("On-demand USD", total)
    raise ValueError


def _rows(read, url, headers, query):
    tokens = set()
    for _ in range(100):
        data = _get(read, url + "?" + urlencode(query), headers)
        if not isinstance(data["data"], list) or type(data["has_more"]) is not bool:
            raise ValueError
        yield from data["data"]
        token = data.get("next_page")
        if not data["has_more"] and token is None:
            return
        if not data["has_more"] or not isinstance(token, str) or not 1 <= len(token) <= 2048 or token in tokens:
            raise ValueError
        tokens.add(token)
        query["page"] = token
    raise ValueError


def _utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(provider, secret, read, scope=None):
    if provider not in PROVIDERS or scope is not None or not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError
    if provider == "cursor":
        return _cursor(read, secret)
    end = int(time.time()) // 86400 * 86400
    headers = {"Authorization": "Bearer " + secret}
    total = Decimal(0)
    if provider == "claudeplatform":
        headers.update({"anthropic-version": "2026-10-21", "anthropic-beta": "analytics-usage-cost-2026-08-24"})
        start = end - 30 * 86400
        query = {"starting_at": _utc(start), "ending_at": _utc(end), "time_bucket_width": "1d", "limit": 30}
        expected = {_utc(day): _utc(day + 86400) for day in range(start, end, 86400)}
        for row in _rows(read, "https://api.anthropic.com/v1/organizations/analytics/cost", headers, query):
            expected_end = expected.pop(row["starting_at"])
            cost = row["cost"]
            if row["ending_at"] != expected_end or cost["currency"] != "USD":
                raise ValueError
            total += _number(cost["amount"])
        # Analytics returns rows only for days with costs.
        return _usd("30d cost USD", total)
    start = end - 7 * 86400
    query = {"dataset": "credit_usage", "start_time": start, "end_time": end, "bucket_width": "1d", "limit": 7}
    remaining = set(range(start, end, 86400))
    for row in _rows(read, "https://api.perplexity.ai/v1/analytics/computer/usage", headers, query):
        day = row["start_time"]
        if type(day) is not int or day not in remaining or row["end_time"] != day + 86400:
            raise ValueError
        remaining.remove(day)
        amount = _number(row["count"])
        if amount < 0:
            raise ValueError
        total += amount
    if remaining:
        raise ValueError
    rounded = total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return [{"label": "7d used credits", "value": format(rounded, "f").rstrip("0").rstrip(".")}]
