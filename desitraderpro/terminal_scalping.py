"""Independent nine-agent M1 scalp signals from the two official Terminal sessions.

No broker adapters, orders, or News Hunter weighted decisions enter this service.
"""

import asyncio
import copy
import json
import threading
import time
from collections import deque
from pathlib import Path
from statistics import mean
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import Field, model_validator

from .institutional.strategy_visual import STRATEGIES, NineStrategyEngine
from .institutional.visual_models import VisualConfig
from .terminal_native import (
    COINS,
    StrictModel,
    TerminalAnalysisInput,
    TerminalObservation,
    fingerprint,
)

PIPELINE = "terminal_nine_agent_scalping"
SOURCE = "News Hunter FX Terminal chart"


class ScalpingSettings(StrictModel):
    mode: Literal["aggressive_m1"] = "aggressive_m1"
    enabled: bool = True
    confidenceThreshold: float = Field(default=55, ge=45, le=90)
    confirmationMs: int = Field(default=250, ge=100, le=5000)
    cooldownMs: int = Field(default=5000, ge=1000, le=60000)
    analysisIntervalMs: int = Field(default=150, ge=100, le=1000)
    maxDataAgeMs: int = Field(default=5000, ge=1000, le=10000)
    maxHoldSeconds: int = Field(default=60, ge=10, le=180)
    stopLookback: int = Field(default=5, ge=2, le=12)
    stopAtrBuffer: float = Field(default=0.1, ge=0, le=1)
    minStopAtr: float = Field(default=0.4, ge=0.1, le=2)
    maxStopAtr: float = Field(default=3, ge=0.5, le=6)
    targetRR: list[float] = Field(
        default_factory=lambda: [0.8, 1.2, 1.8], min_length=3, max_length=3
    )

    @model_validator(mode="after")
    def valid_risk(self):
        if self.minStopAtr >= self.maxStopAtr or not all(0.5 <= v <= 3 for v in self.targetRR):
            raise ValueError(
                "Use increasing scalp targets from 0.5 to 3 R and valid ATR stop limits"
            )
        if self.targetRR != sorted(set(self.targetRR)):
            raise ValueError("Use three increasing scalp targets")
        return self


