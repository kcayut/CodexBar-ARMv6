"""Read the usage reports of an administrator's self-hosted gateways over verified HTTPS."""
from decimal import Decimal
import re
from urllib.request import Request

if __package__:
    from .provider_gateways import GatewayOpener
    from .provider_keys import row
else:
    from provider_gateways import GatewayOpener
    from provider_keys import row


HOST = "閘道的完整 DNS 名稱"
KEY = "閘道 API 金鑰（選填）"
W = "顯示最近 30 天的請求與 token 數。閘道有設定價格時，另列估算路由費用（美元）。"
L = "顯示已載入模型和節點容量，各以十進位 GB 計算。這是記憶體使用量。"
TLS = "填入你自己管理的閘道 DNS 名稱。Pi 直接連到 HTTPS 443，並驗證憑證。"
PROVIDERS = {
    "wayfinder": dict(name="Wayfinder", credential=HOST, credential_public=True, hint=W),
    "llmman": dict(name="llmman", credential=HOST, credential_public=True, hint=L, scope_secret=True,
                   scope_optional=True, scope_label=KEY, scope_hint="節點已啟用 API 認證時，填入該節點簽發的金鑰。"),
}
ENGLISH = {HOST: "Gateway DNS hostname", KEY: "Gateway API key (optional)",
           W: "Requests and tokens in the last 30 days, plus estimated routing cost in USD when pricing is configured.",
           L: "Loaded model weights and node capacity in decimal GB. These figures measure memory.",
           TLS: "Enter your own gateway’s DNS hostname. The Pi connects directly over HTTPS on port 443 and verifies its certificate.",
           PROVIDERS["llmman"]["scope_hint"]: "Enter the key issued by this node if it requires authentication."}
SETUP_GUIDES = {
    name: {"entry": None, "steps": (TLS, info["hint"]),
           "docs": ((("官方專案", "Official project"), url),
                    (("CodexBar 資料來源", "CodexBar source"), f"https://github.com/steipete/CodexBar/blob/v0.84.0/docs/{name}.md"))}
    for (name, info), url in zip(PROVIDERS.items(), ("https://github.com/itsthelore/wayfinder-router", "https://github.com/llmmanorg/llmman"))
}


def count(n):
    if type(n) is not int or not 0 <= n < 10**16:
        raise ValueError
    return n


def fetch(provider, host, read, scope=None):
    if provider not in PROVIDERS or scope and (provider != "llmman" or not isinstance(scope, str)
            or not re.fullmatch(r"[!-~]{1,16384}", scope)):
        raise ValueError
    opener = GatewayOpener(host)
    headers = {"Accept": "application/json", "User-Agent": "QuotaDesk/1"}
    if scope:
        headers["Authorization"] = "Bearer " + scope
    route = "/v1/savings?period=30d" if provider == "wayfinder" else "/llmman/node"
    data = read(Request("https://" + opener.host + route, headers=headers), opener=opener)
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError
    if provider == "llmman":
        loaded = data["loaded"]
        if not isinstance(loaded, dict):
            raise ValueError
        gb = Decimal(10**9)
        return [row("Loaded GB", sum(count(v) for v in loaded.values()) / gb),
                row("Node GB", count(data["memory"]) / gb)]
    if type(data["priced"]) is not bool:
        raise ValueError
    result = [row("Req 30d", count(data["requests"])), row("Tokens 30d", count(data["tokens"]))]
    if data["priced"]:
        amount = data["realized"]
        if type(amount) not in (Decimal, int) or not Decimal(amount).is_finite() or amount < 0:
            raise ValueError
        result.append(row("Est USD 30d", amount))
    return result
