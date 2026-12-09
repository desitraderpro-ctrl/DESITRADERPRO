"""Department C fan-out and isolated MT5 basket management."""

import hashlib
import json
import logging
import math
import sqlite3
import threading
import time
from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from ..db import DatabaseWriteBusy, utc_now
from ..department_c.scalp_plans import align_broker_levels
from ..execution_store import ExecutionBlocked
from ..models import RiskProfile, StrictModel
from .capture import EPS, entry_ledger, mark_ledger, partial_volume, reached
from .capture import enabled as capture_enabled
from .profit import estimated_close_net

GLOBAL_KEY = "basket_live_global"
DEMO_GLOBAL_KEY = "basket_demo_global"
BasketMode = Literal["LIVE", "DEMO"]
STRATEGY = "DEPARTMENT_C"
UNRESOLVED = {"QUEUED", "VALIDATING", "SUBMITTING", "UNKNOWN", "PENDING"}
DISPATCH_WRITE_TIMEOUT = 0.15
ORDER_CANDIDATE_BLOCKERS = {
    "SIGNAL_UNAVAILABLE_OR_EXPIRED", "DEPARTMENT_C_DISABLED", "SIGNAL_EXPIRED_OR_FEED_STALE",
    "SIGNAL_AUDIT_UNAVAILABLE", "SIGNAL_ACCOUNT_SESSION_CHANGED", "SPREAD_LIMIT",
    "ABNORMAL_MT5_PRICE_JUMP",
}
log = logging.getLogger(__name__)
CAPTURE_SETTINGS = ("micro_profit_enabled", "micro_profit_min_net", "individual_targets",
                    "basket_profit_enabled", "profit_target", "partial_profit_enabled")


class LiveAccountSettings(StrictModel):
    enabled: bool = False
    broker_symbol: str = Field(default="", max_length=40, pattern=r"^[a-zA-Z0-9_.#-]*$")
    risk_percent: float = 0.5
    risk_basis: Literal["EQUITY", "BALANCE"] = "EQUITY"
    trades_per_signal: int = Field(default=5, ge=2, le=25)
    execution_mode: Literal["MEDIUM", "AGGRESSIVE"] | None = None
    individual_lot: float = Field(default=0.01, gt=0, le=1000)
    market_enabled: bool = True
    limit_enabled: bool = False
    limit_entry_count: int = Field(default=1, ge=1, le=24)
    market_leg_lot: float | None = Field(default=None, gt=0, le=1000)
    limit_leg_lot: float = Field(default=0.01, gt=0, le=1000)
    max_intended_lots: float | None = Field(default=None, gt=0, le=25000)
    limit_expiry_seconds: int = Field(default=60, ge=1, le=3600)
    min_entries: int = Field(default=2, ge=2, le=25)
    entry_interval_ms: int = Field(default=750, ge=1, le=60000)
    stop_distance: float | None = Field(default=None, gt=0, le=100000)
    target_distance: float | None = Field(default=None, gt=0, le=100000)
    trail_existing: bool = False
    micro_profit_enabled: bool = True
    micro_profit_min_net: float = Field(default=0.01, gt=0, le=1000000)
    individual_targets: list[float | None] = Field(default_factory=list, max_length=25)
    basket_profit_enabled: bool = True
    partial_profit_enabled: bool = True
    capture_existing: bool = False
    intelligent_stop: bool = False
    tight_stop: bool = False
    stop_min_distance: float = Field(default=0.35, gt=0, le=10000)
    stop_max_distance: float = Field(default=3, gt=0, le=10000)
    trailing_activation_net: float | None = Field(default=None, gt=0, le=1000000)
    trailing_min_locked_net: float = Field(default=0, ge=0, le=1000000)
    trailing_atr_multiplier: float = Field(default=0, ge=0, le=10)
    minimum_lot_policy: Literal["REJECT", "REDUCE"] = "REJECT"
    max_active_baskets: int = Field(default=1, ge=1, le=25)
    max_exposure_units: float = Field(default=10, gt=0, le=1000000)
    profit_target: float = Field(default=0.5, gt=0, le=1000000)
    max_loss: float = Field(default=10, gt=0, le=1000000)
    max_holding_seconds: int = Field(default=900, ge=10, le=604800)
    min_margin_level: float = Field(default=150, ge=100, le=10000)
    exit_on_spread_breach: bool = False
    trailing_enabled: bool = False
    trailing_activation: float = Field(default=1, gt=0, le=10000)
    trailing_distance: float = Field(default=0.5, gt=0, le=10000)
    trailing_min_change: float = Field(default=0.05, gt=0, le=1000)
    trailing_interval_seconds: int = Field(default=2, ge=1, le=300)
    confirmed: bool = False

    @model_validator(mode="before")
    @classmethod
    def preset_defaults(cls, value):
        if isinstance(value, dict) and value.get("execution_mode") in ("MEDIUM", "AGGRESSIVE"):
            aggressive = value["execution_mode"] == "AGGRESSIVE"
            return {"trades_per_signal": 5,
                    "entry_interval_ms": 250 if aggressive else 750, **value}
        return value

    @model_validator(mode="after")
    def check_entries(self):
        if self.execution_mode and self.min_entries > self.trades_per_signal:
            raise ValueError("Minimum entries must fit the configured maximum")
        if self.limit_enabled and not self.execution_mode:
            raise ValueError("Select an execution preset to use the pending Limit leg")
        if self.limit_enabled and self.market_enabled and self.limit_entry_count >= self.trades_per_signal:
            raise ValueError("Leave at least one entry for the Market leg")
        if self.stop_min_distance > self.stop_max_distance:
            raise ValueError("Minimum stop distance must not exceed the maximum")
        if len(self.individual_targets) > self.trades_per_signal or any(
            target is not None and not 0 < target <= 1000000 for target in self.individual_targets
        ):
            raise ValueError("Set a positive profit target for each configured entry")
        return self

    @field_validator("risk_percent")
    @classmethod
    def valid_risk(cls, value: float) -> float:
        if value not in (0.25, 0.5, 1.0, 1.5, 2.0):
            raise ValueError("Choose one of the supported basket risk percentages")
        return value


class LiveGlobalSettings(StrictModel):
    enabled: bool = False
    max_exposure_units: float = Field(default=100, gt=0, le=10000000)
    confirmed: bool = False


def ms() -> int:
    return int(time.time() * 1000)


def global_key(mode: BasketMode) -> str:
    return {"LIVE": GLOBAL_KEY, "DEMO": DEMO_GLOBAL_KEY}[mode]


def account_key(aid: str, mode: BasketMode = "LIVE") -> str:
    return f"basket_{mode.lower()}_account:{aid}"


def setting(connection, key, default):
    row = connection.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put_setting(connection, key, value):
    connection.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))


def configure(db, key, config):
    if isinstance(config, LiveAccountSettings) and not config.execution_mode and config.trades_per_signal > 5:
        raise ExecutionBlocked("LEGACY_BASKET_ENTRY_COUNT_LIMIT")
    with db.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        old = setting(connection, key, {})
        if not old and key not in (GLOBAL_KEY, DEMO_GLOBAL_KEY) and connection.execute(
            "SELECT count(*) FROM settings WHERE key GLOB ?", (key.partition(":")[0] + ":*",)
        ).fetchone()[0] >= 100:
            raise ExecutionBlocked("BASKET_ACCOUNT_CONFIGURATION_LIMIT")
        saved = config.model_dump(mode="json", exclude={"confirmed"})
        if config.enabled and not config.confirmed:
            reason = "EXPLICIT_DEMO_BASKET_CONFIRMATION_REQUIRED" if key.startswith("basket_demo_") else "EXPLICIT_LIVE_BASKET_CONFIRMATION_REQUIRED"
            raise ExecutionBlocked(reason)
        saved["revision"] = old.get("revision", 0) + 1
        saved["changed_ms"] = ms()
        if isinstance(config, LiveAccountSettings):
            unchanged_route = (old.get("enabled") == saved["enabled"] and
                               old.get("broker_symbol") == saved["broker_symbol"] and
                               old.get("market_enabled", True) == saved["market_enabled"] and
                               old.get("limit_enabled", False) == saved["limit_enabled"])
            saved["route_revision"] = old.get("route_revision", old.get("revision", 0)) if unchanged_route else saved["revision"]
            saved["enrolled_ms"] = old.get("enrolled_ms", old.get("changed_ms", 0)) if unchanged_route else saved["changed_ms"]
        put_setting(connection, key, saved)
    return saved


def disarm(db):
    with db.connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for key in (GLOBAL_KEY, DEMO_GLOBAL_KEY):
            prior = setting(connection, key, {})
            prior.update(enabled=False, revision=prior.get("revision", 0) + 1)
            put_setting(connection, key, prior)


def managed_accounts(db):
    with db.read_connection() as connection:
        return {row[0] for row in connection.execute(
            "SELECT b.account_id FROM baskets b JOIN basket_live_jobs j ON b.id=j.basket_id "
            "WHERE b.state!='CLOSED' UNION SELECT a.id FROM accounts a JOIN settings s "
            "ON s.key='basket_'||lower(a.mode)||'_account:'||a.id AND json_extract(s.value,'$.enabled')=1"
        )}