class TerminalScalpEngine:
    def __init__(self, symbol):
        self.symbol = symbol
        self.strategies = NineStrategyEngine()
        self.session = None
        self.candidates = {}
        self.issued = set()
        self.cooldowns = {}
        self.active = {}
        self.latest = self.waiting("Awaiting this official Terminal session")

    def waiting(self, reason, now=None):
        return {
            "symbol": self.symbol,
            "pipeline": PIPELINE,
            "source": SOURCE,
            "timeframe": "M1",
            "mode": "aggressive_m1",
            "action": "WAIT",
            "ready": False,
            "reasons": [reason],
            "analyzed_at_ms": now,
            "agents": [
                {
                    "key": "strategy_" + key,
                    "label": label,
                    "action": "WAIT",
                    "available": False,
                    "reasons": [reason],
                }
                for key, label in STRATEGIES
            ],
            "main_agent_count": 9,
            "specialist_count": 89,
            "signals": [],
            "execution_eligible": False,
        }

    def _lifecycle(self, obs, now, missing):
        updates = []
        for key, signal in list(self.active.items()):
            status = None
            if missing:
                status = "INVALIDATED"
            elif now >= signal["expires_at_ms"]:
                status = "EXPIRED"
            elif signal["direction_sign"] * (obs.last_price - signal["stop"]) <= 0:
                status = "STOP_REFERENCE_CROSSED"
            else:
                hit = max(
                    (
                        i + 1
                        for i, p in enumerate(signal["targets"])
                        if signal["direction_sign"] * (obs.last_price - p) >= 0
                    ),
                    default=0,
                )
                if hit > signal.get("targets_reached", 0):
                    signal["targets_reached"] = hit
                    status = f"TP{hit}_REFERENCE_REACHED"
            if status:
                signal.update(status=status, updated_at_ms=now)
                updates.append(copy.deepcopy(signal))
                if status in (
                    "INVALIDATED",
                    "EXPIRED",
                    "STOP_REFERENCE_CROSSED",
                    "TP3_REFERENCE_REACHED",
                ):
                    del self.active[key]
        return updates

    def evaluate(
        self, obs: TerminalObservation | TerminalAnalysisInput, config: ScalpingSettings, now: int
    ):
        source = obs
        if isinstance(obs, TerminalAnalysisInput):
            obs = obs.observation
        if obs.symbol != self.symbol:
            raise ValueError("Wrong Terminal instrument for this nine-agent engine")
        identity = (obs.session_id, obs.market_source, obs.source_symbol, obs.coin, obs.timeframe)
        changed = self.session is not None and identity != self.session
        if changed:
            self.strategies = NineStrategyEngine()
            self.candidates.clear()
        self.session = identity
        missing = []
        if not config.enabled:
            missing.append("Nine-agent scalping is disabled in its own settings")
        if not obs.connected or obs.observed_coin != COINS[self.symbol]:
            missing.append("The bound Terminal market session is unavailable")
        if obs.timeframe != "1m" or not obs.access.get("chart"):
            missing.append("Official Terminal M1 chart access is required")
        if not -1000 <= now - obs.captured_at_ms <= config.maxDataAgeMs:
            missing.append("Terminal observation is stale")
        if (
            obs.trade_updated_ms is None
            or not -1000 <= now - obs.trade_updated_ms <= config.maxDataAgeMs
        ):
            missing.append("Terminal executions are stale")
        candles = sorted(obs.candles, key=lambda c: c.t)
        if len(candles) < 50:
            missing.append("Fifty actual Terminal M1 candles are required")
        if not candles or candles[-1].t != now // 60000 * 60000:
            missing.append("Waiting for the Terminal current M1 candle")
        if any(b.t - a.t != 60000 for a, b in zip(candles, candles[1:])):
            missing.append("Terminal M1 candle sequence is incomplete")
        if obs.last_price is None:
            missing.append("Terminal last-execution reference is unavailable")
        if candles and obs.last_price is not None:
            atr = mean(c.h - c.l for c in candles[-14:])
            if abs(candles[-1].c - obs.last_price) > max(atr * 3, 0.01):
                missing.append("Terminal chart and execution prices diverge")
        if changed:
            missing.append("Terminal source changed; starting a new confirmation window")
        updates = self._lifecycle(obs, now, missing)
        if missing:
            self.candidates.clear()
            self.latest = self.waiting(missing[0], now) | {
                "reasons": missing,
                "provenance": self.provenance(obs, fingerprint(source)),
                "data_age_ms": now - obs.captured_at_ms,
            }
            return self.latest, [], updates
        bars: list[dict[str, Any]] = [
            {
                "time": c.t // 1000,
                "open": c.o,
                "high": c.h,
                "low": c.l,
                "close": c.c,
                "real_volume": c.v,
                "volume_source": "terminal_exchange_candle_volume",
                "closed": c.t + 60000 <= now,
            }
            for c in candles
        ]
        atr = mean(c.h - c.l for c in candles[-14:])
        config_visual = VisualConfig.model_validate(
            {
                "early_confidence": 45,
                "confirmed_confidence": config.confidenceThreshold,
                "max_source_deviation": min(100, max(atr * 3, 0.01)),
                "max_age_ms": config.maxDataAgeMs,
            }
        )
        digest = fingerprint(source)
        chart = {
            "captured_at_ms": obs.captured_at_ms,
            "content_hash": digest,
            "timeframe": "M1",
            "candles": [
                b
                | {
                    "side": "BUY"
                    if b["close"] > b["open"]
                    else "SELL"
                    if b["close"] < b["open"]
                    else None
                }
                for b in bars
            ],
            "kind": "OFFICIAL_TERMINAL_STATE",
            "price_axis_verified": True,
        }
        context = {
            "now": now,
            "instrument": self.symbol,
            "config": config_visual,
            "master_contract": True,
            "terminal_aggressive": True,
            "terminal_data_fresh": True,
            "terminal_bars": {"bars": bars},
            "terminal_chart": chart,
            "terminal_price": obs.last_price,
            "scalping_config": config,
            "calibration_models": {},
            "observations": {},
        }
        context["terminal_analytics"] = {
            "profile": obs.profile,
            "tpo": obs.tpo,
            "trades": obs.trades,
            "access": obs.access,
        }
        rows = self.strategies.analyze(context)
        published = []
        agents = []
        minute = candles[-1].t
        for row in rows:
            row = copy.deepcopy(row)
            key, details = row["key"], row.get("details", {})
            action = row.get("bias")
            confirmed = (
                row.get("approved")
                and action in ("BUY", "SELL")
                and details.get("stage") == "CONFIRMED"
                and details.get("entry") is not None
                and details.get("confidence", 0) >= config.confidenceThreshold
            )
            previous_signal = self.active.get(key)
            if previous_signal and (not confirmed or previous_signal["action"] != action):
                previous_signal.update(
                    status="INVALIDATED",
                    updated_at_ms=now,
                    invalidation_reason="The agent no longer confirms the original scalp setup",
                )
                updates.append(copy.deepcopy(previous_signal))
                del self.active[key]
            if not confirmed:
                self.candidates.pop(key, None)
                row["action"] = "WAIT"
            else:
                candidate = self.candidates.get(key)
                if not candidate or candidate["action"] != action or candidate["minute"] != minute:
                    candidate = self.candidates[key] = {
                        "action": action,
                        "minute": minute,
                        "from": now,
                    }
                eligible = now - candidate["from"] >= config.confirmationMs
                issue_key = (minute, key, action)
                if (
                    eligible
                    and issue_key not in self.issued
                    and now - self.cooldowns.get(key, 0) >= config.cooldownMs
                ):
                    signal = {
                        "id": str(uuid4()),
                        "pipeline": PIPELINE,
                        "source": SOURCE,
                        "symbol": self.symbol,
                        "source_symbol": obs.source_symbol,
                        "strategy_agent": key,
                        "strategy_name": row["label"],
                        "action": action,
                        "direction_sign": 1 if action == "BUY" else -1,
                        "timeframe": "M1",
                        "mode": config.mode,
                        "status": "ACTIVE",
                        "issued_at_ms": now,
                        "updated_at_ms": now,
                        "expires_at_ms": now + config.maxHoldSeconds * 1000,
                        "entry": details["entry"],
                        "stop": details["stop"],
                        "targets": [details.get(f"tp{i}") for i in (1, 2, 3)],
                        "risk_reward": config.targetRR,
                        "confidence": details["confidence"],
                        "confidence_is_probability": False,
                        "reasons": row["reasons"],
                        "contributing_specialists": details.get("contributing_specialists", []),
                        "conflicting_agents": self.strategies.decision.get(
                            "conflicting_signals", []
                        ),
                        "provenance": self.provenance(obs, digest),
                        "input_sha256": digest,
                        "targets_reached": 0,
                        "execution_eligible": False,
                    }
                    self.issued.add(issue_key)
                    self.cooldowns[key] = now
                    self.active[key] = signal
                    published.append((signal, row))
                live = self.active.get(key)
                row["action"] = action if eligible and live and live["action"] == action else "WAIT"
                if not eligible:
                    row["reasons"] = row.get("reasons", []) + [
                        "Intrabar scalp confirmation is developing"
                    ]
            agents.append(row)
        self.issued = {k for k in self.issued if k[0] >= minute - 3600000}
        directional = [a for a in agents if a["action"] in ("BUY", "SELL")]
        self.latest = {
            "symbol": self.symbol,
            "pipeline": PIPELINE,
            "source": SOURCE,
            "source_symbol": obs.source_symbol,
            "timeframe": "M1",
            "mode": config.mode,
            "ready": True,
            "action": directional[-1]["action"] if directional else "WAIT",
            "reasons": [] if directional else ["Scanning for a confirmed M1 scalp setup"],
            "agents": agents,
            "decision": copy.deepcopy(self.strategies.decision),
            "signals": list(copy.deepcopy(self.active).values()),
            "main_agent_count": 9,
            "specialist_count": 89,
            "analyzed_at_ms": now,
            "data_age_ms": now - obs.captured_at_ms,
            "price": obs.last_price,
            "candle_timestamp_ms": candles[-1].t,
            "provenance": self.provenance(obs, digest),
            "execution_eligible": False,
        }
        return self.latest, published, updates

    @staticmethod
    def provenance(obs, input_sha256=None):
        return {
            "analysis_source": SOURCE,
            "origin": obs.origin,
            "session_id": obs.session_id,
            "revision": obs.revision,
            "coin": obs.coin,
            "source_symbol": obs.source_symbol,
            "market_source": obs.market_source,
            "captured_at_ms": obs.captured_at_ms,
            "input_sha256": input_sha256 if input_sha256 is not None else fingerprint(obs),
            "mt5_inputs_used": False,
            "news_hunter_signals_used": False,
            "screenshot_used": False,
        }


