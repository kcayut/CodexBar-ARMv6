"""Run the Pi's installed Antigravity CLI for its own interactive login and /usage."""
import os
import errno
import hmac
import fcntl
from pathlib import Path
import pty
import re
import select
import signal
import stat
import struct
import subprocess
import sys
import termios
import threading
import time
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import providers, receive
else:
    import providers
    import receive


RUNNER = Path('/usr/local/lib/quota-desk-agy/run-agy')
CA_DIR = Path('/etc/ssl/certs')
_PEM = re.compile(rb'-----BEGIN CERTIFICATE-----\r?\n(?:[A-Za-z0-9+/=]+\r?\n)+-----END CERTIFICATE-----')
STARTUP_TIMEOUT = 10 * 60
CODE_TIMEOUT = 10 * 60
FINISH_TIMEOUT = 5 * 60
USAGE_TIMEOUT = 10 * 60
MAX_URL = 8192
START_ERROR = '無法啟動官方 Antigravity CLI'
LOGIN_ERROR = '未能完成 Google 授權'
LOGIN_EXCHANGE_ERROR = 'Google 未接受這次授權碼'
LOGIN_EXCHANGE_UNCONFIRMED = '官方 Antigravity CLI 未完成授權碼交換'
LOGIN_TLS_TIMEOUT = '與 Google 權杖端點的 TLS 握手逾時'
LOGIN_STORAGE_ERROR = '官方 Antigravity CLI 無法儲存登入'
LOGIN_COMMAND_ERROR = '官方 Antigravity CLI 未確認登入即結束'
CODE_ERROR = '請輸入 Google 提供的一次性授權碼'
TIMEOUT_ERROR = '官方 Antigravity CLI 回應逾時'
USAGE_ERROR = '無法取得有效的 Antigravity 訂閱用量'
USAGE_COMMAND_ERROR = '官方 Antigravity CLI 的配額查詢未成功結束'

# Popen creates the new session first. This small, isolated interpreter gives
# the child a controlling terminal without using preexec_fn in the web server.
_CLAIM_TTY = '''
import fcntl, os, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
os.execv(sys.argv[1], sys.argv[1:])
'''
_LINK = re.compile(rb'''https://[^\x00-\x20\x7f-\xff<>"']+(?=[\x00-\x20<>"'])''')
_CODE = re.compile(r'[A-Za-z0-9._~/=-]{4,1024}', re.ASCII)


def available():
    """Only the system-installed launcher may run, independently of the caller's PATH."""
    try:
        binary = RUNNER.lstat()
        parent = RUNNER.parent.lstat()
        return (stat.S_ISREG(binary.st_mode) and stat.S_ISDIR(parent.st_mode)
                and binary.st_uid == parent.st_uid == 0
                and not (binary.st_mode | parent.st_mode) & 0o022
                and os.access(RUNNER, os.X_OK))
    except OSError:
        return False


def _private_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    item = path.lstat()
    if (not stat.S_ISDIR(item.st_mode) or item.st_uid != os.geteuid()
            or item.st_mode & 0o077):
        raise providers.ProviderError(START_ERROR)
    return str(path)


def _google_roots(runtime):
    # Parsing the full Debian trust store under emulation can exhaust Go's TLS handshake deadline on the Zero.
    target = runtime / 'gts-roots.pem'
    empty = runtime / 'empty-certs'
    try:
        trusted = set(_PEM.findall((CA_DIR / 'ca-certificates.crt').read_bytes()))
        roots = []
        for index in range(1, 5):
            try:
                root = (CA_DIR / f'GTS_Root_R{index}.pem').read_bytes().strip()
            except FileNotFoundError:
                continue
            if root in trusted:
                roots.append(root)
        if roots:
            _private_dir(empty)
            if not any(empty.iterdir()):
                data = b'\n'.join(roots) + b'\n'
                try:
                    info = target.lstat()
                except FileNotFoundError:
                    info = None
                if (not info or info.st_mode != (stat.S_IFREG | 0o600) or info.st_size != len(data)
                        or target.read_bytes() != data):
                    receive.atomic_write(target, data)
                return {'SSL_CERT_FILE': str(target), 'SSL_CERT_DIR': str(empty)}
    except (OSError, providers.ProviderError):
        pass
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    return {}


