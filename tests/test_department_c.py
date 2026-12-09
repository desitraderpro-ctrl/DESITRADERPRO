"""Isolated replay fixtures. Never connects a broker or submits an order."""
import copy
import queue
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.department_c.adapters import DepartmentAdapters, mt5_tick
from desitraderpro.department_c.config import AGENTS, SUBAGENTS, DepartmentCSettings
from desitraderpro.department_c.engine import (
    A_CLUSTERS,
    MasterDecisionController,
    independent_weights,
)
from desitraderpro.department_c.features import MarketBuffer
from desitraderpro.department_c.model import MovementModel, cost_signature
from desitraderpro.department_c.mt5_reader import (
    NativeCaptureManager,
    NativeFrameCursor,
    capture_native_frames,
    native_market_source_ready,
    read_market,
)
from desitraderpro.department_c.service import DepartmentCService
from desitraderpro.department_c.store import DepartmentCStore, packed
from desitraderpro.worker import _stop_owned_terminal

NOW = 1795435200000


def tick(stamp=NOW, price=2502.4, account="fixture-account", session="fixture-session"):
    return {"account_id": account, "session_id": session, "symbol": "XAUUSD",
        "broker_symbol": "GOLD", "source": "MT5_MQL5_ON_TICK", "timestamp_ms": stamp,
        "received_at_ms": stamp, "sequence": stamp, "tick_ordinal": 1,
        "price": price, "bid": price-.025, "ask": price+.025, "spread": .05,
        "last": None, "quote_valid": True, "indicative": False}


def broker_bars(tf):
    seconds = {"M1": 60, "M5": 300, "M15": 900}[tf]
    minute = NOW//1000//seconds*seconds
    return {"timeframe": tf, "symbol": "GOLD", "source": "MT5_BROKER_OHLC",
        "provenance": "ACTUAL", "time_basis": "UTC", "bars": [{
            "time": minute-(40-i)*seconds, "open": 2494+i*.2,
            "high": 2494.35+i*.2, "low": 2493.85+i*.2, "close": 2494.2+i*.2,
            "tick_volume": 10, "real_volume": None} for i in range(41)]}


def inputs(now=NOW):
    agents = [{"key": key, "label": key, "action": "BUY",
               "details": {"confidence": 99, "entry": 9000, "stop": 8500, "tp1": 9500}}
              for key in A_CLUSTERS]
    original = {"ready": True, "agents": agents, "analyzed_at_ms": now,
                "provenance": {"source_symbol": "XAUUSDT", "captured_at_ms": now}}
    return {"department_a": {"status": "running", "original": original,
        "normalized_agents": [{"strategy": a["key"], "direction": a["action"], "evidence_score": 99} for a in agents],
        "original_signals": []},
        "department_b": {"status": "running", "original": {"ready": True, "score": 99,
            "provenance": {"captured_at_ms": now}}, "features": {}, "additional_features": {}},
        "binance": {"price": 2702.4, "timestamp_ms": now, "source_symbol": "XAUUSDT",
            "market_source": "binance_futures", "connected": True, "session_id": "binance-fixture"}}


def warmed(config=None):
    config = config or DepartmentCSettings(commission_price=0, slippage_price=0,
        confirmation_ms=0, processing_deadline_ms=2000, max_stop_atr=4)
    buffer = MarketBuffer()
    for second in range(61):
        stamp, price = NOW-(60-second)*1000, 2500+second*.04
        buffer.tick(tick(stamp, price))
        source = inputs(stamp)["binance"]
        source["price"] = price+200
        buffer.synchronize(source, config, stamp)
    for tf in ("M1", "M5", "M15"):
        buffer.import_bars(broker_bars(tf))
    return buffer, config


def test_registry_and_configuration_are_exact():
    assert len(AGENTS) == 12 and len(SUBAGENTS) == 18
    assert {parent for _, parent, _ in SUBAGENTS} == {key for key, _ in AGENTS}
    with pytest.raises(ValueError):
        DepartmentCSettings(automatic_execution=True)
    with pytest.raises(ValueError):
        DepartmentCSettings(weights={"department_a": 100})


@pytest.mark.parametrize('lead,allowed',[(250,True),(1200,False)])
def test_clock_lead_matches_native_tolerance_without_rewriting_prices_or_timestamps(tmp_path,lead,allowed):
    buffer,config=warmed()
    buffer.ticks[-1]['timestamp_ms']=NOW+lead
    source=inputs()
    source['binance']['timestamp_ms']=NOW+lead
    result=MasterDecisionController().evaluate(buffer,source,config,MovementModel(tmp_path),NOW)
    assert result['mt5']['timestamp_ms']==NOW+lead
    assert result['synchronization']['mt5_age_ms']==-lead
    assert result['synchronization']['available'] is allowed
    assert ('Stale or unavailable MT5 quote' in result['gates']) is not allowed


@pytest.mark.parametrize("key,parent,name", SUBAGENTS)
def test_each_subagent_can_be_disabled_without_contributing_a_vote(tmp_path, key, parent, name):
    buffer, config = warmed()
    config.subagent_enabled[key] = False
    result = MasterDecisionController().evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    subagent = next(row for row in result["subagents"] if row["key"] == key)
    agent = next(row for row in result["agents"] if row["key"] == parent)
    assert not subagent["enabled"] and subagent["validation"] == "DISABLED"
    assert not agent["available"] and agent["contribution"] == 0


def test_model_training_cancellation_does_not_activate_partial_models(tmp_path):
    model = MovementModel(tmp_path)
    cancel = threading.Event()
    cancel.set()
    result = model.train(SimpleNamespace(training_rows=lambda *args: []), "fixture",
                         DepartmentCSettings(), cancelled=cancel)
    assert result["status"] == "CANCELLED" and not model.models


def test_master_refs_use_mt5_and_all_agents_run(tmp_path):
    buffer, config = warmed()
    source = inputs()
    before = copy.deepcopy(source)
    result = MasterDecisionController().evaluate(buffer, source, config, MovementModel(tmp_path), NOW)
    assert len(result["agents"]) == 12 and len(result["subagents"]) == 18
    assert result["references"]["entry"] == buffer.ticks[-1]["ask"]
    assert 2490 < result["references"]["stop"] < result["references"]["entry"] < 2510
    assert result["references"]["targets"] and max(result["references"]["targets"]) < 2600
    assert result["synchronization"]["correlation"] > .99
    assert source == before
    assert result["execution_eligible"] is False
    assert all(f["probabilities"] is None for f in result["forecasts"].values())
    assert result["model_status"] == "MODEL NOT TRAINED"
    assert result["decision"].startswith(("VALID", "PREMIUM")), result["gates"]


def test_one_genuine_setup_is_not_published_repeatedly(tmp_path):
    buffer, config = warmed()
    controller = MasterDecisionController()
    first = controller.evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    assert first["published"]
    buffer.tick(tick(NOW+1000, 2502.44))
    source = inputs(NOW+1000)
    source["binance"]["price"] = 2702.44
    second = controller.evaluate(buffer, source, config, MovementModel(tmp_path), NOW+1000)
    assert not second["published"]
    assert second["active_signal"]["id"] == first["id"]
    assert not second["gates"]
    assert next(row for row in second["agents"] if row["key"] == "validation")["status"] == "PASSED"


