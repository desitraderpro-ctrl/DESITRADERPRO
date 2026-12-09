"""Consume the existing Terminal A/B signals without changing Department C."""

import hashlib
import json
import logging
import math
import sqlite3
import threading
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from ..db import utc_now
from ..execution_store import ExecutionBlocked
from ..models import StrictModel
from .live import (
    LiveAccountSettings,
    grid_price,
    money,
    ms,
    per_lot_cost,
    put_setting,
    setting,
    split_volume,
)

KEY = "basket_pair_routing"
STRATEGY = "DEPARTMENT_AB"
PAIRS = {
    "BTCUSD": ("BTC", "USD"),
    "BTCUSDT": ("BTC", "USDT"),
    "XAUUSDT": ("XAU", "USDT"),
}
OPPORTUNITY_WINDOW_MS = 60000
log = logging.getLogger(__name__)

Pair = Literal["BTCUSD", "BTCUSDT", "XAUUSDT"]


class PairRisk(LiveAccountSettings):
    trades_per_signal: int = Field(default=1, ge=1, le=10)
    risk_percent: float = 0.25
    minimum_lot_policy: Literal["REJECT", "REDUCE"] = "REDUCE"
    auto_lot: bool = True
    fixed_lot: float = Field(default=0.01, gt=0, le=100)
    min_lot: float = Field(default=0.01, gt=0, le=100)
    max_lot: float = Field(default=0.10, gt=0, le=100)
    custom_stop: bool = False
    stop_mode: Literal["PRICE_DISTANCE", "PERCENT", "RISK_BUDGET"] = "PRICE_DISTANCE"
    stop_value: float = Field(default=1, gt=0, le=1000000)
    target_rr: float | None = Field(default=None, gt=0, le=20)
    break_even_enabled: bool = False
    break_even_activation: float = Field(default=1, gt=0, le=1000000)
    break_even_offset: float = Field(default=0, ge=0, le=1000000)
    max_spread_points: int | None = Field(default=None, ge=1, le=100000)
    max_slippage_points: int | None = Field(default=None, ge=0, le=100000)

    @model_validator(mode="after")
    def valid_limits(self):
        if self.min_lot > self.max_lot or self.stop_mode == "PERCENT" and self.stop_value >= 100:
            raise ValueError("Invalid pair lot or percentage stop limits")
        return self


class PairSelection(StrictModel):
    enabled: bool = False
    accounts: list[str] = Field(default_factory=list, max_length=100)
    pairs: list[Pair] = Field(default_factory=list, max_length=3)
    mode: Literal["DEMO", "LIVE"] = "DEMO"
    policy: Literal["INDEPENDENT", "AGREEMENT", "LATEST", "PRIORITY"] = "AGREEMENT"
    priority: Literal["A", "B"] = "A"
    freshness_ms: int = Field(default=15000, ge=1000, le=60000)
    conflict_window_ms: int = Field(default=2000, ge=250, le=10000)
    defaults: PairRisk = Field(default_factory=PairRisk)
    pair_overrides: dict[Pair, dict] = Field(default_factory=dict)
    account_overrides: dict[str, dict] = Field(default_factory=dict, max_length=100)
    account_pair_overrides: dict[str, dict[Pair, dict]] = Field(default_factory=dict, max_length=100)
    mappings: dict[str, dict[Pair, str]] = Field(default_factory=dict, max_length=100)
    default_account: str = ""
    max_exposure_units: dict[str, float] = Field(
        default_factory=lambda: {"BTCUSD": 1.0, "BTCUSDT": 1.0, "XAUUSDT": 10.0}
    )
    confirmed: bool = False

    @model_validator(mode="after")
    def validate_selection(self):
        if len(set(self.accounts)) != len(self.accounts) or len(set(self.pairs)) != len(self.pairs):
            raise ValueError("Each account and pair may be selected once")
        if set(self.max_exposure_units) != set(PAIRS) or any(
            not math.isfinite(value) or not 0 < value <= 1000000
            for value in self.max_exposure_units.values()
        ):
            raise ValueError("Provide a positive exposure limit for every A/B pair")
        for mapping in self.mappings.values():
            if any(not symbol or len(symbol) > 40 for symbol in mapping.values()):
                raise ValueError("Use exact broker symbols")
        accounts = set(self.accounts) | set(self.account_overrides) | set(self.account_pair_overrides)
        raw = self.model_dump()
        for aid in accounts | {""}:
            for pair in PAIRS:
                effective_config(raw, aid, pair)
        return self


