import builtins
import os
import queue
import sqlite3
import threading
from unittest.mock import Mock

import pytest

from desitraderpro.db import DatabaseWriteBusy
from desitraderpro.mt5_connector import MT5Connector
from desitraderpro.worker import (
    Supervisor,
    account_worker,
    monitor_execution,
    publish_department_c_quote,
    pump_native_events,
)


@pytest.mark.parametrize("failure", [ModuleNotFoundError, OSError])
def test_dependency_failure_is_reported_without_crash_or_secret(monkeypatch, tmp_path, failure):
    original_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == "MetaTrader5":
            raise failure("sensitive vendor exception detail")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)
    events = queue.Queue()
    account_worker({"id": "fixture"}, tmp_path, events, queue.Queue(), threading.Event())
    received = list(events.queue)
    assert [e["payload"] for e in received if e["kind"] == "error"] == [
        {"code": "DEPENDENCY_UNAVAILABLE"}
    ]
    assert received[-1]["payload"]["status"] == "DISCONNECTED"
    assert "sensitive" not in str(received)


@pytest.mark.parametrize(("configured", "expected"), [(None, "1"), ("2", "2")])
def test_worker_limits_implicit_blas_threads_before_importing_mt5(monkeypatch, tmp_path, configured, expected):
    monkeypatch.setattr("desitraderpro.worker.mp.parent_process", object)
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", configured or "")
    if configured is None:
        monkeypatch.delenv("OPENBLAS_NUM_THREADS")
    original_import = builtins.__import__
    observed = []

    def inspect_import(name, *args, **kwargs):
        if name == "MetaTrader5":
            observed.append(os.environ.get("OPENBLAS_NUM_THREADS"))
            raise ModuleNotFoundError(name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", inspect_import)
    account_worker({"id": "fixture"}, tmp_path, queue.Queue(), queue.Queue(), threading.Event())
    assert observed == [expected]


def liveness_fixture(alive):
    supervisor = Supervisor.__new__(Supervisor)
    supervisor.on_event = Mock()
    worker = {
        "process": Mock(),
        "stop": threading.Event(),
        "last_seen": 0,
        "reported_dead": False,
        "timeout_reported": False,
        "timeout_at": None,
    }
    worker["process"].is_alive.return_value = alive
    return supervisor, worker


def test_dead_worker_never_produces_repeating_heartbeat_timeout():
    supervisor, worker = liveness_fixture(False)
    for now in (91, 92, 100, 1000):
        supervisor._check_liveness("fixture", worker, now)
    supervisor.on_event.assert_called_once_with(
        {"account_id": "fixture", "kind": "state", "payload": {"status": "DISCONNECTED"}}
    )
    worker["process"].terminate.assert_not_called()


def test_live_stalled_worker_reports_once_and_stops_boundedly():
    supervisor, worker = liveness_fixture(True)
    for now in (91, 92, 99):
        supervisor._check_liveness("fixture", worker, now)
    assert worker["stop"].is_set()
    supervisor.on_event.assert_called_once_with(
        {"account_id": "fixture", "kind": "error", "payload": {"code": "HEARTBEAT_TIMEOUT", "retryable": True}}
    )
    worker["process"].terminate.assert_not_called()
    supervisor._check_liveness("fixture", worker, 101)
    supervisor._check_liveness("fixture", worker, 102)
    worker["process"].terminate.assert_called_once()
    worker["process"].join.assert_called_once_with(timeout=2)
    worker["process"].is_alive.return_value = False
    supervisor._check_liveness("fixture", worker, 103)
    assert supervisor.on_event.call_count == 2


def test_healthy_worker_is_not_stopped():
    supervisor, worker = liveness_fixture(True)
    worker["last_seen"] = 50
    supervisor._check_liveness("fixture", worker, 100)
    supervisor.on_event.assert_not_called()
    assert not worker["stop"].is_set()


def test_heartbeat_recovery_keeps_retry_reason_until_worker_restarted():
    supervisor, worker = liveness_fixture(True)
    supervisor.running = True
    supervisor.connect = Mock()
    worker.update(reconnect_enabled=True, reconnect_at=None, reconnect_delay=2)
    supervisor._check_liveness('fixture', worker, 91)
    assert worker['last_error']['retryable'] is True
    worker['process'].is_alive.return_value = False
    supervisor._check_liveness('fixture', worker, 92)
    supervisor.connect.assert_not_called()
    supervisor._check_liveness('fixture', worker, 94)
    supervisor.connect.assert_called_once_with('fixture')


def test_failed_consumer_does_not_kill_supervisor_or_lose_recovery_reason():
    supervisor, worker = liveness_fixture(True)
    supervisor.on_event.side_effect = RuntimeError('private vendor detail')
    supervisor.db = Mock()
    assert supervisor._deliver('fixture', worker, {'kind': 'tick'}) is False
    assert worker['stop'].is_set()
    assert worker['last_error'] == {'code': 'WORKER_EVENT_DELIVERY_FAILED', 'error_type': 'RuntimeError', 'retryable': True}
    assert worker['timeout_at'] is not None
    assert 'private' not in str(worker['last_error'])


def test_transient_journal_contention_retries_connection_event_without_stopping_worker():
    supervisor, worker = liveness_fixture(True)
    supervisor.on_event.side_effect = [DatabaseWriteBusy(), None]
    event = {'kind': 'state', 'payload': {'status': 'CONNECTED_READ_ONLY'}}
    assert supervisor._deliver('fixture', worker, event) is True
    assert supervisor.on_event.call_count == 2
    assert not worker['stop'].is_set()
    assert worker.get('last_error') is None


def test_worker_receiver_replays_critical_event_after_prolonged_journal_busy(monkeypatch):
    supervisor, worker = liveness_fixture(True)
    supervisor.running = True
    supervisor.workers = {"fixture": worker}
    monkeypatch.setattr("desitraderpro.worker.time.sleep", lambda seconds: None)
    supervisor.on_event.side_effect = [DatabaseWriteBusy() for _ in range(5)] + [None]
    event = {"kind": "symbol_mapping", "payload": {"mapping": {}}}
    assert supervisor._deliver("fixture", worker, event, defer_busy=True)
    assert supervisor.on_event.call_count == 6
    assert not worker["stop"].is_set()
    assert "persistence_error" not in worker


def test_default_symbols_only_uses_exact_available_broker_names():
    from desitraderpro.worker import default_symbols

    specs = [
        {"name": "EURUSD.pro", "trade_mode": 4},
        {"name": "EURUSD", "trade_mode": 0},
        {"name": "GOLD.micro", "visible": True, "trade_mode": 4},
        {"name": "JPY.custom", "visible": True, "trade_mode": 4},
    ]
    selected = default_symbols(specs)
    assert selected == ["EURUSD.pro", "GOLD.micro", "JPY.custom"]
    assert set(selected) <= {s["name"] for s in specs}


def test_launch_terminal_passes_portable_and_config_as_separate_arguments(monkeypatch, tmp_path):
    import subprocess

    from desitraderpro.worker import _launch_terminal

    launch = Mock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    terminal = tmp_path / "broker with spaces" / "terminal64.exe"
    config = tmp_path / "collector config.ini"
    _launch_terminal(terminal, config)
    assert launch.call_args.args[0] == [str(terminal), "/portable", f"/config:{config}"]
    assert launch.call_args.kwargs["cwd"] == str(terminal.parent)
    assert "shell" not in launch.call_args.kwargs


class ShortWorkerRun(threading.Event):
    def __init__(self, loops=2):
        super().__init__()
        self.loops = loops

    def wait(self, timeout=None):
        import time

        if timeout == 0.2:
            self.loops -= 1
            time.sleep(0.03)  # Give the actual event-pump thread a scheduling turn.
            if self.loops <= 0:
                self.set()
        return self.is_set()


def broker_fixture(monkeypatch, tmp_path, symbol_count=1401):
    import sys
    import time
    from collections import namedtuple

    import numpy as np

    terminal = tmp_path / "source" / "terminal64.exe"
    terminal.parent.mkdir()
    terminal.write_bytes(b"SYNTHETIC TERMINAL, NEVER EXECUTED")
    isolated = tmp_path / "terminals" / "fixture"
    Symbol = namedtuple("Symbol", "name visible trade_mode")
    Account = namedtuple("Account", "login server trade_mode balance")
    Tick = namedtuple("Tick", "bid ask last volume volume_real time_msc")
    fake = Mock()
    fake.ACCOUNT_TRADE_MODE_DEMO = 0
    fake.initialize.return_value = True
    fake.account_info.return_value = Account(123, "Fixture-Demo", 0, 1000.0)
    fake.terminal_info.return_value = type(
        "Terminal", (), {"data_path": str(isolated), "connected": True}
    )()
    fake.symbols_get.return_value = tuple(
        [Symbol("EURUSD.fixture", True, 4)]
        + [Symbol(f"BROKER_{n:04}", False, 4) for n in range(symbol_count - 1)]
    )
    fake.symbol_select.return_value = True
    fake.market_book_add.return_value = False
    fake.positions_get.return_value = ()
    fake.orders_get.return_value = ()
    fake.history_deals_get.return_value = ()
    fake.symbol_info_tick.return_value = Tick(1.0, 1.1, 0, 1, 0, int(time.time() * 1000))
    fake.last_error.return_value = (1, "PRIVATE VENDOR DETAIL")
    fake.COPY_TICKS_ALL = 3
    fake.copy_ticks_from.return_value = None
    fake.copy_rates_from_pos.return_value = np.array(
        [(1700000000, 1.0, 1.2, 0.9, 1.1, 20, 1, 0)],
        dtype=[
            ("time", "i8"),
            ("open", "f8"),
            ("high", "f8"),
            ("low", "f8"),
            ("close", "f8"),
            ("tick_volume", "i8"),
            ("spread", "i8"),
            ("real_volume", "i8"),
        ],
    )
    for index, tf in enumerate(("M1", "M5", "M15", "M30", "H1", "H4", "D1")):
        setattr(fake, "TIMEFRAME_" + tf, index)
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake)
    monkeypatch.setattr("desitraderpro.worker.Vault.get", lambda *args: "SYNTHETIC SECRET")
    monkeypatch.setattr("desitraderpro.worker._terminal_running", lambda *args: False)
    process = Mock()
    process.poll.return_value = None
    launch = Mock(return_value=process)
    monkeypatch.setattr("desitraderpro.worker._launch_terminal", launch)
    config = {
        "id": "fixture",
        "terminal_path": str(terminal),
        "mode": "DEMO",
        "login": 123,
        "server": "Fixture-Demo",
        "credential_ref": "fixture",
        "symbols": "[]",
        # The synthetic terminal explicitly reports UTC (no real broker clock).
        "broker_utc_offset_seconds": 0,
    }
    return fake, config, launch


