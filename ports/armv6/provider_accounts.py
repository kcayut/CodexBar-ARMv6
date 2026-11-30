"""Public-account quota integrations using fixed provider origins and the Pi's HTTPS client."""
import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlencode
from urllib.request import Request


PROVIDERS = {
    "copilot": {"name": "GitHub Copilot", "credential": "GitHub OAuth 存取權杖", "hint": "優先使用 GitHub 裝置授權。只有 GitHub 回傳實際用量時才會顯示訂閱百分比。"},
    "openai": {"name": "OpenAI API", "credential": "OpenAI 組織 Admin API Key", "hint": "顯示組織最近 30 個完整 UTC 日的實際美元費用。"},
    "gemini": {"name": "Gemini CLI", "credential": "Google OAuth 存取權杖", "hint": "顯示 Gemini Code Assist 各模型群組報告的剩餘百分比。手動存取權杖到期後需更新。"},
    "vertexai": {"name": "Vertex AI", "credential": "Google Cloud OAuth 存取權杖", "scope_label": "Google Cloud 專案 ID",
                 "scope_hint": "在此專案啟用 Cloud Monitoring API。", "hint": "顯示專案中剩餘比例最低的 Vertex AI 配額。手動權杖到期後需更新。"},
}


ENGLISH = {
    "GitHub OAuth 存取權杖": "GitHub OAuth access token",
    "OpenAI 組織 Admin API Key": "OpenAI organization Admin API key",
    "Google OAuth 存取權杖": "Google OAuth access token",
    "Google Cloud OAuth 存取權杖": "Google Cloud OAuth access token",
    "Google Cloud 專案 ID": "Google Cloud project ID",
    "在此專案啟用 Cloud Monitoring API。": "Enable the Cloud Monitoring API for this project.",
    "優先使用 GitHub 裝置授權。只有 GitHub 回傳實際用量時才會顯示訂閱百分比。": "Use GitHub device authorization. Percentages appear once GitHub returns measured subscription quota.",
    "顯示組織最近 30 個完整 UTC 日的實際美元費用。": "Organization costs in USD over the last 30 complete UTC days.",
    "顯示 Gemini Code Assist 各模型群組報告的剩餘百分比。手動存取權杖到期後需更新。": "Remaining percentages by Gemini Code Assist model group. Replace the manual access token when it expires.",
    "顯示專案中剩餘比例最低的 Vertex AI 配額。手動權杖到期後需更新。": "Lowest remaining Vertex AI quota in the selected project. Replace the manual access token when it expires.",
}

