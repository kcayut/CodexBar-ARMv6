"""Pi 本機的 HTTPS 訂閱管理頁。"""

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from html import escape
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo, available_timezones

from argon2.low_level import Type, hash_secret_raw

if __package__:
    from . import agy_cli, agy_service, codex_rpc, copilot_login, device_settings, panel_feed
    from .provider_guides import GUIDES
    from .web_text import ENGLISH, SETUP_GUIDES
    from .providers import ADAPTERS, PROVIDERS, UPSTREAM_CATALOG, ProviderError, exchange_openrouter_code, fetch
    from .state import Store
else:
    import copilot_login
    from provider_guides import GUIDES
    import agy_cli
    import agy_service
    import codex_rpc
    import device_settings
    import panel_feed
    from web_text import ENGLISH, SETUP_GUIDES
    from providers import ADAPTERS, PROVIDERS, UPSTREAM_CATALOG, ProviderError, exchange_openrouter_code, fetch
    from state import Store


ALL_GUIDES = GUIDES | {key: guide for adapter in ADAPTERS for key, guide in adapter.SETUP_GUIDES.items()} | SETUP_GUIDES
ENGLISH = {key: label for adapter in ADAPTERS for key, label in adapter.ENGLISH.items()} | ENGLISH
HOME = Path(os.environ.get("QUOTA_DESK_HOME", Path.home() / ".local/share/quota-desk"))
SESSION_SECONDS = 8 * 3600
COOKIE = "__Host-qd_session"
CSS_TEXT = Path(__file__).with_name("web.css").read_text(encoding="utf-8")
CSS_URL = "/web.css?v=" + hashlib.sha256(CSS_TEXT.encode()).hexdigest()
# Verified provider documents in the v0.84.0 release. Future IDs use the published directory.
UPSTREAM_DOCS = {slug.replace("-", ""): slug for slug in """
abacus abliteration aerostack aiand aixy alibaba-token-plan amp atlascloud augment azure-openai
bedrock bifrost chatbox chutes claudeplatform clawrouter clinepass codebuff coderabbit command-code
copilot cosmic cursor deepgram deepinfra devin devpass doubao elevenlabs exa factory fal fireworks
flora futureagi gemini gitkraken grok groq helmcode huggingface hyper ibm-bob jetbrains kilo kimi
kiro langdock linkup litellm lithosai llm-proxy llmman longcat manus mimo minimax mistral moonshot
munito muse museai neuralwatt notion nous ollama openai opencode opencodego opendesign parallel
perplexity pi poe qoder qwen-cloud raycast replicate sailresearch sakana siliconflow sofya soniox
stepfun sub2api synthetic t3chat tavily tinyapi traecn tripo typesafe v0 venice vercel vertexai warp
wayfinder windsurf workbuddy xai xapi xkiro zai zed zenmux zoommate
""".split()}
UPSTREAM_DOCS["alibaba"] = "alibaba-coding-plan"
POPULAR = {key: rank for rank, key in enumerate((
    "codex", "claude", "gemini", "antigravity", "openai", "deepseek", "copilot", "cursor",
    "openrouter", "perplexity", "grok", "xai", "claudeplatform", "vertexai", "azureopenai",
    "bedrock", "mistral", "huggingface", "ollama", "qwencloud", "kimi", "moonshot",
    "windsurf", "kiro", "vercel", "notion", "groq", "elevenlabs", "replicate", "poe",
))}
SEARCH_ALIASES = {
    "codex": "OpenAI ChatGPT 聊天機器人", "openai": "ChatGPT Platform", "claude": "Anthropic 克勞德",
    "claudeplatform": "Anthropic Console 克勞德", "gemini": "Google 谷歌 雙子星 双子星",
    "antigravity": "Google Gemini 谷歌 反重力", "deepseek": "深度求索 深度探索",
    "copilot": "GitHub 微軟 微软", "azureopenai": "Microsoft 微軟 微软",
    "vertexai": "Google Cloud 谷歌雲 谷歌云", "bedrock": "Amazon 亞馬遜 亚马逊",
    "xai": "Grok", "grok": "xAI", "qwencloud": "通義千問 通义千问 阿里雲 阿里云",
    "alibaba": "阿里巴巴 阿里雲 阿里云", "kimi": "月之暗面", "moonshot": "月之暗面",
    "doubao": "字節跳動 字节跳动 豆包", "zai": "智譜 智谱", "mimo": "小米",
    "huggingface": "抱抱臉 抱抱脸", "mistral": "密斯特拉", "siliconflow": "矽基流動 硅基流动",
}
PANEL_FIELDS = ("row1", "row2", "row3")  # Bookmarked previews and forms from the three-row editor.
DISPLAY_PATH = "/settings/display"
DISPLAY_PATHS = (DISPLAY_PATH, "/display")
PREVIEW_PATHS = tuple(path + "/preview.png" for path in DISPLAY_PATHS)
DISPLAY_ERROR = "請確認供應商選擇、排列和預覽頁碼。"
NOTICES = {"/saved": "已儲存帳號，下一次擷取會使用新憑證。", "/updated": "已更新帳號狀態。", "/removed": "已移除帳號。"}
STATUS = {"ok": "已更新", "stale": "已過期", "unavailable": "暫時無法取得", "pending": "等待擷取",
          "expired": "憑證已到期", "unauthorized": "需要重新授權", "disabled": "已停用"}
AGY_PENDING = ("starting", "authorize", "verifying", "checking_quota", "quota_retry")
AGY_REFRESH = ("booting", "starting", "verifying", "checking_quota")
AGY_MAX_SUBMISSIONS = 3
AGY_REISSUE_REASONS = ("exchange_failed", "exchange_unconfirmed")
AGY_TOKEN_DENIED = "手動存取權杖驗證失敗。請確認這個權杖仍有效，且可讀取 Antigravity 個人配額。"
AGY_INPUT_ERROR = "尚未送出。請按 Google 完成頁的「Copy」複製授權碼。若貼網址，網址須仍含 code 參數；只有完成頁網址時請改按「Copy」。"
AGY_PROMPT_OPEN = "官方程式仍在等待輸入。請重新貼上本次 Google 回覆的授權碼或完成頁面網址。"
AGY_ERRORS = {
    "start_failed": "Pi 未能取得官方程式的 Google 登入連結，尚未查詢配額。",
    "code_timeout": "等待輸入授權碼的時間已過，尚未查詢配額。",
    "exchange_failed": "官方程式回報 Google 授權碼交換失敗，尚未查詢配額。",
    "exchange_unconfirmed": "官方程式在交換 Google 授權碼時失敗，無法確認 Google 拒絕的原因。尚未查詢配額。",
    "exchange_tls_timeout": "Pi 連到 Google 權杖端點時，TLS 安全連線逾時。Pi 尚未收到 Google 對授權碼的判定，也尚未查詢配額。",
    "login_timeout": "Pi 已送出授權碼，官方程式未在時限內確認登入。尚未查詢配額。",
    "credential_store_failed": "官方程式無法在 Pi 儲存這次登入，尚未查詢配額。",
    "login_cli_failed": "官方程式已結束，無法確認 Google 是否接受授權碼。尚未查詢配額。",
    "retry_expired": "Google 登入曾成功，但 Pi 保留這次登入以重試配額的期限已過。",
}
AGY_QUOTA_ERRORS = {
    "activation_store_failed": "Google 登入及配額查詢已成功，但 Pi 無法儲存連結狀態。請檢查儲存空間和權限後重試。",
    "quota_timeout": "Google 登入已完成，Pi 查詢配額時逾時。可沿用這次登入重試。",
    "quota_command_failed": "Google 登入已完成，但官方 CLI 的配額查詢未成功。可沿用這次登入重試。",
    "quota_unavailable": "Google 登入已完成，但 Pi 暫時讀不到配額。請重試配額查詢，可沿用這次登入。",
}


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def write_private(path, record):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        tmp = Path(output.name)
        try:
            json.dump(record, output)
            output.flush()
            os.fsync(output.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def prepare_home(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.chmod(0o700)


@contextmanager
def setup_lock(home):
    # The SSH command and the web process must agree on which unused code is valid.
    with os.fdopen(os.open(home / "web-setup.lock", os.O_CREAT | os.O_RDWR, 0o600), "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def issue_setup_code(home, display=False):
    prepare_home(home)
    with setup_lock(home):
        visible = home / "pair-display.json"
        challenge = home / "setup-code.json"
        if (home / "admin-password.json").exists():
            panel_feed.publish_pair(home, revoke=True)
            visible.unlink(missing_ok=True)
            challenge.unlink(missing_ok=True)
            if display:
                return None
            raise ValueError("管理密碼已設定，請使用管理頁登入。")
        now = int(time.time())
        pending = read_json(challenge)
        if display and pending.get("expires", 0) > now:
            if pending.get("kind") != "display":
                panel_feed.publish_pair(home, revoke=True)
                return None  # A locally requested SSH code takes precedence.
            panel = read_json(visible)
            code = panel.get("code", "")
            if (panel.get("expires") == pending["expires"] and isinstance(code, str)
                    and hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), pending["hash"])):
                panel_feed.publish_pair(home)
                return None
        code = f"{secrets.randbelow(100_000_000):08d}" if display else secrets.token_urlsafe(18)
        expires = now + 600
        panel_feed.publish_pair(home, revoke=True)
        write_private(challenge, {"hash": hashlib.sha256(code.encode()).hexdigest(), "expires": expires,
                                  "kind": "display" if display else "ssh"})
        if display:
            write_private(visible, {"code": code, "expires": expires})
            panel_feed.publish_pair(home)
            return None
        visible.unlink(missing_ok=True)
        return code


# Keep the cost in the format identifier so an existing record is always verified with its original cost.
ADMIN_KDF = "argon2id-v19-m9216-t4-p1"


def admin_digest(password, salt):
    return hash_secret_raw(password.encode(), bytes.fromhex(salt), time_cost=4, memory_cost=9216,
                           parallelism=1, hash_len=32, type=Type.ID, version=19).hex()


def new_admin_record(password):
    salt = secrets.token_hex(16)
    return {"kdf": ADMIN_KDF, "salt": salt, "hash": admin_digest(password, salt)}


def verify_admin_password(home, password):
    if not 1 <= len(password) <= 256:
        return False
    path = home / "admin-password.json"
    try:
        record = read_json(path)
    except (UnicodeError, json.JSONDecodeError):
        return False
    if not isinstance(record, dict):
        return False
    salt, stored = record.get("salt"), record.get("hash")
    if (not isinstance(salt, str) or not re.fullmatch(r"[0-9a-f]{32}", salt)
            or not isinstance(stored, str) or not re.fullmatch(r"[0-9a-f]{64}", stored)):
        return False
    if record.get("kdf") == ADMIN_KDF:
        return hmac.compare_digest(admin_digest(password, salt), stored)
    if "kdf" in record:
        return False
    legacy = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 600_000).hex()
    if not hmac.compare_digest(legacy, stored):
        return False
    try:
        with setup_lock(home):
            if read_json(path) != record:
                return False
            write_private(path, new_admin_record(password))
    except OSError:
        # If the SD card is full or read-only, keep accepting the verified legacy record and retry next time.
        return read_json(path) == record
    return True


