"""Owner-enabled, Pi-local Claude Code usage reader. No network or credential handling here."""
from importlib import import_module
import os
from pathlib import Path
import stat
import subprocess


WANTS_LINK = Path("/etc/systemd/system/quota-desk-collect.service.wants/quota-desk-claude.service")


def activation():
    """Identify this specific persistent systemd opt-in, including disable/enable races."""
    try:
        info = WANTS_LINK.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
    return None


def _mount_origin(fd):
    """Get the filesystem, source directory and mount point of this open directory."""
    info = Path(f"/proc/self/fdinfo/{fd}").read_text().splitlines()
    mount_id = next((line.split()[1] for line in info if line.startswith("mnt_id:")), None)
    with Path("/proc/self/mountinfo").open() as mounts:
        for line in mounts:
            fields = line.split()
            if fields[0] == mount_id:
                return fields[2], Path(fields[3]), Path(fields[4])
    raise OSError("unverified mount")


def clear_credentials():
    home = Path.home()
    relative = Path(".local/share/quota-claude-probe/profile")
    directory = os.O_DIRECTORY | os.O_NOFOLLOW
    traverse = directory | getattr(os, "O_PATH", os.O_RDONLY)
    fd = os.open(home, traverse)
    try:
        for part in relative.parts:
            flags = (directory | os.O_RDONLY) if part == relative.name else traverse
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                return  # This Pi may never have had a dedicated local profile.
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise OSError("nonprivate profile")
        if os.environ.get("QUOTA_DESK_CLAUDE_VERIFY_BIND") == "1":
            # A bind mount hides a symlink at its original source. Compare its live kernel mount ID and
            # source directory to the adjacent Quota Desk state mount before removing the credential.
            state = home / ".local/share/quota-desk"
            state_fd = os.open(state, traverse)
            try:
                dev, root, point = _mount_origin(state_fd)
            finally:
                os.close(state_fd)
            expected = (dev, root.parent / "quota-claude-probe/profile", home / relative)
            # The host filesystem can be mounted at /, /home, or another ancestor of the state directory.
            allowed_roots = {Path("/") / state.relative_to(parent) for parent in state.parents}
            if point != state or root not in allowed_roots or _mount_origin(fd) != expected:
                raise OSError("unexpected profile mount")
        try:
            os.unlink(".credentials.json", dir_fd=fd)
        except FileNotFoundError:
            return
        os.fsync(fd)
    finally:
        os.close(fd)


PROBLEMS = {
    "needs_interaction": "Claude Code 需要機主完成登入或首次設定",
    "rate_limited": "Claude 官方配額暫時限制查詢",
    "network_error": "Pi 無法連到 Claude 官方服務",
    "stale": "Claude Code 僅回傳過期配額",
}


class Unavailable(Exception):
    def __init__(self, reason=None):
        self.public_message = PROBLEMS.get(reason, "Claude Code 尚未回報可用的配額")
        super().__init__(self.public_message)


def read_limits():
    base = Path.home() / ".local/share/quota-claude-probe"
    pty = import_module("claude-probe.pty_usage")
    try:
        windows = pty.probe(base / "2.1.112/package/cli.js", base / "profile", timeout=240)
    except pty.ProbeError as exc:
        raise Unavailable(str(exc)) from None
    except (OSError, subprocess.SubprocessError):
        raise Unavailable from None
    metrics = []
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        window = windows.get(key) if isinstance(windows, dict) else None
        if not isinstance(window, dict):
            raise Unavailable
        value = window.get("remaining_pct")
        if window.get("status") == "ok" and type(value) is int and 0 <= value <= 100:
            text = f"{value}%"
        elif window.get("status") == "unavailable" and value is None:
            text = "--"
        else:
            raise Unavailable
        metrics.append({"label": label, "value": text})
    if all(entry["value"] == "--" for entry in metrics):
        raise Unavailable
    return metrics