def test_full_catalog_default_subscription_and_incremental_history_without_native(
    monkeypatch, tmp_path
):
    import desitraderpro.bridge as bridge_module

    fake, config, launch = broker_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bridge_module, "provision_native_agent", Mock(side_effect=ValueError("UNCOMPILED"))
    )
    events = queue.Queue()
    account_worker(config, tmp_path, events, queue.Queue(), ShortWorkerRun(loops=2))
    received = list(events.queue)
    catalog = next(e["payload"]["specs"] for e in received if e["kind"] == "symbols")
    assert len(catalog) == 1401
    subscription = next(e["payload"]["symbols"] for e in received if e["kind"] == "subscription")
    assert subscription == ["EURUSD.fixture"]
    assert any(e["kind"] == "bars" and e["payload"]["bars"] for e in received)
    assert fake.copy_rates_from_pos.call_count == 2
    assert all(e["payload"]["time_basis"] == "UTC" for e in received if e["kind"] == "bars")
    assert fake.copy_rates_from_pos.call_args.args[2] == 0
    assert any(
        e["kind"] == "tick" and e["payload"]["source"] == "MT5_POLL_SNAPSHOT" for e in received
    )
    assert launch.call_count == 1
    fake.order_send.assert_not_called()
    assert not any(e["kind"] == "error" for e in received)
    assert "SYNTHETIC SECRET" not in str(received)
    assert "PRIVATE VENDOR DETAIL" not in str(received)


