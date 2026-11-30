import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import provider_extra_usage as extra
import receive


class ExtraUsageTests(unittest.TestCase):
    def check(self, provider, key, result):
        read = Mock(return_value=result)
        rows = extra.fetch(provider, key, read)
        stamp = 1700000000
        reading = {"id": provider, "source": "api", "status": "ok", "metrics": rows, "last_success": stamp}
        receive.decode(json.dumps({"version": 1, "updated_at": stamp, "services": [reading]}).encode())
        request, = read.call_args.args
        self.assertEqual(request.get_method(), "GET")
        self.assertNotIn(key, request.full_url)
        return rows, request

    def test_balance_uses_issuing_provider_and_spendable_total(self):
        key = "fixture-secret"
        rows, req = self.check("xapi", key, {"data": {"free_balance": 4, "prepaid_balance": -1, "total_balance": Decimal("3.01")}})
        self.assertEqual((rows, req.full_url), ([{"label":"USD","value":"3.01"}], "https://api.x.com/2/usage/credits"))
        self.assertEqual(req.get_header("Authorization"), "Bearer " + key)
        for reply in ({"data":{}}, {"data":{"total_balance":0},"errors":[{}]}, {"data":{"total_balance":True}}):
            with self.assertRaises((ValueError, KeyError)):
                extra.fetch("xapi", key, Mock(return_value=reply))
        rows, req = self.check("manus", key, {"ok":True, "total_credits":0, "free_credits":16})
        self.assertEqual((rows, req.full_url), ([{"label":"Credits","value":"0"}], "https://api.manus.ai/v2/usage.availableCredits"))
        self.assertEqual(req.get_header("X-manus-api-key"), key)
        self.assertIsNone(req.get_header("Authorization"))
        for reply in ({"ok":False, "total_credits":100}, {"ok":True,"data":{"total_credits":100}}):
            with self.assertRaises((ValueError, KeyError)):
                extra.fetch("manus", key, Mock(return_value=reply))

    def test_mimo_uses_account_key_type_and_currency(self):
        data = {"object":"balance", "balance_infos":[{"currency":"CNY","total_available":"123.45","frozen_balance":"10.01"},
                                                      {"currency":"USD","total_available":"0","frozen_balance":"0"}]}
        rows, req = self.check("mimo", "sk-test", data)
        self.assertEqual(rows, [{"label":"CNY", "value":"113.44"},{"label":"USD","value":"0.00"}])
        self.assertEqual(req.full_url,"https://api.xiaomimimo.com/v1/platform/balance")
        self.assertEqual(req.get_header("Api-key"),"sk-test")
        rows, req = self.check("mimo","tp-test",{"object":"token_plan","quota":{"remaining_credits":0,"total_credits":500}})
        self.assertEqual(rows,[{"label":"Credits","value":"0"}])
        self.assertEqual(req.full_url,"https://token-plan-cn.xiaomimimo.com/v1/platform/token_plan")
        for bad in ({"object":"balance","balance_infos":[]},
                    {"object":"balance","balance_infos":[data["balance_infos"][0]]*2},
                    {"object":"balance","balance_infos":[{"currency":"USD","total_available":"0"}]}):
            with self.assertRaises((ValueError, KeyError)):
                extra.fetch("mimo","sk-test",Mock(return_value=bad))
        read = Mock()
        with self.assertRaises(ValueError):
            extra.fetch("mimo","ttp-teamkey",read)
        read.assert_not_called()

    def test_workspace_csv_reports_absolute_costs_and_only_current_seven_days(self):
        day = datetime.now(timezone.utc).date().isoformat()
        header = b"day,user_type,user_id,provider,model,cost_micro_cents,cost_usd\r\n"
        first = f"{day},member,user1,provider1,model1,1512334800,15.123348\r\n".encode()
        second = f"{day},member,user2,provider1,model1,100000000,1.00\r\n".encode()
        rows, req = self.check("opencode","oc-test",header + first + second)
        self.assertEqual(rows,[{"label":"7d cost USD","value":"16.123348"}])
        self.assertEqual(req.full_url,"https://opencode.ai/console/api/v2/usage/export?range=7d")
        self.assertEqual(req.get_header("Accept"), "text/csv")
        read = Mock(return_value=header)
        self.assertEqual(extra.fetch("opencode","oc-test",read),[{"label":"7d cost USD","value":"0"}])
        self.assertTrue(read.call_args.kwargs["raw"])
        for data in (header + first + first, b"error\n", (header+first).rstrip(),
                     header + first.replace(b"15.123348", b"100"), header + first.replace(day.encode(), b"2001-01-20"),
                     header + first.replace(b"member,user1", b'"unclosed')):
            with self.assertRaises(ValueError):
                extra.fetch("opencode","oc-test",Mock(return_value=data))

    def test_organization_credit_pagination_and_date_validation(self):
        today = datetime.now(timezone.utc).date()
        def page(rows, more, cursor=None):
            return {"pagination":{"has_more":more,"next_cursor":cursor}, "records":rows,
                    "metadata":{"effective_start_date":(today-timedelta(days=7)).isoformat(),
                                "effective_end_date":(today-timedelta(days=1)).isoformat(),"returned_record_count":len(rows)}}
        one = page([{"user_email":"member@example.test","credits_consumed":40}], True, "opaque&key")
        two = page([{"service_account_name":"build","credits_consumed":0}], False)
        read = Mock(side_effect=[one,two])
        rows=extra.fetch("augment","test",read)
        self.assertEqual(rows,[{"label":"7d used credits","value":"40"}])
        self.assertEqual(parse_qs(urlsplit(read.call_args.args[0].full_url).query)["cursor"],["opaque&key"])
        self.assertNotIn("example.test",str(rows))
        empty=page([],False)
        self.assertEqual(extra.fetch("augment","test",Mock(return_value=empty)),[{"label":"7d used credits","value":"0"}])
        for bad in (page([],True,"abc"),dict(two, pagination={}),dict(two,metadata={}),dict(two,metadata=dict(two["metadata"],effective_end_date="2000-01-01"))):
            with self.assertRaises((KeyError,ValueError)):
                extra.fetch("augment","test",Mock(return_value=bad))
        with self.assertRaises(ValueError):
            extra.fetch("augment","test",Mock(side_effect=[one,one]))

    def test_invalid_credentials_rejected_before_network(self):
        for provider in extra.PROVIDERS:
            for secret, scope in ((True,None),("",None),("a\nb",None),("secret","https://example.com/")):
                read = Mock()
                with self.assertRaises(ValueError):
                    extra.fetch(provider,secret,read,scope)
                read.assert_not_called()


if __name__ == "__main__":
    unittest.main()
