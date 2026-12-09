"""Synthetic signal and execution contracts. Never contacts an actual broker."""
import asyncio
import copy
import queue
import sqlite3
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from test_department_c import NOW, inputs, service_fixture, tick, warmed
from test_feature_audit import setup_account
from test_terminal_scalping import observation

from desitraderpro.app import create_app
from desitraderpro.department_c.adapters import DepartmentAdapters
from desitraderpro.department_c.config import DepartmentCSettings
from desitraderpro.department_c.engine import MasterDecisionController
from desitraderpro.department_c.model import MovementModel
from desitraderpro.department_c.mt5_reader import WORKER_MARKET_INTERFACE
from desitraderpro.department_c.store import BufferedDepartmentCStore
from desitraderpro.department_c.streams import IndependentSignalStreams
from desitraderpro.newshunter import NewsHunterService
from desitraderpro.terminal_native import TerminalSettings


def signal(department='A',action='BUY',now=NOW):
    side = 1 if action=='BUY' else -1
    return {'department':department,'source_id':department+'-isolated-signal','strategy':'SIMULATED_ONLY',
        'source_symbol':'XAUUSDT','action':action,'timeframe':'M1','valid':True,
        'issued_at_ms':now-100,'expires_at_ms':now+15000,
        'original_entry':2750.,'original_stop':2750.-side*2.,
        'original_targets':[2750.+side*4.], 'original':{'fixture_only':True}}


def paired_fixture(service, now):
    service.adapters.signal_events = lambda:[
        {**signal(department, now=now), 'instrument':'XAUUSD',
         'original_entry':2500., 'original_stop':2498., 'original_targets':[2504.,2505.],
         'order_flow':{'trade_timestamp_ms':now, 'trade_count':20, 'buy_notional':90,
                       'sell_notional':10, 'rolling_delta':80}}
        for department in ('A','B')
    ]
    service.market_metadata = lambda _: {'digits':2, 'trade_tick_size':.01}
    service.latest = {'timestamp_ms':now,'synchronization':{
        'available':True,'mt5_age_ms':0,'binance_age_ms':0,
        'mt5_price':2500.,'binance_price':2499.9,
    }}
    service.latest['mt5'] = tick(now,account=service.active_account)
    service.latest['technical'] = {'timeframes':{'M1':{'atr':2.,'momentum':.5,'structure':1}}}


def test_opposing_a_b_signals_are_independent_and_use_actual_broker_sides():
    engine = IndependentSignalStreams()
    quote = tick()
    originals = [signal(),signal('B','SELL')]
    retained = copy.deepcopy(originals)
    engine.update(originals,quote,DepartmentCSettings(),{'digits':2,'point':.01},NOW)
    snapshot = engine.snapshot()
    assert len(snapshot['signals'])==2 and originals==retained
    buy,sell = snapshot['department_a'][0],snapshot['department_b'][0]
    assert buy['references']['entry']==quote['ask'] and sell['references']['entry']==quote['bid']
    assert buy['references']['stop']!=originals[0]['original_stop']
    assert buy['score_gate_used'] is False and sell['consensus_required'] is False
    assert buy['external_quote_required'] is False and 'original' not in buy


def test_department_b_one_minute_alias_reaches_final_feed_but_five_minutes_does_not():
    report = {**signal('B','SELL'), 'signal_id':'upstream-sell', 'ready':True, 'timeframe':'1m',
              'entry_reference':2750., 'stop_loss_reference':2752., 'take_profit_references':[2746.]}
    a = SimpleNamespace(condition=threading.Lock(),state='running',latest={},history=[])
    b = SimpleNamespace(_condition=threading.Lock(),state='running',scalping=a,
                        latest={'symbols':{'XAUUSD':report}})
    adapters = DepartmentAdapters(b)
    streams = IndependentSignalStreams()
    streams.update(adapters.signal_events(),tick(),DepartmentCSettings(),now_ms=NOW)
    rows = streams.snapshot()['signals']
    assert [(row['source_id'],row['timeframe'],row['action']) for row in rows] == [('upstream-sell','M1','SELL')]
    assert report['timeframe']=='1m'

    report['timeframe']='5m'
    streams.update(adapters.signal_events(),tick(),DepartmentCSettings(),now_ms=NOW)
    assert not streams.snapshot()['signals']
    assert streams.snapshot()['history'][0]['reasons'] == ['UPSTREAM_TIMEFRAME_NOT_M1']


