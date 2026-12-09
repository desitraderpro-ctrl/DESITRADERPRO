"""One isolated Python process and portable MT5 terminal per account.

The native agent collects ticks. Authorized execution uses the official MT5
adapter in this process, with an account-specific durable submission barrier.
"""

import json
import logging
import multiprocessing as mp
import os
import queue
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .db import Database, DatabaseWriteBusy, utc_now
from .department_c.mt5_reader import current_quote
from .event_transport import EventSender, event_channel
from .execution_store import ExecutionBlocked
from .models import Bar
from .mt5_connector import ConnectorFailure, MT5Connector, symbol_mapping
from .mt5_execution import MT5ExecutionAdapter
from .security import Vault

LOG = logging.getLogger(__name__)


def monitor_execution(adapter, emit, operation=None):
    """A journal problem blocks execution, not the independent market-data pump."""
    try:
        return (operation or adapter.verify)()
    except ExecutionBlocked as error:
        emit("execution", {"state": "BLOCKED", "reason": error.code, "broker_confirmed": False})
    except (DatabaseWriteBusy, sqlite3.OperationalError) as error:
        if not isinstance(error, DatabaseWriteBusy) and getattr(error, "sqlite_errorcode", 0) & 0xff not in (
            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
        ):
            raise
        adapter.execution_journal_unavailable = True
        emit("execution", {"state": "BLOCKED", "reason": "EXECUTION_JOURNAL_BUSY", "broker_confirmed": False})
    return {"operational": False}


def check_execution_permissions(adapter, emit, requested):
    if requested is not None:
        requested.clear()
    return monitor_execution(adapter, emit, lambda: adapter.verify(force=True))


