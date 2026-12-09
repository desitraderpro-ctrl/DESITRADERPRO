import queue
import threading
import time
from collections import namedtuple
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from desitraderpro.department_c.mt5_reader import WORKER_QUOTE_MAX_AGE_MS, current_quote
from desitraderpro.mt5_connector import (
    BrokerClock,
    ConnectorFailure,
    MT5Connector,
    symbol_mapping,
)
from desitraderpro.worker import current_terminal_worker

TICK_DTYPE=[('time_msc','i8'),('bid','f8'),('ask','f8'),('last','f8'),('volume','i8'),('volume_real','f8')]


def vendor():
    mt5=Mock()
    mt5.ACCOUNT_TRADE_MODE_DEMO=0
    mt5.COPY_TICKS_ALL=3
    mt5.TIMEFRAME_M1=1
    mt5.initialize.return_value=True
    mt5.account_info.return_value=SimpleNamespace(login=123,server='Fixture',company='Fixture Broker',currency='USD',trade_mode=0)
    mt5.terminal_info.return_value=SimpleNamespace(path='C:/Fixture',data_path='C:/Fixture/Data',connected=True,company='Fixture Broker')
    mt5.last_error.return_value=(-10004,'private vendor error')
    mt5.copy_ticks_from.return_value=np.array([],dtype=TICK_DTYPE)
    return mt5


def test_gold_quote_age_allowance_applies_only_to_verified_worker_samples(monkeypatch):
    mt5 = vendor()
    connector = MT5Connector(mt5)
    connector.clock.native(7200)
    wall = 1_700_000_000_000
    broker_time = wall + 7_200_000
    monkeypatch.setattr("desitraderpro.department_c.mt5_reader.time", Mock(time=lambda: wall / 1000))
    args = (connector, "XAUUSD", "fixture", "session")
    mt5.symbol_info_tick.return_value = SimpleNamespace(
        bid=3763.20, ask=3763.48, time_msc=broker_time-5_000)
    quotes, previous = current_quote(*args, None)
    assert len(quotes) == 1
    assert "quote_sample_at_ms" not in quotes[0] and "account_verified_at_ms" not in quotes[0]
    assert current_quote(*args, previous) == ([], previous)

    mt5.symbol_info_tick.return_value.time_msc = broker_time-WORKER_QUOTE_MAX_AGE_MS
    assert current_quote(*args, previous) == ([], previous)
    quotes, previous = current_quote(*args, previous, account_verified_at_ms=wall-50)
    assert quotes[0]["time_msc"] == wall - WORKER_QUOTE_MAX_AGE_MS
    assert quotes[0]["broker_time_msc"] == broker_time - WORKER_QUOTE_MAX_AGE_MS
    assert quotes[0]["quote_sample_at_ms"] == wall
    assert quotes[0]["account_verified_at_ms"] == wall - 50

    mt5.symbol_info_tick.return_value.time_msc -= 1
    assert current_quote(*args, previous, account_verified_at_ms=wall-50, repeat=True) == ([], previous)


def test_current_login_detection_supplies_no_credentials_and_checks_identity():
    mt5=vendor()
    connector=MT5Connector(mt5)
    result=connector.attach('C:/Fixture/terminal64.exe')
    assert result['broker']=='Fixture Broker'
    assert (result['login'],result['server'],result['currency'])==(123,'Fixture','USD')
    assert mt5.initialize.call_args.kwargs=={'path':'C:/Fixture/terminal64.exe','timeout':15000}
    with pytest.raises(ConnectorFailure,match='ACCOUNT_IDENTITY_MISMATCH'):
        connector.account(999,'Fixture')
    mt5.order_send.assert_not_called()
    mt5.login.assert_not_called()


def test_disconnection_is_retryable_and_errors_are_redacted():
    mt5=vendor()
    mt5.initialize.return_value=False
    with pytest.raises(ConnectorFailure) as error:
        MT5Connector(mt5).attach('C:/Fixture/terminal64.exe')
    assert error.value.retryable
    assert error.value.retcode==-10004
    assert 'private' not in str(error.value)


