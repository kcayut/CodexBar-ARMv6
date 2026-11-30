"""Regressions for the provider setup pages. All URLs are checked offline."""
from html.parser import HTMLParser
from urllib.parse import urlsplit
from xml.etree.ElementTree import TreeBuilder
import unittest
from unittest.mock import patch

if __package__:
    from .web import Screens, UPSTREAM_CATALOG
else:
    from web import Screens, UPSTREAM_CATALOG


# Each entry pairs the user-facing account page with the vendor's documentation.
OFFICIAL = {
    "codex": ("https://chatgpt.com/codex/settings/usage", "learn.chatgpt.com"),
    "claude": ("https://claude.ai/settings/usage", "support.claude.com"),
    "antigravity": ("https://antigravity.google.com/", "antigravity.google"),
    "deepseek": ("https://platform.deepseek.com/api_keys", "api-docs.deepseek.com"),
    "openrouter": ("https://openrouter.ai/keys", "openrouter.ai"),
}


class PageParser(HTMLParser):
    """Use the standard HTML tokenizer with a queryable element tree."""
    void = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link",
            "meta", "param", "source", "track", "wbr"}

    def __init__(self, html):
        super().__init__()
        self.tree = TreeBuilder()
        self.feed(html)
        self.close()
        self.page = self.tree.close()

    def handle_starttag(self, tag, attrs):
        self.tree.start(tag, {k: v or "" for k, v in attrs})
        if tag in self.void:
            self.tree.end(tag)

    def handle_endtag(self, tag):
        if tag not in self.void:
            self.tree.end(tag)

    def handle_data(self, data):
        self.tree.data(data)