def report(db, department_status, distributor_error):
    now = ms()
    with db.read_connection() as c:
        c.execute("BEGIN")
        settings = {key: json.loads(value) for key, value in c.execute(
            "SELECT key,value FROM settings WHERE key IN (?,?,?,?,?)",
            (GLOBAL_KEY, DEMO_GLOBAL_KEY, "kill_switch", "mt5_symbol_aliases", "quote_cache"),
        ).fetchall()}
        defaults = LiveGlobalSettings().model_dump(exclude={"confirmed"})
        global_config = {**defaults, **settings.get(GLOBAL_KEY, {})}
        demo_global = {**defaults, **settings.get(DEMO_GLOBAL_KEY, {})}
        kill = settings.get("kill_switch", False)
        aliases = settings.get("mt5_symbol_aliases", {})
        quotes = settings.get("quote_cache", {})
        accounts = []
        for row in c.execute(
            "SELECT a.id,a.mode,a.login,a.nickname,a.status,a.snapshot,b.name,s.value,ec.payload,a.server "
            "FROM accounts a JOIN brokers b ON a.broker_id=b.id "
            "LEFT JOIN settings s ON s.key='basket_'||lower(a.mode)||'_account:'||a.id "
            "LEFT JOIN execution_controls ec ON a.id=ec.account_id "
            "WHERE a.status!='CREDENTIALS_REVOKED' ORDER BY a.nickname LIMIT 100"
        ):
            aid, mode, login, nickname, connection, snapshot, broker, saved, control, server = row
            account_defaults = LiveAccountSettings()
            cfg = {**account_defaults.model_dump(exclude={"confirmed"}), **json.loads(saved or "{}")}
            state = json.loads(control or "{}")
            verification = state.get("verification") or {}
            ready = connection in ("CONNECTED_READ_ONLY", "LIVE_LOCKED")
            actual = json.loads(snapshot or "{}").get("account") or {}
            mapped = cfg["broker_symbol"] or aliases.get(aid, {}).get("XAUUSD", {}).get("symbol")
            reasons = list(verification.get("errors") or [])
            if not mapped:
                reasons.append("SYMBOL_UNAVAILABLE")
            margin_mode = actual.get("margin_mode")
            if margin_mode is not None and margin_mode != 2:
                if margin_mode not in (0, 1) or not cfg["execution_mode"]:
                    reasons.append("HEDGING_ACCOUNT_REQUIRED")
            if not ready:
                reasons.append("CONNECTION_LOST")
            if not verification.get("operational") or not 0 <= now/1000-verification.get("checked_epoch", 0) <= 10:
                reasons.append("FRESH_EXECUTION_VERIFICATION_REQUIRED")
            if not cfg.get("execution_mode") and (
                not state.get("authorized") or state.get("authorization_identity") != state.get("identity_hash")
            ):
                reasons.append("ACCOUNT_AUTHORIZATION_REQUIRED")
            if state.get("acceptance_running"):
                reasons.append("DEMO_ACCEPTANCE_IN_PROGRESS")
            if verification.get("operational") and verification.get("identity", {}).get("mode") != mode:
                reasons.append("ACCOUNT_MODE_MISMATCH")
            accounts.append(dict(id=aid, mode=mode, login=login, nickname=nickname, broker=broker,
                                 connection=connection, connected=ready, reasons=reasons,
                                 balance=actual.get("balance"), equity=actual.get("equity"),
                                 currency=actual.get("currency"), mapped_symbol=mapped, config=cfg, server=server,
                                 free_margin=actual.get("margin_free"), quote=quotes.get(f"{aid}:{mapped}"),
                                 execution_ready=ready and not reasons, margin_mode=margin_mode))
        # Load recent baskets and command results in batches instead of
        # scheduling a separate database query for every signal and basket.
        recent = (
            "SELECT source_key,payload FROM basket_live_signals WHERE signal_id NOT GLOB 'AB-*' "
            "ORDER BY received_ms DESC,rowid LIMIT 20"
        )
        recent_signals = c.execute(recent).fetchall()
        recent_baskets = defaultdict(list)
        for row in c.execute(
            f"WITH recent AS ({recent}) "
            "SELECT j.source_key,b.id,b.account_id,b.symbol,b.state,b.payload,j.reserved_units "
            "FROM recent s JOIN basket_live_jobs j ON s.source_key=j.source_key "
            "JOIN baskets b ON b.id=j.basket_id ORDER BY j.account_id"
        ).fetchall():
            recent_baskets[row["source_key"]].append(row)
        entry_commands = defaultdict(list)
        for command in c.execute(
            f"WITH recent AS ({recent}) "
            "SELECT j.basket_id,e.id,e.state,e.payload,e.result,e.created FROM recent s "
            "JOIN basket_live_jobs j ON s.source_key=j.source_key "
            "JOIN basket_commands bc ON bc.basket_id=j.basket_id "
            "JOIN execution_commands e ON e.id=bc.command_id "
            "WHERE e.action='ENTRY' ORDER BY bc.rowid"
        ).fetchall():
            entry_commands[command["basket_id"]].append(command)
        signals = []
        for signal in recent_signals:
            baskets = []
            for row in recent_baskets.get(signal["source_key"], ()):
                p = json.loads(row["payload"])
                entries = {slot["id"]: dict(slot) for slot in p["entries"]}
                for command in entry_commands.get(row["id"], ()):
                    slot = entries[json.loads(command["payload"])["basket_execution_id"]]
                    result = json.loads(command["result"])
                    slot.update(command_id=command["id"], state=command["state"], created=command["created"],
                                **{key: result.get(key) for key in (
                                    "broker_confirmed", "order", "deal", "retcode", "reason",
                                    "filled_volume", "broker_comment", "broker_response_ms", "latency_ms",
                                    "position_id", "pending_remainder_state")})
                    if result.get("request"):
                        slot.update(price=result["request"].get("price"), stop_loss=result["request"].get("sl"),
                                    take_profit=result["request"].get("tp"))
                baskets.append({**{key: row[key] for key in ("id", "account_id", "symbol", "state", "reserved_units")},
                                "entries": list(entries.values()), "net_pnl": p.get("metrics", {}).get("net_pnl"),
                                "execution_mode": p["live_config"].get("execution_mode"),
                                "executed_volume": sum(float(d["volume"]) for d in p.get("broker_confirmed_deals", [])
                                                       if d.get("entry") == 0 and d.get("type") in (0, 1)),
                                "average_entry": p.get("metrics", {}).get("weighted_entry"),
                                "realized_pnl": p.get("capture_profit", {}).get("realized_net", p.get("realized_pnl")),
                                "capture_profit": p.get("capture_profit"),
                                "profit_target": p["live_config"].get("profit_target")
                                    if p["live_config"].get("basket_profit_enabled") else None,
                                "reason": p.get("last_error") or p.get("exit_reason") or p.get("waiting_reason"),
                                "worker_started_ms": p.get("worker_started_ms"),
                                "distributed_ms": p.get("distributed_ms")})
            signals.append({**json.loads(signal["payload"]), "baskets": baskets})
        positions = []
        pending_limits = []
        last_cancel: dict[str, dict[int, str]] = defaultdict(dict)
        active_profit_baskets = []
        active = 0
        by_account = {a["id"]: a for a in accounts}
        stop_changes: dict[str, dict[int | None, tuple[float | str | None, str]]] = defaultdict(dict)
        for cmd in c.execute(
            "SELECT b.id,e.payload,e.state FROM baskets b "
            "JOIN basket_commands bc ON bc.basket_id=b.id "
            "JOIN execution_commands e ON bc.command_id=e.id "
            "WHERE b.strategy=? AND b.state!='CLOSED' AND e.action='MODIFY' ORDER BY bc.rowid",
            (STRATEGY,),
        ).fetchall():
            change = json.loads(cmd["payload"])
            stop_changes[cmd["id"]][change.get("ticket")] = (change.get("stop_loss"), cmd["state"])
        latest_close = {}
        for cmd in c.execute(
            "SELECT b.id,e.payload,e.state,e.result,e.action FROM baskets b "
            "JOIN basket_commands bc ON bc.basket_id=b.id "
            "JOIN execution_commands e ON e.id=bc.command_id "
            "WHERE b.strategy=? AND b.state!='CLOSED' AND e.action IN ('CLOSE','CANCEL') ORDER BY bc.rowid",
            (STRATEGY,),
        ):
            if cmd["action"] == "CANCEL":
                last_cancel[cmd["id"]][json.loads(cmd["payload"]).get("ticket")] = cmd["state"]
                continue
            result = json.loads(cmd["result"])
            latest_close[cmd["id"]] = dict(
                state=cmd["state"], broker_confirmed=result.get("broker_confirmed", False),
                latency_ms=result.get("detection_to_confirmation_ms"),
                acknowledgement_ms=result.get("broker_response_ms") if result.get("retcode") is not None else None,
                dispatch_ms=result.get("detection_to_send_ms"), evaluation_ms=result.get("capture_evaluation_ms"),
                reason=result.get("reason"),
            )
        for bid, aid, symbol, state, body in c.execute(
            "SELECT id,account_id,symbol,state,payload FROM baskets WHERE strategy=? AND state!='CLOSED'", (STRATEGY,)
        ).fetchall():
            active += 1
            p = json.loads(body)
            account = by_account.get(aid)
            if not account:
                continue
            for order in p.get("pending_orders", []):
                if order.get("type") in (2, 3):  # MT5 ORDER_TYPE_BUY_LIMIT / SELL_LIMIT
                    pending_limits.append({**order, "account_id": aid, "basket_id": bid,
                                           "cancel_state": last_cancel[bid].get(order["ticket"])})
            current = account["config"]
            trailing = current if current.get("trail_existing") else p["live_config"]
            quote = account["quote"] or {}
            changes = stop_changes.get(bid, {})
            snapshot = p.get("capture_profit")
            if snapshot or p.get("capture_error"):
                config = p["live_config"]
                if current.get("capture_existing"):
                    config = {**config, **{key: current[key] for key in CAPTURE_SETTINGS}}
                active_profit_baskets.append(dict(
                    id=bid, account_id=aid, symbol=symbol, state=state, capture_profit=snapshot,
                    reason=p.get("capture_error") or p.get("exit_reason"), close=latest_close.get(bid),
                    profit_target=config.get("profit_target") if config.get("basket_profit_enabled") else None,
                    trailing_enabled=bool(current["trailing_enabled"] and trailing.get("trailing_enabled")),
                ))
            for pos in p.get("positions", []):
                buy = pos["type"] == 0
                price = quote.get("bid" if buy else "ask") if symbol == account["mapped_symbol"] else None
                enabled = current["trailing_enabled"] and trailing.get("trailing_enabled")
                fresh = -1000 <= now - quote.get("time_msc", 0) <= 5000
                activation_net = trailing.get("trailing_activation_net")
                if activation_net is None:
                    activated = price is not None and fresh and (float(price)-float(pos["price_open"]))*(1 if buy else -1) >= trailing["trailing_activation"]
                else:
                    values = [slot["floating_net"] for slot in (snapshot or {}).get("entries", [])
                              if slot.get("position_id") == pos["identifier"] and "floating_net" in slot]
                    activated = fresh and bool(values) and sum(values) >= activation_net
                updated, state = changes.get(pos["ticket"], (None, None))
                positions.append({**pos, "account_id": aid, "basket_id": bid, "symbol": symbol,
                                  "trailing_status": "ACTIVE" if enabled and activated else "WAITING" if enabled else "OFF",
                                  "requested_sl": updated, "modification_state": state})
    def status(mode, config):
        configured = [a for a in accounts if a["mode"] == mode]
        enrolled = [a for a in configured if a["config"]["enabled"]]
        ready = any(a["execution_ready"] for a in enrolled)
        if mode == "LIVE":
            if not configured:
                return "LIVE ACCOUNT REQUIRED"
            if kill:
                return "LIVE EMERGENCY STOP ACTIVE"
            if not enrolled:
                return "LIVE ACCOUNT ENROLLMENT REQUIRED"
            if not ready:
                return "LIVE ACCOUNT CHECK REQUIRED"
            if distributor_error:
                return "LIVE SIGNAL SERVICE UNAVAILABLE"
            if department_status != "AVAILABLE":
                return "LIVE WAITING FOR FEED"
        if kill or distributor_error or department_status != "AVAILABLE" or not ready:
            return mode + " BLOCKED"
        return mode + (" ACTIVE" if config["enabled"] else " READY")

    return dict(global_config=global_config, status=status("LIVE", global_config),
                demo_global_config=demo_global, demo_status=status("DEMO", demo_global), kill=kill, accounts=accounts,
                department_status=department_status, distributor_error=distributor_error,
                active_baskets=active, signals=signals, positions=positions,
                active_profit_baskets=active_profit_baskets, pending_limits=pending_limits)