def test_live_signal_reads_keep_full_evidence_in_the_publication_journal():
    report = {**signal('B'), 'signal_id':'source-b', 'ready':True,
              'features':{'footprint':{'rows':[{'price':2750., 'delta':4.}]}}}
    scalping = SimpleNamespace(condition=threading.Lock(), state='running', latest={}, history=[])
    published = queue.SimpleQueue()
    published.put(('B', report))
    department_b = SimpleNamespace(_condition=threading.Lock(), state='running', scalping=scalping,
                                   latest={'symbols':{'XAUUSD':report}}, gold_publications=published)
    adapter = DepartmentAdapters(department_b)

    current, = adapter.signal_events()
    durable, = adapter.published_signals()
    assert 'original' not in current
    assert current == {key: value for key, value in durable.items() if key != 'original'}
    assert durable['original']['features'] == report['features']
    report['features']['footprint']['rows'].clear()
    assert durable['original']['features']['footprint']['rows']


@pytest.mark.parametrize('bad',['expired','stale','invalid','wrong_timeframe','crossed_levels'])
def test_actual_signal_and_quote_failures_are_not_labelled_live(bad):
    quote,row = tick(),signal()
    if bad=='expired':
        row['expires_at_ms']=NOW-1
    elif bad=='stale':
        quote['timestamp_ms']-=20000
    elif bad=='invalid':
        row['valid']=False
    elif bad=='wrong_timeframe':
        row['timeframe']='M15'
    else:
        row['original_stop']=3000
    engine = IndependentSignalStreams()
    engine.update([row],quote,DepartmentCSettings(),now_ms=NOW)
    assert not engine.snapshot()['signals']
    assert engine.snapshot()['history'][0]['reasons']
    assert 'validated_at_ms' not in engine.snapshot()['history'][0]


def test_price_drift_and_removed_upstream_signals_invalidate_existing_references():
    engine,config = IndependentSignalStreams(),DepartmentCSettings()
    engine.update([signal()],tick(),config,now_ms=NOW)
    anchor = engine.snapshot()['signals'][0]['references']['anchor']
    engine.update([signal()],tick(NOW+1000,anchor+10),config,now_ms=NOW+1000)
    assert 'ENTRY_PRICE_DEVIATION' in engine.snapshot()['history'][0]['reasons']
    engine.update([],tick(NOW+1100),config,now_ms=NOW+1100)
    assert not engine.snapshot()['signals']
    assert engine.snapshot()['history'][0]['validated_at_ms'] == NOW


def test_broker_switch_keeps_validated_history_without_republishing_tradeable_signal():
    streams = IndependentSignalStreams()
    streams.update([signal()],tick(),DepartmentCSettings(),now_ms=NOW)
    original = streams.snapshot()['signals'][0]
    streams.update([], {**tick(), 'session_id':'new-broker-session'}, DepartmentCSettings(),now_ms=NOW)
    result = streams.snapshot()
    assert result['signals'] == []
    assert [(r['id'],r['reasons']) for r in result['recent_validated']] == [
        (original['id'],['MT5_SOURCE_CHANGED'])
    ]


def test_optional_targets_remain_unavailable_and_updated_geometry_uses_original_mt5_anchor():
    engine,row,config = IndependentSignalStreams(),signal(),DepartmentCSettings()
    row['original_targets'] += [None]
    engine.update([row],tick(),config,now_ms=NOW)
    first = engine.snapshot()['signals'][0]
    assert len(first['references']['targets'])==1 and row['original_targets'][-1] is None
    row['original_stop'] -= 1
    engine.update([row],tick(NOW+100,2502.5),config,now_ms=NOW+100)
    latest = engine.snapshot()['signals'][0]
    assert latest['references']['anchor']==first['references']['anchor']
    assert latest['references']['stop']<first['references']['stop']


def test_master_score_and_missing_external_or_higher_timeframe_context_are_not_gates(tmp_path):
    buffer,config = warmed()
    config.watch_threshold,config.valid_threshold,config.premium_threshold = 94,95,96
    buffer.bars['M5'].clear()
    buffer.bars['M15'].clear()
    source = inputs()
    source['binance'].update(price=None,timestamp_ms=None,connected=False)
    result = MasterDecisionController().evaluate(buffer,source,config,MovementModel(tmp_path),NOW)
    assert result['score']<config.valid_threshold
    assert result['decision']=='VALID BUY' and result['score_gate_used'] is False
    assert len(result['agents'])==12 and len(result['subagents'])==18