def test_movement_variation_uses_collected_prices_and_rejects_gaps(tmp_path):
    buffer, config = warmed()
    result = MasterDecisionController().evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    forecast = result["forecasts"]["30"]
    assert forecast["favorable_variation_estimate"] > 0
    assert forecast["adverse_variation_estimate"] >= 0
    assert forecast["risk_estimate_method"] == "OBSERVED_MT5_ONE_SECOND_VARIATION_PROXY"
    assert forecast["probabilities"] is None
    buffer.ticks = type(buffer.ticks)([t for t in buffer.ticks if t["timestamp_ms"] < NOW-20000 or t["timestamp_ms"] > NOW-10000])
    assert not buffer.movement_variation()["available"]
    result = MasterDecisionController().evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    assert result["decision"] == "WAIT"
    assert result["forecasts"]["30"]["adverse_variation_estimate"] is None


def test_host_rejection_updates_validation_and_preserves_issued_setups(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    service.buffer, service.config = warmed()
    service.catalog[0]["status"] = "CONNECTED_READ_ONLY"
    monkeypatch.setattr(service.adapters, "read", inputs)
    monkeypatch.setattr("desitraderpro.department_c.service.time.time", lambda: NOW/1000)
    service._analyze()
    first = service.latest
    assert first["published"]
    key = tuple(first["setup_key"])
    assert key in service.controller.issued
    service.catalog[0]["status"] = "DISCONNECTED"
    service.last_signature = None
    service._analyze()
    assert service.latest["decision"] == "WAIT"
    validation = next(row for row in service.latest["agents"] if row["key"] == "validation")
    assert validation["status"] == "REJECTED"
    assert "Selected MT5 account is not connected" in validation["findings"]["master_gates"]
    assert key in service.controller.issued
    assert service.store.trace(service.latest["id"])["decision"]["published"] is False
    service.close()


def test_model_status_is_scoped_to_current_account_and_costs(tmp_path):
    service = service_fixture(tmp_path)
    service.model.models["different-account:30"] = {"calibrated": True, "cost_signature": cost_signature(service.config)}
    snapshot = service.snapshot()
    assert snapshot["training"]["status"] == "MODEL NOT TRAINED"
    assert snapshot["training"]["probabilities_verified"] is False
    service.close()


def test_only_one_concurrent_training_request_is_accepted(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    started, finish = threading.Event(), threading.Event()
    def blocked(*args):
        started.set()
        finish.wait(5)
        return {"status": "MODEL NOT TRAINED"}
    monkeypatch.setattr(service.model, "train", blocked)
    try:
        assert service.train("logistic_regression")["status"] == "RUNNING"
        assert started.wait(2)
        with pytest.raises(ValueError, match="already running"):
            service.train("lightgbm")
    finally:
        finish.set()
        service.close()


def test_read_only_reader_never_launches_or_authenticates_an_absent_terminal():
    class Stop:
        stopped = False
        def is_set(self):
            return self.stopped
        def wait(self, seconds):
            self.stopped = True
    stopping, output = Stop(), queue.Queue()
    read_market({"account_id": "fixture", "terminal_path": "TEST_ONLY_NOT_A_REAL_TERMINAL"},
        stopping, output, None, connector_factory=lambda: pytest.fail("Must not attach absent terminal"), running=lambda path: False)
    assert output.get()["payload"]["status"] == "EXISTING_TERMINAL_NOT_RUNNING"


def test_native_source_choice_does_not_flap_when_quotes_are_missing():
    health = {'status':'CONNECTED','last_error':None,'overflowed':False,
        'symbols':{'GOLD':{'tick_stream_active':False}}}
    assert native_market_source_ready(health)
    for state in ({'status':'STALE'}, {'overflowed':True}, {'last_error':'BRIDGE_BACKPRESSURE'}):
        assert not native_market_source_ready({**health, **state})
    # Source selection does not grant quote readiness; stale/absent quotes are
    # independently rejected by the controller's existing tests and gates.


def test_read_only_reader_uses_only_market_methods_and_expected_account(monkeypatch):
    calls, output = [], queue.Queue()
    stopping = threading.Event()
    class Connector:
        clock = SimpleNamespace(offset=7200, observe=lambda *args: None,
            fields=lambda stamp: {"time_msc": NOW, "broker_time_msc": stamp, "broker_utc_offset_seconds": 7200})
        mt5 = SimpleNamespace(shutdown=lambda: calls.append("release_api_attachment"),
            initialize=lambda **kwargs: calls.append(("initialize_existing", kwargs)) or True,
            symbol_select=lambda symbol, selected: calls.append(("market_subscription", symbol, selected)) or True,
            symbol_info_tick=lambda symbol: stopping.set() or SimpleNamespace(time_msc=NOW+7200000, bid=2500., ask=2500.2))
        def account(self, login, server):
            calls.append(("identity", login, server))
            return {"mode": "DEMO", "broker": "ISOLATED FIXTURE", "data_path": str(Path("ISOLATED FIXTURE").absolute().parent)}
        def candles(self, symbol, timeframe, count):
            calls.append(("broker_bars", timeframe, count))
            return broker_bars(timeframe)
    connection = {"account_id": "fixture-account", "terminal_path": "ISOLATED FIXTURE",
        "login": 123, "server": "TEST ONLY", "mode": "DEMO", "symbol": "GOLD"}
    monkeypatch.setattr("desitraderpro.department_c.mt5_reader.time.time", lambda: NOW/1000)
    read_market(connection, stopping, output, None, connector_factory=Connector, running=lambda path: True)
    events = list(output.queue)
    assert all(event["department_c_read_only"] for event in events)
    assert next(event for event in events if event["kind"] == "tick")["payload"]["source"] == "MT5_POLL_SNAPSHOT"
    assert [event["payload"]["timeframe"] for event in events if event["kind"] == "bars"] == ["M1", "M5", "M15"]
    assert calls[-1] == "release_api_attachment"
    assert calls[0][1]["portable"] is True and "login" not in calls[0][1]
    assert all(call[0] not in ("login", "order_send", "positions_get", "orders_get") for call in calls if isinstance(call, tuple))


def test_reader_rejects_a_different_mt5_data_directory():
    class Stop:
        stopped = False
        def is_set(self):
            return self.stopped
        def wait(self, seconds):
            self.stopped = True
    class Connector:
        mt5 = SimpleNamespace(initialize=lambda **kwargs: True, shutdown=lambda: None)
        def account(self, login, server):
            return {"mode": "DEMO", "data_path": "WRONG_ISOLATED_DIRECTORY"}
    output = queue.Queue()
    read_market({"account_id": "fixture", "terminal_path": "ISOLATED FIXTURE",
        "data_path": "EXPECTED_ISOLATED_DIRECTORY", "login": 123, "server": "TEST ONLY", "mode": "DEMO"},
        Stop(), output, None, connector_factory=Connector, running=lambda path: True)
    events = list(output.queue)
    assert all(event["kind"] == "state" for event in events)
    assert events[0]["payload"]["error"] == "EXISTING_MT5_DATA_DIRECTORY_MISMATCH"


def test_department_c_reader_keeps_the_market_terminal_during_worker_recovery():
    process = Mock()
    process.poll.return_value = None
    _stop_owned_terminal(process, preserve=True)
    process.terminate.assert_not_called()
    _stop_owned_terminal(process)
    process.terminate.assert_called_once()


def test_stale_read_only_api_attachment_is_released_without_trading(monkeypatch):
    elapsed = [0.]
    stopping = threading.Event()
    calls, output = [], queue.Queue()
    class Connector:
        clock = SimpleNamespace(offset=None)
        mt5 = SimpleNamespace(initialize=lambda **kwargs: True,
            symbol_select=lambda *args: True, shutdown=lambda: calls.append("released"))
        def account(self, *args):
            return {"mode": "DEMO", "broker": "ISOLATED FIXTURE", "data_path": str(Path("ISOLATED FIXTURE").absolute().parent)}
        def no_quote(self, *args):
            elapsed[0] += 11
            stopping.set()
            return None
        def __init__(self):
            self.mt5.symbol_info_tick = self.no_quote
    monkeypatch.setattr("desitraderpro.department_c.mt5_reader.time.monotonic", lambda: elapsed[0])
    read_market({"account_id": "fixture", "terminal_path": "ISOLATED FIXTURE",
        "login": 123, "server": "TEST ONLY", "mode": "DEMO", "symbol": "GOLD"},
        stopping, output, None, connector_factory=Connector, running=lambda path: True)
    events = list(output.queue)
    assert calls == ["released"]
    assert any(event["payload"].get("error") == "READ_ONLY_QUOTES_STALE_REATTACH" for event in events)
    assert all(event["kind"] == "state" for event in events)


def test_department_c_never_mixes_independent_reader_and_bridge_ticks(tmp_path):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(shutdown=lambda: None)
    event = {"kind": "tick", "account_id": "fixture-account", "payload": {}}
    service.submit(event)
    assert service.events.empty()
    service.submit({**event, "department_c_read_only": True})
    assert service.events.qsize() == 1
    service.close()


def test_department_c_prefers_verified_native_input_and_never_mixes_sequences(tmp_path):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda:None)
    native = {'kind':'tick','account_id':'fixture-account','payload':{},'department_c_native_direct':True}
    reader = {**native,'department_c_read_only':True,'department_c_native_direct':False}
    try:
        binding = {'market_interface':'NATIVE_MQL5_READ_ONLY'}
        service._select_market_source(binding)
        service.reader.select.assert_called_once_with(None)
        assert service._accept_market_event(native) and not service._accept_market_event(reader)
        service.submit(native)
        service.submit(reader)
        assert service.events.qsize()==1
        service._select_market_source({'market_interface':'EXISTING_LOGGED_IN_MT5_MARKET_DATA_ONLY'})
        assert not service._accept_market_event(native) and service._accept_market_event(reader)
        assert service.controller.active_signal is None
    finally:
        service.close()


def test_department_c_reuses_bound_account_worker_without_second_attachment(tmp_path, monkeypatch):
    from desitraderpro.department_c.mt5_reader import WORKER_MARKET_INTERFACE

    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda: None)
    monkeypatch.setattr("desitraderpro.department_c.service.time.time", lambda: NOW/1000)
    binding = dict(account_id="fixture-account", worker_session_id="current",
                   market_interface=WORKER_MARKET_INTERFACE)
    event = dict(kind="tick", account_id=binding["account_id"], session_id="current",
                 payload=dict(symbol="GOLD", time_msc=NOW, sequence=1, bid=2500,
                              ask=2500.1, source="MT5_POLL_SNAPSHOT"))
    try:
        service._select_market_source(binding)
        service.reader.select.assert_called_once_with(None)
        service.submit({**event, "session_id": "old"})
        service.submit({**event, "account_id": "other-account"})
        service.submit({**event, "department_c_read_only": True})
        assert service.events.empty()
        service.submit(event)
        assert service.live_snapshot()["quote"]["session_id"] == "current"
        assert service._drain_market_events() == 1
        assert service.snapshot()["read_only_feed"]["interface"] == WORKER_MARKET_INTERFACE
        service._select_market_source({**binding, "worker_session_id": "replacement"})
        assert service.live_snapshot()["quote"] == {}
        service.submit(event)
        assert service.events.empty()
    finally:
        service.close()