def test_native_startup_session_cleanup_and_shared_tick_sequence(monkeypatch, tmp_path):
    import time

    import desitraderpro.bridge as bridge_module

    fake, config, launch = broker_fixture(monkeypatch, tmp_path, 2)
    saved = {}

    class FixtureBridge:
        def __init__(self, protocol, directory):
            self.protocol, self.port = protocol, 34567
            saved["bridge"] = self
            self.closed = False

        def start(self):
            aid, sid, _, _ = self.protocol.identity
            self.protocol.events.put(
                {
                    "kind": "tick",
                    "payload": {
                        "account_id": aid,
                        "session_id": sid,
                        "symbol": "EURUSD.fixture",
                        "bid": "1",
                        "ask": "1.1",
                        "sequence": 900,
                        "time_msc": int(time.time() * 1000),
                        "source": "MT5_MQL5_COPY_TICKS",
                    },
                }
            )

        def health(self):
            # Allow Python fallback too, to test the source-transition sequence space.
            return {"status": "NOT_CONNECTED", "heartbeat_age_seconds": None}

        def subscribe(self, symbols):
            saved["subscription"] = symbols

        def close(self, detach=False):
            self.closed = True

    def provision(*args, **kwargs):
        preset, config_path = tmp_path / "session.set", tmp_path / "collector.ini"
        preset.write_text("SYNTHETIC SESSION TOKEN")
        config_path.write_text("SYNTHETIC CONFIG")
        saved["paths"] = [preset, config_path]
        return {"config_path": str(config_path), "preset_path": str(preset)}

    monkeypatch.setattr(bridge_module, "SandboxBridge", FixtureBridge)
    monkeypatch.setattr(bridge_module, "provision_native_agent", provision)
    commands = queue.Queue()
    commands.put({"kind": "symbols", "symbols": ["EURUSD.fixture", "BROKER_0000"]})
    events = queue.Queue()
    account_worker(config, tmp_path, events, commands, ShortWorkerRun(loops=2))
    received = list(events.queue)
    assert launch.call_count == 2
    assert launch.call_args.args[1] == str(tmp_path / "collector.ini")
    expanded = [child for event in received for child in (
        event['payload']['events'] if event['kind'] == 'native_data_batch' else [event])]
    ticks = [e["payload"] for e in expanded if e["kind"] == "tick"]
    assert {tick["source"] for tick in ticks} == {"MT5_MQL5_COPY_TICKS", "MT5_POLL_SNAPSHOT"}
    assert [tick["sequence"] for tick in ticks] == list(range(1, len(ticks) + 1))
    assert saved["subscription"] == ["EURUSD.fixture", "BROKER_0000"]
    assert saved["bridge"].closed
    assert all(not p.exists() for p in saved["paths"])
    fake.order_send.assert_not_called()
    assert not any(e["kind"] == "error" for e in received)