def effective_config(config, aid, pair):
    return PairRisk.model_validate({
        **config.get("defaults", {}),
        **config.get("account_overrides", {}).get(aid, {}),
        **config.get("pair_overrides", {}).get(pair, {}),
        **config.get("account_pair_overrides", {}).get(aid, {}).get(pair, {}),
    }).model_dump(exclude={"confirmed", "enabled", "broker_symbol"})


def configure(db, selection):
    if selection.enabled and not (selection.confirmed and selection.accounts and selection.pairs):
        raise ExecutionBlocked("PAIR_ROUTING_CONFIRMATION_REQUIRED")
    with db.connection() as c:
        c.execute("BEGIN IMMEDIATE")
        ids = {a[0]: a[1] for a in c.execute(
            "SELECT id,mode FROM accounts WHERE status!='CREDENTIALS_REVOKED'"
        )}
        if any(ids.get(aid) != selection.mode for aid in selection.accounts):
            raise ExecutionBlocked("PAIR_ACCOUNT_MODE_MISMATCH")
        if selection.default_account and selection.default_account not in ids:
            raise ExecutionBlocked("PAIR_DEFAULT_ACCOUNT_UNAVAILABLE")
        if selection.enabled and setting(c, "kill_switch", False):
            raise ExecutionBlocked("KILL_SWITCH_ACTIVE")
        current = setting(c, KEY, {})
        saved = selection.model_dump(exclude={"confirmed"})
        prior_mappings = current.get("mappings", {})
        for aid, mappings in selection.mappings.items():
            changed = {pair: symbol for pair, symbol in mappings.items()
                       if symbol != prior_mappings.get(aid, {}).get(pair)}
            if not changed:
                continue
            account = c.execute("SELECT symbols FROM accounts WHERE id=? AND status!='CREDENTIALS_REVOKED'",
                                (aid,)).fetchone()
            available = contract_options(c, aid, json.loads(account[0])) if account else {}
            if any(symbol not in available.get(pair, []) for pair, symbol in changed.items()):
                raise ExecutionBlocked("PAIR_BROKER_SYMBOL_UNVERIFIED")
        saved.update(revision=current.get("revision", 0) + 1, changed_ms=ms())
        put_setting(c, KEY, saved)
    return saved


def disarm(db):
    with db.connection() as c:
        c.execute("BEGIN IMMEDIATE")
        config = setting(c, KEY, {})
        if config.get("enabled"):
            config.update(enabled=False, revision=config["revision"] + 1)
            put_setting(c, KEY, config)


def source_rows(terminal, now):
    """Read small snapshots under the existing locks, without consuming their histories."""
    scalping = terminal.scalping
    with scalping.condition:
        active = {symbol for symbol, row in scalping.latest.items()
                  if scalping.state == "running" and row.get("ready") is True}
        a_rows = [dict(row) for row in scalping.history if row.get("symbol") in active
                  and row.get("status") == "ACTIVE"
                  and row.get("expires_at_ms", 0) > now]
    with terminal._condition:
        b_rows = [dict(row) for row in terminal.latest.get("symbols", {}).values()
                  if terminal.state == "running" and row.get("ready") is True
                  and row.get("signal_id")]
    return [("A", row) for row in a_rows] + [("B", row) for row in b_rows]


