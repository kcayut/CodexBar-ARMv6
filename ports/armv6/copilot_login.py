"""GitHub's device flow for a public OAuth application registered by the administrator."""
import re
import secrets
import sqlite3
import time
from html import escape
from urllib.parse import urlencode
from urllib.request import Request

if __package__:
    from . import providers
else:
    import providers


def request(path, fields):
    return providers.read_json_response(Request("https://github.com/login/" + path,
        data=urlencode(fields).encode("ascii"), headers={"Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json", "User-Agent": "QuotaDesk/1"}))


def page(handler, flow=None, message=""):
    screens = handler.screens
    en = screens.language == "en"
    def t(zh, english):
        return english if en else zh
    title = t("使用 GitHub 帳號授權", "Authorize with GitHub")
    body = f'<h1>{title}</h1>'
    if message:
        body += '<p role="status">' + escape(message) + '</p>'
    if flow and "user_code" in flow:
        body += '<a href="https://github.com/login/device" target="_blank" rel="noopener noreferrer">' + t("前往 GitHub 授權", "Open GitHub device activation") + '</a>'
        body += '<p>' + t("在 GitHub 核對應用程式並輸入裝置碼", "Verify the application on GitHub and enter the device code") + f' <strong>{escape(flow["user_code"])}</strong></p>'
        for action, label in (("check", t("我已授權，查詢配額", "Check approval and quota")), ("cancel", t("取消", "Cancel"))):
            body += f'<form method="post" action="/copilot/{action}"><input type="hidden" name="attempt" value="{flow["id"]}"><button>{label}</button></form>'
    elif flow:
        body += '<p>' + t("正在準備 GitHub 登入連結。", "Preparing GitHub sign-in.") + '</p>'
    else:
        body += '<ol><li>' + t('在 GitHub 建立自己的 OAuth App，勾選 Enable Device Flow。已有應用程式可直接沿用。',
                                'Register your own GitHub OAuth App and enable Device Flow, or use an existing registration.') + ' <a href="https://github.com/settings/developers" rel="noreferrer" target="_blank">GitHub OAuth Apps</a></li><li>' + t('填寫應用程式公開的 Client ID。Pi 向 GitHub 要求 read:user 權限，再用你的帳號驗證 Copilot 配額。', 'Enter its public Client ID. The Pi requests read:user and verifies that GitHub returns your Copilot quota.') + '</li></ol>'
        body += '<form method="post" action="/copilot/start"><label>Client ID <input name="client_id" required maxlength="64" autocomplete="off"></label><button>' + t("取得 GitHub 裝置碼", "Get GitHub device code") + '</button></form>'
    body += '<a href="/account/copilot">' + t("返回 Copilot 設定", "Back to Copilot settings") + '</a>'
    return screens.page(title, '<section class="auth account">' + body + '</section>', "/")


def handle(h, form=None):
    server = h.server
    def msg(zh, en):
        return en if h.screens.language == "en" else zh
    with server.lock:
        if not h.signed_in():
            return h.send(403)
        flow = server.copilot_flow
        if flow and (flow["owner"] != server.session or flow["end"] <= time.monotonic()):
            server.copilot_flow = flow = None
        if form is None:
            return h.send(200, page(h, flow))
        start = h.path == "/copilot/start"
        if start:
            if set(form) != {"client_id"} or not re.fullmatch(r"[A-Za-z0-9.\-]{8,64}", form["client_id"]):
                return h.send(400, page(h, message=msg("請確認 GitHub OAuth App 的 Client ID。", "Check the OAuth App client ID.")))
            if flow:
                return h.redirect("/copilot/link")
            flow = {"owner": server.session, "id": secrets.token_hex(16), "client": form["client_id"], "end": time.monotonic() + 900}
            server.copilot_flow = flow
        elif not flow or set(form) != {"attempt"} or form["attempt"] != flow["id"]:
            return h.send(409, page(h, message=msg("裝置碼已到期或已更換。", "The device code expired or changed.")))
        elif h.path == "/copilot/cancel":
            server.copilot_flow = None
            return h.redirect("/account/copilot")
        elif "device" not in flow or flow.get("busy") or time.monotonic() < flow["next"]:
            return h.send(200, page(h, flow, msg("請稍候數秒，再檢查授權。", "Wait a few seconds before checking again.")))
        flow["busy"] = True
    try:
        if start:
            v = request("device/code", {"scope": "read:user", "client_id": flow["client"]})
            if (v.get("verification_uri") != "https://github.com/login/device" or
                not isinstance(v.get("user_code"), str) or not re.fullmatch(r"[A-Z0-9-]{4,32}", v["user_code"]) or
                not isinstance(v.get("device_code"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,256}", v["device_code"]) or
                type(v.get("expires_in")) is not int or not 1 <= v["expires_in"] <= 1800 or
                type(v.get("interval",5)) is not int or not 1 <= v.get("interval",5) <= 120):
                raise ValueError
            with server.lock:
                if server.copilot_flow is not flow or not h.signed_in():
                    return h.send(409)
                interval = v.get("interval",5)
                flow.update(device=v["device_code"], user_code=v["user_code"], end=time.monotonic()+v["expires_in"],
                            interval=interval, next=time.monotonic()+interval, busy=False)
            return h.redirect("/copilot/link")
        v = request("oauth/access_token", {"client_id": flow["client"], "device_code": flow["device"],
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
        if v.get("error") in ("authorization_pending", "slow_down"):
            with server.lock:
                if server.copilot_flow is not flow or not h.signed_in():
                    return h.send(409)
                if v["error"] == "slow_down":
                    flow["interval"] += 5
                flow.update(busy=False, next=time.monotonic()+flow["interval"])
            return h.send(200, page(h, flow, msg("GitHub 仍在等待授權。", "GitHub is waiting for authorization.")))
        token = v.get("access_token")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{1,16384}", token):
            raise ValueError
        metrics = providers.fetch("copilot", token)
        with server.lock:
            if server.copilot_flow is not flow or not h.signed_in() or flow["end"] <= time.monotonic():
                return h.send(409)
            server.store_factory().set_account("copilot", token, verified_metrics=metrics)
            server.copilot_flow = None
        return h.redirect("/account/copilot")
    except (ValueError, OSError, sqlite3.Error):
        with server.lock:
            if server.copilot_flow is flow:
                server.copilot_flow = None
        failure = msg("GitHub 未提供裝置碼。請確認應用程式已啟用 Device Flow。", "GitHub did not issue a device code. Check that Device Flow is enabled.")
        if not start:
            failure = (msg("GitHub 已授權，但此應用程式未取得可用的 Copilot 配額。", "GitHub authorized the app, but no readable Copilot quota was returned.")
                       if isinstance(locals().get("token"), str) else msg("GitHub 未完成這次授權，請確認授權狀態。", "GitHub did not complete this authorization."))
        return h.send(400, page(h, message=failure))
