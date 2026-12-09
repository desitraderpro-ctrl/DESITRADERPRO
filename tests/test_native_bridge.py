"""Synthetic protocol/terminal fixtures only; these tests cannot submit broker orders."""
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from desitraderpro.bridge import NativeProtocol
from desitraderpro.mt5_connector import MT5Connector
from desitraderpro.worker import native_fallback_symbols, prepare_current_native, pump_native_events


def session():
    protocol = NativeProtocol('fixture', 'test-session', 123, 'TEST-DEMO', 't'*48, ['GOLD', 'EURUSD'])
    protocol.receive(b'HELLO|' + b't'*48 + b'|fixture|test-session|123|TEST-DEMO')
    protocol.events.get_nowait()
    return protocol


def send(protocol, kind, fields, now=None):
    return protocol.receive(f'{kind}|{protocol.token}|fixture|test-session|{fields}'.encode(), now)


def test_native_health_needs_tick_and_ea_evidence_and_expires(monkeypatch):
    protocol = session()
    now = int(time.time()*1000)
    send(protocol, 'HEARTBEAT', '0|0', now)
    assert protocol.health()['status'] == 'CONNECTED'
    assert 'BRIDGE_HEALTHY' not in protocol.health()['evidence_states']
    send(protocol, 'STATE', 'GOLD|1|1|1|0|CLOSED', now)
    send(protocol, 'TICK2', f'GOLD|1|{now}|100|101|0|0|6|0|{now//1000}|{now}|1', now)
    health = protocol.health()
    assert 'BRIDGE_HEALTHY' in health['evidence_states']
    assert health['symbols']['GOLD']['tick_stream_active']
    assert not health['symbols']['EURUSD']['tick_stream_active']
    assert health['symbol_sessions']['GOLD']['market_session_open'] is False
    monkeypatch.setattr('desitraderpro.bridge.time.time', lambda: (now+6001)/1000)
    assert 'BRIDGE_HEALTHY' not in protocol.health()['evidence_states']


def test_stale_native_quote_is_stored_as_observation_never_execution():
    protocol = session()
    now = int(time.time()*1000)
    send(protocol, 'CLOCK', f'{now//1000+7200}|{now//1000}', now)
    protocol.events.get_nowait()
    broker = now+7200000-10000
    assert send(protocol, 'COPYTICK3', f'GOLD|1|{broker}|100|101|0|0|6|0|{broker//1000}|{now}|1', now) is None
    event = protocol.events.get_nowait()
    assert event['kind'] == 'market_tick'
    assert event['payload']['time_msc'] == now-10000
    assert event['payload']['broker_time_msc'] == broker
    assert event['payload']['raw_time_msc'] == broker
    assert event['payload']['terminal_received_at_ms'] == now
    assert event['payload']['last'] == '0'
    assert event['payload']['volume_real'] == '0'
    assert protocol.events.empty()
    assert protocol.health()['tick_counters']['stale'] == 1
    # A retransmission neither becomes a fresh tick nor another observation.
    assert send(protocol, 'COPYTICK3', f'GOLD|1|{broker}|100|101|0|0|6|0|{broker//1000}|{now}|1', now) is None
    assert protocol.events.empty()


def test_global_tick_gaps_and_regressions_are_diagnosed():
    protocol = session()
    now = int(time.time()*1000)
    send(protocol, 'TICK', f'GOLD|1|{now}|100|101|0|0', now)
    send(protocol, 'TICK', f'EURUSD|3|{now}|1|2|0|0', now)
    assert send(protocol, 'TICK', f'GOLD|2|{now}|100|101|0|0', now) is None
    assert protocol.health()['sequence_counters'] == {'gaps': 1, 'duplicate_or_out_of_order': 1}


@pytest.mark.parametrize('ordinal,expected', [(3, 3), (0, None)])
def test_native_canonical_ordinal_reaches_observation_and_execution(ordinal, expected):
    protocol = session()
    now = int(time.time()*1000)
    event = send(protocol, 'TICK2', f'GOLD|1|{now}|100|101|101|2|32|2|{now//1000}|{now}|{ordinal}', now)
    observation = protocol.events.get_nowait()
    assert observation['kind'] == 'market_tick'
    assert observation['payload']['tick_ordinal'] == expected
    assert event['kind'] == 'tick'
    assert event['payload']['tick_ordinal'] == expected


def test_native_depth_preserves_subscription_and_original_broker_fields():
    protocol = session()
    now = int(time.time()*1000)
    send(protocol, 'HEARTBEAT', '0|0', now)
    event = send(protocol, 'BOOK2', f'GOLD|1|{now}|AVAILABLE|EVENT|BID,100,12.5,2,12,12.5;ASK,101,8,1,8,8|1|0|2', now)
    assert event['payload']['subscription_active']
    assert event['payload']['levels'][0]['raw_volume'] == '12'
    assert event['payload']['levels'][0]['volume_real'] == '12.5'
    assert event['payload']['both_sides']
    assert 'DOM_DATA_RECEIVED' in protocol.health()['evidence_states']
    assert send(protocol, 'BOOK2', f'GOLD|1|{now}|AVAILABLE|EVENT|BID,100,12.5,2,12,12.5;ASK,101,8,1,8,8|1|0|2', now) is None
    send(protocol, 'BOOK2', f'GOLD|2|{now}|EMPTY|SNAPSHOT||1|0|0', now)
    assert 'DOM_DATA_RECEIVED' not in protocol.health()['evidence_states']
    send(protocol, 'BOOK2', f'GOLD|3|{now}|UNAVAILABLE|SNAPSHOT||0|4901|0', now)
    assert not protocol.health()['symbols']['GOLD']['dom_subscribed']