def _environment(profile):
    profile = Path(profile)
    if not available() or not profile.is_absolute() or profile.resolve() in (Path('/'), Path.home().resolve()):
        raise providers.ProviderError(START_ERROR)
    # The system service has no desktop keyring. Both CLI invocations must use the same private file store.
    env = {'HOME': _private_dir(profile), 'PATH': '/usr/bin:/bin', 'TERM': 'xterm-256color',
           'LANG': 'C.UTF-8', 'GODEBUG': 'asyncpreemptoff=1', 'GOMAXPROCS': '1',
           'AGY_CLI_FORCE_FILE_TOKEN_STORAGE': '1'}
    for key, name in (('XDG_CONFIG_HOME', '.config'), ('XDG_DATA_HOME', '.local-share'),
                      ('XDG_STATE_HOME', '.state'), ('XDG_CACHE_HOME', '.cache'),
                      ('XDG_RUNTIME_DIR', '.runtime'), ('TMPDIR', '.tmp')):
        env[key] = _private_dir(profile / name)
    env.update(_google_roots(Path(env['XDG_RUNTIME_DIR'])))
    return env, _private_dir(profile / 'workspace')


def _google_url(raw):
    for match in _LINK.finditer(raw):
        try:
            url = match[0].decode('ascii')
            if len(url) > MAX_URL or '\\' in url:
                continue
            parts = urlsplit(url)
            if (parts.netloc != 'accounts.google.com' or parts.fragment or
                    parts.path not in ('/o/oauth2/v2/auth', '/o/oauth2/auth')):
                continue
            fields = parse_qs(parts.query, max_num_fields=40, keep_blank_values=True)
            client = fields.get('client_id', [])
            if (fields.get('response_type') == ['code'] and len(client) == 1
                    and re.fullmatch(r'[a-zA-Z0-9-]+\.apps\.googleusercontent\.com', client[0])):
                return url
        except (ValueError, UnicodeError):
            continue
    return None


def valid_google_url(url):
    """Use the same URL allowlist at the terminal and web boundaries."""
    return (isinstance(url, str) and len(url) <= MAX_URL and url.isascii()
            and _google_url(url.encode('ascii') + b'\n') == url)


def valid_code(code):
    return (isinstance(code, str) and bool(_CODE.fullmatch(code))
            and not code.startswith(('ya29.', '1//'))
            and not (code.startswith('eyJ') and code.count('.') == 2))


def normalize_code(value, authorization_url=None):
    """Read pasted Google output without following a URL or sending it to another host."""
    if not isinstance(value, str) or len(value) > 4096:
        return None
    value = value.strip(' \t\r\n')
    if valid_code(value):
        return value
    if (not value.isascii() or not value.startswith('https://') or not valid_google_url(authorization_url)
            or any(not 33 <= ord(c) <= 126 or c == '\\' for c in value)):
        return None
    try:
        callback = urlsplit(value)
        target = 'https://' + callback.netloc + callback.path
        auth = parse_qs(urlsplit(authorization_url).query, max_num_fields=40, keep_blank_values=True)
        if (target != 'https://antigravity.google/oauth-callback' or auth.get('redirect_uri') != [target]
                or callback.fragment):
            return None
        query = parse_qs(callback.query, max_num_fields=25, keep_blank_values=True)
        codes = query.get('code', [])
        if len(codes) != 1 or not valid_code(codes[0]) or 'error' in query:
            return None
        if 'state' in query or 'state' in auth:
            states, expected = query.get('state', []), auth.get('state', [])
            if (len(states) != 1 or len(expected) != 1 or not states[0] or not states[0].isascii()
                    or not expected[0].isascii() or not hmac.compare_digest(states[0], expected[0])):
                return None
        return codes[0]
    except (ValueError, UnicodeError):
        return None


