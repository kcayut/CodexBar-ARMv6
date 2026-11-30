"""Read the authenticated key's own gateway figures over verified HTTPS."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import errno
from http.client import HTTPSConnection
import ipaddress
import re
import socket
import ssl
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request

if __package__:
    from .provider_guides import DOC_ROOT
    from .provider_keys import number, row
else:
    from provider_guides import DOC_ROOT
    from provider_keys import number, row


PROVIDERS = {}
SETUP_GUIDES = {}
ENGLISH = {}
for slug, name, key, usage, usage_en in (
    ("litellm", "LiteLLM", "Virtual Key", "分開顯示金鑰、個人及團隊的剩餘預算或已用金額。",
     "Shows separate key, personal and team budgets or spend."),
    ("bifrost", "Bifrost", "Virtual Key", "顯示虛擬金鑰目前最緊的預算及請求、token 限額。",
     "Shows the virtual key's tightest budget, request and token allowances."),
    ("llmproxy", "LLM Proxy", "API Key", "顯示閘道最低剩餘配額、總請求數與 token 數。",
     "Shows the lowest reported remaining quota, total requests and tokens."),
    ("sub2api", "sub2api", "Group API Key", "依金鑰回報的模式顯示金鑰配額、訂閱時段或錢包餘額。",
     "Shows key quotas, subscription windows or wallet balance according to the key's accounting mode."),
):
    host_label = "閘道 DNS 主機名稱"
    host_hint = "填入你授權接收這把金鑰的完整 DNS 名稱。Pi 使用 HTTPS 443 並驗證該名稱的憑證。"
    step = "登入你自己部署的閘道，取得可查看自身用量的金鑰。"
    submit = "填入該閘道的完整 DNS 名稱與金鑰，再儲存帳號。"
    PROVIDERS[slug] = dict(name=name, credential=key, hint=usage, scope_label=host_label, scope_hint=host_hint)
    doc = {"llmproxy": "llm-proxy"}.get(slug, slug)
    SETUP_GUIDES[slug] = dict(entry=None, steps=(step, submit, usage),
                              docs=(("CodexBar 連結與資料來源", DOC_ROOT + doc + ".md"),))
    ENGLISH.update({host_label: "Gateway DNS hostname",
                    host_hint: "Enter the full DNS name authorized to receive this key. The Pi verifies its certificate on HTTPS port 443.",
                    step: "Sign in to your gateway and obtain a key permitted to read its own usage.",
                    submit: "Enter the gateway's full DNS name and its key, then save the account.",
                    "CodexBar 連結與資料來源": "CodexBar setup and data source", usage: usage_en})


def hostname(value):
    if not isinstance(value, str) or not 3 <= len(value) <= 253 or not value.isascii():
        raise ValueError("無效的閘道主機名稱")
    name = value.lower()
    labels = name.split(".")
    if (len(labels) < 2 or labels[-1].isdigit() or labels[-1] == "localhost"
            or name.endswith(".localdomain") or labels[0] in ("metadata", "instance-data")
            or any(not re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in labels)):
        raise ValueError("無效的閘道主機名稱")
    try:
        socket.inet_aton(name)
    except OSError:
        return name
    raise ValueError("請填入 DNS 名稱")


_LAN = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_V6 = ipaddress.ip_network("2000::/3")


def _allowed(address):
    ip = ipaddress.ip_address(address)
    if ip.version == 4:
        return (not ip.is_multicast and str(ip) != "168.63.129.16"
                and (ip.is_global or any(ip in block for block in _LAN)))
    return ip in _V6 and ip.is_global and not ip.sixtofour and not ip.teredo


def _addresses(host):
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    peers = []
    for family, _, _, _, addr in records:
        if family not in (socket.AF_INET, socket.AF_INET6) or not _allowed(addr[0]) or addr[1] != 443:
            raise ValueError("閘道位址不適用")
        # The kernel knows every local interface address, including secondary LAN addresses.
        with socket.socket(family, socket.SOCK_STREAM) as check:
            try:
                check.bind((addr[0], 0))
            except OSError as exc:
                if exc.errno != errno.EADDRNOTAVAIL:
                    raise
            else:
                raise ValueError("閘道位址屬於這台裝置")
        if (family, addr) not in peers:
            peers.append((family, addr))
    if not peers:
        raise ValueError("閘道 DNS 沒有可用位址")
    return peers


class GatewayOpener:
    """Connect directly to checked IPs; keep the administrator's DNS name for SNI and TLS verification."""
    def __init__(self, host):
        self.host = hostname(host)
        self.peers = []
        self.status = None

    @contextmanager
    def open(self, request, timeout):
        target = urlsplit(request.full_url)
        if (target.scheme != "https" or target.netloc != self.host or target.fragment
                or request.get_method() != "GET"):
            raise ValueError("閘道來源不符")
        self.status = None
        if not self.peers:
            self.peers = _addresses(self.host)
        context = ssl.create_default_context()
        deadline = time.monotonic() + timeout
        for family, addr in self.peers:
            with socket.socket(family, socket.SOCK_STREAM) as raw:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                raw.settimeout(left)
                try:
                    raw.connect(addr)
                except OSError:
                    continue
                with context.wrap_socket(raw, server_hostname=self.host) as secure:
                    with closing(HTTPSConnection(self.host, timeout=timeout, context=context)) as conn:
                        conn.sock = secure
                        conn.request("GET", request.selector, headers=dict(request.header_items()))
                        with conn.getresponse() as response:
                            self.status = response.status
                            if not 200 <= self.status < 300:
                                raise HTTPError(request.full_url, self.status, "閘道未接受請求", {}, None)
                            yield response
                            return
        raise OSError("無法連線至閘道")