def redeem(home, code, password):
    with setup_lock(home):
        pending = read_json(home / "setup-code.json")
        if pending.get("kind") == "display" and re.fullmatch(r"[0-9]{4} [0-9]{4}", code):
            code = code.replace(" ", "")
        if ((home / "admin-password.json").exists() or pending.get("expires", 0) <= time.time()
                or not hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), pending.get("hash", ""))):
            return False
        panel_feed.publish_pair(home, revoke=True)
        write_private(home / "admin-password.json", new_admin_record(password))
        (home / "setup-code.json").unlink(missing_ok=True)
        (home / "pair-display.json").unlink(missing_ok=True)
        return True


def fingerprint(cert):
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return hashlib.sha256(der).digest().hex(":").upper()


@lru_cache(maxsize=1)
def zone_options():
    return "".join(f'<option value="{escape(name)}"></option>' for name in sorted(available_timezones())
                   if not name.startswith(("posix/", "right/", "SystemV/")) and name not in ("localtime", "posixrules"))


def scope_limit(info):
    return info.get("scope_max", 16384 if info.get("scope_secret") else 256)


class Screens:
    def __init__(self, preferences, store_factory=None):
        self.store_factory = store_factory
        self.prefs = preferences
        self.language = preferences["language"]

    def text(self, source):
        if isinstance(source, tuple):
            return source[1 if self.language == "en" else 0]
        return ENGLISH.get(source, source) if self.language == "en" else source

    def minutes(self, interval):
        return self.text("1 分鐘") if interval == 1 else self.text("{interval} 分鐘").format(interval=interval)

    def page(self, title, content, active=""):
        t = self.text
        controls = ""
        if active:
            links = []
            for href, label in (("/", "訂閱管理"), ("/settings", "本機設定")):
                current = ' aria-current="page"' if href == active else ""
                links.append(f'<a href="{href}"{current}>{t(label)}</a>')
            controls = (f'<nav aria-label="{t("主要導覽")}">{"".join(links)}</nav>'
                        f'<form method="post" action="/logout"><button class="text">{t("登出")}</button></form>')
        return f"""<!doctype html><html lang="{self.language}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{t(title)} · Quota Desk</title>
<link rel="stylesheet" href="{CSS_URL}"></head><body><header><b lang="en">Quota Desk</b>{controls}</header>
<main>{content}</main></body></html>"""

    def auth_page(self, setup=False, message=""):
        t = self.text
        title = "設定管理密碼" if setup else "管理員登入"
        instructions = ("請開啟瀏覽器的憑證資訊，核對 SHA-256 指紋的前 32 個十六進位字元與電子紙相同，"
                        "再輸入電子紙上的 8 位數設定碼。也可透過已配對的 SSH 核對完整指紋並取得設定碼。")
        if setup:
            fields = f"""<p>{t(instructions)}</p><label>{t("一次性設定碼")}<input name="code" autocomplete="one-time-code" maxlength="128" required></label>
<label>{t("新管理密碼（至少 12 字元）")}<input type="password" name="password" autocomplete="new-password" minlength="12" maxlength="256" required></label>
<label>{t("再次輸入密碼")}<input type="password" name="confirm" autocomplete="new-password" maxlength="256" required></label>"""
        else:
            verify = ("On a new browser or after a certificate change, verify the certificate’s SHA-256 fingerprint "
                      "against your saved copy or through an already paired SSH connection before signing in."
                      if self.language == "en" else
                      "第一次用這個瀏覽器登入，或憑證變更時，請先將憑證的 SHA-256 指紋與已保存的指紋核對，"
                      "也可經已配對的 SSH 連線確認，再輸入管理密碼。")
            fields = (f'<p>{verify}</p><label>{t("管理密碼")}<input type="password" name="password" '
                      'autocomplete="current-password" maxlength="256" required></label>')
        retry = f'<p><a href="/setup">{t("重新讀取設定狀態")}</a></p>' if setup and message else ""
        notice = f'<p role="alert">{t(message)}</p>' if message else ""
        return self.page(title, f'<section class="auth"><h1>{t(title)}</h1>{notice}{retry}'
                         f'<form method="post" action="{"/setup" if setup else "/login"}">{fields}'
                         f'<button>{t("設定密碼" if setup else "登入")}</button></form></section>')

    def external_link(self, label, url, css=""):
        return (f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer" class="{css}">'
                f'{escape(self.text(label))}</a>')

    def setup_guide(self, provider, authorization_url, codex_flow=None, agy_flow=None, code_error=""):
        t = self.text
        guide = ALL_GUIDES[provider]
        instructions = guide["steps"]
        if provider == "codex" and ((codex_flow or {}).get("phase") or codex_rpc.available()):
            phase = codex_flow.get("phase") if codex_flow else None
            if phase == "authorize":
                action = (self.external_link("前往 ChatGPT 授權", codex_flow["url"], css="guide-action")
                          + f'<p>{t("裝置碼")} <strong>{escape(codex_flow["code"])}</strong></p>')
            elif phase == "starting":
                action = f'<p role="status">{t("Pi 正在向 Codex 取得裝置碼。")}</p>'
            else:
                action = (f'<form method="post" action="/codex/start"><button>{t("使用 ChatGPT 連結 Codex")}</button></form>')
                if phase:
                    action += f'<p role="status">{t(codex_flow["message"])}</p>'
            if phase in ("starting", "authorize"):
                action += (f'<a href="/account/codex">{t("重新查看登入狀態")}</a>'
                           f'<form method="post" action="/codex/cancel"><button class="text">{t("取消登入")}</button></form>')
            action += " " + self.external_link(*guide["entry"])
            instructions = ("在這裡按「使用 ChatGPT 連結 Codex」，向 Pi 索取裝置碼。",
                            "開啟官方授權頁，以平常的 ChatGPT 帳號輸入裝置碼。若頁面要求啟用裝置碼登入，請依提示至帳號安全設定開啟。",
                            "回到這一頁查看連結結果。Pi 會自行查詢額度及更新授權。")
        elif provider == "antigravity" and agy_flow is not None:
            phase = agy_flow["phase"]
            instructions = guide["cli_steps"] if phase == "idle" else ()
            generation = escape(agy_flow.get("generation") or "")
            field = f'<input type="hidden" name="generation" value="{generation}">'
            if phase == "authorize" and agy_cli.valid_google_url(agy_flow.get("url")):
                help_text = "請按 Google 完成頁的「Copy」複製授權碼。若貼網址，網址須仍含 code 參數；只有完成頁網址時請改按「Copy」。送出前可以修改。輸入時限從 Pi 取得登入連結起算 10 分鐘。"
                invalid = ' aria-invalid="true"' if code_error else ""
                hint = f'<p id="code-help" role="alert">{t(code_error)}</p>' if code_error else f'<p id="code-help">{t(help_text)}</p>'
                action = (self.external_link("前往 Google 授權", agy_flow["url"], css="guide-action")
                          + f'{hint}<form id="google-code" method="post" action="/antigravity/submit">{field}<label>{t("Google 一次性授權碼或完成頁面網址")}'
                          '<input type="password" name="code" required autocomplete="off" spellcheck="false" '
                          f'aria-describedby="code-help"{invalid} autocapitalize="none" maxlength="4096"></label>'
                          f'<button>{t("送出授權碼")}</button></form>')
            elif phase in AGY_REFRESH:
                text = {"booting": "Pi 的 Google 登入服務正在啟動。頁面會自動更新。",
                        "starting": "Pi 正在啟動 Antigravity。這台 Pi Zero 實測約 4～7 分鐘後會自動顯示 Google 授權連結。",
                        "verifying": "Pi 已收到一次性授權碼，正在等待 Google 確認登入。請保持此頁開啟。",
                        "checking_quota": "Google 登入已完成。Pi 正在查詢 Gemini 配額，可能還需幾分鐘，結果會自動顯示。"}[phase]
                action = f'<p role="status">{t(text)}</p><a href="/account/antigravity">{t("重新查看登入狀態")}</a>'
            elif phase == "quota_retry":
                text = AGY_QUOTA_ERRORS.get(agy_flow.get("reason"), AGY_QUOTA_ERRORS["quota_unavailable"])
                action = (f'<p role="status">{t(text)}</p><form method="post" action="/antigravity/retry">{field}'
                          f'<button>{t("重新查詢配額")}</button></form>')
            elif phase == "error":
                reason = AGY_ERRORS.get(agy_flow.get("reason"), AGY_ERRORS["login_cli_failed"])
                restart = ("這次登入已結束。連線恢復後，可再取得新的 Google 登入連結。"
                           if agy_flow.get("reason") == "exchange_tls_timeout" else
                           "這次登入已結束。請開啟新的 Google 登入連結，使用新授權頁回覆的授權碼。")
                action = (f'<p role="status">{t(reason)}</p><p>{t(restart)}</p>'
                          f'<form method="post" action="/antigravity/start"><button>{t("取得新的 Google 登入連結")}</button></form>')
                if agy_flow.get("retry_limit"):
                    action = f'<p>{t("本輪已自動補發兩次登入連結。")}</p>' + action
            elif phase == "done":
                action = (f'<p role="status">{t("Pi 已取得 Gemini 配額，已連結 Google 帳號。")}</p>'
                          f'<form method="post" action="/antigravity/start"><button class="text">{t("連結其他 Google 帳號")}</button></form>')
            else:
                action = f'<form method="post" action="/antigravity/start"><button>{t("使用 Google 帳號連結 Antigravity")}</button></form>'
            quota_stage = phase in ("checking_quota", "quota_retry", "done") or agy_flow.get("reason") == "retry_expired"
            heading = "第二步 · Gemini 配額查詢" if quota_stage else "第一步 · Google 帳號登入"
            if phase in ("starting", "authorize") and agy_flow.get("reissued"):
                notice = "上一次在交換授權碼時失敗，尚未查詢配額。請開啟這次的新連結，重新取得並貼上授權碼。"
                action = f'<p class="notice">{t(notice)}</p>' + action
            action = f'<h2>{t(heading)}</h2>{action}'
            if phase in AGY_PENDING:
                cancel_label = "取消這次連結" if quota_stage else "取消登入"
                action += (f'<form method="post" action="/antigravity/cancel">{field}'
                           f'<button class="text">{t(cancel_label)}</button></form>')
            action += " " + self.external_link(*guide["entry"])
        elif provider == "copilot":
            action = f'<a class="guide-action" href="/copilot/link">{t("使用 GitHub 帳號授權")}</a>'
        elif provider != "openrouter":
            action = self.external_link(*guide["entry"], css="guide-action") if guide.get("entry") else ""
        elif authorization_url:
            action = self.external_link("前往 OpenRouter 授權", authorization_url, css="guide-action")
        else:
            action = (f'<form method="post" action="/openrouter/start">'
                      f'<button>{t("開始 OpenRouter 登入")}</button></form>')
        steps = "<ol>" + "".join(f'<li>{escape(t(step))}</li>' for step in instructions) + "</ol>" if instructions else ""
        links = list(guide["docs"])
        if provider not in SETUP_GUIDES and provider in UPSTREAM_DOCS:
            upstream = f"https://github.com/steipete/CodexBar/blob/v0.84.0/docs/{UPSTREAM_DOCS[provider]}.md"
            if all(url != upstream for _, url in links):
                links.append(("閱讀 CodexBar 的服務文件", upstream))
        docs = "".join(self.external_link(label, url) for label, url in links)
        return (f'<section class="setup-guide" aria-label="{t("設定步驟")}">{action}'
                f'{steps}<div class="guide-docs"><b>{t("官方文件")}</b>{docs}</div></section>')

    def credential_panel(self, provider, pending=False, cleanup=None, heading="憑證存取狀態"):
        t = self.text
        if self.store_factory and provider in PROVIDERS:
            try:
                status, can_revoke = self.store_factory().credential_status(provider)
            except (OSError, ValueError, sqlite3.DatabaseError):
                status, can_revoke = "暫時無法讀取憑證狀態", provider in PROVIDERS
        else:
            status, can_revoke = "Pi 未儲存憑證", False
        if cleanup:
            status = cleanup
            can_revoke = can_revoke or cleanup == "暫存登入清除失敗，可重試"
        control = t("撤銷此 Pi 的存取權")
        if pending or can_revoke:
            action = (f'<details><summary>{control}</summary><p>{t("這會停止此 Pi 使用該憑證。其他裝置仍可使用原有授權。")}</p>'
                      f'<form method="post" action="/revoke/{escape(provider)}">'
                      f'<button class="danger">{t("確認撤銷")}</button></form></details>')
        else:
            action = f'<button type="button" disabled>{control}</button>'
        waiting = f'<p>{t("授權程序進行中")}</p>' if pending and provider != "antigravity" else ""
        return (f'<section class="credential-status"><h2>{t(heading)}</h2>'
                f'<p role="status">{t(status)}</p>{waiting}{action}</section>')

    def account_form(self, provider, error="", authorization_url=None, codex_flow=None, pending=False, agy_flow=None, token_only=False):
        t = self.text
        phase = (agy_flow or {}).get("phase")
        status = self.credential_panel(provider, pending or bool(authorization_url) or phase in AGY_PENDING
                                       or (codex_flow or {}).get("phase") in ("starting", "authorize"),
                                       (codex_flow or {}).get("cleanup"),
                                       "Pi 目前儲存的帳號狀態" if provider == "antigravity" else "憑證存取狀態")
        if provider not in PROVIDERS:
            if provider in GUIDES:
                description = escape(t(GUIDES[provider]["status"]))
                guide = self.setup_guide(provider, None)
                return self.page("服務資訊", f'<section class="auth account"><h1>{escape(UPSTREAM_CATALOG[provider])}</h1>'
                                 f'<p>{description}</p>{guide}{status}</section>', "/")
            slug = UPSTREAM_DOCS.get(provider, "provider-ids")
            label = "閱讀 CodexBar 的服務文件" if slug != "provider-ids" else "查看 CodexBar 服務名錄"
            reference = self.external_link(label, f"https://github.com/steipete/CodexBar/blob/v0.84.0/docs/{slug}.md")
            return self.page("服務資訊", f'<section class="auth account"><h1>{escape(UPSTREAM_CATALOG[provider])}</h1>'
                             f'{status}<p>{reference}</p></section>', "/")
        info = PROVIDERS[provider]
        hint = escape(t(info["hint"]))
        name = escape(info["name"])
        field = info["credential"]
        code_error = error if phase == "authorize" and error in (AGY_INPUT_ERROR, AGY_PROMPT_OPEN) else ""
        alert = f'<p role="alert">{escape(t(error))}</p>' if error and not code_error else ""
        guide = self.setup_guide(provider, authorization_url, codex_flow, agy_flow, code_error) if provider in ALL_GUIDES else ""
        if provider not in SETUP_GUIDES:
            guide = f'<p>{hint}</p>' + guide
        if provider == "claude":
            return self.page("服務資訊", f'<section class="auth account"><h1>{name}</h1>'
                             f'<p>{t("Pro／Max 訂閱用量")}</p>{status}{guide}</section>', "/")
        if not field:
            return self.page("服務資訊", f'<h1>{name}</h1>{status}{guide}', "/")
        scope = ""
        if info.get("scope_label"):
            scope_type = "password" if info.get("scope_secret") else "text"
            required = "" if info.get("scope_optional") else " required"
            scope = (f'<label>{escape(t(info["scope_label"]))}<input type="{scope_type}" name="scope"{required} maxlength="{scope_limit(info)}" '
                     'autocomplete="off" spellcheck="false" autocapitalize="none"></label>'
                     f'<small>{escape(t(info.get("scope_hint", "")))}</small>')
        field_type = "text" if info.get("credential_public") else "password"
        form = f"""<form method="post" action="/account/{provider}">{scope}
<label>{escape(t(field))}<input type="{field_type}" name="secret" required autocomplete="off"
spellcheck="false" autocapitalize="none" maxlength="16384"></label><button>{t("驗證配額並連結" if provider == "antigravity" else "儲存帳號")}</button></form>"""
        if provider == "antigravity" and token_only:
            back = f'<a href="/account/antigravity">{t("返回 Google 帳號連結")}</a>'
            return self.page("設定帳號", f'<section class="auth account"><h1>{t("使用既有 Google 存取權杖（進階）")}</h1>{alert}'
                             f'<p>{t("要使用瀏覽器登入 Google，請返回帳號連結頁。此欄位只接受已獲授權的存取權杖。")}</p>'
                             f'{back}{form}</section>', "/")
        if provider == "antigravity" and agy_flow is not None:
            advanced = (f'<p><a href="/antigravity/token">{t("使用既有 Google 存取權杖（進階）")}</a></p>'
                        if phase in ("idle", "done", "error") else "")
            return self.page("設定帳號", f'<section class="auth account"><h1>{name}</h1>{alert}{guide}{status}{advanced}</section>', "/")
        if provider in ("codex", "antigravity", "openrouter", "copilot"):
            label = t("使用已有的 API 金鑰" if provider == "openrouter" else "使用已有的存取權杖")
            form = f'<details class="credential-option"><summary>{label}</summary><p>{hint}</p>{form}</details>'
        if provider == "openrouter" and authorization_url:
            form = (f'<form method="post" action="/openrouter/finish"><label>{t("OpenRouter 一次性授權碼")}'
                    f'<input type="password" name="code" required autocomplete="off" spellcheck="false" '
                    f'autocapitalize="none" maxlength="1024"></label><button>{t("完成連結")}</button></form>{form}')
        return self.page("設定帳號", f'<section class="auth account"><h1>{name}</h1>{alert}{status}{guide}{form}</section>', "/")

    def agy_recovery(self, message="Pi 的 Google 登入服務暫時無法使用。"):
        t = self.text
        notice = t(message)
        return self.page("設定帳號", f'<section class="auth account"><h1>Antigravity</h1><p role="alert">{notice}</p>'
                         f'<a href="/account/antigravity">{t("重新查看登入狀態")}</a></section>', "/")

    def account_row(self, row):
        t = self.text
        provider = row["provider"]
        info = PROVIDERS.get(provider, {})
        name = UPSTREAM_CATALOG.get(provider) or info["name"]
        link = f'<a href="/account/{escape(provider)}">{escape(name)}</a>'
        if "configured" in row and info:
            details, actions = self.account_status(row, info)
        else:
            details = ""
            if info.get("credential"):
                state = "可設定帳號"
            elif provider == "claude":
                state = "Pro／Max · 官網查看；Pi 獨立登入待驗證"
            else:
                state = GUIDES.get(provider, {}).get("status", "Pi 尚未支援用量查詢")
            actions = f'<span class="availability">{escape(t(state))}</span>'
        return (f'<li class="provider-row"><div><h2>{link}</h2>{details}</div>'
                f'<div class="actions">{actions}</div></li>')

    def account_status(self, row, info):
        t = self.text
        provider = row["provider"]
        configured = row["configured"]
        auto_claude = provider == "claude" and row.get("source") == "auto"
        manual_claude = provider == "claude" and not auto_claude
        status = STATUS.get(row.get("status"), "等待擷取") if row["enabled"] or not configured else "已停用"
        last = row.get("last_success")
        zone = ZoneInfo(self.prefs["timezone"])
        when = datetime.fromtimestamp(last, zone).strftime("%Y/%m/%d %H:%M %Z") if last else t("尚無紀錄")
        if row["enabled"] and row.get("status") == "ok" and last and time.time() - last >= device_settings.stale_after(self.prefs["interval"]):
            status = "已過期"
        metrics = " · ".join(f'{escape(str(m["label"]))} {escape(str(m["value"]))}' for m in row.get("metrics", []))
        if metrics and manual_claude:
            metrics = f'{t("歷史手動記錄（剩餘額度）")} · {metrics}'
        elif metrics and auto_claude:
            metrics = f'{t("Pi 自動查詢（剩餘額度）")} · {metrics}'
        state_action = "disable" if row["enabled"] else "enable"
        state_label = t("停用" if row["enabled"] else "啟用")
        toggle = (f'<form method="post" action="/{state_action}/{provider}"><button class="text">{state_label}</button></form>'
                  if configured and (info["credential"] or manual_claude) else "")
        if manual_claude and row["enabled"] and last:
            status = "歷史資料"
        last_label = "手動記錄時間" if manual_claude else "最後成功"
        error = row.get("error")
        if provider == "antigravity" and not row.get("managed_login") and error == "憑證已失效或缺少額度查詢權限":
            error = AGY_TOKEN_DENIED
        note = t(error if error in ENGLISH else "用量暫時無法取得") if error else ""
        login = ""
        if provider in ("codex", "antigravity") and configured:
            identity = "ChatGPT 裝置登入 · Pi 自動續期" if provider == "codex" else "Google 登入 · Pi 自動續期"
            login = f'<p>{t(identity if row.get("managed_login") else "存取權杖 · 到期後需重新授權")}</p>'
        remove = (f'<details><summary>{t("移除")}</summary><form method="post" action="/remove/{provider}">'
                  f'<button class="text danger">{t("確認移除帳號")}</button></form></details>' if not auto_claude else "")
        usage = f'<b class="metrics">{metrics}</b>' if metrics else ""
        warning = f'<p>{escape(note)}</p>' if note else ""
        details = f'{usage}<p>{t(status)} · {t(last_label)} {escape(when)}</p>{login}{warning}'
        return details, toggle + remove

    def dashboard(self, rows, notice="", query=""):
        t = self.text
        accounts = {row["provider"]: row for row in rows if row["provider"] in PROVIDERS}
        catalog = {key: info["name"] for key, info in PROVIDERS.items()} | UPSTREAM_CATALOG
        words = unicodedata.normalize("NFKC", query).casefold().split()
        def matches(key):
            terms = " ".join((key, catalog[key], PROVIDERS.get(key, {}).get("name", ""), SEARCH_ALIASES.get(key, "")))
            text = unicodedata.normalize("NFKC", terms).casefold()
            return all(word in text for word in words)
        def priority(key):
            account = accounts.get(key, {})
            connected = account.get("configured") and account.get("source") != "manual"
            return (not connected, POPULAR.get(key, len(POPULAR)), catalog[key].casefold())
        ordered = sorted((k for k in catalog if matches(k)), key=priority)
        cards = "".join(self.account_row(accounts.get(key, {"provider": key})) for key in ordered)
        flash = f'<p class="notice" role="status">{escape(t(notice))}</p>' if notice else ""
        intro = t("Pi 每 {duration}查詢已連結服務的用量。").format(duration=self.minutes(self.prefs["interval"]))
        search = (f'<form method="get" action="/" role="search" class="catalog-search"><label>{t("搜尋 AI 服務商")}'
                  f'<input type="search" name="q" value="{escape(query)}" maxlength="120" '
                  f'placeholder="{t("名稱或別名，例如 Claude、深度求索")}"></label><button>{t("搜尋")}</button>'
                  + (f'<a href="/">{t("清除搜尋")}</a>' if query else "") + '</form>')
        empty = "" if cards else f'<p role="status">{t("沒有符合的服務商。")}</p>'
        return self.page("訂閱管理", f"""<h1>{t("訂閱管理")}</h1><p class="intro">{intro}</p>
{flash}{search}{empty}<ul class="provider-list" aria-label="{t("服務")}">{cards}</ul>""", "/")

    def settings_tabs(self, active):
        tabs = []
        for path, label in (("/settings", "一般設定"), (DISPLAY_PATH, "電子紙顯示")):
            current = ' aria-current="page"' if path == active else ""
            tabs.append(f'<a href="{path}"{current}>{self.text(label)}</a>')
        return f'<nav class="settings-tabs" aria-label="{self.text("本機設定")}">{"".join(tabs)}</nav>'

    def settings_page(self, saved=False, error=""):
        t = self.text
        def option(value, title, current):
            selected = " selected" if value == current else ""
            return f'<option value="{value}"{selected}>{title}</option>'
        languages = "".join(option(k, label, self.language) for k, label in (("zh-Hant", "繁體中文"), ("en", "English")))
        intervals = "".join(option(i, self.minutes(i), self.prefs["interval"])
                            for i in device_settings.INTERVALS)
        notice = f'<p class="notice" role="status">{t("已儲存本機設定。")}</p>' if saved else ""
        if error:
            notice = f'<p role="alert">{t(error)}</p>'
        return self.page("本機設定", f"""<section class="preferences"><h1>{t("本機設定")}</h1>{self.settings_tabs("/settings")}{notice}
<form method="post" action="/settings"><label>{t("語言")}<select name="language" aria-label="{t("語言")}">{languages}</select></label>
<label>{t("時區")}<input name="timezone" list="time-zones" value="{escape(self.prefs["timezone"])}" maxlength="100"
aria-describedby="zone-help" required></label><small id="zone-help">{t("選擇或輸入 IANA 時區，例如 Asia/Taipei。")}</small>
<datalist id="time-zones">{zone_options()}</datalist>
<label>{t("更新頻率")}<select name="interval" aria-label="{t("更新頻率")}" aria-describedby="interval-help">{intervals}</select></label>
<small id="interval-help">{t("黑白 V4 在畫面內容變動時局部刷新，開機時及之後定期全刷以清除殘影。其他黑白版本採用全刷。")}</small><button>{t("儲存設定")}</button>
</form></section>""", "/settings")

    def panel_choices(self):
        if not hasattr(self, "_panel_choices"):
            accounts = self.store_factory().list_accounts() if self.store_factory else ()
            linked = {r["provider"] for r in accounts if r["provider"] in PROVIDERS and r.get("configured")
                      and r.get("enabled") and r.get("source") != "manual"}
            saved = self.prefs.get("panel_rows", device_settings.DEFAULT_PANEL_ROWS)
            self._panel_choices = linked, set(saved) - linked
        return self._panel_choices

    def display_page(self, rows, *, page=0, draft=False, saved=False, error=""):
        t = self.text
        names = device_settings.PANEL_NAMES
        linked, retained = self.panel_choices()
        pages = device_settings.panel_pages(rows)
        order = ",".join(rows)
        fields = (f'<input type="hidden" name="rows" value="{escape(order)}">'
                  f'<input type="hidden" name="page" value="{page + 1}">')
        status = (f'<p role="alert">{escape(t(error))}</p>' if error else
                  f'<p class="notice" role="status">{t("已儲存電子紙顯示設定。")}</p>' if saved else "")
        count = t("已選 {n} 家供應商，共 {pages} 頁").format(n=len(rows), pages=len(pages))
        caption = t("預覽尚未儲存的排列") if draft else t("目前儲存的排列")
        def page_query(number):
            return escape(urlencode({"rows": order, "page": number + 1}))
        pager = []
        for target, label in ((page - 1, "上一頁"), (page + 1, "下一頁")):
            if 0 <= target < len(pages):
                pager.append(f'<a href="{DISPLAY_PATH}?{page_query(target)}">{t(label)}</a>')
        position = t("第 {n} 頁，共 {pages} 頁").format(n=page + 1, pages=len(pages))
        preview = f"""<section class="display-preview"><h2>{t("畫面預覽")}</h2>
<figure><img src="{DISPLAY_PATH}/preview.png?{page_query(page)}" width="250" height="122" alt="{t("電子紙用量畫面預覽")}">
<figcaption>{caption} · 250 × 122</figcaption></figure>
<div class="display-pager"><strong>{position}</strong>{"".join(pager)}</div></section>"""

        groups = []
        index = 0
        for number, providers in enumerate(pages, 1):
            items = []
            for key in providers:
                name = escape(names[key])
                controls = []
                for action, label, disabled in (("up", "上移", index == 0), ("down", "下移", index == len(rows) - 1),
                                                ("remove", "移除", len(rows) == 1)):
                    controls.append(f'<button name="edit" value="{action}:{key}" aria-label="{t(label)} {name}"'
                                    f'{" disabled" if disabled else ""}>{t(label)}</button>')
                items.append(f'<li><strong>{index + 1}. {name}</strong><span>{"".join(controls)}</span></li>')
                index += 1
            groups.append(f'<h3>{t("第 {n} 頁").format(n=number)}</h3>'
                          f'<ol class="display-order">{"".join(items)}</ol>')
        available = (linked | retained) - set(rows)
        additions = ""
        if available:
            choices = sorted(available, key=lambda k: (POPULAR.get(k, len(POPULAR)), names[k].casefold()))
            boxes = "".join(f'<label><input type="checkbox" name="add" value="{k}">{escape(names[k])}</label>'
                            for k in choices)
            additions = f"""<details class="display-add"><summary>{t("加入供應商")}</summary>
<form method="get" action="{DISPLAY_PATH}">{fields}<div class="display-choices">{boxes}</div>
<button>{t("加入所選供應商")}</button></form></details>"""
        connect = ("先到訂閱管理連結帳號，電子紙就能顯示真實用量。" if not linked else
                   "要加入其他服務商，請先在訂閱管理連結並啟用帳號。")
        return self.page("電子紙顯示", f"""<section class="preferences display-settings"><h1>{t("本機設定")}</h1>
{self.settings_tabs(DISPLAY_PATH)}{status}<div class="display-layout">{preview}
<section><h2>{t("顯示順序")}</h2><p>{count}</p>
<form method="get" action="{DISPLAY_PATH}" class="display-sort">{fields}{"".join(groups)}</form>
{additions}<p>{t(connect)} <a href="/">{t("訂閱管理")}</a></p>
<form method="post" action="{DISPLAY_PATH}"><input type="hidden" name="rows" value="{escape(order)}">
<button>{t("儲存至電子紙")}</button></form></section></div></section>""", "/settings")


