from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest

import device_settings as settings


class DeviceSettingsTest(unittest.TestCase):
    def test_pages_preserve_order_and_balance_the_last_page_for_every_supported_count(self):
        providers = list(reversed(settings.PANEL_NAMES))
        for count in range(1, len(providers) + 1):
            with self.subTest(count=count):
                pages = settings.panel_pages(providers[:count])
                sizes = [len(page) for page in pages]
                self.assertEqual([key for page in pages for key in page], providers[:count])
                self.assertEqual(len(pages), (count + 2) // 3)
                self.assertTrue(all(1 <= n <= 3 for n in sizes))
                self.assertEqual(sizes, sorted(sizes, reverse=True))
                self.assertLessEqual(max(sizes) - min(sizes), 1)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / "panel").mkdir()
            settings.save_panel_rows(home, providers)
            self.assertEqual(settings.load(home)["panel_rows"], providers)
            self.assertEqual(settings.load(home / "panel")["panel_rows"], providers)

    def test_panel_order_survives_other_changes_and_only_safe_ids_reach_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            panel = home / "panel"
            panel.mkdir()
            rows = ["openrouter", "antigravity"]
            with ThreadPoolExecutor(max_workers=2) as pool:
                save_device = pool.submit(settings.save, home, "UTC", "en", 3)
                save_panel = pool.submit(settings.save_panel_rows, home, rows)
                save_device.result()
                save_panel.result()
            self.assertEqual(settings.load(home), dict(timezone="UTC", language="en", interval=3, panel_rows=rows))
            self.assertEqual(settings.load(panel), settings.load(home))
            for bad in ([], ["codex"] * 2, ["openrouter"] * 4, ["unexpected"], [{"secret": "test"}], "codex"):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    settings.save_panel_rows(home, bad)
                self.assertEqual(settings.load(panel)["panel_rows"], rows)

    def test_defaults_persistence_and_invalid_submissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            self.assertEqual(settings.load(home), {"timezone": "Asia/Taipei", "language": "zh-Hant", "interval": 5})
            self.assertEqual(list(home.iterdir()), [])
            saved = settings.save(home, "America/New_York", "en", 30)
            self.assertEqual(settings.load(home), saved)
            path = home / settings.FILENAME
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            for tz, lang, interval in (("../etc/passwd","en",5), ("Mars/Base","en",5),
                                       ("UTC","jp",5), ("UTC","en",True), ("UTC","en",7)):
                with self.subTest(tz=tz, lang=lang, interval=interval), self.assertRaises(ValueError):
                    settings.save(home, tz, lang, interval)
            self.assertEqual(settings.load(home), saved)
            path.write_text("{")
            self.assertEqual(settings.load(home), settings.DEFAULTS)
