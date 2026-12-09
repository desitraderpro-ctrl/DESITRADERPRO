"""SIMULATED unit/integration fixtures only; never connect or trade a real account."""
import asyncio
import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.marketdata.normalization import TickNormalizer
from desitraderpro.marketdata.providers import BIQUOTE_SOURCE, BiQuoteProvider
from desitraderpro.marketdata.service import MarketDataService
from desitraderpro.marketdata.storage import MarketStore, sqlite_path
from desitraderpro.mt5_connector import MT5Connector

SPEC = {'name': 'GOLD', 'point': .01, 'trade_tick_size': .01, 'trade_tick_value': 1,
        'volume_min': .01, 'volume_max': 100, 'volume_step': .01, 'trade_mode': 4, 'trade_stops_level': 5}


def test_market_backup_preserves_data_under_long_windows_paths(tmp_path):
    directory = tmp_path / ('SIMULATED-' + 'x' * 90) / ('backup-' + 'y' * 90)
    store = MarketStore(directory / 'market.sqlite3')
    try:
        assert store.submit('market_ticks', 'SIMULATED', 'GOLD', 123, 'tick-1', {'bid': 4000})
        store.queue.join()
        destination = store.backup(directory / 'backups')
        assert len(str(destination)) > 260
        with sqlite3.connect(sqlite_path(destination)) as backup:
            assert backup.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            row = backup.execute('SELECT payload FROM market_ticks').fetchone()
        assert json.loads(row[0]) == {'bid': 4000}
    finally:
        store.close()


def test_market_writer_retries_rolled_back_protocol_failure(tmp_path, monkeypatch):
    store = MarketStore(tmp_path / 'SIMULATED-retry.sqlite3')
    original = store.connection
    attempts = 0

    @contextmanager
    def interrupted_connection():
        nonlocal attempts
        with original() as db:
            yield db
            if threading.current_thread() is store.thread and attempts == 0:
                attempts += 1
                error = sqlite3.OperationalError('SIMULATED locking protocol')
                error.sqlite_errorcode = sqlite3.SQLITE_PROTOCOL
                error.sqlite_errorname = 'SQLITE_PROTOCOL'
                raise error

    monkeypatch.setattr(store, 'connection', interrupted_connection)
    try:
        for stamp in range(20):
            store.submit('market_ticks', 'SIMULATED', 'GOLD', stamp, str(stamp), {'stamp': stamp})
        store.queue.join()
        rows = store.read('market_ticks', 'SIMULATED', 'GOLD')
        assert rows == [{'stamp': stamp} for stamp in range(20)]
        assert store.health()['write_retries'] == 1
        assert store.health()['dropped'] == 0
        assert store.health()['status'] == 'OK'
    finally:
        store.close()


def test_market_wal_concurrent_reads_and_writes_preserve_records(tmp_path):
    store = MarketStore(tmp_path / 'SIMULATED-concurrent.sqlite3')

    def read_while_writing():
        for _ in range(40):
            store.read('market_ticks', 'SIMULATED', 'GOLD')

    try:
        with ThreadPoolExecutor(max_workers=3) as readers:
            futures = [readers.submit(read_while_writing) for _ in range(3)]
            for stamp in range(600):
                store.submit('market_ticks', 'SIMULATED', 'GOLD', stamp, str(stamp), {'stamp': stamp})
            for future in futures:
                future.result()
        store.queue.join()
        assert len(store.read('market_ticks', 'SIMULATED', 'GOLD')) == 600
        assert store.health()['dropped'] == 0
        with store.connection() as db:
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    finally:
        store.close()


def test_retention_preserves_newest_sparse_ids_and_uses_compact_index(tmp_path):
    store = MarketStore(tmp_path / 'SIMULATED-retention.sqlite3', retention=3)
    try:
        with store.connection() as db:
            for row_id in (10, 100, 1000, 10000):
                db.execute('INSERT INTO footprint_bars(id,source,symbol,stamp,event_key,payload) VALUES(?,?,?,?,?,?)',
                           (row_id, 'SIMULATED', 'GOLD', row_id, str(row_id), json.dumps({'data': 'x' * 20000})))
            plan = db.execute('EXPLAIN QUERY PLAN SELECT id FROM footprint_bars INDEXED BY footprint_bars_retention_id ORDER BY id DESC LIMIT 1 OFFSET 2').fetchall()
            assert any('COVERING INDEX' in row[3] for row in plan)
        store.persisted = 999  # Next committed submission invokes real retention.
        store.submit('market_ticks', 'SIMULATED', 'GOLD', 1, 'new', {'bid': 4000})
        store.queue.join()
        with store.connection() as db:
            assert [r[0] for r in db.execute('SELECT id FROM footprint_bars ORDER BY id')] == [100, 1000, 10000]
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert store.health()['retention_evicted'] == 1
        assert store.health()['dropped'] == 0
    finally:
        store.close()