class TerminalScalpingService:
    def __init__(self, directory: Path, on_gold_publication=None, *, gold_publications=None):
        self.data = directory
        self.data.mkdir(parents=True, exist_ok=True)
        self.settings_path = directory / "settings.json"
        try:
            self.config = ScalpingSettings.model_validate_json(
                self.settings_path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            self.config = ScalpingSettings()
        self.condition = threading.Condition()
        self.journal_lock = threading.Lock()
        self.on_gold_publication = on_gold_publication
        self.gold_publications = gold_publications
        self.stop = False
        self.thread: threading.Thread | None = None
        self.pending: dict[str, TerminalAnalysisInput] = {}
        self.engines = {s: TerminalScalpEngine(s) for s in COINS}
        self.latest = {s: copy.deepcopy(e.latest) for s, e in self.engines.items()}
        self.history: deque[dict[str, Any]] = deque(maxlen=500)
        self.error = ""
        self.rejected = self.coalesced = 0
        self.state = "awaiting_terminal"
        self._monitor_at = 0.0
        loaded = {}
        for path in sorted(directory.glob("signals-*.ndjson"))[-7:]:
            with path.open("rb") as stream:
                stream.seek(max(0, path.stat().st_size - 2 * 1024 * 1024))
                if stream.tell():
                    stream.readline()
                for line in stream.read().splitlines()[-500:]:
                    try:
                        signal = json.loads(line)
                        if signal.get("pipeline") == PIPELINE and signal.get("symbol") in COINS:
                            loaded[signal["id"]] = signal
                    except ValueError:
                        pass
        self.history.extend(
            sorted(loaded.values(), key=lambda s: s["issued_at_ms"], reverse=True)[:500]
        )
        for row in self.history:
            self.engines[row["symbol"]].issued.add(
                (row["issued_at_ms"] // 60000 * 60000, row["strategy_agent"], row["action"])
            )

    def start(self):
        with self.condition:
            if self.thread and self.thread.is_alive():
                return
            self.stop = False
            self.thread = threading.Thread(
                target=self._run, name="terminal-nine-scalping", daemon=True
            )
            self.thread.start()

    def offer_terminal(self, obs: TerminalObservation | TerminalAnalysisInput):
        source = obs if isinstance(obs, TerminalAnalysisInput) else TerminalAnalysisInput(obs)
        symbol = source.observation.symbol
        with self.condition:
            if self.stop:
                return False
            if symbol in self.pending:
                self.coalesced += 1
            self.pending[symbol] = source
            self.condition.notify()
            return True

    def _run(self):
        last_batch = 0.0
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stop or bool(self.pending), timeout=0.5)
                if self.stop:
                    break
                delay = self.config.analysisIntervalMs / 1000 - (time.monotonic() - last_batch)
                if delay > 0:
                    self.condition.wait(timeout=delay)
                    continue
                batch, self.pending = self.pending, {}
                engines, config = self.engines, self.config
            last_batch = time.monotonic()
            for symbol, source in batch.items():
                try:
                    now = int(time.time() * 1000)
                    started = time.perf_counter()
                    latest, signals, updates = engines[symbol].evaluate(source, config, now)
                    latest["processing_ms"] = (time.perf_counter() - started) * 1000
                    snapshot = copy.deepcopy(latest)
                    # Serialize journal writes and settings changes while leaving
                    # observation intake and current-signal reads available.
                    with self.journal_lock:
                        with self.condition:
                            if self.stop or engines is not self.engines:
                                continue
                            self._update_history(updates)
                        for signal, agent in signals:
                            self._persist(signal, source, config, agent)
                        for signal in updates:
                            self._persist(signal)
                        with self.condition:
                            if self.stop:
                                continue
                            for signal, _ in signals:
                                self.history.appendleft(copy.deepcopy(signal))
                                if symbol == "XAUUSD" and self.gold_publications is not None:
                                    self.gold_publications.put(("A", copy.deepcopy(signal)))
                            self.latest[symbol] = snapshot
                            self.state, self.error = "running", ""
                    if symbol == "XAUUSD" and signals and self.on_gold_publication:
                        self.on_gold_publication()
                except (ValueError, OSError, TypeError, KeyError, ZeroDivisionError) as error:
                    with self.condition:
                        if engines is not self.engines:
                            continue
                        self.error = type(error).__name__ + ": nine-agent analysis unavailable"
                        self.rejected += 1
                        engines[symbol].active.clear()
                        self.latest[symbol] = engines[symbol].waiting(self.error)
            try:
                self._maintain()
            except (OSError, ValueError):
                self.error = "Nine-agent lifecycle could not be saved"
            if time.monotonic() - self._monitor_at >= 1:
                try:
                    self._monitor()
                    self._monitor_at = time.monotonic()
                except (OSError, ValueError):
                    self.error = "Nine-agent monitoring record could not be saved"
        self.state = "stopped"

    def _maintain(self):
        """Expire and invalidate even if no further market messages arrive."""
        with self.journal_lock:
            now = int(time.time() * 1000)
            updates = []
            with self.condition:
                for symbol, engine in self.engines.items():
                    captured = self.latest[symbol].get("provenance", {}).get("captured_at_ms", 0)
                    stale = now - captured > self.config.maxDataAgeMs
                    for key, signal in list(engine.active.items()):
                        if not stale and now < signal["expires_at_ms"]:
                            continue
                        updates.append(dict(
                            signal,
                            status="INVALIDATED" if stale else "EXPIRED",
                            updated_at_ms=now,
                            invalidation_reason="Terminal updates stopped" if stale
                            else "Scalp time horizon ended",
                        ))
                        del engine.active[key]
                        engine.candidates.pop(key, None)
                    if stale:
                        self.latest[symbol] = engine.waiting(
                            "Terminal scalp data is stale or unavailable"
                        )
                self._update_history(updates)
            for update in updates:
                self._persist(update)

    def _update_history(self, updates):
        if updates:
            by_id = {row["id"]: row for row in updates}
            for row in self.history:
                if row["id"] in by_id:
                    row.update(by_id[row["id"]])

    def _persist(self, signal, obs=None, config=None, agent=None):
        if obs is not None:
            path = self.data / f"input-{signal['input_sha256']}.json"
            if not path.exists():
                input_data = (
                    obs.audit()[0] if isinstance(obs, TerminalAnalysisInput) else obs.model_dump()
                )
                self._write(path, input_data)
            self._write(
                self.data / f"trace-{signal['id']}.json",
                {
                    "signal": signal,
                    "input_sha256": signal["input_sha256"],
                    "config": config.model_dump(),
                    "strategy_evidence": agent,
                },
            )
        date = time.strftime("%Y-%m-%d", time.gmtime(signal["updated_at_ms"] / 1000))
        with (self.data / f"signals-{date}.ndjson").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(signal, allow_nan=False, separators=(",", ":")) + "\n")

    @staticmethod
    def _write(path, value):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(value, allow_nan=False, separators=(",", ":")), encoding="utf-8"
        )
        temporary.replace(path)

    def snapshot(self):
        now = int(time.time() * 1000)
        with self.condition:
            markets = copy.deepcopy(self.latest)
            history = list(copy.deepcopy(self.history))
            config = self.config.model_dump()
        for market in markets.values():
            if (
                self.state == "stopped"
                or not market.get("analyzed_at_ms")
                or now - market["analyzed_at_ms"] > config["maxDataAgeMs"]
            ):
                market.update(
                    action="WAIT",
                    ready=False,
                    reasons=["Terminal scalp data is stale or unavailable"],
                )
                for agent in market["agents"]:
                    agent["action"] = "WAIT"
                market["signals"] = []
        for signal in history:
            if (
                signal["status"] in ("ACTIVE", "TP1_REFERENCE_REACHED", "TP2_REFERENCE_REACHED")
                and now >= signal["expires_at_ms"]
            ):
                signal["status"] = "EXPIRED"
        return {
            "pipeline": PIPELINE,
            "source": SOURCE,
            "status": self.state,
            "error": self.error,
            "markets": markets,
            "history": history,
            "settings": config,
            "mt5_pipeline_retained": True,
            "news_hunter_pipeline_retained": True,
            "delivery": {"coalesced": self.coalesced, "rejected": self.rejected},
            "execution_eligible": False,
        }

    def _monitor(self):
        value = self.snapshot()
        value["markets"] = {
            s: {
                k: m.get(k)
                for k in (
                    "symbol",
                    "ready",
                    "action",
                    "reasons",
                    "analyzed_at_ms",
                    "price",
                    "provenance",
                    "main_agent_count",
                    "specialist_count",
                    "processing_ms",
                )
            }
            | {"agent_actions": [{"key": a["key"], "action": a["action"]} for a in m["agents"]]}
            for s, m in value["markets"].items()
        }
        value["history"] = value["history"][:20]
        self._write(self.data / "monitor.json", value)

    def settings(self, value):
        with self.journal_lock:
            self._write(self.settings_path, value.model_dump())
            now = int(time.time() * 1000)
            with self.condition:
                updates = [
                    dict(signal, status="INVALIDATED", updated_at_ms=now,
                         invalidation_reason="Nine-agent scalp settings changed")
                    for signal in self.history
                    if signal["status"] in ("ACTIVE", "TP1_REFERENCE_REACHED", "TP2_REFERENCE_REACHED")
                ]
                self._update_history(updates)
                self.config = value
                self.engines = {s: TerminalScalpEngine(s) for s in COINS}
                self.latest = {s: copy.deepcopy(e.latest) for s, e in self.engines.items()}
                self.pending.clear()
            for update in updates:
                self._persist(update)
        return {"saved": True, "settings": value.model_dump()}

    async def close(self):
        with self.condition:
            self.stop = True
            self.pending.clear()
            self.condition.notify_all()
        if self.thread:
            await asyncio.to_thread(self.thread.join, 5)
        self.state = "stopped"


def register_terminal_scalping(app, service, authenticated, operator):
    prefix = "/api/v1/signals/terminal-scalping"

    @app.get(prefix)
    def snapshot(_=Depends(authenticated)):
        return JSONResponse(service.snapshot())

    @app.post(prefix + "/settings")
    def settings(body: ScalpingSettings, _=Depends(operator)):
        return service.settings(body)

    @app.get(prefix + "/trace/{signal_id}")
    def trace(signal_id: str, _=Depends(authenticated)):
        try:
            identifier = str(UUID(signal_id))
        except ValueError:
            raise HTTPException(400, "Invalid scalp signal identifier") from None
        path = service.data / f"trace-{identifier}.json"
        if not path.is_file():
            raise HTTPException(404, "Nine-agent scalp trace is unavailable")
        trace = json.loads(path.read_text(encoding="utf-8"))
        trace["terminal_input"] = json.loads(
            (service.data / f"input-{trace['input_sha256']}.json").read_text(encoding="utf-8")
        )
        return trace
