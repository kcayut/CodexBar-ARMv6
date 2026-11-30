import io
import json
from importlib import import_module
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import device_settings
import claude_local
import providers
import receive
from state import Store


class StateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.path = self.home / "summary.json"
        self.now = int(time.time())
        self.balance = [{"label": "USD", "value": "23.45"}]

    def test_v1_codex_survives_migration_and_replacing_a_managed_login(self):
        db = sqlite3.connect(self.home / "accounts.sqlite3")
        with db:
            db.execute("""CREATE TABLE accounts (provider TEXT PRIMARY KEY, secret TEXT, revision TEXT,
                       enabled INTEGER, last_success INTEGER, metrics TEXT DEFAULT '[]',
                       status TEXT DEFAULT 'unavailable', error TEXT DEFAULT '')""")
            db.execute("INSERT INTO accounts(provider,secret,revision,enabled) VALUES('codex','old-token','r',1)")
            db.execute("PRAGMA user_version=1")
        db.close()
        store = Store(self.home)
        self.assertFalse(store.list_accounts()[0]["managed_login"])
        with patch("providers.fetch", return_value=[{"label":"7d","value":"25%"}]) as fetch:
            store.collect()
            fetch.assert_called_once_with("codex", "old-token")
        profile = self.home / ("codex-" + "1" * 32)
        profile.mkdir(mode=0o700)
        store.activate_codex(profile, [{"label":"5h","value":"50%"}])
        self.assertTrue(Store(self.home).list_accounts()[0]["managed_login"])
        stale = self.home / ("codex-" + "2" * 32)
        stale.mkdir()
        store.clean_abandoned_logins()
        self.assertFalse(stale.exists())
        self.assertTrue(profile.is_dir())
        store.set_account("codex", "new-token")
        self.assertFalse(profile.exists())
        self.assertFalse(store.list_accounts()[0]["managed_login"])

    def test_migration_only_once_and_secrets_never_in_summary(self):
        old = dict(id="deepseek", source="api", status="ok", metrics=self.balance, last_success=self.now-450)
        receive.save(json.dumps(dict(version=1, updated_at=self.now-400, services=[old])).encode(),
                     self.path, "old", 100)
        store = Store(self.home)
        row, = store.list_accounts()
        self.assertEqual((row["status"], row["configured"], row["last_success"]), ("stale", False, self.now-450))
        store.remove_account("deepseek")
        self.assertEqual(Store(self.home).list_accounts(), [])
        store.set_account("deepseek", "test-only-credential")
        self.assertNotIn("test-only-credential", repr(store.list_accounts()))
        with patch("providers.fetch", return_value=self.balance):
            store.collect()
        last = receive.decode(self.path.read_bytes())["services"][-1]
        self.assertEqual((last["metrics"], last["status"]), (self.balance, "ok"))
        self.assertNotIn(b"test-only-credential", self.path.read_bytes())
        self.assertEqual(store.db.stat().st_mode & 0o777, 0o600)

    def test_agy_link_preserves_manual_until_verified_and_syncs_to_panel(self):
        store = Store(self.home)
        gen = "a" * 32
        manual = [{"label": "7d", "value": "15%"}]
        auto = [{"label": "5h", "value": "0%"}, {"label": "7d", "value": "--"}]
        snap = {"generation": gen, "status": "ok", "last_success": self.now, "metrics": auto}
        store.set_account("antigravity", "manual-fixture", manual)
        store.expect_agy(gen)
        with patch("agy_service.call", return_value={**snap, "status": "unavailable"}):
            self.assertFalse(store.sync_agy())
        self.assertEqual(store.list_accounts()[0]["metrics"], manual)
        self.assertFalse(store.list_accounts()[0]["managed_login"])
        with patch("agy_service.call", return_value=snap) as rpc, patch("providers.fetch", return_value=manual):
            self.assertTrue(store.collect(scheduled=True))
            rpc.assert_called_once_with("tick", generation=gen, interval=5)
            self.assertFalse(store.collect(scheduled=True))
            rpc.assert_called_with("tick", generation=gen, interval=5)
        with store.connection() as db:
            self.assertIsNone(db.execute("SELECT secret FROM accounts WHERE provider='antigravity'").fetchone()[0])
        self.assertTrue(store.list_accounts()[0]["managed_login"])
        self.assertEqual(receive.decode(self.path.read_bytes())["services"][1]["metrics"], auto)
        with patch("agy_service.call", side_effect=OSError), patch("providers.fetch", return_value=self.balance) as fetch:
            store.set_account("deepseek", "fixture")
            self.assertTrue(store.collect())
            fetch.assert_called_once_with("deepseek", "fixture")
        rows = {r["provider"]: r for r in store.list_accounts()}
        self.assertEqual((rows["antigravity"]["status"], rows["antigravity"]["last_success"]), ("stale", self.now))
        self.assertEqual(rows["deepseek"]["status"], "ok")

    def test_agy_pending_restarts_verification_after_a_long_shutdown(self):
        store = Store(self.home)
        gen = "0" * 32
        store.expect_agy(gen)
        snapshot = {"generation": gen, "status": "stale", "last_success": self.now - 86400,
                    "metrics": [{"label": "5h", "value": "50%"}, {"label": "7d", "value": "80%"}]}
        with patch("agy_service.call", return_value=snapshot) as rpc:
            self.assertFalse(store.collect(scheduled=True))
            rpc.assert_called_once_with("tick", generation=gen, interval=5)
            self.assertFalse(self.path.exists())
        with patch("agy_service.call", return_value={**snapshot, "status": "ok", "last_success": self.now}):
            self.assertTrue(store.collect(scheduled=True))
        self.assertTrue(store.list_accounts()[0]["managed_login"])

    def test_agy_reconnect_disable_revoke_and_late_reply(self):
        store = Store(self.home)
        first, second = "1" * 32, "2" * 32
        auto = [{"label": "5h", "value": "80%"}, {"label": "7d", "value": "50%"}]
        snap = {"generation": first, "status": "ok", "last_success": self.now, "metrics": auto}
        store.expect_agy(first)
        with patch("agy_service.call", return_value=snap):
            self.assertTrue(store.sync_agy())
        store.expect_agy(second)
        with patch("agy_service.call", return_value={}) as rpc:
            store.cancel_agy(second)
            rpc.assert_called_once_with("revoke", generation=second)
        with patch("agy_service.call", return_value={**snap, "generation": second}):
            self.assertFalse(store.sync_agy())
        store.set_enabled("antigravity", False)
        with patch("agy_service.call") as rpc:
            self.assertFalse(store.collect())
            rpc.assert_not_called()
        store.set_enabled("antigravity", True)

        def replace_while_snapshot_returns(op, **_):
            if op == "snapshot":
                store.set_account("antigravity", "new-manual", [{"label": "7d", "value": "66%"}])
                return snap
            raise OSError("fixture offline")

        with patch("agy_service.call", side_effect=replace_while_snapshot_returns):
            self.assertFalse(store.sync_agy())
        self.assertFalse(store.list_accounts()[0]["managed_login"])
        self.assertEqual(store.list_accounts()[0]["metrics"][0]["value"], "66%")
        with patch("agy_service.call", return_value={}) as rpc:
            self.assertFalse(store.sync_agy())
            rpc.assert_called_once_with("revoke", generation=first)
        store.expect_agy(second)
        with patch("agy_service.call", return_value={**snap, "generation": second}):
            self.assertTrue(store.sync_agy())
        with patch("agy_service.call", side_effect=OSError):
            store.revoke_credentials("antigravity")
            self.assertFalse(store.sync_agy())
        self.assertEqual(store.credential_status("antigravity"), ("清除憑證失敗，可重試", True))
        with patch("agy_service.call", return_value={}) as rpc:
            self.assertFalse(store.collect())
            rpc.assert_called_once_with("revoke", generation=second)
        self.assertEqual(store.credential_status("antigravity"), ("Pi 未儲存憑證", False))
        self.assertEqual(receive.decode(self.path.read_bytes())["services"][1]["status"], "stale")

    def test_failure_isolated_rotation_cannot_publish_old_query(self):
        store = Store(self.home)
        store.set_account("deepseek", "first")
        store.set_account("codex", "other")
        def fetch(provider, secret):
            if provider == "codex":
                raise providers.ProviderError("授權已失效")
            return self.balance
        with patch("providers.fetch", side_effect=fetch):
            store.collect()
        codex, deepseek = store.list_accounts()
        self.assertEqual((codex["status"], deepseek["status"]), ("unavailable", "ok"))
        with patch("providers.fetch", side_effect=providers.ProviderError("連線失敗")), patch("state.time.time", return_value=self.now+10):
            store.collect()
        self.assertEqual(store.list_accounts()[1]["metrics"], self.balance)
        self.assertEqual(store.list_accounts()[1]["status"], "stale")
        def rotate(provider, secret):
            if provider == "deepseek":
                store.remove_account(provider)
                store.set_account(provider, "second")
            return self.balance
        with patch("providers.fetch", side_effect=rotate), patch("state.time.time", return_value=self.now+20):
            store.collect()
        self.assertEqual(store.list_accounts()[1]["metrics"], [])

    def test_negative_balance_and_disabled_accounts(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        with patch("providers.fetch", return_value=[{"label":"CNY", "value":"-1.02"}]):
            store.collect()
        self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1]["metrics"][0]["value"], "-1.02")
        store.set_enabled("deepseek", False)
        with patch("providers.fetch") as fetch, patch("state.time.time", return_value=self.now+10):
            store.collect()
            fetch.assert_not_called()
        self.assertEqual(store.list_accounts()[0]["status"], "stale")

    def test_idle_tick_after_failure_does_not_query_or_write(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        with patch("receive.boot_id", return_value="boot"), patch("state.time.monotonic") as clock, \
                patch("providers.fetch", side_effect=providers.ProviderError("連線失敗")) as fetch:
            clock.return_value = 100
            self.assertTrue(store.collect(scheduled=True))
            fetch.assert_called_once()
            files = {p: p.stat().st_mtime_ns for p in self.home.iterdir()}
            self.assertEqual(store.collect_lock.stat().st_mode & 0o777, 0o600)
            clock.return_value = 160
            # An NTP clock step must not cause another provider request in the same boot.
            with patch("state.time.time", return_value=self.now + 86400):
                self.assertFalse(Store(self.home).collect(scheduled=True))
            fetch.assert_called_once()
            self.assertEqual(files, {p: p.stat().st_mtime_ns for p in self.home.iterdir()})

    def test_live_interval_changes_manual_start_and_reboot(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        with patch("state.time.monotonic") as clock, patch("state.time.time") as wall, \
                patch("receive.boot_id") as boot, patch("providers.fetch", return_value=self.balance) as fetch:
            boot.return_value = "first"
            def tick(seconds, scheduled=True):
                clock.return_value = seconds
                wall.return_value = self.now + seconds
                return store.collect(scheduled=scheduled)
            self.assertTrue(tick(100))
            device_settings.save(self.home, "Asia/Taipei", "zh-Hant", 1)
            self.assertFalse(tick(130))
            self.assertTrue(tick(160))
            device_settings.save(self.home, "Asia/Taipei", "zh-Hant", 60)
            self.assertFalse(tick(760))
            self.assertTrue(tick(761, scheduled=False))
            self.assertFalse(tick(801))
            boot.return_value = "second"
            clock.return_value = 30
            wall.return_value = self.now + 820
            self.assertTrue(store.collect(scheduled=True))
            self.assertEqual(fetch.call_count, 4)

    def test_early_minute_tick_waits_only_until_due(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        with patch("state.time.monotonic") as clock, patch("state.time.time") as wall, \
                patch("receive.boot_id", return_value="boot"), patch("providers.fetch", return_value=self.balance) as fetch:
            wall.return_value = self.now
            clock.return_value = 100
            self.assertTrue(store.collect(scheduled=True))
            clock.return_value = 398.5
            wall.return_value = self.now + 298.5
            def advance(seconds):
                clock.return_value += seconds
                wall.return_value += seconds
            with patch("state.time.sleep", side_effect=advance) as sleep:
                self.assertTrue(store.collect(scheduled=True))
                sleep.assert_called_once_with(1.5)
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(json.loads((self.home / "last-attempt.json").read_bytes())["monotonic"], 400)

    def test_parallel_manual_collection_skips_an_active_attempt(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        def other_collection(provider, secret):
            self.assertFalse(Store(self.home).collect())
            return self.balance
        with patch("providers.fetch", side_effect=other_collection) as fetch:
            self.assertTrue(store.collect(scheduled=True))
            fetch.assert_called_once()

    def test_staleness_tracks_configured_interval(self):
        store = Store(self.home)
        store.set_account("deepseek", "test")
        with patch("state.time.time", return_value=self.now), patch("providers.fetch", return_value=self.balance):
            store.collect()
        with patch("state.time.time", return_value=self.now + 1200):
            self.assertEqual(store.list_accounts()[0]["status"], "stale")
            device_settings.save(self.home, "Asia/Taipei", "zh-Hant", 10)
            self.assertEqual(store.list_accounts()[0]["status"], "ok")

    def test_revoke_clears_managed_profile_and_preserves_only_stale_quota(self):
        store = Store(self.home)
        profile = self.home / ("codex-" + "1" * 32)
        profile.mkdir()
        (profile / "auth.json").write_text('{"fixture":true}')
        store.activate_codex(profile, [{"label": "5h", "value": "37%"}])
        store.revoke_credentials("codex")
        self.assertFalse(profile.exists())
        self.assertFalse(store.collect())
        self.assertEqual(store.credential_status("codex"), ("Pi 未儲存憑證", False))
        self.assertEqual(store.list_accounts()[0]["status"], "stale")
        self.assertEqual(json.loads(self.path.read_bytes())["services"][0]["metrics"][0]["value"], "37%")

    def test_queued_provider_does_not_send_revoked_or_replaced_credential(self):
        store = Store(self.home)
        for provider in ("deepseek", "openrouter", "antigravity"):
            store.set_account(provider, "test-old")
        def revoke_waiting(provider, credential):
            for other in ("deepseek", "openrouter", "antigravity"):
                if other != provider:
                    store.revoke_credentials(other)
                    store.set_account(other, "test-replacement")
            return self.balance if provider == "deepseek" else [{"label":"5h", "value":"50%"}]
        with patch("providers.fetch", side_effect=revoke_waiting) as fetch:
            self.assertTrue(store.collect())
            fetch.assert_called_once()

    def test_claude_worker_revokes_only_the_dedicated_login_even_when_disabled(self):
        store = Store(self.home)
        profile = self.home / ".local/share/quota-claude-probe/profile"
        profile.mkdir(mode=0o700, parents=True)
        fixture = profile / ".credentials.json"
        fixture.write_text("fixture-only")
        other = profile / "settings.json"
        other.write_text("{}")
        with patch("claude_local.Path.home", return_value=self.home), patch("claude_local.activation", return_value=None):
            store.revoke_credentials("claude")
            self.assertTrue(fixture.exists())
            self.assertEqual(store.credential_status("claude"), ("Pi 正在撤銷專用登入", False))
            with patch("claude_local.clear_credentials", side_effect=PermissionError):
                self.assertTrue(store.collect_claude())
            self.assertTrue(fixture.exists())
            self.assertEqual(store.credential_status("claude"), ("清除憑證失敗，可重試", True))
            store.revoke_credentials("claude")
            self.assertTrue(store.collect_claude())
            self.assertFalse(fixture.exists())
            self.assertTrue(other.exists())
            fixture.write_text("new-login-fixture")
            self.assertEqual(store.credential_status("claude"), ("上次已清除 Pi 的專用憑證檔，尚未重新確認", True))
            store.revoke_credentials("claude")
            self.assertTrue(store.collect_claude())
            self.assertFalse(fixture.exists())
            self.assertTrue(other.exists())

    def test_claude_revoke_skips_missing_profile_and_refuses_linked_directories(self):
        lab = self.home / ".local/share/quota-claude-probe"
        other = self.home / "unrelated"
        other.mkdir(mode=0o700)
        other_profile = other / "profile"
        other_profile.mkdir(mode=0o700)
        fixture = other_profile / ".credentials.json"
        fixture.write_text("fixture")
        with patch("claude_local.Path.home", return_value=self.home):
            claude_local.clear_credentials()
            self.assertFalse(lab.exists())
            lab.parent.mkdir(parents=True)
            lab.symlink_to(other, target_is_directory=True)
            with self.assertRaises(OSError):
                claude_local.clear_credentials()
            lab.unlink()
            lab.mkdir()
            (lab / "profile").symlink_to(other_profile, target_is_directory=True)
            with self.assertRaises(OSError):
                claude_local.clear_credentials()
            self.assertTrue(fixture.exists())

    def test_claude_owner_unit_verifies_bound_profile_before_unlinking(self):
        state = self.home / ".local/share/quota-desk"
        state.mkdir(parents=True)
        profile = state.parent / "quota-claude-probe/profile"
        profile.mkdir(mode=0o700, parents=True)
        fixture = profile / ".credentials.json"
        fixture.write_text("fixture")
        root = state.parent
        state_mount = ("0:39", root / "quota-desk", state)
        with patch("claude_local.Path.home", return_value=self.home), \
                patch.dict(os.environ, QUOTA_DESK_CLAUDE_VERIFY_BIND="1"):
            for bad in (("0:39", root / "unrelated/profile", profile),
                        ("0:40", root / "quota-claude-probe/profile", profile)):
                with patch("claude_local._mount_origin", side_effect=[state_mount, bad]), self.assertRaises(OSError):
                    claude_local.clear_credentials()
                self.assertTrue(fixture.exists())
            misplaced = ("0:39", Path("/unrelated/quota-desk"), state)
            with patch("claude_local._mount_origin", return_value=misplaced), self.assertRaises(OSError):
                claude_local.clear_credentials()
            self.assertTrue(fixture.exists())
            valid = ("0:39", root / "quota-claude-probe/profile", profile)
            with patch("claude_local._mount_origin", side_effect=[state_mount, valid]):
                claude_local.clear_credentials()
            self.assertFalse(fixture.exists())

    def test_claude_mount_origin_uses_live_fd_mount_id(self):
        home = "/home/desk/.local/share"
        records = (f"31 13 179:2 /elsewhere {home}/quota-desk rw - ext4 /dev/root rw\n"
                   f"64 13 179:2 {home}/quota-desk {home}/quota-desk rw - ext4 /dev/root rw\n")
        with patch.object(Path, "read_text", return_value="pos:\t0\nmnt_id:\t64\n"), \
                patch.object(Path, "open", return_value=io.StringIO(records)):
            self.assertEqual(claude_local._mount_origin(6), ("179:2", Path(home) / "quota-desk", Path(home) / "quota-desk"))

    def test_manual_claude_uses_pi_time_and_leaves_other_services_intact(self):
        store = Store(self.home)
        store.set_account("deepseek", "example")
        with patch("state.time.time", return_value=self.now), patch("providers.fetch", return_value=self.balance) as fetch:
            store.collect()
            before = receive.decode(self.path.read_bytes())["services"]
            self.assertEqual(len(before), 3)
            store.set_claude_usage(25, None)
            store.collect()
            self.assertEqual([call.args for call in fetch.call_args_list], [("deepseek", "example")] * 2)
            rows = receive.decode(self.path.read_bytes())["services"]
            self.assertEqual(rows[:-1], before)
            self.assertEqual(rows[-1], {"id": "claude", "source": "manual", "status": "ok",
                                        "metrics": [{"label": "5h", "value": "75%"}, {"label": "7d", "value": "--"}],
                                        "last_success": self.now})
            # A corrected entry in the same second must replace both the database and the panel summary.
            store.set_claude_usage(0, 100)
            self.assertEqual([m["value"] for m in receive.decode(self.path.read_bytes())["services"][-1]["metrics"]],
                             ["100%", "0%"])
        claude = store.list_accounts()[0]
        self.assertEqual((claude["provider"], claude["configured"], claude["enabled"]), ("claude", True, True))
        with store.connection() as db:
            self.assertIsNone(db.execute("SELECT secret FROM accounts WHERE provider='claude'").fetchone()[0])
        with patch("state.time.time", return_value=self.now + 1000):
            self.assertEqual(store.list_accounts()[0]["status"], "stale")
            store.publish(only_if_changed=True)
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1]["status"], "stale")

    def test_manual_claude_rejects_bad_percentages_without_changing_state(self):
        store = Store(self.home)
        for five, week in ((None, None), (False, 50), (25, 101), ("50", None), (0.5, 3), (-1, 100)):
            with self.subTest(five=five, week=week), self.assertRaises(ValueError):
                store.set_claude_usage(five, week)
        self.assertEqual(store.list_accounts(), [])
        self.assertFalse(self.path.exists())
        store.set_claude_usage(25, 50)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            store.set_claude_usage(100, -1)
        self.assertEqual(self.path.read_bytes(), before)
        with patch("receive.save", side_effect=OSError), self.assertRaises(OSError):
            store.set_claude_usage(1, 1)
        self.assertEqual([m["value"] for m in store.list_accounts()[0]["metrics"]], ["75%", "50%"])

    def test_manual_claude_disable_edit_reenable_and_remove(self):
        store = Store(self.home)
        with patch("state.time.time", return_value=self.now), patch("providers.fetch") as fetch:
            store.set_claude_usage(20, 50)
            store.set_enabled("claude", False)
            self.assertEqual(len(receive.decode(self.path.read_bytes())["services"]), 3)
            store.set_claude_usage(None, 75)
            self.assertFalse(store.list_accounts()[0]["enabled"])
            self.assertEqual(len(receive.decode(self.path.read_bytes())["services"]), 3)
            store.set_enabled("claude", True)
            latest = receive.decode(self.path.read_bytes())["services"][-1]
            self.assertEqual((latest["status"], [m["value"] for m in latest["metrics"]]), ("ok", ["--", "25%"]))
            self.assertFalse(store.collect(scheduled=True))
            store.remove_account("claude")
            self.assertEqual(Store(self.home).list_accounts(), [])
            self.assertEqual(len(receive.decode(self.path.read_bytes())["services"]), 3)
            self.assertFalse((self.home / "last-attempt.json").exists())
            fetch.assert_not_called()

    def test_claude_owner_opt_in_preserves_manual_and_last_automatic_reading(self):
        store = Store(self.home)
        unit = self.home / "test.wants"
        windows = {"five_hour": {"status": "ok", "remaining_pct": 93},
                   "seven_day": {"status": "unavailable", "remaining_pct": None}}
        pty = import_module("claude-probe.pty_usage")
        with patch.object(claude_local, "WANTS_LINK", unit), patch.object(pty, "probe") as probe, \
                patch("state.time.time", return_value=self.now) as wall, \
                patch("receive.boot_id", return_value="this-boot"), patch("state.time.monotonic") as clock:
            clock.return_value = 100
            store.set_claude_usage(55, 80)
            self.assertFalse(store.collect_claude())
            probe.assert_not_called()
            unit.symlink_to(self.home / "unit")
            probe.side_effect = pty.ProbeError("sensitive-output-from-terminal")
            self.assertTrue(store.collect_claude())
            self.assertEqual(store.list_accounts()[0]["source"], "manual")
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1]["source"], "manual")
            self.assertFalse(store.collect_claude())
            self.assertEqual(probe.call_count, 1)
            device_settings.save(self.home, "Asia/Taipei", "zh-Hant", 1)
            clock.return_value = 160
            wall.return_value += 60
            probe.side_effect = None
            probe.return_value = windows
            self.assertTrue(store.collect_claude())
            base = Path.home() / ".local/share/quota-claude-probe"
            probe.assert_called_with(base / "2.1.112/package/cli.js", base / "profile", timeout=240)
            row = receive.decode(self.path.read_bytes())["services"][-1]
            self.assertEqual(row, dict(id="claude", source="auto", status="ok", last_success=self.now+60,
                                       metrics=[{"label":"5h","value":"93%"}, {"label":"7d","value":"--"}]))
            for action in (lambda: store.set_enabled("claude", False), lambda: store.remove_account("claude")):
                with self.assertRaises(ValueError):
                    action()
            clock.return_value = 220
            wall.return_value += 60
            probe.side_effect = RuntimeError("sensitive-output-from-terminal")
            self.assertTrue(store.collect_claude())
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1], dict(row, status="stale"))
            self.assertNotIn("sensitive-output-from-terminal", repr(store.list_accounts()))
            unit.unlink()
            self.assertFalse(store.collect_claude())
            store.publish(only_if_changed=True)
            manual = receive.decode(self.path.read_bytes())["services"][-1]
            self.assertEqual((manual["source"], manual["last_success"], manual["metrics"][0]["value"]),
                             ("manual", self.now, "45%"))

    def test_claude_slow_read_does_not_hold_other_collectors_and_late_result_is_discarded(self):
        unit = self.home / "test.wants"
        unit.symlink_to(self.home / "unit")
        store = Store(self.home)
        store.set_account("deepseek", "test")
        def slow_read():
            other = Store(self.home)
            self.assertFalse(other.collect_claude())
            self.assertTrue(other.collect(scheduled=True))
            row = receive.decode(self.path.read_bytes())["services"][-1]
            self.assertEqual((row["id"], row["status"], row["metrics"]), ("deepseek", "ok", self.balance))
            unit.unlink()
            return [{"label":"5h","value":"96%"}]
        with patch.object(claude_local, "WANTS_LINK", unit), patch.object(claude_local, "read_limits", side_effect=slow_read), \
                patch("providers.fetch", return_value=self.balance):
            self.assertFalse(store.collect_claude())
            self.assertEqual([row["provider"] for row in store.list_accounts()], ["deepseek"])
            with store.connection() as db:
                self.assertIsNone(db.execute("SELECT provider FROM accounts WHERE provider='claude-local'").fetchone())

    def test_new_claude_opt_in_does_not_show_previous_account_on_initial_failure(self):
        unit = self.home / "test.wants"
        unit.symlink_to(self.home / "unit")
        store = Store(self.home)
        unavailable = dict(id="claude", source="auto", last_success=None, metrics=[], status="unavailable")
        with patch.object(claude_local, "WANTS_LINK", unit), patch.object(claude_local, "read_limits") as probe:
            probe.side_effect = claude_local.Unavailable()
            self.assertTrue(store.collect_claude())
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1], unavailable)
            unit.rename(self.home / "retired-link")
            unit.symlink_to(self.home / "unit")
            probe.side_effect = None
            probe.return_value = [{"label":"5h","value":"77%"}, {"label":"7d","value":"87%"}]
            self.assertTrue(store.collect_claude())
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1]["status"], "ok")
            unit.rename(self.home / "retired-again")
            unit.symlink_to(self.home / "unit")
            self.assertEqual(store.list_accounts(), [])
            probe.side_effect = claude_local.Unavailable()
            self.assertTrue(store.collect_claude())
            self.assertEqual(receive.decode(self.path.read_bytes())["services"][-1], unavailable)

    def test_claude_reader_rejects_unusable_and_out_of_range_windows(self):
        pty = import_module("claude-probe.pty_usage")
        for raw in (None, {}, {"status":"ok", "remaining_pct":False}, {"status":"ok","remaining_pct":101},
                    {"status":"stale", "remaining_pct":3}, {"status":"unavailable","remaining_pct":None}):
            with self.subTest(raw=raw), patch.object(pty, "probe", return_value={"five_hour":raw,"seven_day":raw}), \
                    self.assertRaises(claude_local.Unavailable):
                claude_local.read_limits()

if __name__ == "__main__":
    unittest.main()