class SetupGuideTests(unittest.TestCase):
    def test_upstream_links_use_verified_filenames_and_a_directory_fallback(self):
        base = "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/"
        cases = {"cursor": "cursor", "azureopenai": "azure-openai", "alibaba": "alibaba-coding-plan",
                 "alibabatokenplan": "alibaba-token-plan", "qwencloud": "qwen-cloud",
                 "commandcode": "command-code", "llmproxy": "llm-proxy", "ibmbob": "ibm-bob",
                 "fixture-provider": "provider-ids"}
        with patch.dict(UPSTREAM_CATALOG, {"fixture-provider": "Fixture provider"}):
            for language in ("zh-Hant", "en"):
                view = Screens({"language": language, "timezone": "UTC", "interval": 5})
                for provider, document in cases.items():
                    with self.subTest(language=language, provider=provider):
                        page = PageParser(view.account_form(provider)).page
                        links = {link.get("href") for link in page.iter("a")}
                        self.assertIn(base + document + ".md", links)
                        for link in page.iter("a"):
                            if link.get("href", "").startswith("https://"):
                                self.assertEqual(link.get("target"), "_blank")
                                self.assertIn("noreferrer", link.get("rel", "").split())
                        if provider == "fixture-provider" and language == "en":
                            self.assertNotRegex("".join(page.itertext()), r"[\u4e00-\u9fff]")

    def test_local_claude_keeps_freshness_and_hides_manual_actions(self):
        row = dict(provider="claude", source="auto", configured=True, enabled=True, status="stale",
                   last_success=1700000000, metrics=[{"label": "5h", "value": "0%"}])
        screen = Screens({"language": "zh-Hant", "timezone": "UTC", "interval": 5}).account_row(row)
        self.assertIn("Pi 自動查詢（剩餘額度） · 5h 0%", screen)
        self.assertIn("已過期 · 最後成功 2023/11/14 22:13 UTC", screen)
        self.assertNotIn("/remove/claude", screen)
        self.assertNotIn("/disable/claude", screen)

    def official_links(self, page, allowed_hosts):
        links = set()
        for anchor in page.findall(".//a"):
            href = anchor.get("href", "")
            if href.startswith("/") and not href.startswith("//"):
                continue
            url = urlsplit(href)
            self.assertEqual(url.scheme, "https")
            self.assertIn(url.netloc, allowed_hosts)
            self.assertEqual(anchor.get("target"), "_blank")
            self.assertTrue({"noopener", "noreferrer"} <= set(anchor.get("rel", "").split()))
            self.assertTrue("".join(anchor.itertext()).strip())
            links.add(href)
        return links

    def test_five_bilingual_guides(self):
        for language in ("zh-Hant", "en"):
            screens = Screens({"language": language, "timezone": "UTC", "interval": 5})
            for provider, (account_url, docs_host) in OFFICIAL.items():
                with self.subTest(provider=provider, language=language):
                    page = PageParser(screens.account_form(provider)).page
                    self.assertEqual(page.get("lang"), language)
                    if language == "en":
                        self.assertNotRegex("".join(page.itertext()), r"[\u4e00-\u9fff]")
                    guides = [node for node in page.iter() if "setup-guide" in node.get("class", "").split()]
                    self.assertEqual(len(guides), 1)
                    guide = guides[0]
                    ordered = guide.findall(".//ol")
                    self.assertEqual(len(ordered), 1)
                    steps = ordered[0].findall("li")
                    self.assertEqual(len(steps), 3)
                    for step in steps:
                        text = "".join(step.itertext()).strip()
                        self.assertTrue(text)
                        self.assertRegex(text, r"[A-Za-z]{2}" if language == "en" else r"[\u4e00-\u9fff]")
                    allowed_hosts = {urlsplit(account_url).netloc, docs_host}
                    if provider == "claude":
                        allowed_hosts.add("code.claude.com")
                    links = self.official_links(page, allowed_hosts)
                    self.assertIn(account_url, links)
                    doc_urls = [urlsplit(a.get("href")) for a in guide.iter("a") if a.get("href") != account_url]
                    self.assertTrue(any(url.netloc == docs_host and url.path not in ("", "/", "/keys") for url in doc_urls))
                    for local_form in page.iter("form"):
                        self.assertRegex(local_form.get("action", ""), r"^/(?!/)")
                    form = page.find(f".//form[@action='/account/{provider}']")
                    if provider == "claude":
                        self.assertIsNone(form)
                        self.assertIsNone(page.find(".//input"))
                        self.assertIn("Pro / Max subscription usage" if language == "en" else "Pro／Max 訂閱用量",
                                      "".join(page.itertext()))
                        self.assertIn("To compare it with" if language == "en" else "若要和電子紙比對",
                                      "".join(steps[0].itertext()))
                        self.assertEqual(guide.find(".//a").get("href"), account_url)
                        self.assertIn("https://code.claude.com/docs/en/setup#system-requirements", links)
                        self.assertIn("https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use", links)
                        continue
                    self.assertIsNotNone(form)
                    self.assertEqual(form.get("method", "").lower(), "post")
                    fields = {f.get("name"): f.get("type", "text") for f in form.iter("input")}
                    self.assertEqual(fields, {"secret": "password"})
                    if provider == "openrouter":
                        start = guide.find(".//form[@action='/openrouter/start']")
                        self.assertIsNotNone(start)
                        self.assertEqual(start.get("method", "").lower(), "post")
                        self.assertIsNotNone(start.find(".//button"))
                        self.assertFalse(any(urlsplit(href).path == "/auth" for href in links))
                    else:
                        self.assertEqual(guide.find(".//a").get("href"), account_url)

    def test_openrouter_started_form(self):
        authorization_url = "https://openrouter.ai/auth?code_challenge=fixture&code_challenge_method=S256"
        for language in ("zh-Hant", "en"):
            with self.subTest(language=language):
                screens = Screens({"language": language, "timezone": "UTC", "interval": 5})
                page = PageParser(screens.account_form("openrouter", authorization_url=authorization_url)).page
                self.assertIn(authorization_url, self.official_links(page, {"openrouter.ai"}))
                form = page.find(".//form[@action='/openrouter/finish']")
                self.assertIsNotNone(form)
                self.assertEqual(form.get("method", "").lower(), "post")
                self.assertIsNotNone(form.find(".//input[@name='code']"))
                self.assertIsNotNone(page.find(".//form[@action='/account/openrouter']//input[@name='secret']"))

    def test_google_sign_in_guide_is_bilingual_across_all_phases(self):
        url = ("https://accounts.google.com/o/oauth2/v2/auth?response_type=code&client_id=test.apps.googleusercontent.com"
               "&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback")
        states = {
            "booting": "Pi 的 Google 登入服務正在啟動。頁面會自動更新。",
            "idle": None,
            "starting": "Pi 正在啟動 Antigravity。這台 Pi Zero 實測約 4～7 分鐘後會自動顯示 Google 授權連結。",
            "authorize": None,
            "verifying": "Pi 已收到一次性授權碼，正在等待 Google 確認登入。請保持此頁開啟。",
            "checking_quota": "Google 登入已完成。Pi 正在查詢 Gemini 配額，可能還需幾分鐘，結果會自動顯示。",
            "quota_retry": "Google 登入已完成，但 Pi 暫時讀不到配額。請重試配額查詢，可沿用這次登入。",
            "error": "官方程式已結束，無法確認 Google 是否接受授權碼。尚未查詢配額。",
            "done": "Pi 已取得 Gemini 配額，已連結 Google 帳號。",
        }
        for language in ("zh-Hant", "en"):
            view = Screens({"language": language, "timezone": "UTC", "interval": 5})
            for phase, message in states.items():
                with self.subTest(language=language, phase=phase):
                    flow = dict(phase=phase, generation="0" * 32, url=url if phase == "authorize" else None)
                    tree = PageParser(view.account_form("antigravity", agy_flow=flow)).page
                    links = self.official_links(tree, {"antigravity.google", "antigravity.google.com", "accounts.google.com"})
                    self.assertEqual(url in links, phase == "authorize")
                    editable = [i.get("name") for i in tree.iter("input") if i.get("type") != "hidden"]
                    self.assertEqual(editable, ["code"] if phase == "authorize" else [])
                    stage = ("第二步 · Gemini 配額查詢" if phase in ("checking_quota", "quota_retry", "done") else
                             "第一步 · Google 帳號登入")
                    self.assertIn(view.text(stage), ["".join(node.itertext()) for node in tree.iter("h2")])
                    if phase == "authorize":
                        form = tree.find(".//form[@action='/antigravity/submit']")
                        self.assertEqual(form.get("id"), "google-code")
                        self.assertEqual(form.get("method"), "post")
                        code = form.find(".//input[@name='code']")
                        self.assertEqual((code.get("type"), code.get("maxlength")), ("password", "4096"))
                        self.assertIn(view.text("Google 一次性授權碼或完成頁面網址"), "".join(form.itertext()))
                        self.assertEqual("".join(form.find("button").itertext()), view.text("送出授權碼"))
                        hint = "請按 Google 完成頁的「Copy」複製授權碼。若貼網址，網址須仍含 code 參數；只有完成頁網址時請改按「Copy」。送出前可以修改。輸入時限從 Pi 取得登入連結起算 10 分鐘。"
                        self.assertIn(view.text(hint), "".join(tree.itertext()))
                        for error in ("尚未送出。請按 Google 完成頁的「Copy」複製授權碼。若貼網址，網址須仍含 code 參數；只有完成頁網址時請改按「Copy」。",
                                      "官方程式仍在等待輸入。請重新貼上本次 Google 回覆的授權碼或完成頁面網址。"):
                            retry_tree = PageParser(view.account_form("antigravity", error, agy_flow=flow)).page
                            code = retry_tree.find(".//form[@id='google-code']//input[@name='code']")
                            self.assertEqual(code.get("aria-invalid"), "true")
                            self.assertIsNone(code.get("value"))
                            field_hint = retry_tree.find(f".//p[@id='{code.get('aria-describedby')}']")
                            self.assertEqual("".join(field_hint.itertext()), view.text(error))
                    start = phase in ("idle", "done", "error")
                    start_form = tree.find(".//form[@action='/antigravity/start']")
                    self.assertEqual(start_form is not None, start)
                    if phase in ("done", "error"):
                        label = "連結其他 Google 帳號" if phase == "done" else "取得新的 Google 登入連結"
                        self.assertEqual("".join(start_form.find("button").itertext()), view.text(label))
                    self.assertEqual(tree.find(".//a[@href='/antigravity/token']") is not None, start)
                    retry = tree.find(".//form[@action='/antigravity/retry']")
                    self.assertEqual(retry is not None, phase == "quota_retry")
                    if retry is not None:
                        self.assertEqual(retry.get("method"), "post")
                        self.assertEqual(retry.find("input[@name='generation']").get("value"), flow["generation"])
                    self.assertEqual(len(tree.findall(".//ol/li")), 3 if phase == "idle" else 0)
                    if message:
                        self.assertIn(view.text(message), "".join(tree.itertext()))
                    if language == "en":
                        self.assertNotRegex("".join(tree.itertext()), r"[\u4e00-\u9fff]")

    def test_google_tls_timeout_identifies_the_transport_stage_in_both_languages(self):
        for language, text in (("zh-Hant", "Pi 尚未收到 Google 對授權碼的判定，也尚未查詢配額"),
                               ("en", "has not received a decision on the authorization code or checked your quota")):
            screen = Screens({"language": language, "timezone": "UTC", "interval": 5})
            flow = {"phase": "error", "reason": "exchange_tls_timeout", "generation": "0" * 32}
            page = PageParser(screen.account_form("antigravity", agy_flow=flow)).page
            message = page.find(".//p[@role='status']")
            self.assertIn("TLS", message.text)
            self.assertIn(text, message.text)
            self.assertIn(screen.text("第一步 · Google 帳號登入"), "".join(page.itertext()))
            self.assertIsNotNone(page.find(".//form[@action='/antigravity/start']"))
            self.assertIsNone(page.find(".//input[@name='code']"))
            self.assertIsNone(page.find(".//form[@action='/antigravity/retry']"))

    def test_google_error_guidance_and_manual_token_page(self):
        errors = {
            "start_failed": "Pi 未能取得官方程式的 Google 登入連結，尚未查詢配額。",
            "code_timeout": "等待輸入授權碼的時間已過，尚未查詢配額。",
            "exchange_failed": "官方程式回報 Google 授權碼交換失敗，尚未查詢配額。",
            "exchange_unconfirmed": "官方程式在交換 Google 授權碼時失敗，無法確認 Google 拒絕的原因。尚未查詢配額。",
            "login_timeout": "Pi 已送出授權碼，官方程式未在時限內確認登入。尚未查詢配額。",
            "credential_store_failed": "官方程式無法在 Pi 儲存這次登入，尚未查詢配額。",
            "login_cli_failed": "官方程式已結束，無法確認 Google 是否接受授權碼。尚未查詢配額。",
            "unknown": "官方程式已結束，無法確認 Google 是否接受授權碼。尚未查詢配額。",
            "retry_expired": "Google 登入曾成功，但 Pi 保留這次登入以重試配額的期限已過。",
        }
        retry_reasons = {
            "quota_timeout": "Google 登入已完成，Pi 查詢配額時逾時。可沿用這次登入重試。",
            "quota_command_failed": "Google 登入已完成，但官方 CLI 的配額查詢未成功。可沿用這次登入重試。",
            "quota_unavailable": "Google 登入已完成，但 Pi 暫時讀不到配額。請重試配額查詢，可沿用這次登入。",
            "activation_store_failed": "Google 登入及配額查詢已成功，但 Pi 無法儲存連結狀態。請檢查儲存空間和權限後重試。",
        }
        for language in ("zh-Hant", "en"):
            view = Screens({"language": language, "timezone": "UTC", "interval": 5})
            for phase, reasons in (("error", errors), ("quota_retry", retry_reasons)):
                for reason, message in reasons.items():
                    with self.subTest(language=language, reason=reason):
                        flow = {"phase": phase, "reason": reason, "generation": "0" * 32}
                        tree = PageParser(view.account_form("antigravity", agy_flow=flow)).page
                        self.assertIn(view.text(message), "".join(tree.itertext()))
                        if phase == "error":
                            restart = "這次登入已結束。請開啟新的 Google 登入連結，使用新授權頁回覆的授權碼。"
                            self.assertIn(view.text(restart), "".join(tree.itertext()))
                            step = "第二步 · Gemini 配額查詢" if reason == "retry_expired" else "第一步 · Google 帳號登入"
                            self.assertIn(view.text(step), ["".join(node.itertext()) for node in tree.iter("h2")])
                            guide = tree.find(".//section[@class='setup-guide']")
                            self.assertEqual([button.text for button in guide.iter("button")],
                                             [view.text("取得新的 Google 登入連結")])
                        if language == "en":
                            self.assertNotRegex("".join(tree.itertext()), r"[\u4e00-\u9fff]")
            for error in ("Google 提供的授權碼或完成頁面網址，請貼到帳號連結頁的「Google 一次性授權碼或完成頁面網址」欄位。",
                          "手動存取權杖驗證失敗。請確認這個權杖仍有效，且可讀取 Antigravity 個人配額。"):
                with self.subTest(language=language, token_error=error):
                    tree = PageParser(view.account_form("antigravity", error, token_only=True)).page
                    self.assertIn(view.text(error), "".join(tree.find(".//p[@role='alert']").itertext()))
                    self.assertIsNotNone(tree.find(".//a[@href='/account/antigravity']"))
                    self.assertEqual([i.get("name") for i in tree.iter("input")], ["secret"])
                    self.assertIsNone(tree.find(".//form[@action='/antigravity/start']"))
                    if language == "en":
                        self.assertNotRegex("".join(tree.itertext()), r"[\u4e00-\u9fff]")
            recovery = "Pi 尚未確認這次送碼結果，將重新查看登入狀態。"
            tree = PageParser(view.agy_recovery(recovery)).page
            self.assertEqual("".join(tree.find(".//p[@role='alert']").itertext()), view.text(recovery))
            self.assertIsNotNone(tree.find(".//a[@href='/account/antigravity']"))
            self.assertIsNone(tree.find(".//input"))


if __name__ == "__main__":
    unittest.main()
