"""Isolated cache/quote delivery tests. Never connect a terminal or execute."""
import time
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.db import Database, utc_now
from desitraderpro.market_cache import MarketCacheWriter


def test_latest_cache_values_wait_for_writer_without_blocking_submit(tmp_path):
    db = Database(tmp_path/'fixture.sqlite3')
    cache = MarketCacheWriter(db)
    try:
        with db.connection() as writer:
            writer.execute("INSERT INTO settings VALUES('busy','true')")
            for i in range(50):
                cache.submit('latest',[('INSERT OR REPLACE INTO settings VALUES(?,?)',('latest',str(i)),False)])
            assert cache.health()['pending'] <= 1
            assert not cache.flush(.05)
        assert cache.flush(3)
        assert db.setting('latest') == 49
    finally:
        cache.close()
        db.close()


def test_production_market_callback_delivers_quotes_while_cache_writer_is_busy(tmp_path):
    # Do not enter the application lifespan: no networks, MT5 workers or feeds start.
    app = create_app(tmp_path,start_workers=True)
    db = app.state.db
    cache = app.state.market_cache
    client = TestClient(app)
    try:
        with db.connection() as writer:
            writer.execute("INSERT INTO brokers VALUES('fixture','SIMULATED')")
            writer.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)",(utc_now(),))
            writer.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) "
                           "VALUES('fixture','fixture','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','fixture','fixture','[\"GOLD\"]','{}',?)",(utc_now(),))
        client.cookies.set('dtp_session',app.state.sessions.create('viewer'))
        with ThreadPoolExecutor(max_workers=1) as pool:
            with db.connection() as writer:
                writer.execute("INSERT INTO settings VALUES('busy','true')")
                event={'account_id':'fixture','session_id':'SIMULATED','kind':'symbols',
                       'payload':{'specs':[{'name':'GOLD'}]}}
                pool.submit(app.state.on_event,event).result(timeout=1)
                now=int(time.time()*1000)
                tick={**event,'kind':'tick','payload':{'account_id':'fixture','session_id':'SIMULATED',
                    'symbol':'GOLD','bid':'4000','ask':'4000.2','sequence':1,'time_msc':now,'source':'MT5_MQL5_ON_TICK'}}
                pool.submit(app.state.on_event,tick).result(timeout=1)
                quotes=client.get('/api/v1/market/quotes').json()
                assert len(quotes)==1 and quotes[0]['bid']=='4000'
                assert quotes[0]['time_msc']==now and quotes[0]['age_ms']<2000
        assert cache.flush(3)
        assert db.setting('quote_cache')['fixture:GOLD']['time_msc']==now
    finally:
        cache.close()
        client.close()
        db.close()