def test_wal_survives_short_reads_and_writes_until_writer_shutdown(tmp_path):
    path = tmp_path / 'SIMULATED-wal-lifecycle.sqlite3'
    store = MarketStore(path)
    try:
        for stamp in range(3):
            store.submit('market_ticks', 'SIMULATED', 'GOLD', stamp, str(stamp), {'stamp': stamp})
            store.queue.join()
            assert path.with_name(path.name + '-wal').exists()
            assert len(store.read('market_ticks', 'SIMULATED', 'GOLD')) == stamp + 1
            assert path.with_name(path.name + '-wal').exists()
        assert store.health()['dropped'] == 0
    finally:
        store.close()
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert db.execute('SELECT count(*) FROM market_ticks').fetchone()[0] == 3

class DatabaseFixture:
    def __init__(self):
        self.settings = {}
        self.account = {'id': 'SIMULATED-XM', 'broker': 'XM', 'status': 'CONNECTED_READ_ONLY',
                        'snapshot': {'account': {'trade_allowed': True, 'trade_expert': True}}}

    def setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def accounts(self):
        return [self.account]

@pytest.fixture
def svc(tmp_path):
    service = MarketDataService(tmp_path/'market.sqlite3', DatabaseFixture(),
                                SimpleNamespace(specs={('SIMULATED-XM', 'GOLD'): SPEC}))
    yield service
    asyncio.run(service.close())

def quote(stamp=None, **kwargs):
    return {'symbol': 'GOLD', 'bid': 4000., 'ask': 4000.2, 'volume': 0,
            'time_msc': stamp or int(time.time()*1000), **kwargs}

@pytest.mark.parametrize('values,reason', [({'bid': 0}, 'INVALID_PRICE'), ({'ask': 3999}, 'CROSSED_QUOTE'),
                                         ({'ask': 4000}, 'LOCKED_QUOTE'), ({'bid': float('nan')}, 'NONFINITE_VALUE')])
def test_invalid_quote_rejected(values, reason):
    with pytest.raises(ValueError, match=reason):
        TickNormalizer().normalize('SIMULATED', quote(**values), int(time.time()*1000))

def test_duplicate_regression_stale_gap_and_sources():
    normalizer = TickNormalizer()
    stamp = int(time.time()*1000)
    raw = quote(stamp)
    assert normalizer.normalize('A', raw, stamp)['data_quality'] == 'VALID'
    assert normalizer.normalize('A', raw, stamp)['issues'] == ['DUPLICATE']
    assert normalizer.normalize('B', raw, stamp)['issues'] == []
    assert 'TIMESTAMP_REGRESSION' in normalizer.normalize('A', quote(stamp-1), stamp)['issues']
    assert 'OBSERVATION_GAP' in normalizer.normalize('A', quote(stamp+11000), stamp+11000)['issues']
    assert 'STALE' in normalizer.normalize('C', raw, stamp+10000)['issues']

def test_footprint_delta_profile_are_separate_quote_estimates(svc):
    now = int(time.time()*1000)-1000
    for i,price in enumerate([4000.,4001.,4002.,4001.]):
        svc.ingest('SIMULATED-XM', quote(now+i*100,bid=price,ask=price+.2), now+i*100)
    result = svc.quote_snapshot('SIMULATED-XM','GOLD',1)
    assert result['status'] == 'LIVE'
    assert result['analytics_mode'] == 'ESTIMATED'
    assert result['footprint']['genuine_trade_side_volume'] is False
    assert result['footprint']['observed_ticks'] == 4
    assert result['cvd']['value'] == 1
    assert result['cvd']['buy'] == 2 and result['cvd']['sell'] == 1
    assert result['volume_profile']['volume']['total'] == 4
    assert result['broker_volume_profile']['volume']['total'] == 0