def normalize(department, row, now, freshness_ms):
    if department not in ("A", "B"):
        raise ValueError("SIGNAL_DEPARTMENT_INVALID")
    stamp, expires = row.get("issued_at_ms"), row.get("expires_at_ms")
    side = row.get("action")
    source_id = row.get("id") if department == "A" else row.get("signal_id")
    market = row.get("source_symbol")
    provenance = row.get("provenance") or {}
    if market != provenance.get("source_symbol"):
        raise ValueError("SIGNAL_PROVENANCE_MISMATCH")
    if market in ("BTC", "BTCUSD", "BTCUSDT") and row.get("symbol") == "BTCUSD":
        family = "BTC"
    elif market == "XAUUSDT" and row.get("symbol") == "XAUUSD":
        family = "XAU"
    else:
        raise ValueError("SIGNAL_INSTRUMENT_UNSUPPORTED")
    if (not isinstance(source_id, str) or not source_id or len(source_id) > 128
            or side not in ("BUY", "SELL") or type(stamp) is not int
            or type(expires) is not int or stamp > now + 1000 or stamp >= expires
            or row.get("status") != "ACTIVE" and department == "A"
            or row.get("ready") is not True and department == "B"
            or (row.get("timeframe") if department == "A"
                else (row.get("quality") or {}).get("timeframe")) not in ("M1", "1m")):
        raise ValueError("SIGNAL_INVALID")
    expires = min(expires, stamp + freshness_ms)
    if expires <= now:
        raise ValueError("SIGNAL_STALE")
    entry = float(row.get("entry", row.get("entry_reference")) or 0)
    stop = float(row.get("stop", row.get("stop_loss_reference")) or 0)
    targets = row.get("targets", row.get("take_profit_references")) or []
    target = float(targets[0]) if targets and targets[0] is not None else None
    sign = 1 if side == "BUY" else -1
    if (not all(math.isfinite(value) and value > 0 for value in (entry, stop))
            or sign * (entry - stop) <= 0 or target is not None
            and (not math.isfinite(target) or target <= 0 or sign * (target - entry) <= 0)):
        raise ValueError("SIGNAL_PROTECTIVE_LEVELS_INVALID")
    confidence = row.get("confidence")
    if not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
        confidence = None
    return {"original_signal_id": source_id, "source_department": department, "source_symbol": market,
            "family": family, "side": side, "issued_ms": stamp, "expires_ms": expires,
            "anchor": entry, "stop": stop, "target": target, "confidence": confidence}


def decisions(signals, config, pair, now):
    compatible = [s for s in signals if s["family"] == PAIRS[pair][0]]
    for signal in signals:
        if signal["family"] != PAIRS[pair][0]:
            yield signal, "PAIR_MISMATCH"
    if not compatible:
        return
    ordered = sorted(compatible, key=lambda s: (s["issued_ms"], s["source_department"],
                                                s["original_signal_id"]), reverse=True)
    window = config["conflict_window_ms"]
    current = [s for s in ordered if ordered[0]["issued_ms"] - s["issued_ms"] <= window]
    policy = config["policy"]
    agreed = len({s["source_department"] for s in current}) == 2 and len({s["side"] for s in current}) == 1
    if policy == "INDEPENDENT":
        selected = [next(s for s in current if s["side"] == side) for side in dict.fromkeys(s["side"] for s in current)]
    elif policy == "AGREEMENT":
        selected = current[:1] if agreed else []
    elif policy == "PRIORITY":
        selected = [next((s for s in current if s["source_department"] == config["priority"]), current[0])]
    else:
        selected = current[:1]
    for signal in ordered:
        if signal in selected:
            # Let a second stream arrive before acting under a tiebreaking policy.
            reason = ("ACCEPTED" if policy in ("AGREEMENT", "INDEPENDENT") or
                      now - signal["issued_ms"] >= min(window, 500) else "COLLECTING_SIGNAL_CONTEXT")
        elif signal not in current:
            reason = "OUTSIDE_CONFLICT_WINDOW"
        elif policy == "AGREEMENT" and not agreed:
            reason = "DEPARTMENT_CONFLICT" if len({s["side"] for s in current}) > 1 else "AWAITING_DEPARTMENT_AGREEMENT"
        else:
            reason = "DUPLICATE_OPPORTUNITY" if signal["side"] in {s["side"] for s in selected} else "CONFLICT_POLICY_REJECTED"
        yield signal, reason


def contract_matches(spec, pair):
    base, quote = PAIRS[pair]
    currencies = spec.get("currency_base"), spec.get("currency_profit")
    if currencies == (base, quote):
        return True
    # A broker's BTC/USD CFD can report both currencies as USD. Use the exact
    # native name, contract description, and broker catalog path in that case.
    path = str(spec.get("path", "")).replace("\\", "/").casefold().split("/")
    description = " ".join(str(spec.get("description", "")).casefold().split())
    return (
        pair == "BTCUSD" and currencies == ("USD", "USD")
        and spec.get("name") == "BTCUSD" and spec.get("custom") is False
        and spec.get("trade_calc_mode") == 4
        and path[0] == "cryptocurrencies" and path[-1] == "btcusd"
        and description == "bitcoin vs us dollar"
    )