@pytest.mark.parametrize('level', ['BID,100,1,1,1,1', 'BID,100,1,2,-1,1', 'ASK,101,1,1,1,NaN'])
def test_native_depth_rejects_invalid_raw_fields(level):
    protocol = session()
    now = int(time.time()*1000)
    with pytest.raises(ValueError):
        send(protocol, 'BOOK2', f'GOLD|1|{now}|AVAILABLE|EVENT|{level}|1|0|1', now)


def test_worker_fallback_is_per_symbol_and_separate_for_depth():
    bridge = Mock()
    bridge.health.return_value = {'status': 'CONNECTED', 'symbols': {'GOLD': {'tick_stream_active': True, 'dom_data_received': False}}}
    assert native_fallback_symbols(bridge, ['GOLD', 'EURUSD']) == ['EURUSD']
    assert native_fallback_symbols(bridge, ['GOLD', 'EURUSD'], depth=True) == ['GOLD', 'EURUSD']
    bridge.health.return_value = {'status': 'CONNECTED'}
    assert native_fallback_symbols(bridge, ['GOLD']) == ['GOLD']


def test_native_transactions_reach_reconciliation_notification_without_orders():
    protocol = session()
    send(protocol, 'TRANSACTION', '1|22|33|44|0.01|100')
    bridge = SimpleNamespace(protocol=protocol, port=0, health=lambda: protocol.health())
    stop, bridge_stop = threading.Event(), threading.Event()
    events = []

    def emit(kind, payload):
        events.append((kind, payload))
        if kind == 'trade_transaction':
            stop.set()

    pump_native_events(bridge, bridge_stop, stop, emit)
    transaction = next(payload for kind, payload in events if kind == 'trade_transaction')
    assert transaction['order_ticket'] == 22
    assert transaction['deal_ticket'] == 33
    assert transaction['native_kind'] == 'transaction'


def test_current_terminal_preparation_never_launches_or_enables_trading(monkeypatch, tmp_path):
    import desitraderpro.bridge as module
    import desitraderpro.worker as worker

    real_provision = module.provision_native_agent
    compiled = tmp_path / 'TEST_ONLY.ex5'
    compiled.write_bytes(b'SIMULATED COMPILED FIXTURE')
    monkeypatch.setattr(module, 'provision_native_agent', lambda *a, **kw: real_provision(*a, **kw, agent_source=compiled))
    launch = Mock()
    monkeypatch.setattr(worker, '_launch_terminal', launch)
    config = {'id': 'fixture', 'worker_session_id': 'test-session', 'login': 123, 'server': 'TEST-DEMO'}
    events = []
    native = prepare_current_native(config, {'data_path': str(tmp_path/'terminal')}, ['EURUSD', 'GOLD'], threading.Event(), lambda k,p: events.append((k,p)))
    assert native
    bridge, bridge_stop, pump, provisioned = native
    try:
        assert provisioned['chart_symbol'] == 'GOLD'
        from pathlib import Path
        assert 'PermitDemoExecution=false' in Path(provisioned['preset_path']).read_text(encoding='utf-16')
        assert any(k == 'native_setup' and p['status'] == 'ATTACH_EA_REQUIRED' for k,p in events)
        launch.assert_not_called()
        assert bridge.protocol.identity[:2] == ('fixture', 'test-session')
    finally:
        bridge_stop.set()
        pump.join(2)
        bridge.close()


def test_python_dom_retries_failed_subscription_and_preserves_book_fields(monkeypatch):
    vendor = Mock()
    vendor.market_book_add.side_effect = [False, True]
    vendor.market_book_get.return_value = [SimpleNamespace(type=2, price=100., volume=4, volume_dbl=4.5), SimpleNamespace(type=1, price=101., volume=3, volume_dbl=3.)]
    clock = [100.]
    monkeypatch.setattr('desitraderpro.mt5_connector.time.monotonic', lambda: clock[0])
    connector = MT5Connector(vendor)
    first = connector.books(['GOLD'])[0]
    assert not first['subscription_active'] and first['status'] == 'UNAVAILABLE'
    clock[0] += 31
    second = connector.books(['GOLD'])[0]
    assert second['subscription_active'] and second['both_sides']
    assert second['raw_levels'][0]['raw_volume'] == 4
    assert second['raw_levels'][0]['volume_real'] == 4.5
    connector.close()
    vendor.market_book_release.assert_called_once_with('GOLD')
    vendor.order_send.assert_not_called()