def test_disconnect_of_already_stopped_worker_finishes_immediately():
    from contextlib import contextmanager

    supervisor, worker = liveness_fixture(False)
    supervisor.lock = threading.RLock()
    supervisor.workers = {"fixture": worker}
    connection = Mock()

    class FakeDatabase:
        @contextmanager
        def connection(self):
            yield connection

    supervisor.db = FakeDatabase()
    supervisor.disconnect("fixture")
    assert worker["status"] == "DISCONNECTED"
    connection.execute.assert_called_once_with(
        "UPDATE accounts SET status=? WHERE id=?", ("DISCONNECTED", "fixture")
    )
    assert not worker["stop"].is_set()


@pytest.mark.parametrize("transient", [True, False])
def test_database_startup_failure_recovery_uses_sqlite_code_without_private_detail(monkeypatch, tmp_path, transient):
    import desitraderpro.bridge as bridge_module

    fake, config, _ = broker_fixture(monkeypatch, tmp_path, 2)
    monkeypatch.setattr(bridge_module, "provision_native_agent", Mock(side_effect=ValueError("UNCOMPILED")))
    # Obtain actual SQLite error codes from an isolated database, never live data.
    isolated = tmp_path / "error-code.sqlite3"
    with sqlite3.connect(isolated) as writer, sqlite3.connect(isolated, timeout=0) as other:
        writer.execute("CREATE TABLE fixture(value TEXT)")
        writer.commit()
        writer.execute("BEGIN IMMEDIATE")
        try:
            other.execute("INSERT INTO fixture VALUES('SIMULATED')" if transient else "SELECT * FROM PRIVATE_MISSING_TABLE")
        except sqlite3.OperationalError as error:
            failure = error
        else:
            pytest.fail("The isolated database must produce the expected error")
    monkeypatch.setattr("desitraderpro.worker.Database", Mock(side_effect=failure))
    events = queue.Queue()
    account_worker(config, tmp_path, events, queue.Queue(), ShortWorkerRun(loops=1))
    received = list(events.queue)
    diagnostic = next(e["payload"] for e in received if e["kind"] == "error")
    assert diagnostic["retryable"] is transient
    assert diagnostic["code"] == ("WORKER_DATABASE_BUSY" if transient else "WORKER_FAILED")
    assert diagnostic["sqlite_errorcode"] == (sqlite3.SQLITE_BUSY if transient else sqlite3.SQLITE_ERROR)
    assert received[-1]["payload"]["status"] == "DISCONNECTED"
    assert "PRIVATE_MISSING_TABLE" not in str(received)
    fake.order_send.assert_not_called()
    if transient:
        supervisor, worker = liveness_fixture(False)
        supervisor.running = True
        supervisor.connect = Mock()
        worker.update(reconnect_enabled=True, last_error=diagnostic, reconnect_at=None, reconnect_delay=2)
        supervisor._check_liveness("fixture", worker, 100)
        supervisor._check_liveness("fixture", worker, 102)
        supervisor.connect.assert_called_once_with("fixture")
    else:
        assert diagnostic["error_type"] == "OperationalError"


