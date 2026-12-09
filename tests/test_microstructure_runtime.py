import secrets
import time

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.filter import micro_confirmation
from desitraderpro.microstructure.runtime import AnalyticsService, StreamAnalytics, percentiles


def quote(price=100, sequence=1, stamp=None, account='a', session='s'):
    return {'account_id': account, 'session_id': session, 'symbol': 'BTCUSD', 'sequence': sequence,
            'time_msc': stamp or int(time.time() * 1000), 'bid': str(price), 'ask': str(price + 1),
            'last': None, 'volume_real': None, 'flags': 6, 'source': 'MT5_MQL5_COPY_TICKS'}


def test_current_quote_count_metrics_never_claim_live_volume():
    stream = StreamAnalytics(AnalyticsConfig(max_spread_points=200), {'point': .01})
    now = int(time.time() * 1000)
    stream.tick(quote(stamp=now), 's', now)
    snapshot = stream.snapshot(now)
    assert snapshot['status'] == snapshot['vwap']['status'] == snapshot['profiles']['status'] == 'ESTIMATED'
    assert snapshot['footprint']['status'] == 'UNAVAILABLE'
    assert snapshot['micro_filter']['decision'] == 'DATA UNAVAILABLE'
    assert snapshot['vwap']['windows']['session']['vwap'] == 100.5
    assert stream.snapshot(now + 10000)['status'] == 'STALE'


def test_real_volume_configuration_does_not_fallback_to_quote_counts():
    stream = StreamAnalytics(AnalyticsConfig(volume_source='REAL_TRADES', price_source='TRADE'), {'point': .01})
    now = int(time.time() * 1000)
    stream.tick(quote(stamp=now), 's', now)
    snapshot = stream.snapshot(now)
    assert snapshot['vwap']['status'] == snapshot['footprint']['status'] == 'UNAVAILABLE'
    assert len(stream.observations) == 0


def test_chart_rebinning_preserves_retained_prices_and_delta(tmp_path):
    # SIMULATED data in an isolated store; no production broker connection.
    service = AnalyticsService(tmp_path/'SIMULATED-rebin.sqlite3')
    try:
        stamp = int(time.time()*1000)
        with service.lock:
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'symbols',
                             'payload': {'specs': [{'name': 'BTCUSD', 'point': .01}]}})
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'state',
                             'payload': {'status': 'CONNECTED_READ_ONLY'}})
            for i in range(3):
                service.process({'account_id': 'a', 'session_id': 's', 'kind': 'tick',
                                 'payload': quote(100+i, sequence=i+1, stamp=stamp+i)})
            old = service.streams['a', 'BTCUSD']
            service.configure('a', 'BTCUSD', {**old.config.model_dump(), 'ticks_per_level': 100})
            current = service.streams['a', 'BTCUSD']
            assert len(current.observations) == 3
            assert current.last_tick == old.last_tick
            assert current.profile.snapshot()['session']['volume']['total'] == 3
            assert current.flow.cvd == old.flow.cvd
    finally:
        service.close()


def test_missing_optional_factors_do_not_increase_confidence():
    config = AnalyticsConfig(filter_required=['trend'], minimum_confidence=.7)
    result = micro_confirmation({'trend': {'value': 1, 'quality': 'ACTUAL'}}, config, fresh=True, spread_ok=True)
    assert result['decision'] == 'WAIT'
    assert result['confidence'] == pytest.approx(2 / 9)
    assert result['advisory_only']
    assert micro_confirmation({}, config, fresh=True, spread_ok=True)['decision'] == 'DATA UNAVAILABLE'
    assert micro_confirmation({}, config, fresh=True, spread_ok=False)['decision'] == 'NO TRADE'


def test_estimated_data_cannot_satisfy_required_evidence_without_opt_in():
    config = AnalyticsConfig(filter_required=['vwap'])
    factors = {'vwap': {'value': 1, 'quality': 'ESTIMATED'}}
    assert micro_confirmation(factors, config, fresh=True, spread_ok=True)['decision'] == 'DATA UNAVAILABLE'


