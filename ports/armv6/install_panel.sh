#!/bin/sh
set -eu
if [ "$(id -u)" -ne 0 ] || [ "$#" -ne 2 ]; then
    echo '請以 root 執行 install_panel.sh 帳號 家目錄。' >&2
    exit 1
fi
umask 077
src=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec 8>/run/quota-desk-panel-install.lock
flock -x 8
/usr/bin/python3 - "$1" "$2" "$src/quota-desk-display.conf" <<'PY'
import contextlib
import fcntl
import grp
import os
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PANEL = "quota-desk-panel"
GECOS = "Quota Desk e-paper display"
DROP_IN = Path("/etc/systemd/system/quota-desk-display.service.d/20-panel-isolation.conf")
FEED_FILES = {"summary.json", "summary.clock.json", "device-settings.json", "pair-display.json"}
PENDING = re.compile(r"\.quota-desk-panel-pending-[a-z0-9_]{8}")
CONFLICT = "panel/ 目錄衝突。請檢查非顯示用檔案、連結或檔案擁有者，再重新安裝。"


def fail(message):
    raise SystemExit(message)


def validate_owner(name, home):
    if (not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*", name) or name == PANEL
            or not re.fullmatch(r"/home/[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", home)
            or {"..", "."}.intersection(home.split("/"))):
        fail("原帳號或家目錄格式錯誤。")
    try:
        owner = pwd.getpwnam(name)
    except KeyError:
        fail("找不到指定的原帳號。")
    if owner.pw_uid == 0 or owner.pw_dir != home or not os.path.isdir(home):
        fail("原帳號的家目錄與系統登記不符。")
    return owner


def panel_group(owner):
    # Refuse a pre-existing regular account or a group shared with other users.
    limits = dict(re.findall(r"^\s*(UID_MIN|GID_MIN)\s+(\d+)\b",
                             Path("/etc/login.defs").read_text(), re.MULTILINE))
    try:
        account = pwd.getpwnam(PANEL)
    except KeyError:
        account = None
    try:
        group = grp.getgrnam(PANEL)
    except KeyError:
        if account is not None:
            fail("既有顯示帳號的群組不符。")
        subprocess.run(["groupadd", "--system", PANEL], check=True)
        group = grp.getgrnam(PANEL)
    gid = group.gr_gid
    if (not 0 < gid < int(limits.get("GID_MIN", 1000)) or group.gr_mem
            or any(u.pw_gid == gid and u.pw_name != PANEL for u in pwd.getpwall())):
        fail("顯示群組必須是未與其他帳號共用的系統群組。")
    if account is None:
        subprocess.run(["useradd", "--system", "--gid", PANEL, "--no-create-home", "--home-dir",
                        "/nonexistent", "--shell", "/usr/sbin/nologin", "--comment", GECOS, PANEL], check=True)
        account = pwd.getpwnam(PANEL)
    if (not 0 < account.pw_uid < int(limits.get("UID_MIN", 1000)) or account.pw_uid == owner.pw_uid
            or account.pw_gid != gid or account.pw_dir != "/nonexistent" or account.pw_gecos != GECOS
            or account.pw_shell != "/usr/sbin/nologin" or set(os.getgrouplist(PANEL, gid)) != {gid}
            or any(u.pw_uid == account.pw_uid and u.pw_name != PANEL for u in pwd.getpwall())):
        fail("既有顯示帳號與專用非登入系統帳號的設定不符。")
    return gid


def feed_permissions(data, uid, gid):
    # Never follow a link under the data owner's control while acting as root.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.ExitStack() as stack:
        fd = os.open("/", flags)
        stack.callback(os.close, fd)
        for part in data.parts[1:]:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        feed = os.open("panel", flags, dir_fd=fd)
        stack.callback(os.close, feed)
        fcntl.flock(feed, fcntl.LOCK_EX)
        if any(os.fstat(d).st_uid != uid for d in (fd, feed)):
            fail("資料與顯示目錄都必須由原帳號擁有。")

        # Validate the entire directory before making even one file group-readable.
        files = []
        leftovers = []
        for name in os.listdir(feed):
            pending = PENDING.fullmatch(name)
            if name not in FEED_FILES and not pending:
                fail(CONFLICT)
            entry = os.stat(name, dir_fd=feed, follow_symlinks=False)
            if not stat.S_ISREG(entry.st_mode) or entry.st_uid != uid or entry.st_nlink != 1:
                fail(CONFLICT)
            item = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=feed)
            stack.callback(os.close, item)
            opened = os.fstat(item)
            if not os.path.samestat(entry, opened) or opened.st_uid != uid or opened.st_nlink != 1:
                fail(CONFLICT)
            if pending:
                leftovers.append(name)
            else:
                files.append(item)

        for name in leftovers:
            os.unlink(name, dir_fd=feed)
        os.fchmod(fd, 0o700)
        for item in files:
            os.fchown(item, uid, gid)
            os.fchmod(item, 0o640)
        os.fchown(feed, uid, gid)
        os.fchmod(feed, 0o2750)


def write_drop_in(path, contents):
    path.parent.mkdir(mode=0o755, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        fail("systemd 設定目錄並非 root 專有。")
    path.parent.chmod(0o755)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(contents.encode())
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


if __name__ == "__main__":
    name, home, template = sys.argv[1:]
    owner = validate_owner(name, home)
    gid = panel_group(owner)
    data = Path(home) / ".local/share/quota-desk"
    # The login user creates its own directories, including on a fresh card.
    subprocess.run(["runuser", "-u", name, "--", "mkdir", "-p", "-m", "0700", "--", str(data / "panel")], check=True)
    feed_permissions(data, owner.pw_uid, gid)
    write_drop_in(DROP_IN, Path(template).read_text().replace("@HOME@", home))
PY