class WebServer(ThreadingHTTPServer):
    def __init__(self, home=HOME, address=("0.0.0.0", 8443), store_factory=Store):
        prepare_home(home)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(home / "tls.crt"), str(home / "tls.key"))
        self.context, self.home, self.store_factory = context, home, store_factory
        self.session, self.expires = "", 0
        self.openrouter_flow = None
        self.copilot_flow = None
        self.antigravity_check = None
        self.agy_generation = None
        self.agy_submissions = 0
        self.agy_submitted_for = None
        self.codex_flow = None
        self.codex_workers = set()
        self.codex_cleanup_errors = set()
        self.failures = []
        self.login_lock = threading.Lock()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(8)
        self.hosts = {"localhost", "127.0.0.1", "quota-desk.local", socket.gethostname().removesuffix(".local") + ".local"}
        issue_setup_code(home, display=True)
        super().__init__(address, Handler)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(8)
        return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.close_request(request)
            return
        super().process_request(request, address)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, *_):
        pass  # Do not log request data or exceptions from the credential store.

    def current_openrouter_flow(self):
        if self.openrouter_flow and self.openrouter_flow["expires"] <= time.monotonic():
            self.openrouter_flow = None
        return self.openrouter_flow

    def agy_owner(self):
        return hashlib.sha256(self.session.encode("ascii")).hexdigest()

    def start_agy(self, *, reissue=False):
        generation = secrets.token_hex(16)
        self.antigravity_check = None
        if not reissue:
            self.agy_submissions = 0
        self.agy_submitted_for = None
        self.store_factory().expect_agy(generation)
        self.agy_generation = generation
        try:
            if agy_service.call("begin", owner=self.agy_owner(), generation=generation) != {"generation": generation}:
                raise ValueError
        except (OSError, ValueError):
            self.cancel_agy()
            raise
        return {"phase": "starting", "generation": generation, "reissued": reissue}

    def agy_status(self):
        try:
            flow = agy_service.call("login_status", owner=self.agy_owner())
        except TimeoutError:
            return {"phase": "booting"}
        except OSError:
            return None
        if not isinstance(flow, dict):
            raise ValueError
        phase, generation = flow.get("phase"), flow.get("generation")
        if phase == "idle":
            return {"phase": "idle"}
        if phase not in (*AGY_PENDING, "done", "error") or not isinstance(generation, str):
            raise ValueError
        if not re.fullmatch(r"[0-9a-f]{32}", generation) or generation != self.agy_generation:
            return {"phase": "idle"}
        if phase == "authorize" and not agy_cli.valid_google_url(flow.get("url")):
            raise ValueError
        safe = {"phase": phase, "generation": generation, "url": flow.get("url") if phase == "authorize" else None}
        reason = flow.get("reason")
        if isinstance(reason, str) and ((phase == "error" and reason in AGY_ERRORS)
                                      or (phase == "quota_retry" and reason in AGY_QUOTA_ERRORS)):
            safe["reason"] = reason
        if phase in ("starting", "authorize"):
            safe["reissued"] = self.agy_submissions > 0 and self.agy_submitted_for is None
        if phase == "error" and reason in AGY_REISSUE_REASONS:
            safe["retry_limit"] = self.agy_submissions >= AGY_MAX_SUBMISSIONS
        return safe

    def cancel_agy(self, *, keep_completed=False):
        self.agy_submissions = 0
        self.agy_submitted_for = None
        # The expected generation also fences off a late result when the broker is offline.
        generation = self.agy_generation
        if generation is None:
            return
        try:
            store = self.store_factory()
            if keep_completed:
                try:
                    finished = (self.agy_status() or {}).get("phase") == "done"
                except ValueError:
                    finished = False
                if finished:
                    store.sync_agy()
            store.cancel_agy(generation)
        finally:
            try:
                agy_service.call("cancel", owner=self.agy_owner(), generation=generation)
            except (OSError, ValueError):
                pass
        self.agy_generation = None

    def cancel_codex(self):
        flow, self.codex_flow = self.codex_flow, None
        if flow and flow.get("handle"):
            flow["handle"].close()

    def link_codex(self, flow):
        profile = self.home / flow["profile"]
        handle = None
        created = False
        adopted = False
        failure = "Codex 登入未完成或已逾時，請重新開始。"
        try:
            with self.lock:
                if self.codex_flow is not flow or time.monotonic() >= self.expires:
                    return
            profile.mkdir(mode=0o700)
            created = True
            handle = codex_rpc.start_login(profile)
            with self.lock:
                if self.codex_flow is not flow or time.monotonic() >= self.expires:
                    return
                flow.update(phase="authorize", handle=handle, url=handle.url, code=handle.code)
            handle.wait()
            handle.close()
            with self.lock:
                if self.codex_flow is not flow or time.monotonic() >= self.expires:
                    return
            failure = "Pi 無法讀取這個帳號的 Codex 額度，請重新連結。"
            limits = codex_rpc.read_limits(profile)
            with self.lock:
                if self.codex_flow is not flow or time.monotonic() >= self.expires:
                    return
                self.store_factory().activate_codex(profile, limits)
                adopted = True
        except (OSError, sqlite3.DatabaseError, ValueError):
            pass
        finally:
            if handle:
                handle.close()
            with self.lock:
                if created and not adopted:
                    try:
                        self.store_factory().discard_codex_profile(profile.name)
                    except OSError:
                        self.codex_cleanup_errors.add(profile.name)
                self.codex_workers.discard(profile.name)
                if self.codex_flow is flow:
                    flow.clear()
                    flow.update(phase="done" if adopted else "error",
                                message="已連結 Codex，Pi 已取得首次額度。" if adopted else failure)