def test_worker_quote_covers_native_capture_gap_without_resetting_department_c(tmp_path, monkeypatch):
    from desitraderpro.department_c.mt5_reader import WORKER_MARKET_INTERFACE

    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda: None)
    clock = [NOW]
    monkeypatch.setattr("desitraderpro.department_c.service.time.time", lambda: clock[0] / 1000)
    binding = dict(account_id="fixture-account", worker_session_id="current", symbol="GOLD")
    native = {**binding, "market_interface": "NATIVE_MQL5_READ_ONLY", "native_session_id": "current"}

    def quote(stamp, source, sequence):
        return dict(kind="tick", account_id="fixture-account", session_id="current",
                    payload=dict(symbol="GOLD", time_msc=stamp, sequence=sequence, bid=2500,
                                 ask=2500.1, source=source))

    try:
        service._select_market_source(native)
        service.submit({**quote(NOW, "MT5_MQL5_COPY_TICKS", 200), "department_c_native_direct": True})
        assert service.live_snapshot()["quote"]["transport"] == "NATIVE_CAPTURE"

        clock[0] += 4000
        assert service.live_snapshot()["status"] == "FEED_STALE"
        current = quote(clock[0], "MT5_POLL_SNAPSHOT", 1)
        service.submit({**current, "session_id": "previous-login"})
        assert service.live_snapshot()["status"] == "FEED_STALE"
        # A slow unified journal operation must not stop the live quote path.
        with service.live_lock:
            submitter = threading.Thread(target=service.submit, args=(current,))
            submitter.start()
            submitter.join(timeout=2)
            assert not submitter.is_alive()
        assert service.live_snapshot()["status"] == "PRICE_SYNCED"
        assert service.live_snapshot()["quote"]["transport"] == "MT5_WORKER"

        # Bridge recovery can deliver a queued snapshot with an older timestamp
        # or a separate sequence number for the same quote.
        for stamp in (NOW + 1000, clock[0]):
            service.submit({**quote(stamp, "MT5_MQL5_COPY_TICKS", 500), "department_c_native_direct": True})
        assert service.live_snapshot()["quote"]["transport"] == "MT5_WORKER"
        service._select_market_source({**binding, "market_interface": WORKER_MARKET_INTERFACE})
        assert service.live_snapshot()["quote"]["timestamp_ms"] == clock[0]
        service._select_market_source({**native, "native_session_id": "replacement", "worker_session_id": "replacement"})
        assert not service.live_snapshot()["quote"]
    finally:
        service.close()