def contract_options(c, aid, symbols):
    matches: dict[str, list[str]] = {pair: [] for pair in PAIRS}
    for name, raw in c.execute(
        "SELECT symbol,payload FROM symbol_mappings WHERE account_id=? "
        "AND symbol IN (SELECT value FROM json_each(?))", (aid, json.dumps(symbols)),
    ):
        spec = json.loads(raw)
        for pair in PAIRS:
            if contract_matches(spec, pair) and name not in matches[pair]:
                matches[pair].append(name)
    return matches


def resolve_symbol(pair, explicit, matches):
    if explicit:
        return explicit if explicit in matches else None
    return pair if pair in matches else matches[0] if len(matches) == 1 else None


def symbol_for(c, config, aid, pair, symbols):
    explicit = config["mappings"].get(aid, {}).get(pair)
    return resolve_symbol(pair, explicit, contract_options(c, aid, symbols)[pair])


def distribute(db, config, pair, signal):
    jobs: list[tuple[str, str]] = []
    if pair not in PAIRS or signal["family"] != PAIRS[pair][0]:
        return jobs
    with db.connection() as c:
        c.execute("BEGIN IMMEDIATE")
        current = setting(c, KEY, {})
        if (not current.get("enabled") or current.get("revision") != config["revision"]
                or pair not in current["pairs"] or signal["issued_ms"] < current["changed_ms"]
                or signal["expires_ms"] <= ms() or setting(c, "paused", True)
                or setting(c, "kill_switch", False)):
            return jobs
        identity = (signal["source_department"], signal["original_signal_id"], pair)
        key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        record = {**signal, "id": f"AB-{key}", "source_key": key, "symbol": pair}
        if not c.execute("INSERT OR IGNORE INTO basket_live_signals VALUES(?,?,?,?,?)",
                         (key, record["id"], ms(), signal["expires_ms"], json.dumps(record))).rowcount:
            return jobs
        accounts = c.execute(
            "SELECT id,mode,status,symbols FROM accounts WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(current["accounts"]),),
        )
        for aid, mode, status, symbols in accounts:
            if mode != current["mode"] or status not in ("CONNECTED_READ_ONLY", "LIVE_LOCKED"):
                continue
            broker_symbol = symbol_for(c, current, aid, pair, json.loads(symbols))
            risk = effective_config(current, aid, pair)
            recent = c.execute(
                "SELECT 1 FROM baskets b JOIN basket_live_jobs j ON j.basket_id=b.id "
                "JOIN basket_live_signals s ON s.source_key=j.source_key "
                "WHERE b.account_id=? AND b.strategy=? AND s.received_ms>=? "
                "AND json_extract(s.payload,'$.symbol')=? AND json_extract(s.payload,'$.side')=? LIMIT 1",
                (aid, STRATEGY, ms() - OPPORTUNITY_WINDOW_MS, pair, signal["side"]),
            ).fetchone()
            if recent:
                continue
            bid = str(uuid4())
            slots = [{"id": str(uuid4()), "state": "QUEUED"} for _ in range(risk["trades_per_signal"])]
            payload = dict(signal=record, live_config=risk, global_revision=current["revision"],
                           account_mode=mode, created_epoch=ms() / 1000, distributed_ms=ms(),
                           entries=slots, position_ids=[], order_tickets=[], deal_tickets=[],
                           metrics={}, mfe=0, mae=0, layers=0, exit_reason=None)
            if broker_symbol is None:
                payload["last_error"] = "PAIR_BROKER_SYMBOL_UNVERIFIED"
                for slot in slots:
                    slot.update(state="REJECTED", reason=payload["last_error"])
            c.execute("INSERT INTO baskets VALUES(?,?,?,?,?,?,?,?)",
                      (bid, aid, broker_symbol or pair, STRATEGY, "ENTRY_PENDING" if broker_symbol else "CLOSED",
                       json.dumps(payload), utc_now(), record["id"]))
            c.execute("INSERT INTO basket_live_jobs VALUES(?,?,?,0)", (bid, key, aid))
            if broker_symbol:
                jobs.append((aid, bid))
    return jobs