def test_busy_execution_journal_does_not_fail_market_monitoring(tmp_path):
    path = tmp_path / "isolated-journal.sqlite3"
    with sqlite3.connect(path) as writer, sqlite3.connect(path, timeout=0) as other:
        writer.execute("CREATE TABLE fixture(value TEXT)")
        writer.commit()
        writer.execute("BEGIN IMMEDIATE")
        try:
            other.execute("INSERT INTO fixture VALUES('SIMULATED')")
        except sqlite3.OperationalError as failure:
            adapter = Mock()
            adapter.verify.side_effect = failure
            emit = Mock()
            result = monitor_execution(adapter, emit)
        else:
            pytest.fail("Expected an actual isolated SQLITE_BUSY failure")
    assert result["operational"] is False
    assert adapter.execution_journal_unavailable is True
    assert emit.call_args.args[0] == "execution"
    assert emit.call_args.args[1]["reason"] == "EXECUTION_JOURNAL_BUSY"
    assert emit.call_args.args[1]["broker_confirmed"] is False
    adapter.execute.assert_not_called()


def test_native_transport_batches_preserve_order_and_payloads():
    events = [{'kind':kind,'payload':{'symbol':'GOLD','sequence':i,'time_msc':123+i}}
              for i,kind in enumerate(['market_tick','tick','book','native_state']*20)]
    bridge = Mock()
    bridge.health.return_value = {'status':'CONNECTED'}
    bridge.protocol.events = queue.Queue()
    for event in events:
        bridge.protocol.events.put(event)
    bridge_stop, stop = threading.Event(), threading.Event()
    batches = []

    def emit(kind,payload):
        if kind == 'native_data_batch':
            batches.append(payload['events'])
        if bridge.protocol.events.empty():
            stop.set()

    pump_native_events(bridge,bridge_stop,stop,emit)
    assert [event for batch in batches for event in batch] == events
    assert len(batches) == 2 and max(map(len,batches)) <= 64


def test_a_blocked_broker_consumer_does_not_delay_the_other():
    supervisor = Supervisor.__new__(Supervisor)
    supervisor.running = True
    supervisor.workers = {}
    blocked, release, delivered = threading.Event(), threading.Event(), threading.Event()
    def consume(event):
        if event['account_id'] == 'xm-fixture':
            blocked.set()
            release.wait(3)
        else:
            delivered.set()
    supervisor.on_event = consume
    receivers = []
    for aid in ('xm-fixture','vantage-fixture'):
        worker = {'queue':queue.Queue(), 'overflow':Mock(value=0), 'reported_drops':0,
            'last_seen':0, 'stop':threading.Event()}
        worker['queue'].put({'account_id':aid,'kind':'tick','payload':{'sequence':1}})
        supervisor.workers[aid] = worker
        receivers.append(threading.Thread(target=supervisor._drain_account, args=(aid,worker)))
    try:
        receivers[0].start()
        assert blocked.wait(1)
        receivers[1].start()
        assert delivered.wait(1)
        assert not release.is_set()
    finally:
        supervisor.running = False
        release.set()
        for receiver in receivers:
            if receiver.ident:
                receiver.join(3)


