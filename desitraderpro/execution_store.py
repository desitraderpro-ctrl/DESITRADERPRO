"""Account-scoped consent and durable command journal. No broker calls here."""

import hashlib
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

from .db import utc_now

ADAPTER_VERSION = "mt5-python-execution-1"
DISARM_REASONS = frozenset({
    "EXECUTION_DISABLED", "STARTUP_DISARM", "GLOBAL_PAUSE",
    "ACCEPTANCE_COMPLETE_REAUTHORIZE", "WORKER_RECONNECT_DISARM", "CONNECTION_STATE_DISARM",
})
LIVE_DISCLOSURE = (
    "Live orders use real money and can lose capital. Slippage, gaps, outages and "
    "broker rejection can prevent execution at the requested price. Stop-loss orders "
    "do not guarantee a maximum loss. Authorize only the account identity shown here."
)


class ExecutionBlocked(ValueError):
    def __init__(self, code, reasons=None):
        super().__init__(code)
        self.code, self.reasons = code, reasons or [code]


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


class ExecutionStore:
    def __init__(self, db):
        self.db = db
        self._audit_lock = threading.Lock()
        self._audit_executor = None
        self._audit_future = None
        self._audit_result = None
        self._audit_checked_at = None
        self._audit_started = 0.0
        self._audit_error = None
        self._audit_closed = False

    def audit_verification(self):
        """Owned full-chain checks never block live status or verification requests."""
        with self._audit_lock:
            if self._audit_future is not None and self._audit_future.done():
                try:
                    self._audit_result = self._audit_future.result()
                    self._audit_error = None
                except (sqlite3.Error, OSError, ValueError):
                    self._audit_result = None
                    self._audit_error = "AUDIT_VERIFICATION_UNAVAILABLE"
                self._audit_checked_at = utc_now()
                self._audit_future = None
            if not self._audit_closed and self._audit_future is None and time.monotonic() - self._audit_started >= 5:
                if self._audit_executor is None:
                    self._audit_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="execution-audit")
                self._audit_future = self._audit_executor.submit(self.verify_chain)
                self._audit_started = time.monotonic()
            checking = self._audit_future is not None
            return {"audit_chain_valid": None if checking else self._audit_result,
                    "audit_check_status": "CHECKING" if checking else "ERROR" if self._audit_error else "COMPLETE",
                    "audit_checked_at_utc": self._audit_checked_at, "audit_check_error": self._audit_error}

    def close(self):
        self._audit_closed = True
        if self._audit_executor is not None:
            self._audit_executor.shutdown(wait=True, cancel_futures=True)

    def account(self, aid):
        account = next((a for a in self.db.accounts() if a["id"] == aid), None)
        if account is None:
            raise ExecutionBlocked("ACCOUNT_NOT_FOUND")
        return account

    @staticmethod
    def defaults():
        return {
            "authorized": False,
            "auto_enabled": False,
            "generation": 0,
            "verification": {},
            "identity_hash": None,
            "last_error": None,
            "last_execution_utc": None,
            "acceptance_running": False,
        }

    def _load(self, c, aid):
        row = c.execute(
            "SELECT payload FROM execution_controls WHERE account_id=?", (aid,)
        ).fetchone()
        return {**self.defaults(), **(json.loads(row[0]) if row else {})}

    @staticmethod
    def _save(c, aid, control):
        c.execute(
            "INSERT INTO execution_controls VALUES(?,?) ON CONFLICT(account_id) "
            "DO UPDATE SET payload=excluded.payload",
            (aid, json.dumps(control)),
        )

    def control(self, aid):
        with self.db.read_connection() as c:
            return self._load(c, aid)

    def event(self, aid, event, payload=None, command_id=None):
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            self._append_event(c, aid, event, payload, command_id)

    @staticmethod
    def _append_event(c, aid, event, payload=None, command_id=None):
        row = c.execute(
            "SELECT event_hash FROM execution_events ORDER BY sequence DESC LIMIT 1"
        ).fetchone()
        previous = row[0] if row else "0" * 64
        stamp, data = utc_now(), json.dumps(payload or {}, sort_keys=True, default=str)
        event_hash = digest([previous, aid, command_id, event, data, stamp])
        c.execute(
            "INSERT INTO execution_events(account_id,command_id,event,payload,created,previous_hash,event_hash) "
            "VALUES(?,?,?,?,?,?,?)",
            (aid, command_id, event, data, stamp, previous, event_hash),
        )

    def verify_chain(self):
        # A committed WAL snapshot covers the complete chain without waiting
        # behind broker/feed writes. Validation still checks every stored link.
        with self.db.read_connection() as c:
            rows = c.execute("SELECT * FROM execution_events ORDER BY sequence").fetchall()
        previous = "0" * 64
        for row in rows:
            if row["previous_hash"] != previous or row["event_hash"] != digest(
                [
                    previous,
                    row["account_id"],
                    row["command_id"],
                    row["event"],
                    row["payload"],
                    row["created"],
                ]
            ):
                return False
            previous = row["event_hash"]
        return True

    def verified(self, aid, verification, *, force=False):
        identity = digest(verification["identity"])
        with self.db.connection(timeout=.75) as c:
            c.execute("BEGIN IMMEDIATE")
            control = self._load(c, aid)
            prior = control["verification"]
            same = all(prior.get(key) == verification.get(key) for key in (
                "identity", "operational", "errors", "terminal_permission", "broker_permission", "adapter_version"))
            unsafe_control = not verification["operational"] and any(control.get(key) for key in (
                "authorized", "auto_enabled", "acceptance_running"))
            if not force and same and not unsafe_control and 0 <= verification.get("checked_epoch", 0)-prior.get("checked_epoch", 0) < 1:
                return identity  # Check under the writer reservation so concurrent consent cannot be missed.
            changed = control["identity_hash"] not in (None, identity)
            if changed or not verification["operational"]:
                invalidate = changed or control["verification"].get("operational") or any(control.get(key) for key in (
                    "authorized", "auto_enabled", "acceptance_running"))
                control.update(
                    authorized=False,
                    auto_enabled=False,
                    acceptance_running=False,
                    generation=control["generation"] + int(bool(invalidate)),
                )
            control.update(
                verification=verification,
                identity_hash=identity,
                last_error="ACCOUNT_IDENTITY_CHANGED" if changed else control["last_error"],
            )
            self._save(c, aid, control)
            if changed:
                self._append_event(c, aid, "IDENTITY_CHANGED_DISARMED")
        return identity

    def _disarm(self, c, aid, reason, revoke):
        control = self._load(c, aid)
        control.update(
            auto_enabled=False,
            acceptance_running=False,
            generation=control["generation"] + 1,
            last_error=reason,
        )
        if revoke:
            control["authorized"] = False
        self._save(c, aid, control)
        self._append_event(c, aid, reason, {"authorization_revoked": revoke})

    def disarm(self, aid, reason="EXECUTION_DISABLED", revoke=False):
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            self._disarm(c, aid, reason, revoke)

    def record_connection_event(self, aid, status, payload, *, error=False):
        # The account state, revoked authorization and audit must commit together.
        with self.db.connection(timeout=.75) as c:
            c.execute("BEGIN IMMEDIATE")
            if error or status not in ("CONNECTED_READ_ONLY", "LIVE_LOCKED"):
                reason = "WORKER_ERROR_DISARM" if error else "CONNECTION_STATE_DISARM"
                self._disarm(c, aid, reason, revoke=True)
            c.execute("UPDATE accounts SET status=? WHERE id=?", (status, aid))
            c.execute("INSERT INTO system_events VALUES(?,?,?,?,?,?,?)", (
                str(uuid4()), aid, None, "ERROR" if error else status,
                json.dumps(payload, default=str), utc_now(), None))

    def disarm_all(self, reason="STARTUP_DISARM", revoke=True):
        for account in self.db.accounts():
            self.disarm(account["id"], reason, revoke)
        if reason == "STARTUP_DISARM":
            with self.db.connection() as c:
                c.execute("UPDATE execution_commands SET state='UNKNOWN' WHERE state='SUBMITTING'")
                c.execute("UPDATE execution_commands SET state='EXPIRED' WHERE state IN ('QUEUED','VALIDATING')")

    def acceptance(self, broker):
        with self.db.read_connection() as c:
            rows = c.execute(
                "SELECT * FROM broker_acceptances WHERE broker=? AND adapter_version=? "
                "ORDER BY created DESC",
                (broker, ADAPTER_VERSION),
            ).fetchall()
        for row in rows:
            report = json.loads(row["report"])
            if (
                report.get("passed")
                and report.get("source") == "MT5_BROKER"
                and report.get("entry_deal")
                and report.get("close_deal")
            ):
                return {
                    "id": row["id"],
                    "demo_account_id": row["account_id"],
                    "server": row["server"],
                    "created": row["created"],
                    "report": report,
                }
        return None

    def record_acceptance(self, aid, report):
        verification = self.control(aid)["verification"]
        if verification["identity"]["mode"] != "DEMO" or not report.get("passed"):
            raise ExecutionBlocked("BROKER_DEMO_CONFIRMATION_REQUIRED")
        rid = str(uuid4())
        with self.db.connection() as c:
            c.execute(
                "INSERT INTO broker_acceptances VALUES(?,?,?,?,?,?,?)",
                (
                    rid,
                    aid,
                    verification["identity"]["broker"],
                    verification["identity"]["server"],
                    ADAPTER_VERSION,
                    json.dumps(report),
                    utc_now(),
                ),
            )
        self.event(aid, "BROKER_DEMO_ACCEPTANCE", report)
        return rid

    def authorize(
        self, aid, *, confirmed, identity_hash=None, live_disclosure=False, acceptance=False
    ):
        account, control = self.account(aid), self.control(aid)
        verification = control["verification"]
        if not confirmed:
            raise ExecutionBlocked("EXPLICIT_ACCOUNT_CONFIRMATION_REQUIRED")
        if not verification or not 0 <= time.time() - verification.get("checked_epoch", 0) <= 10:
            raise ExecutionBlocked("FRESH_EXECUTION_VERIFICATION_REQUIRED")
        if not verification.get("operational"):
            reasons = verification.get("errors") or ["EXECUTION_VERIFICATION_FAILED"]
            raise ExecutionBlocked(reasons[0], reasons)
        if self.db.setting("kill_switch", False):
            raise ExecutionBlocked("KILL_SWITCH_ACTIVE")
        if identity_hash != control["identity_hash"]:
            raise ExecutionBlocked("ACCOUNT_IDENTITY_CONFIRMATION_REQUIRED")
        if acceptance and account["mode"] != "DEMO":
            raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
        with self.db.connection(timeout=1.8) as c:
            c.execute("BEGIN IMMEDIATE")
            control = self._load(c, aid)
            if control["identity_hash"] != identity_hash:
                raise ExecutionBlocked("ACCOUNT_IDENTITY_CHANGED")
            if control["acceptance_running"]:
                raise ExecutionBlocked("DEMO_ACCEPTANCE_IN_PROGRESS")
            current = control["verification"]
            if not current.get("operational"):
                reasons = current.get("errors") or ["EXECUTION_VERIFICATION_FAILED"]
                raise ExecutionBlocked(reasons[0], reasons)
            if not 0 <= time.time() - current.get("checked_epoch", 0) <= 10:
                raise ExecutionBlocked("FRESH_EXECUTION_VERIFICATION_REQUIRED")
            control.update(
                authorized=True,
                auto_enabled=False,
                acceptance_running=acceptance,
                authorization_identity=identity_hash,
                authorized_at_utc=utc_now(),
                generation=control["generation"] + 1,
                last_error=None,
            )
            self._save(c, aid, control)
            self._append_event(
                c, aid, "DEMO_ACCEPTANCE_AUTHORIZED" if acceptance else "ACCOUNT_EXECUTION_AUTHORIZED",
                {"mode": account["mode"], "identity_hash": identity_hash, "live_disclosure": live_disclosure},
            )

    def toggle(self, aid, enabled, *, resume=False):
        control = self.control(aid)
        expected_generation = control["generation"]
        if enabled:
            self.gate(aid)
        with self.db.connection(timeout=1.8 if resume else None) as c:
            c.execute("BEGIN IMMEDIATE")
            control = self._load(c, aid)
            if enabled and control["generation"] != expected_generation:
                raise ExecutionBlocked("COMMAND_INVALIDATED")
            control.update(
                auto_enabled=enabled,
                generation=control["generation"] + 1,
                last_error=None if enabled else "EXECUTION_DISABLED",
            )
            self._save(c, aid, control)
            if enabled and resume:
                c.execute("INSERT INTO settings(key,value) VALUES('paused','false') "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
            self._append_event(c, aid, "AUTO_TRADING_ON" if enabled else "AUTO_TRADING_OFF")

    def gate(self, aid, *, automatic=False, reduction=False, acceptance=False, generation=None, paced=False):
        control = self.control(aid)
        if reduction:
            return control  # Still revalidates identity/permissions in the broker adapter.
        reasons = []
        if self.db.setting("kill_switch", False):
            reasons.append("KILL_SWITCH_ACTIVE")
        if automatic and self.db.setting("paused", True):
            reasons.append("GLOBAL_PAUSE")
        if not paced and (
            not control["authorized"]
            or control.get("authorization_identity") != control["identity_hash"]
        ):
            reasons.append("ACCOUNT_AUTHORIZATION_REQUIRED")
        verification = control["verification"]
        if (
            not verification.get("operational")
            or not 0 <= time.time() - verification.get("checked_epoch", 0) <= 10
        ):
            reasons.append("FRESH_EXECUTION_VERIFICATION_REQUIRED")
        if automatic and not control["auto_enabled"]:
            reasons.append("AUTO_TRADING_OFF")
        if generation is not None and generation != control["generation"]:
            reasons.append("COMMAND_INVALIDATED")
        mode = self.account(aid)["mode"]
        if acceptance:
            if mode != "DEMO" or not control["acceptance_running"]:
                reasons.append("DEMO_ACCEPTANCE_AUTHORIZATION_REQUIRED")
        elif control["acceptance_running"]:
            reasons.append("DEMO_ACCEPTANCE_IN_PROGRESS")
        if reasons:
            raise ExecutionBlocked(reasons[0], reasons)
        return control

    def submit(self, aid, action, payload, key, lifetime=5000):
        self.account(aid)
        request = {**payload, "generation": self.control(aid)["generation"]}
        rid = str(uuid4())
        # Duplicate identity is account-scoped, even when callers reuse a key across accounts.
        full_key = f"{aid}:{key}"
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(
                "SELECT * FROM execution_commands WHERE idempotency_key=?", (full_key,)
            ).fetchone()
            if old:
                old_payload = json.loads(old["payload"])
                if (
                    old["action"] != action
                    or {k: v for k, v in old_payload.items() if k != "generation"} != payload
                ):
                    raise ExecutionBlocked("IDEMPOTENCY_CONFLICT")
                return old["id"], False
            if payload.get("basket_id"):
                basket = c.execute("SELECT * FROM baskets WHERE id=? AND account_id=?",
                                   (payload["basket_id"], aid)).fetchone()
                if basket is None:
                    raise ExecutionBlocked("BASKET_NOT_FOUND")
                if action == "ENTRY" and basket["state"] not in ("ENTRY_PENDING", "LAYER_PENDING"):
                    raise ExecutionBlocked("BASKET_NOT_ACCEPTING_ENTRIES")
            c.execute(
                "INSERT INTO execution_commands(id,account_id,action,state,payload,created,expires_ms,idempotency_key) "
                "VALUES(?,?,?,'QUEUED',?,?,?,?)",
                (
                    rid,
                    aid,
                    action,
                    json.dumps(request),
                    utc_now(),
                    int(time.time() * 1000) + lifetime,
                    full_key,
                ),
            )
            if payload.get("basket_id"):
                c.execute("INSERT INTO basket_commands VALUES(?,?)", (rid, payload["basket_id"]))
        self.event(aid, "COMMAND_QUEUED", {"action": action}, rid)
        return rid, True

    def command(self, rid):
        with self.db.read_connection() as c:
            row = c.execute("SELECT * FROM execution_commands WHERE id=?", (rid,)).fetchone()
        if row is None:
            raise ExecutionBlocked("COMMAND_NOT_FOUND")
        return {
            **dict(row),
            "payload": json.loads(row["payload"]),
            "result": json.loads(row["result"]),
        }

    def claim(self, rid, aid):
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT * FROM execution_commands WHERE id=? AND account_id=?", (rid, aid)
            ).fetchone()
            if not row or row["state"] != "QUEUED":
                return None
            c.execute("UPDATE execution_commands SET state='VALIDATING' WHERE id=?", (rid,))
        return self.command(rid)

    def finish(self, rid, state, result, *, expected_state=None):
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT account_id,state FROM execution_commands WHERE id=?", (rid,)).fetchone()
            if row is None:
                raise ExecutionBlocked("COMMAND_NOT_FOUND")
            if expected_state is not None and row["state"] != expected_state:
                return False
            aid = row["account_id"]
            c.execute(
                "UPDATE execution_commands SET state=?,result=? WHERE id=?",
                (state, json.dumps(result, default=str), rid),
            )
            self._append_event(c, aid, state, result, rid)
            if result.get("deal"):
                control = self._load(c, aid)
                control["last_execution_utc"] = utc_now()
                self._save(c, aid, control)
        return True

    @contextmanager
    def submission_guard(self, aid, rid, payload, reduction=False):
        # Cross-process serialization: OFF/kill responses are barriers against new submissions.
        # An order already submitted to the broker cannot be recalled by switching OFF.
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            self.gate(
                aid,
                automatic=payload.get("automatic", False),
                reduction=reduction,
                acceptance=payload.get("acceptance", False),
                generation=payload.get("generation"),
            )
            if time.time() * 1000 > self.command(rid)["expires_ms"]:
                raise ExecutionBlocked("COMMAND_EXPIRED")
            if payload.get("basket_id") and not reduction:
                b = c.execute("SELECT state FROM baskets WHERE id=? AND account_id=?",
                              (payload["basket_id"], aid)).fetchone()
                if b is None or b[0] in ("EXIT_PENDING", "PARTIALLY_CLOSED", "CLOSED", "RECOVERY_REQUIRED", "ERROR"):
                    raise ExecutionBlocked("BASKET_NOT_ACCEPTING_ENTRIES")
            yield

    def checkpoint(self, rid):
        # Commit before the vendor call, so process death retains an uncertain submission.
        with self.db.connection() as c:
            c.execute("UPDATE execution_commands SET state='SUBMITTING' WHERE id=?", (rid,))

    def admit_live_basket(self, aid, rid, payload, reduction=False):
        """Commit the irreversible submission intent before releasing the database writer."""
        from .basket.live import STRATEGY, check_entry_controls

        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            command = c.execute(
                "SELECT state,expires_ms FROM execution_commands WHERE id=? AND account_id=?",
                (rid, aid),
            ).fetchone()
            if command is None or command["state"] != "VALIDATING" or time.time()*1000 >= command["expires_ms"]:
                raise ExecutionBlocked("COMMAND_EXPIRED_OR_INVALIDATED")
            basket = c.execute(
                "SELECT * FROM baskets WHERE id=? AND account_id=? AND strategy IN (?,'DEPARTMENT_AB')",
                (payload.get("basket_id"), aid, STRATEGY),
            ).fetchone()
            if basket is None or basket["state"] == "CLOSED":
                raise ExecutionBlocked("BASKET_NOT_FOUND_OR_CLOSED")
            basket = {**dict(basket), "payload": json.loads(basket["payload"])}
            paced = basket["strategy"] == STRATEGY and bool(basket["payload"]["live_config"].get("execution_mode"))
            if payload.get("micro_profit_position"):
                if basket["strategy"] != STRATEGY or basket["state"] not in ("ENTRY_PENDING", "ACTIVE", "MANAGING"):
                    raise ExecutionBlocked("MICRO_PROFIT_BASKET_UNAVAILABLE")
                if c.execute(
                    "SELECT 1 FROM execution_commands WHERE account_id=? AND id!=? AND action IN ('CLOSE','MODIFY') "
                    "AND state IN ('QUEUED','VALIDATING','SUBMITTING','UNKNOWN','PENDING') "
                    "AND json_extract(payload,'$.ticket')=? LIMIT 1", (aid, rid, payload["ticket"]),
                ).fetchone():
                    raise ExecutionBlocked("POSITION_REDUCTION_PENDING")
            self.gate(aid, reduction=reduction, generation=payload.get("generation"), paced=paced)
            if not reduction:
                check_entry_controls(c, basket)
                if paced:
                    from .basket.live import ms, put_setting, setting

                    key = "basket_last_submission:" + aid
                    now = ms()
                    if now < setting(c, key, 0) + basket["payload"]["live_config"]["entry_interval_ms"]:
                        raise ExecutionBlocked("ENTRY_INTERVAL_PENDING")
                    put_setting(c, key, now)
            c.execute("UPDATE execution_commands SET state='SUBMITTING' WHERE id=?", (rid,))

    def audit_events(self, aid):
        with self.db.read_connection() as c:
            rows = c.execute(
                "SELECT * FROM execution_events WHERE account_id=? ORDER BY sequence DESC LIMIT 100",
                (aid,),
            ).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def status(self, aid, *, account=None):
        account = self.account(aid) if account is None else account
        control = self.control(aid)
        v = control["verification"]
        verification_age = time.time() - v.get("checked_epoch", 0)
        fresh = 0 <= verification_age <= 10
        evidence = self.acceptance(v.get("identity", {}).get("broker", ""))
        if self.db.setting("kill_switch", False):
            state = "KILL_SWITCH_ACTIVE"
        elif account["status"] not in ("CONNECTED_READ_ONLY", "LIVE_LOCKED"):
            state = "DISCONNECTED"
        elif not v:
            state = "BRIDGE_VERIFICATION_REQUIRED"
        elif not fresh:
            state = "VERIFICATION_EXPIRED"
        elif not v.get("operational"):
            permission_only = bool(v.get("errors")) and set(v["errors"]) <= {
                "MT5_ALGO_TRADING_DISABLED", "MT5_EXTERNAL_PYTHON_TRADING_DISABLED", "BROKER_EXPERT_TRADING_DISABLED"}
            state = "EXECUTION_DISABLED" if permission_only and not control["auto_enabled"] else (
                "EXECUTION_ERROR" if v.get("errors") else "CONNECTED_READ_ONLY")
        elif control["acceptance_running"]:
            state = "CONNECTED_EXECUTION_PENDING"
        elif control["last_error"] and control["last_error"] not in DISARM_REASONS:
            state = "EXECUTION_ERROR"
        elif not control["authorized"]:
            state = (
                "LIVE_AUTHORIZATION_REQUIRED"
                if account["mode"] == "LIVE"
                else "CONNECTED_READ_ONLY"
            )
        elif control["auto_enabled"] and not self.db.setting("paused", True):
            state = account["mode"] + "_EXECUTION_ACTIVE"
        elif control["last_error"] == "EXECUTION_DISABLED":
            state = "EXECUTION_DISABLED"
        else:
            state = account["mode"] + "_EXECUTION_READY"
        return {
            "account_id": aid,
            "state": state,
            "mode": account["mode"],
            "broker": account["broker"],
            "login": account["login"],
            "server": account["server"],
            **control,
            "disarm_reason": control["last_error"] if control["last_error"] in DISARM_REASONS else None,
            "auto_operational": state.endswith("_EXECUTION_ACTIVE"),
            "verification_fresh": fresh,
            "verification_age_seconds": round(verification_age, 2) if v else None,
            "broker_acceptance": {
                k: evidence[k] for k in ("id", "demo_account_id", "server", "created")
            }
            if evidence
            else None,
            "live_disclosure": LIVE_DISCLOSURE,
            "risk": account["risk"],
        }

    def commands(self, aid):
        # Display polling must not serialize 100 individual reads behind feed writes.
        with self.db.read_connection() as c:
            rows = c.execute(
                "SELECT * FROM execution_commands WHERE account_id=? ORDER BY created DESC LIMIT 100",
                (aid,),
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"]),
                 "result": json.loads(row["result"])} for row in rows]

    def has_commands_to_recover(self, aid):
        with self.db.read_connection() as c:
            return c.execute(
                "SELECT 1 FROM execution_commands WHERE account_id=? AND "
                "(state IN ('UNKNOWN','PENDING','PARTIALLY_FILLED') OR "
                "(state IN ('SUBMITTING','VALIDATING') AND json_extract(payload,'$.basket_live')=1)) LIMIT 1",
                (aid,),
            ).fetchone() is not None

    def unresolved_commands(self, aid):
        # Safety and broker reconciliation must not inherit the UI's 100-row limit.
        with self.db.read_connection() as c:
            rows = c.execute(
                "SELECT * FROM execution_commands WHERE account_id=? "
                "AND state IN ('UNKNOWN','PENDING','PARTIALLY_FILLED') ORDER BY created",
                (aid,),
            ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload"]),
                 "result": json.loads(row["result"])} for row in rows]


def duplicate_integrity_error(exc):
    return isinstance(exc, sqlite3.IntegrityError)