def _stop(process):
    # The launcher and any emulator/CLI children belong to this one session.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait(timeout=3)


def _login_issue(output):
    if (b'invalid authorization code. please copy the code again and retry.' in output
            or re.search(rb'(?:oauth2:\s*|"error"\s*:\s*)"(?:invalid_grant|access_denied)"', output)):
        return LOGIN_EXCHANGE_ERROR
    if any(message in output for message in (b'failed to store credentials', b'failed to save oauth token',
                                              b'failed to write token file')):
        return LOGIN_STORAGE_ERROR
    return None


class Login:
    def __init__(self, process, master):
        self._process = process
        self._master = master
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._done = threading.Event()
        self._url = None
        self._submitted = False
        self._closed = False
        self._error = None
        self._deadline = time.monotonic() + STARTUP_TIMEOUT
        threading.Thread(target=self._read, daemon=True, name='agy-login').start()

    @property
    def url(self):
        with self._lock:
            return None if self._closed else self._url

    def wait_url(self):
        self._ready.wait(STARTUP_TIMEOUT + 5)
        with self._lock:
            if self._closed or not self._url:
                raise providers.ProviderError(self._error or LOGIN_ERROR)
            return self._url

    def submit(self, code):
        with self._lock:
            code = normalize_code(code, self._url)
            if code is None:
                raise providers.ProviderError(CODE_ERROR)
            if self._closed or not self._url or self._submitted or time.monotonic() >= self._deadline:
                raise providers.ProviderError(LOGIN_ERROR)
            self._submitted = True
            self._deadline = time.monotonic() + FINISH_TIMEOUT
            line = code.encode('ascii') + b'\n'
            try:
                if os.write(self._master, line) != len(line):
                    raise OSError
            except OSError:
                self._closed = True
                raise providers.ProviderError(LOGIN_ERROR) from None

    def wait(self):
        self._done.wait(STARTUP_TIMEOUT + CODE_TIMEOUT + FINISH_TIMEOUT + 5)
        with self._lock:
            if not self._done.is_set() or self._error:
                raise providers.ProviderError(self._error or TIMEOUT_ERROR)

    def close(self):
        with self._lock:
            self._closed = True
        self._done.wait(5)
        if not self._done.is_set():
            raise providers.ProviderError(LOGIN_ERROR)

    def _read(self):
        error = LOGIN_ERROR
        pending = b''
        exit_error = LOGIN_COMMAND_ERROR
        closed_terminal = False
        size = 0
        try:
            while True:
                with self._lock:
                    if self._closed:
                        break
                    left = self._deadline - time.monotonic()
                    if left <= 0:
                        error = TIMEOUT_ERROR
                        break
                if closed_terminal:
                    try:
                        status = self._process.wait(timeout=min(left, 0.2))
                    except subprocess.TimeoutExpired:
                        continue
                    with self._lock:
                        if self._submitted and not self._closed:
                            error = None if status == 0 else exit_error
                    break
                readable, _, _ = select.select([self._master], [], [], min(left, 0.2))
                if not readable:
                    continue
                try:
                    chunk = os.read(self._master, 8192)
                except OSError as exc:
                    # Linux returns EIO when the final slave descriptor closes.
                    if exc.errno != errno.EIO:
                        raise
                    chunk = b''
                if not chunk:
                    closed_terminal = True
                    continue
                size += len(chunk)
                if size > providers.MAX_BODY:
                    break
                with self._lock:
                    if self._url is None and not self._closed:
                        pending = (pending + chunk)[-(2 * MAX_URL + 2):]
                        found = _google_url(pending)
                        if found:
                            self._url = found
                            pending = b''
                            self._deadline = time.monotonic() + CODE_TIMEOUT
                            self._ready.set()
                    elif self._submitted and not self._closed:
                        output = pending + chunk.lower()
                        issue = _login_issue(output)
                        if issue:
                            error = issue
                            break
                        if exit_error == LOGIN_COMMAND_ERROR and b'token exchange failed:' in output:
                            exit_error = LOGIN_EXCHANGE_UNCONFIRMED
                        if exit_error == LOGIN_EXCHANGE_UNCONFIRMED and b'tls handshake timeout' in output:
                            exit_error = LOGIN_TLS_TIMEOUT
                        pending = output[-256:]
        except (OSError, ValueError):
            pass
        finally:
            try:
                _stop(self._process)
            except (OSError, subprocess.TimeoutExpired):
                error = LOGIN_ERROR
            with self._lock:
                self._closed = True
                self._url = None
                self._error = error
                os.close(self._master)
                self._ready.set()
                self._done.set()