def entry_controls(c, basket, now):
    payload = basket["payload"]
    config = setting(c, KEY, {})
    account = c.execute("SELECT mode,status FROM accounts WHERE id=?", (basket["account_id"],)).fetchone()
    pair = payload["signal"]["symbol"]
    if (not config.get("enabled") or config.get("revision") != payload["global_revision"]
            or pair not in config["pairs"] or basket["account_id"] not in config["accounts"]):
        raise ExecutionBlocked("PAIR_ROUTING_OFF_OR_CHANGED")
    if (not account or account[0] != config["mode"] or account[0] != payload["account_mode"]
            or account[1] not in ("CONNECTED_READ_ONLY", "LIVE_LOCKED")):
        raise ExecutionBlocked("PAIR_ACCOUNT_UNAVAILABLE")
    if setting(c, "paused", True):
        raise ExecutionBlocked("GLOBAL_PAUSE")
    if basket["state"] != "ENTRY_PENDING" or payload["signal"]["expires_ms"] <= now:
        raise ExecutionBlocked("PAIR_SIGNAL_EXPIRED_OR_CLOSED")
    return {"max_exposure_units": config["max_exposure_units"][pair]}


def verify_contract(spec, pair):
    fields = ("name", "description", "path", "currency_base", "currency_profit", "custom", "trade_calc_mode")
    if spec is None or not contract_matches({key: getattr(spec, key, None) for key in fields}, pair):
        raise ExecutionBlocked("PAIR_BROKER_CONTRACT_MISMATCH")


def check_quote(spec, tick, config):
    cap = config.get("max_spread_points")
    if cap is not None and (tick.ask - tick.bid) / spec.point > cap + 1e-6:
        raise ExecutionBlocked("PAIR_SPREAD_LIMIT")