SETUP_GUIDES = {
    "openai": {
        "entry": (("開啟 OpenAI 組織設定", "Open OpenAI organization settings"), "https://platform.openai.com/settings/organization/admin-keys"),
        "steps": (("以組織擁有者身分登入 OpenAI Platform，建立可讀取組織費用的 Admin API Key。", "Sign in to OpenAI Platform as an organization owner and create an Admin API key with cost access."),
                  ("將金鑰存入 Pi。近 30 日費用屬於 API 組織帳單，ChatGPT 訂閱請在 Codex 查看。", "Save the key on the Pi. This reads 30-day API organization costs. See Codex for ChatGPT subscription quota.")),
        "docs": ((("官方費用 API", "Official Costs API"), "https://platform.openai.com/docs/api-reference/usage/costs"),)},
    "copilot": {
        "entry": (("開啟 GitHub Copilot 設定", "Open GitHub Copilot settings"), "https://github.com/settings/copilot"),
        "steps": (("選「使用 GitHub 帳號授權」，依指示在 GitHub 輸入裝置碼，再回 Pi 確認。", "Choose GitHub authorization, enter the device code on GitHub, then confirm on the Pi."),
                  ("GitHub 若允許此程式讀取配額，Pi 會儲存授權並顯示 Premium 或 Chat 的剩餘百分比。", "The Pi saves authorization after GitHub returns measured Premium or Chat quota.")),
        "docs": ((("GitHub 裝置授權文件", "GitHub device authorization"), "https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps#device-flow"),
                 (("CodexBar 配額來源", "CodexBar quota source"), "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/copilot.md"))},
    "gemini": {
        "entry": (("開啟 Gemini Code Assist", "Open Gemini Code Assist"), "https://developers.google.com/gemini-code-assist"),
        "steps": (("若你使用 Antigravity，請在 Antigravity 設定頁使用 Google 登入。", "If you use Antigravity, use Google sign-in on the Antigravity settings page."),
                  ("此入口適用已獲授權的 Gemini Code Assist 帳號。填入可讀該帳號配額的 Google OAuth 存取權杖。", "For an eligible Gemini Code Assist account, enter a Google OAuth access token authorized for its quota."),
                  ("Pi 顯示各模型群組最低的剩餘百分比；手動存取權杖到期時須更換。", "The Pi shows the lowest remaining percentage per model group. Replace manual access tokens when they expire.")),
        "docs": ((("Code Assist 帳號適用範圍", "Code Assist account eligibility"), "https://developers.google.com/gemini-code-assist/docs/deprecations/code-assist-individuals"),
                 (("CodexBar 配額來源", "CodexBar quota source"), "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/gemini.md"))},
    "vertexai": {
        "entry": (("開啟 Google Cloud Monitoring", "Open Google Cloud Monitoring"), "https://console.cloud.google.com/monitoring"),
        "steps": (("啟用專案的 Cloud Monitoring API，授予查詢帳號 Monitoring Viewer。", "Enable the Cloud Monitoring API and grant Monitoring Viewer in the project."),
                  ("填寫專案 ID 與可讀取監控資料的 OAuth 存取權杖。使用已授權的 gcloud 時，可用 gcloud auth application-default print-access-token 取得短效權杖。", "Enter the project ID and an OAuth access token with monitoring access. With authorized gcloud ADC, use gcloud auth application-default print-access-token to obtain a short-lived token."),
                  ("Pi 比對 Vertex AI 相同地區與配額項目的用量及上限。手動權杖到期時須更換。", "The Pi matches usage and limits for the same region and quota. Replace the manual token when it expires.")),
        "docs": ((("Cloud Monitoring 時序 API", "Cloud Monitoring time series"), "https://cloud.google.com/monitoring/api/ref_v3/rest/v3/projects.timeSeries/list"),)},
}


for ident, name, field, en_field, portal, description, english in (
    ("amp", "Amp", "Amp 存取金鑰", "Amp access token", "https://ampcode.com/settings",
     "顯示個人美元點數及有回報時的免費方案百分比。", "Individual USD credits and reported remaining free allowance."),
    ("nous", "Nous Portal", "Nous Portal 帳號存取權杖", "Nous Portal account access token", "https://portal.nousresearch.com/usage",
     "使用 Hermes 裝置授權的存取權杖；方案與另購點數分開顯示。推論金鑰沒有帳單權限。", "Use an account access token issued by Hermes device authorization for plan and purchased credits. Inference keys cannot read billing."),
    ("opencodego", "OpenCode Go", "OpenCode Go API 金鑰", "OpenCode Go API key", "https://opencode.ai/auth",
     "顯示這把 Go 訂閱金鑰可查的五小時、每週、每月剩餘百分比。", "Remaining five-hour, weekly, and monthly quota reported for this Go subscription key."),
):
    PROVIDERS[ident] = {"name": name, "credential": field, "hint": description}
    ENGLISH.update({field: en_field, description: english})
    SETUP_GUIDES[ident] = {"entry": ((f"開啟 {name} 帳號", f"Open {name} account"), portal),
        "steps": ((description, english), (f"將{field}填入 Pi。", f"Save the {en_field} on the Pi.")),
        "docs": ((("CodexBar 連結方式", "CodexBar connection method"), f"https://github.com/steipete/CodexBar/blob/v0.84.0/docs/{ident}.md"),)}


def _number(value):
    if type(value) not in (Decimal, int, str) or len(str(value)) > 64:
        raise ValueError
    n = Decimal(value)
    if not n.is_finite() or abs(n) >= 10 ** 15:
        raise ValueError
    return n


