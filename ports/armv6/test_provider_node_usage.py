import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import provider_node_usage as nodes
import providers
import receive
from state import Store


class NodeReportTests(unittest.TestCase):
    def test_wayfinder_counts_pricing_and_origin(self):
        data = {"priced": False, "requests": 2, "tokens": 31, "realized": 8}
        for priced in (False, True):
            with self.subTest(priced=priced):
                read = Mock(return_value=dict(data, priced=priced))
                rows = nodes.fetch("wayfinder", "gateway.example", read)
                req = read.call_args.args[0]
                self.assertEqual(req.full_url, "https://gateway.example/v1/savings?period=30d")
                self.assertIsNone(req.get_header("Authorization"))
                self.assertEqual([r["label"] for r in rows], ["Req 30d", "Tokens 30d"] + (["Est USD 30d"] if priced else []))
        for host in ("https://elsewhere.example", "127.0.0.1", "bad@allowed.example"):
            with self.subTest(host=host), self.assertRaises(ValueError):
                nodes.fetch("wayfinder", host, self.fail)

    def test_llmman_optional_key_private_and_validated(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            for key in ("", "private-test-key"):
                store.set_account("llmman", "Gateway.example", scope=key)
                read = Mock(return_value={"memory": 8000000000, "loaded": {"private-model-id": 500000000}})
                with store.connection() as db:
                    jobs = db.execute("SELECT provider, revision,0 FROM accounts WHERE provider='llmman'").fetchall()
                with patch.object(providers, "read_json_response", read):
                    store._query(jobs)
                self.assertEqual(read.call_args.args[0].get_header("Authorization"), "Bearer " + key if key else None)
                store.publish()
                raw = (Path(tmp)/"summary.json").read_bytes()
                self.assertNotIn(b"private", raw)
                self.assertNotIn(b"gateway.example", raw)
                item = next(r for r in receive.decode(raw)["services"] if r["id"] == "llmman")
                self.assertEqual([r["value"] for r in item["metrics"]], ["0.5", "8"])
            with self.assertRaises(ValueError):
                store.set_account("llmman", "localhost", scope=None)
        with self.assertRaises(ValueError):
            nodes.fetch("llmman", "gateway.example", Mock(return_value={"memory": 8, "loaded": {"x": -1}}))

    def test_raw_reports_keep_network_limit_and_fail_closed(self):
        from io import BytesIO
        from urllib.request import Request
        for payload, too_big in ((b"colA,colB", False), (b"x" * (providers.MAX_BODY + 1), True)):
            opener = Mock()
            opener.open.return_value = BytesIO(payload)
            if too_big:
                with self.assertRaises(providers.ProviderError):
                    providers.read_json_response(Request("https://example.org"), opener=opener, raw=True)
            else:
                self.assertEqual(providers.read_json_response(Request("https://example.org"), opener=opener, raw=True), payload)


if __name__ == "__main__":
    unittest.main()
