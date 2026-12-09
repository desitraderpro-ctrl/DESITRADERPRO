"""Persistent Binance account onboarding, monitoring, and operator routes."""

import hashlib
import json
import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from .binance_client import (
    BinanceClient,
    Credentials,
    Environment,
    ExchangeError,
    Product,
    Row,
    decimal_sum,
)
from .db import Database, utc_now
from .security import dpapi

CAPACITY = 100
WORKERS = 4
MIN_SYNC_SECONDS = 25
AUTH_ERRORS = {"access", "signature", "withdrawals", "identity", "vault"}
HEALTH_MESSAGES = {
    "identity": "Binance returned a different account identity. Add it as a separate account.",
    "vault": "Windows could not open the saved credentials. Update the API credentials in the EA.",
}
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
APIKey = Annotated[SecretStr, Field(min_length=16, max_length=256)]
APISecret = Annotated[SecretStr, Field(min_length=16, max_length=256)]


class AccountName(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name


class CredentialInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: APIKey
    api_secret: APISecret

    def pair(self) -> Credentials:
        key, secret = self.api_key.get_secret_value(), self.api_secret.get_secret_value()
        if not all(part.isascii() and part.isalnum() for part in (key, secret)):
            raise HTTPException(422, "Enter the Binance HMAC API Key and Secret Key.")
        return Credentials(key, secret)


class AccountInput(AccountName, CredentialInput):
    product: Product
    environment: Environment


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def mask(value: str) -> str:
    return "••••" + (value[-4:] if len(value) > 4 else "")


class BinanceCredentialVault:
    @staticmethod
    def encrypt(credential: Credentials) -> bytes:
        return dpapi(json.dumps([credential.key, credential.secret]).encode())

    @staticmethod
    def decrypt(ciphertext: bytes) -> Credentials:
        key, secret = json.loads(dpapi(ciphertext, decrypt=True))
        return Credentials(key, secret)


class BinanceAccounts:
    def __init__(self, db: Database, client: BinanceClient | None = None):
        self.db = db
        self.client = client if client is not None else BinanceClient()
        self.vault = BinanceCredentialVault()
        self.verifiers = threading.BoundedSemaphore(2)
        self.lock = threading.Lock()
        self.account_locks: WeakValueDictionary = WeakValueDictionary()
        self.reconcile_orders: Callable[[str], None] | None = None
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.thread = threading.Thread(target=self._run, name="binance-sync", daemon=True)

    @contextmanager
    def exclusive(self, account_id: str):
        # Mutating credentials or connectivity and changing exchange orders are
        # serialized for the same account. Other accounts proceed independently.
        with self.lock:
            guard = self.account_locks.get(account_id)
            if guard is None:
                guard = threading.Lock()
                self.account_locks[account_id] = guard
        if not guard.acquire(blocking=False):
            raise HTTPException(409, "Another Binance action is in progress on this account.")
        try:
            yield
        finally:
            guard.release()

    def start(self):
        with self.db.connection() as db:
            db.execute(
                """UPDATE binance_accounts SET status='SYNC_PENDING', next_sync=0
                   WHERE enabled=1 AND status IN ('CONNECTED', 'SYNC_PENDING')"""
            )
        self.thread.start()

    def close(self):
        self.stop.set()
        self.changed.set()
        if self.thread.ident is not None:
            self.thread.join()

    def _run(self):
        in_flight: dict[str, Future[None]] = {}
        with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="binance-account") as pool:
            while not self.stop.is_set():
                self.changed.clear()
                for account_id, task in list(in_flight.items()):
                    if task.done():
                        # Keep the scheduler available if a workspace write temporarily fails.
                        try:
                            task.result()
                        except sqlite3.Error:
                            pass
                        in_flight.pop(account_id)
                available = WORKERS - len(in_flight)
                if available:
                    try:
                        with self.db.read_connection() as db:
                            pending = db.execute(
                                """SELECT id FROM binance_accounts WHERE enabled=1 AND next_sync<=?
                                   ORDER BY next_sync,created,id""",
                                (time.time(),),
                            ).fetchall()
                    except sqlite3.Error:
                        pending = []
                    for row in pending:
                        account_id = row["id"]
                        if account_id in in_flight:
                            continue
                        task = pool.submit(self.sync, account_id)
                        in_flight[account_id] = task
                        task.add_done_callback(lambda _: self.changed.set())
                        if len(in_flight) >= WORKERS:
                            break
                self.changed.wait(1)

    def _interval(self, environment: Environment, product: Product) -> float:
        # At scale, stagger all-symbol account requests below the origin budgets.
        # USDⓈ-M sync consumes about 90 weight and COIN-M about 45 per account.
        with self.db.read_connection() as db:
            count = db.execute(
                """SELECT COUNT(*) FROM binance_accounts
                   WHERE enabled=1 AND environment=? AND product=?""",
                (environment, product),
            ).fetchone()[0]
        seconds_per_account = {"SPOT": 2.5, "USDM": 4.0, "COINM": 2.0}[product]
        return max(MIN_SYNC_SECONDS, (count + 1) * seconds_per_account)

    @staticmethod
    def _audit(db: sqlite3.Connection, action: str, account_id: str, **payload: str):
        db.execute(
            "INSERT INTO audit_logs VALUES(?,?,?,?,?,?)",
            (
                str(uuid4()),
                "operator",
                f"BINANCE_{action}",
                account_id,
                json.dumps(payload),
                utc_now(),
            ),
        )

    def _account(self, account_id: str) -> Row:
        with self.db.read_connection() as db:
            row = db.execute(
                """SELECT a.*, s.payload, s.synced_at FROM binance_accounts a
                   LEFT JOIN binance_account_snapshots s ON s.account_id=a.id WHERE a.id=?""",
                (account_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Binance account not found")
        return dict(row)

    @staticmethod
    def _public(row: Row, details: bool = False) -> Row:
        result = {
            key: row[key]
            for key in (
                "id",
                "name",
                "environment",
                "product",
                "enabled",
                "status",
                "last_attempt",
                "synced_at",
                "identity_mask",
                "key_mask",
                "error",
            )
        }
        result["enabled"] = bool(result["enabled"])
        result["next_sync_at"] = (
            datetime.fromtimestamp(row["next_sync"], timezone.utc).isoformat()
            if row["enabled"] and row["next_sync"]
            else None
        )
        data = json.loads(row["payload"]) if row["payload"] else None
        stale = (
            not row["synced_at"]
            or row["status"] != "CONNECTED"
            or time.time() > row["next_sync"] + 30
        )
        result["stale"] = stale
        result["mode"] = "READ_ONLY"
        result["balances"] = data["balances"] if data else None
        result["permissions"] = data["permissions"] if data else None
        result["position_count"] = (
            len(data["positions"]) if data and data["positions"] is not None else None
        )
        result["order_count"] = len(data["orders"]) if data else None
        if details:
            result["positions"] = data["positions"] if data else None
            result["orders"] = data["orders"] if data else None
        return result

    def list(self) -> Row:
        with self.db.read_connection() as db:
            rows = db.execute(
                """SELECT a.*, s.payload, s.synced_at FROM binance_accounts a
                   LEFT JOIN binance_account_snapshots s ON s.account_id=a.id ORDER BY a.created,a.id"""
            ).fetchall()
        accounts = [self._public(dict(row)) for row in rows]
        current = [row for row in accounts if not row["stale"]]
        return {
            "capacity": CAPACITY,
            "accounts": accounts,
            "summary": aggregate(current, len(accounts)),
        }

    def details(self, account_id: str) -> Row:
        return self._public(self._account(account_id), details=True)

    def _verify(
        self, environment: Environment, product: Product, credential: Credentials
    ) -> tuple[str | None, Row, bytes]:
        if not self.verifiers.acquire(blocking=False):
            raise HTTPException(503, "Binance credential verification is busy. Try again shortly.")
        try:
            identity, snapshot = self.client.snapshot(environment, product, credential)
            try:
                ciphertext = self.vault.encrypt(credential)
            except (RuntimeError, OSError):
                raise HTTPException(503, "Windows could not protect Binance credentials.") from None
            return identity, snapshot, ciphertext
        except ExchangeError as exc:
            status = 503 if exc.code in {"limited", "network", "service", "time"} else 422
            raise HTTPException(status, str(exc)) from None
        finally:
            self.verifiers.release()

    def add(self, request: AccountInput) -> Row:
        credential = request.pair()
        if any(value in request.name for value in (credential.key, credential.secret)):
            raise HTTPException(422, "Use a display name without credential values.")
        identity, snapshot, ciphertext = self._verify(
            request.environment, request.product, credential
        )
        account_id, now = str(uuid4()), utc_now()
        next_sync = time.time() + self._interval(request.environment, request.product)
        try:
            with self.db.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT COUNT(*) FROM binance_accounts").fetchone()[0] >= CAPACITY:
                    raise HTTPException(409, "The workspace has reached its Binance account limit.")
                db.execute(
                    """INSERT INTO binance_accounts
                       (id,name,environment,product,status,identity_hash,identity_mask,
                        key_fingerprint,key_mask,created,last_attempt,next_sync)
                       VALUES(?,?,?,?,'CONNECTED',?,?,?,?,?,?,?)""",
                    (
                        account_id,
                        request.name,
                        request.environment,
                        request.product,
                        fingerprint(identity) if identity else None,
                        mask(identity) if identity else None,
                        fingerprint(credential.key),
                        mask(credential.key),
                        now,
                        now,
                        next_sync,
                    ),
                )
                db.execute("INSERT INTO binance_credentials VALUES(?,?)", (account_id, ciphertext))
                self._save_snapshot(db, account_id, snapshot, now)
                self._audit(
                    db,
                    "ACCOUNT_ADDED",
                    account_id,
                    environment=request.environment,
                    product=request.product,
                )
        except sqlite3.IntegrityError:
            raise HTTPException(
                409,
                "This Binance account or API key is already configured for this product and environment.",
            ) from None
        self.changed.set()
        return self.details(account_id)

    def rotate(self, account_id: str, request: CredentialInput) -> Row:
        account = self._account(account_id)
        credential = request.pair()
        identity, snapshot, ciphertext = self._verify(
            account["environment"], account["product"], credential
        )
        identity_hash = fingerprint(identity) if identity else None
        if account["identity_hash"] and account["identity_hash"] != identity_hash:
            raise HTTPException(422, HEALTH_MESSAGES["identity"])
        if any(value in account["name"] for value in (credential.key, credential.secret)):
            raise HTTPException(422, "Rename the account before saving these credentials.")
        now = utc_now()
        next_sync = time.time() + self._interval(account["environment"], account["product"])
        try:
            with self.db.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                self._guard_futures_exposure(db, account_id)
                cursor = db.execute(
                    """UPDATE binance_accounts SET revision=revision+1, key_fingerprint=?,
                       key_mask=?, identity_hash=?, identity_mask=?, failures=0, error=NULL,
                       last_attempt=?, next_sync=?, status=CASE WHEN enabled=1 THEN 'CONNECTED'
                       ELSE 'DISCONNECTED' END WHERE id=? AND revision=?""",
                    (
                        fingerprint(credential.key),
                        mask(credential.key),
                        identity_hash,
                        mask(identity) if identity else None,
                        now,
                        next_sync,
                        account_id,
                        account["revision"],
                    ),
                )
                if cursor.rowcount != 1:
                    raise HTTPException(
                        409, "The Binance account changed during verification. Try again."
                    )
                db.execute(
                    "UPDATE binance_credentials SET ciphertext=? WHERE account_id=?",
                    (ciphertext, account_id),
                )
                if account["enabled"]:
                    self._save_snapshot(db, account_id, snapshot, now)
                else:
                    db.execute(
                        "DELETE FROM binance_account_snapshots WHERE account_id=?", (account_id,)
                    )
                self._audit(db, "CREDENTIALS_ROTATED", account_id)
        except sqlite3.IntegrityError:
            raise HTTPException(
                409,
                "This Binance account or API key is already configured for this product and environment.",
            ) from None
        self.changed.set()
        return self.details(account_id)

    def rename(self, account_id: str, request: AccountName) -> Row:
        with self.db.connection() as db:
            cursor = db.execute(
                "UPDATE binance_accounts SET name=? WHERE id=?", (request.name, account_id)
            )
            self._exists(cursor)
            self._audit(db, "ACCOUNT_RENAMED", account_id)
        return self.details(account_id)

    @staticmethod
    def _exists(cursor: sqlite3.Cursor):
        if cursor.rowcount != 1:
            raise HTTPException(404, "Binance account not found")

    @staticmethod
    def _guard_futures_exposure(db, account_id):
        if db.execute(
            """SELECT 1 FROM binance_usdm_execution WHERE account_id=?
               AND state NOT IN ('CLOSED','NO_FILL') LIMIT 1""",
            (account_id,),
        ).fetchone():
            raise HTTPException(409, "Resolve the tracked Futures basket before disconnecting or removing this account.")

    def set_connected(self, account_id: str, enabled: bool) -> Row:
        with self.db.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if not enabled:
                self._guard_futures_exposure(db, account_id)
            cursor = db.execute(
                """UPDATE binance_accounts SET revision=revision+1, enabled=?, status=?,
                   error=NULL, failures=0, next_sync=0 WHERE id=?""",
                (int(enabled), "SYNC_PENDING" if enabled else "DISCONNECTED", account_id),
            )
            self._exists(cursor)
            self._audit(db, "CONNECT_REQUESTED" if enabled else "DISCONNECTED", account_id)
        self.changed.set()
        return self.details(account_id)

    def refresh(self, account_id: str) -> Row:
        now = time.time()
        with self.db.connection() as db:
            cursor = db.execute(
                """UPDATE binance_accounts SET next_sync=?
                   WHERE id=? AND enabled=1 AND (status='CONNECTED' OR next_sync<=?)""",
                (now, account_id, now),
            )
            if cursor.rowcount != 1:
                item = db.execute(
                    "SELECT enabled FROM binance_accounts WHERE id=?", (account_id,)
                ).fetchone()
                if item is None:
                    raise HTTPException(404, "Binance account not found")
                if not item[0]:
                    raise HTTPException(409, "Connect this Binance account before refreshing.")
        self.changed.set()
        return self.details(account_id)

    def remove(self, account_id: str):
        with self.db.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._guard_futures_exposure(db, account_id)
            if db.execute(
                """SELECT 1 FROM binance_spot_orders WHERE account_id=?
                   AND state IN ('SUBMITTING','UNKNOWN','NEW','PARTIALLY_FILLED','PENDING_CANCEL')
                   LIMIT 1""",
                (account_id,),
            ).fetchone():
                raise HTTPException(
                    409, "Resolve the tracked live Spot orders before removing this account."
                )
            cursor = db.execute("DELETE FROM binance_accounts WHERE id=?", (account_id,))
            self._exists(cursor)
            self._audit(db, "ACCOUNT_REMOVED", account_id)
        self.changed.set()

    @staticmethod
    def _save_snapshot(db: sqlite3.Connection, account_id: str, snapshot: Row, now: str):
        db.execute(
            """INSERT INTO binance_account_snapshots VALUES(?,?,?)
               ON CONFLICT(account_id) DO UPDATE SET payload=excluded.payload,
               synced_at=excluded.synced_at""",
            (account_id, json.dumps(snapshot), now),
        )

    @staticmethod
    def _save_futures_equity_peak(db: sqlite3.Connection, account_id: str, snapshot: Row):
        balances = [row for row in snapshot.get("balances", []) if row["asset"] == "USDT"]
        if len(balances) != 1:
            return
        equity = Decimal(balances[0]["equity"])
        key = "binance_usdm_equity_peak:" + account_id
        previous = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if equity > 0 and (previous is None or equity > Decimal(json.loads(previous[0]))):
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(str(equity))))

    def sync(self, account_id: str) -> None:
        with self.db.read_connection() as db:
            account = db.execute(
                """SELECT a.*, c.ciphertext FROM binance_accounts a
                   LEFT JOIN binance_credentials c ON c.account_id=a.id
                   WHERE a.id=? AND a.enabled=1""",
                (account_id,),
            ).fetchone()
        if account is None:
            return
        try:
            credential = self.vault.decrypt(account["ciphertext"])
        except (TypeError, ValueError, RuntimeError, OSError):
            self._failure(account, "vault", HEALTH_MESSAGES["vault"])
            return
        try:
            identity, snapshot = self.client.snapshot(
                account["environment"], account["product"], credential
            )
        except ExchangeError as exc:
            self._failure(account, exc.code, str(exc), exc.retry_after)
            return
        identity_hash = fingerprint(identity) if identity else None
        if account["identity_hash"] and account["identity_hash"] != identity_hash:
            self._failure(account, "identity", HEALTH_MESSAGES["identity"])
            return
        next_sync = time.time() + self._interval(account["environment"], account["product"])
        now = utc_now()
        try:
            with self.db.connection() as db:
                cursor = db.execute(
                    """UPDATE binance_accounts SET status='CONNECTED', identity_hash=?,
                       identity_mask=?, failures=0, error=NULL,last_attempt=?,next_sync=?
                       WHERE id=? AND revision=? AND enabled=1""",
                    (
                        identity_hash,
                        mask(identity) if identity else None,
                        now,
                        next_sync,
                        account_id,
                        account["revision"],
                    ),
                )
                if cursor.rowcount:
                    self._save_snapshot(db, account_id, snapshot, now)
                    if account["product"] == "USDM":
                        self._save_futures_equity_peak(db, account_id, snapshot)
        except sqlite3.IntegrityError:
            self._failure(
                account, "identity", "This Binance identity is already configured for this product."
            )
            return
        if cursor.rowcount and self.reconcile_orders:
            self.reconcile_orders(account_id)

    def _failure(self, account: sqlite3.Row, code: str, message: str, retry_after: float = 0):
        failures = account["failures"] + 1
        delay = 900 if code in AUTH_ERRORS else min(300, 5 * 2 ** min(failures, 6))
        with self.db.connection() as db:
            db.execute(
                """UPDATE binance_accounts SET status=?, error=?, failures=?,
                   last_attempt=?, next_sync=? WHERE id=? AND revision=? AND enabled=1""",
                (
                    "CREDENTIALS_REQUIRED" if code in AUTH_ERRORS else "SYNC_ERROR",
                    message,
                    failures,
                    utc_now(),
                    time.time() + max(delay, retry_after),
                    account["id"],
                    account["revision"],
                ),
            )


