"""Bounded event-driven Department C worker, isolated from broker execution."""
import copy
import json
import queue
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal
from uuid import uuid4

from fastapi import Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .adapters import DepartmentAdapters, mt5_tick
from .config import AGENTS, SUBAGENTS, DepartmentCSettings
from .engine import MasterDecisionController
from .features import MarketBuffer
from .model import MovementModel, cost_signature
from .mt5_reader import WORKER_MARKET_INTERFACE, WORKER_QUOTE_MAX_AGE_MS, ExistingMT5Reader
from .store import BufferedDepartmentCStore, DepartmentCStore
from .unified import UnifiedSignalStreams

QUOTE_POLL_PROOF_AGE_MS = 3000


class DepartmentCService:
    def __init__(self, directory, department_b, catalog, history_reader, read_only_binding=None, quote_observer=None,
                 async_persistence=False, market_metadata=None, execution_readiness=None):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        self.settings_path = directory / "settings.json"
        try:
            self.config = DepartmentCSettings.model_validate_json(self.settings_path.read_text())
        except (OSError, ValueError):
            self.config = DepartmentCSettings()
        self.async_persistence = async_persistence
        self.store: Any = (BufferedDepartmentCStore if async_persistence else DepartmentCStore)(directory / "department-c.sqlite3")
        self.adapters = DepartmentAdapters(department_b)
        self.catalog_reader, self.history_reader = catalog, history_reader
        self.catalog = catalog()
        self.buffer = MarketBuffer()
        self.controller = MasterDecisionController()
        self.model = MovementModel(directory)
        self.events: queue.Queue[tuple[dict[str, Any], int]] = queue.Queue(maxsize=8192)
        self.controls: queue.Queue[DepartmentCSettings] = queue.Queue(maxsize=8)
        self.stopping = threading.Event()
        self.lock = threading.RLock()
        self.thread = None
        self.training_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="department-c-training")
        self.training_job = None
        self.monitor_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='department-c-monitor')
        self.monitor_job = None
        self.catalog_job = None
        self.monitor_error = ''
        self.pending_outcomes = {}
        self.dropped = self.processed = self.rejected = 0
        self.overflow_at_ms = 0
        self.active_account = self.config.account_id or next(
            (a["id"] for a in self.catalog if a.get("preferred")),
            next((a["id"] for a in self.catalog if a.get("mapping", {}).get("symbol") == "XAUUSD"),
                 self.catalog[0]["id"] if self.catalog else ""))
        self.last_analysis = self.last_monitor = self.last_catalog = 0.
        self.performance_cache = {}
        self.initialized_session = None
        self.status, self.error = "AWAITING_LIVE_MT5", ""
        self.latest = {}
        self.imported_coverage = {}
        self.last_inputs = {}
        self.last_signature = None
        self.read_only_binding = read_only_binding
        self.quote_observer = quote_observer
        self.reader = ExistingMT5Reader(self._reader_event) if read_only_binding else None
        self.reader_binding = None
        self.last_binding_probe = 0.
        self.read_only_status = "STARTING" if self.reader else "EXISTING_EVENT_BRIDGE"
        self.read_only_error = ""
        self.native_feed_selected = False
        self.last_drain_count = 0
        self.last_drain_ms = 0.
        self.live_quote = {}
        self.last_quote_poll = {}
        self.quote_lock = threading.Lock()
        self.live_lock = threading.RLock()
        self.basket_signal_changed = threading.Event()
        self.streams = UnifiedSignalStreams(directory / "unified-signals.sqlite3",
                                           on_basket_candidate=self.basket_signal_changed.set)
        self.live_alignment = MarketBuffer()
        self.live_sync = {}
        self.live_sync_key = None
        self.alignment_thread = None
        self.stream_thread = None
        self.stream_wake = getattr(department_b, 'gold_signal_changed', threading.Event())
        self.stream_error = ''
        self.stream_markers = {}
        self.market_metadata = market_metadata
        self.symbol_specification = {}
        self.execution_readiness = execution_readiness
        self.execution_cache: dict[str,Any] = {'status':'EXECUTION_BLOCKED','reasons':['ACCOUNT_AUTHORIZATION_REQUIRED']}
        self.execution_job = None
        self.last_execution_probe = 0.
        self.history_job = None
        self.signal_executor = None
        self.execution_executor = ThreadPoolExecutor(max_workers=1,thread_name_prefix='department-c-optional-execution')
        self.execution_jobs = {}
        self.execution_attempted = set()
        self.execution_retry_at = {}
        if self.adapters.publication_queue is not None:
            department_b.gold_publication_listener = self._observe_gold_publication

    def _observe_gold_publication(self):
        if self.stopping.is_set():
            return
        try:
            self.streams.observe_publication(self.adapters.signal_events(), self.config)
        except (KeyError, TypeError, ValueError) as error:
            self.stream_error = type(error).__name__ + ': Upstream publication observation unavailable'

    def _accept_market_event(self, event):
        if event.get('department_c_native_direct') and not self.native_feed_selected:
            return False
        if not self.reader:
            return True
        if self.native_feed_selected:
            binding = self.reader_binding or {}
            if event.get('department_c_native_direct'):
                expected = binding.get('native_session_id')
                return (not expected or event.get('session_id') == expected) and (
                    not binding.get('account_id') or event.get('account_id') == binding['account_id'])
            if event.get('kind') == 'tick':
                return bool(binding.get('worker_session_id')) and not event.get('department_c_read_only') and (
                    event.get('account_id'), event.get('session_id')
                ) == (binding['account_id'], binding['worker_session_id'])
            return not event.get('department_c_read_only')
        binding = self.reader_binding or {}
        if binding.get("market_interface") == WORKER_MARKET_INTERFACE:
            # Accept only this authenticated account worker's session. Queued
            # observations from a previous login cannot refresh the new source.
            return (not event.get("department_c_read_only")
                    and event.get("account_id") == binding["account_id"]
                    and (event.get("session_id") == binding["worker_session_id"]
                         or event["kind"] == "feed_overflow" and event.get("session_id") is None))
        if event.get('kind') in ('tick', 'bars', 'feed_overflow') or event.get('department_c_read_only'):
            return bool(event.get('department_c_read_only'))
        return True

    def _select_market_source(self, binding):
        if self.reader is None:
            return
        native = bool(binding and binding.get('market_interface') == 'NATIVE_MQL5_READ_ONLY')
        previous = self.reader_binding or {}
        selected = binding or {}
        old_session = previous.get('worker_session_id')
        same_worker = bool(old_session and old_session == selected.get('worker_session_id')
                           and previous.get('account_id') == selected.get('account_id')
                           and previous.get('symbol') == selected.get('symbol'))
        if not same_worker and (native != self.native_feed_selected or binding != self.reader_binding):
            self._invalidate_pending('UNAVAILABLE_MT5_SOURCE_CHANGED')
            self.controller.active_signal = None
            self.latest = {}
            self.last_signature = None
            self.buffer = MarketBuffer()
            self.initialized_session = None
            self.status = 'AWAITING_LIVE_MT5'
            with self.live_lock:
                with self.quote_lock:
                    self.live_quote = {}
                    self.last_quote_poll = {}
                    self.native_feed_selected = native
                    self.reader_binding = binding
                self.streams.reset()
        else:
            with self.quote_lock:
                self.native_feed_selected = native
                self.reader_binding = binding
        worker_feed = bool(binding and binding.get("market_interface") == WORKER_MARKET_INTERFACE)
        # Both modes use quotes already delivered by the current account worker.
        self.reader.select(None if native or worker_feed else binding)
        if native or worker_feed:
            self.read_only_status, self.read_only_error = 'CONNECTED_READ_ONLY', ''
        else:
            self.read_only_status = 'STARTING' if binding else 'EXISTING_MT5_MAPPING_UNAVAILABLE'

    def _reader_event(self, event):
        if not self._accept_market_event(event):
            return
        if event.get('department_c_native_direct') and event.get('kind') == 'tick' and self.quote_observer:
            self.quote_observer(event)
        self.submit(event)

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._run, name="department-c-xauusd", daemon=True)
        self.thread.start()
        if self.reader:
            self.alignment_thread = threading.Thread(target=self._run_live_alignment,
                name="department-c-live-alignment", daemon=True)
            self.alignment_thread.start()
        self.stream_thread = threading.Thread(target=self._run_streams,name='department-c-independent-signals',daemon=True)
        self.stream_thread.start()

    def submit(self, event):
        if self.stopping.is_set() or event.get("kind") not in ("tick", "bars", "state", "symbol_mapping", "feed_overflow"):
            return
        if (event['kind'] == 'state' and event['account_id'] == self.active_account
                and not event.get('department_c_read_only') and not event.get('department_c_native_direct')
                and event['payload'].get('status') not in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED', 'DEMO_ARMED')):
            with self.quote_lock:
                if event.get('session_id') in (None, self.last_quote_poll.get('session_id')):
                    self.last_quote_poll = {}
        if not self._accept_market_event(event):
            return  # One account/session source; never mix bridge and reader sequence spaces.
        if event['kind']=='tick':
            if event.get('arrival_monotonic_ns') is None:
                event = {**event,'arrival_monotonic_ns':time.monotonic_ns()}
            if event['account_id'] != self.active_account:
                return
            tick = mt5_tick(event,self._mapping(self.active_account),int(time.time()*1000))
            quote_only = event.get('department_c_quote_only')
            if tick and tick['timestamp_ms'] - tick['received_at_ms'] > self.config.max_clock_lead_ms:
                return
            if quote_only and (not tick or not tick['quote_valid']):
                return
            if tick:
                # Quote intake stays independent of the pairing database and
                # the dashboard snapshot built by the validation thread.
                with self.quote_lock:
                    if not self._accept_market_event(event) or event['account_id'] != self.active_account:
                        return
                    if quote_only:
                        self._record_quote_poll(tick, event['payload'])
                        if not self._quote_is_fresh(tick, tick['received_at_ms']):
                            return
                    prior = self.live_quote
                    same_market = bool(prior and all(tick[key] == prior.get(key) for key in ('account_id', 'broker_symbol')))
                    same_source = same_market and tick['session_id'] == prior['session_id']
                    tick['transport'] = ('MT5_WORKER_SNAPSHOT' if quote_only else
                                         'NATIVE_CAPTURE' if event.get('department_c_native_direct') else 'MT5_WORKER')
                    superseded = same_market and (
                        tick['timestamp_ms'] < prior['timestamp_ms']
                        or tick['timestamp_ms'] == prior['timestamp_ms'] and prior.get('quote_valid') and (
                            not same_source or tick['transport'] != prior.get('transport')
                            or (tick.get('sequence') or 0) <= (prior.get('sequence') or 0))
                        or not tick['quote_valid'] and self._quote_is_fresh(prior, tick['received_at_ms']))
                    if not superseded:
                        tick['jump_detection_available'] = same_source
                        tick['unexpected_jump'] = bool(same_source and
                            abs(tick['price']-prior['price']) > self.config.max_tick_jump_price)
                        self.live_quote = tick
                    elif quote_only or prior.get('transport') != 'MT5_WORKER_SNAPSHOT':
                        return
                    # The quote-only path leaves the ordered broker tape to its
                    # own buffer, even when those events arrive a little later.
            if quote_only:
                return
        try:
            self.events.put_nowait((event, int(time.time()*1000)))
        except queue.Full:
            self.dropped += 1
            self.overflow_at_ms = int(time.time()*1000)

    def _mapping(self, account):
        return next((a.get("mapping", {}) for a in self.catalog if a["id"] == account), {})

    def _import(self, payload):
        if payload.get("symbol") != self._mapping(self.active_account).get("symbol"):
            return
        count = self.buffer.import_bars(payload)
        if count:
            self.imported_coverage[payload["timeframe"]] = {"count": count,
                "origin": "MT5_TERMINAL_AVAILABLE_HISTORY", "imported_at_ms": int(time.time()*1000)}
            self.store.imported_bars(self.active_account, payload)

    def _tick(self, event, received):
        tick = mt5_tick(event, self._mapping(self.active_account), received)
        if not tick or not self.buffer.tick(tick):
            return
        if self.initialized_session != self.buffer.identity:
            self._invalidate_pending("UNAVAILABLE_MT5_SESSION_CHANGED")
            self.controller = MasterDecisionController()
            self.initialized_session = self.buffer.identity
            self.imported_coverage = {}
            if self.async_persistence:
                identity = self.buffer.identity
                self.history_job = (identity,self.monitor_executor.submit(self.history_reader,self.active_account,tick['broker_symbol']))
            else:
                for history in self.history_reader(self.active_account, tick["broker_symbol"]):
                    self._import(history)
        self.store.observation(tick)
        self.processed += 1
        self._outcomes(tick)

    def _outcomes(self, tick):
        for identity, pending in list(self.pending_outcomes.items()):
            decision = pending["decision"]
            if (decision["mt5"].get("account_id"), decision["mt5"].get("session_id")) != self.buffer.identity:
                del self.pending_outcomes[identity]
                continue
            elapsed = tick["timestamp_ms"]-decision["timestamp_ms"]
            if elapsed < 0:
                continue
            change = tick["price"]-decision["mt5"]["price"]
            pending["maximum"] = max(pending["maximum"], change)
            pending["minimum"] = min(pending["minimum"], change)
            if pending["previous_at"] and tick["timestamp_ms"]-pending["previous_at"] > self.config.outcome_tolerance_ms:
                pending["gap"] = True
            pending["previous_at"] = tick["timestamp_ms"]
            for horizon in (15, 30, 60):
                if horizon in pending["completed"] or elapsed < horizon*1000:
                    continue
                price_observed = not pending["gap"] and elapsed <= horizon*1000+self.config.outcome_tolerance_ms
                valid = price_observed and tick.get("quote_valid") and decision.get("training_eligible")
                direction = decision["direction"]
                forecast = decision["forecasts"][str(horizon)]["direction"]
                predicted = 1 if forecast == "UP" else -1 if forecast == "DOWN" else 0
                cost = decision["references"]["total_cost"] or 0
                threshold = decision["outcome_threshold"]+cost
                label = 1 if change > threshold else -1 if change < -threshold else 0
                directional_change = ((tick["bid"]-decision["mt5"]["ask"]) if direction > 0 else
                    (decision["mt5"]["bid"]-tick["ask"]) if direction < 0 else change) if tick.get("quote_valid") and decision["mt5"].get("quote_valid") else None
                outcome = {"state": "COMPLETE" if valid else "OBSERVED_UNLABELLED_COSTS" if price_observed and tick.get("quote_valid") else "UNAVAILABLE_DATA_GAP_OR_QUOTES",
                    "timestamp_ms": tick["timestamp_ms"], "elapsed_ms": elapsed, "label": label if valid else None,
                    "movement": change if price_observed else None, "directional_net_quote_movement": directional_change if price_observed else None,
                    "favorable": max(0, pending["maximum"] if direction > 0 else -pending["minimum"]) if price_observed else None,
                    "adverse": max(0, -pending["minimum"] if direction > 0 else pending["maximum"]) if price_observed else None,
                    "forecast_direction": predicted, "correct": predicted == label if valid else None,
                    "confirmed": decision["decision"].startswith(("PREMIUM", "VALID")),
                    "source": "ACTUAL_FUTURE_MT5_XAUUSD", "trade_result": False}
                outcome["cost_signature"] = decision["cost_signature"]
                outcome.update(feature_eligible=decision.get("forward_feature_eligible", False),
                    initial_spread=decision["mt5"].get("spread"), future_spread=tick.get("spread"))
                outcome.update(upstream_a_directions=decision.get("upstream_a_directions", {}),
                    agent_directions=decision.get("agent_directions", {}), horizon_seconds=horizon,
                    account_id=decision["mt5"]["account_id"],
                    calibrated_prediction=decision["forecasts"][str(horizon)].get("probabilities"))
                self.store.outcome(decision, horizon, outcome)
                pending["completed"].add(horizon)
            if len(pending["completed"]) == 3:
                del self.pending_outcomes[identity]

    def _analyze(self):
        started = time.perf_counter()
        now = int(time.time()*1000)
        inputs = self.adapters.read()
        inputs["department_a"]["measured_reliability"] = {
            key.split(":", 1)[1]: value for key, value in self.performance_cache.get(
                "agent_reliability", {}).get("department_a", {}).items()
            if key.startswith(self.active_account+":") and value.get("samples", 0) >= 20}
        quote = self.buffer.ticks[-1] if self.buffer.ticks else {}
        signature = (quote.get("timestamp_ms"), quote.get("sequence"),
            inputs["binance"].get("revision"),
            inputs["department_a"]["original"].get("analyzed_at_ms"),
            now-quote.get("timestamp_ms", 0) <= self.config.max_feed_age_ms,
            now-(inputs["binance"].get("timestamp_ms") or 0) <= self.config.max_feed_age_ms)
        if signature == self.last_signature and self.latest.get("expires_at_ms", 0) > now:
            return
        self.last_signature = signature
        result = self.controller.evaluate(self.buffer, inputs, self.config, self.model, now)
        def reject(reason):
            if result.get("published"):
                self.controller.issued.discard(tuple(result["setup_key"]))
            result.update(decision="WAIT", early_signal=None, reason=reason,
                training_eligible=False, published=False, active_signal=None)
            result["gates"].append(reason)
            self.controller.active_signal = None
            validation = next(row for row in result["agents"] if row["key"] == "validation")
            validation.update(status="REJECTED", direction=0)
            validation["findings"]["master_gates"] = list(result["gates"])
        account: dict[str, Any] = next((a for a in self.catalog if a["id"] == self.active_account), {})
        connected = self.read_only_status == "CONNECTED_READ_ONLY" if self.reader else account.get("status") in (
            "CONNECTED_READ_ONLY", "LIVE_LOCKED", "DEMO_ARMED")
        if not connected:
            reject("Selected MT5 account is not connected")
        if now-self.overflow_at_ms < self.config.min_sync_span_seconds*1000:
            reject("Department C input queue overflow; rebuilding coverage")
        if self.store.observation_error:
            reject(self.store.observation_error)
        result["outcome_threshold"] = self.config.min_movement_price
        provisional = copy.deepcopy(result)
        if self.async_persistence:
            result['processing_ms'] = (time.perf_counter()-started)*1000
            if result['processing_ms'] > self.config.processing_deadline_ms:
                reject('Department C diagnostic processing deadline exceeded')
            self.store.analysis(copy.deepcopy(result),inputs)
            if result.get('mt5') and -self.config.max_clock_lead_ms <= now-result['mt5']['timestamp_ms'] <= self.config.max_feed_age_ms:
                self.pending_outcomes[result['id']] = {'decision':result,'completed':set(),
                    'maximum':0.,'minimum':0.,'previous_at':result['mt5']['timestamp_ms'],'gap':False}
            with self.lock:
                self.latest, self.last_inputs = result, inputs
                self.status, self.error = 'RUNNING' if self.buffer.ticks else 'AWAITING_LIVE_MT5',''
            return
        provisional.update(decision="WAIT", published=False, active_signal=None, reason="Persistence validation pending")
        self.store.decision(provisional, inputs)
        result["input_sha256"] = provisional["input_sha256"]
        self.store.commit()
        result["processing_ms"] = (time.perf_counter()-started)*1000
        if result["processing_ms"] > self.config.processing_deadline_ms:
            reject("Department C processing and persistence deadline exceeded")
        self.store.update_decision(result)
        self.store.commit()
        if result.get("mt5") and -self.config.max_clock_lead_ms <= now-result["mt5"]["timestamp_ms"] <= self.config.max_feed_age_ms:
            self.pending_outcomes[result["id"]] = {"decision": result, "completed": set(),
                "maximum": 0., "minimum": 0., "previous_at": result["mt5"]["timestamp_ms"], "gap": False}
        with self.lock:
            self.latest = result
            self.last_inputs = inputs
            self.status, self.error = "RUNNING" if self.buffer.ticks else "AWAITING_LIVE_MT5", ""

    def _run(self):
        try:
            while not self.stopping.is_set():
                try:
                    settings = self.controls.get_nowait()
                except queue.Empty:
                    settings = None
                if settings is not None:
                    with self.lock:
                        self._apply_config(settings)
                if self.reader and not self.stopping.is_set() and time.monotonic()-self.last_binding_probe >= 5:
                    binding = self.read_only_binding(self.active_account)
                    prior = self.reader_binding
                    if binding != prior:
                        self._select_market_source(binding)
                    self.last_binding_probe = time.monotonic()
                self._drain_market_events()
                if self.history_job is not None and self.history_job[1].done():
                    identity, job = self.history_job
                    self.history_job = None
                    if identity == self.buffer.identity:
                        for history in job.result():
                            self._import(history)
                moment = time.monotonic()
                if self.catalog_job is not None and self.catalog_job.done():
                    try:
                        self.catalog = self.catalog_job.result()
                        if not self.active_account and self.catalog:
                            self.active_account = self.catalog[0]["id"]
                    except Exception as error:
                        self.monitor_error = type(error).__name__+': Department C catalog refresh failed'
                    self.catalog_job = None
                if moment-self.last_catalog >= 5 and self.catalog_job is None:
                    self.last_catalog = moment
                    self.catalog_job = self.monitor_executor.submit(self.catalog_reader)
                diagnostic_interval = max(self.config.analysis_interval_ms,self.config.diagnostic_interval_ms) if self.async_persistence else self.config.analysis_interval_ms
                if moment-self.last_analysis >= diagnostic_interval/1000:
                    self.last_analysis = moment
                    if self.buffer.ticks:
                        with self.lock:
                            self._analyze()
                    self.store.commit()
                    self._expire_outcomes()
                if self.monitor_job is not None and self.monitor_job.done():
                    try:
                        self.performance_cache = self.monitor_job.result()
                        self.monitor_error = ''
                    except Exception as error:
                        self.monitor_error = type(error).__name__+': Department C monitor failed'
                    self.monitor_job = None
                    self.model.monitor_drift(self.active_account, self.performance_cache, self.config)
                if moment-self.last_monitor >= 10 and self.monitor_job is None:
                    self.last_monitor = moment
                    self.monitor_job = self.monitor_executor.submit(self._monitor_work)
        except Exception as error:
            self.error = type(error).__name__+": Department C worker stopped"
            self.status = "ERROR"
        finally:
            self.store.commit()

    def snapshot(self):
        live_view = self.live_snapshot()
        with self.lock:
            latest = copy.deepcopy(self.latest)
            inputs = copy.deepcopy(self.last_inputs)
            config = self.config.model_dump()
        now = int(time.time()*1000)
        stale = not latest or now-latest.get("mt5", {}).get("timestamp_ms", 0) > config["max_feed_age_ms"]
        expired = latest and now >= latest.get("expires_at_ms", 0)
        if latest and (stale or expired or self.error or not self.config.enabled):
            latest.update(decision="WAIT", early_signal=None,
                active_signal=None,
                reason="MT5 feed is stale or the previous decision has expired")
            validation = next((row for row in latest.get("agents", []) if row["key"] == "validation"), None)
            if validation:
                validation.update(status="REJECTED", direction=0)
                validation["findings"]["master_gates"] = [*latest.get("gates", []), latest["reason"]]
        matching_models = [model for key, model in self.model.models.items()
            if key.startswith(self.active_account+":") and model.get("calibrated")
            and model.get("cost_signature") == cost_signature(self.config)]
        verified = bool(not stale and not expired and not self.error and self.config.enabled and any(
            forecast.get("probabilities") for forecast in latest.get("forecasts", {}).values()))
        model_status = "CHRONOLOGICALLY VALIDATED" if verified else (
            "MODEL DRIFT — RULES FALLBACK" if matching_models and all(m.get("drift_detected") for m in matching_models)
            else "CALIBRATED MODEL STORED — AWAITING VALID INPUTS" if matching_models else "MODEL NOT TRAINED")
        return {"department": "C", "symbol": "XAUUSD", "name": "MASTER INTELLIGENCE — XAUUSD",
            'live':live_view,
            "status": self.status, "error": self.error, "monitor_error": self.monitor_error, "latest": latest,
            "read_only_feed": {"status": self.read_only_status,
                "last_error": self.read_only_error,
                "reader_process_id": getattr(getattr(self.reader, "process", None), "pid", None),
                "interface": (self.reader_binding or {}).get("market_interface", "EXISTING_EVENT_BRIDGE"),
                "capture_mode": ("AUTHENTICATED_RECENT_NATIVE_FILE_FRAMES" if self.native_feed_selected
                                 else "ACCOUNT_WORKER_MARKET_EVENTS"
                                 if (self.reader_binding or {}).get("market_interface") == WORKER_MARKET_INTERFACE
                                 else "EXISTING_MT5_API_SNAPSHOTS"),
                "orders_available": False, "terminal_launched": False, "execution_journal_used": False},
            "department_a": {"status": inputs.get("department_a", {}).get("status"),
                "normalized_agents": [{k: v for k, v in agent.items() if k not in ("original", "market_context")}
                    for agent in inputs.get("department_a", {}).get("normalized_agents", [])]},
            "department_b": {"status": inputs.get("department_b", {}).get("status"),
                "features": inputs.get("department_b", {}).get("features", {}),
                "additional_features": inputs.get("department_b", {}).get("additional_features", {})},
            "agent_registry": [{"key": k, "name": n} for k, n in AGENTS],
            "subagent_registry": [{"key": k, "parent": p, "name": n} for k, p, n in SUBAGENTS],
            "settings": config, "active_account": self.active_account,
            "sources": self.catalog, "imported_coverage": self.imported_coverage,
            "data_buffer": {"ticks": len(self.buffer.ticks), "synchronized_pairs": len(self.buffer.pairs),
                "pending_observations": self.events.qsize(),
                "observation_write_batches": self.store.observation_batches,
                "persistence_error": self.store.observation_error,
                "last_drain_count": self.last_drain_count, "last_drain_ms": self.last_drain_ms,
                "database_bytes": self.store.path.stat().st_size,
                "storage_directory": str(self.directory),
                "tick_history_origin": "COLLECTED_SINCE_DEPARTMENT_C_START", "dropped": self.dropped,
                "rejected": self.rejected, "timestamp_regressions": self.buffer.regressions},
            "performance": self.performance_cache, "training": {
                "status": model_status, "job": copy.deepcopy(self.training_job),
                "automatic_retraining": False, "probabilities_verified": verified},
            "history": [], "execution_supported":True,
            "execution_eligible":live_view['execution'].get('status')=='EXECUTION_READY',
            "automatic_execution":bool(live_view['execution'].get('department_c_auto_enabled') and live_view['execution'].get('status')=='EXECUTION_READY' and live_view['signals']),
            "automatic_submission_enabled":live_view['execution'].get('department_c_auto_enabled',False)}

    def _expire_outcomes(self):
        now = int(time.time()*1000)
        for identity, pending in list(self.pending_outcomes.items()):
            decision = pending["decision"]
            if now <= decision["timestamp_ms"]+60000+self.config.outcome_tolerance_ms:
                continue
            for horizon in (15, 30, 60):
                if horizon not in pending["completed"]:
                    self.store.outcome(decision, horizon, {"state": "UNAVAILABLE_NO_FUTURE_MT5", "label": None,
                        "source": "ACTUAL_FUTURE_MT5_XAUUSD_REQUIRED", "trade_result": False})
            del self.pending_outcomes[identity]

    def _monitor(self):
        value = self.snapshot()
        value.pop("department_a", None)
        value.pop("department_b", None)
        temporary = self.directory / "monitor.tmp"
        temporary.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
        temporary.replace(self.directory / "monitor.json")

    def _monitor_work(self):
        # Audit scans and dashboard file writes never run on the price-drain loop.
        performance = self.store.performance()
        self._monitor()
        return performance

    def configure(self, settings):
        if settings.account_id and settings.account_id not in {row["id"] for row in self.catalog}:
            raise ValueError("Choose an existing mapped MT5 account")
        if not self.thread or not self.thread.is_alive():
            with self.lock:
                self._apply_config(settings)
        else:
            try:
                self.controls.put_nowait(settings.model_copy(deep=True))
            except queue.Full:
                raise ValueError("Department C settings queue is full; retry after it applies") from None
        return {"queued": True, "settings": settings.model_dump()}

    def _apply_config(self, settings):
        with self.lock:
            prior = self.config.account_id
            self.config = settings
            self._invalidate_pending("UNAVAILABLE_SETTINGS_CHANGED")
            if prior != settings.account_id:
                self.active_account = settings.account_id or (self.catalog[0]["id"] if self.catalog else "")
                self.buffer = MarketBuffer()
                self.initialized_session = None
                self.latest = {}
                self.last_signature = None
            self.controller = MasterDecisionController()
            self.last_signature = None
            self.last_binding_probe = 0.
            temporary = self.settings_path.with_suffix(".tmp")
            temporary.write_text(settings.model_dump_json(), encoding="utf-8")
            temporary.replace(self.settings_path)

    def _invalidate_pending(self, reason):
        for pending in self.pending_outcomes.values():
            for horizon in (15, 30, 60):
                if horizon not in pending["completed"]:
                    self.store.outcome(pending["decision"], horizon, {"state": reason,
                        "label": None, "source": "ACTUAL_FUTURE_MT5_XAUUSD_REQUIRED", "trade_result": False})
        self.pending_outcomes.clear()

    def train(self, backend):
        with self.lock:
            if self.stopping.is_set():
                raise ValueError("Department C is shutting down")
            if self.training_job and self.training_job.get("status") == "RUNNING":
                raise ValueError("A chronological training job is already running")
            account, config = self.active_account, self.config.model_copy(deep=True)
            if not account:
                raise ValueError("Select an existing MT5 data account")
            identity = str(uuid4())
            self.training_job = {"id": identity, "status": "RUNNING", "backend": backend}
            def run():
                try:
                    result = self.model.train(self.store, account, config, backend, self.stopping)
                    completed = {"id": identity, "status": "COMPLETE", "result": result}
                except Exception as error:
                    completed = {"id": identity, "status": "CANCELLED" if self.stopping.is_set() else "FAILED", "error": type(error).__name__}
                with self.lock:
                    self.training_job = completed
            self.training_executor.submit(run)
            return dict(self.training_job)

    def close(self):
        self.stopping.set()
        self.stream_wake.set()
        if self.stream_thread:
            self.stream_thread.join(timeout=5)
        if self.alignment_thread:
            self.alignment_thread.join(timeout=5)
        if self.reader:
            self.reader.shutdown()
        if self.thread:
            self.thread.join(timeout=10)
        self.training_executor.shutdown(wait=True, cancel_futures=True)
        self.execution_executor.shutdown(wait=True,cancel_futures=True)
        self.monitor_executor.shutdown(wait=True, cancel_futures=True)
        self._invalidate_pending("UNAVAILABLE_SHUTDOWN")
        self.store.close()
        if not self.stream_thread or not self.stream_thread.is_alive():
            with self.live_lock:
                self.streams.close()

    def _run_streams(self):
        while not self.stopping.is_set():
            self.stream_wake.clear()
            try:
                self.refresh_streams()
            except (ValueError,TypeError,KeyError,OSError,sqlite3.Error) as error:
                self.stream_error = type(error).__name__+': Unified signal validation unavailable'
            self.stream_wake.wait(.05)

    def refresh_streams(self):
        started = time.perf_counter()
        if self.execution_readiness and time.monotonic()-self.last_execution_probe>=2 and self.execution_job is None:
            self.last_execution_probe = time.monotonic()
            self.execution_job = self.monitor_executor.submit(self.execution_readiness,self.active_account)
        if self.execution_job is not None and self.execution_job.done():
            try:
                self.execution_cache = self.execution_job.result()
            except Exception:
                self.execution_cache = {'status':'EXECUTION_BLOCKED','reasons':['EXECUTION_READINESS_UNAVAILABLE']}
            self.execution_job = None
        with self.live_lock:
            self.streams.update(self.adapters.signal_events, {}, self.config,
                                publications=self.adapters.published_signals(),
                                read_market=self._market_for_live_plans)
            self.adapters.acknowledge_publications()
            self.stream_error = ''
            for row in self.streams.rows.values():
                if row.get('execution_command_id'):
                    observed_command: dict[str,Any] = next((c for c in self.execution_cache.get('commands',[]) if c['id']==row['execution_command_id']),{})
                    if observed_command:
                        row.update(execution_status=observed_command['state'],execution_result=observed_command.get('result'))
                row['mapping_latency_ms'] = (time.perf_counter()-started)*1000
                marker = (row['status'],row.get('expires_at_ms'),row.get('action'),
                          (row.get('references') or {}).get('stop'),tuple((row.get('references') or {}).get('targets',[])),
                          (row.get('mt5_price_preview') or {}).get('quote_timestamp_ms'),
                          row.get('execution_command_id'),row.get('execution_status'))
                if self.stream_markers.get(row['id']) != marker:
                    self.store.signal(dict(row))
                    self.stream_markers[row['id']] = marker
            if len(self.stream_markers)>2000:
                self.stream_markers = {key:self.stream_markers[key] for key in self.streams.rows if key in self.stream_markers}
            for identity,job in list(self.execution_jobs.items()):
                if not job.done():
                    continue
                row = self.streams.rows.get(identity)
                try:
                    command = job.result()
                    if row:
                        row.update(execution_command_id=command['id'],execution_status=command['state'])
                except Exception as error:
                    if row:
                        row.update(execution_status='EXECUTION_BLOCKED',execution_error=getattr(error,'code',type(error).__name__))
                    if getattr(error,'code','') in ('SIGNAL_AUDIT_NOT_YET_DURABLE','FRESH_EXECUTION_VERIFICATION_REQUIRED',
                            'ACCOUNT_AUTHORIZATION_REQUIRED','AUTO_TRADING_OFF','GLOBAL_PAUSE','DEPARTMENT_C_AUTO_OFF'):
                        self.execution_attempted.discard(identity)
                        self.execution_retry_at[identity] = time.monotonic()+1
                del self.execution_jobs[identity]
            if self.signal_executor and not self.config.ab_pairing_enabled and self.execution_cache.get('department_c_auto_enabled') and self.execution_cache.get('status')=='EXECUTION_READY' and self.execution_cache.get('auto_enabled'):
                for row in self.streams.rows.values():
                    if row['status']!='LIVE_SIGNALS_AVAILABLE' or row['id'] in self.execution_attempted:
                        continue
                    if time.monotonic()<self.execution_retry_at.get(row['id'],0):
                        continue
                    self.execution_attempted.add(row['id'])
                    self.execution_jobs[row['id']] = self.execution_executor.submit(self.signal_executor,row['id'],automatic=True)
                    row['execution_status'] = 'VALIDATING'

    def _market_for_live_plans(self):
        account = self.active_account
        metadata = self.market_metadata(account) if self.market_metadata else {}
        with self.quote_lock:
            quote = dict(self.live_quote)
        if account != self.active_account or (quote and quote.get('account_id') != account):
            quote, metadata = {}, {}
        self.symbol_specification = metadata
        latest = self.latest
        analysis_quote = latest.get("mt5", {})
        if self.reader:
            synchronization = self._live_sync_for_quote(quote)
        else:
            same_feed = not analysis_quote or all(
                analysis_quote.get(key) == quote.get(key) for key in ("account_id", "session_id")
            )
            synchronization = ({**latest.get("synchronization", {}),
                                "observed_at_ms": latest.get("timestamp_ms")} if same_feed else {})
        timestamp = analysis_quote.get("timestamp_ms")
        age = int(time.time() * 1000) - timestamp if isinstance(timestamp, int) else None
        same_broker = quote and all(analysis_quote.get(key) == quote.get(key)
                                    for key in ("account_id", "session_id", "broker_symbol"))
        market = (latest.get("technical", {}).get("timeframes", {}).get("M1", {})
                  if same_broker and age is not None
                  and -self.config.max_clock_lead_ms <= age <= self.config.max_feed_age_ms else {})
        return quote, metadata, market, synchronization

    def _run_live_alignment(self):
        while not self.stopping.is_set():
            with self.quote_lock:
                quote = self.live_quote
            self._update_live_sync(quote)
            self.stopping.wait(.05)

    def _live_sync_for_quote(self, quote):
        sync = self.live_sync
        return sync if quote and all(sync.get(key) == quote.get(key)
                                     for key in ("account_id", "session_id", "broker_symbol")) else {}

    def _update_live_sync(self, quote):
        if not quote.get("quote_valid"):
            self.live_sync = {}
            return self.live_sync
        now = int(time.time() * 1000)
        settings = self.config
        reference = self.adapters.binance_reference()
        key = (quote["account_id"], quote["session_id"], quote["broker_symbol"],
               quote["timestamp_ms"], reference.get("session_id"), reference.get("connected"),
               reference.get("timestamp_ms"), reference.get("price"), id(settings), now // 250)
        if key != self.live_sync_key or not self.live_sync:
            if self.live_sync_key is None or key[:3] != self.live_sync_key[:3]:
                self.live_alignment = MarketBuffer()
            self.live_alignment.tick(quote)
            self.live_sync = {**self.live_alignment.synchronize(reference, settings, now),
                              "observed_at_ms": now, "account_id": quote["account_id"],
                              "session_id": quote["session_id"], "broker_symbol": quote["broker_symbol"]}
            self.live_sync_key = key
        return self.live_sync

    def _quote_is_fresh(self, quote, now):
        stamp = quote.get('timestamp_ms')
        return (quote.get('quote_valid') and isinstance(stamp, int) and
                -self.config.max_clock_lead_ms <= now - stamp
                <= self.config.max_feed_age_ms)

    def _record_quote_poll(self, tick, payload):
        sample = payload.get('quote_sample_at_ms')
        verified = payload.get('account_verified_at_ms')
        received = tick['received_at_ms']
        if (type(sample) is not int or type(verified) is not int or not tick.get('session_id')
                or not 0 < verified <= sample <= received
                or sample <= self.last_quote_poll.get('sample_at_ms', 0)
                or tick['timestamp_ms'] > sample + self.config.max_clock_lead_ms):
            return
        valid_until = min(verified + QUOTE_POLL_PROOF_AGE_MS, sample + QUOTE_POLL_PROOF_AGE_MS,
                          tick['timestamp_ms'] + WORKER_QUOTE_MAX_AGE_MS)
        if received < valid_until:
            self.last_quote_poll = {
                **{key: tick[key] for key in ('account_id', 'session_id', 'broker_symbol')},
                'sample_at_ms': sample, 'valid_until_ms': valid_until,
            }

    def quote_snapshot(self):
        # The connection panel can refresh during a slow pair or audit update.
        with self.quote_lock:
            quote = dict(self.live_quote)
            poll = self.last_quote_poll
            config = self.config
            account = self.active_account
        now = int(time.time() * 1000)
        if quote.get('account_id') != account:
            quote = {}
        stamp = quote.get('timestamp_ms')
        observed = (bool(poll and isinstance(stamp, int)) and all(
            poll.get(key) == quote.get(key) for key in ('account_id', 'session_id', 'broker_symbol')
        ))
        valid_until = min(poll['valid_until_ms'], stamp + WORKER_QUOTE_MAX_AGE_MS) if observed else None
        status = ('LIVE' if self._quote_is_fresh(quote, now) else
                  'WAITING_FOR_TICK' if quote.get('quote_valid') and valid_until and now < valid_until else
                  'STALE' if quote else 'CONNECTING')
        return {
            'snapshot_at_ms': now, 'quote': quote, 'quote_age_ms': now - stamp if stamp else None,
            'max_feed_age_ms': config.max_feed_age_ms, 'max_clock_lead_ms': config.max_clock_lead_ms,
            'mt5_feed': {'status': status, 'last_poll_at_ms': poll['sample_at_ms'] if observed else None,
                         'poll_valid_until_ms': valid_until},
        }

    def _signal_readiness_blocker(self, row, quote, fresh):
        if self.stream_error or self.store.observation_error:
            return 'SIGNAL_AUDIT_UNAVAILABLE'
        if not self.config.enabled or not self.config.ab_pairing_enabled:
            return 'DEPARTMENT_C_DISABLED'
        if not fresh:
            return 'FEED_STALE'
        if quote.get('unexpected_jump'):
            return 'ABNORMAL_MT5_PRICE_JUMP'
        if any(quote.get(key) != row.get(key) for key in ('account_id', 'session_id', 'broker_symbol')):
            return 'BROKER_SESSION_CHANGED'
        return ''

    def basket_feed_summary(self):
        # Account controls can refresh even when signal validation is busy.
        # The quote and pair rows are replaced atomically by their producers.
        now = int(time.time()*1000)
        quote = self.live_quote
        fresh = self._quote_is_fresh(quote, now)
        sync = self._live_sync_for_quote(quote)
        aligned = self.streams.synchronization_is_fresh(sync, self.config, now)
        rows = tuple(self.streams.rows.values())
        current = [r for r in rows if r['expires_at_ms'] > now
                   and self.config.enabled and self.config.ab_pairing_enabled]
        eligible = [r for r in current if r['status'] == 'LIVE_SIGNALS_AVAILABLE'
                    and not self._signal_readiness_blocker(r, quote, fresh)]
        latest = max((r for r in (*rows, *self.streams.history) if r.get('confirmed_at_ms')),
                     key=lambda r: r['confirmed_at_ms'], default=None)
        last_match = None
        if latest:
            blocker = latest.get('mt5_validation_reason') or next(iter(latest.get('reasons', ())), None)
            status = latest['status']
            if latest['expires_at_ms'] <= now:
                status = 'SIGNAL_EXPIRED'
            elif status == 'LIVE_SIGNALS_AVAILABLE':
                blocker = self._signal_readiness_blocker(latest, quote, fresh)
                if blocker:
                    status = 'A_B_CONFIRMED'
            last_match = {'action': latest['action'], 'confirmed_at_ms': latest['confirmed_at_ms'],
                          'status': status, 'blocker': blocker if blocker not in ('FINAL_SIGNAL_PUBLISHED', 'VALIDATED') else None}
        return {'status': 'SIGNAL_INPUT_UNAVAILABLE' if self.stream_error else
                'LIVE' if fresh else 'FEED_STALE' if quote else 'CONNECTING',
                'quote_age_ms': now-quote['timestamp_ms'] if quote else None,
                'reference_status': 'ALIGNED' if aligned else sync.get('reason') or 'WAITING_FOR_REFERENCE',
                'current_matches': len(current), 'eligible_signals': len(eligible), 'latest_match': last_match}

    def live_snapshot(self):
        with self.live_lock:
            value = self.streams.snapshot()
            latest = self.latest
        quote_view = self.quote_snapshot()
        quote, now = quote_view['quote'], quote_view['snapshot_at_ms']
        sync = {}
        if self.reader:
            sync = dict(self._live_sync_for_quote(quote))
        else:
            analysis_quote = latest.get('mt5', {})
            if quote and all(analysis_quote.get(key) == quote.get(key) for key in ('account_id', 'session_id')):
                sync = {**latest.get('synchronization', {}), 'observed_at_ms': latest.get('timestamp_ms')}
        if sync:
            sync['fresh'] = bool(self.streams.synchronization_is_fresh(sync, self.config, now))
        execution_view = copy.deepcopy(self.execution_cache)
        if execution_view.get('account_id') != quote.get('account_id'):
            execution_view = {'status':'EXECUTION_BLOCKED','reasons':['EXECUTION_ACCOUNT_REFRESH_REQUIRED']}
        if self.stream_error or self.store.observation_error:
            execution_view.update(status='EXECUTION_BLOCKED',reasons=[self.stream_error or self.store.observation_error])
        stale = not self._quote_is_fresh(quote, now)
        if stale or not self.config.enabled or quote.get('unexpected_jump'):
            execution_view.update(status='EXECUTION_BLOCKED',reasons=['FEED_STALE' if stale else
                'DEPARTMENT_C_DISABLED' if not self.config.enabled else 'ABNORMAL_MT5_PRICE_JUMP'])
        if stale or self.stream_error:
            for row in value['department_a'] + value['department_b']:
                row['mt5_preview'] = None
                if row.get('mt5_preview_status') not in ('SIGNAL_EXPIRED', 'SOURCE_INACTIVE'):
                    row['mt5_preview_status'] = 'SIGNAL_INPUT_UNAVAILABLE' if self.stream_error else (
                        'WAITING_FOR_FRESH_MT5_QUOTE' if quote else 'WAITING_FOR_MT5_CONNECTION'
                    )
        for bucket in ('signals', 'confirmed_signals', 'history', 'recent_validated'):
            for row in value[bucket]:
                row.pop('original',None)
                if not isinstance(row.get('expires_at_ms'),int) or now>=row['expires_at_ms']:
                    row.update(status='SIGNAL_EXPIRED',reasons=['SIGNAL_EXPIRED'])
                elif row['status'] == 'LIVE_SIGNALS_AVAILABLE':
                    reason = self._signal_readiness_blocker(row, quote, not stale)
                    if reason:
                        row.update(status='A_B_CONFIRMED', validation='CONFIRMED', reasons=[reason],
                                   mt5_status='NOT_VALIDATED' if reason == 'FEED_STALE' else 'EXECUTION_REJECTED')
                if row.get('execution_command_id'):
                    command: dict[str,Any] = next((c for c in execution_view.get('commands',[]) if c['id']==row['execution_command_id']),{})
                    row['execution_status'] = command.get('state',row.get('execution_status','PENDING'))
                    row['execution_result'] = command.get('result')
                elif row.get('execution_status') not in ('VALIDATING','EXECUTION_BLOCKED'):
                    pass
                else:
                    row['execution_status'] = execution_view.get('status','EXECUTION_BLOCKED')
                outcome = self.execution_cache.get('basket_signal_outcomes', {}).get(row['id'])
                if outcome:
                    row.update(outcome)
        value['signals'] = [row for row in value['signals'] if row['status']=='LIVE_SIGNALS_AVAILABLE']
        value['confirmed_signals'] = [row for row in value['confirmed_signals']
                                     if row['status'] != 'SIGNAL_EXPIRED'
                                     and self.config.enabled and self.config.ab_pairing_enabled]
        if not value['confirmed_signals'] and value['consensus']['status'].startswith('FINAL_'):
            value['consensus'] = {**value['consensus'], 'status': 'WAITING_FOR_A_B',
                                  'signal_id': None}
        value.update(**quote_view, price_synchronization=sync,
            status='SIGNAL_INPUT_UNAVAILABLE' if self.stream_error else 'FEED_STALE' if stale and quote else 'CONNECTING' if not quote else
                'LIVE_SIGNALS_AVAILABLE' if value['signals'] else 'PRICE_SYNCED',
            error=self.stream_error, analysis_status=self.status,analysis_error=self.error,execution=execution_view,
            score_gate_used=False,consensus_required=True,external_quote_required=False,
            symbol_specification={key:self.symbol_specification.get(key) for key in ('digits','point','trade_tick_size','trade_mode','trade_stops_level','trade_freeze_level')},
            audit={'pending':self.store.jobs.qsize() if self.async_persistence else 0,
                   'error':self.store.observation_error,'persisted_operations':getattr(self.store,'persisted',None)})
        return value

    def basket_candidate_ids(self):
        # A price-validated pair is published after its durable commit and before
        # source previews, history reads, or full dashboard copies are built.
        now = int(time.time() * 1000)
        return tuple(identity for identity, row in self.streams.rows.items()
                     if row['department'] == 'C' and row.get('pair_id')
                     and row['status'] == 'LIVE_SIGNALS_AVAILABLE'
                     and row.get('validation') == 'APPROVED' and row['expires_at_ms'] > now)

    def order_candidate(self, identity, *, spread_independent=False, refresh=True):
        if refresh:
            self.refresh_streams()
        # The streams replace the published row as a unit. Pricing fields are
        # immutable afterward. Only display and execution status fields are added.
        with self.quote_lock:
            row = self.streams.rows.get(identity)
            quote = self.live_quote
        if not row or row['status']!='LIVE_SIGNALS_AVAILABLE' or row.get('validation') != 'APPROVED':
            raise ValueError('SIGNAL_UNAVAILABLE_OR_EXPIRED')
        if not self.config.enabled or not self.config.ab_pairing_enabled:
            raise ValueError('DEPARTMENT_C_DISABLED')
        now = int(time.time()*1000)
        if now >= row['expires_at_ms'] or not self._quote_is_fresh(quote, now):
            raise ValueError('SIGNAL_EXPIRED_OR_FEED_STALE')
        if self.store.observation_error or self.stream_error:
            raise ValueError('SIGNAL_AUDIT_UNAVAILABLE')
        if any(quote.get(key) != row.get(key) for key in ('account_id', 'session_id', 'broker_symbol')):
            raise ValueError('SIGNAL_ACCOUNT_SESSION_CHANGED')
        if not spread_independent and (quote.get('spread') is None or quote['spread']>self.config.max_spread_price):
            raise ValueError('SPREAD_LIMIT')
        if quote.get('unexpected_jump'):
            raise ValueError('ABNORMAL_MT5_PRICE_JUMP')
        return copy.deepcopy(row) if refresh else row.copy()

    def _drain_market_events(self):
        started = time.perf_counter()
        processed = 0
        try:
            event, received = self.events.get(timeout=.05)
        except queue.Empty:
            return 0
        while not self.stopping.is_set():
            processed += 1
            try:
                with self.lock:
                    if event['account_id'] != self.active_account or not self._accept_market_event(event):
                        pass
                    elif event['kind'] == 'tick':
                        self._tick(event, received)
                    elif event['kind'] == 'bars' and self.buffer.identity:
                        self._import(event['payload'])
                    elif event['kind'] in ('state','symbol_mapping'):
                        self.last_catalog = 0.
                        self.last_binding_probe = 0.
                        if event['kind'] == 'symbol_mapping':
                            for account in self.catalog:
                                if account['id'] == self.active_account:
                                    account['mapping'] = event['payload'].get('mapping', {}).get('XAUUSD', {})
                        if event.get('department_c_read_only'):
                            self.read_only_status = event['payload']['status']
                            self.read_only_error = event['payload'].get('error','')
                            # Native capture health alone does not invalidate an
                            # authenticated worker quote for the same session.
                            with self.quote_lock:
                                quote = self.live_quote
                            if self.native_feed_selected and quote.get('transport') == 'MT5_WORKER':
                                age = received - quote['timestamp_ms']
                                if -self.config.max_clock_lead_ms <= age <= self.config.max_feed_age_ms:
                                    self.read_only_status, self.read_only_error = 'CONNECTED_READ_ONLY', ''
                            if self.read_only_status != 'CONNECTED_READ_ONLY':
                                self._invalidate_pending('UNAVAILABLE_READ_ONLY_MT5_CONNECTION')
                                self.controller.active_signal = None
                    elif event['kind'] == 'feed_overflow':
                        self.overflow_at_ms = received
                        self.buffer.pairs.clear()
                        self.buffer.last_pair_bucket = None
                        self._invalidate_pending('UNAVAILABLE_MT5_FEED_OVERFLOW')
            except (ValueError, TypeError, KeyError, OSError) as error:
                self.rejected += 1
                self.error = type(error).__name__+': Department C rejected an invalid observation'
            finally:
                self.events.task_done()
            try:
                event, received = self.events.get_nowait()
            except queue.Empty:
                break
        self.last_drain_count = processed
        self.last_drain_ms = (time.perf_counter()-started)*1000
        return processed


class TrainingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    backend: Literal["logistic_regression", "lightgbm"] = "logistic_regression"


def register_department_c(app, service, authenticated, operator):
    @app.get('/api/v1/department-c/signals/history')
    def signal_history(limit:int=100,offset:int=0,_=Depends(authenticated)):
        if not 1<=limit<=500 or offset<0:
            raise HTTPException(422,'Invalid signal history page')
        return JSONResponse(service.store.signal_history(limit,offset))
    @app.get('/api/v1/department-c/live')
    def live(_=Depends(authenticated)):
        return JSONResponse(service.live_snapshot())
    @app.get('/api/v1/department-c/quote')
    async def quote(_=Depends(authenticated)):
        return JSONResponse(service.quote_snapshot(), headers={'Cache-Control': 'no-store'})
    @app.get("/api/v1/department-c")
    def snapshot(_=Depends(authenticated)):
        return JSONResponse(service.snapshot())

    @app.get("/api/v1/department-c/history")
    def history(limit: int = 100, offset: int = 0, _=Depends(authenticated)):
        if not 1 <= limit <= 500 or offset < 0:
            raise HTTPException(422, "Invalid history page")
        return JSONResponse(service.store.history(limit, offset, summary=True))

    @app.get("/api/v1/department-c/trace/{identity}")
    def trace(identity: str, _=Depends(authenticated)):
        result = service.store.trace(identity)
        if result is None:
            raise HTTPException(404, "Department C decision trace not found")
        return JSONResponse(result)

    @app.post("/api/v1/department-c/settings")
    def settings(body: DepartmentCSettings, _=Depends(operator)):
        try:
            return service.configure(body)
        except ValueError as error:
            raise HTTPException(422, str(error)) from None

    @app.post("/api/v1/department-c/train", status_code=202)
    def train(body: TrainingRequest, _=Depends(operator)):
        try:
            return service.train(body.backend)
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