def _percent(label, remaining):
    if not 0 <= remaining <= 100:
        raise ValueError
    return {"label": label, "value": str(remaining.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) + "%"}


def _get(read, url, headers, body=None):
    headers = {"Accept": "application/json", "User-Agent": "QuotaDesk/1", **headers}
    if body is not None:
        headers["Content-Type"] = "application/json"
    return read(Request(url, data=None if body is None else json.dumps(body).encode(), headers=headers))


def _pages(read, url, headers, query, cursor_key, more_key, collection, has_more=None):
    seen = set()
    while len(seen) < 100:
        data = _get(read, url + "?" + urlencode(query), headers)
        rows = data.get(collection, [])
        if not isinstance(rows, list):
            raise ValueError
        yield from rows
        cursor = data.get(more_key)
        if not cursor:
            if has_more and data.get(has_more):
                raise ValueError
            return
        if not isinstance(cursor, str) or len(cursor) > 2048 or cursor in seen:
            raise ValueError
        seen.add(cursor)
        query[cursor_key] = cursor
    raise ValueError


def _openai(read, headers):
    end = int(time.time()) // 86400 * 86400
    total = Decimal(0)
    seen = set()
    query = {"start_time": end - 30 * 86400, "end_time": end, "bucket_width": "1d", "limit": 30}
    for day in _pages(read, "https://api.openai.com/v1/organization/costs", headers, query,
                      "page", "next_page", "data", "has_more"):
        start = day["start_time"]
        if type(start) is not int or not query["start_time"] <= start < end or start in seen or not isinstance(day["results"], list):
            raise ValueError
        seen.add(start)
        for item in day["results"]:
            amount = item["amount"]
            if str(amount["currency"]).lower() != "usd":
                raise ValueError
            total += _number(amount["value"])
    if not seen:
        raise ValueError
    return [{"label": "30d cost USD", "value": format(total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f")}]


def _copilot(read, token):
    reply = _get(read, "https://api.github.com/copilot_internal/user", {
        "Authorization": "token " + token, "X-GitHub-Api-Version": "2025-04-01"})
    if reply.get("access_type_sku") == "subscription_ended":
        raise ValueError
    metrics = []
    for key, label in (("premium_interactions", "Premium"), ("chat", "Chat")):
        item = reply["quota_snapshots"].get(key) or {}
        if item.get("unlimited") or item.get("entitlement") == 0 and item.get("remaining") == 0:
            continue
        if item.get("percent_remaining") is not None:
            metrics.append(_percent(label, _number(item["percent_remaining"])))
    return metrics


def _gemini(read, headers):
    base = "https://cloudcode-pa.googleapis.com/v1internal:"
    profile = _get(read, base + "loadCodeAssist", headers, {"metadata": {"ideType": "GEMINI_CLI", "pluginType": "GEMINI"}})
    project = profile.get("cloudaicompanionProject")
    if isinstance(project, dict):
        project = project.get("id") or project.get("projectId")
    if not isinstance(project, str) or not re.fullmatch(r"[\w.:-]{1,256}", project, flags=re.ASCII):
        raise ValueError
    quotas = _get(read, base + "retrieveUserQuota", headers, {"project": project})
    remaining = {}
    for b in quotas["buckets"]:
        model = str(b.get("modelId", "")).lower()
        if not model.startswith("gemini") or b.get("remainingFraction") is None:
            continue
        group = next((label for key, label in (("flash-lite", "Flash Lite"), ("flash", "Flash"), ("pro", "Pro")) if key in model), None)
        if group:
            n = _number(b["remainingFraction"]) * 100
            if not 0 <= n <= 100:
                raise ValueError
            remaining[group] = min(n, remaining.get(group, n))
    return [_percent(g, remaining[g]) for g in ("Pro", "Flash", "Flash Lite") if g in remaining]


def _vertex(read, headers, project):
    if not isinstance(project, str) or not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]{6,20}", project):
        raise ValueError
    end = int(time.time())
    def utc(stamp):
        return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    def values(metric):
        query = {"interval.startTime": utc(end - 86400), "interval.endTime": utc(end),
                 "filter": f'metric.type="serviceruntime.googleapis.com/quota/{metric}" AND resource.type="consumer_quota" AND resource.labels.service="aiplatform.googleapis.com"'}
        result = {}
        for row in _pages(read, f"https://monitoring.googleapis.com/v3/projects/{project}/timeSeries", headers,
                          query, "pageToken", "nextPageToken", "timeSeries"):
            labels = row["metric"]["labels"]
            key = (labels["quota_metric"], labels.get("limit_name", ""), row["resource"]["labels"].get("location", ""))
            if not row.get("points"):
                continue
            point = row["points"][0]["value"]
            n = _number(point.get("int64Value", point.get("doubleValue")))
            if key in result:
                raise ValueError
            result[key] = n
        return result
    usage, limits = values("allocation/usage"), values("limit")
    ratios = [max(Decimal(0), 100 - used * 100 / limits[k]) for k, used in usage.items() if used >= 0 and limits.get(k, 0) > 0]
    return [_percent("Quota", min(ratios))] if ratios else []


def _opencode(read, headers):
    reply = _get(read, "https://opencode.ai/zen/go/v1/usage", headers)
    usage = reply["usage"]
    if not isinstance(usage.get("rolling"), dict):
        raise ValueError
    metrics = []
    for key, label in (("rolling", "5h"), ("weekly", "7d"), ("monthly", "Month")):
        window = usage.get(key)
        if window is None:
            continue
        used = next((window[k] for k in ("percentUsed", "usedPercent", "usagePercent", "usagePercentage", "percent", "percentage") if k in window), None)
        if used is not None:
            pct = _number(used)
        else:
            spent = next((window[k] for k in ("used", "usage", "consumed", "count", "usedTokens", "usedMicroCents") if k in window), None)
            limit = next((window[k] for k in ("limit", "total", "quota", "max", "cap", "tokenLimit", "limitMicroCents") if k in window), None)
            if spent is None or limit is None or _number(limit) <= 0:
                continue
            pct = 100 * _number(spent) / _number(limit)
        if pct < 0:
            raise ValueError
        metrics.append(_percent(label, max(Decimal(0), 100 - pct)))
    return metrics


def _nous(read, headers):
    reply = _get(read, "https://portal.nousresearch.com/api/oauth/account", headers)
    if reply.get("error"):
        raise ValueError
    subscription, access = reply.get("subscription") or {}, reply.get("paid_service_access") or {}
    values = (("Plan", subscription.get("credits_remaining", access.get("subscription_credits_remaining"))),
              ("Purchased", reply.get("purchased_credits_remaining", access.get("purchased_credits_remaining"))))
    return [{"label": label, "value": format(_number(value), "f")} for label,value in values if value is not None]


def _amp(read, headers):
    reply = _get(read, "https://ampcode.com/api/internal?userDisplayBalanceInfo", headers,
                 {"method": "userDisplayBalanceInfo", "params": {}})
    if reply.get("ok") is not True:
        raise ValueError
    body = reply["result"]["displayText"]
    if not isinstance(body, str):
        raise ValueError
    metrics = []
    usd = re.search(r"(?im)^\s*Individual credits:\s*\$?([0-9][0-9,]*(?:\.\d+)?)\s+remaining\b", body)
    if usd:
        metrics.append({"label": "USD", "value": format(_number(usd[1].replace(",","")).quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f")})
    free = re.search(r"(?im)^\s*Amp Free:\s*(\d+(?:\.\d+)?)\s*%\s+remaining\b", body)
    if free:
        metrics.append(_percent("Daily", _number(free[1])))
    return metrics


def fetch(provider, secret, read, scope=None):
    if not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError
    headers = {"Authorization": "Bearer " + secret}
    if provider == "amp":
        return _amp(read, headers)
    if provider == "nous":
        return _nous(read, headers)
    if provider == "opencodego":
        return _opencode(read, headers)
    if provider == "openai":
        return _openai(read, headers)
    if provider == "copilot":
        return _copilot(read, secret)
    if provider == "gemini":
        return _gemini(read, headers)
    if provider == "vertexai":
        return _vertex(read, headers, scope)
    raise ValueError
