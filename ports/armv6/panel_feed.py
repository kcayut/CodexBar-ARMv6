"""Publish only the data the isolated e-paper reader is allowed to see."""
import fcntl
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import ssl
import stat
import sys
import tempfile
import time
from contextlib import contextmanager


@contextmanager
def feed(home):
    directory = Path(home) / "panel"
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        yield None  # A web-only installation has no panel.
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield directory
    finally:
        os.close(fd)


def read_file(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("面板輸入必須是一般檔案")
        raw = stream.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("面板輸入檔過大")
        return raw


def publish(path, data):
    if data is None:
        try:
            path.unlink()
        except FileNotFoundError:
            return
    else:
        try:
            if read_file(path, len(data)) == data:
                return
        except (FileNotFoundError, ValueError):
            pass
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".quota-desk-panel-pending-", delete=False) as temp:
            name = Path(temp.name)
            try:
                temp.write(data)
                temp.flush()
                os.fchmod(temp.fileno(), 0o640)  # SGID supplies the panel's read-only group.
                os.fsync(temp.fileno())
                os.replace(name, path)
            finally:
                name.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_summary(home):
    if __package__:
        from . import receive
    else:
        import receive
    with feed(home) as target:
        if target is None:
            return
        try:
            raw = read_file(home / "summary.json", receive.LIMIT)
            doc = receive.decode(raw)
        except (FileNotFoundError, ValueError, RecursionError):
            publish(target / "summary.clock.json", None)
            publish(target / "summary.json", None)
            return
        digest = hashlib.sha256(raw).hexdigest()
        clock = None
        try:
            source = json.loads(read_file(home / "summary.clock.json", 2048))
            boot, arrival = source["boot_id"], source["monotonic"]
            if (source["sha256"] == digest and source["updated_at"] == doc["updated_at"]
                    and isinstance(boot, str) and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", boot)
                    and type(arrival) in (float, int) and math.isfinite(arrival) and arrival >= 0):
                clock = json.dumps(dict(sha256=digest, updated_at=doc["updated_at"],
                                        boot_id=boot, monotonic=arrival)).encode()
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            pass  # The original snapshot is still useful. Without a receipt its display is stale.
        publish(target / "summary.clock.json", clock)
        publish(target / "summary.json", raw)


def publish_settings(home):
    if __package__:
        from . import device_settings
    else:
        import device_settings
    with feed(home) as target:
        if target is not None:
            try:
                record = json.loads(read_file(home / device_settings.FILENAME, 2048))
                data = json.dumps(device_settings.validated(**record)).encode()
            except (OSError, TypeError, ValueError, RecursionError):
                data = None
            publish(target / device_settings.FILENAME, data)


def publish_pair(home, *, revoke=False):
    """Caller holds the web setup lock, including during migration."""
    with feed(home) as target:
        if target is None:
            return
        card = None
        try:
            if not revoke and not os.path.lexists(home / "admin-password.json"):
                pair = json.loads(read_file(home / "pair-display.json", 2048))
                challenge = json.loads(read_file(home / "setup-code.json", 2048))
                code, expires = pair["code"], pair["expires"]
                if (challenge["kind"] == "display" and type(expires) is int
                        and expires == challenge["expires"] and 0 < expires - time.time() <= 600
                        and isinstance(code, str) and re.fullmatch(r"[0-9]{8}", code)
                        and hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), challenge["hash"])):
                    cert = ssl.PEM_cert_to_DER_cert(read_file(home / "tls.crt", 65536).decode("ascii"))
                    card = json.dumps(dict(code=code, expires=expires, fingerprint=hashlib.sha256(cert).hexdigest())).encode()
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        publish(target / "pair-display.json", card)


def bootstrap(home):
    publish_summary(home)
    publish_settings(home)
    # Also works on the receiver-only install, before the web module is installed.
    with os.fdopen(os.open(home / "web-setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        publish_pair(home)


if __name__ == "__main__":
    bootstrap(Path(sys.argv[1]))