def _plain(value):
    if hasattr(value, "_asdict"):
        return {k: _plain(v) for k, v in value._asdict().items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    if isinstance(value, float):
        return str(value)
    return value


class WorkerFailure(Exception):
    def __init__(self, code, *, retcode=None, retryable=False):
        super().__init__(code)
        self.code, self.retcode, self.retryable = code, retcode, retryable


def broker_password(data_dir, ref):
    try:
        return Vault(Path(data_dir) / "vault").get(ref)
    except FileNotFoundError:
        raise WorkerFailure("BROKER_CREDENTIALS_MISSING") from None


def _last_error(mt5):
    try:
        return int(mt5.last_error()[0])
    except (TypeError, ValueError, IndexError):
        return None


def default_symbols(specs, limit=8):
    """Select broker-provided names only, preserving the broker's exact suffixes."""
    available = [s for s in specs if s.get("name") and s.get("trade_mode", 1) != 0]
    chosen = []
    mapping = symbol_mapping(available)
    for base in ("EURUSD", "GBPUSD", "XAUUSD", "BTCUSD"):
        if mapping[base]["symbol"]:
            chosen.append(mapping[base]["symbol"])
    matches = [s["name"] for s in available if s["name"].upper().startswith("USDJPY")]
    if matches:
        chosen.append(min(matches, key=lambda name: (len(name), name)))
    visible = [s["name"] for s in available if s.get("visible")]
    for name in visible or [s["name"] for s in available]:
        if name not in chosen:
            chosen.append(name)
        if len(chosen) >= limit:
            break
    return chosen[:limit]


def _launch_terminal(terminal, config_path=None):
    """Explicit portable startup prevents MT5 from selecting another data directory."""
    import subprocess

    startup = None
    if hasattr(subprocess, "STARTUPINFO"):
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
    args = [str(terminal), "/portable"]
    if config_path:
        args.append(f"/config:{config_path}")
    return subprocess.Popen(
        args,
        cwd=str(terminal.parent),
        startupinfo=startup,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _terminal_running(terminal):
    import psutil

    target = str(terminal.resolve()).casefold()
    for process in psutil.process_iter(["exe"]):
        try:
            executable = process.info.get("exe")
            if executable and str(Path(executable).resolve()).casefold() == target:
                return True
        except (psutil.Error, OSError):
            continue
    return False


def _stop_owned_terminal(process, *, preserve=False):
    # Never stop a terminal which was running before this worker connected.
    if preserve:
        return  # A Department C market-data reader still uses this terminal.
    if process is not None and process.poll() is None:
        import subprocess

        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def _stop_startup_terminal(terminal, owned):
    """Called only when this managed terminal was absent at worker startup.

    MT5's launcher can exit and its API can replace it with another process.
    An expired Popen handle must not skip the required collector restart.
    """
    import psutil

    _stop_owned_terminal(owned)
    expected = str(Path(terminal).resolve()).casefold()
    processes = []
    for process in psutil.process_iter(['exe']):
        try:
            executable = process.info.get('exe')
            if executable and str(Path(executable).resolve()).casefold() == expected:
                processes.append(process)
                process.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    _, alive = psutil.wait_procs(processes, timeout=5)
    if alive or _terminal_running(terminal):
        raise WorkerFailure('MANAGED_COLLECTOR_RESTART_FAILED', retryable=True)


def _verify_identity(mt5, config, isolated):
    account = mt5.account_info()
    if account is None:
        raise WorkerFailure("BROKER_DISCONNECTED", retcode=_last_error(mt5), retryable=True)
    if account.login != config["login"] or account.server != config["server"]:
        raise WorkerFailure("ACCOUNT_IDENTITY_MISMATCH")
    modes = {mt5.ACCOUNT_TRADE_MODE_DEMO: "DEMO", getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", 2): "LIVE"}
    mode = modes.get(account.trade_mode)
    if mode is None or mode != config["mode"]:
        raise WorkerFailure("ACCOUNT_MODE_MISMATCH")
    info = mt5.terminal_info()
    if info is None:
        raise WorkerFailure("BROKER_DISCONNECTED", retcode=_last_error(mt5), retryable=True)
    if Path(info.data_path).resolve() != isolated.resolve():
        raise WorkerFailure("TERMINAL_ISOLATION_NOT_VERIFIED")
    if not getattr(info, "connected", True):
        raise WorkerFailure("BROKER_DISCONNECTED", retcode=_last_error(mt5), retryable=True)
    return account, mode


def native_fallback_symbols(bridge, selected, *, depth=False):
    """A heartbeat alone never suppresses a working diagnostic data source."""
    health = bridge.health() if bridge is not None else {}
    if health.get("status") != "CONNECTED":
        return list(selected)
    evidence = health.get("symbols", {})
    if depth:
        return [symbol for symbol in selected if not evidence.get(symbol, {}).get("dom_data_received")]
    # Begin polling before Department C reaches its three-second freshness limit.
    return [symbol for symbol in selected
            if not evidence.get(symbol, {}).get("tick_stream_active")
            or (evidence[symbol].get("tick_age_ms") or 0) > 1500]


def publish_department_c_quote(connector, account_id, symbol, previous, emit, *, now, account_verified_at_ms):
    """Deliver the current quote without waiting for the historical tick cursor."""
    previous_quote, published_at = previous
    ticks, key = current_quote(connector, symbol, account_id, "worker", previous_quote,
                               account_verified_at_ms=account_verified_at_ms,
                               repeat=published_at is not None and now-published_at >= 1)
    for tick in ticks:
        emit("department_c_quote", tick)
    return key, now if ticks else published_at


def dispatch_execution_command(adapter, command, emit):
    """A denied execution action must not tear down an otherwise valid data feed."""
    if adapter is None:
        return
    try:
        if command['kind'] == 'verify_execution':
            adapter.verify(force=True)
        elif command['kind'] == 'reconcile_execution':
            adapter.recover()
        elif command['kind'] == 'basket_preflight':
            adapter.baskets.preflight()
        elif command['kind'] == 'live_basket':
            basket = adapter.baskets.manager.get(adapter.aid, command["basket_id"])
            if basket["strategy"] in ("DEPARTMENT_C", "DEPARTMENT_AB") and basket["state"] == "ENTRY_PENDING":
                adapter.baskets.live.manage(basket, adapter.baskets)
        elif command['kind'] == 'execute':
            adapter.execute(command['command_id'])
        elif command['kind'] == 'demo_acceptance':
            adapter.demo_acceptance(command['command_id'])
    except ValueError as exc:
        emit('execution', {'state': 'REJECTED', 'reason': getattr(exc, 'code', 'EXECUTION_COMMAND_REJECTED'),
                           'command_id': command.get('command_id'), 'broker_confirmed': False})
    except sqlite3.OperationalError as exc:
        code = getattr(exc, 'sqlite_errorcode', 0)
        if code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise
        adapter.execution_journal_unavailable = True
        emit('execution', {'state': 'BLOCKED', 'reason': 'EXECUTION_JOURNAL_BUSY',
                           'command_id': command.get('command_id'), 'broker_confirmed': False})


class BrokerDealHistory:
    """Reconcile recent deals promptly and backfill older history in bounded calls."""

    def __init__(self):
        self.anchor = datetime.now(timezone.utc)
        self.offset_days = 7
        self.next_recent = self.next_backfill = 0.0

    def refresh(self, mt5, emit, now):
        if now >= self.next_recent:
            until = datetime.now(timezone.utc)
            since = until - timedelta(days=7)
            self.next_recent = now + 30
            bucket = "recent"
        elif self.offset_days < 90 and now >= self.next_backfill:
            until = self.anchor - timedelta(days=self.offset_days)
            since = self.anchor - timedelta(days=min(self.offset_days + 7, 90))
            self.next_backfill = now + 15
            bucket = str(self.offset_days)
        else:
            return
        deals = mt5.history_deals_get(since, until)
        if deals is not None:
            emit("deals", {"deals": _plain(deals), "bucket": bucket,
                           "since_ms": int(since.timestamp() * 1000), "until_ms": int(until.timestamp() * 1000)})
            if bucket != "recent":
                self.offset_days += 7


def pump_native_events(bridge, bridge_stop, stop, emit, profit_wake=None):
    last_health = 0.0
    while not bridge_stop.is_set() and not stop.is_set():
        try:
            events = [bridge.protocol.events.get(timeout=0.2)]
            for _ in range(63):
                try:
                    events.append(bridge.protocol.events.get_nowait())
                except queue.Empty:
                    break
            observations = []
            for event in events:
                if event["kind"] in ("tick", "market_tick", "book", "native_state"):
                    observations.append(event)
                    if profit_wake is not None and event["kind"] in ("tick", "market_tick"):
                        profit_wake.set()
                elif event["kind"] in ("transaction", "result"):
                    # Reconciliation still uses the existing adapter and broker history.
                    if profit_wake is not None:
                        profit_wake.set()
                    emit("trade_transaction", {"native_kind": event["kind"], **event["payload"]})
                elif event["kind"] in ("registered", "disconnected"):
                    last_health = 0.0
            if observations:
                emit("native_data_batch", {"events": observations})
        except queue.Empty:
            pass
        if time.monotonic() - last_health >= 2:
            emit("bridge", {**bridge.health(), "port": bridge.port})
            last_health = time.monotonic()


def prepare_current_native(config, detected, selected, stop, emit, profit_wake=None):
    """Prepare a collector for manual attachment without changing a user's terminal."""
    import secrets

    from .bridge import NativeProtocol, SandboxBridge, provision_native_agent

    if not detected.get("data_path"):
        emit("bridge", {"status": "SETUP_REQUIRED", "last_error": "TERMINAL_DATA_PATH_UNAVAILABLE"})
        return None
    root = Path(detected["data_path"])
    session = config.get("worker_session_id") or str(uuid4())
    protocol = NativeProtocol(config["id"], session, config["login"], config["server"], secrets.token_urlsafe(48), selected)
    bridge = SandboxBridge(protocol, root / "MQL5" / "Files" / "DESITRADERPROEA" / session)
    try:
        provisioned = provision_native_agent(root, config["id"], session, config["login"], config["server"],
                                             protocol.token, 0, selected, transport="FILES")
    except (OSError, ValueError):
        bridge.close()
        emit("bridge", {"status": "SETUP_REQUIRED", "last_error": "NATIVE_AGENT_NOT_INSTALLED"})
        return None
    bridge.start()
    bridge_stop = threading.Event()
    pump = threading.Thread(target=pump_native_events, args=(bridge, bridge_stop, stop, emit, profit_wake), daemon=True)
    pump.start()
    emit("native_setup", {**provisioned, "status": "ATTACH_EA_REQUIRED",
                          "detail": "Attach DESITRADERPROEA to the specified chart and load the prepared collector.set preset. Trading permission is not required for data."})
    return bridge, bridge_stop, pump, provisioned


def current_terminal_worker(config, mt5, commands, stop, emit, data_dir=None, verification_requested=None):
    """Attach to one fixed terminal binding; execution keeps its independent gates."""
    connector = MT5Connector(mt5)
    connector.clock.native(config.get("broker_utc_offset_seconds"))
    connector.market_batch_emit = emit
    delay = 1
    while not stop.is_set():
        native = None
        adapter = None
        try:
            if not _terminal_running(Path(config["terminal_path"])):
                raise ConnectorFailure("TERMINAL_NOT_RUNNING", retryable=True)
            emit("state", {"status": "AUTHENTICATING"})
            detected = connector.attach(config["terminal_path"], config["login"], config["server"])
            account_verified_at_ms = int(time.time()*1000)
            if detected["mode"] != config["mode"]:
                raise ConnectorFailure("ACCOUNT_MODE_MISMATCH")
            if data_dir is not None:
                # Never silently adopt another data directory after reconnect.
                if (not config.get("data_path") or not detected.get("data_path")
                        or not detected.get("terminal_path")
                        or Path(config["data_path"]).resolve() != Path(detected["data_path"]).resolve()
                        or Path(config["terminal_path"]).resolve() != Path(detected["terminal_path"]).resolve()):
                    raise ConnectorFailure("TERMINAL_BINDING_MISMATCH")
                execution_db = Database(Path(data_dir) / "desitraderpro.sqlite3")
                adapter = MT5ExecutionAdapter(mt5, config, execution_db, connector.clock, config["data_path"], emit)
                monitor_execution(adapter, emit, lambda: adapter.store.disarm(config["id"], "WORKER_RECONNECT_DISARM", revoke=True))
                check_execution_permissions(adapter, emit, verification_requested)
            specs = [_plain(s) for s in connector.catalog()]
            mappings = symbol_mapping(specs)
            gold_symbol = mappings["XAUUSD"]["symbol"]
            names = {s["name"] for s in specs}
            selected = [s for s in json.loads(config["symbols"]) if s in names]
            if not selected:
                selected = default_symbols(specs, limit=4)
            for mapping in mappings.values():
                if mapping["symbol"] and mapping["symbol"] not in selected and len(selected) < 30:
                    selected.append(mapping["symbol"])
            for symbol in selected:
                if not mt5.symbol_select(symbol, True):
                    raise ConnectorFailure("SYMBOL_SUBSCRIPTION_FAILED", connector.last_error())
            emit("symbols", {"specs": specs})
            emit("symbol_mapping", {"mapping": mappings})
            emit("subscription", {"symbols": selected})
            profit_wake = threading.Event()
            native = prepare_current_native(config, detected, selected, stop, emit, profit_wake)
            emit("state", {"status": "CONNECTED_READ_ONLY", "identity_verified": True,
                           "actual_mode": detected["mode"], "connection_mode": "CURRENT_TERMINAL"})
            delay = 1
            last_snapshot, last_bars, last_health = 0.0, 0.0, 0.0
            last_gold_quote, gold_quote_sample = 0.0, (None, None)
            jobs: list[tuple[str, str, int]] = []
            initial_m1_history = set()
            clock_warning = False
            last_reconcile, last_preflight, last_profit_tick = 0.0, 0.0, 0.0
            deal_history = BrokerDealHistory()
            while not stop.is_set():
                now = time.monotonic()
                if gold_symbol in selected and now - last_gold_quote >= 0.25:
                    last_gold_quote = now
                    gold_quote_sample = publish_department_c_quote(
                        connector, config["id"], gold_symbol, gold_quote_sample, emit,
                        now=now, account_verified_at_ms=account_verified_at_ms)
                if adapter is not None:
                    if verification_requested is not None and verification_requested.is_set():
                        check_execution_permissions(adapter, emit, verification_requested)
                    if profit_wake.is_set() or now - last_profit_tick >= 0.25:
                        profit_wake.clear()
                        monitor_execution(adapter, emit, adapter.baskets.on_profit_tick)
                        last_profit_tick = now
                    monitor_execution(adapter, emit, lambda: adapter.baskets.tick(paced_only=True))
                if now-last_snapshot >= 1:
                    connector.account(config["login"], config["server"])
                    account_verified_at_ms = int(time.time()*1000)
                    if adapter is not None:
                        verification = monitor_execution(adapter, emit)
                        if now-last_preflight >= 5:
                            monitor_execution(adapter, emit, adapter.baskets.preflight)
                            last_preflight = now
                        if verification['operational'] and now-last_reconcile >= 5:
                            monitor_execution(adapter, emit, lambda: adapter.recover(if_needed=True))
                            last_reconcile = now
                        if verification['operational'] and adapter.baskets.manager.list_active(config['id']):
                            monitor_execution(adapter, emit, adapter.reconcile)
                            monitor_execution(adapter, emit, adapter.baskets.tick)
                    positions, orders = mt5.positions_get(), mt5.orders_get()
                    if positions is None or orders is None:
                        raise ConnectorFailure("BROKER_DISCONNECTED", connector.last_error(), True)
                    emit("snapshot", {"account": _plain(mt5.account_info()), "source": "MT5_BROKER",
                                      "as_of": utc_now(), "positions": _plain(positions),
                                      "orders": _plain(orders), "reconciled": True})
                    last_snapshot = now
                bridge = native[0] if native else None
                native_offset = bridge.health().get("broker_utc_offset_seconds") if bridge else None
                for tick in connector.ticks(native_fallback_symbols(bridge, selected), config["id"], "worker", native_offset):
                    emit("tick", tick)
                for book in connector.books(native_fallback_symbols(bridge, selected, depth=True)):
                    emit("book", book)
                if connector.clock.offset is None and not clock_warning:
                    emit("data_warning", {"code": "UTC_CLOCK_CALIBRATION_PENDING",
                                          "detail": "Waiting for advancing broker ticks before publishing UTC data."})
                    clock_warning = True
                if not jobs and now-last_bars >= 5 and connector.clock.offset is not None:
                    jobs = [(s, tf, 4320 if tf == 'M1' and s not in initial_m1_history else 300)
                            for s in selected for tf in ("M1", "M5", "M15", "M30", "H1", "H4", "D1")]
                    last_bars = now
                if jobs:
                    symbol, tf, count = jobs.pop(0)
                    history = connector.candles(symbol, tf, count)
                    if history:
                        if tf == 'M1':
                            initial_m1_history.add(symbol)
                        emit("bars", history)
                        if adapter is not None and not stop.is_set():
                            monitor_execution(adapter, emit, lambda: adapter.strategy(history, Bar))
                deal_history.refresh(mt5, emit, now)
                if now-last_health >= 1:
                    emit("market_data", connector.health())
                    last_health = now
                try:
                    command = commands.get_nowait()
                    if command["kind"] == "symbols":
                        proposed = list(dict.fromkeys(command["symbols"]))
                        if proposed and len(proposed) <= 30 and all(s in names and mt5.symbol_select(s, True) for s in proposed):
                            selected = proposed
                            if bridge:
                                bridge.subscribe(selected)
                            config["symbols"] = json.dumps(selected)
                            emit("subscription", {"symbols": selected})
                            jobs, last_bars = [], 0.0
                    elif command["kind"] == "history" and command["symbol"] in selected:
                        jobs.insert(0, (command["symbol"], command["timeframe"], command.get("count", 300)))
                    elif command['kind'] == 'tick_history' and command['symbol'] in selected:
                        connector.start_tick_history(command, emit)
                    elif adapter is not None:
                        dispatch_execution_command(adapter, command, emit)
                except queue.Empty:
                    pass
                profit_wake.wait(0.05) if adapter is not None else stop.wait(0.2)
            return
        except ConnectorFailure as exc:
            emit("error", {"code": exc.code, "retcode": exc.retcode,
                           "retryable": exc.retryable, "retrying": exc.retryable,
                           "reconnect_delay_seconds": delay})
            if not exc.retryable:
                return
        except (OSError, RuntimeError) as exc:
            emit("error", {"code": "MT5_VENDOR_CONNECTION_FAILED", "error_type": type(exc).__name__,
                           "retryable": True, "retrying": True, "reconnect_delay_seconds": delay})
        finally:
            if adapter is not None:
                monitor_execution(adapter, emit, lambda: adapter.store.disarm(config['id'], 'WORKER_DISCONNECTED', revoke=True))
            if native:
                bridge, bridge_stop, pump, provisioned = native
                bridge_stop.set()
                pump.join(timeout=2)
                bridge.close(detach=True)
                for key in ("preset_path", "config_path"):
                    Path(provisioned[key]).unlink(missing_ok=True)
            connector.close()  # IPC detach only; leave the user's terminal running.
        emit("state", {"status": "RECONNECTING", "reconnect_delay_seconds": delay})
        if stop.wait(delay):
            return
        delay = min(delay*2, 30)
        connector = MT5Connector(mt5)
        connector.market_batch_emit = emit
        connector.clock.native(config.get("broker_utc_offset_seconds"))


def account_worker(config, data_dir, output, commands, stop, overflow=None, market_output=None,
                   verification_requested=None, current_quote_output=None):
    if mp.parent_process() is not None:
        # MT5 imports NumPy for tick arrays. These workers do no parallel linear algebra.
        # Set the default before import, within each worker's own environment.
        os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    mt5: Any = None
    account_id, session_id = config["id"], str(uuid4())
    sequence = 0
    shutdown_done = False
    execution_adapter = None
    emit_lock = threading.Lock()

    def emit(kind, payload):
        nonlocal sequence
        with emit_lock:
            if kind == "tick":
                # Native and polling sequence spaces must never collide during fallback.
                sequence += 1
                payload = {**payload, "session_id": session_id, "sequence": sequence}
            elif kind == "department_c_quote":
                payload = {**payload, "session_id": session_id}
            elif kind == "native_data_batch":
                observations = []
                for event in payload['events']:
                    if event['kind'] == 'tick':
                        sequence += 1
                        event = {**event, 'payload': {**event['payload'], 'session_id': session_id, 'sequence': sequence}}
                    observations.append(event)
                payload = {'events': observations}
            if kind == 'department_c_quote' and current_quote_output is not None:
                destination = current_quote_output
            else:
                destination = market_output if market_output is not None and kind in (
                    'tick', 'native_data_batch', 'bridge', 'market_data', 'department_c_quote',
                    'market_tick', 'market_tick_batch') else output
            try:
                destination.put_nowait(
                    {
                        "account_id": account_id,
                        "session_id": session_id,
                        "kind": kind,
                        "payload": payload,
                    },
                )
            except queue.Full:
                if destination is current_quote_output:
                    return  # Current quotes are observations. The next genuine quote can refresh the display.
                if overflow is not None:
                    with overflow.get_lock():
                        overflow.value += 1
                stop.set()
        if not stop.is_set() and kind == "bars" and execution_adapter is not None:
            monitor_execution(execution_adapter, emit, lambda: execution_adapter.strategy(payload, Bar))

    emit("state", {"status": "STARTING_TERMINAL"})
    try:
        try:
            import MetaTrader5 as mt5_module

            mt5 = mt5_module
        except (ImportError, OSError):
            emit("error", {"code": "DEPENDENCY_UNAVAILABLE"})
            return
        if config.get("connection_mode") == "CURRENT_TERMINAL":
            current_terminal_worker(
                {**config, "worker_session_id": session_id}, mt5, commands, stop, emit, data_dir,
                verification_requested,
            )
            shutdown_done = True
            return
        connector = MT5Connector(mt5)
        connector.clock.native(config.get("broker_utc_offset_seconds"))
        profit_wake = threading.Event()
        source = Path(config["terminal_path"])
        if source.name.lower() != "terminal64.exe" or not source.is_file():
            # Keep the diagnostic probe contract and expose a useful safe reason.
            emit("error", {"code": "WORKER_FAILED", "reason": "TERMINAL_NOT_FOUND"})
            return
        isolated = Path(data_dir) / "terminals" / account_id
        isolated.mkdir(parents=True, exist_ok=True)
        # Broker-distributed connection metadata is needed by a fresh portable terminal.
        # Copy only installation server/brand resources, never account or user settings.
        (isolated / "config").mkdir(exist_ok=True)
        for name in ("servers.dat", "terminal.lic"):
            resource = source.parent / "Config" / name
            target = isolated / "config" / name
            if resource.is_file() and not _terminal_running(isolated / "terminal64.exe"):
                shutil.copy2(resource, target)
        terminal = isolated / "terminal64.exe"
        if not terminal.exists() or terminal.stat().st_size != source.stat().st_size:
            if _terminal_running(terminal):
                raise WorkerFailure("TERMINAL_UPDATE_REQUIRES_RESTART")
            shutil.copy2(source, terminal)

        reported_failures = set()
        for attempt in range(3):
            shutdown_done = False
            owned = None
            provisioned = None
            bridge = None
            bridge_stop = threading.Event()
            pump = None
            try:
                if attempt:
                    session_id, sequence = str(uuid4()), 0
                    emit("state", {"status": "RECONNECTING", "attempt": attempt + 1})
                    if stop.wait((2, 5)[attempt - 1]):
                        return
                already_running = _terminal_running(terminal)
                if not already_running:
                    owned = _launch_terminal(terminal)
                    if stop.wait(1):
                        return
                emit("state", {"status": "AUTHENTICATING", "terminal_path": str(terminal)})
                password = broker_password(data_dir, config["credential_ref"])
                try:
                    ok = mt5.initialize(
                        path=str(terminal),
                        login=config["login"],
                        password=password,
                        server=config["server"],
                        timeout=45000,
                        portable=True,
                    )
                finally:
                    del password
                if not ok:
                    code = _last_error(mt5)
                    failure = {
                        -6: "MT5_AUTHENTICATION_FAILED",
                        -5: "MT5_VERSION_UNSUPPORTED",
                        -10001: "MT5_IPC_SEND_FAILED",
                        -10002: "MT5_IPC_RECEIVE_FAILED",
                        -10003: "MT5_IPC_INITIALIZATION_FAILED",
                        -10004: "MT5_IPC_CONNECTION_FAILED",
                        -10005: "MT5_IPC_TIMEOUT",
                    }.get(code, "MT5_INITIALIZATION_FAILED")
                    # The supervisor retries startup IPC failures with backoff.
                    # Each failed startup owns exactly one terminal/IPC cleanup.
                    raise WorkerFailure(failure, retcode=code)
                account, actual_mode = _verify_identity(mt5, config, isolated)
                account_verified_at_ms = int(time.time()*1000)
                all_symbols = mt5.symbols_get()
                if not all_symbols:
                    raise WorkerFailure(
                        "SYMBOL_DISCOVERY_FAILED", retcode=_last_error(mt5), retryable=True
                    )
                specs = [_plain(symbol) for symbol in all_symbols]
                mappings = symbol_mapping(specs)
                gold_symbol = mappings["XAUUSD"]["symbol"]
                emit("symbol_mapping", {"mapping": mappings})
                names = {symbol.name for symbol in all_symbols}
                # Publish the catalog even when an old saved subscription no longer exists.
                emit("symbols", {"specs": specs})
                requested = json.loads(config["symbols"])
                selected = [symbol for symbol in requested if symbol in names]
                for mapping in mappings.values():
                    if mapping["symbol"] and mapping["symbol"] not in selected and len(selected) < 30:
                        selected.append(mapping["symbol"])
                unavailable = [symbol for symbol in requested if symbol not in names]
                if unavailable:
                    emit(
                        "data_warning",
                        {"code": "REQUESTED_SYMBOL_UNAVAILABLE", "symbols": unavailable},
                    )
                if not selected:
                    selected = default_symbols(specs)
                if selected != requested:
                    config["symbols"] = json.dumps(selected)
                    emit("subscription", {"symbols": selected})
                for symbol in selected:
                    if not mt5.symbol_select(symbol, True):
                        raise WorkerFailure("SYMBOL_SUBSCRIPTION_FAILED", retcode=_last_error(mt5))

                if selected:
                    import secrets

                    from .bridge import NativeProtocol, SandboxBridge, provision_native_agent

                    protocol = NativeProtocol(
                        account_id,
                        session_id,
                        config["login"],
                        config["server"],
                        secrets.token_urlsafe(48),
                        selected,
                    )
                    bridge = SandboxBridge(
                        protocol, isolated / "MQL5" / "Files" / "DESITRADERPROEA" / session_id
                    )
                    bridge.start()
                    try:
                        provisioned = provision_native_agent(
                            isolated,
                            account_id,
                            session_id,
                            config["login"],
                            config["server"],
                            protocol.token,
                            bridge.port,
                            selected,
                            transport="FILES",
                        )
                    except (OSError, ValueError) as exc:
                        emit(
                            "bridge",
                            {
                                "status": "SETUP_REQUIRED",
                                "last_error": "NATIVE_AGENT_NOT_INSTALLED",
                                "error_type": type(exc).__name__,
                            },
                        )
                        bridge.close()
                        bridge = None
                    if bridge is not None:
                        assert provisioned is not None

                        pump = threading.Thread(target=pump_native_events, args=(bridge, bridge_stop, stop, emit, profit_wake), daemon=True)
                        pump.start()

                        if not already_running:
                            mt5.shutdown()
                            _stop_startup_terminal(terminal, owned)
                            assert provisioned is not None
                            owned = _launch_terminal(terminal, provisioned["config_path"])
                            if stop.wait(1):
                                return
                            password = broker_password(data_dir, config["credential_ref"])
                            try:
                                ok = mt5.initialize(
                                    path=str(terminal),
                                    login=config["login"],
                                    password=password,
                                    server=config["server"],
                                    timeout=45000,
                                    portable=True,
                                )
                            finally:
                                del password
                            if not ok:
                                raise WorkerFailure(
                                    "MT5_NATIVE_STARTUP_FAILED",
                                    retcode=_last_error(mt5),
                                    retryable=True,
                                )
                            account, actual_mode = _verify_identity(mt5, config, isolated)
                            account_verified_at_ms = int(time.time()*1000)
                        elif already_running:
                            emit("native_setup", {**provisioned, "status": "ATTACH_EA_REQUIRED",
                                 "detail": "The terminal was already open. Restart this application-managed terminal or attach the supplied collector preset."})
                            emit(
                                "data_warning",
                                {
                                    "code": "NATIVE_RESTART_REQUIRED",
                                    "detail": "Reconnect after closing the account's existing terminal.",
                                },
                            )

                execution_db = Database(Path(data_dir) / "desitraderpro.sqlite3")
                if any(a["id"] == account_id for a in execution_db.accounts()):
                    execution_adapter = MT5ExecutionAdapter(mt5, config, execution_db, connector.clock, isolated, emit)
                    monitor_execution(execution_adapter, emit, lambda: execution_adapter.store.disarm(account_id, "WORKER_RECONNECT_DISARM", revoke=True))
                    check_execution_permissions(execution_adapter, emit, verification_requested)
                emit(
                    "state",
                    {
                        "status": "CONNECTED_READ_ONLY" if actual_mode == "DEMO" else "LIVE_LOCKED",
                        "actual_mode": actual_mode,
                        "isolated_data_directory": str(isolated),
                        "identity_verified": True,
                    },
                )
                connector.market_batch_emit = emit
                last_snapshot, last_quotes = 0.0, 0.0
                last_gold_quote, gold_quote_sample = 0.0, (None, None)
                deal_history = BrokerDealHistory()
                last_bars = 0.0
                history_jobs: list[tuple[str, str]] = []
                initial_m1_history = set()
                bar_warnings = set()
                chart_jobs: list[tuple[str, str, int]] = []
                last_connector_health = 0.0
                last_execution_reconcile = 0.0
                last_basket_preflight = 0.0
                last_profit_tick = 0.0
                while not stop.is_set():
                    now = time.monotonic()
                    if (gold_symbol in selected and config.get("official_connector", True)
                            and now - last_gold_quote >= 0.25):
                        last_gold_quote = now
                        gold_quote_sample = publish_department_c_quote(
                            connector, account_id, gold_symbol, gold_quote_sample, emit,
                            now=now, account_verified_at_ms=account_verified_at_ms)
                    if execution_adapter is not None:
                        if verification_requested is not None and verification_requested.is_set():
                            check_execution_permissions(execution_adapter, emit, verification_requested)
                        if profit_wake.is_set() or now - last_profit_tick >= 0.25:
                            profit_wake.clear()
                            monitor_execution(execution_adapter, emit, execution_adapter.baskets.on_profit_tick)
                            last_profit_tick = now
                        monitor_execution(execution_adapter, emit, lambda: execution_adapter.baskets.tick(paced_only=True))
                    if now - last_snapshot >= 1:
                        if execution_adapter is not None:
                            verification = monitor_execution(execution_adapter, emit)
                            if now - last_basket_preflight >= 5:
                                monitor_execution(execution_adapter, emit, execution_adapter.baskets.preflight)
                                last_basket_preflight = now
                            if verification["operational"] and execution_adapter.baskets.manager.list_active(account_id):
                                monitor_execution(execution_adapter, emit, execution_adapter.reconcile)
                                monitor_execution(execution_adapter, emit, execution_adapter.baskets.tick)
                            if verification["operational"] and now-last_execution_reconcile >= 5:
                                monitor_execution(execution_adapter, emit, lambda: execution_adapter.recover(if_needed=True))
                                last_execution_reconcile = now
                        account, _ = _verify_identity(mt5, config, isolated)
                        account_verified_at_ms = int(time.time()*1000)
                        positions, orders = mt5.positions_get(), mt5.orders_get()
                        if positions is None or orders is None:
                            raise WorkerFailure(
                                "RECONCILIATION_FAILED", retcode=_last_error(mt5), retryable=True
                            )
                        emit(
                            "snapshot",
                            {
                                "account": _plain(account),
                                "source": "MT5_BROKER",
                                "as_of": utc_now(),
                                "positions": _plain(positions),
                                "orders": _plain(orders),
                                "reconciled": True,
                            },
                        )
                        last_snapshot = now
                    fallback_symbols = native_fallback_symbols(bridge, selected)
                    for book in connector.books(native_fallback_symbols(bridge, selected, depth=True)):
                        emit("book", book)
                    native_offset = bridge.health().get("broker_utc_offset_seconds") if bridge else None
                    connector.clock.native(native_offset)
                    # Keep the existing native path. The official connector supplies
                    # UTC candles and provides a bounded data fallback when required.
                    if now-last_quotes >= 1 and config.get("official_connector", True):
                        for data_tick in connector.ticks(fallback_symbols, account_id, session_id, native_offset):
                            emit("tick", data_tick)
                        last_quotes = now
                    if not history_jobs and now - last_bars >= 5 and connector.clock.offset is not None:
                        history_jobs = [
                            (symbol, tf)
                            for symbol in selected
                            for tf in ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
                        ]
                        last_bars = now
                    # One vendor history call per turn keeps snapshots and commands responsive.
                    if history_jobs:
                        symbol, tf = history_jobs.pop(0)
                        history = connector.candles(symbol, tf, 4320 if tf == 'M1' and symbol not in initial_m1_history else 300)
                        if history:
                            if tf == 'M1':
                                initial_m1_history.add(symbol)
                            emit("bars", history)
                            bar_warnings.discard((symbol, tf))
                        elif (symbol, tf) not in bar_warnings:
                            emit(
                                "data_warning",
                                {
                                    "code": "HISTORY_PENDING",
                                    "symbol": symbol,
                                    "timeframe": tf,
                                    "retcode": _last_error(mt5),
                                },
                            )
                            bar_warnings.add((symbol, tf))
                    if connector.clock.offset is not None:
                        # Convert the existing history event at its source and include
                        # the current candle. Closed-bar strategy analysis filters it.
                        if chart_jobs:
                            s, tf, count = chart_jobs.pop(0)
                            history = connector.candles(s, tf, count)
                            if history:
                                emit("bars", history)
                    if now-last_connector_health >= 1:
                        emit("market_data", connector.health())
                        last_connector_health = now
                    deal_history.refresh(mt5, emit, now)
                    try:
                        command = commands.get_nowait()
                        if command["kind"] == "symbols":
                            proposed = list(dict.fromkeys(command["symbols"]))
                            if (
                                proposed
                                and len(proposed) <= 30
                                and all(
                                    symbol in names and mt5.symbol_select(symbol, True)
                                    for symbol in proposed
                                )
                            ):
                                selected = proposed
                                config["symbols"] = json.dumps(selected)
                                if bridge:
                                    bridge.subscribe(selected)
                                emit("subscription", {"symbols": selected})
                                history_jobs, last_bars = [], 0
                                chart_jobs = []
                            else:
                                emit("data_warning", {"code": "SYMBOL_SUBSCRIPTION_FAILED"})
                        elif command["kind"] == "history" and command["symbol"] in selected:
                            chart_jobs.insert(0, (command["symbol"], command["timeframe"], command.get("count", 300)))
                        elif command['kind'] == 'tick_history' and command['symbol'] in selected:
                            connector.start_tick_history(command, emit)
                        else:
                            dispatch_execution_command(execution_adapter, command, emit)
                    except queue.Empty:
                        pass
                    profit_wake.wait(0.05) if execution_adapter is not None else stop.wait(0.2)
                return
            except WorkerFailure as exc:
                retryable = exc.retryable or exc.retcode in (-10001, -10002, -10003, -10004, -10005)
                payload = {"code": exc.code, "retryable": retryable,
                           "retrying": bool(retryable and attempt < 2)}
                if exc.retcode is not None:
                    payload["retcode"] = exc.retcode
                signature = (exc.code, exc.retcode)
                if signature not in reported_failures:
                    emit("error", payload)
                    reported_failures.add(signature)
                if not retryable or attempt == 2:
                    return
                if stop.wait(min(2 ** attempt, 8)):
                    return
            finally:
                execution_adapter = None
                _stop_owned_terminal(owned, preserve=config.get("preserve_market_terminal", False))
                owned = None
                bridge_stop.set()
                if pump:
                    pump.join(timeout=2)
                if bridge:
                    bridge.close(detach=True)
                    emit("bridge", {"status": "NOT_CONNECTED", "port": None})
                connector.stop_history()
                connector.release_books()
                mt5.shutdown()
                shutdown_done = True
                _stop_owned_terminal(owned, preserve=config.get("preserve_market_terminal", False))
                if provisioned:
                    for key in ("preset_path", "config_path"):
                        Path(provisioned[key]).unlink(missing_ok=True)
    except WorkerFailure as exc:
        emit("error", {"code": exc.code, "retryable": exc.retryable})
    except Exception as exc:
        # Vendor exception messages can contain credentials. Record only the type.
        sqlite_code = getattr(exc, "sqlite_errorcode", None) if isinstance(exc, sqlite3.Error) else None
        database_busy = isinstance(sqlite_code, int) and (sqlite_code & 0xff) in (
            sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED,
        )
        trace = exc.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        safe_stage = ({"source_module": Path(trace.tb_frame.f_code.co_filename).name,
                       "source_function": trace.tb_frame.f_code.co_name, "source_line": trace.tb_lineno}
                      if trace is not None else {})
        emit(
            "error",
            {
                "code": "WORKER_DATABASE_BUSY" if database_busy else "WORKER_FAILED",
                "error_type": type(exc).__name__,
                "retryable": database_busy or isinstance(exc, (OSError, RuntimeError, TimeoutError)),
                **({"sqlite_errorcode": sqlite_code} if sqlite_code is not None else {}),
                **safe_stage,
                "detail": "Check terminal path, broker server and local installation.",
            },
        )
    finally:
        if mt5 is not None and not shutdown_done:
            try:
                mt5.shutdown()
            except Exception:
                emit("error", {"code": "TERMINAL_SHUTDOWN_FAILED"})
        stop.set()
        try:
            emit("state", {"status": "DISCONNECTED"})
        finally:
            if isinstance(output, EventSender):
                output.finish()
            if isinstance(market_output, EventSender):
                market_output.finish()
            if isinstance(current_quote_output, EventSender):
                current_quote_output.finish()


class Supervisor:
    def __init__(self, db, data_dir, on_event, *, preserve_market_terminals=False):
        self.db, self.data_dir, self.on_event = db, data_dir, on_event
        self.preserve_market_terminals = preserve_market_terminals
        self.ctx = mp.get_context("spawn")
        self.workers = {}
        self.lock = threading.RLock()
        self.running = True
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def connect(self, account_id):
        with self.lock:
            old = self.workers.get(account_id)
            if old and old["process"].is_alive():
                raise ValueError("Account worker is already active")
            if old and hasattr(old['queue'], 'close'):
                old['queue'].close()
            if old and old.get('market_queue') is not None:
                old['market_queue'].close()
            if old and old.get('current_quote_queue') is not None:
                old['current_quote_queue'].close()
            attachments = self.db.setting("mt5_terminal_connections", {})
            binding = attachments.get(account_id)
            if binding:
                if not binding.get('terminal_path') or not binding.get('data_path'):
                    raise ValueError('TERMINAL_BINDING_INCOMPLETE')
                terminal_path = str(Path(binding['terminal_path']).resolve()).casefold()
                terminal_data_path = str(Path(binding['data_path']).resolve()).casefold()
            else:
                terminal_data_path = str((Path(self.data_dir)/'terminals'/account_id).resolve()).casefold()
                terminal_path = str((Path(terminal_data_path)/'terminal64.exe').resolve()).casefold()
            for aid, active in self.workers.items():
                if aid != account_id and active['process'].is_alive() and (
                    active.get('terminal_path') == terminal_path or active.get('terminal_data_path') == terminal_data_path
                ):
                    raise ValueError('TERMINAL_ALREADY_BOUND_TO_ACTIVE_ACCOUNT')
            with self.db.read_connection() as c:
                row = c.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            if row is None:
                raise ValueError("Account not found")
            stop, commands = self.ctx.Event(), self.ctx.Queue(maxsize=32)
            verification_requested = self.ctx.Event()
            sender, out = event_channel(self.ctx)
            market_sender, market_out = event_channel(self.ctx)
            current_quote_sender, current_quote_out = event_channel(self.ctx, capacity=32)
            overflow = self.ctx.Value('Q', 0)
            process = self.ctx.Process(
                target=account_worker,
                args=({**dict(row),
                       "preserve_market_terminal": self.preserve_market_terminals,
                       **({"connection_mode": "CURRENT_TERMINAL", **binding} if binding else {}),
                       "broker_utc_offset_seconds": self.db.setting("mt5_clock_offsets", {}).get(account_id)},
                      str(self.data_dir), sender, commands, stop, overflow, market_sender, verification_requested,
                      current_quote_sender),
                daemon=True,
            )
            process.start()
            sender.close_parent_endpoint()
            market_sender.close_parent_endpoint()
            current_quote_sender.close_parent_endpoint()
            job = str(uuid4())
            self.workers[account_id] = {
                "process": process,
                "terminal_path": terminal_path,
                "terminal_data_path": terminal_data_path,
                "market_identity": {key: row[key] for key in ('login','server','mode')},
                "stop": stop,
                "queue": out,
                "market_queue": market_out,
                "current_quote_queue": current_quote_out,
                "overflow": overflow,
                "reported_drops": 0,
                "commands": commands,
                "verification_requested": verification_requested,
                "job_id": job,
                "last_seen": time.monotonic(),
                "reported_dead": False,
                "timeout_reported": False,
                "timeout_at": None,
                "status": "STARTING_TERMINAL",
                "last_error": None,
                "native_bridge": {"status": "NOT_CONNECTED"},
                "reconnect_enabled": True,
                "reconnect_delay": old.get("reconnect_delay", 2) if old else 2,
                "reconnect_at": None,
            }
            receiver = threading.Thread(target=self._drain_account,
                args=(account_id, self.workers[account_id]),
                name='broker-events-'+account_id, daemon=True)
            self.workers[account_id]['receiver'] = receiver
            receiver.start()
            market_receiver = threading.Thread(target=self._drain_account,
                args=(account_id, self.workers[account_id], market_out),
                name='broker-quotes-'+account_id, daemon=True)
            self.workers[account_id]['market_receiver'] = market_receiver
            market_receiver.start()
            # Gold snapshots bypass large native tick frames on the ordinary market socket.
            current_quote_receiver = threading.Thread(target=self._drain_account,
                args=(account_id, self.workers[account_id], current_quote_out),
                name='broker-current-quote-'+account_id, daemon=True)
            current_quote_receiver.start()
            return job

    def disconnect(self, account_id):
        with self.lock:
            worker = self.workers.get(account_id)
            alive = bool(worker and worker["process"].is_alive())
            if alive and worker is not None:
                worker["stop"].set()
                worker["reconnect_enabled"] = False
            elif worker:
                worker["status"] = "DISCONNECTED"
                worker["reconnect_enabled"] = False
        with self.db.connection() as c:
            c.execute(
                "UPDATE accounts SET status=? WHERE id=?",
                ("DISCONNECTING" if alive else "DISCONNECTED", account_id),
            )

    def _deliver(self, aid, worker, event, *, defer_busy=False):
        """Keep retryable journal work on its account receiver, away from quotes."""
        retries = 0
        while not defer_busy or (self.running and self.workers.get(aid) is worker):
            try:
                self.on_event(event)
                if defer_busy:
                    worker.pop("persistence_error", None)
                return True
            except Exception as error:
                if not isinstance(error, DatabaseWriteBusy) or event.get("kind") not in (
                        "state", "error", "symbol_mapping", "subscription"):
                    return self._delivery_failed(aid, worker, event, error)
                if defer_busy:
                    worker["persistence_error"] = "EXECUTION_JOURNAL_BUSY"
                elif retries >= 3:
                    return self._delivery_failed(aid, worker, event, error)
                retries += 1
                time.sleep(min(.05 * retries, .25))
        return False

    def _delivery_failed(self, aid, worker, event, error):
        sqlite_error = error.__cause__ if isinstance(error, DatabaseWriteBusy) else error
        LOG.error('WORKER_EVENT_DELIVERY_FAILED kind=%s type=%s sqlite=%s',
                  event.get('kind'), type(error).__name__, getattr(sqlite_error, 'sqlite_errorname', None))
        worker['last_error'] = {'code': 'WORKER_EVENT_DELIVERY_FAILED',
                                'error_type': type(error).__name__, 'retryable': True}
        worker['stop'].set()
        worker['timeout_at'] = worker.get('timeout_at') or time.monotonic()
        worker['status'] = 'DEGRADED'
        try:
            with self.db.connection(timeout=.75) as connection:
                connection.execute("UPDATE accounts SET status='DEGRADED' WHERE id=?", (aid,))
        except Exception as database_error:
            LOG.error('WORKER_STATE_PERSIST_FAILED type=%s', type(database_error).__name__)
        return False

    def _drain(self):
        # Lifecycle monitoring never reads frames or runs market consumers.
        # Each account has its own socket and delivery thread.
        while self.running:
            with self.lock:
                workers = list(self.workers.items())
            for aid, worker in workers:
                self._check_liveness(aid, worker, time.monotonic())
            time.sleep(0.05)

    def _drain_account(self, aid, worker: dict[str, Any], source=None):
        source = worker['queue'] if source is None else source
        while self.running and self.workers.get(aid) is worker:
            try:
                dropped = worker['overflow'].value
                if dropped > worker['reported_drops']:
                    delta = dropped - worker['reported_drops']
                    worker['reported_drops'] = dropped
                    self._deliver(aid, worker, {'account_id': aid, 'kind': 'feed_overflow', 'payload': {'dropped': delta}})
                # Rotate accounts frequently; deep bar/catalog events can take
                # much longer than quotes. Lost feed events force disarmed recovery.
                for _ in range(64):
                    try:
                        event = source.get_nowait()
                    except queue.Empty:
                        break
                    except (OSError, EOFError, ValueError) as error:
                        if worker['process'].is_alive() and not worker['stop'].is_set():
                            reason = str(error)
                            failure = {'code':'WORKER_EVENT_TRANSPORT_FAILED','retryable':True,
                                'error_type':type(error).__name__,
                                'transport_reason':reason if reason in (
                                    'WORKER_EVENT_FRAME_STALLED','WORKER_EVENT_TRANSPORT_CLOSED',
                                    'WORKER_EVENT_FRAME_INVALID') else 'LOCAL_EVENT_CHANNEL_ERROR',
                                'channel':'quotes' if (source is worker.get('market_queue')
                                                       or source is worker.get('current_quote_queue')) else 'events',
                                'partial_frame_bytes':len(getattr(source,'buffer',b''))}
                            if (worker.get('last_error') or {}).get('retryable', True):
                                worker['last_error'] = failure
                            worker['stop'].set()
                            worker['timeout_at'] = time.monotonic()
                            self._deliver(aid, worker, {'account_id':aid,'kind':'error','payload':failure})
                        return
                    worker["last_seen"] = time.monotonic()
                    kind, payload = event["kind"], event["payload"]
                    if kind == "state":
                        worker["session_id"] = event.get("session_id")
                        worker["status"] = payload["status"]
                        if payload["status"] in ("CONNECTED_READ_ONLY", "LIVE_LOCKED") and not worker['stop'].is_set():
                            worker["last_error"] = None
                            worker["reconnect_delay"] = 2
                    elif kind == "error":
                        worker["last_error"] = payload
                    elif kind == "bridge":
                        worker["native_bridge"] = payload
                    self._deliver(aid, worker, event, defer_busy=source is worker["queue"])
                if dropped:
                    failure = {'code': 'WORKER_EVENT_QUEUE_OVERFLOW', 'dropped': dropped, 'retryable': True}
                    worker['last_error'] = failure
                    worker['stop'].set()
                    worker['timeout_at'] = worker.get('timeout_at') or time.monotonic()
                    if dropped > worker.get('error_reported_drops', 0):
                        worker['error_reported_drops'] = dropped
                        self._deliver(aid, worker, {'account_id': aid, 'kind': 'error', 'payload': failure})
            finally:
                time.sleep(0.005)

    def _check_liveness(self, aid, worker, now):
        if not worker["process"].is_alive():
            if worker.get('reconnect_enabled') and not worker.get('last_error'):
                worker['last_error'] = {'code': 'WORKER_EXITED_UNEXPECTEDLY', 'retryable': True}
            if not worker["reported_dead"]:
                worker["reported_dead"] = True
                worker["status"] = "DISCONNECTED"
                worker["native_bridge"] = {"status": "NOT_CONNECTED"}
                self._deliver(aid, worker,
                    {"account_id": aid, "kind": "state", "payload": {"status": "DISCONNECTED"}}
                )
            if worker.get("reconnect_enabled") and (worker.get("last_error") or {}).get("retryable"):
                if worker.get("reconnect_at") is None:
                    worker["reconnect_at"] = now+worker["reconnect_delay"]
                    worker["status"] = "RECONNECTING"
                elif now >= worker["reconnect_at"] and self.running:
                    worker["reconnect_delay"] = min(worker["reconnect_delay"]*2, 30)
                    try:
                        self.connect(aid)
                    except Exception as error:
                        LOG.error('WORKER_RECONNECT_FAILED type=%s', type(error).__name__)
                        worker['last_error'] = {'code': 'WORKER_RECONNECT_FAILED',
                            'error_type': type(error).__name__, 'retryable': not isinstance(error, ValueError)}
                        worker['reconnect_at'] = now+worker['reconnect_delay']
            return
        if now - worker["last_seen"] > 90 and not worker["timeout_reported"]:
            worker["timeout_reported"] = True
            worker["timeout_at"] = now
            worker["stop"].set()
            worker['last_error'] = {'code': 'HEARTBEAT_TIMEOUT', 'retryable': True}
            self._deliver(aid, worker,
                {"account_id": aid, "kind": "error", "payload": worker['last_error']}
            )
        # Give a blocked vendor call a bounded opportunity to stop. Do not log every drain cycle.
        if worker["timeout_at"] is not None and now - worker["timeout_at"] >= 10:
            worker["process"].terminate()
            worker["process"].join(timeout=2)
            worker["timeout_at"] = None

    def health(self):
        # Reconnect can wait on the execution journal or a Windows process
        # spawn. Health only needs a snapshot of the published worker handles.
        workers = self.workers.copy()
        return [
            {
                "account_id": aid,
                "pid": w["process"].pid,
                "alive": w["process"].is_alive(),
                "dropped_events": w["overflow"].value,
                "queue_capacity": 4096,
                "delivery_queue_depth": w['queue'].qsize(),
                "event_transport": "NONBLOCKING_LOCAL_SOCKET",
                "partial_frame_bytes": len(getattr(w['queue'], 'buffer', b'')),
                "quote_partial_frame_bytes": len(getattr(w.get('market_queue'), 'buffer', b'')),
                "quote_delivery": 'SEPARATE_NONBLOCKING_SOCKET' if w.get('market_queue') is not None else 'SHARED_EVENT_CHANNEL',
                "heartbeat_age_s": round(time.monotonic() - w["last_seen"], 1),
                "status": w.get("status", "DISCONNECTED"),
                "last_error": w.get("last_error"),
                "event_persistence_error": w.get("persistence_error"),
                "native_bridge": w.get("native_bridge", {"status": "NOT_CONNECTED"}),
                "bridge_port": w.get("native_bridge", {}).get("port"),
            }
            for aid, w in workers.items()
        ]

    def close(self):
        self.running = False
        for worker in self.workers.values():
            worker["stop"].set()
            if hasattr(worker['queue'], 'close'):
                worker['queue'].close()
            if worker.get('market_queue') is not None:
                worker['market_queue'].close()
            if worker.get('current_quote_queue') is not None:
                worker['current_quote_queue'].close()
        for worker in self.workers.values():
            worker["process"].join(timeout=3)
            if worker["process"].is_alive():
                worker["process"].terminate()
                worker["process"].join(timeout=2)