def signal_execution_outcomes(db):
    """Summarize recent C entries using the existing durable broker journal."""
    with db.read_connection() as connection:
        rows = connection.execute("""
            WITH recent AS (
                SELECT source_key,signal_id FROM basket_live_signals
                WHERE json_extract(payload,'$.source_department')='C'
                ORDER BY received_ms DESC LIMIT 30
            )
            SELECT s.signal_id,b.id AS basket_id,b.state AS basket_state,e.state AS command_state,e.result,
                   json_extract(b.payload,'$.last_error') AS basket_error,
                   coalesce(json_extract(b.payload,'$.last_error'),json_extract(b.payload,'$.exit_reason'),
                            json_extract(b.payload,'$.waiting_reason')) AS basket_reason,
                   EXISTS (SELECT 1 FROM json_each(b.payload,'$.broker_confirmed_deals') AS d
                           WHERE json_extract(d.value,'$.entry')=0
                             AND json_extract(d.value,'$.type') IN (0,1)
                             AND json_extract(d.value,'$.volume')>0) AS opening_deal
            FROM recent s JOIN basket_live_jobs j ON j.source_key=s.source_key
            JOIN baskets b ON b.id=j.basket_id
            LEFT JOIN (basket_commands bc JOIN execution_commands e
                       ON e.id=bc.command_id AND e.action='ENTRY') ON bc.basket_id=b.id
        """).fetchall()
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["signal_id"]].append(row)
    outcomes = {}
    for signal_id, entries in grouped.items():
        baskets = {row["basket_id"]: {"id": row["basket_id"], "state": row["basket_state"],
                                     "reason": row["basket_reason"]} for row in entries}
        outcome: dict = {"mt5_baskets": list(baskets.values())}
        outcomes[signal_id] = outcome
        pending = set()
        failure = rejection = None
        for row in entries:
            result = json.loads(row["result"] or "{}")
            state = row["command_state"]
            if row["opening_deal"] or (state in ("FILLED", "PARTIALLY_FILLED", "RECONCILED")
                                      and result.get("broker_confirmed") and result.get("deal")):
                outcome["mt5_status"] = "EXECUTED"
                break
            reason = result.get("reason") or row["basket_error"]
            if state in UNRESOLVED:
                pending.add(state)
            elif state is None and row["basket_state"] == "ENTRY_PENDING":
                pending.add("QUEUED")
            elif state in ("FAILED", "ERROR") or reason in ("EXECUTION_EXCEPTION", "WORKER_UNAVAILABLE"):
                failure = reason or state
            elif state in ("REJECTED", "CANCELLED", "EXPIRED") or row["basket_state"] == "CLOSED" and reason:
                rejection = reason or state
        else:
            if pending:
                detail = ("BROKER_OUTCOME_UNCONFIRMED" if "UNKNOWN" in pending else
                          "PENDING_LIMIT_ORDER" if "PENDING" in pending else "AWAITING_ENTRY_EXECUTION")
                outcome["mt5_execution_detail"] = detail
            elif failure or rejection:
                outcome.update(mt5_status="EXECUTION_FAILED" if failure else "EXECUTION_REJECTED",
                               mt5_execution_reason=failure or rejection)
    return outcomes


def validate_signal(row: dict, now: int) -> dict:
    refs = row.get("references") or {}
    signal_id, source_id = row.get("id"), row.get("source_id")
    department, side = row.get("department"), row.get("action")
    issued, expires = row.get("issued_at_ms"), row.get("expires_at_ms")
    if (
        not isinstance(signal_id, str) or not signal_id or len(signal_id) > 128
        or not isinstance(source_id, str) or not source_id or not department
        or row.get("status") != "LIVE_SIGNALS_AVAILABLE" or not row.get("valid")
        or row.get("symbol") != "XAUUSD" or row.get("timeframe") != "M1"
        or side not in ("BUY", "SELL") or not isinstance(issued, int)
        or not isinstance(expires, int) or not issued < expires or not now < expires
        or issued > now + 1000
    ):
        raise ExecutionBlocked("DEPARTMENT_C_SIGNAL_INVALID")
    anchor, stop = float(refs.get("anchor") or 0), float(refs.get("stop") or 0)
    targets = refs.get("targets") or []
    target = float(targets[0]) if targets else None
    direction = 1 if side == "BUY" else -1
    if (not all(math.isfinite(v) and v > 0 for v in (anchor, stop))
            or direction * (anchor - stop) <= 0
            or target is not None and (not math.isfinite(target) or target <= 0
                                       or direction * (target - anchor) <= 0)):
        raise ExecutionBlocked("DEPARTMENT_C_PROTECTIVE_LEVELS_INVALID")
    if refs.get("price_mapping") and not (row.get("account_id") and row.get("broker_symbol")):
        raise ExecutionBlocked("DEPARTMENT_C_MAPPED_BROKER_REQUIRED")
    priced = refs.get("source") == "MT5_BROKER_CONSENSUS"
    inherited = bool(department == "C" and row.get("pair_id") and
                     (priced or refs.get("source") == "INHERITED_A_B_LEVELS"))
    align_to_tick = bool(row.get("align_mt5_order_prices_to_tick")) or priced
    if priced and not (inherited and row.get("consensus_status") == "FINAL_" + side
                       and row.get("validation") == "APPROVED" and row.get("validated_at_ms") and target):
        raise ExecutionBlocked("DEPARTMENT_C_BROKER_LEVELS_NOT_VALIDATED")
    if align_to_tick and not priced and not (
            inherited and row.get("validation") == "APPROVED" and row.get("mt5_order_levels")):
        raise ExecutionBlocked("DEPARTMENT_C_BROKER_LEVELS_NOT_VALIDATED")
    source_key = hashlib.sha256(json.dumps([department, source_id]).encode()).hexdigest()
    return dict(id=signal_id, source_key=source_key, source_department=department, side=side,
                symbol="XAUUSD", issued_ms=issued, expires_ms=expires, anchor=anchor,
                stop=stop, target=target, confidence=row.get("confidence"), validated_ms=now,
                pair_id=row.get("pair_id"), source_level_authority=refs.get("level_authority"),
                mapped_account_id=row.get("account_id") if refs.get("price_mapping") else None,
                mapped_symbol=row.get("broker_symbol") if refs.get("price_mapping") else None,
                max_entry_deviation_price=row.get("max_entry_deviation_price"),
                **({"limit_anchor": refs["limit_entry"]} if priced else {}),
                **({"scalp_constraints": row["scalp_constraints"]} if row.get("scalp_constraints") else {}),
                inherited_levels=inherited, align_mt5_order_prices_to_tick=align_to_tick)


def exact_inherited_levels(signal, spec):
    stop, target = signal["stop"], signal.get("target")
    step = Decimal(str(spec.trade_tick_size))
    if not target or step <= 0 or any(
        Decimal(str(value)) % step or round(value, spec.digits) != value
        for value in (signal["anchor"], stop, target)
    ):
        raise ExecutionBlocked("INHERITED_LEVEL_OFF_BROKER_GRID")
    return stop, target


def inherited_order_plan(signal, spec):
    """Resolve one complete source plan against this account's contract."""
    if not signal.get("align_mt5_order_prices_to_tick"):
        exact_inherited_levels(signal, spec)
        return signal
    if not signal.get("target"):
        raise ExecutionBlocked("TAKE_PROFIT_REQUIRED")
    aligned = align_broker_levels(
        signal["anchor"], signal["stop"], [signal["target"]], 1 if signal["side"] == "BUY" else -1,
        spec.trade_tick_size, spec.digits,
    )
    if aligned.get("reason"):
        raise ExecutionBlocked(aligned["reason"])
    return {**signal, "anchor": aligned["entry"], "stop": aligned["stop"], "target": aligned["targets"][0]}


def validate_scalp_execution(signal, tick, entry):
    constraints = signal.get("scalp_constraints")
    if not constraints:
        return
    buy = signal["side"] == "BUY"
    direction = 1 if buy else -1
    anchor = signal["anchor"]
    market_entry = float(tick.ask if buy else tick.bid)
    if abs(market_entry - anchor) > signal["max_entry_deviation_price"]:
        raise ExecutionBlocked("DEPARTMENT_C_PRICE_DEVIATION")
    risk = max(direction * (entry - signal["stop"]), direction * (anchor - signal["stop"]))
    if risk > constraints["max_stop_distance"]:
        raise ExecutionBlocked("DEPARTMENT_C_STOP_DISTANCE")
    cost = float(tick.ask - tick.bid) + constraints["non_spread_cost_price"]
    reward = min(direction * (signal["target"] - entry), direction * (signal["target"] - anchor))
    if reward - cost < constraints["min_net_rr"] * (risk + cost):
        raise ExecutionBlocked("DEPARTMENT_C_NET_RISK_REWARD")


def entry_legs(config, count):
    """Share the existing entry count between independently tracked legs."""
    market, limit = config.get("market_enabled", True), config.get("limit_enabled", False)
    if not market and not limit:
        return []
    if not limit:
        return ["MARKET"] * count
    if not market:
        return ["LIMIT"] * count
    limits = config.get("limit_entry_count", 1)
    if not 1 <= limits < count:
        raise ExecutionBlocked("BASKET_LEG_ALLOCATION_INVALID")
    return ["MARKET", "LIMIT"] + ["MARKET"] * (count - limits - 1) + ["LIMIT"] * (limits - 1)


def distribute(db, signal: dict, *, spread_independent_only=False) -> list[tuple[str, str]]:
    """Commit the broadcast, enrolled accounts, and their intended orders together."""
    jobs, _ = _distribute(db, signal, spread_independent_only=spread_independent_only)
    return jobs


def _distribute(db, signal, *, spread_independent_only=False, write_timeout=None):
    scheduled: list[tuple[str, str]] = []
    if signal.get("symbol") != "XAUUSD":
        return scheduled, "DEPARTMENT_C_SIGNAL_INVALID"
    with db.connection(timeout=write_timeout) as connection:
        connection.execute("BEGIN IMMEDIATE")
        if signal["expires_ms"] <= ms():
            return [], "DEPARTMENT_C_SIGNAL_EXPIRED"
        if setting(connection, "kill_switch", False):
            return [], "KILL_SWITCH_ACTIVE"
        globals_by_mode = {}
        enabled_modes = set()
        for mode in ("DEMO", "LIVE"):
            cfg = setting(connection, global_key(mode), {})
            if cfg.get("enabled"):
                enabled_modes.add(mode)
                if signal["issued_ms"] >= cfg.get("changed_ms", 0):
                    globals_by_mode[mode] = cfg
        if not globals_by_mode:
            return [], "SIGNAL_PREDATES_BASKET_ENABLE" if enabled_modes else "BASKET_GLOBAL_DISABLED"
        inserted = connection.execute(
            "INSERT OR IGNORE INTO basket_live_signals VALUES(?,?,?,?,?)",
            (signal["source_key"], signal["id"], ms(), signal["expires_ms"], json.dumps(signal)),
        )
        if not inserted.rowcount:
            return [], "SIGNAL_ALREADY_DISTRIBUTED"
        aliases = setting(connection, "mt5_symbol_aliases", {})
        configs = connection.execute(
            "SELECT a.id,a.mode,s.value FROM accounts a JOIN settings s "
            "ON s.key='basket_'||lower(a.mode)||'_account:'||a.id WHERE a.mode IN ('LIVE','DEMO') "
            "AND a.status!='CREDENTIALS_REVOKED' ORDER BY a.id LIMIT 100"
        )
        no_jobs_reason = "NO_ENROLLED_BASKET_ACCOUNT"
        for aid, mode, raw in configs:
            if mode not in globals_by_mode or (signal.get("mapped_account_id") and signal["mapped_account_id"] != aid):
                continue
            config = json.loads(raw)
            paced = bool(config.get("execution_mode"))
            enrolled_ms = config.get("enrolled_ms" if paced else "changed_ms", 0)
            if not config.get("enabled"):
                continue
            if signal["issued_ms"] < enrolled_ms:
                no_jobs_reason = "SIGNAL_PREDATES_BASKET_ENROLLMENT"
                continue
            if spread_independent_only and not paced:
                no_jobs_reason = "SPREAD_LIMIT"
                continue
            symbol = config["broker_symbol"] or aliases.get(aid, {}).get("XAUUSD", {}).get("symbol")
            if signal.get("mapped_symbol") and signal["mapped_symbol"] != symbol:
                no_jobs_reason = "SIGNAL_BROKER_SYMBOL_MISMATCH"
                continue
            bid = str(uuid4())
            if not 2 <= config.get("trades_per_signal", 0) <= (25 if paced else 5):
                no_jobs_reason = "BASKET_ENTRY_COUNT_UNSUPPORTED"
                continue  # Existing legacy counts require an operator to save a supported count.
            legs = entry_legs(config, config["trades_per_signal"]) if signal.get("inherited_levels") else ["MARKET"] * config["trades_per_signal"]
            if not legs:
                no_jobs_reason = "BASKET_ENTRY_LEGS_DISABLED"
                continue
            slots = []
            for leg in legs:
                slot = {"id": str(uuid4()), "state": "QUEUED", "leg": leg}
                if paced:
                    slot["volume"] = (config.get("limit_leg_lot", .01) if leg == "LIMIT"
                                      else config.get("market_leg_lot") or config.get("individual_lot", .01))
                slots.append(slot)
            data = dict(signal=signal, live_config=config, account_mode=mode, global_revision=globals_by_mode[mode]["revision"],
                        entries=slots, created_epoch=time.time(), distributed_ms=ms(),
                        position_ids=[], order_tickets=[], deal_tickets=[], metrics={}, mfe=0,
                        mae=0, layers=0, exit_reason=None)
            if paced:
                # Upgrade new snapshots from settings saved by older releases.
                data["live_config"] = {**LiveAccountSettings().model_dump(exclude={"confirmed"}), **config}
                data.update(magic=(1 << 48) | int(hashlib.sha256(aid.encode()).hexdigest()[:12], 16),
                            entry_complete=False)
            if not symbol:
                no_jobs_reason = "SYMBOL_UNAVAILABLE"
                data.update(last_error="SYMBOL_UNAVAILABLE")
                for slot in slots:
                    slot.update(state="REJECTED", reason="SYMBOL_UNAVAILABLE")
            connection.execute("INSERT INTO baskets VALUES(?,?,?,?,?,?,?,?)",
                               (bid, aid, symbol or "XAUUSD", STRATEGY,
                                "ENTRY_PENDING" if symbol else "CLOSED", json.dumps(data),
                                utc_now(), "department-c:" + signal["source_key"]))
            connection.execute("INSERT INTO basket_live_jobs VALUES(?,?,?,0)",
                               (bid, signal["source_key"], aid))
            if symbol:
                scheduled.append((aid, bid))
        if signal["expires_ms"] <= ms():
            connection.rollback()
            return [], "DEPARTMENT_C_SIGNAL_EXPIRED"
    return scheduled, "BASKET_JOBS_COMMITTED" if scheduled else no_jobs_reason