def sizing(adapter, profile, spec, tick, account, signal, config, active, exposure, symbol_exposure):
    verify_contract(spec, signal["symbol"])
    check_quote(spec, tick, config)
    buy = signal["side"] == "BUY"
    sign = 1 if buy else -1
    side = adapter.mt5.ORDER_TYPE_BUY if buy else adapter.mt5.ORDER_TYPE_SELL
    entry = tick.ask if buy else tick.bid
    basis = min(account.equity, account.balance) if config["risk_basis"] == "EQUITY" else account.balance
    budget = min(basis * min(config["risk_percent"], float(profile.risk_percent)) / 100, config["max_loss"])
    count = min(config["trades_per_signal"], profile.max_positions - len(active),
                profile.max_per_symbol - sum(item.symbol == spec.name for item in active))
    if count < 1 or (count < config["trades_per_signal"] and config["minimum_lot_policy"] == "REJECT"):
        raise ExecutionBlocked("BASKET_POSITION_CAPACITY")
    if budget <= 0:
        raise ExecutionBlocked("BASKET_ENTRY_RISK_BUDGET")
    step = Decimal(str(spec.volume_step))
    minimum = float((Decimal(str(max(config["min_lot"], spec.volume_min))) / step)
                    .to_integral_value(rounding=ROUND_CEILING) * step)
    maximum = min(config["max_lot"], spec.volume_max, float(profile.lot_cap))
    if minimum > maximum:
        raise ExecutionBlocked("BASKET_MINIMUM_LOT_EXCEEDS_RISK_BUDGET")
    distance = abs(signal["stop"] - signal["anchor"]) * entry / signal["anchor"]
    if config["custom_stop"]:
        value = config["stop_value"]
        if config["stop_mode"] == "PRICE_DISTANCE":
            distance = value
        elif config["stop_mode"] == "PERCENT":
            distance = entry * value / 100
        else:
            reference_volume = minimum if config["auto_lot"] else config["fixed_lot"]
            probe = max(spec.trade_tick_size, spec.point)
            loss = money(adapter.mt5.order_calc_profit(side, spec.name, reference_volume,
                                                        entry, entry - sign * probe))
            allowance = min(value, budget / count) - reference_volume * float(profile.cost_buffer_per_lot)
            if loss >= 0 or allowance <= 0:
                raise ExecutionBlocked("PAIR_STOP_RISK_BUDGET")
            distance = allowance / abs(loss) * probe
    stop = grid_price(entry - sign * distance, spec, ROUND_FLOOR if buy else ROUND_CEILING)
    target_distance = (abs(entry - stop) * config["target_rr"] if config["target_rr"] else
                       abs(signal["target"] - signal["anchor"]) * entry / signal["anchor"]
                       if signal["target"] else None)
    target = (grid_price(entry + sign * target_distance, spec, ROUND_CEILING if buy else ROUND_FLOOR)
              if target_distance else None)
    adapter.levels(spec, tick, side, entry, stop, target, optional_tp=True)
    cost = per_lot_cost(adapter, spec, side, entry, stop, profile)
    margin = money(adapter.mt5.order_calc_margin(side, spec.name, 1.0, entry))
    contract = money(spec.trade_contract_size)
    if margin <= 0 or contract <= 0 or cost <= 0:
        raise ExecutionBlocked("INVALID_BROKER_CONTRACT")
    free = max(0, account.margin_free - account.equity * float(profile.min_free_margin_percent) / 100)
    lot_budget = min(budget / cost, free / margin, float(profile.account_lot_cap) - exposure,
                     float(profile.symbol_lot_cap) - symbol_exposure,
                     config["max_exposure_units"] / contract - symbol_exposure)
    if config["auto_lot"]:
        volumes = split_volume(lot_budget, minimum, maximum, spec.volume_step, count,
                               config["minimum_lot_policy"] == "REDUCE")
    else:
        fixed = float((Decimal(str(config["fixed_lot"])) / step).to_integral_value(rounding=ROUND_FLOOR) * step)
        if not minimum <= fixed <= maximum:
            raise ExecutionBlocked("PAIR_FIXED_LOT_OUT_OF_RANGE")
        if config["minimum_lot_policy"] == "REDUCE":
            count = min(count, max(0, math.floor((lot_budget + 1e-8) / fixed)))
        if not count or count * fixed > lot_budget + 1e-8:
            raise ExecutionBlocked("BASKET_MINIMUM_LOT_EXCEEDS_RISK_BUDGET")
        volumes = [fixed] * count
    return volumes, budget, stop, target, entry, contract


class PairClose(StrictModel):
    account_id: str = ""
    pair: Pair | None = None
    basket_id: str = ""
    selected_accounts: bool = False
    confirmed: bool = False


def close_baskets(db, manager, request):
    if not request.confirmed or not (
        request.pair or request.account_id or request.basket_id or request.selected_accounts
    ):
        raise ExecutionBlocked("PAIR_CLOSE_SCOPE_AND_CONFIRMATION_REQUIRED")
    with db.read_connection() as c:
        config = setting(c, KEY, {})
        matched = list(c.execute(
            "SELECT id,account_id FROM baskets WHERE strategy=? AND state!='CLOSED' "
            "AND (?='' OR account_id=?) AND (?='' OR id=?) "
            "AND (? IS NULL OR json_extract(payload,'$.signal.symbol')=?)",
            (STRATEGY, request.account_id, request.account_id, request.basket_id,
             request.basket_id, request.pair, request.pair),
        ))
    count = 0
    for bid, aid in matched:
        if request.account_id or request.basket_id or aid in config.get("accounts", []):
            manager.request_close(aid, bid, "PAIR_BASKET_CLOSE_REQUESTED")
            count += 1
    return {"close_requested": count, "broker_confirmation_pending": bool(count)}


class PairPositionAction(StrictModel):
    account_id: str
    basket_id: str
    ticket: int = Field(gt=0)
    action: Literal["CLOSE", "MODIFY", "PROTECTION"]
    idempotency_key: str = Field(min_length=8, max_length=128)
    stop_loss: float | None = Field(default=None, gt=0)
    take_profit: float | None = Field(default=None, gt=0)
    trailing_enabled: bool | None = None
    break_even_enabled: bool | None = None
    confirmed: bool = False


