from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from unittest.mock import patch

import agy_cli
from providers import ProviderError


URL = ('https://accounts.google.com/o/oauth2/v2/auth?response_type=code'
       '&client_id=123-ab.apps.googleusercontent.com&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback')
CALLBACK = 'https://antigravity.google/oauth-callback?code=4%2Fvalid-ONCE'
FIXTURE = r'''
import json, os, pathlib, sys, termios, time
home = pathlib.Path(os.environ['HOME'])
mode = (home / 'mode').read_text()
assert os.getcwd() == str(home / 'workspace')
assert 'QUOTA_TEST_SECRET' not in os.environ and 'GOOGLE_API_KEY' not in os.environ
assert os.environ['GODEBUG'] == 'asyncpreemptoff=1'
assert os.environ['AGY_CLI_FORCE_FILE_TOKEN_STORAGE'] == '1'
assert all(pathlib.Path(v).parent == home for k, v in os.environ.items() if k.startswith('XDG_'))
assert os.umask(0o077) == 0o077
if sys.argv[1:] == ['-p', '/usage', '--output-format', 'json']:
    assert not os.isatty(0) and sys.stdin.read() == ''
    if mode in ('usage', 'link-then-usage'):
        if mode == 'link-then-usage' and not (home / 'fixture-signed-in').is_file():
            sys.exit(1)
        data = {'groups': [{'buckets': [{'id':'gemini-5h','window':'5h','remaining_fraction':0.75}]}]}
        print(json.dumps({'status':'SUCCESS','command':{'name':'usage','data':data}}))
    elif mode == 'oversize':
        sys.stdout.write('x' * 300000)
    elif mode in ('timeout', 'close-output'):
        if mode == 'close-output':
            os.close(1)
        (home / 'guest-pid').write_text(str(os.getpid()))
        time.sleep(60)
    else:
        print('SENSITIVE-TEST-RAW', file=sys.stderr)
        print('SENSITIVE-TEST-RAW')
        sys.exit(9 if mode == 'failure' else 0)
    sys.exit(0)
assert sys.argv[1:] == ['acp','--login','--disable-telemetry','--log-file','/dev/null']
assert os.isatty(0) and os.tcgetpgrp(0) == os.getpgrp() == os.getpid()
assert not termios.tcgetattr(0)[3] & termios.ECHO
if mode == 'timeout':
    time.sleep(60)
if mode == 'early-eof':
    sys.exit(0)
if mode == 'child':
    if not os.fork():
        os.close(0)
        time.sleep(0.8)
        (home / 'orphan').touch()
        os._exit(0)
if mode == 'pre-submit-diagnostic':
    os.write(2, b'Invalid authorization code. Please copy the code again and retry.\nfailed to store credentials\n')
url = (home / 'url').read_text()
os.write(1, b'\x1b[32m' + url[:65].encode())
time.sleep(0.03)
os.write(1, url[65:].encode() + b'\x1b[0m\r\n')
assert sys.stdin.readline().rstrip('\r\n') == '4/valid-ONCE'
if mode == 'finish-timeout':
    time.sleep(60)
if mode == 'split-rejection':
    os.write(2, b'Invalid authorization co')
    time.sleep(0.05)
    os.write(2, b'de. Please copy the code again and retry.\nSENSITIVE-TEST-RAW\n')
    time.sleep(60)
if mode == 'storage-failure':
    os.write(2, b'failed to store credentials: SENSITIVE-TEST-RAW\n')
    sys.exit(2)
if mode in ('generic-exchange', 'handshake-timeout', 'login-failure'):
    if mode == 'generic-exchange':
        os.write(2, b'token exchange failed: upstream connection interrupted\n')
    if mode == 'handshake-timeout':
        os.write(2, b'token exchange failed: Post "https://oauth2.googleapis.com/token": net/http: TLS hand')
        time.sleep(0.05)
        os.write(2, b'shake timeout\n')
    print('SENSITIVE-TEST-RAW')
    sys.exit(3)
if mode == 'closed-terminal-late-exit':
    for fd in (0, 1, 2):
        os.close(fd)
    time.sleep(1.3)
    os._exit(0)
if mode == 'link-then-usage':
    (home / 'fixture-signed-in').touch()
'''


class AgYTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name).resolve()
        self.profile = root / 'profile'
        self.profile.mkdir(mode=0o700)
        self.runner = root / 'fake-agy'
        self.runner.write_text('#!' + sys.executable + '\n' + textwrap.dedent(FIXTURE))
        self.runner.chmod(0o700)
        for target, value in (('RUNNER', self.runner), ('STARTUP_TIMEOUT', 5), ('CODE_TIMEOUT', 5),
                              ('FINISH_TIMEOUT', 5), ('USAGE_TIMEOUT', 5)):
            ctx = patch.object(agy_cli, target, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.trust = patch.object(agy_cli, 'available', return_value=True)
        self.trust.start()
        self.addCleanup(self.trust.stop)
        env = patch.dict(os.environ, {'QUOTA_TEST_SECRET': 'fixture', 'GOOGLE_API_KEY': 'fixture'})
        env.start()
        self.addCleanup(env.stop)
        (self.profile / 'url').write_text(URL)

    def mode(self, value):
        (self.profile / 'mode').write_text(value)

    def login(self, mode='login'):
        self.mode(mode)
        flow = agy_cli.start_login(self.profile)
        self.addCleanup(flow.close)
        return flow

    def test_login_with_foreground_controlling_terminal_and_one_submission(self):
        flow = self.login()
        self.assertEqual(flow.wait_url(), URL)
        self.assertEqual(flow.url, URL)
        for invalid in ('x', 'abc\nextra', '\x03', 'ü', '9' * 1025):
            with self.assertRaisesRegex(ProviderError, agy_cli.CODE_ERROR):
                flow.submit(invalid)
        flow.submit('4/valid-ONCE')
        with self.assertRaises(ProviderError):
            flow.submit('4/valid-ONCE')
        self.assertIsNone(flow.wait())
        self.assertIsNone(flow.url)

    def test_normalize_code_accepts_only_plain_codes_or_bound_google_callbacks(self):
        challenge = URL + '&state=fixture-state'
        for value in ('4/valid-ONCE', '  4/valid-ONCE\r\n', CALLBACK + '&state=fixture-state'):
            self.assertEqual(agy_cli.normalize_code(value, challenge), '4/valid-ONCE')
        self.assertEqual(agy_cli.normalize_code(CALLBACK, URL), '4/valid-ONCE')
        for value, source in ((CALLBACK, None), (CALLBACK, challenge), (CALLBACK + '&state=wrong', challenge),
                              (CALLBACK + '&state=fixture-state&state=fixture-state', challenge),
                              (CALLBACK + '&state=unsolicited', URL), (CALLBACK + '&code=second', URL),
                              (CALLBACK + '&error=access_denied', URL),
                              (CALLBACK.replace('antigravity.google', 'antigravity.google.invalid'), URL),
                              (CALLBACK.replace('antigravity.google/', 'antigravity.google@wrong.invalid/'), URL),
                              (CALLBACK, URL.replace('oauth-callback', 'other')),
                              ('ya29.fixture-no-access-token', URL), ('1//fixture-no-refresh-token', URL)):
            with self.subTest(value=value):
                self.assertIsNone(agy_cli.normalize_code(value, source))

    def test_wrong_callback_keeps_challenge_and_corrected_input_is_not_echoed(self):
        challenge = URL + '&state=fixture-state'
        (self.profile / 'url').write_text(challenge)
        flow = self.login()
        self.assertEqual(flow.wait_url(), challenge)
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            with self.assertRaises(ProviderError) as invalid:
                flow.submit(CALLBACK + '&state=private-wrong-state')
            self.assertEqual(str(invalid.exception), agy_cli.CODE_ERROR)
            self.assertEqual(flow.url, challenge)
            flow.submit(CALLBACK + '&state=fixture-state')
            flow.wait()
        self.assertEqual(output.getvalue(), '')

    def test_rejects_lookalike_malformed_and_incomplete_urls(self):
        for invalid in (URL.replace('accounts.google.com', 'accounts.google.com.invalid'),
                        URL.replace('accounts.google.com', 'bad@accounts.google.com'),
                        URL.replace('accounts.google.com', 'accounts.google.com:8443'),
                        URL.replace('/v2/auth?', '/v2/other?'), URL.replace('https:', 'http:'),
                        URL.replace('response_type=code', 'response_type=token'),
                        URL + '#fragment', URL + '&client_id=duplicate',
                        URL.replace('googleusercontent.com', 'invalid.example')):
            self.assertIsNone(agy_cli._google_url(invalid.encode() + b'\n'))
        self.assertIsNone(agy_cli._google_url(URL.encode()))

    def test_usage_can_reopen_the_private_profile_from_login(self):
        self.mode('link-then-usage')
        with self.assertRaisesRegex(ProviderError, agy_cli.USAGE_COMMAND_ERROR):
            agy_cli.read_limits(self.profile)
        flow = self.login('link-then-usage')
        flow.wait_url()
        flow.submit('4/valid-ONCE')
        flow.wait()
        self.assertEqual(agy_cli.read_limits(self.profile)[0]['value'], '75%')
        self.assertEqual((self.profile / 'fixture-signed-in').stat().st_mode & 0o077, 0)

    def test_cancel_reaps_group_while_guest_is_starting_and_waiting(self):
        flow = self.login('timeout')
        flow.close()
        with self.assertRaises(ProviderError):
            flow.wait_url()
        flow = self.login('child')
        self.assertEqual(flow.wait_url(), URL)
        flow.close()
        with self.assertRaises(ProviderError):
            flow.wait()
        time.sleep(1)
        self.assertFalse((self.profile / 'orphan').exists())

    def test_each_login_phase_expires_independently(self):
        with patch.object(agy_cli, 'STARTUP_TIMEOUT', 0.2):
            with self.assertRaisesRegex(ProviderError, agy_cli.TIMEOUT_ERROR):
                self.login('timeout').wait_url()
        with patch.object(agy_cli, 'CODE_TIMEOUT', 0.2):
            flow = self.login()
            self.assertEqual(flow.wait_url(), URL)
            with self.assertRaisesRegex(ProviderError, agy_cli.TIMEOUT_ERROR):
                flow.wait()
        with patch.object(agy_cli, 'FINISH_TIMEOUT', 0.2):
            flow = self.login('finish-timeout')
            flow.wait_url()
            flow.submit('4/valid-ONCE')
            with self.assertRaisesRegex(ProviderError, agy_cli.TIMEOUT_ERROR):
                flow.wait()

    def test_login_errors_hide_transcript_and_early_success_is_rejected(self):
        with self.assertRaisesRegex(ProviderError, '^' + agy_cli.LOGIN_ERROR + '$'):
            self.login('early-eof').wait_url()
        for mode, error in (('login-failure', agy_cli.LOGIN_COMMAND_ERROR),
                            ('generic-exchange', agy_cli.LOGIN_EXCHANGE_UNCONFIRMED),
                            ('handshake-timeout', agy_cli.LOGIN_TLS_TIMEOUT),
                            ('storage-failure', agy_cli.LOGIN_STORAGE_ERROR),
                            ('split-rejection', agy_cli.LOGIN_EXCHANGE_ERROR)):
            with self.subTest(mode=mode):
                flow = self.login(mode)
                flow.wait_url()
                started = time.monotonic()
                flow.submit('4/valid-ONCE')
                with self.assertRaises(ProviderError) as failure:
                    flow.wait()
                self.assertEqual(str(failure.exception), error)
                if mode == 'split-rejection':
                    # A recognized final diagnostic must release the still-running process before the 5 s deadline.
                    self.assertLess(time.monotonic() - started, 3)
                self.assertIsNone(flow.url)

    def test_diagnostic_before_submission_does_not_taint_success(self):
        flow = self.login('pre-submit-diagnostic')
        self.assertEqual(flow.wait_url(), URL)
        flow.submit('4/valid-ONCE')
        self.assertIsNone(flow.wait())

    def test_cli_can_close_the_terminal_before_a_successful_exit(self):
        flow = self.login('closed-terminal-late-exit')
        self.assertEqual(flow.wait_url(), URL)
        flow.submit('4/valid-ONCE')
        self.assertIsNone(flow.wait())
        self.assertEqual(flow._process.returncode, 0)

    def test_usage_fixed_read_only_command_and_provider_parser(self):
        self.mode('usage')
        self.assertEqual(agy_cli.read_limits(self.profile),
                         [{'label':'5h','value':'75%'}, {'label':'7d','value':'--'}])
        for mode in ('failure', 'oversize', 'malformed'):
            with self.subTest(mode=mode):
                self.mode(mode)
                error = agy_cli.USAGE_COMMAND_ERROR if mode == 'failure' else agy_cli.USAGE_ERROR
                with self.assertRaisesRegex(ProviderError, '^' + error + '$'):
                    agy_cli.read_limits(self.profile)
        self.mode('timeout')
        with patch.object(agy_cli, 'USAGE_TIMEOUT', 0.2):
            with self.assertRaisesRegex(ProviderError, agy_cli.TIMEOUT_ERROR):
                agy_cli.read_limits(self.profile)

    def test_google_roots_follow_system_trust_and_only_change_the_guest(self):
        system = self.profile.parent / 'certs'
        system.mkdir()
        first, second, extra = (b'-----BEGIN CERTIFICATE-----\n' + text + b'\n-----END CERTIFICATE-----\n'
                                for text in (b'AQID', b'BAUG', b'BwgJ'))
        (system / 'GTS_Root_R1.pem').write_bytes(first)
        (system / 'GTS_Root_R4.pem').write_bytes(second)
        active = system / 'ca-certificates.crt'
        active.write_bytes(second + first + extra)

        with patch.object(agy_cli, 'CA_DIR', system), patch.dict(os.environ, SSL_CERT_FILE='parent', SSL_CERT_DIR='parent'):
            env, _ = agy_cli._environment(self.profile)
            target, empty = Path(env['SSL_CERT_FILE']), Path(env['SSL_CERT_DIR'])
            self.assertEqual(target.parent, self.profile / '.runtime')
            self.assertEqual(target.read_bytes(), first + second)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(empty.iterdir()), [])
            self.assertEqual(empty.stat().st_mode & 0o777, 0o700)
            with patch.object(agy_cli.receive, 'atomic_write', side_effect=AssertionError('identical bundle rewritten')):
                self.assertEqual(agy_cli._environment(self.profile)[0], env)
            self.assertEqual((os.environ['SSL_CERT_FILE'], os.environ['SSL_CERT_DIR']), ('parent', 'parent'))

            active.write_bytes(second + extra)
            self.assertEqual(agy_cli._environment(self.profile)[0], env)
            self.assertEqual(target.read_bytes(), second)
            (empty / 'unexpected.pem').write_bytes(extra)
            fallback, _ = agy_cli._environment(self.profile)
            self.assertFalse({'SSL_CERT_DIR', 'SSL_CERT_FILE'} & fallback.keys())
            self.assertFalse(target.exists())
            (empty / 'unexpected.pem').unlink()
            self.assertEqual(agy_cli._environment(self.profile)[0], env)

            active.write_bytes(extra)
            fallback, _ = agy_cli._environment(self.profile)
            self.assertFalse({'SSL_CERT_DIR', 'SSL_CERT_FILE'} & fallback.keys())
            self.assertFalse(target.exists())

    def test_rejects_shared_profiles_and_symlinked_private_directories(self):
        self.profile.chmod(0o755)
        with self.assertRaises(ProviderError):
            agy_cli.start_login(self.profile)
        self.profile.chmod(0o700)
        (self.profile / '.config').symlink_to(self.profile)
        with self.assertRaises(ProviderError):
            agy_cli.read_limits(self.profile)

    def test_usage_cancellation_reaps_emulator_with_open_or_closed_stdout(self):
        for mode in ('timeout', 'close-output'):
            self.mode(mode)
            cancel = threading.Event()
            errors = []
            def read():
                try:
                    agy_cli.read_limits(self.profile, cancel=cancel)
                except ProviderError as exc:
                    errors.append(str(exc))
            pidfile = self.profile / 'guest-pid'
            worker = threading.Thread(target=read)
            worker.start()
            try:
                deadline = time.monotonic() + 5
                while not pidfile.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
            finally:
                cancel.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors, [agy_cli.USAGE_ERROR])
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pidfile.read_text()), 0)
            pidfile.unlink()
        with patch.object(agy_cli.subprocess, 'Popen') as spawn:
            with self.assertRaises(ProviderError):
                agy_cli.read_limits(self.profile, cancel=cancel)
            spawn.assert_not_called()

    def test_launcher_must_be_root_owned_and_outside_writable_directory(self):
        self.trust.stop()
        original = self.runner.lstat()
        for binary_uid, parent_mode, execution, expected in ((501, 0o755, True, False),
                    (0, 0o775, True, False), (0, 0o755, False, False), (0, 0o755, True, True)):
            def lstat(path):
                import types
                if path == self.runner:
                    return types.SimpleNamespace(st_mode=original.st_mode, st_uid=binary_uid)
                return types.SimpleNamespace(st_mode=0o040000 | parent_mode, st_uid=0)
            with patch.object(Path, 'lstat', lstat), patch('os.access', return_value=execution):
                self.assertEqual(agy_cli.available(), expected)


if __name__ == '__main__':
    unittest.main()