def aggregate(current: list[Row], configured: int) -> Row:
    # Compute sums only for accounts with fresh snapshots, grouped by environment,
    # product, currency and measurement. Missing valuations stay unavailable.
    by_asset: defaultdict[tuple[str, str, str, str], list[str]] = defaultdict(list)
    for account in current:
        for balance in account["balances"]:
            for field in ("wallet", "available", "equity", "unrealized"):
                value = balance.get(field)
                if value is not None:
                    by_asset[
                        account["environment"], account["product"], balance["asset"], field
                    ].append(value)
    totals = [
        {
            "environment": environment,
            "product": product,
            "asset": asset,
            "measure": measure,
            "value": decimal_sum(values),
        }
        for (environment, product, asset, measure), values in sorted(by_asset.items())
    ]
    return {
        "current": len(current),
        "configured": configured,
        "totals": totals,
        "positions": sum(row["position_count"] or 0 for row in current),
        "orders": sum(row["order_count"] for row in current),
    }


def register_binance(app: FastAPI, accounts: BinanceAccounts, operator: Callable):
    router = APIRouter(prefix="/api/v1/binance/accounts", dependencies=[Depends(operator)])

    @router.get("")
    def list_accounts():
        return accounts.list()

    @router.post("", status_code=201)
    def add_account(body: AccountInput):
        if body.environment != "LIVE":
            raise HTTPException(422, "Add a production Binance account. Testnet accounts are unavailable.")
        return accounts.add(body)

    @router.get("/{account_id}")
    def account_details(account_id: str):
        return accounts.details(account_id)

    @router.patch("/{account_id}")
    def rename_account(account_id: str, body: AccountName):
        return accounts.rename(account_id, body)

    @router.put("/{account_id}/credentials")
    def rotate_credentials(account_id: str, body: CredentialInput):
        with accounts.exclusive(account_id):
            return accounts.rotate(account_id, body)

    @router.post("/{account_id}/connect")
    def connect_account(account_id: str):
        with accounts.exclusive(account_id):
            return accounts.set_connected(account_id, True)

    @router.post("/{account_id}/disconnect")
    def disconnect_account(account_id: str):
        with accounts.exclusive(account_id):
            return accounts.set_connected(account_id, False)

    @router.post("/{account_id}/refresh", status_code=202)
    def refresh_account(account_id: str):
        return accounts.refresh(account_id)

    @router.delete("/{account_id}", status_code=204)
    def remove_account(account_id: str):
        with accounts.exclusive(account_id):
            accounts.remove(account_id)

    app.include_router(router)