def position_action(db, manager, request, queue):
    if not request.confirmed:
        raise ExecutionBlocked("EXPLICIT_PAIR_POSITION_CONFIRMATION_REQUIRED")
    basket = manager.get(request.account_id, request.basket_id)
    owned = {p["ticket"]: p for p in basket["payload"].get("positions", [])}
    if basket["strategy"] != STRATEGY or basket["state"] == "CLOSED" or request.ticket not in owned:
        raise ExecutionBlocked("BASKET_POSITION_OWNERSHIP_MISMATCH")
    position = owned[request.ticket]
    payload = {"basket_id": basket["id"], "basket_live": True, "ticket": request.ticket}
    if request.action == "PROTECTION":
        # A separate setting avoids overwriting concurrent broker reconciliation.
        profile = {key: value for key, value in request.model_dump().items()
                   if key in ("trailing_enabled", "break_even_enabled") and value is not None}
        key = f"basket_pair_position:{basket['id']}:{request.ticket}"
        with db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            put_setting(c, key, {**setting(c, key, {}), **profile})
        return {"updated": True}
    if request.action == "MODIFY":
        if request.stop_loss is None and request.take_profit is None:
            raise ExecutionBlocked("PAIR_PROTECTIVE_LEVEL_REQUIRED")
        payload.update(
            stop_loss=request.stop_loss if request.stop_loss is not None else position["sl"],
            take_profit=request.take_profit if request.take_profit is not None else position["tp"],
            pair_position_modify=True,
        )
    return queue(request.account_id, request.action, payload, request.idempotency_key)


def report(db, distributor):
    with db.read_connection() as c:
        config = setting(c, KEY, PairSelection().model_dump(exclude={"confirmed"}))
        quotes = setting(c, "quote_cache", {})
        accounts = []
        for row in c.execute(
            "SELECT a.id,a.nickname,a.login,a.server,a.mode,a.status,a.symbols,a.snapshot,b.name,e.payload,a.risk "
            "FROM accounts a JOIN brokers b ON b.id=a.broker_id "
            "LEFT JOIN execution_controls e ON e.account_id=a.id "
            "WHERE a.status!='CREDENTIALS_REVOKED' ORDER BY a.nickname LIMIT 100"
        ):
            aid, nickname, login, server, mode, status, symbols, snapshot, broker, raw, raw_risk = row
            actual = json.loads(snapshot or "{}")
            account = actual.get("account", {})
            control = json.loads(raw or "{}")
            verification = control.get("verification", {})
            permitted = verification.get("operational") and 0 <= ms()/1000-verification.get("checked_epoch", 0) <= 10
            candidates = contract_options(c, aid, json.loads(symbols))
            mapped = {pair: resolve_symbol(pair, config["mappings"].get(aid, {}).get(pair), candidates[pair])
                      for pair in PAIRS}
            last_risk = setting(c, f"execution_risk:{aid}", {})
            profile = json.loads(raw_risk)
            pair_quotes = {}
            for pair, name in mapped.items():
                q = quotes.get(f"{aid}:{name}")
                if not q:
                    continue
                row_spec = c.execute("SELECT payload FROM symbol_mappings WHERE account_id=? AND symbol=?",
                                     (aid, name)).fetchone()
                point = float(json.loads(row_spec[0]).get("point") or 0) if row_spec else 0
                if point <= 0:
                    continue
                spread = (float(q["ask"])-float(q["bid"]))/point
                pair_cap = effective_config(config, aid, pair)["max_spread_points"]
                account_cap = profile.get("max_spread_points", 30)
                pair_quotes[pair] = {"spread_points": round(spread, 2), "at_ms": q["time_msc"],
                                     "spread_limit": min(account_cap, pair_cap) if pair_cap is not None else account_cap}
            accounts.append(dict(id=aid, nickname=nickname, login=login, server=server,
                                 mode=mode, status=status, broker=broker,
                                 selected=aid in config["accounts"], permission=bool(permitted),
                                 authorized=bool(control.get("authorized")),
                                 symbols=mapped, subscriptions=json.loads(symbols), contract_options=candidates,
                                 risk_status=last_risk, pair_quotes=pair_quotes,
                                 **{key: account.get(key) for key in (
                                     "balance", "equity", "margin_free", "currency")}))
        fleet = {row["id"]: row for row in accounts}
        baskets = []
        for bid, aid, broker_symbol, state, raw in c.execute(
            "SELECT id,account_id,symbol,state,payload FROM baskets WHERE strategy=? "
            "ORDER BY state='CLOSED',created DESC LIMIT 100", (STRATEGY,),
        ):
            payload = json.loads(raw)
            signal = payload["signal"]
            positions = []
            risk = payload["live_config"]
            for pos in payload.get("positions", []):
                override = setting(c, f"basket_pair_position:{bid}:{pos['ticket']}", {})
                positions.append({**pos, **{key: override.get(key, risk.get(key)) for key in (
                    "trailing_enabled", "break_even_enabled")}})
            entries = list(c.execute(
                "SELECT e.id,e.action,e.state,e.result,e.created FROM basket_commands bc "
                "JOIN execution_commands e ON e.id=bc.command_id WHERE bc.basket_id=? "
                "ORDER BY e.created DESC LIMIT 25", (bid,),
            ))
            baskets.append(dict(
                id=bid, account_id=aid, account=fleet.get(aid, {}).get("nickname", aid),
                broker=fleet.get(aid, {}).get("broker"), symbol=broker_symbol, state=state,
                pair=signal["symbol"], source_department=signal["source_department"],
                source_id=signal["original_signal_id"], side=signal["side"],
                positions=positions, metrics=payload.get("metrics", {}),
                reason=payload.get("last_error") or payload.get("exit_reason"),
                commands=[dict(id=rid, action=action, state=state_,
                               reason=json.loads(result).get("reason"), created=created)
                          for rid, action, state_, result, created in entries]))
    return dict(config=config, accounts=accounts, baskets=baskets, monitor=distributor.monitor,
                error=distributor.last_error, allowed_pairs=list(PAIRS))


