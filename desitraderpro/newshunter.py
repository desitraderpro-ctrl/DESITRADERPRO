"""Event-driven official Terminal analysis, isolated from the retained MT5 pipeline."""

import asyncio
import copy
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from queue import SimpleQueue
from typing import Any
from uuid import UUID

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse

from .newshunter_browser_state import BrowserAction, BrowserLayout, NewsHunterBrowserState
from .terminal_native import (
    TerminalAnalysisInput,
    TerminalEngine,
    TerminalGoldReference,
    TerminalObservation,
    TerminalSettings,
)
from .terminal_scalping import TerminalScalpingService, register_terminal_scalping

NewsHunterSettings = TerminalSettings


class NewsHunterService:
    def __init__(self, root: Path, data: Path):
        self.browser = NewsHunterBrowserState()
        self.root, self.data = root, data
        self.data.mkdir(parents=True, exist_ok=True)
        self.gold_signal_changed = threading.Event()
        self.gold_publications = SimpleQueue()
        self.gold_publication_listener: Callable[[], None] | None = None
        self.scalping = TerminalScalpingService(
            data / 'nine-agent-scalping', self._gold_published,
            gold_publications=self.gold_publications,
        )
        self.settings_path = data / "terminal-settings.json"
        options = {}
        for path in (data / "settings.json", self.settings_path):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                options.update(
                    {k: v for k, v in value.items() if k in TerminalSettings.model_fields}
                )
            except (OSError, ValueError, AttributeError):
                pass
        try:
            self.config = TerminalSettings(**options).model_dump()
        except ValueError:
            self.config = TerminalSettings().model_dump()
        self._condition = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        self.process = self.port = None
        self.state, self.error = "disabled", ""
        self.latest: dict[str, Any] = {
            "schema_version": 2,
            "service": "News Hunter FX Terminal-native analysis",
            "symbols": {},
            "generated_at_ms": None,
        }
        self.history: list[dict] = []
        self.legacy_history: list[dict] = []
        self.pending: dict[str, TerminalAnalysisInput] = {}
        self.gold_market_observation: TerminalObservation | None = None
        self.gold_market_reference: TerminalGoldReference | None = None
        self.inputs: dict[str, dict] = {}
        self.engines = {s: TerminalEngine(s) for s in ("BTCUSD", "XAUUSD")}
        self.last_revisions: dict[tuple[str, str], int] = {}
        self.coalesced = self.rejected = 0
        self._monitor_at = 0.0
        self.monitor_error = ""
        for pattern, destination in (
            ("terminal-signals-*.ndjson", self.history),
            ("signals-*.ndjson", self.legacy_history),
        ):
            for path in sorted(data.glob(pattern))[-7:]:
                try:
                    with path.open("rb") as stream:
                        stream.seek(max(0, path.stat().st_size - 2 * 1024 * 1024))
                        if stream.tell():
                            stream.readline()
                        for line in (
                            stream.read().decode("utf-8", errors="replace").splitlines()[-200:]
                        ):
                            try:
                                row = json.loads(line)
                                if row.get("signal_id") and row.get("action") in ("BUY", "SELL"):
                                    destination.insert(0, row)
                            except ValueError:
                                pass
                except OSError:
                    pass
            del destination[200:]
        self.logged = {r["signal_id"] for r in self.history}

    @property
    def terminal_origin(self):
        return ""

    def _gold_published(self):
        try:
            listener = self.gold_publication_listener
            if listener is not None:
                listener()
        finally:
            self.gold_signal_changed.set()

    def start(self):
        with self._condition:
            if self._thread and self._thread.is_alive():
                return
            self._stop = False
            self.state = "awaiting_terminal"
            self._thread = threading.Thread(
                target=self._run, name="newshunter-terminal", daemon=True
            )
            self._thread.start()
            self.scalping.start()

    def offer_terminal(self, observation: TerminalObservation):
        """Internal native callback; there is no HTTP market-data ingestion endpoint."""
        with self._condition:
            if self._stop or self.state == "disabled":
                return False
            key = observation.symbol, observation.session_id
            if observation.revision <= self.last_revisions.get(key, 0):
                self.rejected += 1
                return False
            self.last_revisions[key] = observation.revision
            if len(self.last_revisions) > 64:
                self.last_revisions = {key: observation.revision}
            if observation.symbol in self.pending:
                self.coalesced += 1
            source = TerminalAnalysisInput(observation)
            self.pending[observation.symbol] = source
            if observation.symbol == "XAUUSD":
                # Department C reads the accepted observation before analysis and audit writes.
                self.gold_market_observation = observation
            self._condition.notify()
            self.scalping.offer_terminal(source)
            return True

    def offer_gold_reference(self, reference: TerminalGoldReference | None):
        """Small quote-only callback from the existing provider socket on the Qt thread."""
        if reference is None:
            self.gold_market_observation = None
            self.gold_market_reference = None
            return
        if self._stop:
            return
        previous = self.gold_market_reference
        if (previous is not None and previous.session_id == reference.session_id
                and previous.timestamp_ms is not None and reference.timestamp_ms is not None
                and reference.timestamp_ms < previous.timestamp_ms):
            return
        self.gold_market_reference = reference

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._stop or bool(self.pending), timeout=0.5)
                if self._stop:
                    break
                batch, self.pending = self.pending, {}
                config = TerminalSettings(**self.config)
                engines = self.engines
            for symbol, source in batch.items():
                try:
                    now = int(time.time() * 1000)
                    result = engines[symbol].evaluate(source, config, now)
                    input_data, _ = source.audit()
                    event = None
                    with self._condition:
                        if engines is not self.engines:
                            continue
                        if result["signal_id"] and result["signal_id"] not in self.logged:
                            event = copy.deepcopy(result)
                    if event:
                        date = time.strftime("%Y-%m-%d", time.gmtime(now / 1000))
                        temporary = self.data / f"trace-{event['signal_id']}.tmp"
                        temporary.write_text(
                            json.dumps(
                                {
                                    "signal": event,
                                    "terminal_input": input_data,
                                    "config": config.model_dump(),
                                },
                                allow_nan=False,
                            ),
                            encoding="utf-8",
                        )
                        temporary.replace(self.data / f"trace-{event['signal_id']}.json")
                        with (self.data / f"terminal-signals-{date}.ndjson").open(
                            "a", encoding="utf-8"
                        ) as file:
                            file.write(
                                json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n"
                            )
                    with self._condition:
                        if engines is not self.engines:
                            continue
                        self.latest["symbols"][symbol] = result
                        self.inputs[symbol] = input_data
                        self.latest.update(generated_at_ms=now, mode=config.mode)
                        self.state, self.error = "running", ""
                        if event:
                            self.logged.add(event["signal_id"])
                            if len(self.logged) > 10000:
                                self.logged = {row["signal_id"] for row in self.history} | {
                                    event["signal_id"]
                                }
                            self.history.insert(0, event)
                            del self.history[200:]
                            if symbol == "XAUUSD":
                                self.gold_publications.put(("B", event))
                    if symbol == "XAUUSD" and event:
                        self._gold_published()
                except (ValueError, OSError, TypeError, KeyError):
                    with self._condition:
                        self.error = (
                            "Terminal analysis rejected an invalid or unavailable observation"
                        )
                        self.rejected += 1
                        self.inputs.pop(symbol, None)
                        self.latest["symbols"][symbol] = self._waiting(symbol, self.error)
            if time.monotonic() - self._monitor_at >= 1:
                self._persist_monitor()
        self.state = "stopped"
        self._persist_monitor()

    def _persist_monitor(self):
        """A small local health record; no credentials, account fields, or raw browser storage."""
        now = int(time.time() * 1000)
        with self._condition:
            markets = {}
            for symbol in self.engines:
                result = self.latest["symbols"].get(
                    symbol, self._waiting(symbol, "Awaiting Terminal")
                )
                expired = now > result.get("expires_at_ms", 0) or self.state != "running"
                markets[symbol] = {
                    key: copy.deepcopy(result.get(key))
                    for key in (
                        "source",
                        "source_symbol",
                        "score",
                        "confidence",
                        "price",
                        "provenance",
                        "quality",
                        "signal_id",
                    )
                }
                markets[symbol].update(
                    action="WAIT" if expired else result.get("action", "WAIT"),
                    ready=bool(result.get("ready")) and not expired,
                )
            payload = {
                "schema_version": 1,
                "published_at_ms": now,
                "analysis_source": "News Hunter FX Terminal",
                "mt5_pipeline_retained": True,
                "mt5_inputs_used": False,
                "status": self.state,
                "markets": markets,
            }
        try:
            temporary = self.data / "terminal-monitor.tmp"
            temporary.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
            temporary.replace(self.data / "terminal-monitor.json")
            self.monitor_error = ""
        except (OSError, ValueError):
            self.monitor_error = "Terminal monitoring record could not be saved"
        self._monitor_at = time.monotonic()

    def _waiting(self, symbol, reason):
        return {
            "symbol": symbol,
            "source": "News Hunter FX Terminal",
            "action": "WAIT",
            "direction": 0,
            "ready": False,
            "signal_id": "",
            "expires_at_ms": 0,
            "reasons": [reason],
            "quality": {"missing_data": [reason]},
            "features": {},
        }

    def snapshot(self):
        with self._condition:
            value = copy.deepcopy(self.latest)
            history, legacy = copy.deepcopy(self.history), copy.deepcopy(self.legacy_history)
            config = dict(self.config)
        now = int(time.time() * 1000)
        for symbol in ("BTCUSD", "XAUUSD"):
            current = value["symbols"].setdefault(
                symbol, self._waiting(symbol, "Waiting for this official Terminal market session")
            )
            if now > current.get("expires_at_ms", 0) or self.state != "running":
                current.update(
                    action="WAIT",
                    direction=0,
                    ready=False,
                    signal_id="",
                    reasons=["Official Terminal data is unavailable or stale"],
                )
                if current.get("features", {}).get("multi_factor_signal"):
                    current["features"]["multi_factor_signal"]["action"] = "WAIT"
        return {
            "status": self.state,
            "error": self.error,
            "terminal_url": None,
            "config": config,
            "snapshot": value,
            "history": history,
            "legacy_history": legacy,
            "analysis_source": "News Hunter FX Terminal",
            "mt5_inputs_used": False,
            "mt5_pipeline_retained": True,
            "independent_analysis_feed": False,
            "signals_only": True,
            "browser": self.browser.snapshot(),
            "delivery": {"coalesced": self.coalesced, "rejected": self.rejected},
        }

    def settings(self, body: TerminalSettings):
        options = body.model_dump()
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(options, indent=2), encoding="utf-8")
        temporary.replace(self.settings_path)
        with self._condition:
            self.config = options
            self.engines = {s: TerminalEngine(s) for s in ("BTCUSD", "XAUUSD")}
            self.latest["symbols"] = {}
            self.inputs = {}
        return {"saved": True, "config": options, "status": self.state}

    async def close(self):
        with self._condition:
            self._stop = True
            self.pending.clear()
            self.gold_market_observation = None
            self.gold_market_reference = None
            self._condition.notify_all()
        if self._thread:
            await asyncio.to_thread(self._thread.join, 5)
        await self.scalping.close()
        self.state = "stopped"


