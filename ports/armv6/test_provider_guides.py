import unittest
from urllib.parse import urlsplit

from provider_catalog import UPSTREAM_CATALOG
from provider_guides import DOC_ROOT, GUIDES


class ProviderGuidesTests(unittest.TestCase):
    def test_each_provider_has_its_own_pinned_document_and_bilingual_instructions(self):
        self.assertEqual(set(GUIDES), set(UPSTREAM_CATALOG))
        urls = set()
        for slug, guide in GUIDES.items():
            with self.subTest(provider=slug):
                self.assertEqual(len(guide["steps"]), 2)
                for pair in (*guide["steps"], guide["status"], guide["docs"][0][0]):
                    self.assertEqual(len(pair), 2)
                    self.assertTrue(all(pair))
                    self.assertNotEqual(pair[0], pair[1])
                _, url = guide["docs"][0]
                self.assertTrue(url.startswith(DOC_ROOT))
                self.assertRegex(url[len(DOC_ROOT):], r"^[a-z0-9-]+\.md$")
                self.assertNotIn(url, urls)
                urls.add(url)
                entry = guide["entry"]
                if entry is not None:
                    (zh, en), url = entry
                    self.assertTrue(zh and en)
                    link = urlsplit(url)
                    self.assertEqual(link.scheme, "https")
                    self.assertTrue(link.hostname)
                    self.assertIsNone(link.username)
                    self.assertIsNone(link.password)

    def test_self_hosted_gateways_and_sources_without_quota(self):
        for slug in ("llmproxy", "litellm", "bifrost", "sub2api"):
            self.assertIsNone(GUIDES[slug]["entry"])
            self.assertIn("自己部署的閘道", GUIDES[slug]["steps"][0][0])
        for slug, phrase in (("azureopenai", "是否接受請求"), ("pi", "推估成本"), ("coderabbit", "審查次數"),
                             ("llmman", "記憶體"), ("deepgram", "音訊用量"), ("openai", "費用"),
                             ("claudeplatform", "Console API 點數")):
            self.assertIn(phrase, GUIDES[slug]["steps"][1][0])
            self.assertNotIn("剩餘百分比", GUIDES[slug]["steps"][1][0])


if __name__ == "__main__":
    unittest.main()
