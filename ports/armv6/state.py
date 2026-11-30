"""Pi 上的帳號資料與可調排程。電子紙只接收沒有憑證的摘要。"""
from contextlib import closing, contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import shutil
import re
import sqlite3
import sys
import time

import agy_service
import device_settings
import codex_rpc
import claude_local
import providers
import receive
from provider_catalog import panel_source

PANEL = {provider: panel_source(provider) for provider in providers.PROVIDERS if provider != "claude"}


class Store:
    def __init__(self, home=None):
        self.home = Path(home or os.environ.get("QUOTA_DESK_HOME") or Path.home() / ".local/share/quota-desk")
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = self.home / "accounts.sqlite3"
        os.close(os.open(self.db, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600))
        self.collect_lock = self.home / "collect.lock"
        os.close(os.open(self.collect_lock, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600))
        with self.connection() as db:
            if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    db.execute("""CREATE TABLE accounts (
                        provider TEXT PRIMARY KEY, secret TEXT, revision TEXT NOT NULL, enabled INTEGER NOT NULL,
                        last_success INTEGER, metrics TEXT NOT NULL DEFAULT '[]',
                        status TEXT NOT NULL DEFAULT 'unavailable', error TEXT NOT NULL DEFAULT '')""")
                    self._import_display(db)
                    db.execute("PRAGMA user_version=1")
            if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 1:
                    db.execute("ALTER TABLE accounts ADD COLUMN codex_profile TEXT")
                    db.execute("PRAGMA user_version=2")
            if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 2:
                    db.execute("CREATE TABLE agy_logins (generation TEXT PRIMARY KEY, role TEXT NOT NULL)")
                    db.execute("CREATE UNIQUE INDEX agy_login_role ON agy_logins(role) WHERE role <> 'revoke'")
                    db.execute("PRAGMA user_version=3")
            if db.execute("PRAGMA user_version").fetchone()[0] == 3:
                if not db.in_transaction:
                    db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 3:
                    db.execute("ALTER TABLE accounts ADD COLUMN scope TEXT")
                    db.execute("PRAGMA user_version=4")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.db, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA secure_delete=ON")
            yield db

    def _import_display(self, db):
        try:
            with (self.home / "summary.json").open("rb") as stream:
                rows = receive.decode(stream.read(receive.LIMIT + 1))["services"]
        except (FileNotFoundError, ValueError, RecursionError):
            return
        for provider, (ident, source) in PANEL.items():
            row = next((r for r in rows if (r["id"], r["source"]) == (ident, source)), None)
            if row and row["last_success"]:
                db.execute("""INSERT INTO accounts(provider, revision, enabled, last_success, metrics, status)
                              VALUES(?, '', 0, ?, ?, 'stale')""",
                           (provider, row["last_success"], json.dumps(row["metrics"])))

    def list_accounts(self):
        with self.connection() as db:
            return self._list_accounts(db)

    def _list_accounts(self, db):
        maximum_age = device_settings.stale_after(device_settings.load(self.home)["interval"])
        now = time.time()
        result = []
        for record in db.execute("""SELECT provider, (secret IS NOT NULL OR codex_profile IS NOT NULL OR provider IN ('claude','claude-local')) AS configured,
                                    codex_profile IS NOT NULL AS managed_login, enabled, last_success, revision,
                                    provider='antigravity' AND EXISTS(SELECT 1 FROM agy_logins WHERE role='active') AS agy_managed,
                                    metrics, status, error FROM accounts ORDER BY provider"""):
            row = dict(record)
            if row.pop("agy_managed"):
                row["managed_login"] = row["configured"] = True
            revision = row.pop("revision")
            if row["provider"] == "claude-local" and revision != claude_local.activation():
                continue
            row["metrics"] = json.loads(row["metrics"])
            row["configured"], row["enabled"] = bool(row["configured"]), bool(row["enabled"])
            if row["status"] == "ok" and not -60 <= now - row["last_success"] < maximum_age:
                row["status"] = "stale"
            result.append(row)
        local = next((r for r in result if r["provider"] == "claude-local"), None)
        manual = next((r for r in result if r["provider"] == "claude"), None)
        if manual:
            manual["source"] = "manual"
        if local:
            result.remove(local)
            if local["last_success"] or not manual:
                if manual:
                    result.remove(manual)
                result.append(dict(local, provider="claude", source="auto"))
                result.sort(key=lambda r: r["provider"])
        return result

    def credential_status(self, provider):
        if provider not in providers.PROVIDERS:
            return "Pi 尚未支援用量查詢", False
        if provider == "claude":
            if (self.home / "claude-revoke.request").exists():
                return "Pi 正在撤銷專用登入", False
            outcome = self.claude_revocation()
            if outcome == "failed":
                return "清除憑證失敗，可重試", True
            if outcome == "done":
                # A subsequent owner CLI login is outside the web service's filesystem view.
                return "上次已清除 Pi 的專用憑證檔，尚未重新確認", True
        row = next((r for r in self.list_accounts() if r["provider"] == provider), {})
        if provider == "antigravity" and not row.get("configured"):
            with self.connection() as db:
                if db.execute("SELECT 1 FROM agy_logins WHERE role='revoke' LIMIT 1").fetchone():
                    return "清除憑證失敗，可重試", True
        if provider == "claude" and row.get("source") != "auto":
            return "尚未確認 Pi 專用 Claude Code 登入狀態", True
        if provider == "claude" and row.get("error") in claude_local.PROBLEMS.values():
            return row["error"], True
        if not row.get("configured"):
            return "Pi 未儲存憑證", False
        if not row["enabled"]:
            return "憑證已儲存，查詢已停用", True
        if row.get("error") in {"憑證已失效或缺少額度查詢權限", "Google 未授權查詢個人訂閱配額", "Google 未授權這個用戶端查詢配額"}:
            return "授權被拒或已到期", True
        if row.get("status") == "ok":
            return "最近一次查詢成功", True
        if row.get("error") or row.get("status") == "stale" or provider == "claude":
            return "目前無法確認存取權", True
        return "憑證已儲存，等待首次查詢", True

    def claude_revocation(self):
        try:
            outcome = json.loads((self.home / "claude-revoke.result").read_bytes())
        except FileNotFoundError:
            return None
        if outcome["activation"] == claude_local.activation():
            return outcome["result"]
        return None

    def revoke_credentials(self, provider):
        if provider not in providers.PROVIDERS:
            raise ValueError("unknown provider")
        if provider == "claude":
            # The web service can signal the owner service but cannot see its Claude profile.
            receive.atomic_write(self.home / "claude-revoke.request", b"1")
            return
        with self.account_change(provider) as db:
            if provider == "codex":
                self.discard_codex_profile(self.active_codex_profile(db))
            db.execute("""UPDATE accounts SET secret=NULL,codex_profile=NULL,scope=NULL,revision=?,enabled=0,
                          status=CASE WHEN last_success IS NULL THEN 'unavailable' ELSE 'stale' END,error=''
                          WHERE provider=?""", (secrets.token_hex(16), provider))
        self.publish(only_if_changed=True)

    def set_claude_usage(self, five_hour, seven_day):
        values = (five_hour, seven_day)
        if values == (None, None) or any(
                value is not None and (type(value) is not int or not 0 <= value <= 100) for value in values):
            raise ValueError("請至少填寫一項 0 至 100 的整數百分比")
        metrics = [{"label": label, "value": "--" if value is None else f"{100 - value}%"}
                   for label, value in zip(("5h", "7d"), values)]
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO accounts(provider, revision, enabled, last_success, metrics, status)
                          VALUES ('claude', '', 1, ?, ?, 'ok') ON CONFLICT(provider) DO UPDATE SET
                          last_success=excluded.last_success, metrics=excluded.metrics,
                          status=CASE WHEN accounts.enabled THEN 'ok' ELSE 'stale' END""",
                       (int(time.time()), json.dumps(metrics)))
            self._publish(self._list_accounts(db), only_if_changed=True)

    @contextmanager
    def codex_lock(self):
        with os.fdopen(os.open(self.home / "codex-profile.lock", os.O_CREAT | os.O_RDWR, 0o600), "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def active_codex_profile(self, db):
        row = db.execute("SELECT codex_profile FROM accounts WHERE provider='codex'").fetchone()
        return row[0] if row else None

    def discard_codex_profile(self, name):
        if name and re.fullmatch(r"codex-[0-9a-f]{32}", name):
            try:
                shutil.rmtree(self.home / name)
            except FileNotFoundError:
                pass

    def clean_abandoned_logins(self):
        # Called after the web server has bound its port, before accepting requests.
        with self.codex_lock(), self.connection() as db:
            active = self.active_codex_profile(db)
            for path in self.home.glob("codex-*"):
                if path.name != active:
                    self.discard_codex_profile(path.name)

    @contextmanager
    def account_change(self, provider):
        with self.codex_lock() if provider == "codex" else nullcontext():
            with self.connection() as db:
                old = self.active_codex_profile(db) if provider == "codex" else None
                if provider == "antigravity":
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE agy_logins SET role='revoke' WHERE role <> 'revoke'")
                yield db
                new = self.active_codex_profile(db) if old else None
            if old and old != new:
                self.discard_codex_profile(old)
        if provider == "antigravity":
            self._retry_agy_revoke()

    def activate_codex(self, profile, metrics):
        if profile.parent != self.home or not re.fullmatch(r"codex-[0-9a-f]{32}", profile.name):
            raise ValueError("invalid profile")
        stamp = int(time.time())
        item = dict(id="codex", source="oauth", status="ok", metrics=metrics, last_success=stamp)
        receive.decode(json.dumps(dict(version=1, updated_at=stamp, services=[item])).encode())
        with self.account_change("codex") as db:
            db.execute("""INSERT OR REPLACE INTO accounts(provider,codex_profile,revision,enabled,last_success,metrics,status)
                          VALUES('codex',?,?,1,?,?,'ok')""",
                       (profile.name, secrets.token_hex(16), stamp, json.dumps(metrics)))

    def expect_agy(self, generation):
        if not agy_service.matches(agy_service.GENERATION, generation):
            raise ValueError("invalid login generation")
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT role FROM agy_logins WHERE generation=?", (generation,)).fetchone()
            if old:
                if old[0] == "revoke":
                    raise ValueError("login was revoked")
                return
            db.execute("UPDATE agy_logins SET role='revoke' WHERE role='pending'")
            db.execute("INSERT INTO agy_logins VALUES(?,'pending')", (generation,))
        self._retry_agy_revoke()

    def cancel_agy(self, generation):
        with self.connection() as db:
            db.execute("UPDATE agy_logins SET role='revoke' WHERE generation=? AND role='pending'", (generation,))
        self._retry_agy_revoke()

    def _retry_agy_revoke(self):
        # Forget a retired generation only after the isolated worker confirms its removal.
        with self.connection() as db:
            rows = db.execute("SELECT generation FROM agy_logins WHERE role='revoke'").fetchall()
        for (generation,) in rows:
            try:
                if agy_service.call("revoke", generation=generation) != {}:
                    return
            except (OSError, ValueError):
                return
            with self.connection() as db:
                db.execute("DELETE FROM agy_logins WHERE generation=? AND role='revoke'", (generation,))

    def sync_agy(self, *, schedule=False):
        self._retry_agy_revoke()
        with self.connection() as db:
            links = dict(db.execute("SELECT role,generation FROM agy_logins WHERE role IN ('pending','active')"))
            row = db.execute("SELECT enabled,last_success FROM accounts WHERE provider='antigravity'").fetchone()
        active = links.get("active") if row and row["enabled"] else None
        if not active and not links.get("pending"):
            return False
        interval = device_settings.load(self.home)["interval"]
        now = int(time.time())
        generation, stamp, metrics, status = active, None, [], "stale"
        try:
            if schedule:
                # A new login may already be verified in the worker after a power loss.
                target = links.get("pending") or active
                snapshot = agy_service.call("tick", generation=target, interval=interval)
                if active and active != target and snapshot.get("generation") == active:
                    snapshot = agy_service.call("tick", generation=active, interval=interval)
            else:
                snapshot = agy_service.call("snapshot")
            if not snapshot.get("generation"):
                raise ValueError("no active login")
            generation = snapshot["generation"]
            status = snapshot["status"]
            if status in ("ok", "stale"):
                observed = snapshot["last_success"]
                if not receive.valid_time(observed) or observed > now + 60:
                    raise ValueError("invalid sample time")
                metrics = agy_service.checked_metrics(snapshot["metrics"])
                stamp = observed
                if now - stamp >= device_settings.stale_after(interval):
                    status = "stale"
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            status = "stale"
        if not isinstance(generation, str):
            return False
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            link = db.execute("SELECT role FROM agy_logins WHERE generation=?", (generation,)).fetchone()
            if link and link[0] == "pending" and status == "ok" and stamp:
                db.execute("UPDATE agy_logins SET role='revoke' WHERE role='active'")
                db.execute("UPDATE agy_logins SET role='active' WHERE generation=?", (generation,))
                db.execute("""INSERT OR REPLACE INTO accounts(provider,revision,enabled,last_success,metrics,status)
                              VALUES('antigravity',?,1,?,?,'ok')""", (secrets.token_hex(16), stamp, json.dumps(metrics)))
            elif link and link[0] == "active":
                current = db.execute("""SELECT enabled,last_success,metrics,status,error FROM accounts
                                        WHERE provider='antigravity'""").fetchone()
                if not current or not current["enabled"] or (stamp and current["last_success"] > stamp):
                    return False
                if stamp is None:
                    if not row or current["last_success"] != row["last_success"]:
                        return False
                    stamp, metrics = current["last_success"], json.loads(current["metrics"])
                status = "ok" if status == "ok" else "stale"
                error = "" if status == "ok" else "無法取得有效的 Antigravity 訂閱用量"
                update = (stamp, json.dumps(metrics), status, error)
                if update == tuple(current)[1:]:
                    return False
                db.execute("""UPDATE accounts SET last_success=?, metrics=?, status=?, error=?
                              WHERE provider='antigravity'""", update)
            else:
                return False
        self.publish(only_if_changed=True)
        return True

    def set_account(self, provider, secret, verified_metrics=None, *, scope=None):
        if provider not in providers.PROVIDERS or not providers.PROVIDERS[provider]["credential"]:
            raise ValueError("此服務沒有可用的憑證設定")
        if not isinstance(secret, str) or not 1 <= len(secret) <= 16384 or not all(33 <= ord(c) <= 126 for c in secret):
            raise ValueError("憑證格式不符")
        info = providers.PROVIDERS[provider]
        if provider in providers.provider_node_usage.PROVIDERS:
            secret = providers.provider_gateways.hostname(secret)
        if provider in providers.provider_gateways.PROVIDERS:
            scope = providers.provider_gateways.hostname(scope)
        elif provider == "azureopenai":
            scope = providers.provider_azure.resource_id(scope)
        elif info.get("scope_optional") and scope in (None, ""):
            scope = None
        elif info.get("scope_label"):
            pattern = r"[!-~]{1,16384}" if info.get("scope_secret") else r"[A-Za-z0-9_.-]{1,256}"
            if not isinstance(scope, str) or not re.fullmatch(pattern, scope):
                raise ValueError("請填寫有效的帳號範圍或區域")
        elif scope not in (None, ""):
            raise ValueError("此服務不接受額外帳號範圍")
        if verified_metrics is not None:
            if provider not in {"antigravity", "copilot"} or not verified_metrics:
                raise ValueError("invalid verified metrics")
            stamp = int(time.time())
            ident, source = panel_source(provider)
            item = dict(id=ident, source=source, status="ok", metrics=verified_metrics, last_success=stamp)
            receive.decode(json.dumps(dict(version=1, updated_at=stamp, services=[item])).encode())
        # A replacement might be a different account. Its first failed lookup must never show the former balance.
        with self.account_change(provider) as db:
            db.execute("""INSERT OR REPLACE INTO accounts(provider,secret,scope,revision,enabled) VALUES(?,?,?,?,1)""",
                       (provider, secret, scope, secrets.token_hex(16)))
            if verified_metrics is not None:
                db.execute("UPDATE accounts SET metrics=?,status='ok',last_success=? WHERE provider=?",
                           (json.dumps(verified_metrics), stamp, provider))
        if verified_metrics is not None:
            self.publish(only_if_changed=True)

    def set_enabled(self, provider, enabled):
        if type(enabled) is not bool:
            raise ValueError("狀態格式不符")
        with self.connection() as db:
            self._guard_local_claude(db, provider)
            changed = db.execute("""UPDATE accounts SET enabled=:enabled, revision=:revision, error='',
                                    status=CASE WHEN last_success IS NULL THEN 'unavailable'
                                                WHEN provider='claude' AND :enabled THEN 'ok' ELSE 'stale' END
                                    WHERE provider=:provider AND (secret IS NOT NULL OR codex_profile IS NOT NULL OR provider='claude'
                                    OR (provider='antigravity' AND EXISTS(SELECT 1 FROM agy_logins WHERE role='active')))""",
                                 {"enabled": enabled, "revision": secrets.token_hex(16), "provider": provider})
            if not changed.rowcount:
                raise ValueError("服務尚未設定")
            if provider == "antigravity" and not enabled:
                db.execute("UPDATE agy_logins SET role='revoke' WHERE role='pending'")
            if provider in ("claude", "antigravity"):
                self._publish(self._list_accounts(db), only_if_changed=True)
        if provider == "antigravity" and not enabled:
            self._retry_agy_revoke()

    def remove_account(self, provider):
        with self.account_change(provider) as db:
            self._guard_local_claude(db, provider)
            db.execute("DELETE FROM accounts WHERE provider=?", (provider,))
            if provider in ("claude", "antigravity"):
                self._publish(self._list_accounts(db), only_if_changed=True)

    def _guard_local_claude(self, db, provider):
        if provider == "claude-local":
            raise ValueError("此來源由樹莓派本機管理")
        if provider == "claude":
            db.execute("BEGIN IMMEDIATE")
            if any(row.get("source") == "auto" for row in self._list_accounts(db)):
                raise ValueError("此來源由樹莓派本機管理")

    def _due(self, clock_file, boot, activation=None):
        interval = device_settings.load(self.home)["interval"] * 60
        try:
            clock = json.loads(clock_file.read_bytes())
            if activation and (not isinstance(clock, dict) or clock.get("activation") != activation):
                return True
            if boot and clock["boot"] == boot:
                elapsed = time.monotonic() - clock["monotonic"]
            elif not boot and clock["boot"] is None:
                elapsed = time.time() - clock["wall"]
            else:
                return True
        except (FileNotFoundError, ValueError, TypeError, KeyError):
            return True
        if 0 <= elapsed < interval:
            remaining = interval - elapsed
            if remaining > 5:
                return False
            # A slightly early minute tick can wait its last few seconds instead of losing a whole minute.
            time.sleep(remaining)
        return True

    def _mark_attempt(self, clock_file, boot, activation=None):
        clock = {"boot": boot, "monotonic": time.monotonic(), "wall": time.time()}
        if activation:
            clock["activation"] = activation
        receive.atomic_write(clock_file, json.dumps(clock).encode())

    def collect(self, scheduled=False):
        with self.collect_lock.open("rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            clock_file = self.home / "last-attempt.json"
            boot = receive.boot_id()
            accounts = []
            if not scheduled or self._due(clock_file, boot):
                with self.connection() as db:
                    accounts = db.execute("""SELECT provider, revision, codex_profile IS NOT NULL FROM accounts
                                             WHERE enabled=1 AND (secret IS NOT NULL OR codex_profile IS NOT NULL)""").fetchall()
            if accounts:
                self._mark_attempt(clock_file, boot)
                self._query(accounts)
            self.publish(only_if_changed=not accounts)
        # Even an unresponsive local worker cannot delay publishing other providers or hold their lock.
        agy_changed = self.sync_agy(schedule=True)
        return bool(accounts) or agy_changed

    def collect_claude(self):
        activation = claude_local.activation()
        request = self.home / "claude-revoke.request"
        if not activation and not request.exists():
            return False
        fd = os.open(self.home / "claude-local.lock", os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "rb") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            if request.exists():
                try:
                    claude_local.clear_credentials()
                    result = "done"
                except OSError:
                    result = "failed"
                with self.connection() as db:
                    db.execute("DELETE FROM accounts WHERE provider='claude-local'")
                receipt = {"result": result, "activation": activation}
                receive.atomic_write(self.home / "claude-revoke.result", json.dumps(receipt).encode())
                request.unlink()
                self.publish(only_if_changed=True)
                return True
            if self.claude_revocation():
                return False
            boot = receive.boot_id()
            clock = self.home / "claude-local-attempt.json"
            if not self._due(clock, boot, activation):
                return False
            self._mark_attempt(clock, boot, activation)
            error = "用量暫時無法取得"
            try:
                metrics = claude_local.read_limits()
            except claude_local.Unavailable as exc:
                metrics, error = None, exc.public_message
            except Exception:
                # A terminal or runtime error can contain private text. Retain only the fixed failure state.
                metrics = None
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if request.exists() or claude_local.activation() != activation:
                    return False
                if metrics:
                    db.execute("""INSERT INTO accounts(provider,revision,enabled,last_success,metrics,status)
                                  VALUES('claude-local',?,1,?,?,'ok') ON CONFLICT(provider) DO UPDATE SET
                                  revision=excluded.revision,last_success=excluded.last_success,metrics=excluded.metrics,
                                  status='ok',error=''""", (activation, int(time.time()), json.dumps(metrics)))
                else:
                    # Re-enabling may select a new account. Its first failure cannot inherit the old account's reading.
                    db.execute("DELETE FROM accounts WHERE provider='claude-local' AND revision<>?", (activation,))
                    db.execute("""INSERT INTO accounts(provider,revision,enabled,error)
                                  VALUES('claude-local',?,1,?) ON CONFLICT(provider) DO UPDATE SET
                                  error=excluded.error,status=CASE WHEN last_success IS NULL THEN 'unavailable' ELSE 'stale' END""",
                               (activation, error))
                self._publish(self._list_accounts(db), only_if_changed=True)
            return True

    def _query(self, accounts):
        for provider, revision, managed in accounts:
            try:
                with self.codex_lock() if managed else nullcontext():
                    # Earlier providers may be slow. Recheck this account just before starting its request.
                    with self.connection() as db:
                        current = db.execute("""SELECT secret,codex_profile,scope FROM accounts
                                               WHERE provider=? AND enabled=1 AND revision=?""",
                                             (provider, revision)).fetchone()
                    if current is None:
                        continue
                    secret, profile, scope = current
                    if profile:
                        if provider != "codex" or not re.fullmatch(r"codex-[0-9a-f]{32}", profile):
                            raise ValueError("invalid profile")
                        metrics = codex_rpc.read_limits(self.home / profile)
                    else:
                        metrics = providers.fetch(provider, secret, scope) if scope else providers.fetch(provider, secret)
                if not metrics:
                    raise ValueError("empty")
                stamp = int(time.time())
                if provider in PANEL:
                    ident, source = PANEL[provider]
                    item = dict(id=ident, source=source, status="ok", metrics=metrics, last_success=stamp)
                    receive.decode(json.dumps(dict(version=1, updated_at=stamp, services=[item])).encode())
                with self.connection() as db:
                    db.execute("""UPDATE accounts SET last_success=?, metrics=?, status='ok', error=''
                                  WHERE provider=? AND revision=? AND enabled=1""",
                               (stamp, json.dumps(metrics), provider, revision))
            except (providers.ProviderError, OSError, ValueError, TypeError, ArithmeticError) as exc:
                message = str(exc) if isinstance(exc, providers.ProviderError) else "用量暫時無法取得"
                with self.connection() as db:
                    db.execute("""UPDATE accounts SET error=?,
                                status=CASE WHEN last_success IS NULL THEN 'unavailable' ELSE 'stale' END
                                WHERE provider=? AND revision=? AND enabled=1""", (message, provider, revision))

    def publish(self, only_if_changed=False):
        # Serialize both reading the database and publishing its snapshot against other local writers.
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._publish(self._list_accounts(db), only_if_changed)

    def _publish(self, records, only_if_changed):
        accounts = {row["provider"]: row for row in records}
        now = int(time.time())
        rows = []
        for provider, (ident, source) in PANEL.items():
            row = accounts.get(provider, {})
            if provider not in device_settings.DEFAULT_PANEL_ROWS and not row:
                continue
            rows.append(dict(id=ident, source=source, last_success=row.get("last_success"),
                             metrics=row.get("metrics", []), status=row.get("status", "unavailable")))
        claude = accounts.get("claude")
        if claude and claude["enabled"] and (claude["last_success"] or claude["source"] == "auto"):
            rows.append(dict(id="claude", source=claude["source"], last_success=claude["last_success"],
                             metrics=claude["metrics"], status=claude["status"]))
        path = self.home / "summary.json"
        if only_if_changed:
            try:
                with path.open("rb") as stream:
                    if receive.decode(stream.read(receive.LIMIT + 1))["services"] == rows:
                        return
            except FileNotFoundError:
                if not any(row["last_success"] or row["id"] == "claude" for row in rows):
                    return
            except (ValueError, RecursionError):
                pass
        raw = json.dumps(dict(version=1, updated_at=now, services=rows), separators=(",", ":")).encode()
        receive.save(raw, path, receive.boot_id(), time.monotonic(), local_update=True)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if sys.argv[1:] == ["collect"]:
        Store().collect(scheduled=os.environ.get("TRIGGER_UNIT") == "quota-desk-collect.timer")
    elif sys.argv[1:] == ["collect-claude"]:
        Store().collect_claude()
    else:
        sys.exit("用法：state.py collect 或 collect-claude")
