"""Volcengine's two read-only personal Ark plan queries, ported from CodexBar."""
import hashlib
import hmac
import re
from datetime import datetime, timezone
from urllib.request import Request

if __package__:
    from .provider_keys import nonnegative, percent
else:
    from provider_keys import nonnegative, percent


AK = "火山引擎 Access Key ID（AK）"
HINT = "顯示個人 Coding Plan 的五小時、每週及每月剩餘比例。帳號僅有 Agent Plan 時顯示 AFP 額度。"
SK_HINT = "將與 AK 配對的 Secret Access Key 填入此欄。"
PROVIDERS = {"doubao": {
    "name": "Doubao / 火山方舟", "credential": AK, "hint": HINT,
    "scope_label": "Secret Access Key", "scope_hint": SK_HINT, "scope_secret": True,
}}
ENGLISH = {
    AK: "Volcengine Access Key ID (AK)",
    HINT: "Remaining five-hour, weekly and monthly personal Coding Plan quota, or AFP quota for an Agent Plan-only account.",
    SK_HINT: "Enter the Secret Access Key paired with this AK.",
}
SETUP_GUIDES = {"doubao": {
    "entry": (("開啟火山引擎 IAM", "Open Volcengine IAM"), "https://console.volcengine.com/iam/"),
    "steps": (
        ("在火山引擎 IAM 建立專用使用者，依套餐授予 ark:GetCodingPlanUsage 或 ark:GetAFPUsage 的唯讀權限。",
         "In Volcengine IAM, create a dedicated user and grant ark:GetCodingPlanUsage or ark:GetAFPUsage for your plan."),
        ("為該使用者建立存取金鑰，把 Access Key ID 與 Secret Access Key 分別填入下方兩欄。",
         "Create an access key for that user. Enter the Access Key ID and Secret Access Key in the two fields below."),
        ("一般 AK 會先查 Coding Plan。若要指定 Agent Plan 或僅授予 AFP 查詢權限，請在第一欄的 AK 前加上 agent:，例如 agent:AKLT…。",
         "An unprefixed AK checks Coding Plan first. To select Agent Plan, or with AFP-only permission, prefix the AK in the first field with agent:, for example agent:AKLT…."),
    ),
    "docs": (
        (("方舟官方套餐用量說明", "Official Ark plan usage guide"), "https://docs.volcengine.com/docs/ark/usage-and-diagnostics"),
        (("CodexBar 豆包查詢來源", "CodexBar Doubao integration"), "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/doubao.md"),
    ),
}}

HOST = "open.volcengineapi.com"
CODING, AGENT = "GetCodingPlanUsage", "GetAFPUsage"
SIGNED = "content-type;host;x-content-sha256;x-date"
CONTENT_TYPE = "application/x-www-form-urlencoded; charset=utf-8"
EMPTY_HASH = hashlib.sha256(b"").hexdigest()


def _request(action, access_key, secret, now):
    if action not in (CODING, AGENT):
        raise ValueError
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    date = stamp[:8]
    query = f"Action={action}&Version=2024-01-01"
    canonical = "\n".join((
        "POST", "/", query, f"content-type:{CONTENT_TYPE}", f"host:{HOST}",
        f"x-content-sha256:{EMPTY_HASH}", f"x-date:{stamp}", "", SIGNED, EMPTY_HASH,
    ))
    scope = date + "/cn-beijing/ark/request"
    to_sign = "\n".join(("HMAC-SHA256", stamp, scope, hashlib.sha256(canonical.encode()).hexdigest()))
    signing_key = secret.encode("ascii")
    for part in scope.split("/"):
        signing_key = hmac.digest(signing_key, part.encode("ascii"), "sha256")
    signature = hmac.new(signing_key, to_sign.encode("ascii"), "sha256").hexdigest()
    return Request(f"https://{HOST}/?{query}", data=b"", headers={
        "Accept": "application/json", "Content-Type": CONTENT_TYPE, "Host": HOST,
        "X-Date": stamp, "X-Content-Sha256": EMPTY_HASH,
        "Authorization": f"HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={SIGNED}, Signature={signature}",
    })


def _query(action, ak, sk, read):
    payload = read(_request(action, ak, sk, datetime.now(timezone.utc)))
    if not isinstance(payload, dict) or payload.get("error"):
        raise ValueError
    meta = payload.get("ResponseMetadata", {})
    if meta.get("Error") or meta.get("Action", action) != action:
        raise ValueError
    result = payload["Result"]
    if not isinstance(result, dict):
        raise ValueError
    return result


def fetch(provider, secret, read_json_response, scope=None):
    if provider != "doubao" or not isinstance(secret, str):
        raise ValueError
    agent_only = secret.startswith("agent:")
    ak = secret.removeprefix("agent:")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", ak) or not isinstance(scope, str) or not re.fullmatch(r"[!-~]{1,512}", scope):
        raise ValueError
    if not agent_only:
        result = _query(CODING, ak, scope, read_json_response)
        windows = {}
        rows = result.get("QuotaUsage", [])
        if not isinstance(rows, list):
            raise ValueError
        for entry in rows:
            key = entry["Level"]
            if key in windows:
                raise ValueError
            windows[key] = entry["Percent"]
        quotas = [percent(label, nonnegative(windows[key])) for key, label in (
            ("session", "5h"), ("weekly", "7d"), ("monthly", "Month")
        ) if key in windows]
        if quotas:
            return quotas
        # A reclaimed Coding Plan omits QuotaUsage. Authentication and malformed
        # responses still propagate instead of silently switching subscription.
    result = _query(AGENT, ak, scope, read_json_response)
    quotas = []
    for key, label in (("AFPFiveHour", "AFP 5h"), ("AFPWeekly", "AFP 7d"), ("AFPMonthly", "AFP Month")):
        window = result.get(key)
        if window is not None:
            total, used = nonnegative(window["Quota"]), nonnegative(window["Used"])
            if total:
                quotas.append(percent(label, min(100, used * 100 / total)))
    if not quotas:
        raise ValueError
    return quotas
