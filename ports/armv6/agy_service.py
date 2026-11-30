"""Private socket-activated Antigravity account worker. The web service sees only OAuth prompts and quota."""
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import stat
import threading
import time

if __package__:
    from . import agy_cli, device_settings, receive
else:
    import agy_cli
    import device_settings
    import receive


SOCKET = "/run/quota-desk-agy.sock"
STATE = "/var/lib/quota-desk-agy"
MAX_FRAME = 16384
CANDIDATE_TTL = 30 * 60
GENERATION = re.compile(r"[0-9a-f]{32}")
OWNER = re.compile(r"[0-9a-f]{64}")
PERCENT = re.compile(r"(?:--|(?:100|[1-9]?[0-9])%)")
REJECTED = "無法套用 Antigravity 請求"
QUOTA_REASONS = {agy_cli.TIMEOUT_ERROR: "quota_timeout", agy_cli.USAGE_COMMAND_ERROR: "quota_command_failed",
                 agy_cli.USAGE_ERROR: "quota_unavailable"}


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def pack(record):
    line = json.dumps(record, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    if len(line) > MAX_FRAME:
        raise ValueError(REJECTED)
    return line


def unpack(stream):
    line = stream.readline(MAX_FRAME + 1)
    if not line or len(line) > MAX_FRAME or not line.endswith(b"\n"):
        raise ValueError(REJECTED)
    result = json.loads(line)
    if not isinstance(result, dict):
        raise ValueError(REJECTED)
    return result


def call(op, **fields):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(4)
        client.connect(SOCKET)
        client.sendall(pack(dict(op=op, **fields)))
        with client.makefile("rb") as stream:
            reply = unpack(stream)
    if reply.keys() != {"result"} or not isinstance(reply["result"], dict):
        raise ValueError(REJECTED)
    return reply["result"]


def empty_snapshot():
    return dict(generation=None, status="unavailable", last_success=None, metrics=[])


def checked_metrics(rows):
    if not isinstance(rows, list) or len(rows) != 2:
        raise ValueError(REJECTED)
    for label, row in zip(("5h", "7d"), rows):
        if (not isinstance(row, dict) or row.keys() != {"label", "value"} or row["label"] != label
                or not matches(PERCENT, row["value"])):
            raise ValueError(REJECTED)
    if all(row["value"] == "--" for row in rows):
        raise ValueError(REJECTED)
    return rows


class ActivationWriteError(OSError):
    """A validated quota could not be committed to local state."""


@dataclass(eq=False)
class Job:
    generation: str
    owner: str = ""
    phase: str = "starting"
    url: str = ""
    handle: object = None
    expires: float = 0
    timer: threading.Timer = None
    reason: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)