def test_derived_revisions_are_bounded_without_truncating_raw_or_chart_history(svc):
    now = int(time.time()*1000)
    start = (now//60000-24)*60000
    for index in range(25):
        stamp = start+index*60000
        svc.ingest('SIMULATED-XM', quote(stamp, bid=4000+index*.01, ask=4000.2+index*.01), stamp)
    svc.store.queue.join()
    rows = svc.store.read('footprint_bars', 'SIMULATED-XM', 'GOLD')
    assert len(rows) == 25
    assert max(len(row['data']['bars']) for row in rows) == 2
    assert len(svc.records('SIMULATED-XM', 'GOLD')) == 25
    snapshot = svc.quote_snapshot('SIMULATED-XM', 'GOLD')
    assert len(snapshot['footprint']['bars']) == 24
    assert snapshot['cvd']['value'] == 24
    assert snapshot['volume_profile']['volume']['total'] == 25

def test_history_replay_restart_and_backup_preserve_raw(svc):
    now = int(time.time()*1000)-10000
    for i in range(3):
        svc.ingest('SIMULATED-XM', quote(now+i*100,bid=4000+i,ask=4000.2+i), now+20000, historical=True)
    svc.store.queue.join()
    assert svc.latest == {}
    replay = svc.replay('SIMULATED-XM','GOLD',now-1,now+1000,1)
    assert replay['records'] == 3 and replay['cvd']['value'] == 2
    assert replay['automatic_execution'] is False
    assert replay['dom']['bids'] == []
    rows = svc.records('SIMULATED-XM','GOLD')
    assert rows[0]['raw']['time_msc'] == now
    backup = svc.store.backup(svc.store.path.parent/'backup')
    reopened = MarketStore(backup)
    try:
        assert reopened.read('market_ticks','SIMULATED-XM','GOLD') == rows
    finally:
        reopened.close()

def test_paper_is_idempotent_and_closes_on_second_tick_in_same_second(svc):
    now = int(time.time()*1000)-50
    svc.ingest('SIMULATED-XM', quote(now), now)
    order = svc.paper('SIMULATED-XM','GOLD','BUY',.01,3999.,4001.,'SIMULATED-order')
    assert order['state'] == 'OPEN' and order['broker_order_sent'] is False
    assert svc.paper('SIMULATED-XM','GOLD','BUY',.01,3999.,4001.,'SIMULATED-order') == order
    svc.ingest('SIMULATED-XM', quote(now+1,bid=4001.1,ask=4001.3), now+1)
    assert svc.paper_records()[0]['close_reason'] == 'TAKE_PROFIT'


def test_no_open_paper_position_keeps_quote_marking_off_sqlite(svc, monkeypatch):
    def forbidden_connection():
        raise AssertionError('No paper position should wait for the storage writer')

    monkeypatch.setattr(svc.store, 'connection', forbidden_connection)
    svc.mark_paper('SIMULATED-XM', {'symbol': 'GOLD', 'data_quality': 'VALID', 'time_msc': int(time.time()*1000)})


def test_restarted_service_restores_open_paper_and_marks_next_quote(tmp_path):
    path = tmp_path / 'SIMULATED-paper-restart.sqlite3'
    fixture = DatabaseFixture()
    analytics = SimpleNamespace(specs={('SIMULATED-XM', 'GOLD'): SPEC})
    first = MarketDataService(path, fixture, analytics)
    now = int(time.time()*1000)
    try:
        first.ingest('SIMULATED-XM', quote(now), now)
        assert first.paper('SIMULATED-XM', 'GOLD', 'BUY', .01, 3999., 4001., 'SIMULATED-restart')['state'] == 'OPEN'
    finally:
        asyncio.run(first.close())
    restarted = MarketDataService(path, fixture, analytics)
    try:
        stamp = int(time.time()*1000)
        restarted.ingest('SIMULATED-XM', quote(stamp, bid=4001.1, ask=4001.3), stamp)
        assert restarted.paper_records()[0]['state'] == 'CLOSED'
        assert restarted.paper_records()[0]['close_reason'] == 'TAKE_PROFIT'
        assert not restarted.open_paper
    finally:
        asyncio.run(restarted.close())


def test_connector_heartbeat_keeps_connection_and_paper_eligibility(svc):
    now = int(time.time()*1000)
    for kind, status in [('state', 'CONNECTED_READ_ONLY'), ('market_data', 'STREAMING')]:
        svc.process({'account_id': 'SIMULATED-XM', 'kind': kind, 'payload': {'status': status}}, now)
    svc.ingest('SIMULATED-XM', quote(now), now)
    assert svc.source_status('SIMULATED-XM')['connection_status'] == 'CONNECTED_READ_ONLY'
    assert svc.source_status('SIMULATED-XM')['feed_status'] == 'STREAMING'
    assert svc.quote_snapshot('SIMULATED-XM', 'GOLD')['status'] == 'LIVE'
    assert svc.paper('SIMULATED-XM', 'GOLD', 'BUY', .01, 3999., 4001., 'SIMULATED-heartbeat')['state'] == 'OPEN'
    svc.process({'account_id': 'SIMULATED-XM', 'kind': 'state', 'payload': {'status': 'DISCONNECTED'}}, now)
    svc.process({'account_id': 'SIMULATED-XM', 'kind': 'market_data', 'payload': {'status': 'STREAMING'}}, now)
    assert svc.quote_snapshot('SIMULATED-XM', 'GOLD')['status'] == 'DISCONNECTED'
    rejected = svc.paper('SIMULATED-XM', 'GOLD', 'BUY', .01, 3999., 4001., 'SIMULATED-disconnected')
    assert 'PRIMARY_DISCONNECTED' in rejected['reasons']


def test_heartbeat_without_state_uses_account_connection_and_stale_quote(svc):
    now = int(time.time()*1000)
    svc.process({'account_id': 'SIMULATED-XM', 'kind': 'market_data', 'payload': {'status': 'STREAMING'}}, now)
    svc.ingest('SIMULATED-XM', quote(now-10000), now)
    assert svc.source_status('SIMULATED-XM')['connection_status'] == 'CONNECTED_READ_ONLY'
    assert svc.quote_snapshot('SIMULATED-XM', 'GOLD')['status'] == 'STALE'

@pytest.mark.parametrize('cause', ['stale','disconnected','disabled','permission','volume','risk','storage','external'])
def test_paper_rejects_unsafe_inputs(svc,cause):
    now = int(time.time()*1000)
    svc.ingest('SIMULATED-XM', quote(now-10000 if cause=='stale' else now), now)
    source,volume = 'SIMULATED-XM',.01
    if cause=='disconnected':
        svc.states[source]={'status':'DISCONNECTED'}
    if cause=='disabled':
        svc.configure({'xm_enabled':False})
    if cause=='permission':
        svc.db.account['snapshot']['account']['trade_allowed']=False
    if cause=='volume':
        volume=.015
    if cause=='risk':
        volume=10
    if cause=='storage':
        svc.store.error='SIMULATED_FAILURE'
    if cause=='external':
        source=BIQUOTE_SOURCE
    result=svc.paper(source,'GOLD','BUY',volume,3999,4001,'SIMULATED-'+cause)
    assert result['state']=='REJECTED' and result['reasons']
    assert result['broker_order_sent'] is False

def test_disabled_modules_and_wrong_primary_symbol(svc):
    svc.ingest('SIMULATED-XM',quote(),int(time.time()*1000))
    svc.configure({'footprint_enabled':False,'delta_enabled':False,'profile_enabled':False})
    data=svc.quote_snapshot('SIMULATED-XM','GOLD')
    assert data['footprint']['bars']==[] and data['cvd']['series']==[]
    assert data['volume_profile']['status']=='DISABLED'
    with pytest.raises(ValueError):
        svc.configure({'primary_source':'SIMULATED-XM','symbol':'BTCUSD'})

def test_disabled_external_does_not_ingest_and_malformed_rejected(svc):
    with pytest.raises(ValueError):
        BiQuoteProvider(lambda _:None).receive({'symbol':'WRONG'})
    svc.process({'account_id':BIQUOTE_SOURCE,'kind':'external_tick','payload':{'symbol':'XAUUSD'}},int(time.time()*1000))
    assert (BIQUOTE_SOURCE,'XAUUSD') not in svc.latest

def test_depth_replay_is_actual_and_separate(svc):
    now=int(time.time()*1000)
    depth={'symbol':'GOLD','time_msc':now,'sequence':1,'status':'AVAILABLE','levels':[
        {'side':'BID','price':4000,'volume':2},{'side':'ASK','price':4001,'volume':3}]}
    svc.process({'account_id':'SIMULATED-XM','kind':'book','payload':depth},now)
    svc.store.queue.join()
    replay=svc.replay('SIMULATED-XM','GOLD',now-100,now+100)
    assert replay['dom']['bid_liquidity']==2 and replay['dom']['ask_liquidity']==3
    assert len(replay['heatmap']['snapshots'])==1

def test_historical_connector_preserves_same_millisecond_ordinal():
    now=int(time.time()*1000)-10000
    dtype=[('time_msc','i8'),('bid','f8'),('ask','f8')]
    mt5=SimpleNamespace(COPY_TICKS_ALL=3,copy_ticks_range=lambda *a:np.array([(now+7200000,4000,4001),(now+7200000,4000,4001)],dtype=dtype))
    connector=MT5Connector(mt5)
    connector.clock.native(7200)
    result=connector.historical_ticks('GOLD',now,now+100,10)
    assert result['records']==2
    assert [t['tick_ordinal'] for t in result['ticks']]==[1,2]
    assert all(t['time_msc']==now for t in result['ticks'])

def test_authenticated_marketdata_api_and_unknown_fields(tmp_path):
    app=create_app(tmp_path,start_workers=False)
    with TestClient(app) as client:
        assert client.get('/api/marketdata/diagnostics').status_code==401
        client.post('/api/v1/auth/setup',json={'password':'SIMULATED-Test-Only-Password-2026'})
        assert client.get('/api/marketdata/diagnostics').json()['automatic_real_money_execution'] is False
        assert client.patch('/api/marketdata/config',json={'real_money':True}).status_code==422
        assert client.patch('/api/marketdata/config',json={'max_age_ms':-1}).status_code==422
        assert client.get('/api/marketdata/ticks',params={'source_id':'unknown','symbol':'GOLD'}).status_code==422
        assert client.get('/api/marketdata/paper').json()['broker_orders_sent']==0
        assert client.post('/api/marketdata/backup').status_code==200
        exported=client.get('/api/marketdata/diagnostics/export')
        assert exported.status_code==200 and 'password' not in json.dumps(exported.json()).lower()


def test_freshness_boundaries_and_secondary_independence(svc):
    stamp = int(time.time()*1000)
    svc.ingest('SIMULATED-XM', quote(stamp), stamp)
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+2000)['status'] == 'FRESH'
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+2001)['status'] == 'DELAYED'
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+5000)['status'] == 'DELAYED'
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+5001)['status'] == 'STALE'
    comparison = svc.comparison()
    assert comparison['status'] == 'SECONDARY_FEED_UNAVAILABLE'
    assert comparison['primary_health']['status'] == 'FRESH'
    svc.configure({'fresh_age_ms': 1000, 'max_age_ms': 3000})
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+1001)['status'] == 'DELAYED'
    with pytest.raises(ValueError):
        svc.configure({'fresh_age_ms': 4000})