def test_aliases_exact_suffix_prefix_and_unavailable_instruments():
    specs=[{'name':'GOLDmicro'},{'name':'GOLD'},{'name':'Gold Fields'},{'name':'GoldmSachs'},{'name':'m.EURUSD'},{'name':'GBPUSD.pro'},
           {'name':'BTCUSDdisabled','trade_mode':0},{'name':'BITCOIN'}]
    mapping=symbol_mapping(specs)
    assert mapping['XAUUSD']['symbol']=='GOLD'
    assert not {'Gold Fields','GoldmSachs'} & set(mapping['XAUUSD']['alternatives'])
    assert mapping['EURUSD']['symbol']=='m.EURUSD'
    assert mapping['GBPUSD']['symbol']=='GBPUSD.pro'
    assert mapping['BTCUSD']['symbol']=='BITCOIN'
    assert symbol_mapping([])['XAUUSD']['available'] is False


def test_clock_uses_advancing_quotes_and_never_calibrates_old_snapshot():
    clock=BrokerClock()
    now=int(time.time()*1000)
    for n in range(4):
        clock.observe('GOLD',now-3600000,now+n*1000)
    assert clock.offset is None
    clock.observe('GOLD',now+7200000,now)
    clock.observe('GOLD',now+7200500,now+500)
    assert clock.offset==7200
    assert clock.fields(now+7200500)['time_msc']==now+500
    clock.native(10800)
    assert clock.method=='MQL5_SERVER_GMT_CLOCK'
    assert clock.offset==10800


def test_official_ticks_preserve_same_millisecond_records_and_volume(monkeypatch):
    mt5=vendor()
    connector=MT5Connector(mt5)
    now=int(time.time()*1000)
    Tick=namedtuple('Tick','time_msc bid ask last volume volume_real')
    mt5.symbol_info_tick.return_value=Tick(now+7200000,100,101,0,2,0)
    rows=np.array([(now+7200000,100,101,0,2,0),(now+7200000,100.5,101.5,101,3,4)],dtype=TICK_DTYPE)
    mt5.copy_ticks_from.return_value=rows
    data=connector.ticks(['GOLD'],'a','s',7200)
    assert len(data)==2
    assert [t['tick_ordinal'] for t in data] == [1, 2]
    assert all(t['time_msc']==now and t['source']=='MT5_PYTHON_COPY_TICKS' for t in data)
    assert data[0]['volume_real'] is None
    assert data[1]['volume_real']=='4.0'
    assert mt5.copy_ticks_from.call_args.args[2]<=4096
    # The inclusive cursor must not deliver those two rows again as raw ticks.
    again=connector.ticks(['GOLD'],'a','s',7200)
    assert not any(t['source']=='MT5_PYTHON_COPY_TICKS' for t in again)
    mt5.order_send.assert_not_called()


def test_utc_candles_include_forming_bar_and_actual_tick_volume():
    mt5=vendor()
    connector=MT5Connector(mt5)
    connector.clock.native(7200)
    now=int(time.time())
    bucket=now//60*60
    mt5.copy_rates_from_pos.return_value=np.array(
        [(bucket-60+7200,1,2,.5,1.5,20,5,0),(bucket+7200,1.5,2,.8,1.7,3,6,12)],
        dtype=[('time','i8'),('open','f8'),('high','f8'),('low','f8'),('close','f8'),('tick_volume','i8'),('spread','i8'),('real_volume','i8')])
    history=connector.candles('GOLD','M1')
    assert history['time_basis']=='UTC'
    assert history['bars'][0]['time']==bucket-60
    assert history['bars'][0]['closed'] is True
    assert history['bars'][1]['closed'] is False
    assert history['bars'][1]['real_volume']==12
    assert history['bars'][0]['real_volume'] is None
    assert mt5.copy_rates_from_pos.call_args.args==('GOLD',1,0,300)


def test_current_terminal_worker_reconnects_without_starting_or_stopping_terminal(monkeypatch):
    import desitraderpro.worker as worker_module
    stop=threading.Event()
    connector=Mock()
    connector.attach.side_effect=[ConnectorFailure('BROKER_DISCONNECTED',retryable=True),{'mode':'DEMO'}]
    connector.catalog.return_value=[{'name':'EURUSD'}]
    connector.clock.offset=0
    connector.ticks.return_value=[]
    connector.books.return_value=[]
    connector.candles.return_value=None
    connector.health.return_value={'provider':'MetaTrader5'}
    mt5=vendor()
    mt5.positions_get.return_value=()
    mt5.orders_get.return_value=()
    mt5.history_deals_get.return_value=()
    monkeypatch.setattr(worker_module,'MT5Connector',lambda _:connector)
    monkeypatch.setattr(worker_module,'_terminal_running',lambda _:True)
    launch=Mock()
    monkeypatch.setattr(worker_module,'_launch_terminal',launch)
    original_wait=stop.wait
    monkeypatch.setattr(stop,'wait',lambda seconds: original_wait(0) if seconds!=.2 else (stop.set() or True))
    events=[]
    current_terminal_worker({'id':'a','login':123,'server':'Fixture','mode':'DEMO','symbols':'[]','terminal_path':'C:/Fixture/terminal64.exe'},mt5,queue.Queue(),stop,lambda kind,payload:events.append((kind,payload)))
    assert connector.attach.call_count==2
    assert any(k=='state' and p['status']=='RECONNECTING' for k,p in events)
    assert any(k=='state' and p['status']=='CONNECTED_READ_ONLY' for k,p in events)
    launch.assert_not_called()
    mt5.order_send.assert_not_called()