def start_login(profile):
    """Start immediately. Call wait_url(), submit(code), then wait(); close() cancels."""
    master = slave = process = None
    try:
        env, cwd = _environment(profile)
        master, slave = pty.openpty()
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~(termios.ECHO | termios.ECHONL)
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 32, 2048, 0, 0))
        process = subprocess.Popen([sys.executable, '-I', '-c', _CLAIM_TTY, str(RUNNER),
                                    'acp', '--login', '--disable-telemetry', '--log-file', '/dev/null'],
                                   stdin=slave, stdout=slave,
                                   stderr=slave, start_new_session=True, env=env, cwd=cwd, umask=0o077)
        os.set_blocking(master, False)
        handle = Login(process, master)
        master = process = None  # Ownership passed to the handle's reader.
        return handle
    except (OSError, ValueError, RuntimeError):
        raise providers.ProviderError(START_ERROR) from None
    finally:
        if process is not None:
            _stop(process)
        for fd in (slave, master):
            if fd is not None:
                os.close(fd)


def read_limits(profile, *, cancel=None):
    process = None
    try:
        if cancel is not None and cancel.is_set():
            raise providers.ProviderError(USAGE_ERROR)
        env, cwd = _environment(profile)
        process = subprocess.Popen([str(RUNNER), '-p', '/usage', '--output-format', 'json'],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   start_new_session=True, env=env, cwd=cwd, umask=0o077)
        deadline = time.monotonic() + USAGE_TIMEOUT
        data = bytearray()
        while True:
            left = deadline - time.monotonic()
            if cancel is not None and cancel.is_set():
                raise providers.ProviderError(USAGE_ERROR)
            if left <= 0:
                raise providers.ProviderError(TIMEOUT_ERROR)
            if not select.select([process.stdout], [], [], min(0.2, left) if cancel is not None else left)[0]:
                continue
            chunk = os.read(process.stdout.fileno(), min(65536, providers.MAX_BODY + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > providers.MAX_BODY:
                raise providers.ProviderError(USAGE_ERROR)
        while process.poll() is None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise providers.ProviderError(TIMEOUT_ERROR)
            if cancel is None:
                process.wait(timeout=left)
            elif cancel.wait(min(0.2, left)):
                raise providers.ProviderError(USAGE_ERROR)
        if cancel is not None and cancel.is_set():
            raise providers.ProviderError(USAGE_ERROR)
        if process.returncode:
            raise providers.ProviderError(USAGE_COMMAND_ERROR)
        return providers.agy_usage(data)
    except providers.ProviderError:
        raise
    except subprocess.TimeoutExpired:
        raise providers.ProviderError(TIMEOUT_ERROR) from None
    except (OSError, ValueError):
        raise providers.ProviderError(USAGE_ERROR) from None
    finally:
        if process is not None:
            try:
                _stop(process)
            except (OSError, subprocess.TimeoutExpired):
                raise providers.ProviderError(USAGE_ERROR) from None
            finally:
                process.stdout.close()
