"""Managed ChatGPT sign-in and quota reads over the official Codex stdio protocol."""
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time

if __package__:
    from .providers import ProviderError
else:
    from providers import ProviderError


DEVICE_URL = "https://auth.openai.com/codex/device"
BUNDLED_SERVER = "/usr/local/lib/quota-desk-native/codex-app-server"
# A cold app-server handshake alone takes over 30 seconds on the original Pi Zero.
REQUEST_TIMEOUT = 120
LOGIN_TIMEOUT = 15 * 60
MAX_FRAME = 256 * 1024
START_ERROR = "無法啟動官方 Codex CLI"
RPC_ERROR = "官方 Codex CLI 未回報有效資料"
TIMEOUT_ERROR = "官方 Codex CLI 回應逾時"
LOGIN_ERROR = "未能完成 Codex 授權"
QUOTA_ERROR = "無法讀取 Codex 額度，請確認登入狀態"


class _ExpiredQuotaAccess(ProviderError):
    pass


def _access_expired(error):
    if not isinstance(error, dict):
        return False
    # These app-server versions wrap the backend HTTP status in the message.
    # Only inspect its header. A request ID, URL or body can contain unrelated numbers.
    message = error.get("message")
    prefix = message[:2048] if isinstance(message, str) else ""
    match = re.match(r"failed to fetch codex rate limits: (?:GET|POST) \S+ failed: (\d{3})\b", prefix)
    if match:
        return match.group(1) == "401"
    data = error.get("data")
    if not isinstance(data, dict):
        data = {}
    for status in (data.get("httpStatus"), data.get("statusCode"), error.get("code")):
        if type(status) is int and 400 <= status < 600:
            return status == 401
    expired_codes = ("access_token_expired", "token_expired")
    reason = prefix.lower().removeprefix("failed to fetch codex rate limits: ")
    return (data.get("code") in expired_codes or reason in
            (*expired_codes, "access token expired", "access token has expired"))


def _command():
    if shutil.which(BUNDLED_SERVER):
        return [BUNDLED_SERVER, "--listen", "stdio://"]
    cli = shutil.which("codex") or shutil.which("/usr/local/bin/codex")
    if cli:
        return [cli, "-c", 'cli_auth_credentials_store="file"', "app-server", "--listen", "stdio://"]
    return []


def available():
    return bool(_command())


def _credential_config(profile):
    # The standalone 0.118 app-server has no -c flag. Publish a complete file
    # atomically when the dedicated profile is first opened, even by two workers.
    config = profile / "config.toml"
    expected = b'cli_auth_credentials_store = "file"\n'
    if not config.exists():
        with tempfile.NamedTemporaryFile(dir=profile) as fresh:
            fresh.write(expected)
            fresh.flush()
            try:
                os.link(fresh.name, config)
            except FileExistsError:
                pass
    fd = os.open(config, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or os.read(fd, len(expected) + 1) != expected):
            raise ProviderError(START_ERROR)
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)


class _Session:
    def __init__(self, profile):
        command = _command()
        if not command:
            raise ProviderError(START_ERROR)
        path = Path(profile).absolute()
        if path.resolve() in (Path("/"), Path.home().resolve(), (Path.home() / ".codex").resolve()):
            raise ProviderError(START_ERROR)
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if os.fstat(fd).st_uid != os.geteuid():
                    raise ProviderError(START_ERROR)
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
            _credential_config(path)
            # Inherited API credentials, endpoint overrides and CLI profiles must not affect this account.
            env = {"HOME": str(path), "CODEX_HOME": str(path), "PATH": os.defpath}
            self.work = tempfile.TemporaryDirectory(prefix="quota-codex-work-")
            try:
                self.proc = subprocess.Popen(command, cwd=self.work.name, env=env, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             bufsize=0, start_new_session=True)
            except BaseException:
                self.work.cleanup()
                raise
        except (OSError, ValueError):
            raise ProviderError(START_ERROR) from None
        self.close_lock = threading.Lock()
        self.closed = False
        self.buffer = bytearray()
        self.early_completions = {}
        self.next_id = 1
        self.deadline = time.monotonic() + REQUEST_TIMEOUT

    def close(self):
        with self.close_lock:
            if self.closed:
                return
            self.closed = True
            try:
                if self.proc.poll() is None:
                    try:
                        os.killpg(self.proc.pid, signal.SIGTERM)
                        self.proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        os.killpg(self.proc.pid, signal.SIGKILL)
                        self.proc.wait(timeout=2)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            finally:
                self.proc.stdin.close()
                self.proc.stdout.close()
                self.work.cleanup()

    def send(self, method, params=None, request_id=None):
        message = {"method": method}
        if request_id is not None:
            message["id"] = request_id
        if params is not None:
            message["params"] = params
        try:
            self.proc.stdin.write(json.dumps(message).encode() + b"\n")
        except (OSError, ValueError):
            raise ProviderError(RPC_ERROR) from None

    def receive(self, deadline):
        while not self.closed:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError(TIMEOUT_ERROR)
            end = self.buffer.find(b"\n")
            if end >= 0:
                if end > MAX_FRAME:
                    break
                frame = self.buffer[:end]
                del self.buffer[:end + 1]
                try:
                    message = json.loads(frame)
                    if isinstance(message, dict):
                        return message
                except (ValueError, RecursionError):
                    pass
                break
            if len(self.buffer) > MAX_FRAME:
                break
            try:
                stream = self.proc.stdout.fileno()
                if not select.select([stream], [], [], min(1, remaining))[0]:
                    continue
                # close() can interrupt a blocked wait and may release this descriptor.
                with self.close_lock:
                    if self.closed:
                        break
                    chunk = os.read(stream, 8192)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            self.buffer.extend(chunk)
        raise ProviderError(RPC_ERROR)

    def response(self, request_id, deadline, error, check_expiry=False):
        while True:
            message = self.receive(deadline)
            if message.get("method") == "account/login/completed":
                params = message.get("params")
                if (isinstance(params, dict) and isinstance(params.get("loginId"), str)
                        and 1 <= len(params["loginId"]) <= 128):
                    # A fast completion may precede the login response on stdout.
                    if len(self.early_completions) >= 8:
                        raise ProviderError(RPC_ERROR)
                    self.early_completions[params["loginId"]] = params.get("success") is True
            elif type(message.get("id")) is int and message["id"] == request_id and "method" not in message:
                if check_expiry and _access_expired(message.get("error")):
                    raise _ExpiredQuotaAccess(error)
                if "error" in message or not isinstance(message.get("result"), dict):
                    raise ProviderError(error)
                return message["result"]

    def request(self, method, params, error, check_expiry=False):
        if self.next_id == 1:
            self.send("initialize", {"clientInfo": {"name": "quota_desk", "version": "1"}}, 1)
            self.response(1, self.deadline, RPC_ERROR)
            self.send("initialized")
            self.next_id += 1
        request_id = self.next_id
        self.next_id += 1
        self.send(method, params, request_id)
        return self.response(request_id, self.deadline, error, check_expiry)


