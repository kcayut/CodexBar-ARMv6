import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import pty_usage as probe


SHA = "5bebf9a05e68059eae11d5031c7239f1aa1d49ef"
FIXTURES = "Tests/CodexBarTests/Fixtures/Providers/Claude"
HERE = Path(__file__).resolve().parent
# Includes starting a second Python interpreter on a single-core Pi Zero.
PTY_TIMEOUT = 10


def fixture(name):
    # Also works on a deployed port when the public recordings are supplied.
    if os.environ.get("CLAUDE_PROBE_FIXTURES"):
        return (Path(os.environ["CLAUDE_PROBE_FIXTURES"]) / name).read_bytes()
    try:
        return subprocess.check_output(
            ["git", "-C", str(HERE.parents[2]), "show", f"{SHA}:{FIXTURES}/{name}"],
            stderr=subprocess.DEVNULL)
    except (FileNotFoundError, subprocess.CalledProcessError):
        raise unittest.SkipTest("需可取得 v0.84.0 的 Git checkout，或設定 CLAUDE_PROBE_FIXTURES")


def simple(session, week):
    return ["Current session", session, "Resets 9am", "Current week (all models)", week]


def remaining(snapshot):
    return tuple(snapshot[key]["remaining_pct"] for key in ("five_hour", "seven_day"))


class PanelTests(unittest.TestCase):
    def test_upstream_differential_and_tall_terminal_replays(self):
        for name, expected in [("usage-pty-differential-redraw.ansi", (97, 73)),
                               ("usage-pty-2.1.294-tall-panel.ansi", (93, 80))]:
            with self.subTest(name=name):
                screen, stream = probe.terminal()
                data = fixture(name)
                # Include split UTF-8 codepoints and split VT escape sequences.
                for start in range(0, len(data), 43):
                    stream.feed(data[start:start + 43])
                rows = probe.visible_text(screen)
                self.assertEqual([s.rstrip() for s in rows if s.strip()],
                                 [s.rstrip() for s in screen.display if s.strip()])
                self.assertEqual(remaining(probe.read_panel(rows)), expected)

    def test_explicit_zero_unavailable_and_direction(self):
        self.assertEqual(remaining(probe.read_panel(simple("0% used", "100% used"))), (100, 0))
        self.assertEqual(remaining(probe.read_panel(simple("0% left", "N/A"))), (0, None))
        self.assertEqual(remaining(probe.read_panel(simple("Unavailable", "75% remaining"))), (None, 75))
        with self.assertRaisesRegex(probe.ProbeError, "^unavailable$"):
            probe.read_panel(simple("N/A", "Not available"))

    def test_partial_ambiguous_model_specific_and_context_never_substitute(self):
        for rows in [
            ["Current session", "5% used", "Current week (Sonnet only)", "20% used"],
            simple("105% used", "1% used"), simple("-1% used", "10% used"),
            simple("20%", "10% remaining"), simple("foo 3% used", "40% used"),
            simple("0% used", "Resets Tuesday") + ["Current week (Fable)", "8% used"],
            simple("0% used", "20% used") + ["Current session", "60% used"],
            ["What's contributing to your limits usage?"] + simple("17% used", "20% used"),
        ]:
            with self.subTest(rows=rows), self.assertRaisesRegex(probe.ProbeError, "^incomplete$"):
                probe.read_panel(rows)

    def test_old_data_refresh_and_service_errors(self):
        for marker, code in [("As of 10:00", "stale"), ("Cached usage", "stale"),
                             ("Refreshing… Esc to cancel", "loading"), ("HTTP 429", "rate_limited"),
                             ("Failed to load usage data", "query_error")]:
            with self.subTest(marker=marker), self.assertRaisesRegex(probe.ProbeError, "^" + code + "$"):
                probe.read_panel(simple("0% used", "20% used") + [marker])


