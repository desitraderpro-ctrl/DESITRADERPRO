"""Deterministic M1 decisions from observed official Terminal state only.

This module has no broker, network, or exchange adapter. Missing values stay missing.
"""

import hashlib
import json
import math
import threading
from collections import defaultdict
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

ORIGIN = "https://newshunterfx.com"
COINS = {"BTCUSD": "BTC", "XAUUSD": "xyz:GOLD"}
SOURCE_SYMBOLS = {"BTCUSD": "BTCUSDT", "XAUUSD": "XAUUSDT"}
GROUPS = {
    "flow": 0.35,
    "imbalance": 0.2,
    "liquidity": 0.15,
    "structure": 0.2,
    "volume_profile": 0.1,
}


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class TerminalSettings(StrictModel):
    mode: Literal["aggressive", "conservative"] = "aggressive"
    signalThreshold: float = Field(default=25, ge=5, le=95)
    confirmationMs: int = Field(default=250, ge=0, le=30000)
    cooldownMs: int = Field(default=5000, ge=1000, le=300000)
    rollingSeconds: int = Field(default=180, ge=30, le=3600)
    warmupSeconds: int = Field(default=10, ge=0, le=3600)
    imbalanceRatio: float = Field(default=3, ge=1.5, le=10)
    stackedLevels: int = Field(default=3, ge=2, le=10)
    minimumTrades: int = Field(default=5, ge=2, le=10000)
    maxTradeAgeMs: int = Field(default=5000, ge=500, le=30000)
    maxBookAgeMs: int = Field(default=3000, ge=200, le=30000)
    signalTtlMs: int = Field(default=5000, ge=1000, le=30000)
    maxConflictRatio: float = Field(default=0.4, ge=0, le=0.8)
    minAgreeingGroups: int = Field(default=2, ge=2, le=5)
    stopAtrBuffer: float = Field(default=0.25, ge=0, le=3)
    targetRR: list[float] = Field(default_factory=lambda: [1.5, 2.5], min_length=1, max_length=3)
    weights: dict[str, float] = Field(default_factory=lambda: dict(GROUPS))

    @model_validator(mode="after")
    def validate_weights(self):
        if set(self.weights) != set(GROUPS) or any(
            not math.isfinite(v) or not 0 <= v <= 1 for v in self.weights.values()
        ):
            raise ValueError("Use the five supported factor-group weights between zero and one")
        if not 0.99 <= sum(self.weights.values()) <= 1.01:
            raise ValueError("Factor-group weights must sum to one")
        if any(not math.isfinite(v) or not 0.5 <= v <= 10 for v in self.targetRR):
            raise ValueError("Target R/R references must be between 0.5 and 10")
        return self


class TerminalCandle(StrictModel):
    t: int = Field(ge=1)
    o: float = Field(gt=0)
    h: float = Field(gt=0)
    l: float = Field(gt=0)  # noqa: E741 - exact official Terminal candle field
    c: float = Field(gt=0)
    v: float = Field(ge=0)
    d: float | None = None
    q: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def valid_range(self):
        if self.h < max(self.o, self.c, self.l) or self.l > min(self.o, self.c):
            raise ValueError("Invalid Terminal candle range")
        return self


class TerminalLevel(StrictModel):
    price: float = Field(gt=0)
    quantity: float = Field(ge=0)


