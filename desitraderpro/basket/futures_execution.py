"""Durable USD-M execution for isolated, one-way accounts."""

import json
import sqlite3
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from ..binance_accounts import fingerprint
from ..binance_client import ORIGINS, ExchangeError, Row, object_row, rows
from ..db import DatabaseWriteBusy, utc_now
from .live import put_setting, setting
from .futures import (
    DEFAULT_MINIMUM_FREE_USDT,
    SYMBOLS,
    AccountVerificationError,
    FuturesBaskets,
    FuturesCredentials,
    FuturesSymbolRisk,
    PreflightError,
    daily_performance,
    decimal,
    ms,
    require_futures_permissions,
    require_usdt_margin,
)

ACTIVE = "state NOT IN ('CLOSED','NO_FILL')"
ENTRY_TERMINAL = {"FILLED", "EXPIRED", "EXPIRED_IN_MATCH", "CANCELED", "REJECTED"}
RESTING = {"NEW", "PARTIALLY_FILLED"}
ALGO_TERMINAL = {"CANCELED", "CANCELLED", "EXPIRED", "FINISHED", "REJECTED"}
ORDER_REJECTED = {
    -1013,
    -1102,
    -1111,
    -1116,
    -1117,
    -1118,
    -1130,
    -1136,
    -2019,
    -2021,
    -2022,
    -4014,
    -4023,
    -4061,
    -4131,
    -4164,
    -5022,
}
ACCOUNT_ERRORS = {"access", "signature", "withdrawals", "identity_unavailable"}
TRANSIENT_ERRORS = {"limited", "network", "service", "time"}


class LiveStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: Literal["START LIVE FUTURES"]