def test_current_worker_snapshot_refreshes_only_the_quote_for_verified_session(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda: None)
    monkeypatch.setattr("desitraderpro.department_c.service.time.time", lambda: NOW / 1000)
    service._select_market_source({
        "account_id": "fixture-account", "symbol": "GOLD", "worker_session_id": "current",
        "native_session_id": "current", "market_interface": "NATIVE_MQL5_READ_ONLY",
    })
    quote = {
        "kind": "tick", "account_id": "fixture-account", "session_id": "current",
        "department_c_quote_only": True,
        "payload": {"symbol": "GOLD", "time_msc": NOW, "bid": 2500, "ask": 2500.1,
                    "source": "MT5_POLL_SNAPSHOT"},
    }
    try:
        service.submit({**quote, "session_id": "previous-login"})
        service.submit({**quote, "payload": {**quote["payload"], "time_msc": NOW - 3100}})
        service.submit({**quote, "payload": {**quote["payload"], "ask": 2500}})
        assert not service.live_quote

        service.submit(quote)
        assert service.live_snapshot()["status"] == "PRICE_SYNCED"
        assert service.live_quote["transport"] == "MT5_WORKER_SNAPSHOT"
        assert service.live_quote["timestamp_ms"] == NOW
        assert service.events.empty()

        collected = {**quote, "department_c_quote_only": False, "department_c_native_direct": True,
                     "arrival_monotonic_ns": 1,
                     "payload": {**quote["payload"], "time_msc": NOW - 100,
                                 "source": "MT5_MQL5_COPY_TICKS", "sequence": 12}}
        service.submit(collected)
        assert service.live_quote["timestamp_ms"] == NOW
        assert service.live_quote["transport"] == "MT5_WORKER_SNAPSHOT"
        assert service.events.get_nowait()[0] == collected
    finally:
        service.close()


def test_incomplete_native_quote_cannot_replace_a_fresh_mt5_snapshot(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda: None)
    monkeypatch.setattr("desitraderpro.department_c.service.time.time", lambda: NOW / 1000)
    service._select_market_source({
        "account_id": "fixture-account", "symbol": "GOLD", "worker_session_id": "current",
        "native_session_id": "current", "market_interface": "NATIVE_MQL5_READ_ONLY",
    })
    snapshot = dict(kind="tick", account_id="fixture-account", session_id="current",
                    department_c_quote_only=True,
                    payload={"symbol": "GOLD", "time_msc": NOW - 100, "bid": 2500, "ask": 2500.1,
                             "source": "MT5_POLL_SNAPSHOT"})
    native = {**snapshot, "department_c_quote_only": False, "department_c_native_direct": True}
    future = {**native, "payload": {**native["payload"], "time_msc": NOW + 1001, "source": "MT5_MQL5_ON_TICK"}}
    incomplete = {**native, "payload": {**native["payload"], "time_msc": NOW, "ask": None,
                                       "source": "MT5_MQL5_ON_TICK"}}
    try:
        service.submit(future)
        assert not service.live_quote
        service.submit(snapshot)
        service.submit(incomplete)
        assert service.live_snapshot()["status"] == "PRICE_SYNCED"
        assert service.live_quote["timestamp_ms"] == NOW - 100
        assert service.live_quote["transport"] == "MT5_WORKER_SNAPSHOT"
        assert service.events.get_nowait()[0]["payload"] == incomplete["payload"]
    finally:
        service.close()


def test_shared_native_capture_routes_both_brokers_and_replaces_only_changed_sessions():
    bindings = {aid: {'account_id': aid, 'market_interface': 'NATIVE_MQL5_READ_ONLY',
                      'native_session_id': aid+'-session'} for aid in ('XM-fixture', 'Vantage-fixture')}
    created, observed, submitted = [], [], []
    def factory(callback):
        reader = SimpleNamespace(select=Mock(), shutdown=Mock(), callback=callback)
        created.append(reader)
        return reader
    manager = NativeCaptureManager(lambda: bindings, submitted.append, observed.append, factory)
    try:
        manager.refresh()
        assert len(created) == 2
        for aid, reader in manager.readers.items():
            event = {'kind': 'tick', 'account_id': aid, 'payload': {'fixture': True}}
            reader.callback(event)
            assert observed[-1] is event and submitted[-1] is event
        first, second = created
        bindings['XM-fixture'] = {**bindings['XM-fixture'], 'native_session_id': 'new-XM-fixture'}
        manager.refresh()
        assert len(created) == 2
        first.select.assert_called_with(bindings['XM-fixture'])
        second.shutdown.assert_not_called()
        del bindings['XM-fixture']
        manager.refresh()
        first.shutdown.assert_called_once()
        assert list(manager.readers) == ['Vantage-fixture']
        bindings['Vantage-fixture']['market_interface'] = 'EXISTING_LOGGED_IN_MT5_MARKET_DATA_ONLY'
        manager.refresh()
        second.shutdown.assert_called_once()
        assert not manager.readers
    finally:
        manager.close()
    manager._event({'kind':'tick','payload':{}})
    assert len(observed) == 2 and len(submitted) == 2


def test_shared_native_capture_never_starts_api_reader_or_unverified_session():
    factory = Mock()
    manager = NativeCaptureManager(lambda: {
        'wrong-account': {'account_id':'different', 'native_session_id':'fixture', 'market_interface':'NATIVE_MQL5_READ_ONLY'},
        'no-session': {'account_id':'no-session','market_interface':'NATIVE_MQL5_READ_ONLY'},
        'api': {'account_id':'api','market_interface':'EXISTING_LOGGED_IN_MT5_MARKET_DATA_ONLY'}
    }, Mock(), Mock(), factory)
    manager.refresh()
    factory.assert_not_called()
    manager.close()


def test_shared_native_capture_stalled_xm_does_not_block_vantage(monkeypatch):
    xm_waiting, vantage_delivered = threading.Event(), threading.Event()
    def capture(binding, stopping, submit):
        if binding['account_id'] == 'XM-fixture':
            xm_waiting.set()
            stopping.wait(3)
        else:
            assert xm_waiting.wait(1)
            submit({'kind':'tick','account_id':'Vantage-fixture','payload':{}})
            stopping.wait(3)
    monkeypatch.setattr('desitraderpro.department_c.mt5_reader.read_native_market',capture)
    bindings = {aid: {'account_id':aid,'native_session_id':'fixture-session',
                     'market_interface':'NATIVE_MQL5_READ_ONLY'} for aid in ('XM-fixture','Vantage-fixture')}
    manager = NativeCaptureManager(lambda:bindings, lambda event:vantage_delivered.set(), Mock())
    try:
        manager.start()
        assert vantage_delivered.wait(1)
        assert xm_waiting.is_set()
    finally:
        manager.close()
    assert not manager.readers and not manager.thread.is_alive()