class _Login:
    def __init__(self, session, reply):
        self.session = session
        self.url = reply.get("verificationUrl")
        self.code = reply.get("userCode")
        self.login_id = reply.get("loginId")
        if (reply.get("type") != "chatgptDeviceCode" or self.url != DEVICE_URL
                or not isinstance(self.code, str) or not re.fullmatch(r"[A-Z0-9]{3,8}(?:-[A-Z0-9]{3,8})?", self.code)
                or not isinstance(self.login_id, str) or not 1 <= len(self.login_id) <= 128):
            raise ProviderError(LOGIN_ERROR)
        self.deadline = time.monotonic() + LOGIN_TIMEOUT
        self.wait_lock = threading.Lock()
        self.succeeded = False

    def wait(self):
        with self.wait_lock:
            if self.succeeded:
                return True
            try:
                completed = self.session.early_completions.pop(self.login_id, None)
                while completed is None:
                    message = self.session.receive(self.deadline)
                    if message.get("method") == "account/login/completed":
                        params = message.get("params")
                        if isinstance(params, dict) and params.get("loginId") == self.login_id:
                            completed = params.get("success") is True
                if completed and not self.session.closed:
                    self.succeeded = True
                    return True
                raise ProviderError(LOGIN_ERROR)
            finally:
                self.close()

    def close(self):
        self.session.close()


def start_login(profile: Path):
    session = _Session(profile)
    try:
        reply = session.request("account/login/start", {"type": "chatgptDeviceCode"}, LOGIN_ERROR)
        return _Login(session, reply)
    except BaseException:
        session.close()
        raise


def _quota(reply):
    groups = reply.get("rateLimitsByLimitId")
    snapshot = reply.get("rateLimits")
    if groups:
        if not isinstance(groups, dict):
            raise ProviderError(QUOTA_ERROR)
        if "codex" in groups:
            snapshot = groups["codex"]
        elif not isinstance(snapshot, dict) or snapshot.get("limitId") != "codex":
            raise ProviderError(QUOTA_ERROR)
    if not isinstance(snapshot, dict) or snapshot.get("limitId") not in (None, "codex"):
        raise ProviderError(QUOTA_ERROR)
    values = {}
    for window in (snapshot.get("primary"), snapshot.get("secondary")):
        if not isinstance(window, dict):
            continue
        duration = window.get("windowDurationMins")
        if type(duration) is not int or duration not in (300, 10080):
            continue
        used = window.get("usedPercent")
        if type(used) is not int or not 0 <= used <= 100 or duration in values:
            raise ProviderError(QUOTA_ERROR)
        values[duration] = f"{100 - used}%"
    if not values:
        raise ProviderError(QUOTA_ERROR)
    return [{"label": label, "value": values.get(minutes, "--")} for label, minutes in (("5h", 300), ("7d", 10080))]


def read_limits(profile: Path, *, refresh=False):
    """Read quota, optionally requesting one official managed refresh for a device check."""
    session = _Session(profile)
    try:
        if not refresh:
            try:
                return _quota(session.request("account/rateLimits/read", None, QUOTA_ERROR, check_expiry=True))
            except _ExpiredQuotaAccess:
                pass
        # The app-server owns the refresh credential and any rotation. Some
        # versions can return cached account metadata even when refreshing fails,
        # so a successful follow-up quota read is required.
        identity = session.request("account/read", {"refreshToken": True}, QUOTA_ERROR).get("account")
        if not isinstance(identity, dict) or identity.get("type") != "chatgpt":
            raise ProviderError(QUOTA_ERROR)
        return _quota(session.request("account/rateLimits/read", None, QUOTA_ERROR))
    finally:
        session.close()