def _nonnegative(value):
    value = number(value)
    if value < 0:
        raise ValueError("無效的用量")
    return value


def _percentage(label, remaining):
    if not 0 <= remaining <= 100:
        raise ValueError("無效的配額")
    return {"label": label, "value": str(remaining.quantize(Decimal("1"), rounding=ROUND_HALF_UP)) + "%"}


def _fraction(limit, used):
    limit, used = _nonnegative(limit), _nonnegative(used)
    if not limit:
        raise ValueError("缺少配額上限")
    return max(0, limit - used) * Decimal(100) / limit


def _lite(get):
    key = get("/key/info", optional=True)
    if key is None:
        today = datetime.now(timezone.utc).date()
        query = urlencode({"start_date": today.replace(day=1).isoformat(), "end_date": today.isoformat()})
        for scope in ("key", "user"):
            report = get(f"/{scope}/spend/report?{query}", optional=scope == "key")
            if report is None:
                continue
            if not isinstance(report, list) or not report:
                raise ValueError("尚無費用資料")
            return [row(scope.title() + " MTD USD", sum(_nonnegative(r["total_cost"]) for r in report), money=True)]
    key = key["info"]
    result = []
    def budget(info, scope):
        if info.get("spend") is None:
            return
        spent = _nonnegative(info["spend"])
        limit = _nonnegative(info.get("max_budget") or 0)
        if limit:
            result.append(row(scope + " USD", max(0, limit - spent), money=True))
        else:
            result.append(row(scope + " used USD", spent, money=True))
    budget(key, "Key")
    for scope in ("user", "team"):
        field = scope + "_id"
        identity = key.get(field)
        if identity is None:
            continue
        if not isinstance(identity, str) or not 1 <= len(identity) <= 256:
            raise ValueError("帳號範圍不符")
        data = get(f"/{scope}/info?" + urlencode({field: identity}))
        info = data[scope + "_info"]
        if info.get(field, data.get(field)) != identity or (field in data and data[field] != identity):
            raise ValueError("帳號範圍不符")
        budget(info, scope.title())
    return result