def test_market_closure_requires_recent_native_session_evidence(svc):
    stamp = int(time.time()*1000)
    svc.ingest('SIMULATED-XM', quote(stamp-20000), stamp)
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp)['status'] == 'STALE'
    svc.process({'account_id': 'SIMULATED-XM', 'kind': 'bridge', 'payload': {'symbol_sessions': {
        'GOLD': {'market_session_open': False, 'market_session_evidence': 'MT5_SYMBOL_SESSION_QUOTE',
                 'market_session_checked_at_ms': stamp}}}}, stamp)
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp)['status'] == 'MARKET_CLOSED'
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp+60001)['status'] == 'STALE'
    svc.states['SIMULATED-XM']['status'] = 'DISCONNECTED'
    assert svc.quote_health('SIMULATED-XM', 'GOLD', stamp)['status'] == 'DISCONNECTED'


def test_historical_retrieval_does_not_consume_live_identity():
    stamp = int(time.time()*1000)
    normalizer = TickNormalizer()
    raw = quote(stamp, sequence=7, source='MT5_MQL5_COPY_TICKS', session_id='SIMULATED-session')
    normalizer.normalize('SIMULATED', raw, stamp, historical=True)
    assert normalizer.normalize('SIMULATED', raw, stamp)['issues'] == []
    assert 'SEQUENCE_REGRESSION' in normalizer.normalize('SIMULATED', quote(stamp+1, sequence=6,
        source='MT5_MQL5_COPY_TICKS', session_id='SIMULATED-session'), stamp+1)['issues']
    assert 'SEQUENCE_REGRESSION' not in normalizer.normalize('SIMULATED', quote(stamp+2, sequence=1,
        source='MT5_MQL5_COPY_TICKS', session_id='SIMULATED-next'), stamp+2)['issues']