def test_blocked_audit_commit_does_not_block_observation_receipt(tmp_path):
    store = BufferedDepartmentCStore(tmp_path/'isolated.sqlite3')
    entered,release = threading.Event(),threading.Event()
    original = store.base.commit
    def slow():
        entered.set()
        release.wait(3)
        original()
    store.base.commit = slow
    try:
        store.observation(tick())
        assert entered.wait(1)
        started = time.perf_counter()
        for i in range(1200):
            store.observation(tick(NOW+i+1))
        assert time.perf_counter()-started<.5
    finally:
        release.set()
        store.close()
    with store.base.reader() as connection:
        assert connection.execute('SELECT count(*) FROM observations').fetchone()[0]==1201


def test_latest_quote_and_signal_mapping_continue_while_audit_is_blocked(tmp_path):
    service = service_fixture(tmp_path)
    service.store.close()
    service.async_persistence = True
    service.store = BufferedDepartmentCStore(tmp_path/'live-audit.sqlite3')
    entered,release = threading.Event(),threading.Event()
    commit = service.store.base.commit
    def blocked():
        entered.set()
        release.wait(3)
        commit()
    service.store.base.commit = blocked
    now = int(time.time()*1000)
    paired_fixture(service, now)
    try:
        service.store.observation(tick(now))
        assert entered.wait(1)
        started = time.perf_counter()
        service.submit({'kind':'tick','account_id':'fixture-account','session_id':'fixture-session',
            'payload':{'symbol':'GOLD','source':'MT5_MQL5_COPY_TICKS','time_msc':now,'sequence':1,'bid':2500.,'ask':2500.2}})
        service.refresh_streams()
        assert service.live_snapshot()['signals'][0]['references']['entry']==2500.2
        assert time.perf_counter()-started<.5
    finally:
        release.set()
        service.close()


def test_audit_persists_confirmations_before_mt5_mapping(tmp_path):
    service = service_fixture(tmp_path)
    service.store.close()
    service.async_persistence = True
    service.store = BufferedDepartmentCStore(tmp_path / "confirmation-audit.sqlite3")
    now = int(time.time() * 1000)
    paired_fixture(service, now)
    try:
        service.refresh_streams()
        live = service.live_snapshot()
        confirmed, = live["confirmed_signals"]
        assert not live["signals"]
        assert "mapped_at_ms" not in confirmed
        deadline = time.monotonic() + 3
        while not service.store.persisted and time.monotonic() < deadline:
            time.sleep(.01)
        assert service.store.thread.is_alive()
        assert service.store.signal_history()[0]["confirmed_at_ms"] == confirmed["confirmed_at_ms"]
    finally:
        service.close()


