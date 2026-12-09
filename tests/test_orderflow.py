"""Isolated TEST DATA. These fixtures never enter production streams."""
import asyncio
import io
import json
import secrets
import time
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.flow import FootprintEngine
from desitraderpro.microstructure.runtime import StreamAnalytics
from desitraderpro.orderflow.binance import GOLD_SOURCE, SOURCE, BinanceFeed, DepthBook
from desitraderpro.orderflow.provenance import envelope
from desitraderpro.orderflow.service import OrderFlowService


def test_exchange_clock_uses_the_lowest_round_trip_uncertainty(monkeypatch):
    feed = BinanceFeed(SimpleNamespace(submit=lambda event: True), GOLD_SOURCE)
    wall = iter([100., 100.2, 101., 101.8, 102., 102.1])
    clocks = iter([100100, 101800, 102050])
    monkeypatch.setattr('desitraderpro.orderflow.binance.time.time', lambda: next(wall))
    monkeypatch.setattr('desitraderpro.orderflow.binance.rest_json', lambda route: {'serverTime': next(clocks)})
    asyncio.run(feed.calibrate_clock())
    assert feed.clock_uncertainty_ms == pytest.approx(50)
    assert feed.clock_offset_ms == pytest.approx(0)


def test_optional_gold_feed_starts_only_on_explicit_live_subscription(monkeypatch):
    svc = OrderFlowService(SimpleNamespace(identities={}),
                          SimpleNamespace(accounts=lambda: [], setting=lambda key, default: default))
    calls = []
    for source, feed in svc.exchange_feeds.items():
        def start(feed=feed, source=source):
            calls.append(source)
            feed.task = SimpleNamespace(done=lambda: False)
        monkeypatch.setattr(feed, 'start', start)
    svc.activate_source(GOLD_SOURCE, 'PAXGUSDT')
    assert calls == []  # Tests/companion hosts with workers disabled stay offline.
    svc.start()
    assert calls == [SOURCE]
    with pytest.raises(ValueError):
        svc.activate_source(GOLD_SOURCE, 'XAUUSD')
    assert calls == [SOURCE]
    svc.activate_source(GOLD_SOURCE, 'PAXGUSDT')
    svc.activate_source(GOLD_SOURCE, 'PAXGUSDT')
    assert calls == [SOURCE, GOLD_SOURCE]


def snapshot():
    return {'lastUpdateId': 100, 'bids': [['99.00', '3'], ['98.00', '1']], 'asks': [['101.00', '2'], ['102.00', '1']]}


def depth(first=101, last=101, bids=None, asks=None):
    return {'e': 'depthUpdate', 'E': int(time.time()*1000), 's': 'BTCUSDT', 'U': first, 'u': last,
            'b': bids or [], 'a': asks or []}


def trade(side='BUY', volume=3, price=100, stamp=None, sequence=1):
    stamp = stamp or int(time.time()*1000)
    return {'symbol': 'BTCUSDT', 'time_msc': stamp, 'sequence': sequence,
            'price': price, 'volume': volume, 'side': side, 'side_method': 'BINANCE_BUYER_IS_MAKER',
            'quality': 'EXCHANGE_TRADE', 'source': 'BINANCE_SPOT_AGGTRADE',
            'provenance': envelope(SOURCE, 'BINANCE_SPOT', 'BTCUSDT', 'AGGREGATED_EXECUTED_TRADE',
                                    'EXCHANGE_TRADE', stamp, stamp, sequence, test_data=True)}


def test_snapshot_requires_bridge_and_applies_replacement_and_deletion():
    book = DepthBook('0.01')
    book.snapshot(snapshot())
    assert not book.valid and book.levels() == []
    assert not book.apply(depth(90, 100))
    assert book.apply(depth(101, 103, [['99.00', '7'], ['98.00', '0']]))
    assert book.valid and book.update_id == 103
    assert book.bids == {99: 7}
    assert not book.apply(depth(101, 103))
    assert book.bids[99] == 7


def test_gap_invalidates_and_resnapshot_can_recover():
    book = DepthBook('0.01')
    book.snapshot(snapshot())
    book.apply(depth())
    with pytest.raises(ValueError, match='GAP'):
        book.apply(depth(103, 103))
    assert not book.valid and not book.levels()
    book.snapshot({**snapshot(), 'lastUpdateId': 103})
    assert book.apply(depth(104, 105))
    assert book.valid