def test_native_and_python_numeric_encoding_share_observation_identity():
    stamp = int(time.time()*1000)
    normalizer = TickNormalizer()
    native = quote(stamp, last='0', volume='0', volume_real='0', flags=6, tick_ordinal=1, source='MT5_MQL5_COPY_TICKS')
    python = quote(stamp, last=0., volume=0., volume_real=0., flags=6, tick_ordinal=1, source='MT5_PYTHON_COPY_TICKS')
    first = normalizer.normalize('SIMULATED', native, stamp)
    second = normalizer.normalize('SIMULATED', python, stamp)
    assert first['event_key'] == second['event_key']
    assert 'DUPLICATE' in second['issues']


def test_normalizer_preserves_same_ms_ordinals_and_rejects_invalid_identity():
    # SIMULATED observations; transport metadata never creates a new trade.
    stamp = int(time.time()*1000)
    normalizer = TickNormalizer()
    raw = quote(stamp, last='4000.1', volume='2', volume_real='2', flags='56',
                broker_time_msc=str(stamp), tick_ordinal=1, sequence=1)
    with pytest.raises(ValueError, match='INVALID_SEQUENCE'):
        normalizer.normalize('SIMULATED', {**raw, 'sequence': -1}, stamp)
    first = normalizer.normalize('SIMULATED', raw, stamp)
    assert first['issues'] == []  # Invalid metadata must not consume identity.
    duplicate = normalizer.normalize('SIMULATED', {**raw, 'broker_time_msc': stamp,
        'flags': 56, 'last': 4000.1, 'volume': 2., 'volume_real': 2., 'sequence': 2}, stamp)
    assert 'DUPLICATE' in duplicate['issues']
    second = normalizer.normalize('SIMULATED', {**raw, 'tick_ordinal': 2, 'sequence': 3}, stamp)
    assert second['event_key'] != first['event_key']
    assert second['tick_ordinal'] == 2
    assert 'DUPLICATE' not in second['issues']
    with pytest.raises(ValueError, match='INVALID_TICK_ORDINAL'):
        normalizer.normalize('SIMULATED', {**raw, 'tick_ordinal': 0}, stamp)


