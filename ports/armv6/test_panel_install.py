import concurrent.futures
import fcntl
import os
import stat
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


HERE = Path(__file__).resolve().parent
# Exercise the exact installer logic without creating users or touching /etc.
SCRIPT = HERE / "install_panel.sh"
SOURCE = SCRIPT.read_text().split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
INSTALL = {"__name__": "panel_install_test"}
exec(compile(SOURCE, str(SCRIPT), "exec"), INSTALL)


class PanelInstallTest(unittest.TestCase):
    def test_private_root_setgid_feed_and_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp).resolve() / "quota-desk"
            feed = data / "panel"
            feed.mkdir(parents=True)
            snapshots = [feed / name for name in ("summary.json", "summary.clock.json",
                                                   "device-settings.json", "pair-display.json")]
            for snapshot in snapshots:
                snapshot.write_text("existing")
                snapshot.chmod(0o600)
            for _ in range(2):
                with mock.patch("os.fchmod", wraps=os.fchmod) as chmod:
                    INSTALL["feed_permissions"](data, os.getuid(), os.getgid())
                self.assertEqual([call.args[1] for call in chmod.call_args_list], [0o700] + [0o640] * 4 + [0o2750])
                self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
                mode = stat.S_IMODE(feed.stat().st_mode)
                if sys.platform == "darwin":
                    # APFS handles group inheritance differently and may clear directory SGID.
                    self.assertIn(mode, (0o750, 0o2750))
                else:
                    self.assertEqual(mode, 0o2750)
                self.assertEqual((feed.stat().st_uid, feed.stat().st_gid), (os.getuid(), os.getgid()))
                for snapshot in snapshots:
                    self.assertEqual(snapshot.read_text(), "existing")
                    self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o640)
                    self.assertEqual(snapshot.stat().st_gid, os.getgid())

    def test_feed_conflicts_preserve_existing_permissions_and_contents(self):
        for kind in ("unknown", "symlink", "hardlink", "directory", "fifo", "foreign_owner"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                data = Path(tmp).resolve()
                feed = data / "panel"
                feed.mkdir(mode=0o700)
                good = feed / "summary.json"
                good.write_text("existing")
                good.chmod(0o600)
                outside = data / "private"
                outside.write_text("private")
                outside.chmod(0o600)
                entry = feed / ("unrelated.json" if kind == "unknown" else "device-settings.json")
                if kind == "unknown":
                    entry.write_text("unrelated")
                    entry.chmod(0o644)
                elif kind == "symlink":
                    entry.symlink_to(outside)
                elif kind == "hardlink":
                    os.link(outside, entry)
                elif kind == "directory":
                    entry.mkdir()
                elif kind == "fifo":
                    os.mkfifo(entry)
                else:
                    entry.write_text("foreign")
                real_stat = os.stat
                def check_stat(path, *args, **kwargs):
                    info = real_stat(path, *args, **kwargs)
                    if kind == "foreign_owner" and path == entry.name:
                        fields = list(info)
                        fields[stat.ST_UID] = os.getuid() + 1
                        return os.stat_result(fields)
                    return info
                with mock.patch("os.stat", side_effect=check_stat), self.assertRaisesRegex(SystemExit, "目錄衝突"):
                    INSTALL["feed_permissions"](data, os.getuid(), os.getgid())
                self.assertEqual({p.name for p in feed.iterdir()}, {good.name, entry.name})
                self.assertEqual(stat.S_IMODE(good.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(feed.stat().st_mode), 0o700)

    def test_clean_only_recognizable_abandoned_writer_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            feed = root / "panel"
            feed.mkdir(mode=0o700)
            with tempfile.NamedTemporaryFile(dir=feed, prefix=".quota-desk-panel-pending-", delete=False) as f:
                stale = Path(f.name)
            outside = root / "other"
            outside.write_text("private")
            link = feed / ".quota-desk-panel-pending-12345678"
            os.link(outside, link)
            with self.assertRaisesRegex(SystemExit, "目錄衝突"):
                INSTALL["feed_permissions"](root, os.getuid(), os.getgid())
            self.assertTrue(stale.exists())
            link.unlink()
            INSTALL["feed_permissions"](root, os.getuid(), os.getgid())
            self.assertFalse(stale.exists())
            self.assertEqual(outside.read_text(), "private")

    def test_directory_flock_waits_for_writer_before_checking_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            feed = root / "panel"
            feed.mkdir()
            in_progress = feed / "in-progress"
            in_progress.write_text("published")
            fd = os.open(feed, os.O_DIRECTORY | os.O_RDONLY)
            started = threading.Event()
            def install():
                started.set()
                INSTALL["feed_permissions"](root, os.getuid(), os.getgid())
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    task = pool.submit(install)
                    try:
                        self.assertTrue(started.wait(timeout=2))
                        with self.assertRaises(concurrent.futures.TimeoutError):
                            task.result(timeout=0.1)
                        in_progress.rename(feed / "summary.json")
                    finally:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    task.result(timeout=5)
                self.assertEqual((feed / "summary.json").read_text(), "published")
            finally:
                os.close(fd)

    def test_link_in_feed_or_any_parent_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "other"
            target.mkdir(mode=0o700)
            (root / "panel").symlink_to(target, target_is_directory=True)
            for data in [root, root / "panel"]:
                with self.subTest(data=data), self.assertRaises(OSError):
                    INSTALL["feed_permissions"](data, os.getuid(), os.getgid())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)

    def test_refuse_login_account_or_shared_primary_group(self):
        name = INSTALL["PANEL"]
        owner = SimpleNamespace(pw_name="desk", pw_uid=1000, pw_gid=1000)
        user = SimpleNamespace(pw_name=name, pw_uid=950, pw_gid=950, pw_gecos=INSTALL["GECOS"],
                               pw_shell="/usr/sbin/nologin", pw_dir="/nonexistent")
        group = SimpleNamespace(gr_gid=950, gr_mem=[])
        with mock.patch.object(Path, "read_text", return_value="UID_MIN 1000\nGID_MIN 1000"), \
             mock.patch("pwd.getpwnam", return_value=user), mock.patch("grp.getgrnam", return_value=group), \
             mock.patch("pwd.getpwall", return_value=[owner, user]), \
             mock.patch("os.getgrouplist", return_value=[950]), mock.patch("subprocess.run") as run:
            self.assertEqual(INSTALL["panel_group"](owner), 950)
            user.pw_shell = "/bin/bash"
            with self.assertRaises(SystemExit):
                INSTALL["panel_group"](owner)
            user.pw_shell = "/usr/sbin/nologin"
            owner.pw_gid = 950
            with self.assertRaises(SystemExit):
                INSTALL["panel_group"](owner)
            run.assert_not_called()

    def test_fresh_system_user_and_group(self):
        name = INSTALL["PANEL"]
        owner = SimpleNamespace(pw_name="desk", pw_uid=1000, pw_gid=1000)
        user = SimpleNamespace(pw_name=name, pw_uid=950, pw_gid=950, pw_gecos=INSTALL["GECOS"],
                               pw_shell="/usr/sbin/nologin", pw_dir="/nonexistent")
        group = SimpleNamespace(gr_gid=950, gr_mem=[])
        with mock.patch.object(Path, "read_text", return_value="UID_MIN 1000\nGID_MIN 1000"), \
             mock.patch("pwd.getpwnam", side_effect=[KeyError, user]), \
             mock.patch("grp.getgrnam", side_effect=[KeyError, group]), \
             mock.patch("pwd.getpwall", return_value=[owner]), \
             mock.patch("os.getgrouplist", return_value=[950]), mock.patch("subprocess.run") as run:
            self.assertEqual(INSTALL["panel_group"](owner), 950)
            self.assertEqual(run.call_args_list, [
                mock.call(["groupadd", "--system", name], check=True),
                mock.call(["useradd", "--system", "--gid", name, "--no-create-home", "--home-dir",
                           "/nonexistent", "--shell", "/usr/sbin/nologin", "--comment", INSTALL["GECOS"], name],
                          check=True),
            ])

    def test_unit_keeps_model_and_exposes_only_feed(self):
        conf = (HERE / "quota-desk-display.conf").read_text().splitlines()
        self.assertFalse(any(line.startswith(("ExecStart=", "BindPaths=", "PrivateDevices=yes")) for line in conf))
        binds = [line for line in conf if line.startswith("BindReadOnlyPaths=")]
        self.assertEqual(binds, ["BindReadOnlyPaths=@HOME@/.local/share/quota-desk/panel:/run/quota-desk-display/feed"])
        for line in ["User=quota-desk-panel", "Group=quota-desk-panel", "SupplementaryGroups=spi gpio",
                     "ProtectHome=tmpfs", "WorkingDirectory=/run/quota-desk-display", "PrivateNetwork=yes",
                     "Environment=QUOTA_DESK_PANEL_DIR=/run/quota-desk-display/feed", "ProtectProc=invisible",
                     "ProcSubset=all", "NoNewPrivileges=yes", "CapabilityBoundingSet=",
                     "SystemCallFilter=~socket socketpair connect io_uring_setup", "RestrictNamespaces=yes"]:
            self.assertIn(line, conf)


if __name__ == "__main__":
    unittest.main()
