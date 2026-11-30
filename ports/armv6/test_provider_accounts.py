import json
import re
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import copilot_login
import provider_accounts
import providers
import receive
import state
from provider_catalog import panel_source


class Readers(unittest.TestCase):
    def query(self, provider, responses, scope=None):
        read = Mock(side_effect=responses)
        metrics = provider_accounts.fetch(provider, "testing-only", read, scope)
        stamp = int(time.time())
        ident, source = panel_source(provider)
        rec = dict(id=ident, source=source, metrics=metrics, last_success=stamp, status="ok")
        receive.decode(json.dumps(dict(version=1, updated_at=stamp, services=[rec])).encode())
        return metrics, [c.args[0] for c in read.call_args_list]

    def test_copilot_ignores_placeholder_and_preserves_real_zero(self):
        r, calls = self.query("copilot", [{"quota_snapshots":{"premium_interactions":{"percent_remaining":0, "entitlement":10},
                                                            "chat":{"unlimited": True, "percent_remaining":100}}}])
        self.assertEqual(r, [{"label":"Premium","value":"0%"}])
        self.assertEqual(calls[0].full_url, "https://api.github.com/copilot_internal/user")
        with patch.object(providers, "read_json_response", return_value={"quota_snapshots":{}}):
            with self.assertRaises(providers.ProviderError):
                providers.fetch("copilot", "test")

    def test_complete_days_costs_and_pagination(self):
        end = int(time.time())//86400*86400
        def day(stamp, amount):
            return {"start_time":stamp, "results":[{"amount":{"value":Decimal(amount),"currency":"usd"}}]}
        r, calls = self.query("openai", [{"data":[day(end-86400*2,"2.33")],"has_more":True,"next_page":"a+b=="},
                                       {"data":[day(end-86400,"0.12")],"has_more":False}])
        self.assertEqual(r[0]["value"], "2.45")
        self.assertEqual(parse_qs(urlsplit(calls[1].full_url).query)["page"], ["a+b=="])
        with self.assertRaises(ValueError):
            self.query("openai", [{"data":[],"has_more":True}])

    def test_gemini_and_vertex_are_separate_google_products(self):
        r, calls = self.query("gemini", [{"cloudaicompanionProject":"project-test"},
                               {"buckets":[{"modelId":"gemini-test-pro","remainingFraction":0},
                                           {"modelId":"gemini-test-flash-lite","remainingFraction":Decimal(".24")}]}])
        self.assertEqual(r,[{"label":"Pro","value":"0%"},{"label":"Flash Lite","value":"24%"}])
        self.assertTrue(calls[-1].full_url.endswith(":retrieveUserQuota"))
        def series(value, region):
            return {"metric":{"labels":{"quota_metric":"q","limit_name":"l"}},"resource":{"labels":{"location":region}},
                    "points":[{"value":{"int64Value":str(value)}}]}
        r, calls = self.query("vertexai",[{"timeSeries":[series(3,"us"),series(100,"eu")]},{"timeSeries":[series(4,"us")]}],"project-test")
        self.assertEqual(r,[{"label":"Quota","value":"25%"}])
        self.assertEqual(urlsplit(calls[0].full_url).hostname,"monitoring.googleapis.com")
        with self.assertRaises(ValueError):
            self.query("vertexai", [], "https://evil.example/")

    def test_balance_accounts_and_incomplete_shapes(self):
        cases = {
            "amp": ({"ok":True,"result":{"displayText":"Individual credits: $1,234.50 remaining\nAmp Free: 8% remaining today"}}, ["1234.50","8%"]),
            "nous": ({"subscription":{"credits_remaining":0},"purchased_credits_remaining":Decimal("0.5")}, ["0","0.5"]),
            "opencodego": ({"usage":{"rolling":{"usagePercent":1},"weekly":{"used":5,"limit":10},"monthly":{"percentUsed":100}}}, ["99%","50%","0%"]),
        }
        for name,(response, expected) in cases.items():
            with self.subTest(name=name):
                metrics, _ = self.query(name,[response])
                self.assertEqual([m["value"] for m in metrics], expected)
        for name in provider_accounts.PROVIDERS:
            with self.subTest(missing=name), patch.object(providers, "read_json_response",return_value={}):
                with self.assertRaises(providers.ProviderError):
                    providers.fetch(name,"test", "project-test" if name=="vertexai" else None)

    def test_existing_accounts_migrate_without_dropping_auth_and_scope_is_not_published(self):
        with tempfile.TemporaryDirectory() as td:
            home=Path(td)
            store=state.Store(home)
            store.set_account("deepseek","old-key")
            with store.connection() as db:
                db.execute("ALTER TABLE accounts DROP COLUMN scope")
                db.execute("PRAGMA user_version=3")
            store=state.Store(home)
            store.set_account("vertexai","new-key",scope="project-test")
            with store.connection() as db:
                self.assertEqual([tuple(x) for x in db.execute("SELECT provider,secret,scope FROM accounts ORDER BY provider")],
                                 [("deepseek","old-key",None),("vertexai","new-key","project-test")])
            output = [{"label":"Quota","value":"83%"}]
            with patch.object(providers,"fetch",return_value=output) as fetch:
                with store.connection() as db:
                    job=db.execute("SELECT provider,revision,0 FROM accounts WHERE provider='vertexai'").fetchone()
                store._query([job])
                fetch.assert_called_once_with("vertexai","new-key","project-test")
            store.publish()
            text=(home/"summary.json").read_text()
            self.assertNotIn("new-key",text)
            self.assertNotIn("project-test",text)
            row=next(s for s in json.loads(text)["services"] if s["id"]=="vertexai")
            self.assertEqual(row["metrics"],output)
            store.revoke_credentials("vertexai")
            with store.connection() as db:
                self.assertEqual(tuple(db.execute("SELECT secret,scope FROM accounts WHERE provider='vertexai'").fetchone()),(None,None))


