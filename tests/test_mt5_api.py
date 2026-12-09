import secrets
import time
from unittest.mock import Mock

from fastapi.testclient import TestClient

import desitraderpro.app as app_module


def test_detection_attachment_and_account_data_preserve_database(monkeypatch,tmp_path):
    terminal=tmp_path/'terminal64.exe'
    terminal.write_bytes(b'SYNTHETIC TERMINAL')
    account={'broker':'Fixture Broker','login':123,'server':'Fixture','currency':'USD','mode':'DEMO',
             'terminal_path':str(terminal.resolve()),'data_path':str(tmp_path),'connected':True}
    process=Mock()
    process.info={'exe':str(terminal)}
    monkeypatch.setattr(app_module.psutil,'process_iter',lambda _: [process])
    probe=Mock(return_value={'ok':True,'account':account})
    monkeypatch.setattr(app_module,'probe_terminal',probe)
    save_password=Mock(side_effect=AssertionError('Current terminal must not store a password'))
    monkeypatch.setattr(app_module.Vault,'put',save_password)
    app=app_module.create_app(tmp_path/'db',start_workers=False)
    with TestClient(app) as client:
        assert client.post('/api/v1/system/mt5/detect',json={'terminal_path':str(terminal)}).status_code==401
        assert client.post('/api/v1/auth/setup',json={'password':secrets.token_urlsafe(24)}).status_code==200
        running=client.get('/api/v1/system/mt5/running-terminals').json()
        assert running==[str(terminal.resolve())]
        detection=client.post('/api/v1/system/mt5/detect',json={'terminal_path':str(terminal)})
        assert detection.status_code==200
        detected=detection.json()
        assert detected['currency']=='USD' and 'password' not in detected
        attached=client.post('/api/v1/accounts/attach-mt5',json={'detection_id':detected['detection_id']})
        assert attached.status_code==202
        aid=attached.json()['account_id']
        # Reattaching the same identity reuses the existing database account.
        again=client.post('/api/v1/accounts/attach-mt5',json={'detection_id':detected['detection_id']})
        assert again.json()['account_id']==aid
        assert len(client.get('/api/v1/accounts').json())==1
        saved=client.get('/api/v1/accounts').json()[0]
        assert saved['connection_mode']=='CURRENT_TERMINAL'
        assert 'credential_ref' not in saved
        with app.state.db.connection() as c:
            assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
            assert c.execute('select count(*) from orders').fetchone()[0]==0
        app.state.on_event({'account_id':aid,'kind':'snapshot','payload':{'account':{'company':'Fixture Broker','currency':'USD'},'positions':[],'as_of':'2026-11-13T00:00:00Z'}})
        app.state.on_event({'account_id':aid,'kind':'symbols','payload':{'specs':[{'name':'GOLD','point':.01}]}})
        app.state.on_event({'account_id':aid,'kind':'symbol_mapping','payload':{'mapping':{'XAUUSD':{'symbol':'GOLD','available':True,'alternatives':['GOLD']}}}})
        with app.state.db.connection() as c:
            c.execute('update accounts set symbols=?,status=? where id=?',('["GOLD"]','CONNECTED_READ_ONLY',aid))
        now=int(time.time()*1000)
        visual_quotes = Mock(wraps=app.state.institutional.offer_broker_quote)
        monkeypatch.setattr(app.state.institutional, 'offer_broker_quote', visual_quotes)
        app.state.on_event({'account_id':aid,'session_id':'s','kind':'tick','payload':{'account_id':aid,'session_id':'s','symbol':'GOLD','bid':'100','ask':'100.02','time_msc':now,'sequence':1,'source':'MT5_PYTHON_COPY_TICKS'}})
        assert visual_quotes.call_args.args[0]['instrument'] == 'XAUUSD'
        assert visual_quotes.call_args.args[0]['symbol'] == 'GOLD'
        assert visual_quotes.call_args.args[0]['broker'] == 'Fixture Broker'
        app.state.on_event({'account_id':aid,'session_id':'s','kind':'tick','payload':{'account_id':aid,'session_id':'s','symbol':'GOLD','bid':'100','ask':'100.02','time_msc':now,'sequence':1,'source':'MT5_PYTHON_COPY_TICKS'}})
        assert visual_quotes.call_count == 1  # rejected duplicate cannot validate a visual signal
        quote=client.get('/api/v1/market/quotes').json()[0]
        assert quote['instrument']=='XAUUSD'
        assert abs(quote['spread_points']-2)<1e-8
        assert quote['updated_at_utc'].endswith('+00:00')
        assert client.get(f'/api/v1/market/GOLD/ticks?account_id={aid}').json()['ticks'][0]['source']=='MT5_PYTHON_COPY_TICKS'
        assert client.get(f'/api/v1/market/GOLD/ticks?account_id={aid}&count=1001').status_code==422
        writes=Mock(wraps=app.state.db.set_setting)
        monkeypatch.setattr(app.state.db,'set_setting',writes)
        for sequence in range(2,202):
            app.state.on_event({'account_id':aid,'session_id':'s','kind':'tick','payload':{'account_id':aid,'session_id':'s','symbol':'GOLD','bid':'100','ask':'100.02','time_msc':int(time.time()*1000),'sequence':sequence,'source':'MT5_PYTHON_COPY_TICKS'}})
        assert len(client.get(f'/api/v1/market/GOLD/ticks?account_id={aid}&count=1000').json()['ticks'])==201
        assert sum(call.args[0]=='quote_cache' for call in writes.call_args_list)<10
        # Deep history survives short incremental updates, and the forming bar
        # must never enter the existing closed-candle strategy calculation.
        history=[{'time':1700000000+i*60,'open':'100','high':'101','low':'99','close':'100','tick_volume':1,'closed':i<499} for i in range(500)]
        event={'account_id':aid,'kind':'bars','payload':{'symbol':'GOLD','timeframe':'M5','bars':history,'source':'MT5_BROKER_OHLC','time_basis':'UTC'}}
        app.state.on_event(event)
        app.state.on_event({**event,'payload':{**event['payload'],'bars':history[-300:]}})
        assert len(client.get(f'/api/v1/market/GOLD/bars?account_id={aid}').json()['bars'])==500
        saved_history = app.state.db.records('market_bars')[0]
        # Poll time is not a new candle observation, but corrected prices are.
        app.state.on_event({**event,'payload':{**event['payload'],'bars':history[-300:], 'updated_at_utc':'2026-11-15T00:00:00Z'}})
        assert app.state.db.records('market_bars')[0]['id'] == saved_history['id']
        revised = [dict(bar) for bar in history[-300:]]
        revised[-1]['close'] = '100.5'
        app.state.on_event({**event,'payload':{**event['payload'],'bars':revised}})
        assert app.state.db.records('market_bars')[0]['id'] != saved_history['id']
        assert client.get(f'/api/v1/market/GOLD/bars?account_id={aid}').json()['bars'][-1]['close'] == '100.5'
        monkeypatch.setattr(app_module,'features',lambda bars:{'status':'DERIVED','input_count':len(bars)})
        assert client.get(f'/api/v1/market/GOLD/features?account_id={aid}').json()['input_count']==499
        health=client.get(f'/api/v1/accounts/{aid}/market-data').json()
        assert health['currency']=='USD' and health['streaming_status']=='STREAMING'
        assert health['execution_enabled'] is False
        assert client.post(f'/api/v1/accounts/{aid}/history?symbol=GOLD&timeframe=M5&count=50000').status_code==422
        assert client.post('/api/v1/accounts/attach-mt5',json={'detection_id':'unknown'}).status_code==422
    save_password.assert_not_called()


def test_failed_terminal_detection_reports_sanitized_log(monkeypatch,tmp_path):
    terminal=tmp_path/'terminal64.exe'
    terminal.write_bytes(b'FIXTURE')
    process=Mock()
    process.info={'exe':str(terminal)}
    monkeypatch.setattr(app_module.psutil,'process_iter',lambda _:[process])
    monkeypatch.setattr(app_module,'probe_terminal',lambda _: {'ok':False,'code':'MT5_ATTACH_FAILED','retcode':-10004})
    app=app_module.create_app(tmp_path/'db',start_workers=False)
    with TestClient(app) as client:
        client.post('/api/v1/auth/setup',json={'password':secrets.token_urlsafe(24)})
        response=client.post('/api/v1/system/mt5/detect',json={'terminal_path':str(terminal)})
        assert response.status_code==503 and response.json()['detail']=='MT5_ATTACH_FAILED'
        assert app.state.db.records('system_events')[0]['payload']['retcode']==-10004
        assert client.get('/api/v1/accounts').json()==[]