def test_managed_collector_restart_handles_a_replaced_launcher(monkeypatch, tmp_path):
    from desitraderpro.worker import _stop_startup_terminal

    terminal = tmp_path/'managed'/'terminal64.exe'
    owned = Mock()
    owned.poll.return_value = 0
    replacement, unrelated = Mock(), Mock()
    replacement.info = {'exe':str(terminal)}
    unrelated.info = {'exe':str(tmp_path/'other-account'/'terminal64.exe')}
    monkeypatch.setattr('psutil.process_iter', lambda fields: [replacement, unrelated])
    monkeypatch.setattr('psutil.wait_procs', lambda processes, timeout: (processes, []))
    monkeypatch.setattr('desitraderpro.worker._terminal_running', lambda path: False)
    _stop_startup_terminal(terminal, owned)
    replacement.terminate.assert_called_once()
    unrelated.terminate.assert_not_called()
    owned.terminate.assert_not_called()


def test_live_market_events_use_the_separate_quote_channel(monkeypatch, tmp_path):
    fake, config, _ = broker_fixture(monkeypatch, tmp_path, 2)
    monkeypatch.setattr('desitraderpro.bridge.provision_native_agent', Mock(side_effect=ValueError('UNCOMPILED_FIXTURE')))
    history, market = queue.Queue(), queue.Queue()
    account_worker(config, tmp_path, history, queue.Queue(), ShortWorkerRun(loops=2), market_output=market)
    ordinary, current = list(history.queue), list(market.queue)
    assert any(event['kind'] == 'bars' for event in ordinary)
    assert any(event['kind'] == 'tick' for event in current)
    assert any(event['kind'] == 'market_tick_batch' for event in current)
    market_kinds = {'tick', 'native_data_batch', 'bridge', 'market_data', 'market_tick_batch'}
    assert not any(event['kind'] in market_kinds for event in ordinary)
    assert all(event['kind'] in market_kinds for event in current)
    fake.order_send.assert_not_called()


def test_current_gold_snapshot_bypasses_the_bulk_market_channel(monkeypatch, tmp_path):
    fake, config, _ = broker_fixture(monkeypatch, tmp_path, 1)
    symbol = type(fake.symbols_get.return_value[0])
    fake.symbols_get.return_value += (symbol("XAUUSD", True, 4),)
    config["symbols"] = '["XAUUSD"]'
    monkeypatch.setattr('desitraderpro.bridge.provision_native_agent',
                        Mock(side_effect=ValueError('UNCOMPILED_FIXTURE')))
    control, bulk, current = queue.Queue(), queue.Queue(), queue.Queue()
    account_worker(config, tmp_path, control, queue.Queue(), ShortWorkerRun(),
                   market_output=bulk, current_quote_output=current)
    quotes = list(current.queue)
    assert len(quotes) == 1
    assert quotes[0]["kind"] == "department_c_quote"
    assert quotes[0]["payload"]["symbol"] == "XAUUSD"
    assert quotes[0]["payload"]["time_msc"] == fake.symbol_info_tick.return_value.time_msc
    assert quotes[0]["payload"]["session_id"] == quotes[0]["session_id"]
    assert quotes[0]["payload"]["time_msc"] <= quotes[0]["payload"]["quote_sample_at_ms"]
    assert quotes[0]["payload"]["account_verified_at_ms"] <= quotes[0]["payload"]["quote_sample_at_ms"]
    assert any(event["kind"] == "tick" for event in bulk.queue)
    assert all(event["kind"] != "department_c_quote" for event in [*bulk.queue, *control.queue])
    fake.order_send.assert_not_called()


def test_gold_worker_samples_quiet_quotes_without_retimestamping_broker_tick(monkeypatch, tmp_path):
    fake, _, _ = broker_fixture(monkeypatch, tmp_path, 1)
    connector = MT5Connector(fake)
    connector.clock.native(0)
    wall = 1_700_000_000_000
    broker_tick = wall - 4_878
    fake.symbol_info_tick.return_value = fake.symbol_info_tick.return_value._replace(time_msc=broker_tick)
    monkeypatch.setattr("desitraderpro.department_c.mt5_reader.time", Mock(time=lambda: wall / 1000))
    emit = Mock()

    sample = publish_department_c_quote(connector, "fixture", "XAUUSD", (None, None), emit,
                                       now=0, account_verified_at_ms=wall-200)
    wall += 250
    sample = publish_department_c_quote(connector, "fixture", "XAUUSD", sample, emit,
                                       now=.25, account_verified_at_ms=wall-450)
    assert emit.call_count == 1

    wall += 750
    sample = publish_department_c_quote(connector, "fixture", "XAUUSD", sample, emit,
                                       now=1, account_verified_at_ms=wall-300)
    assert emit.call_count == 2
    repeated = emit.call_args.args[1]
    assert repeated["time_msc"] == repeated["broker_time_msc"] == broker_tick
    assert repeated["quote_sample_at_ms"] == wall
    assert repeated["account_verified_at_ms"] == wall - 300

    wall += 250
    fake.symbol_info_tick.return_value = fake.symbol_info_tick.return_value._replace(time_msc=wall)
    publish_department_c_quote(connector, "fixture", "XAUUSD", sample, emit,
                               now=1.25, account_verified_at_ms=wall-550)
    assert emit.call_count == 3
    assert emit.call_args.args[1]["time_msc"] == wall