class InteractiveTests(unittest.TestCase):
    def test_eof_between_sampled_frames_only_returns_fixed_errors(self):
        for final, expected in [
            ("Unable to connect to Anthropic services\r\nFailed to connect to api.anthropic.com: ETIMEDOUT",
             "network_error"),
            ("Current session\r\n3% used\r\nCurrent week (all models)\r\n27% used", "cli_exited"),
        ]:
            with self.subTest(expected=expected):
                screen, stream = probe.terminal()
                chunks = [b"Starting", b"\x1b[2J\x1b[H" + final.encode(), b""]
                with mock.patch.object(probe.time, "monotonic", return_value=1.0), \
                     mock.patch.object(probe.select, "select", return_value=([9], [], [])), \
                     mock.patch.object(probe.os, "read", side_effect=chunks), \
                     mock.patch.object(probe.os, "write") as write, \
                     self.assertRaisesRegex(probe.ProbeError, "^" + expected + "$"):
                    probe.capture(9, screen, stream, deadline=2.0, settle=0.1)
                write.assert_not_called()

    def fake(self, root, body):
        program = Path(root) / "fake-cli"
        program.write_text("#!" + sys.executable + "\n" + textwrap.dedent("""
            import os, signal, sys, time, tty
            from pathlib import Path
            assert os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp()
            profile = Path(os.environ["HOME"])
            assert Path.cwd().samefile(profile / "work") and not any(Path.cwd().iterdir())
            assert "ANTHROPIC_API_KEY" not in os.environ
            assert "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ
            assert sys.argv[1:] == ["--allowed-tools", "", "--strict-mcp-config", "--settings",
                                   '{"remoteControlAtStartup":false,"disableAllHooks":true}']
            tty.setraw(0)
            def emit(text):
                os.write(1, text.encode("utf-8"))
            def record_input():
                (profile / "waiting").touch()
                (profile / "input").write_bytes(os.read(0, 4096))
                signal.pause()
            def prompt(placeholder=False):
                emit(('❯ Try "explain this file"' if placeholder else "❯") + "\\r\\n? for shortcuts")
                first = os.read(0, 4096)
                assert first == b"/usage"
                emit("\\x1b[2J\\x1b[H❯ /usage")
                second = os.read(0, 4096)
                (profile / "input").write_bytes(first + second)
            def panel(first, second, extra=""):
                emit("\\x1b[2J\\x1b[HCurrent session\\r\\n" + first + "\\r\\nCurrent week (all models)\\r\\n" + second + extra)
        """) + textwrap.dedent(body))
        program.chmod(0o700)
        return program

    def test_only_usage_sent_with_fresh_completed_redraw(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "synthetic", "CLAUDE_CODE_OAUTH_TOKEN": "synthetic",
                         "NODE_OPTIONS": "untrusted", "QUOTA_CLAUDE_PREFER_IPV4": "1"}
        ):
            exe = self.fake(root, """
                assert os.environ["NODE_OPTIONS"] == "--dns-result-order=ipv4first --no-network-family-autoselection"
                prompt(placeholder=True)
                assert (profile / "input").read_bytes() == b"/usage\\r"
                panel("10% used", "90% used", "\\r\\nRefreshing… Esc to cancel")
                time.sleep(0.4)
                panel("25% used", "0% left")
                signal.pause()
            """)
            self.assertEqual(remaining(probe.probe(exe, root, timeout=PTY_TIMEOUT, settle=0.15)), (75, 0))

    def test_does_not_submit_to_startup_dialog_or_accept_old_view(self):
        for startup, expected in [
            ("Quick safety check: do you trust the files?\r\n❯\r\n? for shortcuts", "needs_interaction"),
            ("Current session\r\n3% used\r\n❯\r\n? for shortcuts", "stale"),
            ("❯ a partially typed message\r\n? for shortcuts", "startup_timeout"),
        ]:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as root:
                exe = self.fake(root, f"emit({startup!r})\nrecord_input()")
                with self.assertRaisesRegex(probe.ProbeError, "^" + expected + "$"):
                    probe.probe(exe, root, timeout=PTY_TIMEOUT, settle=0.1)
                if expected == "startup_timeout":
                    self.assertTrue((Path(root) / "waiting").exists())
                self.assertFalse((Path(root) / "input").exists())

    def test_incomplete_times_out_and_child_is_reaped(self):
        with tempfile.TemporaryDirectory() as root:
            exe = self.fake(root, """
                (profile / "pid").write_text(str(os.getpid()))
                prompt()
                emit("\\x1b[2J\\x1b[HCurrent session\\r\\n2% used")
                signal.pause()
            """)
            with self.assertRaisesRegex(probe.ProbeError, "^incomplete$"):
                probe.probe(exe, root, timeout=PTY_TIMEOUT, settle=0.1)
            self.assertEqual((Path(root) / "input").read_bytes(), b"/usage\r")
            with self.assertRaises(ProcessLookupError):
                os.kill(int((Path(root) / "pid").read_text()), 0)

    def test_no_enter_when_typing_would_submit_a_conversation(self):
        with tempfile.TemporaryDirectory() as root:
            exe = self.fake(root, """
                emit('❯ Try "explain this file"\\r\\n? for shortcuts')
                assert os.read(0, 4096) == b"/usage"
                emit('\\x1b[2J\\x1b[H❯ Try "explain this file"/usage')
                record_input()
            """)
            with self.assertRaisesRegex(probe.ProbeError, "^command_unconfirmed$"):
                probe.probe(exe, root, timeout=PTY_TIMEOUT, settle=0.1)
            self.assertTrue((Path(root) / "waiting").exists())
            self.assertFalse((Path(root) / "input").exists())


if __name__ == "__main__":
    unittest.main()