@pytest.mark.parametrize('shared', ['terminal_path', 'terminal_data_path'])
def test_supervisor_rejects_second_account_using_executable_or_data_path(tmp_path, shared):
    from desitraderpro.worker import Supervisor

    supervisor = Supervisor.__new__(Supervisor)
    supervisor.lock = threading.RLock()
    supervisor.data_dir = tmp_path
    terminal, data = str(tmp_path/'terminal64.exe'), str(tmp_path/'data')
    supervisor.db = Mock()
    supervisor.db.setting.return_value = {'second': {'terminal_path': terminal, 'data_path': data}}
    process = Mock()
    process.is_alive.return_value = True
    other = {'process': process, 'terminal_path': 'other-executable', 'terminal_data_path': 'other-data'}
    other[shared] = str(Path(terminal if shared == 'terminal_path' else data).resolve()).casefold()
    supervisor.workers = {'first': other}
    with pytest.raises(ValueError, match='TERMINAL_ALREADY_BOUND_TO_ACTIVE_ACCOUNT'):
        supervisor.connect('second')
    supervisor.db.connection.assert_not_called()


def test_execution_reconcile_denial_keeps_data_worker_alive():
    from desitraderpro.execution_store import ExecutionBlocked
    from desitraderpro.worker import dispatch_execution_command

    adapter = Mock()
    adapter.recover.side_effect = ExecutionBlocked('MT5_ALGO_TRADING_DISABLED')
    events = []
    dispatch_execution_command(adapter, {'kind': 'reconcile_execution'}, lambda k,p: events.append((k,p)))
    assert events == [('execution', {'state': 'REJECTED', 'reason': 'MT5_ALGO_TRADING_DISABLED', 'command_id': None, 'broker_confirmed': False})]
    adapter.execute.assert_not_called()


def test_native_trade_transaction_wakes_basket_profit_worker():
    import queue

    from desitraderpro.worker import pump_native_events

    stop = threading.Event()
    wake = threading.Event()
    events = queue.Queue()
    events.put({"kind": "transaction", "payload": {"deal": 123}})
    bridge = SimpleNamespace(protocol=SimpleNamespace(events=events), health=lambda: {}, port=0)
    seen = []

    def emit(kind, payload):
        if kind == "trade_transaction":
            seen.append((payload, wake.is_set()))
            stop.set()

    pump_native_events(bridge, threading.Event(), stop, emit, wake)
    assert seen == [({"native_kind": "transaction", "deal": 123}, True)]


def test_current_terminal_worker_uses_existing_adapter_disarmed_and_handles_commands(monkeypatch, tmp_path):
    import queue

    import desitraderpro.worker as worker

    stop = threading.Event()
    config = {'id': 'fixture', 'login': 123, 'server': 'TEST-DEMO', 'mode': 'DEMO', 'symbols': '["GOLD"]',
              'connection_mode': 'CURRENT_TERMINAL', 'data_path': str(tmp_path/'terminal-data'),
              'terminal_path': str(tmp_path/'terminal64.exe')}
    connector = Mock()
    connector.attach.return_value = {'mode': 'DEMO', 'terminal_path': config['terminal_path'], 'data_path': config['data_path']}
    connector.catalog.return_value = [{'name': 'GOLD'}]
    connector.clock.offset = 0
    connector.ticks.return_value = []
    connector.books.return_value = []
    connector.candles.return_value = None
    connector.health.return_value = {'status': 'WAITING_FOR_TICKS'}
    monkeypatch.setattr(worker, 'MT5Connector', lambda _: connector)
    monkeypatch.setattr(worker, '_terminal_running', lambda _: True)
    monkeypatch.setattr(worker, 'prepare_current_native', lambda *a: None)
    monkeypatch.setattr(worker, 'Database', lambda _: object())
    adapter = Mock()
    adapter.verify.return_value = {'operational': True}
    adapter.baskets.manager.list.return_value = []
    constructor = Mock(return_value=adapter)
    monkeypatch.setattr(worker, 'MT5ExecutionAdapter', constructor)
    launch = Mock()
    monkeypatch.setattr(worker, '_launch_terminal', launch)
    vendor = Mock()
    vendor.positions_get.return_value = ()
    vendor.orders_get.return_value = ()
    vendor.history_deals_get.return_value = ()
    vendor.account_info.return_value = SimpleNamespace(login=123)
    commands = queue.Queue()
    commands.put({'kind': 'reconcile_execution'})
    dispatch = worker.dispatch_execution_command

    def dispatch_and_stop(target, command, emit):
        dispatch(target, command, emit)
        stop.set()

    monkeypatch.setattr(worker, 'dispatch_execution_command', dispatch_and_stop)
    worker.current_terminal_worker(config, vendor, commands, stop, lambda *a: None, tmp_path)
    assert constructor.call_args.args[4] == config['data_path']
    adapter.store.disarm.assert_any_call('fixture', 'WORKER_RECONNECT_DISARM', revoke=True)
    adapter.store.disarm.assert_any_call('fixture', 'WORKER_DISCONNECTED', revoke=True)
    assert adapter.recover.call_count >= 1
    adapter.execute.assert_not_called()
    vendor.order_send.assert_not_called()
    launch.assert_not_called()