class Worker:
    def __init__(self, home=STATE):
        self.home = Path(home)
        self.home.mkdir(mode=0o700, exist_ok=True)
        info = self.home.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Antigravity 狀態目錄權限錯誤")
        self.manifest = self.home / "active.json"
        self.active = self._load()
        self.cv = threading.Condition()
        self.login = self.queued = self.running = None
        self.attempt = None
        self.interval = 5
        self.clean, self.closed = True, False
        self.thread = threading.Thread(target=self._run, name="agy-worker", daemon=True)
        self.thread.start()

    def _load(self):
        try:
            with self.manifest.open("rb") as stream:
                record = unpack(stream)
        except FileNotFoundError:
            return empty_snapshot()
        if record == empty_snapshot():
            return record
        if (record.keys() != empty_snapshot().keys() or not matches(GENERATION, record["generation"])
                or record["status"] not in ("ok", "stale") or type(record["last_success"]) is not int
                or record["last_success"] <= 0 or not self._profile(record["generation"]).is_dir()
                or self._profile(record["generation"]).is_symlink()):
            raise ValueError(REJECTED)
        checked_metrics(record["metrics"])
        return record

    def _profile(self, generation):
        return self.home / ("profile-" + generation)

    def _save(self, record):
        tmp = self.home / ".active.tmp"
        fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(pack(record))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, self.manifest)
        self.active = record
        directory = os.open(self.home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _prune(self):
        # Only the worker creates profile directories, and pruning never runs alongside a CLI.
        with self.cv:
            keep = {self.active["generation"]}
            flow = self.login
            if flow and flow.expires > time.monotonic() and not flow.cancel.is_set():
                keep.add(flow.generation)
        for path in self.home.glob("profile-*"):
            name = path.name[8:]
            if not matches(GENERATION, name):
                continue
            if name in keep:
                if path.is_symlink() or not path.is_dir():
                    continue
                # CLI-private scratch is recreated on the next run. Keep its OAuth profile.
                path = path / ".tmp"
            try:
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(path)
                else:
                    path.unlink()
            except FileNotFoundError:
                pass

    def _snapshot(self):
        record = dict(self.active)
        stamp = record["last_success"]
        if stamp and not -60 <= time.time() - stamp < device_settings.stale_after(self.interval):
            record["status"] = "stale"
        return record

    def _stop(self, job):
        if job is None or job.cancel.is_set():
            return
        job.cancel.set()
        if job.timer:
            job.timer.cancel()
        if self.queued is job:
            self.queued = None
        if job.handle is not None:
            # close waits for the child process group. Keep serving local socket requests during cleanup.
            threading.Thread(target=self._close_handle, args=(job.handle,), daemon=True).start()
        self.cv.notify_all()

    def _discard_candidate(self, job):
        self._stop(job)
        if job.expires and job.phase != "done":
            if self.running and not self.running.owner:
                self._stop(self.running)  # Release the worker to erase the retired profile promptly.
            self.clean = True
            self.cv.notify_all()

    def _expire(self, job):
        with self.cv:
            if self.login is job and job.phase in ("checking_quota", "quota_retry"):
                self._discard_candidate(job)
                job.phase, job.reason = "error", "retry_expired"

    @staticmethod
    def _close_handle(handle):
        try:
            handle.close()
        except Exception:
            pass  # The CLI owns process cleanup. No raw terminal error may leave this service.

    def _schedule(self, job):
        self.queued = job
        self.cv.notify_all()

    def request(self, op, **args):
        with self.cv:
            if self.closed:
                raise ValueError(REJECTED)
            generation, owner = args.get("generation"), args.get("owner")
            if "generation" in args and not matches(GENERATION, generation):
                raise ValueError(REJECTED)
            if "owner" in args and not matches(OWNER, owner):
                raise ValueError(REJECTED)
            flow = self.login
            if flow and flow.expires and time.monotonic() >= flow.expires:
                self._expire(flow)
            if op == "snapshot" and not args:
                return self._snapshot()
            if op == "tick" and args.keys() == {"generation", "interval"}:
                interval = args["interval"]
                if type(interval) is not int or interval not in device_settings.INTERVALS:
                    raise ValueError(REJECTED)
                if self.active["generation"] == generation:
                    self.interval = interval
                    if (not self.queued and not self.running
                            and (self.attempt is None or time.monotonic() - self.attempt >= interval * 60)):
                        self.attempt = time.monotonic()
                        self._schedule(Job(generation))
                return self._snapshot()
            if op == "begin" and args.keys() == {"owner", "generation"}:
                if flow and flow.generation == generation:
                    if flow.owner != owner:
                        raise ValueError(REJECTED)
                    return {"generation": generation}
                if self.active["generation"] == generation:
                    raise ValueError(REJECTED)
                if flow:
                    self._discard_candidate(flow)
                self._stop(self.running)
                self._stop(self.queued)
                self.login = Job(generation, owner)
                self._schedule(self.login)
                return {"generation": generation}
            if op == "login_status" and args.keys() == {"owner"}:
                if not flow or flow.owner != owner:
                    return dict(phase="idle", generation=None)
                reply = dict(phase=flow.phase, generation=flow.generation)
                if flow.phase == "authorize":
                    reply["url"] = flow.url
                elif flow.phase in ("error", "quota_retry"):
                    reply["reason"] = flow.reason
                return reply
            if op == "retry_quota" and args.keys() == {"owner", "generation"}:
                if not flow or flow.owner != owner or flow.generation != generation:
                    raise ValueError(REJECTED)
                if flow.phase == "checking_quota":
                    return {}
                if flow.phase != "quota_retry":
                    raise ValueError(REJECTED)
                if self.running is not flow:
                    self._stop(self.running)
                self._stop(self.queued)
                flow.phase = "checking_quota"
                self._schedule(flow)
                return {}
            if op == "submit" and args.keys() == {"owner", "generation", "code"}:
                if (not flow or flow.owner != owner or flow.generation != generation or flow.phase != "authorize"
                        or not isinstance(args["code"], str) or not 1 <= len(args["code"]) <= 1024):
                    raise ValueError(REJECTED)
                try:
                    flow.handle.submit(args["code"])
                except (OSError, ValueError):
                    raise ValueError(REJECTED) from None
                flow.phase, flow.url = "verifying", ""
                return {}
            if op == "cancel" and args.keys() in ({"owner"}, {"owner", "generation"}):
                if flow and flow.owner == owner and generation in (None, flow.generation):
                    self._discard_candidate(flow)
                    self.login = None
                return {}
            if op == "revoke" and args.keys() == {"generation"}:
                if self.active["generation"] == generation:
                    self._save(empty_snapshot())
                    self.attempt = None
                for job in (self.queued, self.running):
                    if job and job.generation == generation:
                        self._stop(job)
                if flow and flow.generation == generation:
                    self._discard_candidate(flow)
                    self.login = None
                self.clean = True
                self.cv.notify_all()
                return {}
        raise ValueError(REJECTED)

    def _record_login_result(self, stage, reason):
        # SSH diagnostics outlive the browser session. Only internal stage and reason codes reach disk.
        try:
            receive.atomic_write(self.home / "last-login-result.json", pack(dict(stage=stage, reason=reason)))
        except OSError:
            pass  # A diagnostic write must never change the outcome of login or account activation.

    def _login_failed(self, job, error):
        message = str(error) if isinstance(error, agy_cli.providers.ProviderError) else ""
        if message == agy_cli.LOGIN_STORAGE_ERROR:
            reason = "credential_store_failed"
        elif job.phase == "starting" and message != agy_cli.LOGIN_COMMAND_ERROR:
            reason = "start_failed"
        elif message == agy_cli.TIMEOUT_ERROR:
            reason = "code_timeout" if job.phase == "authorize" else "login_timeout"
        elif job.phase == "verifying" and message == agy_cli.LOGIN_EXCHANGE_ERROR:
            reason = "exchange_failed"
        elif job.phase == "verifying" and message == agy_cli.LOGIN_EXCHANGE_UNCONFIRMED:
            reason = "exchange_unconfirmed"
        elif job.phase == "verifying" and message == agy_cli.LOGIN_TLS_TIMEOUT:
            reason = "exchange_tls_timeout"
        else:
            reason = "login_cli_failed"
        self._record_login_result(job.phase, reason)
        job.phase, job.reason, job.url = "error", reason, ""

    def _login(self, job, profile):
        handle = None
        try:
            try:
                profile.mkdir(mode=0o700)  # A new login must never inherit a previous CLI account.
            except OSError:
                raise agy_cli.providers.ProviderError(agy_cli.LOGIN_STORAGE_ERROR) from None
            handle = agy_cli.start_login(profile)
            with self.cv:
                if job.cancel.is_set():
                    return
                job.handle = handle
            url = handle.wait_url()
            if not agy_cli.valid_google_url(url):
                raise ValueError(REJECTED)
            with self.cv:
                if job.cancel.is_set():
                    return
                job.phase, job.url = "authorize", url
            handle.wait()
            with self.cv:
                if job.cancel.is_set():
                    return
                if job.phase != "verifying":
                    raise ValueError(REJECTED)
                # The official CLI has confirmed login. Retry only its quota query until this fixed deadline.
                job.phase = "checking_quota"
                job.expires = time.monotonic() + CANDIDATE_TTL
                job.timer = threading.Timer(CANDIDATE_TTL, self._expire, args=(job,))
                job.timer.daemon = True
                job.timer.start()
        except Exception as error:
            with self.cv:
                if not job.cancel.is_set():
                    if job.timer:
                        job.timer.cancel()
                        job.expires = 0
                    self._login_failed(job, error)
        finally:
            with self.cv:
                job.handle, job.url = None, ""
            if handle is not None:
                self._close_handle(handle)

    def _perform(self, job):
        profile = self._profile(job.generation)
        if job.cancel.is_set():
            return
        if job.owner and not job.expires:
            self._login(job, profile)
            if not job.expires:
                return
        if job.cancel.is_set():
            return
        metrics = checked_metrics(agy_cli.read_limits(profile, cancel=job.cancel))
        with self.cv:
            if job.cancel.is_set():
                return
            if job.owner and time.monotonic() >= job.expires:
                self._expire(job)
                return
            try:
                self._save(dict(generation=job.generation, status="ok", last_success=int(time.time()), metrics=metrics))
            except OSError:
                raise ActivationWriteError from None
            if job.owner:
                self._record_login_result("checking_quota", "ok")
                job.timer.cancel()
                job.expires = 0
                self.attempt = time.monotonic()
            job.phase = "done"

    def _run(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.queued or self.closed or self.clean)
                if self.closed:
                    return
                if self.clean:
                    job, self.clean = None, False
                else:
                    job, self.queued = self.queued, None
                self.running = job
            try:
                if job:
                    self._perform(job)
            except Exception as error:
                with self.cv:
                    if job and not job.cancel.is_set():
                        if job.owner and not job.expires:
                            self._record_login_result(job.phase, "login_cli_failed")
                            job.phase, job.reason, job.url = "error", "login_cli_failed", ""
                        elif job.owner:
                            message = str(error) if isinstance(error, agy_cli.providers.ProviderError) else ""
                            reason = ("activation_store_failed" if isinstance(error, ActivationWriteError)
                                      else QUOTA_REASONS.get(message, "quota_unavailable"))
                            self._record_login_result("checking_quota", reason)
                            job.phase, job.reason = "quota_retry", reason
                        elif self.active["generation"] == job.generation:
                            stale = dict(self.active, status="stale")
                            try:
                                self._save(stale)
                            except OSError:
                                self.active = stale
            finally:
                try:
                    self._prune()
                except OSError:
                    # A read-only or temporarily busy filesystem must not kill the only CLI worker.
                    with self.cv:
                        if not self.queued and not self.closed:
                            self.cv.wait(timeout=10)
                        self.clean = self.queued is None
                finally:
                    with self.cv:
                        self.running = None
                        self.cv.notify_all()

    def close(self):
        with self.cv:
            self.closed = True
            if self.login:
                self._discard_candidate(self.login)
                self.login = None
            self._stop(self.queued)
            self._stop(self.running)
            self.cv.notify_all()
        self.thread.join()
        self._prune()


def serve(listener, worker):
    while True:
        connection, _ = listener.accept()
        with connection:
            connection.settimeout(2)
            try:
                with connection.makefile("rb") as stream:
                    request = unpack(stream)
                result = worker.request(**request)
                response = pack({"result": result})
            except Exception:
                response = b'{"error":"rejected"}\n'
            try:
                connection.sendall(response)
            except OSError:
                pass


def main():
    # PrivatePIDs gives the service PID 1 while systemd supplies the outer PID.
    if os.environ.get("LISTEN_FDS") != "1":
        raise SystemExit("需要由 systemd socket 啟動")
    os.umask(0o077)
    with socket.socket(fileno=3) as listener:
        if (listener.family != socket.AF_UNIX or listener.getsockname() != SOCKET
                or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)):
            raise SystemExit("需要 Unix 監聽 socket")
        # DynamicUser StateDirectory may be a systemd-owned link into /var/lib/private.
        worker = Worker(Path(STATE).resolve(strict=True))
        try:
            serve(listener, worker)
        finally:
            worker.close()


if __name__ == "__main__":
    # Linux only delivers SIGTERM to PID 1 when it has an explicit handler.
    def shutdown(_signal, _frame):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    main()