class DeviceFlow(unittest.TestCase):
    def setUp(self):
        self.h=Mock()
        self.s=self.h.server
        self.s.lock=threading.Lock()
        self.s.copilot_flow=None
        self.s.session="authorized-admin"
        self.h.signed_in.return_value=True
        self.h.screens.language="zh-Hant"
        self.h.screens.page.side_effect=lambda title,body,active:body
        self.h.send.side_effect=lambda code,body="":(code,body)
        self.h.redirect.side_effect=lambda location:(303, location)
    def act(self, route, form):
        self.h.path="/copilot/"+route
        return copilot_login.handle(self.h,form)
    def test_device_login_only_saves_after_quota_is_confirmed(self):
        issued={"device_code":"private-012345","user_code":"TEST-XXXX","interval":5,"expires_in":900,"verification_uri":"https://github.com/login/device"}
        with patch.object(copilot_login,"request",side_effect=[issued,{"error":"slow_down"},{"access_token":"fake-token"}]) as request:
            self.assertEqual(self.act("start",{"client_id":"testclient0000"})[0],303)
            flow=self.s.copilot_flow
            self.assertNotIn(issued["device_code"],self.act("link",None)[1])
            form={"attempt":flow["id"]}
            self.assertEqual(self.act("check",{"attempt":"unrelated"})[0],409)
            self.assertEqual(self.act("check",form)[0],200)
            self.assertEqual(request.call_count,1)
            flow["next"]=0
            self.act("check",form)
            self.assertEqual(flow["interval"],10)
            flow["next"]=0
            with patch.object(providers,"fetch",return_value=[{"label":"Chat","value":"81%"}]):
                self.assertEqual(self.act("check",form),(303,"/account/copilot"))
            self.s.store_factory.return_value.set_account.assert_called_once_with("copilot","fake-token",verified_metrics=[{"label":"Chat","value":"81%"}])
            self.assertIsNone(self.s.copilot_flow)
    def test_rejects_untrusted_url_expired_or_cancelled_flow(self):
        self.assertEqual(self.act("start",{"client_id":"bad\nvalue"})[0],400)
        with patch.object(copilot_login,"request",return_value={"verification_uri":"https://attacker.invalid/"}):
            self.assertEqual(self.act("start",{"client_id":"testclient0000"})[0],400)
        self.s.copilot_flow={"owner":"other","id":"old","end":time.monotonic()+600}
        self.assertEqual(self.act("check",{"attempt":"old"})[0],409)
        self.h.signed_in.return_value=False
        self.assertEqual(self.act("link",None)[0],403)
