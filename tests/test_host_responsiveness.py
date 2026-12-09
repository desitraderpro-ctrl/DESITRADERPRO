"""Local fixtures reproduce writer contention and a blocked quote reader."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.db import Database, utc_now
from desitraderpro.execution_store import ExecutionStore
from desitraderpro.orderflow.binance import BinanceFeed


def test_public_network_callback_cannot_block_the_calling_loop(monkeypatch):
    entered, release = threading.Event(), threading.Event()
    feed = BinanceFeed(SimpleNamespace(submit=lambda event: True))
    calls = []

    async def blocked_network():
        calls.append(threading.get_ident())
        entered.set()
        # Reproduce a native TLS/decompression callback that does not yield.
        if not release.wait(timeout=5):
            raise TimeoutError("Isolated network callback was not released")
        await asyncio.sleep(100)

    monkeypatch.setattr(feed, "run", blocked_network)

    async def check():
        owner = threading.get_ident()
        feed.start()
        first = feed.task
        assert await asyncio.to_thread(entered.wait, 2)
        try:
            feed.start()
            assert feed.task is first
            assert calls == [calls[0]] and calls[0] != owner
            await asyncio.wait_for(asyncio.sleep(0), timeout=0.5)
        finally:
            release.set()
            await feed.close()
        assert not feed._thread.is_alive()
        assert feed._loop.is_closed()

    asyncio.run(check())


def test_audit_reads_use_committed_wal_snapshot_while_writer_is_busy(tmp_path):
    db = Database(tmp_path / "fixture.sqlite3")
    store = ExecutionStore(db)
    store.event(None, "FIRST_FIXTURE_EVENT")
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.connection() as writer:
            # Hold both the Python writer lock and an uncommitted SQLite write.
            writer.execute("INSERT INTO settings VALUES('fixture_pending','true')")
            future = pool.submit(lambda: (store.verify_chain(), store.audit_events(None)))
            result = future.result(timeout=1)
        assert result == (True, [])
    store.event(None, "SECOND_FIXTURE_EVENT")
    assert store.verify_chain()
    # Only the isolated fixture removes immutability to simulate old-link corruption.
    with db.connection() as writer:
        writer.execute("DROP TRIGGER immutable_execution_events_update")
        writer.execute("UPDATE execution_events SET payload='{} ' WHERE sequence=1")
    assert store.verify_chain() is False


def test_blocked_websocket_quote_read_does_not_block_http(tmp_path, monkeypatch):
    app = create_app(tmp_path, start_workers=False)
    entered, release = threading.Event(), threading.Event()
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("viewer"))
        original = app.state.db.setting

        def slow_quote_setting(key, default=None):
            if key == "mt5_symbol_aliases":
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Isolated quote reader was not released")
            return original(key, default)

        monkeypatch.setattr(app.state.db, "setting", slow_quote_setting)
        with ThreadPoolExecutor(max_workers=1) as pool:
            with client.websocket_connect("/api/v1/ws") as socket:
                assert socket.receive_json()["event_type"] == "system.health"
                assert entered.wait(timeout=2)
                future = pool.submit(client.get, "/api/v1/auth/status")
                try:
                    response = future.result(timeout=1)
                    assert response.status_code == 200
                    assert response.json()["authenticated"]
                finally:
                    release.set()
                assert socket.receive_json()["event_type"] == "market.quotes"


def test_slow_large_chart_response_encoding_does_not_block_http(tmp_path, monkeypatch):
    from fastapi.responses import JSONResponse

    app = create_app(tmp_path, start_workers=False)
    entered, release = threading.Event(), threading.Event()
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("viewer"))
        with app.state.db.connection() as db:
            db.execute("INSERT INTO brokers VALUES('fixture','SIMULATED')")
            db.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)", (utc_now(),))
            db.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) "
                       "VALUES('fixture','fixture','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','fixture','fixture','[]','{}',?)", (utc_now(),))
        app.state.db.add("market_bars", {"bars": [], "latency_fixture": True},
                         account_id="fixture", symbol="GOLD", state="M1")
        original = JSONResponse.render

        def slow_render(response, content):
            if isinstance(content, dict) and content.get("latency_fixture"):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("Isolated response encoding was not released")
            return original(response, content)

        monkeypatch.setattr(JSONResponse, "render", slow_render)
        with ThreadPoolExecutor(max_workers=2) as pool:
            chart = pool.submit(client.get, "/api/v1/market/GOLD/bars?account_id=fixture&timeframe=M1")
            assert entered.wait(timeout=2)
            check = pool.submit(client.get, "/api/v1/auth/status")
            try:
                assert check.result(timeout=1).status_code == 200
            finally:
                release.set()
            assert chart.result(timeout=2).json()["latency_fixture"]


def test_execution_status_does_not_wait_for_full_audit_scan(tmp_path, monkeypatch):
    app = create_app(tmp_path, start_workers=False)
    entered, release = threading.Event(), threading.Event()
    calls = []
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("viewer"))
        with app.state.db.connection() as db:
            db.execute("INSERT INTO brokers VALUES('fixture','SIMULATED')")
            db.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)", (utc_now(),))
            db.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) "
                       "VALUES('fixture','fixture','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','fixture','fixture','[]','{}',?)", (utc_now(),))

        def slow_audit():
            calls.append(1)
            entered.set()
            release.wait(timeout=5)
            return False

        monkeypatch.setattr(app.state.execution, "verify_chain", slow_audit)
        try:
            summary = client.get("/api/v1/accounts/fixture/execution?summary=true")
            assert summary.status_code == 200
            assert summary.json()["verification_fresh"] is False
            assert {"commands", "audit", "audit_check_status"}.isdisjoint(summary.json())
            assert not entered.is_set()
            first = client.get("/api/v1/accounts/fixture/execution")
            assert first.status_code == 200
            assert entered.wait(timeout=1)
            assert first.json()["audit_check_status"] == "CHECKING"
            assert first.json()["audit_chain_valid"] is None
            assert client.get("/api/v1/accounts/fixture/execution").status_code == 200
            assert client.get("/api/v1/auth/status").status_code == 200
            assert calls == [1]
        finally:
            release.set()
        app.state.execution.close()
        checked = client.get("/api/v1/accounts/fixture/execution").json()
        assert checked["audit_check_status"] == "COMPLETE"
        assert checked["audit_chain_valid"] is False


def test_slow_catalog_serialization_does_not_hold_database_writer(tmp_path, monkeypatch):
    import json

    app = create_app(tmp_path, start_workers=False)
    entered, release = threading.Event(), threading.Event()
    with TestClient(app):
        with app.state.db.connection() as db:
            db.execute("INSERT INTO brokers VALUES('fixture','SIMULATED')")
            db.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)", (utc_now(),))
            db.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) "
                       "VALUES('fixture','fixture','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','fixture','fixture','[]','{}',?)", (utc_now(),))
        other = Database(tmp_path / "desitraderpro.sqlite3")
        original = json.dumps

        def slow_catalog(value, *args, **kwargs):
            if isinstance(value, dict) and value.get("_slow_catalog_fixture"):
                entered.set()
                release.wait(timeout=5)
            return original(value, *args, **kwargs)

        monkeypatch.setattr(json, "dumps", slow_catalog)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                catalog = pool.submit(app.state.on_event, {"account_id": "fixture", "kind": "symbols",
                    "payload": {"specs": [{"name": "GOLD", "_slow_catalog_fixture": True}]}})
                assert entered.wait(timeout=1)
                try:
                    pool.submit(other.set_setting, "verification_fixture", 1).result(timeout=1)
                finally:
                    release.set()
                catalog.result(timeout=2)
        finally:
            release.set()
            other.close()


def test_native_transport_batch_updates_actual_quote_once(tmp_path):
    import time
    app = create_app(tmp_path,start_workers=False)
    with TestClient(app) as client:
        with app.state.db.connection() as db:
            db.execute("INSERT INTO brokers VALUES('fixture','SIMULATED')")
            db.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)",(utc_now(),))
            db.execute("INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,terminal_path,symbols,risk,created) "
                       "VALUES('fixture','fixture','SIMULATED',1,'SIMULATED','DEMO','DISCONNECTED','fixture','fixture','[\"GOLD\"]','{}',?)",(utc_now(),))
        now = int(time.time()*1000)
        ticks = [{'kind':'tick','payload':{'account_id':'fixture','session_id':'SIMULATED',
                 'symbol':'GOLD','time_msc':now+i,'sequence':i+1,'bid':str(4000+i),'ask':str(4000.2+i),'source':'MT5_MQL5_ON_TICK'}}
                 for i in range(2)]
        app.state.on_event({'kind':'native_data_batch','account_id':'fixture','session_id':'SIMULATED', 'payload':{'events':ticks}})
        client.cookies.set('dtp_session',app.state.sessions.create('viewer'))
        quotes = client.get('/api/v1/market/quotes').json()
        assert len(quotes) == 1
        assert quotes[0]['bid'] == '4001' and quotes[0]['sequence'] == 2


def test_login_and_status_do_not_wait_behind_market_writer(tmp_path):
    import secrets
    app = create_app(tmp_path,start_workers=False)
    password = secrets.token_urlsafe(24)
    with TestClient(app) as client:
        assert client.post('/api/v1/auth/setup',json={'password':password}).status_code == 200
        assert client.post('/api/v1/auth/logout').status_code == 200
        with ThreadPoolExecutor(max_workers=2) as pool:
            with app.state.db.connection() as writer:
                writer.execute("INSERT INTO settings VALUES('SIMULATED_MARKET_BUSY','true')")
                assert pool.submit(client.get,'/api/v1/auth/status').result(timeout=2).status_code == 200
                response = pool.submit(client.post,'/api/v1/auth/login',json={'password':password}).result(timeout=2)
                assert response.status_code == 200 and 'dtp_session' in response.cookies
        # Shutdown drains the authentication audit worker into the same immutable log.
    assert any(row['action']=='SIGN_IN' for row in app.state.db.records('audit_logs'))