def test_historical_catchup_cannot_suppress_a_fresh_current_quote():
    mt5 = vendor()
    connector = MT5Connector(mt5)
    now = int(time.time()*1000)
    broker_now = now+7200000
    Tick = namedtuple('Tick', 'time_msc bid ask last volume volume_real')
    mt5.symbol_info_tick.return_value = Tick(broker_now, 100, 101, 0, 2, 0)
    connector.cursors['GOLD'] = (broker_now-60000, 0)
    mt5.copy_ticks_from.return_value = np.array([
        (broker_now-60000, 90, 91, 0, 1, 0),
        (broker_now-59000, 91, 92, 0, 1, 0)], dtype=TICK_DTYPE)
    market_events = []
    connector.market_emit = lambda kind, value: market_events.append(value)
    result = connector.ticks(['GOLD'], 'a', 's', 7200)
    assert len(result) == 1 and result[0]['source'] == 'MT5_POLL_SNAPSHOT'
    assert result[0]['time_msc'] == now and result[0]['bid'] == '100'
    assert connector.cursors['GOLD'] == (broker_now-59000, 1)
    assert [e['time_msc'] for e in market_events[:2]] == [now-60000, now-59000]
    # The unchanged current snapshot is not republished on the next catch-up turn.
    assert connector.ticks(['GOLD'], 'a', 's', 7200) == []
    mt5.order_send.assert_not_called()


def test_batched_fallback_preserves_all_observations_and_live_quote(monkeypatch):
    now = int(time.time()*1000)
    monkeypatch.setattr('desitraderpro.mt5_connector.time.time', lambda: now/1000)
    Tick = namedtuple('Tick', 'time_msc bid ask last volume volume_real')
    rows = np.array([(now+7200000-60000+i, 90+i/1000, 91+i/1000, 0, 1, 0)
                     for i in range(512)], dtype=TICK_DTYPE)
    original, batched = [], []
    results = []
    for batch in (False, True):
        mt5 = vendor()
        mt5.symbol_info_tick.return_value = Tick(now+7200000,100,101,0,2,0)
        mt5.copy_ticks_from.return_value = rows
        connector = MT5Connector(mt5)
        connector.cursors['GOLD'] = (now+7200000-60000,0)
        if batch:
            connector.market_batch_emit = lambda kind, value: batched.append((kind,value))
        else:
            connector.market_emit = lambda kind, value: original.append(value)
        results.append(connector.ticks(['GOLD'],'a','s',7200))
        mt5.order_send.assert_not_called()
    assert len(original) == 513
    assert len(batched) == 3 and all(k == 'market_tick_batch' for k,_ in batched)
    assert all(len(value['ticks']) <= 256 for _,value in batched)
    assert [observation for _,value in batched for observation in value['ticks']] == original
    assert results[0] == results[1] and results[0][0]['source'] == 'MT5_POLL_SNAPSHOT'


def test_historical_catchup_never_relabels_a_stale_snapshot_as_fresh():
    mt5 = vendor()
    connector = MT5Connector(mt5)
    now = int(time.time()*1000)
    Tick = namedtuple('Tick', 'time_msc bid ask last volume volume_real')
    mt5.symbol_info_tick.return_value = Tick(now+7200000-20000, 100, 101, 0, 2, 0)
    connector.cursors['GOLD'] = (now+7200000-60000, 0)
    mt5.copy_ticks_from.return_value = np.array([
        (now+7200000-60000, 90, 91, 0, 1, 0)], dtype=TICK_DTYPE)
    assert connector.ticks(['GOLD'], 'a', 's', 7200) == []
    mt5.order_send.assert_not_called()