def _bifrost(data):
    if data.get("is_active", True) is not True:
        raise ValueError("虛擬金鑰未啟用")
    budgets, spend = [], []
    for budget in data.get("budgets") or []:
        if budget.get("current_usage") is None:
            continue
        limit = _nonnegative(budget.get("max_limit") or 0)
        extra = _nonnegative(budget.get("override_amount") or 0)
        mode = budget.get("override_mode")
        if mode == "forever" or (mode == "cycles" and _nonnegative(budget.get("override_cycles_remaining") or 0) > 0):
            limit += extra
        used = _nonnegative(budget["current_usage"])
        if limit:
            budgets.append(_fraction(limit, used))
        else:
            spend.append(used)
    result = []
    if budgets:
        result.append(_percentage("Budget", min(budgets)))
    elif len(spend) == 1:
        result.append(row("Used USD", spend[0], money=True))
    rates = data.get("rate_limits") or [data.get("rate_limit") or {}]
    for dimension, label in (("request", "Requests"), ("token", "Tokens")):
        remaining = [_fraction(r[dimension + "_max_limit"], r[dimension + "_current_usage"]) for r in rates
                     if r.get(dimension + "_current_usage") is not None and _nonnegative(r.get(dimension + "_max_limit") or 0) > 0]
        if remaining:
            result.append(_percentage(label, min(remaining)))
    return result


def _proxy(data):
    summary = data.get("summary") or {}
    stats = list(data["providers"].values())
    remaining = []
    for provider in stats:
        groups = provider.get("quota_groups") or []
        for group in groups.values() if isinstance(groups, dict) else groups:
            if group.get("remaining_percent") is not None:
                remaining.append(_nonnegative(group["remaining_percent"]))
    result = [_percentage("Quota", min(remaining))] if remaining else []
    for field, label in (("total_requests", "Requests"), ("total_tokens", "Tokens")):
        if summary.get(field) is not None:
            result.append(row(label, _nonnegative(summary[field])))
        elif stats and field == "total_requests" and all(p.get(field) is not None for p in stats):
            result.append(row(label, sum(_nonnegative(p[field]) for p in stats)))
    return result


def _sub2(data):
    if data.get("isValid", True) is not True:
        raise ValueError("無效的群組金鑰")
    if data.get("mode") == "quota_limited":
        pool = data["quota"]
        result = [_percentage("Quota", _fraction(pool["limit"], pool["used"]))]
        for rate in data.get("rate_limits") or []:
            if rate.get("window") in ("5h", "7d") and rate.get("limit"):
                result.append(_percentage(rate["window"], _fraction(rate["limit"], rate["used"])))
        return result[:3]
    if data.get("mode") != "unrestricted":
        raise ValueError("無法辨識帳務範圍")
    if isinstance(data.get("subscription"), dict):
        sub = data["subscription"]
        return [_percentage(label, _fraction(sub[period + "_limit_usd"], sub[period + "_usage_usd"]))
                for period, label in (("daily", "Daily"), ("weekly", "7d"), ("monthly", "Month"))
                if sub.get(period + "_limit_usd") and sub.get(period + "_usage_usd") is not None]
    if data.get("unit", "USD") != "USD":
        raise ValueError("幣別不符")
    return [row("Wallet USD", data["balance"], money=True)]


def fetch(provider, secret, read, scope=None):
    if provider not in PROVIDERS or not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError("無效的閘道設定")
    opener = GatewayOpener(scope)
    headers = {"Accept": "application/json", "User-Agent": "QuotaDesk/1"}
    if provider == "bifrost":
        headers["x-bf-vk"] = secret
    else:
        headers["Authorization"] = "Bearer " + secret

    def get(route, optional=False):
        request = Request("https://" + opener.host + route, headers=headers)
        opener.status = None
        try:
            data = read(request, opener=opener)
        except ValueError:
            if optional and opener.status in (401, 403, 404):
                return None
            raise
        if isinstance(data, dict) and data.get("error"):
            raise ValueError("無法取得閘道用量")
        return data

    if provider == "litellm":
        result = _lite(get)
    elif provider == "bifrost":
        result = _bifrost(get("/api/governance/virtual-keys/quota"))
    elif provider == "llmproxy":
        result = _proxy(get("/v1/quota-stats"))
    else:
        result = _sub2(get("/v1/usage"))
    if not result:
        raise ValueError("閘道未提供可顯示的用量")
    return result
