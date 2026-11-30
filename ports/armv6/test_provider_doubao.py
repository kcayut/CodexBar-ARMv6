from datetime import datetime, timezone
from decimal import Decimal
import json
import unittest
from urllib.parse import parse_qs, urlsplit

import provider_doubao as api
import receive


class DoubaoTests(unittest.TestCase):
    def read(self, responses):
        calls = []
        def request(req):
            url = urlsplit(req.full_url)
            action = parse_qs(url.query)["Action"][0]
            self.assertEqual((url.scheme, url.netloc, url.path), ("https", api.HOST, "/"))
            self.assertIn(action, (api.CODING, api.AGENT))
            self.assertEqual((req.get_method(), req.data), ("POST", b""))
            self.assertNotIn("SYNTHETIC+secret", repr(req.header_items()) + req.full_url)
            calls.append(action)
            response = responses[action]
            if isinstance(response, Exception):
                raise response
            return response
        return request, calls

    def assert_panel(self, rows):
        item = {"id":"doubao", "source":"api", "status":"ok", "last_success":100, "metrics":rows}
        doc = {"version":1,"updated_at":100,"services":[item]}
        self.assertEqual(receive.decode(json.dumps(doc).encode()),doc)

    def test_two_plans_prefer_coding_and_choose_agent_explicitly(self):
        read, calls = self.read({
            api.CODING: {"Result":{"Status":"Running","QuotaUsage":[
                {"Level":"weekly","Percent":Decimal("3.182143")},{"Level":"session","Percent":Decimal("0.116")},
                {"Level":"monthly","Percent":100}]}},
            api.AGENT: {"Result":{"AFPFiveHour":{"Used":25,"Quota":100},"AFPWeekly":{"Used":0,"Quota":20},
                                  "AFPMonthly":{"Used":501,"Quota":500}}},
        })
        coding = api.fetch("doubao","AKLTTEST",read,"SYNTHETIC+secret")
        agent = api.fetch("doubao","agent:AKLTTEST",read,"SYNTHETIC+secret")
        self.assertEqual(coding,[{"label":"5h","value":"100%"},{"label":"7d","value":"97%"},{"label":"Month","value":"0%"}])
        self.assertEqual(agent,[{"label":"AFP 5h","value":"75%"},{"label":"AFP 7d","value":"100%"},{"label":"AFP Month","value":"0%"}])
        self.assertEqual(calls,[api.CODING,api.AGENT])
        self.assert_panel(coding)
        self.assert_panel(agent)

    def test_reclaimed_coding_falls_back_and_absent_quotas_do_not_show_zero(self):
        read, calls = self.read({api.CODING:{"Result":{"Status":"Reclaimed"}},api.AGENT:{"Result":{"AFPWeekly":{"Quota":8,"Used":2}}}})
        self.assertEqual(api.fetch("doubao","AKLTTEST",read,"secret"),[{"label":"AFP 7d","value":"75%"}])
        self.assertEqual(calls, [api.CODING,api.AGENT])
        for bad in ({}, {"ResponseMetadata":{"Error":{"Code":"Denied"}},"Result":{}}, {"Result":{"QuotaUsage":"bad"}}):
            read, calls = self.read({api.CODING:bad})
            with self.assertRaises((ValueError,KeyError)):
                api.fetch("doubao","AKLTTEST",read,"secret")
            self.assertEqual(calls,[api.CODING])
        read, _ = self.read({api.AGENT:{"Result":{"AFPWeekly":{"Quota":0,"Used":0}}}})
        with self.assertRaises(ValueError):
            api.fetch("doubao","agent:AKLTTEST",read,"secret")

    def test_signs_reference_request_and_rejects_malformed_keys_before_network(self):
        req = api._request(api.CODING,"AKLTTEST","secret",datetime(2026,6,17,tzinfo=timezone.utc))
        self.assertEqual(req.get_header("X-date"), "20260617T000000Z")
        self.assertEqual(req.get_header("X-content-sha256"),"e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")
        self.assertRegex(req.get_header("Authorization"),r"^HMAC-SHA256 Credential=AKLTTEST/20260617/cn-beijing/ark/request, SignedHeaders=content-type;host;x-content-sha256;x-date, Signature=[0-9a-f]{64}$")
        # Independent SHA-256/HMAC calculation for the upstream AKLTTEST fixture.
        self.assertEqual(req.get_header("Authorization").split("Signature=")[1],
                         "220f360943ab513c639db31ee72aeee7fa8b915812cde28ce104d6496b0bd24d")
        for ak,sk in (("a/b","secret"),("AK","line\nother"),("agent:", "secret"),("AK","")):
            with self.assertRaises(ValueError):
                api.fetch("doubao",ak,self.fail,sk)
