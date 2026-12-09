"""Isolated TEST DATA: market routing, units, retained history and reconnect isolation."""
import time

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.microstructure.runtime import AnalyticsService
from desitraderpro.orderflow.binance import GOLD_SOURCE, GOLD_SYMBOL, SOURCE, BinanceFeed, DepthBook


class Sink:
    def __init__(self):
        self.events = []

    def submit(self, event):
        self.events.append(event)
        return True


def frame(symbol=GOLD_SYMBOL, identifier=10, volume='0.25'):
    stamp = int(time.time() * 1000)
    return {'e': 'aggTrade', 's': symbol, 'a': identifier, 'p': '4000.00', 'q': volume,
            'T': stamp, 'E': stamp, 'f': 100, 'l': 102, 'm': False}


def seed(analytics, source, symbol, session):
    analytics.process({'account_id': source, 'session_id': session, 'kind': 'symbols',
                       'payload': {'specs': [{'name': symbol, 'point': .01,
                                             'trade_tick_size': .01, 'market_type': 'EXCHANGE'}]}})
    analytics.process({'account_id': source, 'session_id': session, 'kind': 'state',
                       'payload': {'status': 'CONNECTED_READ_ONLY'}})


def test_gold_uses_own_symbol_streams_units_and_rejects_bitcoin():
    sink = Sink()
    gold = BinanceFeed(sink, GOLD_SOURCE)
    gold.tick_size, gold.session = '0.01', 'TEST GOLD'
    assert gold.ws_url.endswith('paxgusdt@aggTrade/paxgusdt@bookTicker/paxgusdt@depth@100ms')
    gold.trade(frame(), int(time.time() * 1000))
    event = sink.events[-1]
    assert event['account_id'] == GOLD_SOURCE
    assert event['payload']['volume'] == .25
    assert event['payload']['provenance']['instrument'] == GOLD_SYMBOL
    assert event['payload']['provenance']['quantity_unit'] == 'PAXG'
    with pytest.raises(ValueError):
        gold.trade(frame('BTCUSDT'), int(time.time() * 1000))
    with pytest.raises(ValueError):
        gold.quote({'s': 'BTCUSDT'}, int(time.time() * 1000))
    with pytest.raises(ValueError):
        BinanceFeed(sink, 'exchange:unknown')


def test_gold_depth_bridge_and_wrong_market_invalidate_book():
    book = DepthBook('0.01', GOLD_SYMBOL)
    book.snapshot({'lastUpdateId': 100, 'bids': [['3999.00', '3']], 'asks': [['4001.00', '2']]})
    update = {'e': 'depthUpdate', 's': GOLD_SYMBOL, 'U': 101, 'u': 101, 'b': [], 'a': []}
    assert book.apply(update)
    assert len(book.levels()) == 2
    with pytest.raises(ValueError, match='Wrong depth source instrument'):
        book.apply({**update, 's': 'BTCUSDT', 'U': 102, 'u': 102})
    assert not book.valid and not book.levels()


def test_gold_trade_defaults_and_reconnect_cannot_reset_bitcoin(tmp_path):
    analytics = AnalyticsService(tmp_path / 'isolated.sqlite3')
    try:
        with analytics.lock:
            for source, symbol in ((SOURCE, 'BTCUSDT'), (GOLD_SOURCE, GOLD_SYMBOL)):
                seed(analytics, source, symbol, 'TEST ' + symbol)
                sink = Sink()
                feed = BinanceFeed(sink, source)
                feed.tick_size, feed.session = '0.01', 'TEST ' + symbol
                feed.trade(frame(symbol), int(time.time() * 1000))
                analytics.process(sink.events[-1])
            btc = analytics.streams[(SOURCE, 'BTCUSDT')]
            gold = analytics.streams[(GOLD_SOURCE, GOLD_SYMBOL)]
            assert gold.config.volume_source == 'REAL_TRADES'
            assert gold.config.price_source == 'TRADE'
            assert gold.flow.cvd == .25 and btc.flow.cvd == .25
            seed(analytics, GOLD_SOURCE, GOLD_SYMBOL, 'TEST GOLD RECONNECTED')
            assert analytics.streams[(SOURCE, 'BTCUSDT')] is btc
            assert btc.flow.trade_count == 3  # one aggregate message contains three executions
            assert analytics.streams[(GOLD_SOURCE, GOLD_SYMBOL)].flow.trade_count == 0
            assert analytics.sessions[SOURCE] == 'TEST BTCUSDT'
    finally:
        analytics.close()


def test_gold_history_routes_replay_and_duplicate_scope(tmp_path, monkeypatch):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post('/api/v1/auth/setup', json={'password': 'GoldTestData-Isolated-Only-2026'})
        svc, analytics = app.state.orderflow, app.state.analytics
        with analytics.lock:
            seed(analytics, SOURCE, 'BTCUSDT', 'TEST BTC')
            seed(analytics, GOLD_SOURCE, GOLD_SYMBOL, 'TEST GOLD')
        start = int(time.time() * 1000) - 60000
        end = start + 30000
        calls = []

        def history(route):
            calls.append(route)
            return [{**frame(), 'T': start + 1000}]

        monkeypatch.setattr('desitraderpro.orderflow.service.rest_json', history)
        first = svc.import_exchange_history(start, end, source=GOLD_SOURCE)
        analytics.history.queue.join()
        second = svc.import_exchange_history(start, end, source=GOLD_SOURCE)
        assert first['stored'] == 1 and second['duplicates_skipped'] == 1
        assert first['source_id'] == GOLD_SOURCE and first['symbol'] == GOLD_SYMBOL
        assert all('symbol=PAXGUSDT' in route for route in calls)
        assert svc.records(SOURCE, 'BTCUSDT', start, end) == []
        replay = svc.replay(GOLD_SOURCE, GOLD_SYMBOL, start, end)
        assert replay['quantity_unit'] == 'PAXG' and replay['cvd']['value'] == .25
        assert replay['automatic_execution'] is False
        assert analytics.streams.get((GOLD_SOURCE, GOLD_SYMBOL)) is None
        params = {'source_id': GOLD_SOURCE}
        for route in ('footprint', 'bid-ask', 'volume-profile', 'cvd', 'dom', 'heatmap', 'imbalance', 'absorption', 'exhaustion'):
            value = client.get('/api/orderflow/' + route + '/' + GOLD_SYMBOL, params=params)
            assert value.status_code == 200, value.text
            assert value.json()['quantity_unit'] == 'PAXG'
        assert client.get('/api/orderflow/workspace/XAUUSD', params=params).status_code == 422
        assert client.get('/api/orderflow/workspace/BTCUSDT', params=params).status_code == 422
        assert client.put('/api/orderflow/confirmation/PAXGUSDT', params=params, json={'enabled': True}).status_code == 422
        sources = client.get('/api/orderflow/sources').json()['sources']
        gold = next(s for s in sources if s['id'] == GOLD_SOURCE)
        assert gold['reference_market'] == 'XAUUSD' and gold['execution_authority'] is False
        assert 'separate spot instrument' in gold['instrument_note']
        assert svc.binance.task is None and svc.gold.task is None