def test_missing_vault_entry_reports_actionable_nonretryable_error(monkeypatch, tmp_path):
    fake, config, _ = broker_fixture(monkeypatch, tmp_path, 2)
    monkeypatch.setattr("desitraderpro.worker.Vault.get",
                        Mock(side_effect=FileNotFoundError("private vault path")))
    events = queue.Queue()
    account_worker(config, tmp_path, events, queue.Queue(), ShortWorkerRun())
    errors = [event["payload"] for event in events.queue if event["kind"] == "error"]
    assert len(errors) == 1
    assert errors[0]["code"] == "BROKER_CREDENTIALS_MISSING"
    assert errors[0]["retryable"] is False
    assert "private vault path" not in str(errors)
    fake.initialize.assert_not_called()


def test_quote_channel_eof_does_not_hide_the_control_channel_error():
    supervisor = Supervisor.__new__(Supervisor)
    supervisor.running = True
    supervisor.on_event = Mock()
    events = Mock()
    diagnostic = {"code": "BROKER_CREDENTIALS_MISSING", "retryable": False}
    events.get_nowait.side_effect = [
        {"account_id": "fixture", "kind": "error", "payload": diagnostic}, EOFError(),
    ]
    quotes = Mock()
    quotes.get_nowait.side_effect = EOFError("WORKER_EVENT_TRANSPORT_CLOSED")
    stop = threading.Event()
    stop.set()  # Graceful worker shutdown can close either stream first.
    worker = {"queue": events, "market_queue": quotes, "overflow": Mock(value=0),
              "reported_drops": 0, "stop": stop, "process": Mock()}
    supervisor.workers = {"fixture": worker}
    receivers = [threading.Thread(target=supervisor._drain_account, args=("fixture", worker, channel))
                 for channel in (quotes, events)]
    try:
        for receiver in receivers:
            receiver.start()
            receiver.join(.2)
        assert worker.get("last_error") == diagnostic
        assert all(not receiver.is_alive() for receiver in receivers)
    finally:
        supervisor.running = False
        for receiver in receivers:
            if receiver.ident:
                receiver.join(1)


def test_a_blocked_history_consumer_does_not_hold_the_same_brokers_quotes():
    supervisor = Supervisor.__new__(Supervisor)
    supervisor.running = True
    blocked, release, delivered = threading.Event(), threading.Event(), threading.Event()
    def consume(event):
        if event['kind'] == 'bars':
            blocked.set()
            release.wait(3)
        elif event['kind'] == 'tick':
            delivered.set()
    supervisor.on_event = consume
    history, market = queue.Queue(), queue.Queue()
    worker = {'queue':history,'market_queue':market,'overflow':Mock(value=0),
        'reported_drops':0,'last_seen':0,'stop':threading.Event()}
    supervisor.workers = {'fixture':worker}
    history.put({'account_id':'fixture','kind':'bars','payload':{'fixture_blob':'x'*600000}})
    market.put({'account_id':'fixture','kind':'tick','payload':{'time_msc':123,'bid':'4000','ask':'4000.2','sequence':1}})
    receivers = [threading.Thread(target=supervisor._drain_account,args=('fixture',worker)),
                 threading.Thread(target=supervisor._drain_account,args=('fixture',worker,market))]
    try:
        receivers[0].start()
        assert blocked.wait(1)
        receivers[1].start()
        assert delivered.wait(1) and not release.is_set()
    finally:
        supervisor.running = False
        release.set()
        for receiver in receivers:
            if receiver.ident:
                receiver.join(3)