class SignalDistributor:
    def __init__(self, db, department, notify):
        self.db, self.department, self.notify = db, department, notify
        self.stop_event = threading.Event()
        self.wake = getattr(department, "basket_signal_changed", threading.Event())
        self.thread = threading.Thread(target=self.run, name="basket-signal-distributor", daemon=True)
        self.last_error = None
        self.last_attempt = None

    def _record_attempt(self, identity, status, reason):
        self.last_attempt = dict(signal_id=identity, status=status, reason=reason, attempted_at_ms=ms())

    def run(self):
        seen: dict[str, int] = {}
        retrying: dict[str, int] = {}
        next_sweep = 0.0
        while not self.stop_event.is_set():
            self.wake.wait(0.1)
            self.wake.clear()
            if self.stop_event.is_set():
                break
            try:
                now = ms()
                for identity, expiry in tuple(retrying.items()):
                    if expiry <= now:
                        del retrying[identity]
                        self._record_attempt(identity, "SKIPPED", "DEPARTMENT_C_SIGNAL_EXPIRED")
                seen = {key: expiry for key, expiry in seen.items() if expiry > now}
                enabled = self.db.setting(GLOBAL_KEY, {}).get("enabled") or self.db.setting(DEMO_GLOBAL_KEY, {}).get("enabled")
                if enabled:
                    for identity in self.department.basket_candidate_ids():
                        if identity in seen:
                            continue
                        try:
                            signal, independent = self._validated_candidate(identity)
                            jobs, reason = _distribute(self.db, signal, spread_independent_only=independent,
                                                       write_timeout=DISPATCH_WRITE_TIMEOUT)
                        except DatabaseWriteBusy:
                            retrying[identity] = signal["expires_ms"]
                            self._record_attempt(identity, "RETRYING", "EXECUTION_JOURNAL_BUSY")
                            continue
                        except (ValueError, TypeError, KeyError) as error:
                            reason = str(error)
                            if reason in ORDER_CANDIDATE_BLOCKERS:
                                self._record_attempt(identity, "WAITING", reason)
                            else:
                                reason = error.code if isinstance(error, ExecutionBlocked) else "DEPARTMENT_C_SIGNAL_INVALID"
                                self._record_attempt(identity, "SKIPPED", reason)
                            continue
                        retrying.pop(identity, None)
                        seen[identity] = signal["expires_ms"]
                        self._record_attempt(identity, "QUEUED" if jobs else "SKIPPED", reason)
                        for aid, bid in jobs:
                            try:
                                self.notify(aid, {"kind": "live_basket", "basket_id": bid})
                            except ExecutionBlocked:
                                pass  # The durable basket is also discovered on worker ticks.
                if time.monotonic() >= next_sweep:
                    next_sweep = time.monotonic() + 1
                    self.cancel_expired_unstarted()
                self.last_error = None
            except (DatabaseWriteBusy, sqlite3.Error, OSError, KeyError, TypeError, ValueError) as exc:
                self.last_error = type(exc).__name__
                log.warning("basket_signal_distribution_retry", extra={"error_type": self.last_error})

    def _validated_candidate(self, identity):
        independent = False
        try:
            candidate = self.department.order_candidate(identity, refresh=False)
        except ValueError as error:
            if str(error) != "SPREAD_LIMIT":
                raise
            candidate = self.department.order_candidate(identity, spread_independent=True, refresh=False)
            independent = True
        if candidate.get("department") != "C" or candidate.get("validation") != "APPROVED" or not candidate.get("pair_id"):
            raise ExecutionBlocked("DEPARTMENT_C_SIGNAL_INVALID")
        return validate_signal(candidate, ms()), independent

    def cancel_expired_unstarted(self):
        now = ms()
        query = (
            "SELECT b.id,b.payload,b.strategy FROM baskets b JOIN basket_live_jobs j ON b.id=j.basket_id "
            "JOIN basket_live_signals s ON j.source_key=s.source_key WHERE s.expires_ms<=? "
            "AND b.state='ENTRY_PENDING' AND j.reserved_units=0 "
            "AND NOT EXISTS(SELECT 1 FROM basket_commands bc WHERE bc.basket_id=b.id) LIMIT 100"
        )
        with self.db.read_connection() as c:
            pending = c.execute(query, (now,)).fetchone()
        if not pending:
            return
        with self.db.connection(timeout=DISPATCH_WRITE_TIMEOUT) as c:
            c.execute("BEGIN IMMEDIATE")
            for bid, raw, strategy in c.execute(query, (now,)).fetchall():
                p = json.loads(raw)
                reason = "PAIR_SIGNAL_EXPIRED" if strategy == "DEPARTMENT_AB" else "DEPARTMENT_C_SIGNAL_EXPIRED"
                wait = p.pop("waiting_reason", None)
                if wait == "WAITING_FOR_SPREAD":
                    reason = "SIGNAL_EXPIRED_WAITING_FOR_SPREAD"
                elif wait == "WAITING_FOR_FRESH_QUOTE":
                    reason = "SIGNAL_EXPIRED_WAITING_FOR_FRESH_QUOTE"
                for slot in p["entries"]:
                    slot.update(state="CANCELLED", reason=reason)
                p["last_error"] = reason
                c.execute("UPDATE baskets SET state='CLOSED',payload=? WHERE id=?", (json.dumps(p), bid))

    def close(self):
        self.stop_event.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join()


def check_entry_controls(connection, basket, now=None):
    data = basket["payload"]
    now = ms() if now is None else now
    mode = data.get("account_mode", "LIVE")  # Pre-demo Department C baskets are live-only.
    account = connection.execute("SELECT mode FROM accounts WHERE id=?", (basket["account_id"],)).fetchone()
    if mode not in ("LIVE", "DEMO") or not account or account[0] != mode:
        raise ExecutionBlocked("BASKET_ACCOUNT_MODE_MISMATCH")
    global_cfg = setting(connection, global_key(mode), {})
    account_cfg = setting(connection, account_key(basket["account_id"], mode), {})
    if setting(connection, "kill_switch", False):
        raise ExecutionBlocked("KILL_SWITCH_ACTIVE")
    if basket["strategy"] != STRATEGY or data["signal"].get("symbol") != "XAUUSD":
        raise ExecutionBlocked("MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY")
    if not global_cfg.get("enabled") or global_cfg.get("revision") != data["global_revision"]:
        raise ExecutionBlocked("LIVE_BASKET_GLOBAL_OFF_OR_CHANGED")
    revision = "route_revision" if data["live_config"].get("execution_mode") else "revision"
    if not account_cfg.get("enabled") or account_cfg.get(revision) != data["live_config"].get(revision):
        raise ExecutionBlocked("LIVE_BASKET_ACCOUNT_OFF_OR_CHANGED")
    if basket["state"] != "ENTRY_PENDING" or data["signal"]["expires_ms"] <= now:
        raise ExecutionBlocked("LIVE_BASKET_ENTRY_EXPIRED_OR_CLOSED")
    return global_cfg