def test_unknown_ordinal_promotes_without_new_observation_identity():
    stamp = int(time.time()*1000)
    normalizer = TickNormalizer()
    raw = quote(stamp, flags=6)
    first = normalizer.normalize('SIMULATED', raw, stamp)
    canonical = normalizer.normalize('SIMULATED', {**raw, 'tick_ordinal': 1}, stamp)
    assert canonical['event_key'] == first['event_key']
    assert canonical['issues'] == ['DUPLICATE']
    second = normalizer.normalize('SIMULATED', {**raw, 'tick_ordinal': 2}, stamp)
    assert second['event_key'] != first['event_key']
    assert second['issues'] == []


def test_native_tick_is_observed_once_and_receipt_does_not_refresh_it(svc):
    stamp = int(time.time()*1000)-10000
    raw = quote(stamp, source='MT5_MQL5_ON_TICK', sequence=1,
                received_at_ms=stamp+10000, terminal_received_at_ms=stamp+10000)
    event = {'account_id': 'SIMULATED-XM', 'session_id': 'SIMULATED', 'kind': 'market_tick', 'payload': raw}
    svc.process(event, stamp+10000)
    svc.process({**event, 'kind': 'tick'}, stamp+10001)
    snapshot = svc.quote_snapshot('SIMULATED-XM', 'GOLD')
    assert snapshot['received_events'] == 1
    assert snapshot['quote_status'] == 'STALE'
    assert snapshot['quote']['collector_received_ms'] == stamp+10000
    assert snapshot['quote']['time_msc'] == stamp