@pytest.mark.parametrize('change', [
    {'s': 'BTCUSD'}, {'U': 103, 'u': 103}, {'u': 99, 'U': 101},
    {'b': [['99.001', '1']]}, {'a': [['101.00', '-1']]}, {'a': [['101.00', 'NaN']]},
    {'b': [['103.00', '1']]},
])
def test_invalid_depth_never_remains_synchronized(change):
    book = DepthBook('0.01')
    book.snapshot(snapshot())
    book.apply(depth())
    with pytest.raises(ValueError):
        book.apply({**depth(102, 102), **change})
    assert not book.valid


def test_aggressor_maker_semantics_and_duplicate_rejection():
    class Sink:
        def __init__(self):
            self.events = []

        def submit(self, event):
            self.events.append(event)
            return True

    sink = Sink()
    feed = BinanceFeed(sink)
    feed.tick_size = '0.01'
    stamp = int(time.time()*1000)
    frame = {'e': 'aggTrade', 's': 'BTCUSDT', 'a': 10, 'p': '100.00', 'q': '2.5',
             'T': stamp, 'E': stamp, 'f': 100, 'l': 102, 'm': True}
    feed.trade(frame, stamp)
    feed.trade(frame, stamp)
    feed.trade({**frame, 'a': 11, 'm': False}, stamp)
    assert [e['payload']['side'] for e in sink.events] == ['SELL', 'BUY']
    assert sink.events[0]['payload']['trade_count'] == 3
    assert feed.counters['duplicate_trades'] == 1
    feed.quote({'s': 'BTCUSDT', 'u': 12, 'b': '99.00', 'a': '101.00', 'B': '1', 'A': '2'}, stamp)
    provenance = sink.events[-1]['payload']['provenance']
    assert provenance['original_timestamp_ms'] is None
    assert provenance['timestamp_basis'] == 'LOCAL_RECEIPT_NO_SOURCE_TIMESTAMP'


def test_trade_cvd_profile_and_unknown_events():
    config = AnalyticsConfig(price_source='TRADE', volume_source='REAL_TRADES', ticks_per_level=1)
    stream = StreamAnalytics(config, {'point': 1})
    stamp = int(time.time()*1000)
    assert stream.trade(trade(stamp=stamp), stamp)
    assert stream.trade(trade('SELL', 1, 101, stamp+1, 2), stamp+1)
    assert not stream.trade(trade(stamp=stamp), stamp)
    assert stream.flow.cvd == 2 and stream.flow.trade_count == 2
    profile = stream.profile.snapshot()['session']
    assert profile['volume']['total'] == 4 and profile['volume']['poc'] == 100
    assert not stream.trade({**trade(stamp=stamp+2, sequence=3), 'source': 'BROKER_QUOTE'}, stamp+2)


def test_diagonal_imbalance_value_area_and_timeframes():
    flow = FootprintEngine(AnalyticsConfig(ticks_per_level=1, imbalance_min_volume=1, footprint_seconds=[60, 180, 300, 900, 1800, 3600, 14400]), 1)
    flow.add(trade('SELL', 1, 100, 120001))
    flow.add(trade('BUY', 5, 101, 120002))
    result = flow.snapshot(120003, 60, 120)
    bar = result['periods']['60']['bars'][0]
    assert next(c for c in bar['levels'] if c['price'] == 101)['diagonal_imbalance'] == 'BUY'
    assert bar['value_area']['poc'] == bar['value_area']['vah'] == bar['value_area']['val'] == 101
    assert bar['delta'] == 4 and bar['cvd'] == 4 and bar['trades'] == 2
    assert not flow.add(trade(stamp=120000))


def test_session_reset_and_history_retention():
    flow = FootprintEngine(AnalyticsConfig(ticks_per_level=1), 1)
    flow.add(trade(stamp=86399000))
    flow.add(trade('SELL', 1, stamp=86401000))
    assert flow.cvd == 2 and flow.session_cvd == -1
    for i in range(130):
        flow.add(trade(stamp=86460000+i*60000, sequence=i+3))
    assert len(flow.periods[60]) == 120


def test_additional_chart_periods_are_bounded_and_use_only_retained_trades():
    flow = FootprintEngine(AnalyticsConfig(footprint_seconds=[60], ticks_per_level=1), 1)
    flow.add(trade(stamp=120001))
    for seconds in [180,300,900,1800,3600,14400,101,102,103]:
        flow.ensure_period(seconds)
        assert len(flow.periods) <= 8
        assert sum(b['buy'] for b in flow.periods[seconds]) == 3
    assert flow.trade_count == 1 and flow.cvd == 3


