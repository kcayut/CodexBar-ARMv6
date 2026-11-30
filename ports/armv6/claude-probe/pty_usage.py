#!/usr/bin/env python3
"""單次從官方 Claude Code 的互動式 /usage 讀取本人訂閱額度。

用法：python3 pty_usage.py /絕對路徑/claude /絕對路徑/專用登入目錄
需安裝完整 VT 終端模擬器 pyte（Raspberry Pi OS 套件 python3-pyte）。
首次需互動時，請在專用目錄下權限 0700 的空 work 子目錄啟動同一官方
CLI，使用同一 HOME、CLAUDE_CONFIG_DIR，完成登入、初始設定或目錄信任。
程式只輸出剩餘百分比與狀態。可辨識 CLI 顯示的快取標記，
官方畫面未提供資料擷取時間時，無法獨立證實伺服器更新時間。
"""

import argparse
import copy
import errno
import fcntl
import json
import os
import pty
import re
import select
import signal
import stat
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path


COLUMNS, ROWS = 160, 200
HEADINGS = {"current session": "five_hour", "current week (all models)": "seven_day"}
PERCENT = re.compile(r"[\s\u2580-\u259f]*(\d{1,3})%\s*(used|left|remaining)")
INTERACTION = re.compile(
    r"quick safety check|do you trust the files|ready to code here|"
    r"select (?:a |your )?login method|choose (?:the |a )?(?:text |terminal )?(?:style|theme)|"
    r"please (?:run /login|log in|sign in)|not logged in|sign in to claude"
)
STALE = re.compile(r"\bas of\b|\bcached\s+(?:usage|limits|data|results)|\blast known\b|\bstale\b")
RATE_LIMIT = re.compile(r"rate[-_ ]limit(?:ed|_error|(?:s)? (?:reached|exceeded|hit))|"
                        r"too many requests|\b(?:http(?: status)?|error)[:, ]+429\b")
MAX_BYTES = 4 * 1024 * 1024


class ProbeError(Exception):
    """Only fixed status codes from this diagnostic may reach stdout."""


def screen_problem(text):
    if "unable to connect to anthropic services" in text:
        return "network_error"
    if INTERACTION.search(text):
        return "needs_interaction"
    if RATE_LIMIT.search(text):
        return "rate_limited"
    if STALE.search(text):
        return "stale"
    if re.search(r"failed to load usage|unable to (?:load|fetch) usage|error fetching usage", text):
        return "query_error"
    if re.search(r"refreshing|loading usage|fetching usage", text):
        return "loading"
    return None


def read_panel(lines):
    """Read complete, unambiguous buckets from one rendered terminal viewport."""
    rows = [line.strip(" │").casefold() for line in lines if line.strip(" │")]
    issue = screen_problem("\n".join(rows))
    if issue:
        raise ProbeError(issue)

    values = {}
    for index, line in enumerate(rows):
        if line.startswith(("what's contributing", "what’s contributing", "usage credits", "extra usage")):
            break
        key = HEADINGS.get(line)
        if not key:
            continue
        if key in values or index + 1 == len(rows):
            raise ProbeError("incomplete")
        raw = rows[index + 1]
        if raw in ("n/a", "unavailable", "not available"):
            values[key] = {"status": "unavailable", "remaining_pct": None}
            continue
        match = PERCENT.fullmatch(raw)
        if not match or int(match[1]) > 100:
            raise ProbeError("incomplete")
        percent = int(match[1])
        remaining = 100 - percent if match[2] == "used" else percent
        values[key] = {"status": "ok", "remaining_pct": remaining}
    if len(values) != len(HEADINGS):
        raise ProbeError("incomplete")
    if all(bucket["remaining_pct"] is None for bucket in values.values()):
        raise ProbeError("unavailable")
    return values


def terminal():
    try:
        import pyte
    except ImportError:
        raise ProbeError("missing_python3_pyte") from None
    screen = pyte.Screen(COLUMNS, ROWS)
    return screen, pyte.ByteStream(screen)


def visible_text(screen):
    # Keep the 160×200 viewport for all VT operations. Only its populated
    # rows and columns need pyte's (wide-character aware) text rendering.
    rows = [row for y, row in sorted(screen.buffer.items()) if 0 <= y < screen.lines and row]
    if not rows:
        return []
    view = copy.copy(screen)
    view.buffer = rows
    view.lines = len(rows)
    view.columns = min(screen.columns, 1 + max(max(row) for row in rows))
    return view.display