def test_transport_batch_retains_every_tick_and_source_timestamp(svc):
    stamp = int(time.time()*1000)-10000
    rows = [quote(stamp+i, source='MT5_PYTHON_COPY_TICKS',tick_ordinal=1,bid=4000+i,ask=4000.2+i)
            for i in range(3)]
    svc.process({'account_id':'SIMULATED-XM','session_id':'SIMULATED','kind':'market_tick_batch',
                 'payload':{'ticks':rows}}, stamp+10000)
    snapshot = svc.quote_snapshot('SIMULATED-XM','GOLD')
    assert snapshot['received_events'] == 3
    assert snapshot['quote_status'] == 'STALE'
    assert snapshot['quote']['time_msc'] == stamp+2


def test_chart_reconfiguration_rebuilds_retained_observations(svc):
    stamp = int(time.time()*1000)-1000
    for i in range(3):
        svc.ingest('SIMULATED-XM', quote(stamp+i, bid=4000+i, ask=4000.2+i), stamp+i)
    old = svc.quote_snapshot('SIMULATED-XM', 'GOLD')
    svc.configure_chart('SIMULATED-XM', 'GOLD', {**old['configuration'], 'ticks_per_level': 100})
    current = svc.quote_snapshot('SIMULATED-XM', 'GOLD')
    assert current['received_events'] == 3
    assert current['volume_profile']['volume']['total'] == 3
    assert current['quote']['time_msc'] == stamp+2


def test_last_trade_volume_is_not_recounted_on_quote_updates(svc):
    stamp = int(time.time()*1000)-1000
    for i, flags in enumerate((8|16|32, 2|4, 2|4)):
        svc.ingest('SIMULATED-XM', quote(stamp+i, bid=4000+i, ask=4000.2+i, last=4000.1,
            volume=7, flags=flags, source='MT5_MQL5_COPY_TICKS'), stamp+i)
    result = svc.quote_snapshot('SIMULATED-XM', 'GOLD')
    assert result['volume_profile']['volume']['total'] == 3
    assert result['broker_volume_profile']['volume']['total'] == 7
    assert result['broker_volume_profile']['centralized_exchange_volume'] is False


def test_workspace_separates_executed_delta_and_depth_from_quote_estimates(svc, tmp_path):
    from desitraderpro.microstructure.runtime import AnalyticsService
    from desitraderpro.orderflow.service import OrderFlowService
    analytics = AnalyticsService(tmp_path/'SIMULATED-analytics.sqlite3')
    try:
        facade = OrderFlowService(analytics, svc.db)
        facade.marketdata = svc
        now = int(time.time()*1000)
        with analytics.lock:
            analytics.process({'account_id': 'SIMULATED-XM', 'session_id': 'SIMULATED', 'kind': 'symbols', 'payload': {'specs': [SPEC]}})
            analytics.process({'account_id': 'SIMULATED-XM', 'session_id': 'SIMULATED', 'kind': 'state', 'payload': {'status': 'CONNECTED_READ_ONLY'}})
            for i in range(2):
                raw = quote(now+i, bid=4000+i, ask=4000.2+i, sequence=i+1, source='MT5_MQL5_COPY_TICKS')
                analytics.process({'account_id': 'SIMULATED-XM', 'session_id': 'SIMULATED', 'kind': 'tick', 'payload': raw})
                svc.ingest('SIMULATED-XM', raw, now+i)
            analytics._publish()
        result = facade.snapshot('SIMULATED-XM', 'GOLD')
        assert result['cvd']['value'] == 1
        assert result['executed_cvd']['value'] is None
        assert result['executed_cvd']['status'] == 'EXECUTED_DELTA_UNAVAILABLE'
        assert result['executed_analytics']['status'] == 'INSUFFICIENT_EXECUTED_VOLUME_DATA'
        assert result['dom']['last_update_ms'] is None
        assert result['heatmap']['availability_status'] == 'WAITING_FOR_REAL_DEPTH_HISTORY'
        assert result['footprint']['received_events'] == 2
        assert result['footprint']['source_id'] == 'SIMULATED-XM'
        assert result['quote_status'] == 'FRESH'
    finally:
        analytics.close()