def test_services_isolate_accounts_sessions_and_record_history(tmp_path):
    service = AnalyticsService(tmp_path / 'analytics.db')
    try:
        for account in ['a', 'b']:
            with service.lock:
                service.process({'account_id': account, 'session_id': 's', 'kind': 'symbols', 'payload': {'specs': [{'name': 'BTCUSD', 'point': .01}]}})
                service.process({'account_id': account, 'session_id': 's', 'kind': 'state', 'payload': {'status': 'CONNECTED_READ_ONLY'}})
        with service.lock:
            for account, price in [('a', 100), ('b', 200)]:
                service.process({'account_id': account, 'session_id': 's', 'kind': 'tick', 'payload': quote(price, account=account)})
            service._publish()
        assert service.snapshot('a', 'BTCUSD')['price'] == 100.5
        assert service.snapshot('b', 'BTCUSD')['price'] == 200.5
        with service.lock:
            service.process({'account_id': 'a', 'session_id': 'new', 'kind': 'state', 'payload': {'status': 'CONNECTED_READ_ONLY'}})
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'tick', 'payload': quote(999, 2)})
            service._publish()
        assert service.snapshot('a', 'BTCUSD')['price'] is None
        assert service.snapshot('b', 'BTCUSD')['price'] == 200.5
    finally:
        service.close()
    assert len(service.history.read('a', 'BTCUSD', 'tick')) == 1
    assert not service.thread.is_alive() and not service.history.thread.is_alive()


def test_queue_overload_is_explicit_and_fails_confirmation_closed(tmp_path):
    service = AnalyticsService(tmp_path / 'analytics.db', capacity=1)
    service.stop.set()
    service.thread.join(timeout=2)
    event = {'account_id': 'a', 'kind': 'tick', 'payload': quote()}
    assert service.submit(event)
    assert not service.submit(event)
    result = service.snapshot('a', 'BTCUSD')
    assert result['status'] == 'UNAVAILABLE'
    assert result['health']['counters']['dropped_events'] == 1
    assert result['micro_filter']['decision'] == 'DATA UNAVAILABLE'
    service.queue.get_nowait()
    service.queue.task_done()
    service.close()


def test_duplicate_and_out_of_order_ticks_are_not_double_counted():
    stream = StreamAnalytics(AnalyticsConfig(), {'point': .01})
    now = int(time.time() * 1000)
    assert stream.tick(quote(stamp=now), 's', now)
    assert not stream.tick(quote(stamp=now), 's', now)
    assert not stream.tick(quote(sequence=2, stamp=now - 1), 's', now)
    assert stream.counters['ticks'] == 1


def test_transport_handover_counts_each_broker_trade_once():
    # SIMULATED broker rows: two identical trades in one millisecond have
    # distinct CopyTicks ordinals; receipt sequence/source are not trade IDs.
    stream = StreamAnalytics(AnalyticsConfig(volume_source='REAL_TRADES', price_source='TRADE'), {'point': .01})
    now = int(time.time() * 1000)
    raw = {**quote(stamp=now), 'last': '100.5', 'volume': '2', 'volume_real': '2.0',
           'flags': 8 | 16 | 32, 'tick_ordinal': 1, 'broker_time_msc': now}
    assert stream.tick(raw, 's', now)
    duplicate = {**raw, 'sequence': 2, 'source': 'MT5_PYTHON_COPY_TICKS',
                 'bid': 100., 'ask': 101., 'last': 100.5, 'volume': 2, 'volume_real': 2.}
    assert not stream.tick(duplicate, 's', now)
    assert stream.tick({**duplicate, 'sequence': 3, 'tick_ordinal': 2}, 's', now)
    assert not stream.tick({**raw, 'sequence': 4, 'tick_ordinal': 2}, 's', now)
    # A genuinely different quote/trade within the same millisecond survives.
    assert stream.tick({**raw, 'sequence': 5, 'last': '100.6', 'tick_ordinal': 3}, 's', now)
    assert stream.flow.trade_count == 3
    assert stream.flow.cvd == 6
    assert stream.profile.snapshot()['session']['volume']['total'] == 6
    assert stream.counters['duplicate_observations'] == 2
    assert stream.last_sequence == 5