class TerminalGoldReference(StrictModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
    source_symbol: Literal["XAUUSDT"]
    market_source: Literal["binance_futures"]
    session_id: str = Field(min_length=1, max_length=80)
    connected: bool
    price: float | None = Field(default=None, gt=0)
    timestamp_ms: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def validate_tick(self):
        if self.connected:
            if self.price is None or self.timestamp_ms is None:
                raise ValueError("Connected gold reference requires an exchange price and timestamp")
        elif self.price is not None or self.timestamp_ms is not None:
            raise ValueError("Disconnected gold reference cannot carry a quote")
        return self


class TerminalObservation(StrictModel):
    origin: Literal["https://newshunterfx.com"] = "https://newshunterfx.com"
    symbol: Literal["BTCUSD", "XAUUSD"]
    coin: Literal["BTC", "xyz:GOLD"]
    observed_coin: str = Field(default="", max_length=30)
    timeframe: str = Field(max_length=8)
    session_id: str = Field(min_length=1, max_length=80)
    revision: int = Field(ge=1)
    event_count: int = Field(ge=0)
    captured_at_ms: int = Field(ge=1)
    market_source: Literal["binance_futures", "hyperliquid", "unavailable"]
    source_symbol: str = Field(max_length=24)
    connected: bool
    access: dict[str, bool]
    last_price: float | None = Field(default=None, gt=0)
    trade_updated_ms: int | None = Field(default=None, ge=1)
    book_updated_ms: int | None = Field(default=None, ge=1)
    candle_updated_ms: int | None = Field(default=None, ge=1)
    live_from_ms: int | None = Field(default=None, ge=1)
    candles: list[TerminalCandle] = Field(default_factory=list, max_length=1000)
    trades: list[tuple[int, float, float | None]] = Field(default_factory=list, max_length=10000)
    trade_window_complete: bool = False
    bids: list[TerminalLevel] = Field(default_factory=list, max_length=100)
    asks: list[TerminalLevel] = Field(default_factory=list, max_length=100)
    book_ready: bool = False
    footprint_step: float | None = Field(default=None, gt=0)
    footprint_context: dict = Field(default_factory=dict)
    cvd: dict = Field(default_factory=dict)
    profile: dict | None = None
    tpo: dict | None = None
    gamma: dict | None = None
    book_events: list[dict] = Field(default_factory=list, max_length=30)
    whales: list[dict] = Field(default_factory=list, max_length=50)
    indicator_settings: dict = Field(default_factory=dict)
    visible_view: str = Field(default="chart", max_length=30)
    capture_reason: str = Field(default="market_update", max_length=30)

    @model_validator(mode="after")
    def validate_market(self):
        if COINS[self.symbol] != self.coin:
            raise ValueError("Terminal coin does not match the instrument")
        expected = (
            SOURCE_SYMBOLS[self.symbol] if self.market_source == "binance_futures" else self.coin
        )
        if self.market_source != "unavailable" and self.source_symbol != expected:
            raise ValueError("Terminal source symbol does not match the instrument")
        if len(self.access) > 24 or any(len(k) > 30 for k in self.access):
            raise ValueError("Invalid Terminal feature availability")
        for t, volume, price in self.trades:
            if (
                t <= 0
                or not math.isfinite(volume)
                or (price is not None and (not math.isfinite(price) or price <= 0))
            ):
                raise ValueError("Invalid Terminal execution row")
        if any(c.t % 60000 for c in self.candles) and self.timeframe == "1m":
            raise ValueError("Terminal M1 candle is not aligned")
        return self


def clamp(v, lo=-100.0, hi=100.0):
    return max(lo, min(hi, v))


def balance(buy, sell):
    return 100 * (buy - sell) / (buy + sell) if buy + sell else 0.0


def number(v):
    return (
        float(v)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
        else None
    )


def _fingerprint(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class TerminalAnalysisInput:
    """Share one accepted observation's audit data across the analysis workers."""

    def __init__(self, observation: TerminalObservation):
        self.observation = observation
        self._lock = threading.Lock()
        self._audit: tuple[dict[str, Any], str] | None = None

    def audit(self) -> tuple[dict[str, Any], str]:
        with self._lock:
            if self._audit is None:
                payload = self.observation.model_dump()
                self._audit = payload, _fingerprint(payload)
            return self._audit


def fingerprint(observation: TerminalObservation | TerminalAnalysisInput) -> str:
    if isinstance(observation, TerminalAnalysisInput):
        return observation.audit()[1]
    return _fingerprint(observation.model_dump())


class TerminalEngine:
    def __init__(self, symbol: str):
        self.symbol = symbol
        self.session = ""
        self.source = ""
        self.revision = 0
        self.candidate = 0
        self.candidate_from = 0
        self.last_issued = 0
        self.issued_keys: set = set()
        self.active: dict = {}

    def evaluate(
        self, obs: TerminalObservation | TerminalAnalysisInput, config: TerminalSettings, now: int
    ):
        source = obs
        if isinstance(obs, TerminalAnalysisInput):
            obs = obs.observation
        if obs.symbol != self.symbol:
            raise ValueError("Cross-instrument observation rejected")
        if obs.session_id != self.session or obs.market_source != self.source:
            self.session, self.source = obs.session_id, obs.market_source
            self.candidate = self.candidate_from = self.last_issued = self.revision = 0
            self.issued_keys.clear()
            self.active = {}
        if obs.revision <= self.revision:
            raise ValueError("Repeated or out-of-order Terminal revision")
        self.revision = obs.revision
        digest = fingerprint(source)
        provenance = {
            "analysis_source": "News Hunter FX Terminal",
            "origin": obs.origin,
            "session_id": obs.session_id,
            "revision": obs.revision,
            "input_sha256": digest,
            "coin": obs.coin,
            "timeframe": obs.timeframe,
            "source_symbol": obs.source_symbol,
            "market_source": obs.market_source,
            "captured_at_ms": obs.captured_at_ms,
            "market_timestamp_ms": max(
                [
                    stamp
                    for stamp in (obs.trade_updated_ms, obs.book_updated_ms, obs.candle_updated_ms)
                    if stamp is not None
                ],
                default=None,
            ),
            "mt5_inputs_used": False,
        }
        missing = []

        def fresh(stamp, limit):
            return stamp is not None and -1000 <= now - stamp <= limit

        if not obs.connected:
            missing.append("Terminal market connection is unavailable")
        if obs.last_price is None:
            missing.append("Terminal entry-reference price is unavailable")
        if obs.observed_coin and obs.observed_coin != obs.coin:
            missing.append("This Terminal session is displaying another instrument")
        if obs.timeframe != "1m":
            missing.append("Select M1 in this Terminal market session")
        if not fresh(obs.captured_at_ms, config.maxTradeAgeMs):
            missing.append("Terminal observation is stale")
        if not fresh(obs.trade_updated_ms, config.maxTradeAgeMs):
            missing.append("Terminal execution updates are stale or missing")
        candles = sorted(obs.candles, key=lambda c: c.t)
        if len(candles) < 20:
            missing.append("At least 20 Terminal M1 candles are required")
        if candles and not -60000 <= now - candles[-1].t <= 120000:
            missing.append("Terminal chart is stale")
        recent_closed = [c for c in candles if c.t < now // 60000 * 60000][-20:]
        if any(b.t - a.t != 60000 for a, b in zip(recent_closed, recent_closed[1:])):
            missing.append("Terminal M1 candle sequence is incomplete")
        flow_available = obs.access.get("footprint", False)
        if not flow_available:
            missing.append("Footprint is locked in News Hunter FX. Sign in and check account access.")
        window = [r for r in obs.trades if now - config.rollingSeconds * 1000 <= r[0] <= now + 1000]
        if flow_available and len(window) < config.minimumTrades:
            missing.append("Terminal executions are still warming up")
        observed_seconds = (now - min(r[0] for r in window)) / 1000 if window else 0
        if flow_available and observed_seconds < config.warmupSeconds:
            missing.append("Terminal live window is incomplete")
        book_ok = (
            obs.access.get("heat", False)
            and obs.book_ready
            and obs.bids
            and obs.asks
            and fresh(obs.book_updated_ms, config.maxBookAgeMs)
        )
        factors: list[dict[str, Any]] = []

        def factor(key, group, score, inputs, classification="derived_condition", available=True):
            factors.append(
                {
                    "name": key,
                    "group": group,
                    "score": round(clamp(score), 3) if available else None,
                    "classification": classification,
                    "available": bool(available),
                    "condition_status": "threshold_met"
                    if available and abs(score) >= config.signalThreshold
                    else "below_threshold"
                    if available
                    else "unavailable",
                    "inputs": inputs,
                }
            )

        buy = sum(max(0, r[1]) for r in window)
        sell = sum(max(0, -r[1]) for r in window)
        recent = [r for r in window if r[0] >= now - 10000]
        previous = [r for r in window if now - 20000 <= r[0] < now - 10000]
        recent_net = sum(r[1] for r in recent)
        old_net = sum(r[1] for r in previous)
        recent_vol = sum(abs(r[1]) for r in recent)
        factor(
            "Aggressive buying / selling",
            "flow",
            balance(buy, sell),
            {"buy_notional": buy, "sell_notional": sell},
            available=flow_available and bool(window),
        )
        factor(
            "Delta acceleration",
            "flow",
            100 * (recent_net - old_net) / max(recent_vol + sum(abs(r[1]) for r in previous), 1),
            {"recent_delta": recent_net, "previous_delta": old_net},
            available=flow_available and bool(previous),
        )
        factor(
            "CVD momentum",
            "flow",
            100 * recent_net / max(recent_vol, 1),
            {"delta_10s": recent_net},
            available=flow_available and bool(recent),
        )
        minute = now // 60000 * 60000
        current_trades = [r for r in window if r[0] >= minute]
        row_size = obs.footprint_step
        rows: dict = defaultdict(lambda: [0.0, 0.0])
        if row_size and flow_available:
            for _, volume, price in current_trades:
                if price is not None:
                    rows[math.floor(price / row_size)][0 if volume > 0 else 1] += abs(volume)
        indices = sorted(rows)
        maximum = max((sum(v) for v in rows.values()), default=0)
        footprint, up_levels, down_levels = [], [], []
        for idx in indices:
            b, s = rows[idx]
            up = (
                b > 0
                and b >= config.imbalanceRatio * rows.get(idx - 1, [0, 0])[1]
                and b >= maximum * 0.08
            )
            down = (
                s > 0
                and s >= config.imbalanceRatio * rows.get(idx + 1, [0, 0])[0]
                and s >= maximum * 0.08
            )
            if up:
                up_levels.append(idx)
            if down:
                down_levels.append(idx)
            footprint.append(
                {
                    "price": idx * row_size,
                    "buy": b,
                    "sell": s,
                    "delta": b - s,
                    "buy_imbalance": up,
                    "sell_imbalance": down,
                }
            )

        def stack(levels):
            longest = run = 0
            prior = None
            for level in levels:
                run = run + 1 if prior is not None and level == prior + 1 else 1
                longest = max(longest, run)
                prior = level
            return longest

        ups, downs = stack(up_levels), stack(down_levels)
        factor(
            "Stacked imbalance confirmation",
            "imbalance",
            100 * (ups - downs) / max(config.stackedLevels, ups, downs),
            {
                "stacked_buy": ups,
                "stacked_sell": downs,
                "required_levels": config.stackedLevels,
                "threshold_satisfied": max(ups, downs) >= config.stackedLevels,
            },
            available=bool(rows),
        )
        factor(
            "Diagonal and stacked imbalance",
            "imbalance",
            balance(len(up_levels), len(down_levels)),
            {
                "buy_levels": len(up_levels),
                "sell_levels": len(down_levels),
                "stacked_buy": ups,
                "stacked_sell": downs,
                "threshold_satisfied": max(ups, downs) >= config.stackedLevels,
            },
            available=bool(rows),
        )
        bids = sum(x.price * x.quantity for x in obs.bids)
        asks = sum(x.price * x.quantity for x in obs.asks)
        factor(
            "Displayed DOM liquidity",
            "liquidity",
            balance(bids, asks),
            {"bid_notional": bids, "ask_notional": asks},
            available=bool(book_ok),
        )
        closed = [c for c in candles if c.t < minute]
        atr = sum(c.h - c.l for c in closed[-14:]) / min(14, len(closed)) if closed else 0
        px = obs.last_price
        support = min((c.l for c in closed[-15:]), default=None)
        resistance = max((c.h for c in closed[-15:]), default=None)
        sweep = 0
        if candles and px and support is not None and resistance is not None:
            latest = candles[-1]
            sweep = (
                1
                if latest.l < support and px > support
                else -1
                if latest.h > resistance and px < resistance
                else 0
            )
        factor(
            "Liquidity sweep and recovery",
            "liquidity",
            sweep * 80,
            {"support": support, "resistance": resistance, "candidate_direction": sweep},
            "inferred_candidate",
            available=bool(closed and px),
        )
        absorption = 0
        if recent and previous and atr and px:
            first_px = next((r[2] for r in recent if r[2]), None)
            if (
                first_px
                and abs(px - first_px) < atr * 0.15
                and abs(
                    balance(sum(max(0, r[1]) for r in recent), sum(max(0, -r[1]) for r in recent))
                )
                > 60
            ):
                absorption = -1 if recent_net > 0 else 1
        factor(
            "Absorption",
            "liquidity",
            absorption * 60,
            {"aggression_delta": recent_net, "candidate_direction": absorption},
            "inferred_candidate",
            available=bool(recent and atr),
        )
        if len(closed) >= 20 and px and atr:
            mean_fast = sum(c.c for c in closed[-5:]) / 5
            mean_slow = sum(c.c for c in closed[-20:]) / 20
            factor(
                "Market structure and momentum",
                "structure",
                60 * (mean_fast - mean_slow) / atr + 40 * (px - closed[-1].c) / atr,
                {
                    "mean_5": mean_fast,
                    "mean_20": mean_slow,
                    "current_price": px,
                    "previous_close": closed[-1].c,
                },
            )
        volumes = [c.q if c.q is not None else c.v for c in closed[-20:]]
        expansion = None
        if candles and volumes and sum(volumes) > 0:
            latest = candles[-1]
            v = latest.q if latest.q is not None else latest.v
            elapsed = max(0.1, min(1, (now - latest.t) / 60000))
            expansion = v / elapsed / (sum(volumes) / len(volumes))
            factor(
                "Developing volume expansion",
                "volume_profile",
                (1 if latest.c > latest.o else -1 if latest.c < latest.o else 0)
                * min(100, max(0, expansion - 1) * 50),
                {"volume_ratio": expansion, "partial_bar": True, "elapsed_fraction": elapsed},
            )
        profile = obs.profile
        profile_valid = profile and all(
            number(profile.get(k)) is not None and profile[k] > 0 for k in ("poc", "vah", "val")
        )
        if profile_valid and profile is not None:
            profile_valid = profile["val"] <= profile["poc"] <= profile["vah"]
            if number(profile.get("updated_at_ms")) is not None:
                profile_valid = profile_valid and -1000 <= now - profile["updated_at_ms"] <= 90000
        if not profile_valid:
            profile = None
        if profile_valid and px and profile is not None:
            factor(
                "Terminal profile acceptance",
                "volume_profile",
                70 if px > profile["vah"] else -70 if px < profile["val"] else 0,
                {k: profile[k] for k in ("poc", "vah", "val")},
                "terminal_estimate",
            )
        if (
            obs.tpo
            and px
            and all(number(obs.tpo.get(k)) is not None for k in ("poc", "vah", "val"))
        ):
            factor(
                "Terminal TPO value acceptance",
                "structure",
                70 if px > obs.tpo["vah"] else -70 if px < obs.tpo["val"] else 0,
                obs.tpo,
                "terminal_estimate",
            )
        recent_whales = [
            w
            for w in obs.whales
            if number(w.get("timestamp_ms")) is not None
            and 0 <= now - w["timestamp_ms"] <= 60000
            and number(w.get("notional")) is not None
        ]
        if recent_whales:
            whale_buy = sum(w["notional"] for w in recent_whales if w.get("buy"))
            whale_sell = sum(w["notional"] for w in recent_whales if not w.get("buy"))
            factor(
                "Terminal whale buying / selling",
                "flow",
                balance(whale_buy, whale_sell),
                {
                    "buy_notional": whale_buy,
                    "sell_notional": whale_sell,
                    "observations": len(recent_whales),
                },
                "terminal_observation",
            )
        if obs.gamma:
            factors.append(
                {
                    "name": "Terminal options gamma regime",
                    "group": "context",
                    "score": None,
                    "available": True,
                    "classification": "terminal_estimate_context",
                    "inputs": obs.gamma,
                }
            )
        groups: list[dict[str, Any]] = []
        for group, weight in config.weights.items():
            available = [
                f["score"]
                for f in factors
                if f["group"] == group and f["available"] and f["score"] is not None
            ]
            groups.append(
                {
                    "name": group,
                    "weight": weight,
                    "score": sum(available) / len(available) if available else None,
                }
            )
        active_groups = [g for g in groups if g["score"] is not None and g["weight"] > 0]
        total_weight = sum(g["weight"] for g in active_groups)
        score = (
            sum(g["score"] * g["weight"] for g in active_groups) / total_weight
            if total_weight
            else 0
        )
        direction = 1 if score > 0 else -1 if score < 0 else 0
        agreeing = sum(1 for g in active_groups if g["score"] * direction >= 10)
        bullish = [
            f for f in factors if f["available"] and f["score"] is not None and f["score"] > 5
        ]
        bearish = [
            f for f in factors if f["available"] and f["score"] is not None and f["score"] < -5
        ]
        positive = sum(max(g["score"], 0) * g["weight"] for g in active_groups)
        negative = sum(max(-g["score"], 0) * g["weight"] for g in active_groups)
        conflict = min(positive, negative) / max(positive, negative, 1)
        threshold = (
            max(config.signalThreshold, 50)
            if config.mode == "conservative"
            else config.signalThreshold
        )
        required = (
            max(config.minAgreeingGroups, 3)
            if config.mode == "conservative"
            else config.minAgreeingGroups
        )
        if agreeing < required:
            missing.append("Directional evidence needs agreement from more factor groups")
        if abs(score) < threshold:
            missing.append("Directional score is below the configured threshold")
        if conflict > config.maxConflictRatio:
            missing.append("Bullish and bearish evidence conflict")
        ready = not any(
            x
            for x in missing
            if x
            not in (
                "Directional evidence needs agreement from more factor groups",
                "Directional score is below the configured threshold",
                "Bullish and bearish evidence conflict",
            )
        )
        if (
            self.active
            and px is not None
            and self.active["direction"] * (px - self.active["stop_loss_reference"]) <= 0
        ):
            missing.append("The Terminal stop-loss reference has been crossed")
            self.active = {}
        confirmed = not missing
        signal_id = ""
        action = "WAIT"
        issued = None
        entry = px
        stop = None
        targets = []
        if confirmed and px and atr:
            if self.candidate != direction:
                self.candidate, self.candidate_from = direction, now
            delay = (
                max(config.confirmationMs, 1500)
                if config.mode == "conservative"
                else config.confirmationMs
            )
            key = (minute, direction)
            if now - self.candidate_from >= delay:
                if key not in self.issued_keys and now - self.last_issued >= config.cooldownMs:
                    self.issued_keys.add(key)
                    self.last_issued = now
                    if len(self.issued_keys) > 100:
                        self.issued_keys = {k for k in self.issued_keys if k[0] >= minute - 3600000}
                    anchor = support if direction > 0 else resistance
                    stop = (
                        anchor - direction * atr * config.stopAtrBuffer
                        if anchor is not None
                        else None
                    )
                    risk = direction * (px - stop) if stop is not None else 0
                    if risk > 0:
                        self.active = {
                            "signal_id": str(uuid4()),
                            "direction": direction,
                            "issued_at_ms": now,
                            "entry_reference": px,
                            "stop_loss_reference": stop,
                            "take_profit_references": [
                                px + direction * risk * rr for rr in config.targetRR
                            ],
                            "generation_input_sha256": digest,
                            "bar": minute,
                        }
                if self.active.get("direction") == direction and self.active.get("bar") == minute:
                    action = "BUY" if direction > 0 else "SELL"
                    signal_id = self.active["signal_id"]
                    issued = self.active["issued_at_ms"]
                    entry = self.active["entry_reference"]
                    stop = self.active["stop_loss_reference"]
                    targets = self.active["take_profit_references"]
            else:
                missing.append("Directional confirmation is developing")
        else:
            self.candidate = self.candidate_from = 0
            self.active = {}
        bar_delta = (
            candles[-1].d
            if candles and candles[-1].d is not None
            else sum(r[1] for r in current_trades)
        )
        quality = {
            "terminal_connected": obs.connected,
            "timeframe": obs.timeframe,
            "observed_seconds": max(0, observed_seconds),
            "trade_count": len(window),
            "trade_age_ms": now - obs.trade_updated_ms if obs.trade_updated_ms else None,
            "book_age_ms": now - obs.book_updated_ms if obs.book_updated_ms else None,
            "candle_age_ms": now - candles[-1].t if candles else None,
            "candle_updated_ms": obs.candle_updated_ms,
            "captured_at_ms": obs.captured_at_ms,
            "last_analysis_ms": now,
            "complete_window": bool(
                obs.trades and obs.trades[0][0] <= now - config.rollingSeconds * 1000
            ),
            "access": obs.access,
            "missing_data": missing,
            "event_count": obs.event_count,
            "input_sha256": digest,
            "availability_warnings": (["Terminal DOM is missing or stale"] if not book_ok else [])
            + (["Terminal volume profile is unavailable"] if not profile_valid else [])
            + (["Terminal TPO is unavailable"] if not obs.tpo else [])
            + (
                ["Gold options gamma is not provided by this Terminal"]
                if self.symbol == "XAUUSD"
                else ["Terminal gamma is unavailable"]
                if not obs.gamma
                else []
            ),
        }
        features = {
            "footprint": {
                "rows": footprint[-200:],
                "row_size": row_size,
                "total_rows": len(footprint),
                "classification": "derived_from_terminal_executions",
                "available": bool(rows),
            },
            "bid_ask_imbalance": {
                "buy_levels": len(up_levels),
                "sell_levels": len(down_levels),
                "stacked_buy": ups,
                "stacked_sell": downs,
            },
            "bar_delta": {
                "delta": bar_delta if flow_available else None,
                "partial_bar": True,
                "unit": "notional",
            },
            "rolling_cvd": {
                "delta": sum(r[1] for r in window) if flow_available else None,
                "seconds": config.rollingSeconds,
                "complete_window": bool(
                    obs.trades and obs.trades[0][0] <= now - config.rollingSeconds * 1000
                ),
            },
            "session_cvd": obs.cvd if flow_available else {"available": False},
            "absorption": {
                "detected": bool(absorption),
                "direction": absorption,
                "classification": "inferred_candidate",
            },
            "exhaustion": {
                "detected": bool(previous and recent_vol < sum(abs(r[1]) for r in previous) * 0.3),
                "classification": "inferred_candidate",
            },
            "dom": {
                "ready": bool(book_ok),
                "bids": [x.model_dump() for x in obs.bids[:12]] if book_ok else [],
                "asks": [x.model_dump() for x in obs.asks[:12]] if book_ok else [],
                "imbalance": balance(bids, asks) if book_ok else None,
            },
            "iceberg_replenishment": {
                "candidates": [
                    event
                    for event in obs.book_events
                    if any(
                        word in str(event.get("type", "")).lower()
                        for word in ("iceberg", "replenish", "refill")
                    )
                ],
                "classification": "terminal_inference",
                "confirmed_iceberg": False,
            },
            "volume_profile": {
                **(profile or {}),
                "classification": "terminal_candle_distribution_estimate",
                "available": bool(profile_valid),
            },
            "profile_levels": {
                k: profile.get(k) if profile else None for k in ("poc", "vah", "val", "hvn", "lvn")
            },
            "market_structure": {
                "support": support,
                "resistance": resistance,
                "sweep": sweep,
                "trend": "bullish" if score > 10 else "bearish" if score < -10 else "balanced",
            },
            "multi_factor_signal": {
                "action": action,
                "score": round(score, 3),
                "threshold": threshold,
                "agreement": agreeing,
                "conflict_ratio": conflict,
            },
            "tpo": obs.tpo or {"available": False},
            "gamma": obs.gamma or {"available": False},
            "whales": {"observations": obs.whales, "classification": "terminal_displayed_activity"},
        }
        return {
            "symbol": self.symbol,
            "source_symbol": obs.source_symbol,
            "source": "News Hunter FX Terminal",
            "action": action,
            "direction": direction if action != "WAIT" else 0,
            "ready": ready,
            "price": px,
            "entry_reference": entry,
            "score": round(score, 3),
            "confidence": round(abs(score) * min(1, total_weight) * (1 - conflict), 2),
            "confidence_label": "Calculated evidence strength; not historical win probability",
            "signal_id": signal_id,
            "issued_at_ms": issued,
            "generated_at_ms": now,
            "expires_at_ms": now + config.signalTtlMs,
            "reasons": missing or [f["name"] for f in (bullish if direction > 0 else bearish)],
            "bullish_evidence": bullish,
            "bearish_evidence": bearish,
            "observed_facts": {
                "terminal_price": px,
                "buy_notional": buy if flow_available else None,
                "sell_notional": sell if flow_available else None,
                "terminal_candle_count": len(candles),
                "terminal_trade_rows": len(window),
            },
            "inferred_candidates": [
                f for f in factors if f["classification"] == "inferred_candidate"
            ],
            "confirmed_conditions": [
                f
                for f in factors
                if f.get("condition_status") == "threshold_met"
                and f["classification"] != "inferred_candidate"
            ],
            "supporting_factors": [
                f for f in factors if f["score"] is not None and f["score"] * direction > 0
            ],
            "conflicting_factors": [
                f for f in factors if f["score"] is not None and f["score"] * direction < 0
            ],
            "factors": factors,
            "groups": groups,
            "features": features,
            "quality": quality,
            "stop_loss_reference": stop,
            "take_profit_references": targets,
            "risk_reward_references": config.targetRR if targets else [],
            "invalidation_conditions": [
                "Terminal data becomes stale or unavailable",
                "Opposing evidence exceeds the conflict limit",
                "Price crosses the stop-loss reference",
                "The Terminal changes instrument, source, or timeframe",
            ],
            "provenance": provenance,
            "generation_input_sha256": self.active.get("generation_input_sha256")
            if signal_id
            else None,
        }
