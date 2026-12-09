import json
import sqlite3
import threading
import weakref
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


def utc_now():
    return datetime.now(timezone.utc).isoformat()


TABLES = {
    "terminal_sessions",
    "symbol_mappings",
    "market_ticks",
    "market_bars",
    "feature_snapshots",
    "signals",
    "account_signal_decisions",
    "orders",
    "deals",
    "positions",
    "risk_snapshots",
    "compounding_snapshots",
    "system_events",
    "risk_locks",
    "close_requests",
    "broker_responses",
    "lot_calculations",
    "replays",
}


class DatabaseWriteBusy(RuntimeError):
    pass


class Database:
    def __init__(self, path: Path):
        self.path = path.absolute()
        self.read_uri = self.path.as_uri() + '?mode=ro'
        self.lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.migrate()
        keeper = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        keeper.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        self._close_keeper = weakref.finalize(self, keeper.close)

    def close(self):
        self._close_keeper()

    @contextmanager
    def connection(self, *, timeout=None):
        if not self.lock.acquire(timeout=-1 if timeout is None else timeout):
            raise DatabaseWriteBusy
        try:
            with self._write_connection(timeout) as conn:
                yield conn
        finally:
            self.lock.release()

    @contextmanager
    def cache_connection(self):
        # A replaceable cache write must yield to operations waiting for the
        # host's mutex or another process's SQLite writer reservation.
        if not self.lock.acquire(blocking=False):
            raise DatabaseWriteBusy
        try:
            with self._write_connection(0, cache=True) as conn:
                yield conn
        finally:
            self.lock.release()

    @contextmanager
    def _write_connection(self, timeout, *, cache=False):
        conn = sqlite3.connect(self.path, timeout=10 if timeout is None else timeout)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if cache:
                conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
            conn.commit()
        except Exception as error:
            conn.rollback()
            if (timeout is not None and isinstance(error, sqlite3.OperationalError)
                    and getattr(error, "sqlite_errorcode", 0) & 0xff in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)):
                raise DatabaseWriteBusy from error
            raise
        finally:
            conn.close()

    def migrate(self):
        if self.path.is_file():
            try:
                with self.read_connection() as c:
                    version = c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
                if version == 9:
                    return
                if version == 8:
                    self.migrate_binance_v2()
                    return
            except sqlite3.OperationalError:
                pass
        with self.connection() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript("""
                CREATE TABLE IF NOT EXISTS schema_migrations(version INTEGER PRIMARY KEY, applied TEXT);
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS brokers(id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
                CREATE TABLE IF NOT EXISTS credential_refs(id TEXT PRIMARY KEY, provider TEXT NOT NULL, created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS accounts(
                    id TEXT PRIMARY KEY, broker_id TEXT NOT NULL REFERENCES brokers(id),
                    nickname TEXT NOT NULL, login INTEGER NOT NULL, server TEXT NOT NULL,
                    mode TEXT NOT NULL CHECK(mode IN ('DEMO','LIVE')), status TEXT NOT NULL,
                    credential_ref TEXT NOT NULL REFERENCES credential_refs(id),
                    terminal_path TEXT NOT NULL, symbols TEXT NOT NULL, risk TEXT NOT NULL,
                    snapshot TEXT NOT NULL DEFAULT '{}', created TEXT NOT NULL,
                    UNIQUE(login,server));
                CREATE TABLE IF NOT EXISTS audit_logs(
                    id TEXT PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
                    object_id TEXT, payload TEXT NOT NULL, created TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS audit_time ON audit_logs(created);
            """)
            for table in TABLES:
                c.execute(f"""CREATE TABLE IF NOT EXISTS {table}(
                    id TEXT PRIMARY KEY, account_id TEXT REFERENCES accounts(id),
                    symbol TEXT, state TEXT, payload TEXT NOT NULL, created TEXT NOT NULL,
                    idempotency_key TEXT UNIQUE)""")
                c.execute(
                    f"CREATE INDEX IF NOT EXISTS ix_{table}_account ON {table}(account_id,created)"
                )
                c.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_state ON {table}(state,created)")
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(1,?)", (utc_now(),))
            c.executescript("""
                CREATE TABLE IF NOT EXISTS execution_controls(
                    account_id TEXT PRIMARY KEY REFERENCES accounts(id), payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS execution_commands(
                    id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
                    action TEXT NOT NULL, state TEXT NOT NULL, payload TEXT NOT NULL,
                    result TEXT NOT NULL DEFAULT '{}', created TEXT NOT NULL,
                    expires_ms INTEGER NOT NULL, idempotency_key TEXT NOT NULL UNIQUE);
                CREATE INDEX IF NOT EXISTS execution_command_account ON execution_commands(account_id,created);
                CREATE TABLE IF NOT EXISTS broker_acceptances(
                    id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
                    broker TEXT NOT NULL, server TEXT NOT NULL, adapter_version TEXT NOT NULL,
                    report TEXT NOT NULL, created TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS execution_events(
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, account_id TEXT,
                    command_id TEXT, event TEXT NOT NULL, payload TEXT NOT NULL,
                    created TEXT NOT NULL, previous_hash TEXT NOT NULL, event_hash TEXT NOT NULL);
            """)
            for table in (
                "audit_logs",
                "broker_responses",
                "broker_acceptances",
                "execution_events",
            ):
                for operation in ("UPDATE", "DELETE"):
                    c.execute(
                        f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()} "
                        f"BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'Immutable audit record'); END"
                    )
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(2,?)", (utc_now(),))
            c.executescript("""
                CREATE TABLE IF NOT EXISTS baskets(
                    id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES accounts(id),
                    symbol TEXT NOT NULL, strategy TEXT NOT NULL, state TEXT NOT NULL,
                    payload TEXT NOT NULL, created TEXT NOT NULL, request_key TEXT NOT NULL,
                    UNIQUE(account_id,request_key));
                CREATE INDEX IF NOT EXISTS basket_account_state ON baskets(account_id,state);
                CREATE TABLE IF NOT EXISTS basket_commands(
                    command_id TEXT PRIMARY KEY REFERENCES execution_commands(id),
                    basket_id TEXT NOT NULL REFERENCES baskets(id));
                CREATE INDEX IF NOT EXISTS basket_command_owner ON basket_commands(basket_id);
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(3,?)", (utc_now(),))
            c.executescript("""
                CREATE TABLE IF NOT EXISTS basket_live_signals(
                    source_key TEXT PRIMARY KEY, signal_id TEXT NOT NULL UNIQUE,
                    received_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL,
                    payload TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS basket_live_jobs(
                    basket_id TEXT PRIMARY KEY REFERENCES baskets(id),
                    source_key TEXT NOT NULL REFERENCES basket_live_signals(source_key),
                    account_id TEXT NOT NULL REFERENCES accounts(id), reserved_units REAL NOT NULL DEFAULT 0,
                    UNIQUE(source_key,account_id));
                CREATE INDEX IF NOT EXISTS basket_live_account ON basket_live_jobs(account_id);
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(4,?)", (utc_now(),))
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_accounts(
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    environment TEXT NOT NULL CHECK(environment IN ('DEMO','LIVE')),
                    product TEXT NOT NULL CHECK(product IN ('SPOT','USDM','COINM')),
                    status TEXT NOT NULL,
                    identity_hash TEXT,
                    identity_mask TEXT,
                    key_fingerprint TEXT NOT NULL,
                    key_mask TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
                    next_sync REAL NOT NULL DEFAULT 0,
                    last_attempt TEXT,
                    failures INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    revision INTEGER NOT NULL DEFAULT 0,
                    created TEXT NOT NULL,
                    UNIQUE(environment,product,identity_hash),
                    UNIQUE(environment,product,key_fingerprint))
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_credentials(
                    account_id TEXT PRIMARY KEY REFERENCES binance_accounts(id) ON DELETE CASCADE,
                    ciphertext BLOB NOT NULL)
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_account_snapshots(
                    account_id TEXT PRIMARY KEY REFERENCES binance_accounts(id) ON DELETE CASCADE,
                    payload TEXT NOT NULL,
                    synced_at TEXT NOT NULL)
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS binance_sync_due
                ON binance_accounts(enabled,next_sync)
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(5,?)", (utc_now(),))
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_spot_orders(
                    client_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
                    quantity TEXT NOT NULL,
                    price TEXT NOT NULL,
                    state TEXT NOT NULL,
                    exchange_order_id TEXT,
                    filled_qty TEXT,
                    filled_quote TEXT,
                    average_fill_price TEXT,
                    fills_json TEXT NOT NULL DEFAULT '[]',
                    error TEXT,
                    created TEXT NOT NULL,
                    updated TEXT NOT NULL)
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS binance_spot_orders_account ON
                    binance_spot_orders(account_id,state,updated)
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(6,?)", (utc_now(),))
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_usdm_basket_preflights(
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    signal_id TEXT NOT NULL,
                    symbol TEXT NOT NULL CHECK(symbol IN ('BTCUSDT','XAUUSDT')),
                    config_revision INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    created TEXT NOT NULL,
                    UNIQUE(account_id,signal_id,config_revision))
            """)
            c.execute("""
                CREATE INDEX IF NOT EXISTS binance_usdm_preflight_time
                ON binance_usdm_basket_preflights(created,id)
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(7,?)", (utc_now(),))
            c.execute("""
                CREATE TABLE IF NOT EXISTS binance_usdm_execution(
                    id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL,
                    signal_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated TEXT NOT NULL,
                    UNIQUE(account_id,signal_id)
                )
            """)
            c.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS binance_usdm_active_account
                ON binance_usdm_execution(account_id)
                WHERE state NOT IN ('CLOSED','NO_FILL')
            """)
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(8,?)", (utc_now(),))
        self.migrate_binance_v2()

    def migrate_binance_v2(self):
        with self.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            c.execute("""CREATE TABLE IF NOT EXISTS binance_usdm_signal_sources (
                id TEXT PRIMARY KEY, symbol TEXT NOT NULL, department TEXT NOT NULL,
                issued_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, payload TEXT NOT NULL)""")
            c.execute("""CREATE TABLE IF NOT EXISTS binance_usdm_final_signals (
                id TEXT PRIMARY KEY, symbol TEXT NOT NULL, source_a TEXT NOT NULL UNIQUE,
                source_b TEXT NOT NULL UNIQUE, confirmed_ms INTEGER NOT NULL,
                expires_ms INTEGER NOT NULL, payload TEXT NOT NULL,
                FOREIGN KEY(source_a) REFERENCES binance_usdm_signal_sources(id),
                FOREIGN KEY(source_b) REFERENCES binance_usdm_signal_sources(id))""")
            c.execute("""CREATE INDEX IF NOT EXISTS binance_usdm_final_history
                ON binance_usdm_final_signals(symbol,confirmed_ms DESC)""")
            c.execute("""CREATE INDEX IF NOT EXISTS binance_usdm_final_expiry
                ON binance_usdm_final_signals(expires_ms)""")
            c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS binance_usdm_active_account_symbol
                ON binance_usdm_execution(account_id,json_extract(payload,'$.symbol'))
                WHERE state NOT IN ('CLOSED','NO_FILL')""")
            c.execute("DROP INDEX IF EXISTS binance_usdm_active_account")
            c.execute("INSERT OR IGNORE INTO schema_migrations VALUES(9,?)", (utc_now(),))

    @contextmanager
    def read_connection(self):
        conn = sqlite3.connect(self.read_uri, uri=True, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def setting(self, key, default=None):
        with self.read_connection() as c:
            row = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.connection() as c:
            c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))

    def audit(self, actor, action, object_id=None, payload=None):
        # Call sites provide explicit safe summaries; never arbitrary request bodies.
        with self.connection() as c:
            c.execute(
                "INSERT INTO audit_logs VALUES(?,?,?,?,?,?)",
                (str(uuid4()), actor, action, object_id, json.dumps(payload or {}), utc_now()),
            )

    def add(
        self, table, payload, account_id=None, symbol=None, state=None, key=None, record_id=None
    ):
        if table not in TABLES:
            raise ValueError("Unknown record collection")
        record_id = record_id or str(uuid4())
        with self.connection() as c:
            c.execute(
                f"INSERT INTO {table} VALUES(?,?,?,?,?,?,?)",
                (
                    record_id,
                    account_id,
                    symbol,
                    state,
                    json.dumps(payload, default=str),
                    utc_now(),
                    key,
                ),
            )
        return record_id

    def records(self, table, account_id=None, limit=500):
        if table not in TABLES | {"audit_logs"}:
            raise ValueError("Unknown record collection")
        with self.read_connection() as c:
            query = f"SELECT * FROM {table}"
            args = []
            if account_id:
                query += " WHERE account_id=?"
                args.append(account_id)
            query += " ORDER BY created DESC LIMIT ?"
            args.append(min(limit, 20000))
            result = [dict(r) for r in c.execute(query, args).fetchall()]
        for row in result:
            row["payload"] = json.loads(row["payload"])
        return result

    def accounts(self):
        with self.read_connection() as c:
            rows = c.execute(
                "SELECT a.*, b.name AS broker FROM accounts a JOIN brokers b ON b.id=a.broker_id ORDER BY a.created"
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item.pop("credential_ref")
            for k in ("symbols", "risk", "snapshot"):
                item[k] = json.loads(item[k])
            result.append(item)
        return result

    def backup(self, target: Path):
        with self.connection() as c:
            with sqlite3.connect(target) as dest:
                c.backup(dest)
                if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("Backup integrity check failed")
