"""Read enterprise usage reports from Windsurf and CodeRabbit."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

if __package__:
    from .provider_accounts import _get
else:
    from provider_accounts import _get


PROVIDERS = {
    "windsurf": {"name": "Windsurf Enterprise", "credential": "Billing Read 服務金鑰",
                 "hint": "顯示企業團隊本帳期已用的加購點數，以及每席獲配的方案點數。"},
    "coderabbit": {"name": "CodeRabbit Enterprise", "credential": "可讀 Metrics 的組織 API 金鑰",
                   "hint": "計算最近七個完整 UTC 日內合併或關閉、且有 CodeRabbit 審查留言的 PR；每個 PR 計一次。"},
}
ENGLISH = {
    PROVIDERS["windsurf"]["credential"]: "Billing Read service key",
    PROVIDERS["windsurf"]["hint"]: "Add-on credits consumed this billing cycle and prompt credits allocated per seat.",
    PROVIDERS["coderabbit"]["credential"]: "Organization API key with Metrics access",
    PROVIDERS["coderabbit"]["hint"]: "Unique PRs with CodeRabbit review comments merged or closed during the last seven complete UTC days.",
}
SETUP_GUIDES = {
    "windsurf": {
        "entry": (("開啟 Windsurf 團隊設定", "Open Windsurf team settings"), "https://windsurf.com/team/settings"),
        "steps": (
            ("登入企業團隊管理頁，開啟 Service Keys，建立只勾選 Billing Read 的金鑰。",
             "Sign in to your Enterprise team settings. Open Service Keys and create a key with Billing Read only."),
            ("填入金鑰並儲存。Add-on used 為本期已用加購點數，Cr/seat 為每席在本期獲配的點數。",
             "Save the key below. Add-on used shows consumed add-on credits. Cr/seat shows this cycle’s credit allocation per seat."),
        ),
        "docs": ((("企業團隊點數 API", "Enterprise team credit API"),
                  "https://docs.devin.ai/desktop/accounts/api-reference/get-team-credit-balance"),),
    },
    "coderabbit": {
        "entry": (("開啟 CodeRabbit 管理頁", "Open CodeRabbit"), "https://app.coderabbit.ai/"),
        "steps": (
            ("在企業管理頁選擇組織，建立或選用可讀取 Metrics 的組織 API 金鑰。",
             "Select the organization in the Enterprise console and obtain an organization API key with Metrics access."),
            ("將組織金鑰存入 Pi。7d review PRs 為已結案且有審查留言的 PR 數。若使用工作區金鑰，會含整個工作區。",
             "Save the organization key. 7d review PRs counts finalized PRs with review comments. Workspace keys include every organization in that workspace."),
        ),
        "docs": ((("官方 Metrics API", "Official Metrics API"), "https://api.coderabbit.ai/v1/docs/"),
                 (("官方計費與審查次數說明", "Review usage and billing"), "https://docs.coderabbit.ai/management/rate-limits")),
    },
}


def fetch(provider, secret, read, scope=None):
    if (scope not in (None, "") or not isinstance(secret, str) or not 1 <= len(secret) <= 16384
            or not secret.isascii() or not all("!" <= char <= "~" for char in secret)):
        raise ValueError("請提供有效的企業服務金鑰")
    if provider == "windsurf":
        data = _get(read, "https://server.codeium.com/api/v1/GetTeamCreditBalance", {}, {"service_key": secret})
        used = data.get("addOnCreditsUsed")
        if type(used) is not int or not 0 <= used < 10 ** 18:
            raise ValueError("未取得團隊點數")
        metrics = [{"label": "Add-on used", "value": str(used)}]
        per_seat = data.get("promptCreditsPerSeat")
        if type(per_seat) is int and 0 <= per_seat < 10 ** 18:
            metrics.append({"label": "Cr/seat", "value": str(per_seat)})
        return metrics
    if provider != "coderabbit":
        raise ValueError("不支援的服務")

    today = datetime.now(timezone.utc).date()
    query = {"start_date": (today - timedelta(days=7)).isoformat(), "end_date": (today - timedelta(days=1)).isoformat(),
             "status": "all", "format": "json", "limit": 100}
    cursors, prs = set(), set()
    for _ in range(12):
        page = _get(read, "https://api.coderabbit.ai/v1/metrics/reviews?" + urlencode(query),
                    {"x-coderabbitai-api-key": secret})
        rows = page["data"]
        if not isinstance(rows, list) or len(rows) > query["limit"]:
            raise ValueError("無效的審查紀錄")
        for row in rows:
            url = row["pr_url"]
            if not isinstance(url, str) or not 1 <= len(url) <= 4096 or not url.startswith("https://"):
                raise ValueError("無效的審查紀錄")
            prs.add(url)
        cursor = page.get("next_cursor")
        if cursor is None:
            if len(rows) == query["limit"] and "next_cursor" not in page:
                raise ValueError("審查報表不完整")
            return [{"label": "7d review PRs", "value": str(len(prs))}]
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048 or cursor in cursors:
            raise ValueError("審查報表不完整")
        cursors.add(cursor)
        query["cursor"] = cursor
    raise ValueError("審查報表不完整")