def capture(master, screen, stream, deadline, settle):
    # Only pyte-generated VT device/cursor replies may go back to the child.
    def reply(data):
        if re.fullmatch(r"\x1b\[(?:[0-9;]+R|\??[0-9;]+c|0n)", data):
            os.write(master, data.encode("ascii"))
    screen.write_process_input = reply
    stage = "startup"
    received = 0
    last_frame = 0.0
    last_reason = "startup_timeout"
    result = None
    dirty = False
    while time.monotonic() < deadline:
        ready = select.select([master], [], [], 0.1)[0]
        if ready:
            try:
                chunk = os.read(master, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b""
            if not chunk:
                # The last redraw can arrive immediately before EOF, between
                # sampled frames. Only recover a known error from that frame.
                message = "\n".join(visible_text(screen)).casefold()
                raise ProbeError(screen_problem(message) or "cli_exited")
            received += len(chunk)
            if received > MAX_BYTES:
                raise ProbeError("output_too_large")
            stream.feed(chunk)
            dirty = True
        now = time.monotonic()
        if dirty and (not ready or now - last_frame >= 0.25):
            last_frame = now
            dirty = False
            rows = visible_text(screen)
            lowered = "\n".join(row.strip().casefold() for row in rows)
            if stage != "submitted":
                issue = screen_problem(lowered)
                if issue:
                    raise ProbeError(issue)
                if any(row.strip().casefold() in HEADINGS for row in rows):
                    raise ProbeError("stale")
                # Type first, then verify the complete composer before pressing Enter.
                # Gray placeholder text disappears on input; prefilled text does not.
                composers = [row.strip() for row in rows if row.lstrip().startswith("❯")]
                if stage == "startup" and "for shortcuts" in lowered and len(composers) == 1 and (
                    composers[0] == "❯" or re.fullmatch(r'❯\s+Try\s+["“].+["”]', composers[0])
                ):
                    os.write(master, b"/usage")
                    stage = "typed"
                    last_reason = "command_unconfirmed"
                elif stage == "typed" and len(composers) == 1 and re.fullmatch(r"❯\s*/usage", composers[0]):
                    os.write(master, b"\r")
                    stage = "submitted"
                    last_reason = "incomplete"
                continue
            try:
                values = read_panel(rows)
            except ProbeError as exc:
                last_reason = str(exc)
                if last_reason not in ("incomplete", "loading"):
                    raise
                result = None
            else:
                if values != result:
                    result, unchanged_since = values, now
        if not dirty and result is not None and now - unchanged_since >= settle:
            return result
    raise ProbeError(last_reason)


def controlling_tty():
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def probe(executable, profile, timeout=240, settle=2.0):
    executable, profile = Path(executable), Path(profile)
    if not executable.is_absolute() or not profile.is_absolute():
        raise ProbeError("setup_error")
    info = profile.stat()
    if not (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and info.st_mode & 0o077 == 0):
        raise ProbeError("private_profile_required")
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ProbeError("setup_error")
    screen, stream = terminal()
    work = profile / "work"
    work.mkdir(mode=0o700, exist_ok=True)
    info = work.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or any(work.iterdir())):
        raise ProbeError("private_empty_workdir_required")
    master, slave = pty.openpty()
    process = None
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLUMNS, 0, 0))
        env = {"HOME": str(profile), "CLAUDE_CONFIG_DIR": str(profile), "SHELL": "/bin/sh",
               "PATH": "/usr/local/bin:/usr/bin:/bin", "TERM": "xterm-256color", "LANG": "C.UTF-8"}
        if os.environ.get("QUOTA_CLAUDE_PREFER_IPV4") == "1":
            env["NODE_OPTIONS"] = "--dns-result-order=ipv4first --no-network-family-autoselection"
        process = subprocess.Popen(
            [str(executable), "--allowed-tools", "", "--strict-mcp-config", "--settings",
             '{"remoteControlAtStartup":false,"disableAllHooks":true}'],
            cwd=work, env=env,
            stdin=slave, stdout=slave, stderr=slave, preexec_fn=controlling_tty,
        )
        os.close(slave)
        slave = None
        return capture(master, screen, stream, time.monotonic() + timeout, settle)
    finally:
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        if slave is not None:
            os.close(slave)
        os.close(master)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("executable", help="官方 CLI 或啟動該 CLI 的絕對路徑")
    parser.add_argument("profile", help="已設定、權限 0700 的本人專用目錄")
    parser.add_argument("--timeout", type=int, default=240, help="逾時秒數，1 至 900")
    args = parser.parse_args()
    if not 1 <= args.timeout <= 900:
        parser.error("--timeout 必須介於 1 與 900 之間")
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        result = probe(args.executable, args.profile, args.timeout)
    except ProbeError as exc:
        result = {"error": str(exc)}
    except (OSError, subprocess.SubprocessError):
        result = {"error": "setup_error"}
    except KeyboardInterrupt:
        result = {"error": "interrupted"}
    print(json.dumps(result, separators=(",", ":")))
    return int("error" in result)


if __name__ == "__main__":
    sys.exit(main())