def register_newshunter(app, service, authenticated, operator):
    register_terminal_scalping(app, service.scalping, authenticated, operator)
    prefix = "/api/v1/institutional/newshunter"

    @app.post(prefix + "/browser/layout")
    def browser_layout(body: BrowserLayout, _=Depends(authenticated)):
        service.browser.update(body)
        return {"received": True}

    @app.post(prefix + "/browser/action")
    def browser_action(body: BrowserAction, _=Depends(authenticated)):
        if not service.browser.command(body):
            raise HTTPException(409, "Open the official terminal link in your browser to sign in")
        return {"queued": True}

    @app.get(prefix)
    def snapshot(_=Depends(authenticated)):
        return JSONResponse(service.snapshot())

    @app.get(prefix + "/signal/{symbol}")
    def signal(symbol: str, _=Depends(authenticated)):
        if symbol not in service.engines:
            raise HTTPException(400, "Use BTCUSD or XAUUSD")
        return service.snapshot()["snapshot"]["symbols"][symbol]

    @app.get(prefix + "/trace/{signal_id}")
    def trace(signal_id: str, _=Depends(authenticated)):
        try:
            identifier = str(UUID(signal_id))
        except ValueError:
            raise HTTPException(400, "Invalid signal identifier") from None
        path = service.data / f"trace-{identifier}.json"
        if not path.is_file():
            raise HTTPException(404, "Terminal input trace is unavailable")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.get(prefix + "/observation/{symbol}")
    def observation(symbol: str, _=Depends(authenticated)):
        if symbol not in service.engines:
            raise HTTPException(400, "Use BTCUSD or XAUUSD")
        with service._condition:
            if symbol not in service.inputs:
                raise HTTPException(404, "Terminal observation is unavailable")
            return {
                "terminal_input": copy.deepcopy(service.inputs[symbol]),
                "decision": service.snapshot()["snapshot"]["symbols"][symbol],
            }

    @app.get(prefix + "/export")
    def export(_=Depends(authenticated)):
        return JSONResponse(
            service.snapshot(),
            headers={
                "Content-Disposition": 'attachment; filename="news-hunter-terminal-signals.json"'
            },
        )

    @app.post(prefix + "/settings")
    def settings(body: TerminalSettings, _=Depends(operator)):
        return service.settings(body)