def split_volume(total, minimum, maximum, step, count, reduce):
    step = Decimal(str(step))
    if step <= 0 or minimum <= 0 or maximum < minimum:
        raise ExecutionBlocked("INVALID_VOLUME_SPECIFICATION")
    minimum_steps = int((Decimal(str(minimum)) / step).to_integral_value(rounding=ROUND_CEILING))
    maximum_steps = int((Decimal(str(maximum)) / step).to_integral_value(rounding=ROUND_FLOOR))
    total_steps = max(0, int((Decimal(str(total)) / step).to_integral_value(rounding=ROUND_FLOOR)))
    count = min(count, total_steps // minimum_steps) if reduce else count
    if not count or total_steps < count * minimum_steps or maximum_steps < minimum_steps:
        raise ExecutionBlocked("BASKET_MINIMUM_LOT_EXCEEDS_RISK_BUDGET")
    units, remainder = divmod(min(total_steps, maximum_steps * count), count)
    return [float(step * (units + (index < remainder))) for index in range(count)]


def grid_price(value, spec, rounding):
    step = Decimal(str(spec.trade_tick_size))
    if step <= 0:
        raise ExecutionBlocked("INVALID_TICK_SIZE")
    return round(float((Decimal(str(value)) / step).to_integral_value(rounding=rounding) * step),
                 spec.digits)


def money(value):
    if value is None or not math.isfinite(float(value)):
        raise ExecutionBlocked("BROKER_RISK_CALCULATION_UNAVAILABLE")
    return float(value)


def per_lot_cost(a, spec, side, entry, stop, profile):
    mt5 = a.mt5
    loss = money(mt5.order_calc_profit(side, spec.name, 1.0, entry, stop))
    slip = entry + (-1 if side == mt5.ORDER_TYPE_BUY else 1) * spec.point * profile.max_slippage_points
    slippage = money(mt5.order_calc_profit(side, spec.name, 1.0, entry, slip))
    if loss >= 0:
        raise ExecutionBlocked("INVALID_BROKER_STOP_LOSS")
    return -loss + abs(slippage) + float(profile.cost_buffer_per_lot)


def require_gold_contract(spec, mode, *, paced=False):
    currencies = getattr(spec, "currency_base", None), getattr(spec, "currency_profit", None)
    if currencies == ("XAU", "USD"):
        return
    # XM identifies its USD-settled GOLD CFD through its native spot-metals catalog.
    if ((mode == "DEMO" or paced) and currencies == ("USD", "USD")
            and getattr(spec, "name", "") == "GOLD" and getattr(spec, "description", "") == "GOLD"
            and (getattr(spec, "path", "") or "").replace("\\", "/") == "Derivatives/Spot Metals/GOLD"
            and getattr(spec, "custom", None) is False and getattr(spec, "trade_calc_mode", None) == 4
            and getattr(spec, "trade_contract_size", None) == 100):
        return
    raise ExecutionBlocked("BROKER_SYMBOL_IS_NOT_GOLD")


class LiveBasketWorker:
    def __init__(self, adapter, manager):
        self.adapter, self.manager = adapter, manager
        self.stop_structure = {}

    def micro_profit_quote(self, basket, position, price, profile, cfg=None):
        if basket["strategy"] != STRATEGY:
            return None
        payload = basket["payload"]
        if cfg is None:
            cfg = self.adapter.db.setting(account_key(self.adapter.aid, payload.get("account_mode", "LIVE")), {})
        if not cfg.get("micro_profit_enabled", True):
            return None
        net = estimated_close_net(self.adapter.mt5, position, price,
                                  payload.get("broker_confirmed_deals", []), profile.cost_buffer_per_lot)
        minimum = float(cfg.get("micro_profit_min_net", 0.01))
        return net if net is not None and (net >= minimum or math.isclose(net, minimum, rel_tol=0, abs_tol=1e-9)) else None

    def monitor_micro_profit(self, baskets, service):
        a = self.adapter
        cfg = a.db.setting(account_key(a.aid, a.config["mode"]), {})
        live_positions = a.mt5.positions_get()
        if not live_positions:
            return
        positions = {position.identifier: position for position in live_positions}
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        for basket in baskets:
            p = basket["payload"]
            owned = [positions[pid] for pid in p.get("position_ids", ()) if pid in positions]
            if not owned:
                continue
            try:
                spec, tick = a.reduction_quote(basket["symbol"], profile)
                require_gold_contract(spec, a.config["mode"], paced=bool(p["live_config"].get("execution_mode")))
            except ExecutionBlocked:
                continue
            if p.get("account_mode", "LIVE") != a.config["mode"]:
                continue
            from ..mt5_execution import MAGIC

            commands = self.manager.commands(basket["id"])
            if capture_enabled(basket):
                try:
                    self.monitor_capture(basket, service, profile, tick, commands)
                except ExecutionBlocked as exc:
                    log.info("basket_capture_deferred", extra={"basket_id": basket["id"], "reason": exc.code})
                continue
            if not cfg.get("micro_profit_enabled", True):
                continue
            for position in owned:
                if position.magic != p.get("magic", MAGIC) or position.symbol != basket["symbol"]:
                    continue
                reductions = [c for c in commands if c["action"] in ("CLOSE", "MODIFY")
                              and c["payload"].get("ticket") == position.ticket]
                if any(c["state"] in UNRESOLVED for c in reductions):
                    continue
                prior = [c for c in reductions if c["action"] == "CLOSE"]
                if prior:
                    last = prior[-1]
                    if last["state"] in ("FILLED", "PARTIALLY_FILLED", "RECONCILED"):
                        previous = last["result"].get("request", {}).get("volume")
                        if previous is None or position.volume >= float(previous) - 1e-7:
                            continue
                        if last["state"] == "PARTIALLY_FILLED" and last["result"].get("order"):
                            active_order = a.mt5.orders_get(ticket=last["result"]["order"])
                            if active_order is None or active_order:
                                continue
                    elif last["state"] == "REJECTED":
                        reason = last["result"].get("reason")
                        if last["payload"].get("micro_profit_tick") == tick.time_msc:
                            continue
                        if str(reason).startswith(("BROKER_RETCODE_", "ORDER_CHECK_")) and reason not in {
                            "BROKER_RETCODE_10004", "BROKER_RETCODE_10018", "BROKER_RETCODE_10020",
                            "BROKER_RETCODE_10021", "BROKER_RETCODE_10024", "BROKER_RETCODE_10028",
                            "BROKER_RETCODE_10029", "ORDER_CHECK_10018", "ORDER_CHECK_10021",
                            "ORDER_CHECK_UNAVAILABLE",
                        }:
                            continue
                mark = tick.bid if position.type == a.mt5.ORDER_TYPE_BUY else tick.ask
                net = self.micro_profit_quote(basket, position, mark, profile, cfg)
                if net is None:
                    continue
                service.execution.send(basket, "CLOSE", {
                    "ticket": position.ticket, "micro_profit_position": position.identifier,
                    "micro_profit_tick": tick.time_msc, "micro_profit_detected_ms": ms(),
                    "micro_profit_detected_ns": time.perf_counter_ns(),
                    "estimated_net_at_detection": net, "exit_reason": "MICRO_PROFIT",
                }, f"micro-profit:{basket['id']}:{position.identifier}:{len(prior)}")
                service.recovery.reconcile(self.manager.get(a.aid, basket["id"]))

    def capture_config(self, basket):
        p = basket["payload"]
        snapshot = p["live_config"]
        active = self.adapter.db.setting(account_key(self.adapter.aid, p["account_mode"]), {})
        if not active.get("capture_existing"):
            return snapshot
        return {**snapshot, **{key: active[key] for key in CAPTURE_SETTINGS if key in active}}

    def broker_margin_mode(self, account):
        m = self.adapter.mt5
        mode = getattr(account, "margin_mode", None)
        if mode == getattr(m, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2):
            return "HEDGING"
        if mode in (getattr(m, "ACCOUNT_MARGIN_MODE_RETAIL_NETTING", 0),
                    getattr(m, "ACCOUNT_MARGIN_MODE_EXCHANGE", 1)):
            return "NETTING"
        raise ExecutionBlocked("BASKET_MARGIN_MODE_UNKNOWN")

    def capture_data(self, basket, commands, netting, *, admitting_entry=False):
        from ..mt5_execution import plain

        p, m = basket["payload"], self.adapter.mt5
        ids = set(p["position_ids"])
        for command in commands:
            if command["action"] != "ENTRY" or not command["result"].get("broker_confirmed"):
                continue
            result = command["result"]
            raw = result.get("deal_evidence") or []
            evidence = [raw] if isinstance(raw, dict) else raw
            ids.update(d["position_id"] for d in evidence)
        snapshot = m.positions_get()
        if snapshot is None:
            raise ExecutionBlocked("BASKET_POSITIONS_UNAVAILABLE")
        all_positions = [v for v in snapshot if v.symbol == basket["symbol"]]
        if admitting_entry and any(v.identifier not in ids for v in all_positions):
            raise ExecutionBlocked("BASKET_NETTING_SYMBOL_ALREADY_OWNED")
        positions = [plain(v) for v in snapshot if v.identifier in ids]
        deals: dict[int, dict] = {}
        for pid in ids:
            history = m.history_deals_get(position=pid)
            if history is None:
                raise ExecutionBlocked("BASKET_POSITION_HISTORY_UNAVAILABLE")
            deals.update((d.ticket, plain(d)) for d in history if d.position_id == pid)
        view = {**basket, "payload": {**p, "live_config": self.capture_config(basket)}}
        entries, adjustments = entry_ledger(view, commands, deals.values(), positions, netting=netting)
        return entries, adjustments, positions, list(deals.values())

    def netting_entry_guard(self, basket, account):
        mode = self.broker_margin_mode(account)
        if mode == "HEDGING":
            return None
        if not capture_enabled(basket):
            raise ExecutionBlocked("HEDGING_ACCOUNT_REQUIRED")
        m = self.adapter.mt5
        commands = self.manager.commands(basket["id"])
        orders = m.orders_get()
        if orders is None or any(o.symbol == basket["symbol"] for o in orders):
            raise ExecutionBlocked("BASKET_NETTING_SYMBOL_PENDING_ORDER")
        _, _, positions, _ = self.capture_data(basket, commands, netting=True, admitting_entry=True)
        if len(positions) > 1:
            raise ExecutionBlocked("BASKET_NETTING_POSITION_COUNT")
        return positions[0] if positions else None

    def capture_snapshot(self, basket, commands, profile, tick):
        account = self.adapter.require_identity(persist=False)
        netting = self.broker_margin_mode(account) == "NETTING"
        data = self.capture_data(basket, commands, netting)
        entries, adjustments, positions, deals = data
        snapshot = mark_ledger(self.adapter.mt5, entries, adjustments, positions, deals,
                               tick, profile.cost_buffer_per_lot)
        if snapshot is not None:
            snapshot["margin_mode"] = "NETTING" if netting else "HEDGING"
        return snapshot, positions

    def monitor_capture(self, basket, service, profile, tick, commands):
        a = self.adapter
        cfg = self.capture_config(basket)
        if any(c["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING") or (
            c["state"] == "PENDING" and not (
                c["action"] == "ENTRY" and c["payload"].get("order_type") == "LIMIT" and
                c["result"].get("broker_confirmed")
            )
        ) for c in commands):
            return
        started_ns = time.perf_counter_ns()
        snapshot, positions = self.capture_snapshot(basket, commands, profile, tick)
        evaluation_ms = (time.perf_counter_ns() - started_ns) / 1_000_000
        if snapshot is None or not positions:
            return
        open_entries = [slot for slot in snapshot["entries"] if slot["remaining_volume"] > EPS]
        if cfg["basket_profit_enabled"] and reached(snapshot["net_pnl"], cfg["profit_target"]):
            detected_ns = time.perf_counter_ns()
            basket["payload"].update(capture_profit=snapshot, capture_detected_ns=detected_ns,
                                     capture_evaluation_ms=evaluation_ms,
                                     exit_reason="BASKET_NET_PROFIT_TARGET", entry_complete=True,
                                     positions=positions)
            self.manager.save(basket, "EXIT_PENDING")
            for command in commands:
                if command["action"] == "ENTRY" and command["state"] == "QUEUED":
                    a.store.finish(command["id"], "CANCELLED", {"reason": "BASKET_NET_PROFIT_TARGET"})
            service.close(basket)
            service.recovery.reconcile(self.manager.get(a.aid, basket["id"]))
            return
        if not cfg["micro_profit_enabled"]:
            return
        eligible = [slot for slot in open_entries if reached(slot["executable_net"], slot["target"])]
        if not cfg["partial_profit_enabled"] and len(eligible) != len(open_entries):
            return
        prior_by_ticket = defaultdict(list)
        for command in commands:
            if command["action"] in ("CLOSE", "MODIFY"):
                prior_by_ticket[command["payload"].get("ticket")].append(command)
        for slot in eligible:
            ticket = slot["position_ticket"]
            prior = prior_by_ticket[ticket]
            if not self.profit_close_ready(prior, tick.time_msc, slot["id"]):
                continue
            payload = dict(ticket=ticket, micro_profit_position=slot["position_id"],
                           micro_profit_tick=tick.time_msc, micro_profit_detected_ms=ms(),
                           micro_profit_detected_ns=time.perf_counter_ns(),
                           capture_entry=slot["id"], capture_volume=slot["remaining_volume"],
                           capture_evaluation_ms=evaluation_ms,
                           estimated_net_at_detection=slot["executable_net"], exit_reason="MICRO_PROFIT")
            response = service.execution.send(basket, "CLOSE", payload,
                                              f"capture:{basket['id']}:{slot['id']}:{len(prior)}")
            service.recovery.reconcile(self.manager.get(a.aid, basket["id"]))
            if response["state"] in UNRESOLVED:
                break
            if snapshot["margin_mode"] == "NETTING" and response["state"] != "REJECTED":
                # A shared ticket needs a fresh volume allocation after every fill.
                break

    def validate_capture_close(self, basket, payload, request, profile, spec, tick, rid):
        commands = self.manager.commands(basket["id"])
        snapshot, positions = self.capture_snapshot(basket, commands, profile, tick)
        cfg = self.capture_config(basket)
        if snapshot is None or not cfg["micro_profit_enabled"]:
            raise ExecutionBlocked("MICRO_PROFIT_THRESHOLD_NO_LONGER_MET")
        if cfg["basket_profit_enabled"] and reached(snapshot["net_pnl"], cfg["profit_target"]):
            raise ExecutionBlocked("BASKET_PROFIT_TARGET_HAS_PRIORITY")
        active = [slot for slot in snapshot["entries"] if slot["remaining_volume"] > EPS]
        slot = next((item for item in active if item["id"] == payload["capture_entry"]), None)
        if (slot is None or slot["position_ticket"] != request["position"]
                or abs(slot["remaining_volume"] - request["volume"]) > EPS):
            raise ExecutionBlocked("BROKER_POSITION_CHANGED")
        qualified = active if not cfg["partial_profit_enabled"] else [slot]
        if any(not reached(item["executable_net"], item["target"]) for item in qualified):
            raise ExecutionBlocked("MICRO_PROFIT_THRESHOLD_NO_LONGER_MET")
        target = next(item for item in positions if item["ticket"] == request["position"])
        partial_volume(spec, request["volume"], target["volume"])
        prior = [c for c in commands if c["id"] != rid and c["action"] in ("CLOSE", "MODIFY")
                 and c["payload"].get("ticket") == target["ticket"]]
        if not self.profit_close_ready(prior, tick.time_msc, slot["id"]):
            raise ExecutionBlocked("POSITION_REDUCTION_PENDING")

    def profit_close_ready(self, prior, tick_ms, entry_id):
        if any(c["state"] in UNRESOLVED for c in prior):
            return False
        closes = [c for c in prior if c["action"] == "CLOSE"]
        if not closes:
            return True
        last = closes[-1]
        if last["state"] in ("PARTIALLY_FILLED", "RECONCILED") and last["result"].get("order"):
            active = self.adapter.mt5.orders_get(ticket=last["result"]["order"])
            if active is None or active:
                return False
        if last["state"] != "REJECTED" or last["payload"].get("capture_entry") != entry_id:
            return True
        if last["payload"].get("micro_profit_tick") == tick_ms:
            return False
        reason = str(last["result"].get("reason"))
        return not reason.startswith(("BROKER_RETCODE_", "ORDER_CHECK_")) or reason in {
            "BROKER_RETCODE_10004", "BROKER_RETCODE_10018", "BROKER_RETCODE_10020",
            "BROKER_RETCODE_10021", "BROKER_RETCODE_10024", "BROKER_RETCODE_10028",
            "BROKER_RETCODE_10029", "ORDER_CHECK_10018", "ORDER_CHECK_10021",
            "ORDER_CHECK_UNAVAILABLE",
        }

    def paced_basket(self, payload):
        if not payload.get("basket_live") or not payload.get("basket_id"):
            return None
        basket = self.manager.get(self.adapter.aid, payload["basket_id"])
        data = basket["payload"]
        if basket["strategy"] != STRATEGY or not data["live_config"].get("execution_mode"):
            return None
        slot = next((slot for slot in data["entries"] if slot["id"] == payload.get("basket_execution_id")), None)
        if (payload["symbol"] != basket["symbol"] or payload["side"] != data["signal"]["side"]
                or slot is None or payload.get("order_type") != slot.get("leg", "MARKET")):
            raise ExecutionBlocked("BASKET_ENTRY_MISMATCH")
        return basket

    def m1_structure(self, symbol):
        now = time.monotonic()
        cached = self.stop_structure.get(symbol)
        if cached and now - cached[0] < 15:
            return cached[1]
        a = self.adapter
        reader = getattr(a.mt5, "copy_rates_from_pos", None)
        timeframe = getattr(a.mt5, "TIMEFRAME_M1", None)
        rates = reader(symbol, timeframe, 1, 15) if callable(reader) and timeframe is not None else None
        structure = None
        if rates is not None and len(rates) >= 15 and a.clock.offset is not None:
            bars = sorted(rates, key=lambda bar: int(bar["time"]))
            age = time.time() - (int(bars[-1]["time"]) - a.clock.offset + 60)
            ranges = [max(float(bar["high"]) - float(bar["low"]),
                          abs(float(bar["high"]) - float(prev["close"])),
                          abs(float(bar["low"]) - float(prev["close"])))
                      for prev, bar in zip(bars, bars[1:])]
            if -1 <= age <= 120 and all(math.isfinite(r) and r > 0 for r in ranges):
                structure = (sum(ranges) / len(ranges),
                             min(float(bar["low"]) for bar in bars[-5:]),
                             max(float(bar["high"]) for bar in bars[-5:]))
        self.stop_structure[symbol] = (now, structure)
        return structure

    def paced_levels(self, basket, spec, entry, tick=None):
        require_gold_contract(spec, self.adapter.config["mode"], paced=True)
        cfg, signal = basket["payload"]["live_config"], basket["payload"]["signal"]
        if signal.get("inherited_levels"):
            plan = inherited_order_plan(signal, spec)
            if tick is not None:
                validate_scalp_execution(signal, tick, entry)
                if plan is not signal:
                    validate_scalp_execution(plan, tick, entry)
            return plan["stop"], plan["target"]
        buy = signal["side"] == "BUY"
        direction = 1 if buy else -1
        stop = entry - direction * cfg["stop_distance"] if cfg.get("stop_distance") else entry * signal["stop"] / signal["anchor"]
        if cfg.get("intelligent_stop") and tick is not None:
            structure = self.m1_structure(spec.name)
            atr, low, high = structure if structure else (0, entry, entry)
            multiple = 0.8 if cfg.get("tight_stop") else 1.25
            broker_gap = (max(spec.trade_stops_level, spec.trade_freeze_level) * spec.point
                          + spec.trade_tick_size + tick.ask - tick.bid)
            lower = max(cfg["stop_min_distance"], broker_gap)
            upper = cfg["stop_max_distance"]
            if lower > upper:
                raise ExecutionBlocked("BASKET_STOP_MAX_BELOW_BROKER_MINIMUM")
            structure_gap = direction * (entry - (low if buy else high))
            distance = (max(atr * multiple, structure_gap + atr * 0.15)
                        if structure else direction * (entry - stop))
            if atr * multiple > upper:
                raise ExecutionBlocked("BASKET_STOP_MAX_BELOW_M1_VOLATILITY")
            distance = min(upper, max(lower, distance))
            stop = grid_price(entry - direction * distance, spec, ROUND_FLOOR if buy else ROUND_CEILING)
            if direction * (entry - stop) > upper + EPS:
                stop = round(stop + direction * spec.trade_tick_size, spec.digits)
            if direction * (entry - stop) < lower - EPS:
                raise ExecutionBlocked("BASKET_STOP_RANGE_HAS_NO_VALID_PRICE")
        if cfg.get("target_distance"):
            target = entry + direction * cfg["target_distance"]
        elif signal["target"]:
            target = entry * signal["target"] / signal["anchor"]
        else:
            raise ExecutionBlocked("TAKE_PROFIT_REQUIRED")
        return (grid_price(stop, spec, ROUND_FLOOR if buy else ROUND_CEILING),
                grid_price(target, spec, ROUND_CEILING if buy else ROUND_FLOOR))

    def paced_volume(self, basket, spec, side, entry, account, leg="MARKET"):
        cfg = basket["payload"]["live_config"]
        volume = Decimal(str(cfg["limit_leg_lot"] if leg == "LIMIT"
                             else cfg.get("market_leg_lot") or cfg["individual_lot"]))
        step = Decimal(str(spec.volume_step))
        if step <= 0 or not Decimal(str(spec.volume_min)) <= volume <= Decimal(str(spec.volume_max)) or volume % step:
            raise ExecutionBlocked("INVALID_BROKER_VOLUME")
        margin = money(self.adapter.mt5.order_calc_margin(side, spec.name, float(volume), entry))
        if margin < 0 or margin > account.margin_free:
            raise ExecutionBlocked("INSUFFICIENT_BROKER_MARGIN")
        return float(volume)

    def paced_enter(self, basket):
        a, data = self.adapter, basket["payload"]
        cfg, signal = data["live_config"], data["signal"]
        commands = {c["payload"]["basket_execution_id"]: c for c in self.manager.commands(basket["id"]) if c["action"] == "ENTRY"}
        if any(c["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING") for c in commands.values()):
            raise ExecutionBlocked("UNCERTAIN_ORDER_RECONCILIATION_REQUIRED")
        slots = [s for s in data["entries"] if not commands.get(s["id"]) or commands[s["id"]]["state"] == "QUEUED"]
        if not slots:
            data["entry_complete"] = True
            return True
        now = ms()
        with a.db.read_connection() as connection:
            if now < setting(connection, "basket_last_submission:" + a.aid, 0) + cfg["entry_interval_ms"]:
                return False
        if now < data.get("next_attempt_ms", 0):
            return False
        account = a.require_identity()
        self.netting_entry_guard(basket, account)
        a.store.gate(a.aid, paced=True)
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        spec, tick = a.quote(basket["symbol"], profile, spread_independent=True)
        require_gold_contract(spec, a.config["mode"], paced=True)
        buy = signal["side"] == "BUY"
        side = a.mt5.ORDER_TYPE_BUY if buy else a.mt5.ORDER_TYPE_SELL
        entry = tick.ask if buy else tick.bid
        if not commands:
            if signal.get("inherited_levels"):
                market_lot = Decimal(str(cfg.get("market_leg_lot") or cfg["individual_lot"]))
                limit_lot = Decimal(str(cfg["limit_leg_lot"]))
                intended = sum(limit_lot if slot.get("leg") == "LIMIT" else market_lot for slot in slots)
                cap = cfg.get("max_intended_lots")
                if cap is not None and intended > Decimal(str(cap)):
                    raise ExecutionBlocked("BASKET_INTENDED_VOLUME_LIMIT")
                # Reserve the configured initial capacity across the two legs.
                lots = sorted(limit_lot if slot.get("leg") == "LIMIT" else market_lot for slot in slots)
                lot = float(sum(lots[:cfg["min_entries"]]))
            else:
                lot = self.paced_volume(basket, spec, side, entry, account) * cfg["min_entries"]
            margin = money(a.mt5.order_calc_margin(side, spec.name, lot, entry))
            if margin < 0 or margin > account.margin_free:
                raise ExecutionBlocked("INSUFFICIENT_MARGIN_FOR_MINIMUM_ENTRIES")
        slot = slots[0]
        lifetime = signal["expires_ms"] - ms()
        if lifetime <= 0:
            raise ExecutionBlocked("DEPARTMENT_C_SIGNAL_EXPIRED")
        if slot["id"] in commands:
            rid = commands[slot["id"]]["id"]
        else:
            leg = slot.get("leg", "MARKET")
            payload = dict(basket_id=basket["id"], basket_execution_id=slot["id"], basket_live=True,
                           basket_signal_id=signal["id"], symbol=basket["symbol"], side=signal["side"], order_type=leg)
            if leg == "LIMIT":
                if "limit_anchor" in signal:
                    limit_price = grid_price(signal["limit_anchor"], spec, ROUND_FLOOR if buy else ROUND_CEILING)
                else:
                    plan = inherited_order_plan(signal, spec) if signal.get("inherited_levels") else signal
                    limit_price = plan["anchor"]
                payload.update(price=limit_price, limit_expiry_seconds=cfg["limit_expiry_seconds"])
            rid, _ = a.store.submit(a.aid, "ENTRY", payload, "basket-live:" + slot["id"], lifetime)
        result = a.execute(rid)
        data["next_attempt_ms"] = now + cfg["entry_interval_ms"]
        data.pop("waiting_reason", None)
        if result["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING"):
            raise ExecutionBlocked("UNCERTAIN_ORDER_RECONCILIATION_REQUIRED")
        data["entry_complete"] = len(slots) == 1
        return True

    def plan(self, basket):
        a, p = self.adapter, basket["payload"]
        cfg, signal = p["live_config"], p["signal"]
        account = a.require_identity()
        if basket["strategy"] == "DEPARTMENT_AB":
            self.plan_pair(basket, account)
            return
        if a.config["mode"] != p.get("account_mode", "LIVE"):
            raise ExecutionBlocked("BASKET_ACCOUNT_MODE_MISMATCH")
        if getattr(account, "margin_mode", None) != getattr(a.mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2):
            raise ExecutionBlocked("HEDGING_ACCOUNT_REQUIRED")
        a.store.gate(a.aid)
        a.reconcile()
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        if not a.mt5.symbol_select(basket["symbol"], True):
            raise ExecutionBlocked("SYMBOL_UNAVAILABLE")
        spec, tick = a.quote(basket["symbol"], profile)
        require_gold_contract(spec, a.config["mode"])
        buy = signal["side"] == "BUY"
        side = a.mt5.ORDER_TYPE_BUY if buy else a.mt5.ORDER_TYPE_SELL
        entry = tick.ask if buy else tick.bid
        if signal.get("inherited_levels"):
            plan = inherited_order_plan(signal, spec)
            stop, target = plan["stop"], plan["target"]
            validate_scalp_execution(signal, tick, entry)
            if plan is not signal:
                validate_scalp_execution(plan, tick, entry)
            if signal.get("max_entry_deviation_price") and abs(entry - signal["anchor"]) > signal["max_entry_deviation_price"]:
                raise ExecutionBlocked("DEPARTMENT_C_PRICE_DEVIATION")
        else:
            stop = grid_price(entry * signal["stop"] / signal["anchor"], spec,
                              ROUND_FLOOR if buy else ROUND_CEILING)
            target = (grid_price(entry * signal["target"] / signal["anchor"], spec,
                                 ROUND_CEILING if buy else ROUND_FLOOR) if signal["target"] else None)
        a.levels(spec, tick, side, entry, stop, target, optional_tp=True)
        exposure, symbol_exposure = a.limits(account, spec.name, profile)
        costs = per_lot_cost(a, spec, side, entry, stop, profile)
        margin = money(a.mt5.order_calc_margin(side, spec.name, 1.0, entry))
        contract = money(getattr(spec, "trade_contract_size", None))
        if margin <= 0 or contract <= 0:
            raise ExecutionBlocked("INVALID_BROKER_CONTRACT")
        if getattr(account, "margin", 0) and account.margin_level < cfg["min_margin_level"]:
            raise ExecutionBlocked("MINIMUM_MARGIN_LEVEL")
        # New baskets can compound realized balance, with equity reducing sizing during drawdown.
        basis = min(account.equity, account.balance) if cfg["risk_basis"] == "EQUITY" else account.balance
        budget = min(basis * cfg["risk_percent"] / 100, cfg["max_loss"])
        active = list(a.positions) + list(a.orders)
        count = min(cfg["trades_per_signal"], profile.max_positions - len(active),
                    profile.max_per_symbol - sum(x.symbol == spec.name for x in active))
        if count < 2 or (count < cfg["trades_per_signal"] and cfg["minimum_lot_policy"] == "REJECT"):
            raise ExecutionBlocked("BASKET_POSITION_CAPACITY")
        free = max(0, account.margin_free - account.equity * float(profile.min_free_margin_percent) / 100)
        total = min(budget / costs, free / margin, float(profile.account_lot_cap) - exposure,
                    float(profile.symbol_lot_cap) - symbol_exposure,
                    cfg["max_exposure_units"] / contract - symbol_exposure)
        volumes = split_volume(total, spec.volume_min, min(spec.volume_max, float(profile.lot_cap)),
                               spec.volume_step, count, cfg["minimum_lot_policy"] == "REDUCE")
        if len(volumes) < 2:
            raise ExecutionBlocked("MT5_BASKET_MINIMUM_ENTRIES")
        for index, slot in enumerate(p["entries"]):
            if index < len(volumes):
                slot.update(volume=volumes[index], risk_budget=budget * volumes[index] / sum(volumes))
            else:
                slot.update(state="CANCELLED", reason="VOLUME_OR_POSITION_CAPACITY")
        p.pop("waiting_reason", None)
        p.update(plan=dict(stop_loss=stop, take_profit=target, planned_entry=entry, risk_budget=budget),
                 worker_started_ms=ms())
        with a.db.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT state,payload FROM baskets WHERE id=?", (basket["id"],)).fetchone()
            global_cfg = check_entry_controls(connection, {**basket, "state": row["state"],
                                                             "payload": json.loads(row["payload"])})
            reservations = connection.execute(
                "SELECT sum(j.reserved_units),sum(j.account_id=?) FROM basket_live_jobs j "
                "JOIN baskets b ON j.basket_id=b.id WHERE b.state!='CLOSED' AND j.reserved_units>0 "
                "AND b.strategy='DEPARTMENT_C' AND coalesce(json_extract(b.payload,'$.account_mode'),'LIVE')=?",
                (a.aid, a.config["mode"]),
            ).fetchone()
            units = sum(volumes) * contract
            if (reservations[1] or 0) >= cfg["max_active_baskets"]:
                raise ExecutionBlocked("LIVE_BASKET_ACCOUNT_LIMIT")
            if (reservations[0] or 0) + units > global_cfg["max_exposure_units"] + 1e-7:
                raise ExecutionBlocked("LIVE_BASKET_AGGREGATE_EXPOSURE_LIMIT")
            connection.execute("UPDATE basket_live_jobs SET reserved_units=? WHERE basket_id=?",
                               (units, basket["id"]))
            connection.execute("UPDATE baskets SET payload=? WHERE id=?", (json.dumps(p), basket["id"]))

    def plan_pair(self, basket, account):
        from .pairs import sizing

        a, p = self.adapter, basket["payload"]
        cfg, signal = p["live_config"], p["signal"]
        if a.config["mode"] != p["account_mode"]:
            raise ExecutionBlocked("PAIR_ACCOUNT_MODE_MISMATCH")
        if getattr(account, "margin_mode", None) != getattr(a.mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2):
            raise ExecutionBlocked("HEDGING_ACCOUNT_REQUIRED")
        a.store.gate(a.aid)
        a.reconcile()
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        if not a.mt5.symbol_select(basket["symbol"], True):
            raise ExecutionBlocked("SYMBOL_UNAVAILABLE")
        spec, quote = a.wait_entry_quote(basket["symbol"], profile, signal["expires_ms"])
        if account.margin and account.margin_level < cfg["min_margin_level"]:
            raise ExecutionBlocked("MINIMUM_MARGIN_LEVEL")
        exposure, symbol_exposure = a.limits(account, spec.name, profile)
        volumes, budget, stop, target, entry, contract = sizing(
            a, profile, spec, quote, account, signal, cfg, list(a.positions)+list(a.orders),
            exposure, symbol_exposure,
        )
        for index, slot in enumerate(p["entries"]):
            if index < len(volumes):
                slot.update(volume=volumes[index], risk_budget=budget*volumes[index]/sum(volumes))
            else:
                slot.update(state="CANCELLED", reason="VOLUME_OR_POSITION_CAPACITY")
        p.update(plan=dict(stop_loss=stop, take_profit=target, planned_entry=entry, risk_budget=budget,
                           basket_pair=signal["symbol"], pair_max_spread_points=cfg["max_spread_points"],
                           pair_max_slippage_points=cfg["max_slippage_points"]), worker_started_ms=ms())
        with a.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            stored = c.execute("SELECT state,payload FROM baskets WHERE id=? AND account_id=?",
                               (basket["id"], a.aid)).fetchone()
            limits = check_entry_controls(c, {**basket, "state": stored["state"],
                                             "payload": json.loads(stored["payload"])})
            reserved, cycles = c.execute(
                "SELECT sum(j.reserved_units),sum(b.account_id=?) FROM basket_live_jobs j "
                "JOIN baskets b ON b.id=j.basket_id WHERE b.state!='CLOSED' AND j.reserved_units>0 "
                "AND b.strategy='DEPARTMENT_AB' AND json_extract(b.payload,'$.signal.symbol')=?",
                (a.aid, signal["symbol"]),
            ).fetchone()
            units = sum(volumes) * contract
            if (cycles or 0) >= cfg["max_active_baskets"]:
                raise ExecutionBlocked("PAIR_ACCOUNT_BASKET_LIMIT")
            if (reserved or 0) + units > limits["max_exposure_units"] + 1e-7:
                raise ExecutionBlocked("PAIR_AGGREGATE_EXPOSURE_LIMIT")
            c.execute("UPDATE basket_live_jobs SET reserved_units=? WHERE basket_id=?", (units, basket["id"]))
            c.execute("UPDATE baskets SET payload=? WHERE id=?", (json.dumps(p), basket["id"]))

    def enter(self, basket):
        a, p = self.adapter, basket["payload"]
        with a.db.read_connection() as connection:
            check_entry_controls(connection, basket)
        if p["live_config"].get("execution_mode"):
            return self.paced_enter(basket)
        if not p.get("plan"):
            self.plan(basket)
        known = {c["payload"].get("basket_execution_id"): c
                 for c in self.manager.commands(basket["id"]) if c["action"] == "ENTRY"}
        for slot in p["entries"]:
            if slot["state"] == "CANCELLED":
                continue
            prior = known.get(slot["id"])
            if prior and prior["state"] != "QUEUED":
                if prior["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING"):
                    raise ExecutionBlocked("UNCERTAIN_ORDER_RECONCILIATION_REQUIRED")
                continue
            signal = p["signal"]
            with a.db.read_connection() as connection:
                check_entry_controls(connection, self.manager.get(a.aid, basket["id"]))
            lifetime = signal["expires_ms"] - ms()
            if lifetime <= 0:
                raise ExecutionBlocked("DEPARTMENT_C_SIGNAL_EXPIRED")
            if prior:
                rid = prior["id"]
            else:
                payload = dict(basket_id=basket["id"], basket_execution_id=slot["id"],
                               basket_live=True, basket_signal_id=signal["id"], symbol=basket["symbol"],
                               side=signal["side"], order_type="MARKET", volume=slot["volume"],
                               basket_entry_risk=slot["risk_budget"], **p["plan"])
                rid, _ = a.store.submit(a.aid, "ENTRY", payload, "basket-live:" + slot["id"], lifetime)
            result = a.execute(rid)
            if result["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING") or result["result"].get("risk_violation"):
                raise ExecutionBlocked(result["result"].get("risk_violation") or "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED")

    def manage(self, basket, legacy, *, paced_only=False):
        a, p = self.adapter, basket["payload"]
        paced = basket["strategy"] == STRATEGY and bool(p["live_config"].get("execution_mode"))
        if basket["state"] == "ENTRY_PENDING":
            try:
                if self.enter(basket) is False and paced_only:
                    return
            except ExecutionBlocked as exc:
                if (paced and exc.code == "STALE_QUOTE" and p["signal"]["expires_ms"] > ms()):
                    if p.get("waiting_reason") != "WAITING_FOR_FRESH_QUOTE":
                        p["waiting_reason"] = "WAITING_FOR_FRESH_QUOTE"
                        self.manager.save(basket)
                    return
                if (exc.code == "SPREAD_LIMIT" and basket["strategy"] == STRATEGY
                        and p.get("account_mode") == "DEMO" and not p.get("plan")
                        and p["signal"]["expires_ms"] > ms()):
                    if p.get("waiting_reason") != "WAITING_FOR_SPREAD":
                        p["waiting_reason"] = "WAITING_FOR_SPREAD"
                        self.manager.save(basket)
                    return  # Next worker tick rechecks the signal, both switches and the broker quote.
                wait = p.pop("waiting_reason", None)
                if p["signal"]["expires_ms"] <= ms() and exc.code in (
                    "SPREAD_LIMIT", "STALE_QUOTE", "LIVE_BASKET_ENTRY_EXPIRED_OR_CLOSED"
                ):
                    if wait == "WAITING_FOR_SPREAD":
                        exc = ExecutionBlocked("SIGNAL_EXPIRED_WAITING_FOR_SPREAD")
                    elif wait == "WAITING_FOR_FRESH_QUOTE":
                        exc = ExecutionBlocked("SIGNAL_EXPIRED_WAITING_FOR_FRESH_QUOTE")
                p["last_error"] = exc.code
                if paced:
                    p["entry_complete"] = True
                commands = self.manager.commands(basket["id"])
                known = {c["payload"].get("basket_execution_id") for c in commands}
                for command in commands:
                    if command["action"] == "ENTRY" and command["state"] == "QUEUED":
                        a.store.finish(command["id"], "CANCELLED", {"reason": exc.code})
                for slot in p["entries"]:
                    if slot["id"] not in known and slot["state"] == "QUEUED":
                        state = "CANCELLED" if exc.code.startswith("SIGNAL_EXPIRED_WAITING_FOR_") else "REJECTED"
                        slot.update(state=state, reason=exc.code)
                if exc.code == "BROKER_FILL_SLIPPAGE_LIMIT":
                    p["exit_reason"] = exc.code
                self.manager.save(basket)
            legacy.recovery.reconcile(basket)
        else:
            legacy.recovery.reconcile(basket)
        if basket["state"] in ("CLOSED", "RECOVERY_REQUIRED"):
            return
        if basket["state"] in ("EXIT_PENDING", "PARTIALLY_CLOSED"):
            for command in self.manager.commands(basket["id"]):
                if command["action"] == "ENTRY" and command["state"] == "QUEUED":
                    a.store.finish(command["id"], "CANCELLED", {"reason": "BASKET_EXIT_REQUESTED"})
            legacy.close(basket)
            legacy.recovery.reconcile(self.manager.get(a.aid, basket["id"]))
            return
        if paced_only:
            return
        cfg, metrics = p["live_config"], p["metrics"]
        positions = p.get("positions", [])
        if not positions:
            return
        account = a.mt5.account_info()
        if account is None:
            raise ExecutionBlocked("BROKER_DISCONNECTED")
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        if paced:
            if capture_enabled(basket):
                # Check the profit targets before submitting protective modifications.
                self.monitor_micro_profit([basket], legacy)
                basket = self.manager.get(a.aid, basket["id"])
                if basket["state"] not in ("ACTIVE", "ENTRY_PENDING", "MANAGING"):
                    return
                positions = basket["payload"].get("positions", [])
            self.trail_owned(basket, legacy, positions, profile)
            return
        risk_reasons: list[str] = []
        try:
            a.limits(account, basket["symbol"], profile)
        except ExecutionBlocked as exc:
            risk_reasons = exc.reasons
        spread_breach = False
        if cfg.get("exit_on_spread_breach"):
            try:
                spec, tick = a.reduction_quote(basket["symbol"], profile)
                spread_breach = (tick.ask-tick.bid)/spec.point > profile.max_spread_points
            except ExecutionBlocked:
                pass  # Await a valid broker quote for a price-triggered exit.
        reason = next((code for condition, code in (
            (any(not pos.get("sl") for pos in positions), "MISSING_PROTECTIVE_STOP"),
            (bool(set(risk_reasons) & {"DAILY_LOSS_LOCK", "DRAWDOWN_LOCK"}), "ACCOUNT_RISK_EXIT"),
            (bool(account.margin and account.margin_level < cfg["min_margin_level"]), "MARGIN_LEVEL_EXIT"),
            (spread_breach, "BASKET_SPREAD_EXIT"),
            (metrics["net_pnl"] <= -cfg["max_loss"], "BASKET_MAX_LOSS"),
            (metrics["duration_seconds"] >= cfg["max_holding_seconds"], "BASKET_MAX_HOLDING_TIME"),
            (metrics["net_pnl"] >= cfg["profit_target"], "BASKET_NET_PROFIT_TARGET"),
        ) if condition), None)
        if reason:
            self.manager.request_close(a.aid, basket["id"], reason)
            legacy.close(self.manager.get(a.aid, basket["id"]))
            legacy.recovery.reconcile(self.manager.get(a.aid, basket["id"]))
        elif cfg["trailing_enabled"] or cfg.get("break_even_enabled") or basket["strategy"] == "DEPARTMENT_AB":
            self.trail(basket, legacy, positions, profile)

    def trail_owned(self, basket, legacy, positions, profile):
        p = basket["payload"]
        current = self.adapter.db.setting(account_key(basket["account_id"], p["account_mode"]), {})
        cfg = current if current.get("trail_existing") else p["live_config"]
        if current.get("trailing_enabled") is False or not cfg.get("trailing_enabled"):
            return
        self.trail(basket, legacy, positions, profile, trailing_config=cfg)

    def trail(self, basket, legacy, positions, profile, trailing_config=None):
        a, p = self.adapter, basket["payload"]
        cfg = trailing_config or p["live_config"]
        spec, tick = a.reduction_quote(basket["symbol"], profile)
        prior = self.manager.commands(basket["id"])
        profit_trailing = capture_enabled(basket) and (
            cfg.get("trailing_activation_net") is not None or cfg.get("trailing_min_locked_net")
            or cfg.get("trailing_atr_multiplier")
        )
        structure = self.m1_structure(spec.name) if profit_trailing and cfg.get("trailing_atr_multiplier") else None
        for position in positions:
            reductions = [c for c in prior if c["action"] == "CLOSE"
                          and c["payload"].get("ticket") == position["ticket"]]
            if any(c["state"] in UNRESOLVED for c in reductions):
                continue
            if reductions and reductions[-1]["state"] == "PARTIALLY_FILLED":
                order = reductions[-1]["result"].get("order")
                if order:
                    active = a.mt5.orders_get(ticket=order)
                    if active is None or active:
                        continue
            position_config = cfg
            if basket["strategy"] == "DEPARTMENT_AB":
                position_config = {**cfg, **a.db.setting(
                    f"basket_pair_position:{basket['id']}:{position['ticket']}", {})}
            buy = position["type"] == a.mt5.ORDER_TYPE_BUY
            direction = 1 if buy else -1
            mark = tick.bid if buy else tick.ask
            move = direction * (mark - position["price_open"])
            broker_gap = max(spec.trade_stops_level, spec.trade_freeze_level) * spec.point + spec.trade_tick_size
            candidates = []
            activation = cfg.get("trailing_activation_net") if profit_trailing else None
            if activation is None:
                activated = move >= cfg["trailing_activation"]
            else:
                from types import SimpleNamespace

                net = estimated_close_net(a.mt5, SimpleNamespace(**position), mark,
                                          p.get("broker_confirmed_deals", []), profile.cost_buffer_per_lot)
                activated = net is not None and reached(net, activation)
            if position_config["trailing_enabled"] and activated:
                distance = max(cfg["trailing_distance"], broker_gap)
                if structure:
                    distance = max(distance, structure[0] * cfg["trailing_atr_multiplier"])
                candidates.append(mark - direction * distance)
            if position_config.get("break_even_enabled") and move >= cfg["break_even_activation"]:
                breakeven = position["price_open"] + direction * cfg["break_even_offset"]
                if direction * (mark - breakeven) >= broker_gap:
                    candidates.append(breakeven)
            if not candidates:
                continue
            stop = grid_price(max(candidates, key=lambda candidate: direction*candidate),
                              spec, ROUND_FLOOR if buy else ROUND_CEILING)
            locked = cfg.get("trailing_min_locked_net", 0) if profit_trailing else 0
            if locked:
                stop = self.locked_stop(position, stop, locked, mark, broker_gap, spec, p, profile)
                if stop is None:
                    continue
            change = direction * (stop - position["sl"])
            if change <= 0 or change < cfg["trailing_min_change"]:
                continue
            changes = [c for c in prior if c["action"] == "MODIFY"
                       and c["payload"].get("ticket") == position["ticket"]]
            if changes and (changes[-1]["state"] in UNRESOLVED or
                            ms() < changes[-1]["payload"].get("trailing_at_ms", 0)
                            + 1000 * cfg["trailing_interval_seconds"]):
                continue
            if not trailing_config and len(changes) >= 3 and all(c["state"] == "REJECTED" for c in changes[-3:]):
                continue
            legacy.execution.send(basket, "MODIFY",
                                  {"ticket": position["ticket"], "stop_loss": stop,
                                   "take_profit": position["tp"], "trailing_at_ms": ms()},
                                  f"live-trail:{basket['id']}:{position['ticket']}:{len(changes)}")

    def locked_stop(self, position, candidate, minimum, mark, gap, spec, payload, profile):
        from types import SimpleNamespace

        pos = SimpleNamespace(**position)
        buy = pos.type == self.adapter.mt5.ORDER_TYPE_BUY
        direction = 1 if buy else -1
        rounding = ROUND_FLOOR if buy else ROUND_CEILING
        max_stop = grid_price(mark - direction * gap, spec, rounding)

        def qualifies(price):
            estimate = estimated_close_net(self.adapter.mt5, pos, price,
                                           payload.get("broker_confirmed_deals", []),
                                           profile.cost_buffer_per_lot)
            return estimate is not None and reached(estimate, minimum)

        if qualifies(candidate):
            return candidate
        if not qualifies(max_stop):
            return None
        step = spec.trade_tick_size
        low, high = 0, round(direction * (max_stop - candidate) / step)
        while high - low > 1:
            middle = (low + high) // 2
            price = round(candidate + direction * middle * step, spec.digits)
            if qualifies(price):
                high = middle
            else:
                low = middle
        return round(candidate + direction * high * step, spec.digits)

    def validate_entry(self, payload, request):
        a = self.adapter
        spec = a.mt5.symbol_info(request["symbol"])
        if spec is None:
            raise ExecutionBlocked("SYMBOL_UNAVAILABLE")
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        if payload.get("basket_pair"):
            from .pairs import check_quote, verify_contract

            verify_contract(spec, payload["basket_pair"])
            spec, tick = a.quote(request["symbol"], profile)
            check_quote(spec, tick, {"max_spread_points": payload["pair_max_spread_points"]})
            cap = payload["pair_max_slippage_points"]
            if cap is not None:
                actual = tick.ask if payload["side"] == "BUY" else tick.bid
                if abs(actual - payload["planned_entry"]) / spec.point > cap + 1e-6:
                    raise ExecutionBlocked("PAIR_SLIPPAGE_LIMIT")
                request["deviation"] = min(cap, request["deviation"])
        elif a.config["mode"] == "DEMO":
            require_gold_contract(spec, "DEMO")
        cost = per_lot_cost(a, spec, request["type"], request["price"], request["sl"], profile)
        if cost * request["volume"] > payload["basket_entry_risk"] + 1e-7:
            raise ExecutionBlocked("BASKET_ENTRY_RISK_BUDGET")