def test_original_broker_timestamp_and_normalized_utc_are_distinct():
    stamp = int(time.time()*1000)
    item = envelope('broker-account', 'XM', 'GOLD', 'TICK', 'BROKER_TICK',
                    stamp+7200000, stamp, 1, normalized_ms=stamp)
    assert item['original_timestamp_ms'] == stamp+7200000
    assert item['normalized_timestamp_ms'] == stamp


def test_source_specs_survive_a_history_only_restart(tmp_path):
    from desitraderpro.microstructure.runtime import AnalyticsService
    path = tmp_path/'retained.sqlite3'
    first = AnalyticsService(path)
    first.process({'account_id': SOURCE, 'session_id': 'TEST DATA', 'kind': 'symbols',
                   'payload': {'specs': [{'name': 'BTCUSDT', 'point': .01, 'trade_tick_size': .01}]}})
    first.close()
    second = AnalyticsService(path)
    try:
        assert second.specs[(SOURCE, 'BTCUSDT')]['trade_tick_size'] == .01
    finally:
        second.close()


def test_source_scoped_api_ws_replay_export_and_permissions(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    password = secrets.token_urlsafe(24)
    with TestClient(app) as client:
        assert client.get('/api/orderflow/status').status_code == 401
        assert client.post('/api/v1/auth/setup', json={'password': password}).status_code == 200
        svc = app.state.orderflow
        analytics = app.state.analytics
        stamp = int(time.time()*1000)
        with analytics.lock:
            analytics.process({'account_id': SOURCE, 'session_id': 'TEST DATA', 'kind': 'symbols',
                               'payload': {'specs': [{'name': 'BTCUSDT', 'point': .01}]}})
            analytics.process({'account_id': SOURCE, 'session_id': 'TEST DATA', 'kind': 'state',
                               'payload': {'status': 'CONNECTED_READ_ONLY'}})
            analytics.process({'account_id': SOURCE, 'session_id': 'TEST DATA', 'kind': 'trade', 'payload': trade(stamp=stamp)})
            analytics.process({'account_id': SOURCE, 'session_id': 'TEST DATA', 'kind': 'tick', 'payload': {
                'symbol': 'BTCUSDT', 'bid': 99, 'ask': 101, 'time_msc': stamp, 'sequence': 1,
                'source': 'BINANCE_SPOT_BOOK_TICKER'}})
            analytics._publish()
        params = {'source_id': SOURCE}
        for route in ('footprint', 'bid-ask', 'volume-profile', 'cvd', 'dom', 'heatmap', 'imbalance', 'absorption', 'exhaustion'):
            response = client.get('/api/orderflow/'+route+'/BTCUSDT', params=params)
            assert response.status_code == 200, response.text
            assert response.json()['source_id'] == SOURCE
        assert client.get('/api/orderflow/workspace/BTCUSD', params=params).status_code == 422
        assert client.patch('/api/orderflow/config/BTCUSDT', params=params, json={'execution_veto': True}).status_code == 422
        assert client.put('/api/orderflow/confirmation/BTCUSDT', params=params, json={'enabled': True}).status_code == 422
        with client.websocket_connect('/ws/orderflow/BTCUSDT?source_id='+SOURCE) as ws:
            first, second = ws.receive_json(), ws.receive_json()
            assert first['type'] == 'snapshot' and second['type'] == 'patch'
            assert second['revision'] == first['revision']+1
            assert first['data']['automatic_execution'] is False
        analytics.history.queue.join()
        records = svc.records(SOURCE, 'BTCUSDT', 0, stamp+1000)
        assert records[0]['payload']['provenance']['test_data'] is True
        replay = client.get('/api/orderflow/replay/BTCUSDT', params={**params, 'start_ms': 0, 'end_ms': stamp+1000}).json()
        assert replay['status'] == 'RECORDED_REPLAY' and replay['cvd']['value'] == 3
        exported = client.get('/api/orderflow/export/BTCUSDT', params=params)
        frame = pd.read_parquet(io.BytesIO(exported.content))
        assert set(frame.source_id) == {SOURCE}
        assert json.loads(frame.iloc[0].payload_json)['provenance']['test_data'] is True
        assert svc.binance.task is None