class FuturesExecution:
    def __init__(self, engine: FuturesBaskets, available: bool, refresh_performance=None):
        self.engine = engine
        self.accounts = engine.accounts
        self.db = engine.db
        self.client = engine.client
        self.available = available
        self.refresh_performance = refresh_performance
        self.lock = threading.RLock()
        self.sessions: dict[str, Row] = {}
        self.attempts: dict[tuple[str, str], int] = {}
        self.messages: dict[str, str] = {}
        self.shutdown = threading.Event()
        self.thread = threading.Thread(target=self.run, name="futures-execution", daemon=True)

    def read(self) -> Row:
        with self.db.read_connection() as conn:
            recent = conn.execute(
                f"""SELECT payload FROM binance_usdm_execution
                    ORDER BY CASE WHEN {ACTIVE} THEN 0 ELSE 1 END, updated DESC LIMIT 40"""
            ).fetchall()
        return {**self.entry_status(), "baskets": [json.loads(row[0]) for row in recent]}

    def entry_status(self) -> Row:
        with self.lock:
            enabled = list(self.sessions)
            enabled_contracts = {
                key: sorted(session["contracts"]) for key, session in self.sessions.items()
            }
            messages = dict(self.messages)
        return {
            "available": self.available,
            "enabled_accounts": enabled,
            "enabled_contracts": enabled_contracts,
            "messages": messages,
            "global_stop": bool(self.db.setting("kill_switch", False)),
        }

    def _signed(
        self, credential: FuturesCredentials, path: str, weight: int, method="GET", **params
    ):
        return self.client._signed(
            ORIGINS[credential.environment, "USDM"],
            "USDM",
            "/fapi/" + path,
            weight,
            credential,
            method=method,
            **params,
        )

    @staticmethod
    def _require_identity(account: Row, identity: str | None):
        if not account["identity_hash"]:
            raise PreflightError("Refresh the Binance account to complete identity verification.")
        if not identity:
            raise PreflightError("Binance did not return a verified account identity.")
        if fingerprint(identity) != account["identity_hash"]:
            raise AccountVerificationError("Binance account identity changed.")

    def _check_mode(self, credential: FuturesCredentials):
        mode = object_row(self._signed(credential, "v1/positionSide/dual", 30))
        if mode.get("dualSidePosition") is not False:
            raise PreflightError(
                "Set the Binance Futures account to One-way Mode before enabling entries."
            )

    def _open(self, account_id: str, symbol: str | None = None) -> Row | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                f"SELECT payload FROM binance_usdm_execution WHERE account_id=? AND {ACTIVE} "
                "AND (? IS NULL OR json_extract(payload,'$.symbol')=?) ORDER BY updated DESC LIMIT 1",
                (account_id, symbol, symbol),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def _validate_start(self, account_id: str, confirmation: str | None = None):
        account = self.engine._account(account_id)
        environment = account["environment"]
        if environment != "LIVE":
            raise PreflightError("New Futures entries require a production Binance account.")
        if confirmation is not None and confirmation != f"START {environment} FUTURES":
            raise PreflightError(f"Confirm this account with START {environment} FUTURES.")
        risk = self.db.setting(self.engine.key(account_id), {})
        if not risk.get("selected") or not (risk.get("btc_enabled") or risk.get("gold_enabled")):
            raise PreflightError("Save the account and at least one enabled contract first.")
        if self.db.setting("kill_switch", False):
            raise PreflightError("The workspace emergency stop is active.")
        if self._open(account_id):
            raise PreflightError(
                "Reconcile the existing Futures basket before starting new entries."
            )
        if self.accounts._public(account)["stale"] or not account["enabled"]:
            raise PreflightError("Refresh the connected Futures account first.")
        credential = self.engine.credentials(account)
        identity, snap = self.client.snapshot(environment, "USDM", credential)
        self._require_identity(account, identity)
        self._check_mode(credential)
        require_futures_permissions(environment, snap["permissions"])
        reserve = decimal(risk.get("minimum_free_usdt", DEFAULT_MINIMUM_FREE_USDT))
        require_usdt_margin(snap["balances"], reserve)
        contracts = {
            symbol
            for symbol, key in (("BTCUSDT", "btc_enabled"), ("XAUUSDT", "gold_enabled"))
            if risk.get(key)
            and FuturesSymbolRisk.model_validate(
                risk.get("symbols", {}).get(symbol, {})
            ).order_kinds()
        }
        if not contracts:
            raise PreflightError(
                "Enable Market or Pending Limit orders on at least one selected contract."
            )
        available = self.engine.contracts(environment)
        tradable = {
            symbol for symbol in contracts if available.get(symbol, {}).get("status") == "TRADING"
        }
        if not tradable:
            raise PreflightError(
                "Enabled Binance Futures contracts are unavailable in this environment."
            )
        if any(row["symbol"] in tradable for row in snap["orders"] + snap["positions"]):
            raise PreflightError("Enabled contracts must have no existing positions or orders.")
        return account, risk, tradable, contracts - tradable

    def verify_account(self, account_id: str):
        if not self.available:
            raise HTTPException(503, "The Windows execution worker is unavailable.")
        with self.accounts.exclusive(account_id):
            self._validate_start(account_id)
        return {"verified_at": utc_now()}

    def start_account(self, account_id: str, confirmation: str):
        if not self.available:
            raise HTTPException(503, "The Windows execution worker is unavailable.")
        with self.accounts.exclusive(account_id):
            account, risk, contracts, unavailable = self._validate_start(account_id, confirmation)
            with self.lock:
                if self.shutdown.is_set() or self.db.setting("kill_switch", False):
                    raise PreflightError("The execution worker or workspace is stopped.")
                if account_id not in self.sessions:
                    self.db.audit(
                        "operator", f"BINANCE_USDM_{account['environment']}_STARTED", account_id
                    )
                    self.sessions[account_id] = {
                        "since": ms(),
                        "account_revision": account["revision"],
                        "environment": account["environment"],
                        "risk_revision": risk["revision"],
                        "contracts": contracts,
                    }
                    self.messages.pop(account_id, None)
                    for symbol in contracts:
                        self.messages.pop(f"{account_id}:{symbol}", None)
                    for symbol in unavailable:
                        self.messages[f"{account_id}:{symbol}"] = (
                            f"{symbol} – CONTRACT UNAVAILABLE."
                        )
        return self.read()

    def stop_account(self, account_id: str, reason: str | None = None):
        with self.lock:
            removed = self.sessions.pop(account_id, None)
            if reason:
                self.messages[account_id] = reason
            elif removed:
                self.messages.pop(account_id, None)
        if removed:
            self.db.audit(
                "system" if reason else "operator",
                f"BINANCE_USDM_{removed['environment']}_STOPPED",
                account_id,
            )

    def request_close(self, account_id: str, basket_id: str):
        if not self.available:
            raise HTTPException(503, "The Windows execution worker is unavailable.")
        with self.db.connection(timeout=2) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"SELECT payload FROM binance_usdm_execution WHERE id=? AND account_id=? AND {ACTIVE}",
                (basket_id, account_id),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Active Futures basket not found on this account.")
            basket = json.loads(row[0])
            if not basket.get("seen_position") or not decimal(basket["position_quantity"]):
                raise HTTPException(409, "A verified open position is required to request closure.")
            key = "binance_usdm_close:" + basket_id
            if not setting(conn, key, False):
                put_setting(conn, key, True)
                self.accounts._audit(
                    conn,
                    "USD_M_BASKET_CLOSE_REQUESTED",
                    account_id,
                    basket_id=basket_id,
                    symbol=basket["symbol"],
                )
        return {"basket_id": basket_id, "state": "CLOSE_REQUESTED"}

    def request_cancel_pending(self, account_id: str, basket_id: str):
        if not self.available:
            raise HTTPException(503, "The Windows execution worker is unavailable.")
        with self.db.connection(timeout=2) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                f"SELECT payload FROM binance_usdm_execution WHERE id=? AND account_id=? AND {ACTIVE}",
                (basket_id, account_id),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Active Futures basket not found on this account.")
            basket = json.loads(row[0])
            if not basket["entry_attempted"] or not self.pending_entries(basket):
                raise HTTPException(409, "No tracked pending limit orders to cancel.")
            key = "binance_usdm_cancel_pending:" + basket_id
            if not setting(conn, key, False):
                put_setting(conn, key, True)
                self.accounts._audit(
                    conn,
                    "USD_M_CANCEL_PENDING_REQUESTED",
                    account_id,
                    basket_id=basket_id,
                    symbol=basket["symbol"],
                )
        return {"basket_id": basket_id, "state": "CANCEL_REQUESTED"}

    @staticmethod
    def pending_entries(basket):
        return [
            entry
            for entry in basket["entries"]
            if entry.get("kind") == "LIMIT_GTD" and entry["state"] not in ENTRY_TERMINAL
        ]

    def stop_all(self, reason: str):
        with self.lock:
            for account_id in list(self.sessions):
                self.stop_account(account_id, reason)

    def close(self):
        with self.lock:
            self.shutdown.set()
            self.sessions.clear()
        if self.thread.is_alive():
            self.thread.join()

    def _valid_session(self, account: Row, risk: Row, session: Row) -> bool:
        return (
            self.sessions.get(account["id"]) is session
            and account["enabled"]
            and account["revision"] == session["account_revision"]
            and risk.get("revision") == session["risk_revision"]
            and not self.shutdown.is_set()
            and not self.db.setting("kill_switch", False)
        )

    def run(self):
        pending: dict[tuple[str, str], Future] = {}
        collection: Future | None = None
        next_check: dict[tuple[str, str], float] = {}
        with ThreadPoolExecutor(max_workers=8, thread_name_prefix="futures-symbol") as pool:
            while not self.shutdown.wait(0.5):
                try:
                    if self.refresh_performance is not None:
                        self.refresh_performance()
                    if collection is None or collection.done():
                        collection = pool.submit(self.engine.active_signals)
                    self.schedule(pool, pending, next_check)
                except (OSError, ValueError, RuntimeError, sqlite3.Error):
                    # A host-level failure clears permissions to emit new orders.
                    with self.lock:
                        self.sessions.clear()

    def schedule(self, pool, pending, next_check):
        with self.db.read_connection() as conn:
            contexts = {
                (row[0], row[1])
                for row in conn.execute(
                    f"SELECT account_id,json_extract(payload,'$.symbol') FROM binance_usdm_execution WHERE {ACTIVE}"
                )
                if row[1] in SYMBOLS
            }
        with self.lock:
            contexts.update(
                (aid, symbol)
                for aid, session in self.sessions.items()
                for symbol in session["contracts"]
            )
        now = time.monotonic()
        for context, job in list(pending.items()):
            if job.done():
                pending.pop(context)
                if job.exception():
                    self.stop_symbol(
                        *context, "The symbol worker failed. Review the basket and Binance."
                    )
                basket = self._open(*context)
                next_check[context] = now + (
                    8 if basket and not self.pending_entries(basket) else 1
                )
        for context in set(next_check) - contexts - set(pending):
            next_check.pop(context)
        for context in sorted(contexts, key=lambda key: (next_check.get(key, 0), key)):
            if len(pending) >= 8:
                break
            if context not in pending and next_check.get(context, 0) <= now:
                pending[context] = pool.submit(self.process, *context)

    def stop_symbol(self, account_id, symbol, message):
        with self.lock:
            session = self.sessions.get(account_id)
            if session:
                session["contracts"].discard(symbol)
                if not session["contracts"]:
                    self.sessions.pop(account_id)
            self.messages[f"{account_id}:{symbol}"] = message

    def process(self, account_id: str, symbol: str = "BTCUSDT"):
        attempted_key = None
        try:
            account = self.engine._account(account_id)
            basket = self._open(account_id, symbol)
            if basket is not None:
                if not account["enabled"]:
                    raise PreflightError(
                        "Reconnect this Futures account to resume basket verification."
                    )
                credential = self.engine.credentials(account)
                if basket.get("environment", "LIVE") != credential.environment:
                    raise AccountVerificationError(
                        "The saved basket environment differs from the account."
                    )
                self._require_identity(
                    account, self.client.usdm_identity(credential.environment, credential)
                )
                self.reconcile(basket, credential)
                return
            risk = self.db.setting(self.engine.key(account_id), {})
            with self.lock:
                session = self.sessions.get(account_id)
                if not session or symbol not in session["contracts"]:
                    return
                if not self._valid_session(account, risk, session):
                    self.stop_account(
                        account_id, "Account settings, credentials or emergency stop changed."
                    )
                    return
                now = ms()
                self.attempts = {
                    key: expiry for key, expiry in self.attempts.items() if expiry > now
                }
            for signal in self.engine.active_signals():
                key = (account_id, signal["id"])
                if signal["symbol"] != symbol or signal["issued_ms"] < session["since"]:
                    continue
                with self.lock:
                    if key in self.attempts:
                        continue
                    self.attempts[key] = signal["expires_ms"]
                attempted_key = key
                self.submit_signal(account, risk, session, signal)
                break
        except DatabaseWriteBusy:
            # No exchange request can run until its durable intent is stored.
            if attempted_key is not None and self._open(account_id, symbol) is None:
                with self.lock:
                    self.attempts.pop(attempted_key, None)
        except (ExchangeError, PreflightError, HTTPException) as exc:
            message = exc.detail if isinstance(exc, HTTPException) else str(exc)
            if (
                isinstance(exc, ExchangeError)
                and exc.code in ACCOUNT_ERRORS
                or isinstance(exc, AccountVerificationError)
                or isinstance(exc, HTTPException)
                and exc.status_code == 404
            ):
                self.stop_account(account_id, message)
            elif self._open(account_id, symbol):
                self.stop_symbol(account_id, symbol, message)
            else:
                with self.lock:
                    if (
                        attempted_key is not None
                        and isinstance(exc, ExchangeError)
                        and exc.code in TRANSIENT_ERRORS
                    ):
                        self.attempts.pop(attempted_key, None)
                    self.messages[f"{account_id}:{symbol}"] = message

    def _save(self, basket: Row, state: str, message: str | None = None):
        changed = (basket["state"], basket.get("message")) != (state, message)
        basket.update(state=state, message=message, updated=utc_now())
        with self.db.connection(timeout=2) as conn:
            conn.execute(
                "UPDATE binance_usdm_execution SET state=?, payload=?, updated=? WHERE id=?",
                (state, json.dumps(basket), basket["updated"], basket["id"]),
            )
            if changed:
                self.accounts._audit(
                    conn,
                    "USD_M_BASKET_TRANSITION",
                    basket["account_id"],
                    basket_id=basket["id"],
                    symbol=basket["symbol"],
                    state=state,
                    message=message,
                )

    def reserve(self, account, session, basket):
        """Atomically reserve margin before an exchange request can create exposure."""
        account_id, signal = account["id"], basket["signal"]
        with self.lock, self.db.connection(timeout=2) as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_account = self.engine._account(account_id)
            current_risk = setting(conn, self.engine.key(account_id), {})
            if (
                not self._valid_session(current_account, current_risk, session)
                or basket["symbol"] not in session["contracts"]
                or signal["expires_ms"] <= ms()
            ):
                return False
            if conn.execute(
                "SELECT 1 FROM binance_usdm_execution WHERE account_id=? AND signal_id=?",
                (account_id, signal["id"]),
            ).fetchone():
                return False
            active = [
                json.loads(row[0])
                for row in conn.execute(
                    f"SELECT payload FROM binance_usdm_execution WHERE account_id=? AND {ACTIVE}",
                    (account_id,),
                )
            ]
            daily_limit = current_risk.get("max_daily_loss_usdt")
            if daily_limit is not None:
                performance = daily_performance(
                    setting(conn, "performance_binance:" + account_id, {}),
                    current_account["revision"],
                    ms(),
                )
                if performance is None or performance["has_other_assets"]:
                    raise PreflightError(
                        "The daily loss limit requires a fresh, complete USDT income snapshot."
                    )
                if decimal(performance["net_usdt"]) <= -decimal(daily_limit):
                    raise PreflightError("The configured account daily loss limit was reached.")
            drawdown_limit = current_risk.get("max_drawdown_percent")
            if drawdown_limit is not None:
                equity = decimal(basket["plan"]["account_equity_usdt"])
                peak = setting(conn, "binance_usdm_equity_peak:" + account_id, None)
                high = max(decimal(peak), equity) if peak is not None else equity
                if high > 0 and (high - equity) * 100 / high >= decimal(drawdown_limit):
                    raise PreflightError(
                        "The configured account equity drawdown limit was reached."
                    )
            cooldown = (
                current_risk.get("symbols", {}).get(basket["symbol"], {}).get("cooldown_seconds", 0)
            )
            if cooldown:
                closed = conn.execute(
                    """SELECT updated FROM binance_usdm_execution WHERE account_id=? AND state='CLOSED'
                    AND json_extract(payload,'$.symbol')=? ORDER BY updated DESC LIMIT 1""",
                    (account_id, basket["symbol"]),
                ).fetchone()
                if (
                    closed
                    and datetime.fromisoformat(closed[0]).timestamp() * 1000 + cooldown * 1000
                    > ms()
                ):
                    raise PreflightError(
                        "This contract is within its configured re-entry cooldown."
                    )
            if any(row.get("symbol") == basket["symbol"] for row in active):
                return False
            if len(active) >= current_risk.get("max_concurrent_baskets", 2):
                raise PreflightError("Account basket capacity is already reserved.")
            try:
                # Reserve the full original plan until closure. Exchange-reported
                # available margin may already reflect a fill, so this errs low.
                reserved = sum(
                    (decimal(row["plan"]["margin_reservation_usdt"]) for row in active), Decimal(0)
                )
                intended = decimal(basket["plan"]["margin_reservation_usdt"])
                budget = decimal(basket["plan"]["free_margin_budget_usdt"])
            except KeyError:
                raise PreflightError(
                    "An existing basket has no verified margin reservation."
                ) from None
            if not 0 < intended <= budget - reserved:
                raise PreflightError("Insufficient account margin after other basket reservations.")
            max_notional = current_risk.get("max_account_notional_usdt")
            if max_notional is not None:
                notional = sum(
                    (decimal(row["plan"]["notional_usdt"]) for row in active + [basket]), Decimal(0)
                )
                if notional > decimal(max_notional):
                    raise PreflightError("The shared account exposure cap is already reserved.")
            conn.execute(
                "INSERT INTO binance_usdm_execution VALUES(?,?,?,?,?,?)",
                (
                    basket["id"],
                    account_id,
                    signal["id"],
                    basket["state"],
                    json.dumps(basket),
                    utc_now(),
                ),
            )
            self.accounts._audit(
                conn,
                "USD_M_BASKET_RESERVED",
                account_id,
                basket_id=basket["id"],
                symbol=basket["symbol"],
                signal_id=signal["id"],
            )
            return True

    def submit_signal(self, account: Row, risk: Row, session: Row, signal: Row):
        account_id = account["id"]
        if (
            signal.get("source_department") != "AB"
            or not signal.get("source_a")
            or not signal.get("source_b")
        ):
            raise PreflightError("An approved A+B signal is required.")
        with self.db.read_connection() as conn:
            if conn.execute(
                "SELECT 1 FROM binance_usdm_execution WHERE account_id=? AND signal_id=?",
                (account_id, signal["id"]),
            ).fetchone():
                return
        report = self.engine.prepare(
            account_id,
            signal["symbol"],
            signal["source_department"],
            signal["id"],
            locked=True,
            reuse=False,
        )
        credential = self.engine.credentials(account)
        self._check_mode(credential)
        plan = report["plan"]
        signal = report["signal"]
        identifier = uuid4().hex
        prefix = "dtpf_" + identifier[:22]
        orders = plan.get("entry_orders")
        if orders is None:
            kind = plan.get("strategy", "LIMIT_IOC")
            orders = [
                {
                    "kind": kind,
                    "quantity": plan["quantity_per_entry"],
                    "price": plan["limit"] if kind != "MARKET" else None,
                }
            ] * plan["entry_count"]
        basket = {
            "id": identifier,
            "account_id": account_id,
            "environment": credential.environment,
            "symbol": signal["symbol"],
            "signal": signal,
            "plan": plan,
            "created": utc_now(),
            "state": "ARMING_STOP",
            "message": None,
            "stop_id": prefix + "_sl",
            "target_id": prefix + "_tp",
            "trail_id": prefix + "_tr",
            "exit_id": prefix + "_cl",
            "target_attempted": False,
            "trail_attempted": False,
            "exit_attempted": False,
            "entry_attempted": False,
            "position_quantity": "0",
            "seen_position": False,
            "flat_since_ms": None,
            "entries": [
                {**order, "id": f"{prefix}_e{index}", "state": "UNSENT", "filled": "0"}
                for index, order in enumerate(orders)
            ],
        }
        if not self.reserve(account, session, basket):
            return
        try:
            self.place_algo(basket, credential, "stop_id", "STOP_MARKET", plan["stop"])
        except ExchangeError as exc:
            if exc.exchange_code not in ORDER_REJECTED:
                raise
            message = "Binance rejected the protective stop. No entry was sent."
            self._save(basket, "NO_FILL", message)
            self.stop_symbol(account_id, basket["symbol"], message)
            return
        stop = self.algo(basket, credential, "stop_id")
        if not self.stop_is_active(basket, stop):
            self.stop_symbol(
                account_id,
                basket["symbol"],
                "The exchange did not confirm the protective stop. No entry was sent.",
            )
            self._save(basket, "RECOVERY_REQUIRED", "Verify the protective stop on Binance.")
            return
        basket["stop_id_seen"] = True
        self._save(basket, "ARMING_STOP")
        try:
            if self.position(basket, credential) != 0:
                raise PreflightError("Unexpected Futures exposure appeared before entry.")
            if not self.stop_is_active(basket, self.algo(basket, credential, "stop_id")):
                raise PreflightError("The protective stop changed before entry.")
            current = next(
                (row for row in self.engine.active_signals() if row["id"] == signal["id"]), None
            )
            if current is None or any(
                current.get(k) != signal.get(k) for k in ("side", "anchor", "stop", "target")
            ):
                self._save(basket, "CLEANUP", "The source signal changed before entry.")
                return

            if self.pending_entries(basket) or any(
                entry["kind"] == "MARKET" for entry in basket["entries"]
            ):
                self.engine.verify_market_quote(credential, plan)
            with self.lock:
                current_account = self.engine._account(account_id)
                current_risk = self.db.setting(self.engine.key(account_id), {})
                if (
                    not self._valid_session(current_account, current_risk, session)
                    or basket["symbol"] not in session["contracts"]
                    or min(signal["expires_ms"], current["expires_ms"]) <= ms()
                ):
                    self._save(
                        basket, "CLEANUP", "Signal expired or entries stopped before submission."
                    )
                    return
                pending = self.pending_entries(basket)
                if pending:
                    submitted = ms()
                    basket["pending_until_ms"] = min(
                        signal["expires_ms"],
                        current["expires_ms"],
                        submitted + plan["pending_limit_ttl_seconds"] * 1000,
                    )
                    # USD-M GTD requires a timestamp more than 600 seconds away.
                    for entry in pending:
                        entry["good_till_date"] = (submitted // 1000 + 620) * 1000
                basket["entry_attempted"] = True
                self._save(basket, "ENTRY_PENDING")
            batch = []
            for entry in basket["entries"]:
                request = {
                    "symbol": basket["symbol"],
                    "side": plan["side"],
                    "positionSide": "BOTH",
                    "quantity": entry["quantity"],
                    "newClientOrderId": entry["id"],
                    "type": "MARKET" if entry["kind"] == "MARKET" else "LIMIT",
                    "newOrderRespType": "RESULT",
                }
                if entry["kind"] != "MARKET":
                    request.update(timeInForce="IOC", price=entry["price"])
                if entry["kind"] == "LIMIT_GTD":
                    request.update(
                        timeInForce="GTD",
                        goodTillDate=entry["good_till_date"],
                        newOrderRespType="ACK",
                    )
                batch.append(request)
            response = self._signed(
                credential,
                "v1/batchOrders",
                5,
                method="POST",
                batchOrders=json.dumps(batch, separators=(",", ":")),
            )
            if not isinstance(response, list) or len(response) != len(basket["entries"]):
                raise ExchangeError("response")
            entries = {entry["id"]: entry for entry in basket["entries"]}
            for requested_entry, result in zip(basket["entries"], response):
                if isinstance(result, dict) and result.get("code") in ORDER_REJECTED:
                    requested_entry.update(state="REJECTED", rejection_code=result["code"])
                elif isinstance(result, dict) and result.get("clientOrderId") in entries:
                    self.accept_order(basket, entries[result["clientOrderId"]], result)
            self._save(basket, "ENTRY_PENDING")
        except (ExchangeError, PreflightError) as exc:
            if not basket["entry_attempted"]:
                self._save(basket, "CLEANUP", str(exc))
            else:
                self._save(
                    basket,
                    "RECOVERY_REQUIRED",
                    "Binance entry outcome uncertain. Checking original order IDs.",
                )
                self.stop_symbol(account_id, basket["symbol"], basket["message"])
            if isinstance(exc, ExchangeError) and exc.code in ACCOUNT_ERRORS:
                raise
        self.reconcile(basket, credential)

    @staticmethod
    def opposite(basket: Row) -> str:
        return "SELL" if basket["plan"]["side"] == "BUY" else "BUY"

    def place_algo(self, basket, credential, field, kind, trigger=None, quantity=None):
        params = {
            "algoType": "CONDITIONAL",
            "symbol": basket["symbol"],
            "side": self.opposite(basket),
            "positionSide": "BOTH",
            "type": kind,
            "clientAlgoId": basket[field],
            "workingType": "CONTRACT_PRICE",
        }
        if trigger is not None:
            params.update(triggerPrice=trigger, closePosition="true")
        else:
            params.update(
                quantity=quantity,
                reduceOnly="true",
                callbackRate=basket["plan"]["trailing_callback_percent"],
            )
        return self._signed(credential, "v1/algoOrder", 1, method="POST", **params)

    def algo(self, basket, credential, field) -> Row | None:
        try:
            order = object_row(
                self._signed(credential, "v1/algoOrder", 1, clientAlgoId=basket[field])
            )
        except ExchangeError as exc:
            if exc.code == "not_found":
                return None
            raise
        if (
            order.get("clientAlgoId") != basket[field]
            or order.get("symbol") != basket["symbol"]
            or order.get("side") != self.opposite(basket)
            or order.get("positionSide") != "BOTH"
        ):
            raise ExchangeError("response")
        return order

    @staticmethod
    def stop_is_active(basket: Row, order: Row | None) -> bool:
        return bool(
            order
            and order.get("algoStatus") == "NEW"
            and order.get("orderType") == "STOP_MARKET"
            and order.get("closePosition") is True
            and order.get("workingType") == "CONTRACT_PRICE"
            and decimal(order["triggerPrice"]) == decimal(basket["plan"]["stop"])
        )

    def position(self, basket, credential) -> Decimal:
        positions = rows(self._signed(credential, "v3/positionRisk", 5, symbol=basket["symbol"]))
        if len(positions) > 1 or any(
            row.get("symbol") != basket["symbol"] or row.get("positionSide") != "BOTH"
            for row in positions
        ):
            raise PreflightError(
                "Exchange position attribution is unsafe. Review the account in Binance."
            )
        if positions:
            position = positions[0]
            basket["exchange_position"] = {
                "entry_price": position.get("entryPrice"),
                "mark_price": position.get("markPrice"),
                "floating_pnl_usdt": position.get("unRealizedProfit"),
                "observed_at": utc_now(),
            }
        else:
            basket["exchange_position"] = None
        return decimal(positions[0]["positionAmt"]) if positions else Decimal(0)

    @staticmethod
    def accept_order(basket: Row, entry: Row, response):
        if not isinstance(response, dict) or response.get("clientOrderId") != entry["id"]:
            return
        if (
            response.get("symbol") != basket["symbol"]
            or response.get("positionSide") != "BOTH"
            or response.get("side") != basket["plan"]["side"]
            or not response.get("orderId")
        ):
            return
        quantity = decimal(entry.get("quantity", basket["plan"]["quantity_per_entry"]))
        if entry.get("kind") == "LIMIT_GTD" and (
            response.get("type") != "LIMIT"
            or response.get("timeInForce") != "GTD"
            or decimal(response.get("price")) != decimal(entry["price"])
            or decimal(response.get("origQty")) != quantity
        ):
            raise PreflightError("Binance returned different pending limit order parameters.")
        if (
            entry.get("exchange_order_id")
            and str(response["orderId"]) != entry["exchange_order_id"]
        ):
            raise PreflightError("Binance returned a different order ID for this entry.")
        qty = decimal(response.get("executedQty"))
        if not decimal(entry["filled"]) <= qty <= quantity:
            raise PreflightError("Binance reported an unexpected entry quantity.")
        status = response.get("status")
        if status == "FILLED" and qty != quantity or status == "REJECTED" and qty:
            raise PreflightError("Binance reported an inconsistent entry fill.")
        entry.update(
            state=status
            if status in ENTRY_TERMINAL or (entry.get("kind") == "LIMIT_GTD" and status in RESTING)
            else "PENDING",
            filled=format(qty, "f"),
            exchange_order_id=str(response["orderId"]),
        )

    def pending_cancel_reason(self, basket, credential, qty, filled, close_requested):
        account_id, symbol = basket["account_id"], basket["symbol"]
        stop = self.algo(basket, credential, "stop_id")
        target = self.algo(basket, credential, "target_id") if basket["target_attempted"] else None
        exit_started = (
            not self.stop_is_active(basket, stop)
            or target is not None
            and target.get("algoStatus") in {"TRIGGERING", "TRIGGERED", "FINISHED"}
            or basket["seen_position"]
            and not qty
        )
        if exit_started:
            basket["pending_exit_detected"] = True
            return "Protection or an exit changed."
        if close_requested or self.db.setting("binance_usdm_cancel_pending:" + basket["id"], False):
            return "Operator requested cancellation."
        risk = self.db.setting(self.engine.key(account_id), {})
        account = self.engine._account(account_id)
        with self.lock:
            session = self.sessions.get(account_id)
            if (
                not session
                or symbol not in session["contracts"]
                or not self._valid_session(account, risk, session)
            ):
                return "New entries are stopped or account settings changed."
        if ms() >= basket["pending_until_ms"]:
            return "Pending entry expired."
        if not any(row["id"] == basket["signal"]["id"] for row in self.engine.active_signals()):
            return "The confirmed source signal is no longer valid."
        if qty and (abs(qty) > filled or (qty > 0) != (basket["plan"]["side"] == "BUY")):
            return "Exchange position attribution needs review."
        return None

    def cancel_pending_entries(self, basket, credential, confirmed_ids, reason):
        # Persist cancellation intent before sending, including when it was triggered
        # by session invalidation or expiry and must survive another restart.
        basket["pending_cancel_reason"] = reason
        self._save(basket, "CANCELING_LIMITS", reason)
        for entry in self.pending_entries(basket):
            if entry["id"] not in confirmed_ids:
                continue
            try:
                response = self._signed(
                    credential,
                    "v1/order",
                    1,
                    method="DELETE",
                    symbol=basket["symbol"],
                    origClientOrderId=entry["id"],
                )
                self.accept_order(basket, entry, response)
            except ExchangeError as exc:
                if exc.code != "not_found" and exc.exchange_code != -2011:
                    raise
            self._save(basket, "CANCELING_LIMITS", reason)

    def reconcile(self, basket: Row, credential: FuturesCredentials):
        account_id = basket["account_id"]
        confirmed_resting = set()
        if basket["entry_attempted"]:
            for entry in basket["entries"]:
                if entry["state"] in ENTRY_TERMINAL:
                    continue
                try:
                    result = self._signed(
                        credential,
                        "v1/order",
                        1,
                        symbol=basket["symbol"],
                        origClientOrderId=entry["id"],
                    )
                    self.accept_order(basket, entry, result)
                    if (
                        entry.get("kind") == "LIMIT_GTD"
                        and entry["state"] in RESTING
                        and isinstance(result, dict)
                        and result.get("clientOrderId") == entry["id"]
                        and result.get("status") == entry["state"]
                    ):
                        confirmed_resting.add(entry["id"])
                except ExchangeError as exc:
                    if exc.code != "not_found":
                        raise
        qty = self.position(basket, credential)
        basket["position_quantity"] = format(qty, "f")
        close_requested = self.db.setting("binance_usdm_close:" + basket["id"], False)
        filled = sum((decimal(row["filled"]) for row in basket["entries"]), Decimal(0))
        pending = self.pending_entries(basket) if basket["entry_attempted"] else []
        if pending:
            reason = self.pending_cancel_reason(basket, credential, qty, filled, close_requested)
            reason = reason or basket.get("pending_cancel_reason")
            if reason:
                self.cancel_pending_entries(basket, credential, confirmed_resting, reason)
                # A cancellation can race with a fill. Get a new position after
                # confirmed terminal statuses before doing anything to protection.
                return
        unresolved = basket["entry_attempted"] and any(
            row["state"] not in ENTRY_TERMINAL and row["id"] not in confirmed_resting
            for row in basket["entries"]
        )
        if unresolved:
            self._save(
                basket,
                "RECOVERY_REQUIRED",
                "Awaiting final exchange status for one or more entry orders.",
            )
            self.stop_symbol(account_id, basket["symbol"], basket["message"])
            return
        if qty and (
            not filled or abs(qty) > filled or (qty > 0) != (basket["plan"]["side"] == "BUY")
        ):
            self._save(
                basket,
                "RECOVERY_REQUIRED",
                "Unexpected exposure. Verify positions and protection in Binance.",
            )
            self.stop_symbol(account_id, basket["symbol"], basket["message"])
            return
        if not qty:
            if pending:
                self._save(basket, "PENDING_LIMITS", "Waiting for resting Binance limit orders.")
                return
            if filled:
                # An order can report a fill before position risk reflects it.
                # Keep the stop until repeated flat snapshots and evidence of
                # observed ownership or a completed protective order.
                first = basket.get("flat_since_ms")
                if first is None or ms() - first < 4000:
                    if first is None:
                        basket["flat_since_ms"] = ms()
                    self._save(
                        basket, "VERIFY_FLAT", "Waiting for a second flat position snapshot."
                    )
                    return
                if not basket.get("seen_position"):
                    evidence = any(
                        (order := self.algo(basket, credential, field))
                        and order.get("algoStatus") == "FINISHED"
                        and int(order.get("actualOrderId") or 0) > 0
                        for field in ("stop_id", "target_id", "trail_id")
                        if field == "stop_id" or basket[field.removesuffix("_id") + "_attempted"]
                    )
                    if not evidence and not basket["exit_attempted"]:
                        self._save(
                            basket,
                            "RECOVERY_REQUIRED",
                            "Entry fill is confirmed. Waiting for exchange evidence of closure.",
                        )
                        self.stop_symbol(account_id, basket["symbol"], basket["message"])
                        return
                if basket["exit_attempted"] and not self.exit_terminal(basket, credential):
                    self._save(
                        basket, "RECOVERY_REQUIRED", "Waiting for final emergency reduction status."
                    )
                    return
            self.cleanup(basket, credential, "CLOSED" if filled else "NO_FILL")
            return
        basket["seen_position"] = True
        basket["flat_since_ms"] = None
        if close_requested or basket.get("pending_exit_detected"):
            self.emergency_reduce(
                basket,
                credential,
                qty,
                reason="OPERATOR" if close_requested else "PENDING_EXIT",
            )
            return
        stop = self.algo(basket, credential, "stop_id")
        if not self.stop_is_active(basket, stop):
            self.stop_symbol(
                account_id,
                basket["symbol"],
                "Protective stop is missing. Checking the emergency reduction.",
            )
            if stop and stop.get("algoStatus") in {"TRIGGERING", "TRIGGERED"}:
                self._save(
                    basket, "RECOVERY_REQUIRED", "Binance is processing the protective stop."
                )
                return
            self.emergency_reduce(basket, credential, qty)
            return
        if not basket["target_attempted"]:
            basket["target_attempted"] = True
            self._save(basket, "VERIFY_PROTECTION")
            self.place_algo(
                basket, credential, "target_id", "TAKE_PROFIT_MARKET", basket["plan"]["target"]
            )
        target = self.algo(basket, credential, "target_id")
        if (
            basket.get("pending_until_ms")
            and not pending
            and target
            and target.get("algoStatus") == "FINISHED"
            and int(target.get("actualOrderId") or 0) > 0
        ):
            self.emergency_reduce(basket, credential, qty, reason="PENDING_EXIT")
            return
        if not (
            target
            and target.get("algoStatus") == "NEW"
            and target.get("orderType") == "TAKE_PROFIT_MARKET"
            and target.get("closePosition") is True
            and target.get("workingType") == "CONTRACT_PRICE"
            and decimal(target.get("triggerPrice")) == decimal(basket["plan"]["target"])
        ):
            self._save(
                basket,
                "STOP_PROTECTED",
                "Fixed stop confirmed. Take-profit needs review in Binance.",
            )
            self.stop_symbol(account_id, basket["symbol"], basket["message"])
            return
        basket["target_id_seen"] = True
        if pending:
            self._save(
                basket,
                "PROTECTED_PENDING_LIMITS",
                "Fixed stop and target confirmed. Limits are resting.",
            )
            return
        if basket["plan"]["trailing_enabled"]:
            if not basket["trail_attempted"]:
                basket["trail_attempted"] = True
                self._save(basket, "VERIFY_PROTECTION")
                self.place_algo(
                    basket,
                    credential,
                    "trail_id",
                    "TRAILING_STOP_MARKET",
                    quantity=format(abs(qty), "f"),
                )
            trail = self.algo(basket, credential, "trail_id")
            if not (
                trail
                and trail.get("algoStatus") == "NEW"
                and trail.get("reduceOnly") is True
                and trail.get("orderType") == "TRAILING_STOP_MARKET"
                and 0 < decimal(trail.get("quantity")) <= abs(qty)
                and decimal(trail.get("callbackRate"))
                == decimal(basket["plan"]["trailing_callback_percent"])
            ):
                self._save(
                    basket,
                    "STOP_PROTECTED",
                    "Fixed stop confirmed. Trailing order needs review in Binance.",
                )
                self.stop_symbol(account_id, basket["symbol"], basket["message"])
                return
            basket["trail_id_seen"] = True
        self._save(basket, "PROTECTED")

    def cleanup(self, basket, credential, final):
        pending = False
        for field, attempted in (
            ("stop_id", True),
            ("target_id", basket["target_attempted"]),
            ("trail_id", basket["trail_attempted"]),
        ):
            if not attempted:
                continue
            order = self.algo(basket, credential, field)
            if order is None:
                # An unacknowledged create is never proof that an algo is absent.
                if not basket.get(field + "_seen"):
                    pending = True
                continue
            basket[field + "_seen"] = True
            if order.get("algoStatus") in ALGO_TERMINAL:
                continue
            pending = True
            self._save(basket, "CLEANUP")
            if order.get("algoStatus") == "NEW":
                self._signed(
                    credential, "v1/algoOrder", 1, method="DELETE", clientAlgoId=basket[field]
                )
        self._save(
            basket,
            "CLEANUP" if pending else final,
            "Waiting for Binance protection cleanup." if pending else None,
        )

    def emergency_reduce(self, basket, credential, qty, *, reason="PROTECTION_LOST"):
        if not basket["exit_attempted"]:
            basket["exit_attempted"] = True
            basket["exit_reason"] = reason
            self._save(basket, "RECOVERY_REQUIRED", "Reduce-only close order in progress.")
            self._signed(
                credential,
                "v1/order",
                1,
                method="POST",
                symbol=basket["symbol"],
                side=self.opposite(basket),
                type="MARKET",
                positionSide="BOTH",
                reduceOnly="true",
                newClientOrderId=basket["exit_id"],
                quantity=format(abs(qty), "f"),
                newOrderRespType="RESULT",
            )
        else:
            self.exit_terminal(basket, credential)
            self._save(
                basket,
                "RECOVERY_REQUIRED",
                "Verify the remaining exposure and tracked reduce-only order in Binance.",
            )

    def exit_terminal(self, basket, credential) -> bool:
        try:
            report = object_row(
                self._signed(
                    credential,
                    "v1/order",
                    1,
                    symbol=basket["symbol"],
                    origClientOrderId=basket["exit_id"],
                )
            )
        except ExchangeError as exc:
            if exc.code == "not_found":
                return False
            raise
        return (
            report.get("clientOrderId") == basket["exit_id"]
            and report.get("symbol") == basket["symbol"]
            and report.get("positionSide") == "BOTH"
            and report.get("side") == self.opposite(basket)
            and report.get("reduceOnly") is True
            and report.get("type") == "MARKET"
            and report.get("status") in ENTRY_TERMINAL
        )