class PairDistributor:
    def __init__(self, db, terminal, notify):
        self.db, self.terminal, self.notify = db, terminal, notify
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self.run, name="basket-pair-distributor", daemon=True)
        self.monitor = []
        self.attempted = {}
        self.last_error = None

    def evaluate(self, config, now):
        signals, monitor = [], []
        self.attempted = {key: expiry for key, expiry in self.attempted.items() if expiry > now}
        for department, row in source_rows(self.terminal, now):
            try:
                signals.append(normalize(department, row, now, config["freshness_ms"]))
            except (ValueError, TypeError, OverflowError) as exc:
                monitor.append({"source_department": department, "source_symbol": row.get("source_symbol"),
                                "reason": str(exc) if str(exc).startswith("SIGNAL_") else "SIGNAL_INVALID"})
        for pair in PAIRS:
            if pair not in config["pairs"]:
                continue
            for signal, reason in decisions(signals, config, pair, now):
                monitor.append({**signal, "pair": pair, "reason": reason})
                key = (config.get("revision"), pair, signal["source_department"], signal["original_signal_id"])
                if reason == "ACCEPTED" and not config["enabled"]:
                    monitor[-1]["reason"] = "MATCHED_ENTRIES_OFF"
                if reason == "ACCEPTED" and config["enabled"] and key not in self.attempted:
                    jobs = distribute(self.db, config, pair, signal)
                    self.attempted[key] = signal["expires_ms"]
                    for aid, bid in jobs:
                        try:
                            self.notify(aid, {"kind": "live_basket", "basket_id": bid})
                        except ExecutionBlocked:
                            pass  # Durable intent remains available on worker ticks.
        if not config["pairs"]:
            monitor.extend({**s, "reason": "NO_PAIR_SELECTED"} for s in signals)
        self.monitor = monitor[-100:]

    def run(self):
        defaults = PairSelection().model_dump(exclude={"confirmed"})
        while not self.stop_event.wait(0.15):
            try:
                self.evaluate(self.db.setting(KEY, defaults), ms())
                self.last_error = None
            except (sqlite3.Error, ValueError, TypeError, KeyError, OSError) as exc:
                self.last_error = type(exc).__name__
                log.warning("basket_pair_distribution_retry", extra={"error_type": self.last_error})
                self.stop_event.wait(1)

    def close(self):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=3)