def test_rebinning_preserves_handover_deduplication(tmp_path):
    # SIMULATED records remain isolated from the live application's database.
    service = AnalyticsService(tmp_path / 'SIMULATED-handover.sqlite3')
    try:
        now = int(time.time() * 1000)
        with service.lock:
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'symbols',
                             'payload': {'specs': [{'name': 'BTCUSD', 'point': .01}]}})
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'state',
                             'payload': {'status': 'CONNECTED_READ_ONLY'}})
            payload = {**quote(stamp=now), 'tick_ordinal': 1}
            service.process({'account_id': 'a', 'session_id': 's', 'kind': 'tick', 'payload': payload})
            previous = service.streams['a', 'BTCUSD']
            service.configure('a', 'BTCUSD', {**previous.config.model_dump(), 'ticks_per_level': 100})
            current = service.streams['a', 'BTCUSD']
            assert not current.tick({**payload, 'sequence': 2, 'source': 'MT5_PYTHON_COPY_TICKS'}, 's', now)
            assert len(current.observations) == 1
    finally:
        service.close()


@pytest.mark.parametrize('ordinals', [(None, 1, 2, None), (1, None, 2, None)])
def test_ambiguous_callback_does_not_recount_canonical_trade_rows(ordinals):
    # SIMULATED: a callback cannot identify which of two identical broker rows
    # it represents. Canonical CopyTicks ordinals retain the observed count.
    stream = StreamAnalytics(AnalyticsConfig(), {'point': .01})
    now = int(time.time() * 1000)
    outcomes = []
    for i, ordinal in enumerate(ordinals):
        raw = {**quote(stamp=now, sequence=i+1), 'last': 100.5, 'volume': 2,
               'flags': 8 | 16 | 32, 'tick_ordinal': ordinal}
        outcomes.append(stream.tick(raw, 's', now))
    assert outcomes == [True, False, True, False]
    assert stream.flow.trade_count == 2
    assert stream.flow.cvd == 4
    assert stream.counters['ticks'] == 2


def test_analytics_api_preserves_execution_controls(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get('/api/v1/accounts/a/analytics/BTCUSD').status_code == 401
        assert client.post('/api/v1/auth/setup', json={'password': secrets.token_urlsafe(24)}).status_code == 200
        terminal = tmp_path / 'terminal64.exe'
        terminal.write_bytes(b'QA fixture, not executable')
        response = client.post('/api/v1/accounts', json={'broker': 'QA', 'nickname': 'fixture', 'login': 123, 'server': 'QA', 'password': 'fixture', 'terminal_path': str(terminal), 'mode': 'DEMO'})
        aid = response.json()['id']
        before = app.state.execution.control(aid)
        with app.state.analytics.lock:
            app.state.analytics.process({'account_id': aid, 'kind': 'symbols', 'payload': {'specs': [{'name': 'BTCUSD', 'point': .01}]}})
        response = client.put(f'/api/v1/accounts/{aid}/analytics/BTCUSD/config', json={'timezone': 'Asia/Kolkata'})
        assert response.status_code == 200, response.text
        assert not response.json()['execution_controls_changed']
        assert app.state.execution.control(aid) == before
        assert client.get(f'/api/v1/accounts/{aid}/analytics/BTCUSD/history').status_code == 200
        assert client.get('/api/v1/accounts/missing/analytics/BTCUSD').status_code == 404
        assert client.put(f'/api/v1/accounts/{aid}/analytics/BTCUSD/config', json={'ticks_per_level': 0}).status_code == 422


def test_latency_percentiles_are_nearest_rank_and_handle_empty():
    assert percentiles(range(1, 101)) == {'p50': 50, 'p95': 95, 'p99': 99}
    assert percentiles([])['p99'] is None
