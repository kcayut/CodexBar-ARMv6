"""Read SuperGrok credits with an access token explicitly provided by the account holder."""
import re
from decimal import Decimal

if __package__:
    from .provider_accounts import _get, _percent
else:
    from provider_accounts import _get, _percent


PROVIDERS = {"grok": {
    "name": "Grok",
    "credential": "SuperGrok OAuth 存取權杖",
    "hint": "Pool 為訂閱點數剩餘比例。服務只提供隨用上限時，Extra 顯示該上限的剩餘比例。USD 為預付餘額。",
}}
ENGLISH = {
    PROVIDERS["grok"]["credential"]: "SuperGrok OAuth access token",
    PROVIDERS["grok"]["hint"]: "Pool shows subscription credits remaining. Extra shows remaining on-demand allowance when only its limit is reported. USD is the prepaid balance.",
}
SETUP_GUIDES = {"grok": {
    "entry": (("查看 Grok 用量", "View Grok usage"), "https://grok.com/?_s=usage"),
    "steps": (
        ("使用個人 SuperGrok 帳戶完成官方 Grok CLI 登入。請見下方 xAI 文件中使用既有授權的說明。",
         "Sign in to the official Grok CLI with your personal SuperGrok account. See the xAI guide below for using an existing authorization."),
        ("將該登入的 OAuth 存取權杖單獨填入下方。到期時需換上新權杖。網站 Cookie、更新權杖及 xAI API 金鑰不適用。",
         "Enter just the OAuth access token from that login. Replace it when it expires. Website cookies, refresh tokens and xAI API keys are unsupported."),
    ),
    "docs": (
        (("xAI 官方登入與存取權杖說明", "xAI login and access-token guide"), "https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-shell/README.md#using-authjson-for-api-access"),
        (("CodexBar 點數與餘額來源", "CodexBar credits and balance source"), "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/grok.md"),
    ),
}}


def _amount(value):
    if type(value) in (int, Decimal):
        number = Decimal(value)
        if number.is_finite() and 0 <= number < 10 ** 18:
            return number
    return None


def fetch(provider, secret, read, scope=None):
    if (provider != "grok" or not isinstance(secret, str) or secret.lower().startswith("xai-")
            or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,16384}", secret)):
        raise ValueError("請提供 SuperGrok OAuth 存取權杖")
    # xAI documents this header as selecting the OAuth token validator for non-CLI callers.
    config = _get(read, "https://cli-chat-proxy.grok.com/v1/billing?format=credits",
                  {"Authorization": "Bearer " + secret, "X-XAI-Token-Auth": "xai-grok-cli"})["config"]
    result = []
    used = _amount(config.get("creditUsagePercent"))
    if used is not None:
        result.append(_percent("Pool", max(Decimal(0), 100 - used)))
    else:
        cap_obj, used_obj = config.get("onDemandCap"), config.get("onDemandUsed")
        if isinstance(cap_obj, dict) and isinstance(used_obj, dict):
            cap, spent = _amount(cap_obj.get("val")), _amount(used_obj.get("val"))
            if cap and spent is not None:
                result.append(_percent("Extra", max(0, cap - spent) / cap * 100))

    wallet = config.get("prepaidBalance")
    if isinstance(wallet, dict):
        # Proto3 omits an explicitly present Cent object's zero scalar.
        cents = 0 if not wallet else wallet.get("val")
        if type(cents) in (str, int) and re.fullmatch(r"[0-9]{1,19}", str(cents)) and int(cents) < 2 ** 63:
            result.append({"label": "USD", "value": format(Decimal(cents) / 100, ".2f")})
    if not result:
        raise ValueError("服務尚未提供點數或預付餘額")
    return result