def test_direct_native_events_cannot_mix_with_c_api_fallback(tmp_path):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(shutdown=lambda:None)
    try:
        service.submit({'kind':'tick','account_id':'fixture-account','payload':{},
                        'department_c_read_only':True,'department_c_native_direct':True})
        assert service.events.empty()
    finally:
        service.close()


def native_capture_fixture(tmp_path):
    root = tmp_path/'managed-fixture'
    preset = root/'MQL5/Presets/DESITRADERPROEA/collector.set'
    preset.parent.mkdir(parents=True)
    values = {'AccountId':'fixture-account','SessionId':'fixture-native-session','BridgeToken':'TEST_ONLY_TOKEN',
        'ExpectedLogin':'123','ExpectedServer':'TEST_ONLY_SERVER','SymbolsCsv':'GOLD,BTCUSD'}
    preset.write_text('\n'.join(f'{key}={value}' for key,value in values.items()),encoding='utf-16')
    directory = root/'MQL5/Files/DESITRADERPROEA/fixture-native-session'
    directory.mkdir(parents=True)
    (directory/'acknowledgement.txt').write_text('ACK|TEST_ONLY_TOKEN|fixture-account|fixture-native-session|1\n')
    clock = f'CLOCK|TEST_ONLY_TOKEN|fixture-account|fixture-native-session|{NOW//1000+7200}|{NOW//1000}\n'
    frame = f'COPYTICK3|TEST_ONLY_TOKEN|fixture-account|fixture-native-session|GOLD|5|{NOW+7200000}|2500.10|2500.30|0|0|2|0|{NOW//1000+7200}|{NOW}|1\n'
    (directory/'events-000000.bin').write_text(clock+frame,encoding='utf-8')
    return {'account_id':'fixture-account','native_session_id':'fixture-native-session','data_path':str(root),
        'login':123,'server':'TEST_ONLY_SERVER','symbol':'GOLD'}, directory, clock, frame


def test_native_capture_reads_actual_fresh_frames_without_api_or_historical_replay(tmp_path):
    connection, directory, clock, frame = native_capture_fixture(tmp_path)
    # A long historical prefix must not hold up the latest authentic frame.
    (directory/'events-000000.bin').write_text('OLD_IGNORED_FIXTURE\n'*20000+clock+frame)
    rows, previous = capture_native_frames(connection,{},NOW+100)
    assert len(rows)==1 and rows[0]['time_msc']==NOW
    assert rows[0]['broker_time_msc']==NOW+7200000
    assert rows[0]['bid']=='2500.10' and rows[0]['ask']=='2500.30'
    assert rows[0]['sequence']==5 and rows[0]['tick_ordinal']==1
    assert rows[0]['source']=='MT5_MQL5_COPY_TICKS'
    assert capture_native_frames(connection,previous,NOW+150)[0]==[]


def test_native_cursor_consumes_only_appended_complete_frames_across_rotation(tmp_path):
    connection, directory, _, frame = native_capture_fixture(tmp_path)
    path = directory/'events-000000.bin'
    cursor = NativeFrameCursor()
    rows, previous = capture_native_frames(connection, {}, NOW+100, cursor=cursor)
    assert [row['sequence'] for row in rows] == [5]
    assert cursor.offset == path.stat().st_size
    initial_offset = cursor.offset

    def next_frame(sequence, elapsed):
        return frame.replace('|GOLD|5|', f'|GOLD|{sequence}|').replace(
            str(NOW+7200000), str(NOW+7200000+elapsed)).encode()

    data = next_frame(6, 150)
    with path.open('ab') as stream:
        stream.write(data[:-4])
    assert capture_native_frames(connection, previous, NOW+200, cursor=cursor)[0] == []
    assert cursor.offset == initial_offset
    with path.open('ab') as stream:
        stream.write(data[-4:] + data)
    rows, previous = capture_native_frames(connection, previous, NOW+250, cursor=cursor)
    assert [(row['sequence'], row['time_msc']) for row in rows] == [(6, NOW+150)]
    assert cursor.offset == path.stat().st_size
    assert capture_native_frames(connection, previous, NOW+260, cursor=cursor)[0] == []

    rotated = directory/'events-000001.bin'
    rotated.write_bytes(next_frame(7, 250))
    rows, previous = capture_native_frames(connection, previous, NOW+300, cursor=cursor)
    assert [row['sequence'] for row in rows] == [7]
    rotated.write_bytes(next_frame(7, 250) + next_frame(8, 300))
    rows, previous = capture_native_frames(connection, previous, NOW+400, cursor=cursor)
    assert [row['sequence'] for row in rows] == [8]
    rotated.write_bytes(next_frame(9, 350))
    rows, _ = capture_native_frames(connection, previous, NOW+450, cursor=cursor)
    assert [row['sequence'] for row in rows] == [9]


