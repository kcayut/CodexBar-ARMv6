import hashlib
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

import device_settings
import display
import panel_feed
import receive
import web
from test_receive import payload, NOW

BOOT = "eeeeeeee-1111-2222-3333-aaaaaaaaaaaa"


class PanelFeedTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.panel = self.home / "panel"
        for name in ("accounts.sqlite3", "accounts.sqlite3-wal", "tls.key", "unrelated.json"):
            (self.home / name).write_text("private fixture")
        (self.home / "tls.crt").write_text("-----BEGIN CERTIFICATE-----\nAQI=\n-----END CERTIFICATE-----")

    def test_migrate_then_read_new_inodes_and_clock_without_secret_files(self):
        original = self.home / "summary.json"
        first, second = payload(), payload(NOW + 300)
        receive.save(first, original, BOOT, 100)
        device_settings.save(self.home, "UTC", "en", 10)
        self.panel.mkdir()
        panel_feed.bootstrap(self.home)
        projected = self.panel / "summary.json"
        self.assertEqual(projected.read_bytes(), first)
        self.assertEqual(device_settings.load(self.panel), device_settings.load(self.home))
        with projected.open("rb") as old:
            receive.save(second, original, BOOT, 400)
            self.assertEqual(old.read(), first)
            self.assertEqual(projected.read_bytes(), second)
        summary, digest = display.read_snapshot(projected)
        self.assertEqual(display.receipt_time(projected, summary, digest, BOOT, 417), NOW + 317)
        self.assertEqual(display.receipt_time(projected, summary, digest, "next", 417), float("inf"))
        projected.unlink()
        receive.save(second, original, BOOT, 420)  # Existing receipt survives a retry.
        self.assertEqual(projected.read_bytes(), second)
        self.assertEqual(json.loads((self.panel / "summary.clock.json").read_text())["monotonic"], 400)
        device_settings.save(self.home, "Asia/Taipei", "zh-Hant", 30)
        self.assertEqual(device_settings.load(self.panel)["interval"], 30)
        self.assertEqual({p.name for p in self.panel.iterdir()}, {"summary.json", "summary.clock.json", "device-settings.json"})
        for path in self.panel.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
            self.assertNotIn(b"private fixture", path.read_bytes())

    def test_pairing_before_and_after_upgrade_and_redeem(self):
        with patch("time.time", return_value=NOW):
            web.issue_setup_code(self.home, display=True)
            self.panel.mkdir()
            panel_feed.bootstrap(self.home)
            card = self.panel / "pair-display.json"
            pair = json.loads(card.read_text())
            self.assertEqual(set(pair), {"code", "expires", "fingerprint"})
            self.assertEqual(pair["fingerprint"], hashlib.sha256(bytes([1, 2])).hexdigest())
            self.assertEqual(display.pairing_image(self.panel).size, (250, 122))
            with patch("time.time", return_value=NOW - 900):
                self.assertIsNone(display.pairing_image(self.panel))
                panel_feed.publish_pair(self.home)
                self.assertFalse(card.exists())
            web.issue_setup_code(self.home, display=True)
            self.assertEqual(json.loads(card.read_text()), pair)
            ssh_code = web.issue_setup_code(self.home)
            self.assertFalse(card.exists())
            web.issue_setup_code(self.home, display=True)
            self.assertFalse(card.exists())
            self.assertTrue(web.redeem(self.home, ssh_code, "mock-password-value"))
            panel_feed.bootstrap(self.home)
            self.assertEqual(list(self.panel.iterdir()), [])

    def test_pairing_with_inconsistent_challenge_or_certificate_fails_closed(self):
        self.panel.mkdir()
        card = self.panel / "pair-display.json"
        web.issue_setup_code(self.home, display=True)
        self.assertTrue(card.exists())
        (self.home / "tls.crt").write_text("private fixture")
        panel_feed.publish_pair(self.home)
        self.assertFalse(card.exists())
        (self.home / "setup-code.json").write_text("{}")
        panel_feed.publish_pair(self.home)
        self.assertFalse(card.exists())

    def test_no_original_snapshot_never_exposes_an_unverified_old_projection(self):
        self.panel.mkdir()
        (self.panel / "summary.json").write_text("private fixture")
        (self.panel / "summary.clock.json").write_text("private fixture")
        panel_feed.bootstrap(self.home)
        self.assertEqual(list(self.panel.iterdir()), [])