class Handler(BaseHTTPRequestHandler):
    @property
    def screens(self):
        if not hasattr(self, "_screens"):
            self._screens = Screens(device_settings.load(self.server.home), self.server.store_factory)
        return self._screens

    def log_message(self, *_):
        pass

    def version_string(self):
        return "QuotaDesk"

    def send_error(self, code, message=None, explain=None):
        # http.server's default error page and reason phrase can include parts of the incoming request.
        self.close_connection = True
        self.send(code, self.screens.text("無法處理這個要求。"), headers=[("Connection", "close")],
                  mime="text/plain; charset=utf-8")

    def trusted_host(self):
        hosts = self.headers.get_all("Host") or []
        allowed = self.server.hosts | {self.connection.getsockname()[0]}
        return len(hosts) == 1 and hosts[0].lower() in {f"{h}:{self.server.server_port}" for h in allowed}

    def send(self, status, body="", headers=(), mime="text/html; charset=utf-8", cache_control="no-store"):
        errors = {400: "無法處理這個要求。", 403: "未授權的要求。", 404: "找不到這個頁面。",
                  413: "表單資料過大。", 415: "不支援的表單格式。"}
        if not body and status in errors:
            body = self.screens.text(errors[status])
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def redirect(self, path, cookie=None):
        headers = [("Location", path)]
        if cookie is not None:
            age = SESSION_SECONDS if cookie else 0
            headers.append(("Set-Cookie", f"{COOKIE}={cookie}; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}"))
        self.send(303, headers=headers)

    def signed_in(self):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except CookieError:
            return False
        item = jar.get(COOKIE)
        return bool(item and item.value.isascii() and self.server.session and self.server.expires > time.monotonic()
                    and hmac.compare_digest(self.server.session, item.value))

    def openrouter_url(self):
        flow = self.server.current_openrouter_flow()
        if not flow or not flow.get("verifier"):
            return None
        digest = hashlib.sha256(flow["verifier"].encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return "https://openrouter.ai/auth?" + urlencode({"code_challenge": challenge,
                                                           "code_challenge_method": "S256", "key_label": "Quota Desk"})

    def agy_same_origin(self):
        # A cross-site navigation must not consume the retry authorized by the original code submission.
        origin = "https://" + self.headers["Host"]
        origins = self.headers.get_all("Origin") or []
        site = self.headers.get_all("Sec-Fetch-Site") or []
        referer = self.headers.get_all("Referer") or []
        if (origins and origins != [origin]) or (site and site not in (["same-origin"], ["none"])):
            return False
        if referer:
            return referer == [origin + "/account/antigravity"]
        return site == ["same-origin"]

    def agy_account(self, form=None):
        with self.server.lock:
            if not self.signed_in():
                return self.send(403)
            try:
                server = self.server
                flow = server.agy_status()
                phase = (flow or {}).get("phase")
                if phase == "booting":
                    headers = [("Refresh", "8; url=/account/antigravity"), ("Retry-After", "8")]
                    return self.send(200 if form is None else 503, self.screens.account_form("antigravity", agy_flow=flow), headers)
                if form is None:
                    if self.path == "/antigravity/token":
                        if phase in AGY_PENDING:
                            return self.redirect("/account/antigravity")
                        return self.send(200, self.screens.account_form("antigravity", token_only=True))
                    if (phase == "error" and flow.get("reason") in AGY_REISSUE_REASONS
                            and server.agy_submitted_for == (server.agy_owner(), flow["generation"])
                            and 0 < server.agy_submissions < AGY_MAX_SUBMISSIONS and self.agy_same_origin()):
                        flow = server.start_agy(reissue=True)
                        phase = flow["phase"]
                    if phase == "done":
                        server.store_factory().sync_agy()
                    headers = [("Refresh", "8; url=/account/antigravity")] if phase in AGY_REFRESH else []
                    page = self.screens.account_form("antigravity", agy_flow=flow, pending=server.antigravity_check is not None)
                    return self.send(200, page, headers)
                if flow is None:
                    return self.send(503, self.screens.agy_recovery())
                if self.path == "/antigravity/start":
                    if form:
                        return self.send(400)
                    if phase not in AGY_PENDING:
                        server.start_agy()
                else:
                    required = {"generation", "code"} if self.path == "/antigravity/submit" else {"generation"}
                    if form.keys() != required:
                        return self.send(400)
                    changed = "Google 登入狀態已變更，請重新開啟設定頁。"
                    cancel_ended = self.path == "/antigravity/cancel" and phase == "error"
                    if form["generation"] != flow.get("generation") or (phase not in AGY_PENDING and not cancel_ended):
                        return self.send(409, self.screens.account_form("antigravity", changed, agy_flow=flow))
                    if self.path == "/antigravity/cancel":
                        server.cancel_agy()
                    elif self.path == "/antigravity/retry":
                        if phase != "quota_retry":
                            return self.send(409, self.screens.account_form("antigravity", changed, agy_flow=flow))
                        agy_service.call("retry_quota", owner=server.agy_owner(), generation=form["generation"])
                    else:
                        if phase != "authorize":
                            return self.send(409, self.screens.account_form("antigravity", changed, agy_flow=flow))
                        code = agy_cli.normalize_code(form["code"], flow.get("url"))
                        if code is None:
                            return self.send(400, self.screens.account_form("antigravity", AGY_INPUT_ERROR, agy_flow=flow))
                        try:
                            reply = agy_service.call("submit", owner=server.agy_owner(), generation=form["generation"], code=code)
                            if reply != {}:
                                raise ValueError
                        except ValueError:
                            # The worker may reject this code while its terminal is still waiting. Verify the
                            # generation and phase before offering the same input again.
                            current = server.agy_status()
                            if (current and current.get("phase") == "authorize"
                                    and current.get("generation") == form["generation"]):
                                return self.send(400, self.screens.account_form("antigravity", AGY_PROMPT_OPEN, agy_flow=current))
                            return self.redirect("/account/antigravity")
                        except OSError:
                            notice = self.screens.agy_recovery("Pi 尚未確認這次送碼結果，將重新查看登入狀態。")
                            return self.send(503, notice, [("Refresh", "3; url=/account/antigravity")])
                        server.agy_submissions += 1
                        server.agy_submitted_for = (server.agy_owner(), form["generation"])
                return self.redirect("/account/antigravity")
            except (OSError, ValueError, sqlite3.DatabaseError):
                return self.send(503, self.screens.agy_recovery())

    def openrouter_login(self, form):
        expired = "授權已失效，請重新開始 OpenRouter 登入。"
        failed = "無法完成 OpenRouter 授權。請確認一次性授權碼並重新開始。"
        with self.server.lock:
            if not self.signed_in():
                return self.send(403)
            if self.path == "/openrouter/start":
                if form:
                    return self.send(400)
                self.server.openrouter_flow = {"verifier": secrets.token_urlsafe(32), "expires": time.monotonic() + 600}
                return self.redirect("/account/openrouter")
            code = form.get("code", "").strip()
            if form.keys() != {"code"} or not re.fullmatch(r"[!-~]{1,1024}", code):
                page = self.screens.account_form("openrouter", "請貼上 OpenRouter 顯示的一次性授權碼。",
                                                 authorization_url=self.openrouter_url())
                return self.send(400, page)
            flow = self.server.current_openrouter_flow()
            if not flow or not flow.get("verifier"):
                return self.send(400, self.screens.account_form("openrouter", expired))
            verifier = flow.pop("verifier")  # A simultaneous second request cannot exchange this challenge.
        try:
            key = exchange_openrouter_code(code, verifier)
        except ProviderError:
            return self.send(400, self.screens.account_form("openrouter", failed))
        with self.server.lock:
            # The exchange runs without holding the session lock. Logout, a new flow or a manual edit wins.
            if not self.signed_in():
                return self.send(403)
            if self.server.current_openrouter_flow() is not flow:
                return self.send(400, self.screens.account_form("openrouter", expired))
            self.server.openrouter_flow = None
            try:
                self.server.store_factory().set_account("openrouter", key)
            except (OSError, sqlite3.DatabaseError, ValueError):
                return self.send(503, self.screens.text("暫時無法儲存帳號資料。"))
        return self.redirect("/saved")

    def do_GET(self):
        if not self.trusted_host():
            return self.send(403)
        if self.path == "/web.css" or self.path.startswith("/web.css?"):
            cache = "public, max-age=31536000, immutable" if self.path == CSS_URL else "no-store"
            return self.send(200, CSS_TEXT, mime="text/css; charset=utf-8", cache_control=cache)
        if self.path == "/favicon.ico":
            return self.send(204)
        if self.path == "/setup":
            if (self.server.home / "admin-password.json").exists():
                return self.redirect("/")
            # redeem() holds the pairing file lock while creating the administrator password.
            if not self.server.login_lock.acquire(blocking=False):
                return self.auth_busy()
            try:
                issue_setup_code(self.server.home, display=True)
            finally:
                self.server.login_lock.release()
            return self.send(200, self.screens.auth_page(True))
        try:
            parts = urlsplit(self.path)
        except ValueError:
            return self.send(400)
        if not self.signed_in():
            if parts.path in PREVIEW_PATHS:
                return self.send(403)
            if not (self.server.home / "admin-password.json").exists():
                return self.redirect("/setup")
            return self.send(200, self.screens.auth_page())
        if self.path == "/antigravity/token":
            return self.agy_account()
        if self.path in ("/settings", "/settings?saved=1"):
            return self.send(200, self.screens.settings_page(saved=self.path.endswith("?saved=1")))
        if parts.path in DISPLAY_PATHS + PREVIEW_PATHS:
            return self.display_view(parts)
        if self.path == "/copilot/link":
            return copilot_login.handle(self)
        if parts.path == "/" or self.path in NOTICES:
            try:
                fields = parse_qs(parts.query, strict_parsing=True, keep_blank_values=True, max_num_fields=1)
            except ValueError:
                return self.send(400)
            query = fields.get("q", [""])[0]
            if fields.keys() - {"q"} or len(query) > 120:
                return self.send(400)
            try:
                rows = self.server.store_factory().list_accounts()
            except (OSError, ValueError, sqlite3.DatabaseError):
                return self.send(503, self.screens.text("暫時無法讀取帳號資料。"))
            return self.send(200, self.screens.dashboard(rows, NOTICES.get(self.path, ""), query.strip()))
        if parts.path == "/choose":
            choices = parse_qs(parts.query).get("provider", [])
            if len(choices) == 1 and choices[0] in PROVIDERS:
                return self.redirect("/account/" + choices[0])
        if self.path.startswith("/account/") and (self.path[9:] in PROVIDERS or self.path[9:] in UPSTREAM_CATALOG):
            provider = self.path[9:]
            if provider == "codex":
                with self.server.lock:
                    if not self.signed_in():
                        return self.send(403)
                    flow = dict(self.server.codex_flow or {})
                    if self.server.codex_cleanup_errors:
                        flow["cleanup"] = "暫存登入清除失敗，可重試"
                    elif self.server.codex_workers - {flow.get("profile")}:
                        flow["cleanup"] = "正在清除取消的裝置登入"
                headers = [("Refresh", "4; url=/account/codex")] if flow.get("phase") in ("starting", "authorize") or flow.get("cleanup") == "正在清除取消的裝置登入" else []
                return self.send(200, self.screens.account_form(provider, codex_flow=flow), headers)
            if provider == "openrouter":
                with self.server.lock:
                    if not self.signed_in():
                        return self.send(403)
                    url = self.openrouter_url()
                return self.send(200, self.screens.account_form(provider, authorization_url=url, pending=bool(self.server.current_openrouter_flow())))
            if provider == "antigravity":
                return self.agy_account()
            return self.send(200, self.screens.account_form(provider))
        return self.send(404)

    def selected_rows(self, form):
        if set(form) == {"rows"}:
            rows = form["rows"].split(",")
        elif not form.keys() - set(PANEL_FIELDS):
            rows = [form[k] for k in PANEL_FIELDS if form.get(k)]
        else:
            raise ValueError
        rows = device_settings.validated_panel_rows(rows)
        linked, retained = self.screens.panel_choices()
        if not set(rows) <= linked | retained:
            raise ValueError
        return rows

    def display_view(self, parts):
        saved_rows = self.screens.prefs.get("panel_rows", device_settings.DEFAULT_PANEL_ROWS)
        image_request = parts.path in PREVIEW_PATHS
        saved = not image_request and parts.query == "saved=1"
        rows = list(saved_rows)
        page = 0
        try:
            if parts.query and not saved:
                if len(parts.query) > 4096:
                    raise ValueError
                fields = parse_qs(parts.query, strict_parsing=True, keep_blank_values=True,
                                  max_num_fields=len(device_settings.PANEL_NAMES) + 3)
                additions = fields.pop("add", [])
                if any(len(v) != 1 for v in fields.values()):
                    raise ValueError
                form = {k: v[0] for k, v in fields.items()}
                number = form.pop("page", "1")
                if not re.fullmatch(r"[1-9][0-9]{0,2}", number):
                    raise ValueError
                page = int(number) - 1
                edit = form.pop("edit", None)
                if form:
                    rows = self.selected_rows(form)
                if page >= len(device_settings.panel_pages(rows)):
                    raise ValueError
                if edit is not None or additions:
                    if image_request or (edit is not None and additions) or set(form) != {"rows"}:
                        raise ValueError
                    if additions:
                        if any(key not in device_settings.PANEL_NAMES for key in additions):
                            raise ValueError
                        rows = self.selected_rows({"rows": ",".join(rows + additions)})
                        focus = additions[0]
                    else:
                        action, _, key = edit.partition(":")
                        index = rows.index(key)
                        if action == "remove" and len(rows) > 1:
                            rows.pop(index)
                            focus = rows[min(index, len(rows) - 1)]
                        elif (action == "up" and index > 0) or (action == "down" and index < len(rows) - 1):
                            target = index + (1 if action == "down" else -1)
                            rows[target], rows[index] = rows[index], rows[target]
                            focus = key
                        else:
                            raise ValueError
                    page = next(i for i, group in enumerate(device_settings.panel_pages(rows)) if focus in group)
            if not image_request:
                draft = list(saved_rows) != rows
                return self.send(200, self.screens.display_page(rows, page=page, draft=draft, saved=saved))
        except ValueError:
            if image_request:
                return self.send(400, self.screens.text(DISPLAY_ERROR), mime="text/plain; charset=utf-8")
            return self.send(400, self.screens.display_page(saved_rows, error=DISPLAY_ERROR))
        except (sqlite3.DatabaseError, OSError):
            return self.send(503, self.screens.text("暫時無法讀取帳號資料。"))
        try:
            if __package__:
                from . import display
            else:
                import display
            image = display.preview_png(self.server.home, rows=rows, page=page)
        except (ImportError, OSError, RuntimeError, ValueError):
            return self.send(503, self.screens.text("目前無法產生電子紙預覽。"), mime="text/plain; charset=utf-8")
        return self.send(200, image, mime="image/png")

    def verify_antigravity(self, form):
        with self.server.lock:
            if not self.signed_in():
                return self.send(403)
            token = form.get("secret", "")
            if form.keys() != {"secret"} or not re.fullmatch(r"[!-~]{1,16384}", token):
                return self.send(400, self.screens.text("憑證必須是單行且不含空白。"))
            try:
                flow = self.server.agy_status()
            except ValueError:
                return self.send(503, self.screens.text("Pi 的 Google 登入服務暫時無法使用。"))
            phase = (flow or {}).get("phase")
            code_hint = "Google 提供的授權碼或完成頁面網址，請貼到帳號連結頁的「Google 一次性授權碼或完成頁面網址」欄位。"
            if phase in (*AGY_PENDING, "booting"):
                message = code_hint if phase == "authorize" else "Google 登入狀態已變更，請重新開啟設定頁。"
                return self.send(409, self.screens.account_form("antigravity", message, agy_flow=flow))
            if token.lower().startswith(("4/", "4%2f", "https://", "http://", "https%3a%2f%2f", "http%3a%2f%2f")):
                return self.send(400, self.screens.account_form("antigravity", code_hint, agy_flow=flow, token_only=flow is None))
            check = object()
            self.server.antigravity_check = check
            session = self.server.session
        try:
            try:
                metrics = fetch("antigravity", token)
            except ProviderError as exc:
                message = str(exc) if str(exc) in ENGLISH else "用量暫時無法取得"
                with self.server.lock:
                    if not self.signed_in() or self.server.session != session or self.server.antigravity_check is not check:
                        return self.send(409)
                    if message == "憑證已失效或缺少額度查詢權限":
                        message = AGY_TOKEN_DENIED
                    return self.send(400, self.screens.account_form("antigravity", message, token_only=True))
            with self.server.lock:
                if not self.signed_in() or self.server.session != session or self.server.antigravity_check is not check:
                    return self.send(409)
                self.server.cancel_agy()
                self.server.store_factory().set_account("antigravity", token, verified_metrics=metrics)
            return self.redirect("/account/antigravity")
        except (ValueError, sqlite3.DatabaseError, OSError):
            return self.send(503, self.screens.text("暫時無法儲存帳號資料。"))
        finally:
            with self.server.lock:
                if self.server.antigravity_check is check:
                    self.server.antigravity_check = None

    def do_POST(self):
        if (not self.trusted_host() or self.headers.get_all("Origin") != ["https://" + self.headers["Host"]]):
            return self.send(403)
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            return self.send(415)
        try:
            length = int(self.headers["Content-Length"])
            limit = 4096 if self.path in DISPLAY_PATHS else 65536
            if not 0 <= length <= limit or self.headers.get("Transfer-Encoding"):
                return self.send(413)
            body = self.rfile.read(length).decode()
            data = parse_qs(body, strict_parsing=True, max_num_fields=3, keep_blank_values=True) if body else {}
            if any(len(v) != 1 for v in data.values()):
                return self.send(400)
            form = {k: v[0] for k, v in data.items()}
        except (ValueError, TypeError):
            return self.send(400)
        if self.path == "/account/antigravity":
            return self.verify_antigravity(form)
        if self.path in ("/antigravity/start", "/antigravity/submit", "/antigravity/retry", "/antigravity/cancel"):
            return self.agy_account(form)
        if self.path in ("/openrouter/start", "/openrouter/finish"):
            return self.openrouter_login(form)
        if self.path in ("/copilot/start", "/copilot/check", "/copilot/cancel"):
            if not self.signed_in():
                return self.send(403)
            return copilot_login.handle(self, form)
        if self.path in ("/login", "/setup"):
            if not self.server.login_lock.acquire(blocking=False):
                return self.auth_busy()
            try:
                return self.authenticate(form)
            finally:
                self.server.login_lock.release()
        with self.server.lock:
            if not self.signed_in():
                return self.send(403)
            if self.path == "/logout":
                try:
                    self.server.cancel_agy(keep_completed=True)
                except (OSError, sqlite3.DatabaseError, ValueError):
                    pass  # Local sign-out still invalidates the session if storage is unavailable.
                finally:
                    self.server.session = ""
                    self.server.antigravity_check = None
                self.server.openrouter_flow = None
                self.server.copilot_flow = None
                self.server.cancel_codex()
                return self.redirect("/", "")
            if self.path in ("/codex/start", "/codex/cancel"):
                if form:
                    return self.send(400)
                if self.path == "/codex/cancel":
                    self.server.cancel_codex()
                elif not codex_rpc.available():
                    return self.send(503, self.screens.account_form("codex", "Pi 尚未安裝相容的 Codex 登入程式。"))
                elif not self.server.codex_flow or self.server.codex_flow["phase"] not in ("starting", "authorize"):
                    flow = {"phase": "starting", "profile": "codex-" + secrets.token_hex(16)}
                    self.server.codex_workers.add(flow["profile"])
                    self.server.codex_flow = flow
                    threading.Thread(target=self.server.link_codex, args=(flow,), daemon=True).start()
                return self.redirect("/account/codex")
            if self.path == "/settings":
                try:
                    device_settings.save(self.server.home, form["timezone"], form["language"], int(form["interval"]))
                except (ValueError, KeyError):
                    return self.send(400, self.screens.settings_page(error="請確認時區、語言和更新頻率皆為有效選項。"))
                except OSError:
                    return self.send(503, self.screens.settings_page(error="目前無法儲存本機設定。"))
                return self.redirect("/settings?saved=1")
            if self.path in DISPLAY_PATHS:
                try:
                    device_settings.save_panel_rows(self.server.home, self.selected_rows(form))
                except ValueError:
                    return self.send(400, self.screens.display_page(self.screens.prefs.get(
                        "panel_rows", device_settings.DEFAULT_PANEL_ROWS), error=DISPLAY_ERROR))
                except (sqlite3.DatabaseError, OSError):
                    return self.send(503, self.screens.text("目前無法儲存電子紙設定。"))
                return self.redirect(self.path + "?saved=1")
            route, _, provider = self.path[1:].partition("/")
            if provider not in PROVIDERS or (provider != "claude" and route != "remove" and not PROVIDERS[provider]["credential"]):
                return self.send(400)
            if provider == "claude":
                if route == "account":
                    return self.send(405, headers=[("Allow", "GET")])
                if form:
                    return self.send(400)
            try:
                store = self.server.store_factory()
                if route == "revoke":
                    if form:
                        return self.send(400)
                    if provider == "openrouter":
                        self.server.openrouter_flow = None
                    elif provider == "codex":
                        self.server.cancel_codex()
                        for name in tuple(self.server.codex_cleanup_errors):
                            store.discard_codex_profile(name)
                            self.server.codex_cleanup_errors.remove(name)
                    elif provider == "antigravity":
                        self.server.antigravity_check = None
                        self.server.cancel_agy()
                    elif provider == "copilot":
                        self.server.copilot_flow = None
                    store.revoke_credentials(provider)
                    return self.redirect("/account/" + provider)
                if route == "account":
                    scoped = bool(PROVIDERS[provider].get("scope_label"))
                    if form.keys() != ({"scope", "secret"} if scoped else {"secret"}):
                        return self.send(400)
                    secret = form.get("secret", "")
                    if not 1 <= len(secret) <= 16384 or not all(33 <= ord(c) <= 126 for c in secret):
                        return self.send(400, self.screens.text("憑證必須是單行且不含空白。"))
                    if scoped:
                        minimum = 0 if PROVIDERS[provider].get("scope_optional") else 1
                        if not minimum <= len(form["scope"]) <= scope_limit(PROVIDERS[provider]):
                            return self.send(400)
                        store.set_account(provider, secret, scope=form["scope"])
                    else:
                        store.set_account(provider, secret)
                    if provider == "copilot":
                        self.server.copilot_flow = None
                    if provider == "codex":
                        self.server.cancel_codex()
                    if provider == "openrouter":
                        self.server.openrouter_flow = None
                    return self.redirect("/saved")
                if route in ("enable", "disable"):
                    if provider == "antigravity":
                        self.server.antigravity_check = None
                        self.server.cancel_agy()
                    store.set_enabled(provider, route == "enable")
                    if provider == "copilot" and route == "disable":
                        self.server.copilot_flow = None
                    if provider == "codex":
                        self.server.cancel_codex()
                    if provider == "openrouter":
                        self.server.openrouter_flow = None
                    return self.redirect("/updated")
                if route == "remove":
                    if provider == "antigravity":
                        self.server.antigravity_check = None
                        self.server.cancel_agy()
                    store.remove_account(provider)
                    if provider == "copilot":
                        self.server.copilot_flow = None
                    if provider == "codex":
                        self.server.cancel_codex()
                    if provider == "openrouter":
                        self.server.openrouter_flow = None
                    return self.redirect("/removed")
            except (ValueError, KeyError):
                return self.send(400, self.screens.text("無法套用設定，請確認帳號與憑證。"))
            except (OSError, sqlite3.DatabaseError):
                return self.send(503, self.screens.text("暫時無法儲存帳號資料。"))
            return self.send(404)

    def auth_busy(self):
        page = self.screens.auth_page(self.path == "/setup", "另一個登入或配對要求正在驗證，請稍後再試。")
        return self.send(429, page, headers=[("Retry-After", "5")])

    def authenticate(self, form):
        setup = self.path == "/setup"
        now = time.monotonic()
        self.server.failures = [stamp for stamp in self.server.failures if now - stamp < 60]
        if len(self.server.failures) >= 5:
            return self.send(429, self.screens.auth_page(setup, "嘗試次數過多，請在一分鐘後再試。"),
                             headers=[("Retry-After", "60")])
        password = form.get("password", "")
        if setup:
            if not 12 <= len(password) <= 256 or password != form.get("confirm"):
                return self.send(400, self.screens.auth_page(True, "請輸入相同的兩次管理密碼，長度為 12 至 256 字元。"))
            valid = redeem(self.server.home, form.get("code", ""), password)
        else:
            valid = verify_admin_password(self.server.home, password)
        if not valid:
            self.server.failures.append(now)
            return self.send(401, self.screens.auth_page(setup, "憑證不正確或設定碼已失效。"))
        self.server.failures.clear()
        with self.server.lock:
            self.server.openrouter_flow = None
            self.server.copilot_flow = None
            self.server.cancel_codex()
            self.server.cancel_agy(keep_completed=True)
            session = secrets.token_urlsafe(32)
            self.server.session = session
            self.server.expires = time.monotonic() + SESSION_SECONDS
        self.redirect("/", session)


def stop_service(_signum, _frame):
    raise SystemExit(0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "setup-code", "pair-display", "fingerprint"))
    command = parser.parse_args().command
    if command == "serve":
        # As PID 1 inside the service namespace, handle systemd's stop signal explicitly.
        signal.signal(signal.SIGTERM, stop_service)
        with WebServer() as server:
            server.store_factory().clean_abandoned_logins()
            server.serve_forever()
    elif command == "pair-display":
        issue_setup_code(HOME, display=True)
    else:
        print("HTTPS SHA-256:", fingerprint(HOME / "tls.crt"))
        if command == "setup-code":
            try:
                print("一次性設定碼（10 分鐘有效）：", issue_setup_code(HOME))
            except ValueError as err:
                parser.exit(1, str(err) + "\n")


if __name__ == "__main__":
    main()