def test_native_cursor_requires_live_verified_clock_after_cached_clock_expires(tmp_path):
    connection, directory, clock, frame = native_capture_fixture(tmp_path)
    path = directory/'events-000000.bin'
    cursor = NativeFrameCursor()
    _, previous = capture_native_frames(connection, {}, NOW, cursor=cursor)
    current = frame.replace('|GOLD|5|', '|GOLD|6|').replace(str(NOW+7200000), str(NOW+7261000))
    invalid_clock = clock.replace(str(NOW//1000+7200), 'INVALID')
    with path.open('a', encoding='utf-8') as stream:
        stream.write(clock + invalid_clock + current)
    rows, previous = capture_native_frames(connection, previous, NOW+61000, cursor=cursor)
    assert not rows
    assert previous[('__clock','at')] == NOW
    fresh_clock = clock.replace(str(NOW//1000+7200), str(NOW//1000+7261)).replace(
        f'|{NOW//1000}\n', f'|{NOW//1000+61}\n')
    with path.open('a', encoding='utf-8') as stream:
        stream.write(fresh_clock)
    rows, previous = capture_native_frames(connection, previous, NOW+61200, cursor=cursor)
    assert [(row['sequence'], row['time_msc']) for row in rows] == [(6, NOW+61000)]
    assert previous[('__clock','at')] == NOW+61000


def test_native_capture_rejects_wrong_authentication_or_account_identity(tmp_path):
    connection, directory, _, _ = native_capture_fixture(tmp_path)
    with pytest.raises(ValueError,match='IDENTITY_MISMATCH'):
        capture_native_frames({**connection,'login':999},{},NOW)
    (directory/'acknowledgement.txt').write_text('ACK|WRONG_TOKEN|fixture-account|fixture-native-session|1\n')
    with pytest.raises(ValueError,match='ACK_UNVERIFIED'):
        capture_native_frames(connection,{},NOW)


def test_native_capture_never_retimestamps_stale_or_incomplete_quotes(tmp_path):
    connection, directory, clock, frame = native_capture_fixture(tmp_path)
    stale = frame.replace(str(NOW+7200000),str(NOW+7200000-10000))
    (directory/'events-000000.bin').write_text(clock+stale)
    assert capture_native_frames(connection,{},NOW)[0]==[]
    (directory/'events-000000.bin').write_text(clock+frame.rstrip('\n'))
    assert capture_native_frames(connection,{},NOW)[0]==[]


def test_native_quote_uses_verified_session_clock_when_separate_clock_is_outside_tail(tmp_path):
    connection,directory,clock,frame = native_capture_fixture(tmp_path)
    _,previous = capture_native_frames(connection,{},NOW)
    current = frame.replace('|GOLD|5|','|GOLD|6|').replace(str(NOW+7200000),str(NOW+7200000+200))
    (directory/'events-000000.bin').write_text(current)
    rows,_ = capture_native_frames(connection,previous,NOW+300)
    assert rows[0]['time_msc']==NOW+200 and rows[0]['broker_utc_offset_seconds']==7200
    assert capture_native_frames(connection,{},NOW+300)[0]==[]
    for old in (20000,900000,3600000):
        stale = current.replace(str(NOW+7200000+200),str(NOW+7200000-old))
        (directory/'events-000000.bin').write_text(stale)
        assert capture_native_frames(connection,previous,NOW)[0]==[]


def test_native_session_change_invalidates_the_previous_price_and_decision(tmp_path):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(),shutdown=lambda:None)
    service.native_feed_selected = True
    service.reader_binding = {'market_interface':'NATIVE_MQL5_READ_ONLY','native_session_id':'OLD_FIXTURE'}
    service.latest = {'decision':'VALID BUY'}
    service.buffer.tick(tick())
    try:
        service._select_market_source({'market_interface':'NATIVE_MQL5_READ_ONLY','native_session_id':'NEW_FIXTURE'})
        assert not service.latest and not service.buffer.ticks
        assert not service._accept_market_event({'kind':'tick','department_c_native_direct':True,'session_id':'OLD_FIXTURE'})
        assert service.status == 'AWAITING_LIVE_MT5'
    finally:
        service.close()


def test_department_c_drains_observation_burst_before_analysis(tmp_path,monkeypatch):
    service=service_fixture(tmp_path)
    monkeypatch.setattr('desitraderpro.department_c.service.time.time',lambda:(NOW+200)/1000)
    try:
        for i in range(1200):
            service.submit({'account_id':'fixture-account','session_id':'SIMULATED', 'kind':'tick',
                'payload':{'symbol':'GOLD','time_msc':NOW+i,'sequence':i+1,'bid':2500+i/1000,
                           'ask':2500.1+i/1000,'source':'MT5_MQL5_COPY_TICKS'}})
        assert service._drain_market_events()==1200
        assert service.events.empty() and service.processed==1200
        assert service.buffer.ticks[-1]['timestamp_ms']==NOW+1199
        service._analyze()
        assert service.latest['mt5']['timestamp_ms']==NOW+1199
        assert service.latest['execution_eligible'] is False
    finally:
        service.close()


def test_department_c_consumes_observations_arriving_during_drain(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    monkeypatch.setattr('desitraderpro.department_c.service.time.time', lambda: NOW/1000)
    def event(sequence):
        return {'account_id':'fixture-account','session_id':'SIMULATED','kind':'tick',
            'payload':{'symbol':'GOLD','time_msc':NOW+sequence,'sequence':sequence,
                'bid':2500+sequence/1000,'ask':2500.1+sequence/1000,'source':'MT5_MQL5_COPY_TICKS'}}
    original = service._tick
    def ingest(value, received):
        original(value, received)
        if value['payload']['sequence'] == 1:
            service.submit(event(2))
    monkeypatch.setattr(service, '_tick', ingest)
    try:
        service.submit(event(1))
        assert service._drain_market_events() == 2
        assert service.events.empty() and service.events.unfinished_tasks == 0
        service._analyze()
        assert service.latest['mt5']['timestamp_ms'] == NOW+2
    finally:
        service.close()


def test_department_c_does_not_attach_from_a_previous_connected_status(tmp_path):
    app = create_app(tmp_path, start_workers=True)
    service = app.state.department_c
    try:
        # No current supervisor exists yet; an old persisted account must not
        # let MT5 initialize launch a terminal during broker collector startup.
        assert service.read_only_binding('fixture-account') is None
    finally:
        service.close()
        app.state.market_cache.close()


def test_slow_performance_history_never_blocks_price_draining(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    blocked, release, consumed = threading.Event(), threading.Event(), threading.Event()
    def performance():
        blocked.set()
        release.wait(3)
        return {}
    original = service._tick
    def ingest(event, received):
        original(event, received)
        consumed.set()
    monkeypatch.setattr(service.store, 'performance', performance)
    monkeypatch.setattr(service, '_monitor', lambda: None)
    monkeypatch.setattr(service, '_analyze', lambda: None)
    monkeypatch.setattr(service, '_tick', ingest)
    try:
        service.start()
        assert blocked.wait(1)
        service.submit({'account_id':'fixture-account','session_id':'SIMULATED','kind':'tick',
            'payload':{'symbol':'GOLD','time_msc':NOW,'sequence':1,'bid':2500,'ask':2500.1,
                'source':'MT5_MQL5_COPY_TICKS'}})
        assert consumed.wait(1)
        assert service.processed == 1 and not release.is_set()
    finally:
        release.set()
        service.close()


def test_slow_catalog_refresh_never_blocks_price_draining(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    blocked, release, consumed = threading.Event(), threading.Event(), threading.Event()
    catalog = copy.deepcopy(service.catalog)
    def refresh():
        blocked.set()
        release.wait(3)
        return catalog
    original = service._tick
    def ingest(event, received):
        original(event, received)
        consumed.set()
    monkeypatch.setattr(service, 'catalog_reader', refresh)
    monkeypatch.setattr(service, '_monitor', lambda: None)
    monkeypatch.setattr(service, '_analyze', lambda: None)
    monkeypatch.setattr(service, '_tick', ingest)
    try:
        service.start()
        assert blocked.wait(1)
        service.submit({'account_id':'fixture-account','session_id':'SIMULATED','kind':'tick',
            'payload':{'symbol':'GOLD','time_msc':NOW,'sequence':1,'bid':2500,'ask':2500.1,
                'source':'MT5_MQL5_COPY_TICKS'}})
        assert consumed.wait(1) and not release.is_set()
        assert service.processed == 1
    finally:
        release.set()
        service.close()


def test_state_delivery_does_not_read_the_catalog_synchronously(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    reader = Mock(side_effect=AssertionError('A metadata read must not run in the input drain'))
    monkeypatch.setattr(service, 'catalog_reader', reader)
    try:
        service.submit({'account_id':'fixture-account','kind':'state','payload':{'status':'CONNECTED_READ_ONLY'}})
        assert service._drain_market_events() == 1
        reader.assert_not_called()
        assert service.events.empty()
    finally:
        service.close()


def test_observed_future_moves_are_retained_when_costs_are_unknown(tmp_path):
    service = service_fixture(tmp_path)
    buffer, config = warmed()
    config.commission_price = None
    service.buffer, service.config = buffer, config
    decision = service.controller.evaluate(buffer, inputs(), config, service.model, NOW)
    decision["outcome_threshold"] = .3
    service.store.decision(decision, inputs())
    service.pending_outcomes[decision["id"]] = {"decision": decision, "completed": set(),
        "maximum": 0., "minimum": 0., "previous_at": NOW, "gap": False}
    for second in range(1, 16):
        service._outcomes(tick(NOW+second*1000, 2502.4+second*.03))
    service.store.commit()
    outcome = service.store.trace(decision["id"])["outcomes"]["15"]
    assert outcome["state"] == "OBSERVED_UNLABELLED_COSTS"
    assert outcome["movement"] > 0 and outcome["label"] is None
    service.close()


@pytest.mark.parametrize("bad", ["stale_mt5", "stale_binance", "unknown_costs",
                                  "wide_spread", "missing_bid", "wrong_source", "basis_jump"])
def test_hard_gates_override_a_high_score(tmp_path, bad):
    buffer, config = warmed()
    source = inputs()
    if bad == "stale_mt5":
        buffer.ticks[-1]["timestamp_ms"] -= 20000
    elif bad == "stale_binance":
        source["binance"]["timestamp_ms"] -= 20000
    elif bad == "unknown_costs":
        config.commission_price = None
    elif bad == "wide_spread":
        buffer.ticks[-1]["spread"] = 20
    elif bad == "missing_bid":
        buffer.ticks[-1].update(bid=None, quote_valid=False, indicative=True)
    elif bad == "wrong_source":
        source["binance"]["market_source"] = "hyperliquid"
    elif bad == "basis_jump":
        source["binance"]["price"] += 100
    result = MasterDecisionController().evaluate(buffer, source, config, MovementModel(tmp_path), NOW)
    if bad in ('stale_binance','unknown_costs','wrong_source','basis_jump'):
        assert result['decision']=='VALID BUY' and result['score_gate_used'] is False
        if bad=='unknown_costs':
            assert result['training_eligible'] is False
    else:
        assert result["decision"] == "WAIT" and result["gates"]


@pytest.mark.parametrize("context", ["opposing_departments", "both_opposite_to_mt5", "signals_unavailable"])
def test_independent_mt5_setup_does_not_require_a_b_signal_agreement(tmp_path, context):
    buffer, config = warmed()
    source = inputs()
    if context == "opposing_departments":
        source["department_b"]["original"]["score"] = -99
    elif context == "both_opposite_to_mt5":
        for row in source["department_a"]["normalized_agents"]:
            row["direction"] = "SELL"
        source["department_b"]["original"]["score"] = -99
    else:
        source["department_a"]["status"] = "unavailable"
        source["department_b"]["status"] = "unavailable"
    before = copy.deepcopy(source)
    result = MasterDecisionController().evaluate(buffer, source, config, MovementModel(tmp_path), NOW)
    assert result["direction"] == 1
    assert result["decision"].endswith("BUY") and result["decision"].startswith(("VALID", "PREMIUM")), result["gates"]
    assert not result["gates"]
    assert result["local_mt5_score"] >= 80
    assert result["upstream_signal_agreement_required"] is False
    assert result["synchronization_scope"] == "PRICES_AND_RELATIVE_RETURNS_ONLY"
    assert source == before


def test_legacy_weights_cannot_make_a_b_agreement_mandatory(tmp_path):
    buffer, config = warmed()
    config.weights = {"department_a": 20, "department_b": 25, "technical": 15,
                      "price_action": 15, "prediction": 15, "quality_regime": 10}
    source = inputs()
    source["department_a"]["status"] = source["department_b"]["status"] = "unavailable"
    result = MasterDecisionController().evaluate(buffer, source, config, MovementModel(tmp_path), NOW)
    assert result["decision"].endswith("BUY") and not result["gates"]
    assert sum(independent_weights(config.weights).values()) == pytest.approx(100)
    assert result["score"] == pytest.approx(result["local_mt5_score"])
    assert result["score"] >= 80


def test_a_b_buy_signals_cannot_flip_an_mt5_sell_candidate(tmp_path, monkeypatch):
    buffer, config = warmed()
    technical = buffer.technical()
    technical["change_5s"] = -.4
    technical["change_15s"] = -.8
    technical["timeframes"]["M1"].update(momentum=-1, structure=-1, body_ratio=-.8, breakout=-1, sweep=0)
    technical["timeframes"]["M5"]["momentum"] = 0
    technical["timeframes"]["M15"]["momentum"] = 0
    monkeypatch.setattr(buffer, "technical", lambda: technical)
    result = MasterDecisionController().evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    assert result["direction"] == -1
    assert result["score_components"]["department_a"]["points"] == 0
    assert result["score_components"]["department_b"]["points"] == 0
    assert "BUY" not in result["decision"]


def test_upstream_signals_cannot_create_a_setup_without_local_evidence(tmp_path, monkeypatch):
    buffer, config = warmed()
    technical = buffer.technical()
    technical.update(change_5s=0, change_15s=0)
    technical["timeframes"]["M1"].update(momentum=0, structure=0, bos=0, body_ratio=0, breakout=0, sweep=0)
    monkeypatch.setattr(buffer, "technical", lambda: technical)
    result = MasterDecisionController().evaluate(buffer, inputs(), config, MovementModel(tmp_path), NOW)
    assert result["direction"] == 0
    assert not result["published"]
    assert not result["decision"].startswith(("VALID", "PREMIUM"))


def test_timestamp_regression_and_account_change_reset_mapping():
    buffer, config = warmed()
    assert not buffer.tick(tick(NOW-1))
    assert buffer.regressions == 1
    buffer.tick(tick(NOW+1, account="second-account"))
    assert len(buffer.ticks) == 1 and not buffer.pairs
    assert not buffer.synchronize(inputs()["binance"], config, NOW+1)["available"]


def test_no_quote_fields_are_fabricated():
    event = {"kind": "tick", "account_id": "fixture", "session_id": "isolated",
        "payload": {"symbol": "GOLD", "last": 2000, "time_msc": NOW, "source": "MT5_POLL_SNAPSHOT"}}
    normalized = mt5_tick(event, {"symbol": "GOLD", "available": True}, NOW)
    assert normalized["price"] == 2000
    assert normalized["bid"] is normalized["ask"] is normalized["spread"] is None
    assert normalized["indicative"]
    event["payload"]["source"] = "BINANCE"
    assert mt5_tick(event, {"symbol": "GOLD", "available": True}, NOW) is None


def test_actual_bar_provenance_and_gap_are_required():
    buffer = MarketBuffer()
    buffer.tick(tick())
    bars = broker_bars("M1")
    bars["source"] = "SYNTHETIC_FIXTURE"
    assert buffer.import_bars(bars) == 0
    bars["source"] = "MT5_BROKER_OHLC"
    bars["bars"] = bars["bars"][:-5]
    assert buffer.import_bars(bars) > 0
    assert not buffer.technical()["available"]


def test_actual_current_bar_stays_forming_after_a_broker_import():
    buffer, _ = warmed()
    assert buffer.technical()["timeframes"]["M1"]["partial_bar"] is True
    current = max(buffer.bars["M1"])
    assert buffer.bars["M1"][current]["partial"]
    assert not buffer.bars["M1"][current-60]["partial"]


def test_read_only_adapters_preserve_all_original_findings():
    source = inputs()
    a = SimpleNamespace(condition=threading.Condition(), latest={"XAUUSD": source["department_a"]["original"]},
        state="running", history=[{"id": "fixture-original", "symbol": "XAUUSD", "entry": 9000}])
    b = SimpleNamespace(scalping=a, _condition=threading.Condition(), state="running", inputs={},
        latest={"symbols": {"XAUUSD": source["department_b"]["original"]}})
    read = DepartmentAdapters(b).read()
    read["department_a"]["original"]["agents"][0]["action"] = "SELL"
    assert a.latest["XAUUSD"]["agents"][0]["action"] == "BUY"
    assert len(read["department_a"]["normalized_agents"]) == 9
    assert read["department_a"]["original_signals"][0]["entry"] == 9000


def service_fixture(tmp_path):
    source = inputs()
    a = SimpleNamespace(condition=threading.Condition(), latest={"XAUUSD": source["department_a"]["original"]}, state="running", history=[])
    b = SimpleNamespace(scalping=a, _condition=threading.Condition(), state="running", inputs={}, latest={"symbols": {"XAUUSD": source["department_b"]["original"]}})
    return DepartmentCService(tmp_path, b, lambda: [{"id": "fixture-account", "mapping": {"symbol": "GOLD", "available": True}}], lambda *args: [])


def test_forward_outcomes_require_actual_matching_mt5_horizons(tmp_path):
    service = service_fixture(tmp_path)
    buffer, config = warmed()
    service.buffer, service.config = buffer, config
    result = service.controller.evaluate(buffer, inputs(), config, service.model, NOW)
    result["outcome_threshold"] = .3
    service.store.decision(result, inputs())
    service.pending_outcomes[result["id"]] = {"decision": result, "completed": set(),
        "maximum": 0., "minimum": 0., "previous_at": NOW, "gap": False}
    for second in range(1, 61):
        service._outcomes(tick(NOW+second*1000, 2502.4+second*.03))
    service.store.commit()
    trace = service.store.trace(result["id"])
    assert set(trace["outcomes"]) == {"15", "30", "60"}
    assert all(row["state"] == "COMPLETE" for row in trace["outcomes"].values())
    assert all(row["source"] == "ACTUAL_FUTURE_MT5_XAUUSD" for row in trace["outcomes"].values())
    assert not service.pending_outcomes
    service.close()


def test_forward_gap_never_becomes_a_training_label(tmp_path):
    service = service_fixture(tmp_path)
    buffer, config = warmed()
    service.buffer, service.config = buffer, config
    result = service.controller.evaluate(buffer, inputs(), config, service.model, NOW)
    result["outcome_threshold"] = .3
    service.store.decision(result, inputs())
    service.pending_outcomes[result["id"]] = {"decision": result, "completed": set(),
        "maximum": 0., "minimum": 0., "previous_at": NOW, "gap": False}
    service._outcomes(tick(NOW+60000, 2504))
    service.store.commit()
    assert not service.store.training_rows("fixture-account", 60)
    assert all(row["label"] is None for row in service.store.trace(result["id"])["outcomes"].values())
    service.close()


def test_audit_reader_does_not_wait_for_writer_transaction(tmp_path):
    store = DepartmentCStore(tmp_path / "isolated.sqlite3")
    store.observation(tick())
    assert store.history() == []
    store.commit()
    assert store.performance()["observations_collected"] == 1
    store.close()


def test_price_ingestion_does_not_issue_individual_database_writes(tmp_path):
    store = DepartmentCStore(tmp_path/'batched.sqlite3')
    actual_writer = store.writer
    store.writer = Mock(wraps=actual_writer)
    try:
        for i in range(1200):
            store.observation(tick(NOW+i, 2500+i/1000))
        store.writer.execute.assert_not_called()
        store.writer.executemany.assert_not_called()
        store.commit()
        assert store.writer.executemany.call_count == 1
        assert not store.observation_rows
        assert store.performance()['observations_collected'] == 1200
        with store.reader() as connection:
            newest = connection.execute('SELECT timestamp,price FROM observations ORDER BY timestamp DESC LIMIT 1').fetchone()
            assert tuple(newest) == (NOW+1199, pytest.approx(2501.199))
    finally:
        store.writer = actual_writer
        store.close()


def test_chronological_model_refuses_insufficient_or_mislabelled_data(tmp_path):
    model = MovementModel(tmp_path)
    config = DepartmentCSettings(commission_price=0, slippage_price=0, min_training_samples=300, min_class_samples=10)
    store = SimpleNamespace(training_rows=lambda account, horizon: [])
    result = model.train(store, "fixture", config)
    assert result["status"] == "MODEL NOT TRAINED"
    assert model.predict("fixture", [0]*15, 15, cost_signature(config)) is None


@pytest.mark.parametrize("backend", ["logistic_regression", "lightgbm"])
def test_model_calibration_uses_purged_held_out_mt5_outcomes(tmp_path, backend):
    model = MovementModel(tmp_path)
    config = DepartmentCSettings(commission_price=0, slippage_price=0, min_training_samples=300, min_class_samples=10)
    rows = []
    for i in range(450):
        label = (1, -1, 0)[i%3]
        vector = [float(label), float(label == 0)]+[0.]*13
        rows.append({"timestamp": NOW+i*5000, "direction": label, "features": vector,
                     "payload": packed({"cost_signature": cost_signature(config)})})
    result = model.train(SimpleNamespace(training_rows=lambda *args: rows), "fixture", config, backend)
    assert result["status"] == "CHRONOLOGICALLY VALIDATED"
    assert result["horizons"]["60"]["training_samples"] < 270
    p = model.predict("fixture", [1., 0.]+[0.]*13, 60, cost_signature(config))
    assert p["up"] > p["down"] and sum(p[k] for k in ("up", "down", "no_trade")) == pytest.approx(1)
    assert model.predict("different-broker", [1.]*15, 60, cost_signature(config)) is None
    assert model.predict("fixture", [1.]*15, 60, [1, 1, .3]) is None


def test_api_is_authenticated_and_has_no_execution_capability(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/department-c").status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        response = client.get("/api/v1/department-c").json()
        assert response["symbol"] == "XAUUSD" and not response["execution_eligible"]
        assert len(response["agent_registry"]) == 12 and len(response["subagent_registry"]) == 18
        assert client.post("/api/v1/department-c/settings", json={"automatic_execution": True}).status_code == 422
        assert client.post("/api/v1/department-c/order", json={"side": "BUY"}).status_code in (404, 405)
        assert client.post("/api/v1/department-c/settings", json={}, headers={"Origin": "https://newshunterfx.com"}).status_code == 403