@pytest.mark.parametrize("observe_live_pair", [False, True])
def test_published_a_and_b_survive_expiry_and_an_audit_write_failure(
    tmp_path, monkeypatch, observe_live_pair
):
    service = service_fixture(tmp_path / "c")
    parent = NewsHunterService(tmp_path, tmp_path / "terminal")
    service.adapters = DepartmentAdapters(parent)
    if observe_live_pair:
        parent.gold_publication_listener = service._observe_gold_publication
    clock = [NOW // 60000 * 60000 + 30000]
    monkeypatch.setattr(time, "time", lambda: clock[0] / 1000)
    parent.settings(TerminalSettings(confirmationMs=0, warmupSeconds=0, signalThreshold=5))
    parent.start()
    try:
        for revision in (1, 2):
            clock[0] += 300
            assert parent.offer_terminal(observation(revision=revision, now=clock[0]))
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                native = parent.snapshot()["snapshot"]["symbols"]["XAUUSD"].get("provenance", {})
                scalp = parent.scalping.snapshot()["markets"]["XAUUSD"].get("provenance", {})
                if native.get("revision") == scalp.get("revision") == revision:
                    break
                time.sleep(.02)
            assert native.get("revision") == scalp.get("revision") == revision
        expected_a = {row["id"] for row in parent.scalping.history}
        expected_b = {row["signal_id"] for row in parent.history}
        assert expected_a and expected_b
        if observe_live_pair:
            deadline = time.monotonic() + 5
            while service.streams.observed_agreements.empty() and time.monotonic() < deadline:
                time.sleep(.02)
            assert not service.streams.observed_agreements.empty()
        published_at = clock[0]
        clock[0] += 121000

        def deny_source_insert(action, table, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and table == "source_events" else sqlite3.SQLITE_OK

        db = service.streams.connection
        db.set_authorizer(deny_source_insert)
        with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
            service.refresh_streams()
        db.set_authorizer(None)
        service.refresh_streams()
        service.refresh_streams()
        rows = list(db.execute(
            "SELECT department,json_extract(payload,'$.source_id'),pair_id FROM source_events"
        ))
        assert {row[1] for row in rows if row[0] == "A"} == expected_a
        assert {row[1] for row in rows if row[0] == "B"} == expected_b
        assert sum(row[2] is not None for row in rows) == (2 if observe_live_pair else 0)
        live = service.live_snapshot()
        assert not live["confirmed_signals"] and not service.basket_candidate_ids()
        assert not service.basket_signal_changed.is_set()
        if observe_live_pair:
            history, = live["history"]
            assert history["consensus_status"] == "FINAL_BUY"
            assert history["confirmed_at_ms"] == published_at < history["expires_at_ms"]
            assert history["status"] == "SIGNAL_EXPIRED"
        else:
            assert not live["history"]
        assert {row["status"] for row in live["department_a"] + live["department_b"]} == {"SIGNAL_EXPIRED"}
    finally:
        asyncio.run(parent.close())
        service.close()


def test_alignment_refreshes_accepted_market_input_while_signal_journal_is_blocked(tmp_path):
    service = service_fixture(tmp_path)
    department_b = NewsHunterService(tmp_path, tmp_path / "department-b")
    department_b.state = "awaiting_terminal"
    service.adapters = DepartmentAdapters(department_b)
    entered, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(4)

    service.streams.update = blocked
    now = time.time_ns() // 1_000_000
    service.live_quote = tick(now)
    assert department_b.offer_terminal(observation(now=now))
    stream = threading.Thread(target=service.refresh_streams)
    stream.start()
    service.alignment_thread = threading.Thread(target=service._run_live_alignment)
    try:
        assert entered.wait(2)
        service.alignment_thread.start()
        expected_price = observation(now=now).last_price
        deadline = time.monotonic() + 2
        while service.live_sync.get("binance_price") != expected_price and time.monotonic() < deadline:
            time.sleep(.01)
        assert service.live_sync["binance_price"] == expected_price
        assert service.live_sync["mt5_price"] == service.live_quote["price"]
        assert not department_b.inputs
        assert service._live_sync_for_quote({**service.live_quote, "session_id": "old-session"}) == {}
    finally:
        release.set()
        stream.join(4)
        if service.alignment_thread.ident is None:
            service.alignment_thread = None
        service.close()


class FixtureSupervisor:
    def __init__(self,*args,**kwargs):
        self.workers = {}
        FixtureSupervisor.instance = self
    def health(self): return []
    def close(self): pass


def test_live_snapshot_does_not_copy_inactive_rows_outside_display_windows():
    class UnneededCopy:
        def __deepcopy__(self,memo):
            raise AssertionError('An undisplayed row must not be copied on the live path')
    streams = IndependentSignalStreams()
    streams.rows = {str(i):{'id':str(i),'department':'A','status':'INVALID','received_at_ms':i}
                    for i in range(500)}
    streams.rows['0']['hidden_payload'] = UnneededCopy()
    snapshot = streams.snapshot()
    assert len(snapshot['department_a'])==30 and len(snapshot['history'])==100
    assert len(streams.rows)==500 and 'hidden_payload' in streams.rows['0']


def test_slow_live_snapshot_cannot_block_auth_status(tmp_path,monkeypatch):
    app = fixture_host(tmp_path,monkeypatch)
    entered,release = threading.Event(),threading.Event()
    original = app.state.department_c.live_snapshot
    def slow():
        entered.set()
        release.wait(2)
        return original()
    with TestClient(app) as client:
        setup_account(client,tmp_path)
        monkeypatch.setattr(app.state.department_c,'live_snapshot',slow)
        def subscribe():
            with client.websocket_connect('/api/v1/department-c/stream') as socket:
                socket.receive_json()
        subscriber = threading.Thread(target=subscribe)
        subscriber.start()
        try:
            assert entered.wait(1)
            started = time.perf_counter()
            assert client.get('/api/v1/auth/status').status_code==200
            assert time.perf_counter()-started<.75
        finally:
            release.set()
            subscriber.join(3)


def test_authenticated_quote_endpoint_bypasses_the_signal_lock(tmp_path, monkeypatch):
    app = fixture_host(tmp_path, monkeypatch)
    service = app.state.department_c
    quote_path = '/api/v1/department-c/quote'
    response = []
    done = threading.Event()
    with TestClient(app) as client:
        assert client.get(quote_path).status_code == 401
        aid = setup_account(client, tmp_path)
        service.active_account = aid
        stamp = int(time.time() * 1000)
        service.live_quote = tick(stamp, account=aid)

        def request_quote():
            response.append(client.get(quote_path))
            done.set()

        requester = threading.Thread(target=request_quote)
        try:
            with service.live_lock:
                requester.start()
                assert done.wait(2)
        finally:
            requester.join(3)
        assert response[0].status_code == 200
        assert response[0].headers['cache-control'] == 'no-store'
        body = response[0].json()
        assert body['quote']['timestamp_ms'] == stamp
        assert body['mt5_feed']['status'] == 'LIVE'
        assert 'history' not in body and 'execution' not in body


def test_basket_can_read_a_durable_short_lived_candidate_while_display_diagnostics_wait(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    clock = [NOW]
    monkeypatch.setattr('desitraderpro.department_c.service.time.time', lambda: clock[0] / 1000)
    paired_fixture(service, NOW)
    publications = service.adapters.signal_events()
    service.adapters.signal_events = lambda: [
        {**row, 'expires_at_ms': NOW + 4434} for row in publications
    ]
    service.live_quote = tick(NOW, price=2500.2, account=service.active_account)
    entered, release, read = threading.Event(), threading.Event(), threading.Event()
    monitor = service.streams._monitor
    candidates = []

    def slow_diagnostics(*args):
        entered.set()
        assert release.wait(5)
        return monitor(*args)

    def read_candidate():
        identity, = service.basket_candidate_ids()
        candidates.append(service.order_candidate(identity, refresh=False))
        read.set()

    monkeypatch.setattr(service.streams, '_monitor', slow_diagnostics)
    refresh = threading.Thread(target=service.refresh_streams)
    reader = threading.Thread(target=read_candidate)
    try:
        refresh.start()
        assert entered.wait(2)
        assert service.basket_signal_changed.is_set()
        reader.start()
        assert read.wait(2)
        row, = candidates
        assert row['validation'] == 'APPROVED'
        assert row['expires_at_ms'] == NOW + 4434
        clock[0] += 4434
        assert service.basket_candidate_ids() == ()
        with pytest.raises(ValueError, match='SIGNAL_EXPIRED_OR_FEED_STALE'):
            service.order_candidate(row['id'], refresh=False)
    finally:
        release.set()
        refresh.join(3)
        if reader.ident is not None:
            reader.join(3)
        service.close()


def test_recent_authenticated_quote_poll_covers_quiet_tick_without_extending_execution(tmp_path, monkeypatch):
    service = service_fixture(tmp_path)
    service.reader = SimpleNamespace(select=Mock(), shutdown=lambda: None)
    clock = [NOW]
    monkeypatch.setattr('desitraderpro.department_c.service.time.time', lambda: clock[0] / 1000)
    service._select_market_source({
        'account_id': 'fixture-account', 'symbol': 'GOLD',
        'worker_session_id': 'current', 'market_interface': WORKER_MARKET_INTERFACE,
    })

    def sample(session='current', *, verified=None, sampled=None):
        observed = clock[0] if sampled is None else sampled
        proof = observed - 100 if verified is None else verified
        return {'kind': 'tick', 'account_id': 'fixture-account', 'session_id': session,
                'department_c_quote_only': True,
                'payload': {'symbol': 'GOLD', 'time_msc': NOW, 'bid': 2500, 'ask': 2500.1,
                            'source': 'MT5_POLL_SNAPSHOT', 'quote_sample_at_ms': observed,
                            'account_verified_at_ms': proof}}

    try:
        service.submit(sample())
        assert service.quote_snapshot()['mt5_feed']['status'] == 'LIVE'
        clock[0] = NOW + 4878
        service.submit(sample(session='retired'))
        service.submit(sample(sampled=clock[0] - 3100))
        assert service.quote_snapshot()['mt5_feed']['status'] == 'STALE'
        service.submit(sample())
        quiet = service.quote_snapshot()
        assert quiet['mt5_feed']['status'] == 'WAITING_FOR_TICK'
        assert quiet['quote']['timestamp_ms'] == NOW
        assert quiet['quote_age_ms'] == 4878
        assert service.live_snapshot()['execution']['reasons'] == ['FEED_STALE']
        assert not service._quote_is_fresh(quiet['quote'], clock[0])

        clock[0] = quiet['mt5_feed']['poll_valid_until_ms']
        assert service.quote_snapshot()['mt5_feed']['status'] == 'STALE'
        service.submit(sample())
        assert service.quote_snapshot()['mt5_feed']['status'] == 'WAITING_FOR_TICK'
        service.submit({'kind': 'state', 'account_id': 'fixture-account', 'session_id': 'current',
                        'payload': {'status': 'RECONNECTING'}})
        assert service.quote_snapshot()['mt5_feed']['status'] == 'STALE'

        clock[0] = NOW + 15001
        service.submit(sample())
        assert service.quote_snapshot()['mt5_feed']['status'] == 'STALE'
    finally:
        service.close()


def fixture_host(tmp_path,monkeypatch):
    monkeypatch.setattr('desitraderpro.app.Supervisor',FixtureSupervisor)
    app = create_app(tmp_path)
    service = app.state.department_c

    def synchronized_fixture(quote):
        service.live_sync = {**service.latest.get("synchronization", {}),
                             "observed_at_ms": service.latest.get("timestamp_ms"),
                             **{key: quote.get(key) for key in ("account_id", "session_id", "broker_symbol")}}
        return service.live_sync

    monkeypatch.setattr(service, "_update_live_sync", synchronized_fixture)
    return app


def prepare_stream(app,aid):
    service = app.state.department_c
    service.active_account = aid
    service.catalog = [{'id':aid,'mapping':{'available':True,'symbol':'GOLD'},'status':'CONNECTED_READ_ONLY'}]
    now = int(time.time()*1000)
    paired_fixture(service, now)
    service.live_quote = tick(now,price=2500.2,account=aid)
    deadline = time.monotonic() + 2
    while not service._live_sync_for_quote(service.live_quote) and time.monotonic() < deadline:
        time.sleep(.01)
    service.refresh_streams()
    service.store.jobs.join()
    return service.live_snapshot()['signals'][0]['id']


def test_execution_requires_owner_confirmation_and_authorization(tmp_path,monkeypatch):
    app = fixture_host(tmp_path,monkeypatch)
    with TestClient(app) as client:
        aid = setup_account(client,tmp_path)
        identity = prepare_stream(app,aid)
        assert client.post(f'/api/v1/department-c/signals/{identity}/execute',json={'confirmed':False}).status_code==409
        result = client.post(f'/api/v1/department-c/signals/{identity}/execute',json={'confirmed':True})
        assert result.status_code==409 and 'UNIFIED_SIGNALS_ROUTE_THROUGH_MT5_BASKET_ENGINE' in result.json()['detail']
        assert not app.state.execution.commands(aid)
        assert client.post('/api/v1/department-c/execution/auto',json={'enabled':True,'confirmed':False}).status_code==409


def test_same_upstream_signal_cannot_queue_duplicate_orders_across_capture_sessions(tmp_path,monkeypatch):
    app = fixture_host(tmp_path,monkeypatch)
    with TestClient(app) as client:
        aid = setup_account(client,tmp_path)
        identity = prepare_stream(app,aid)
        commands = queue.Queue()
        FixtureSupervisor.instance.workers[aid] = {'process':SimpleNamespace(is_alive=lambda:True),'commands':commands,'status':'SIMULATED'}
        monkeypatch.setattr(app.state.execution,'gate',Mock(return_value={'identity_hash':'ISOLATED_OWNER_ONLY'}))
        first = client.post(f'/api/v1/department-c/signals/{identity}/execute',json={'confirmed':True})
        second = client.post(f'/api/v1/department-c/signals/{identity}/execute',json={'confirmed':True})
        assert first.status_code==second.status_code==409
        assert commands.qsize()==0
        service = app.state.department_c
        service.live_quote = {**service.live_quote,'session_id':'NEW_SIMULATED_SESSION'}
        service.refresh_streams()
        service.store.jobs.join()
        assert service.live_snapshot()['signals']==[]
        third = client.post(f'/api/v1/department-c/signals/{identity}/execute',json={'confirmed':True})
        assert third.status_code==409
        assert commands.qsize()==0 and not app.state.execution.commands(aid)
