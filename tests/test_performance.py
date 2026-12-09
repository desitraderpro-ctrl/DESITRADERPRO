import asyncio
import json
import time
from decimal import Decimal
from threading import Event

from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.db import utc_now
from desitraderpro.department_c.store import packed
from desitraderpro.performance import (
    DashboardSnapshots,
    closed_position,
    exchange_performance,
    summaries,
)


def deal(ticket, position, entry, ms, *, gross=0, commission=0, fee=0, swap=0, volume=".02"):
    return dict(ticket=ticket, position_id=position, entry=entry, time_msc=ms, symbol="GOLD",
                volume=volume, type=0 if entry == 0 else 1, profit=gross, commission=commission,
                swap=swap, fee=fee)


def test_reconciled_win_rate_uses_complete_volume_and_all_recorded_costs():
    first = deal(1, 1, 0, 1000, commission="-.10")
    part = deal(2, 1, 1, 2000, gross=".10", volume=".01")
    assert closed_position([first, part]) is None
    complete = closed_position([first, part, deal(3, 1, 1, 3000, gross=".25", fee="-.03",
                                                  swap="-.01", volume=".01")])
    loss = closed_position([deal(4, 2, 0, 3000), deal(5, 2, 1, 4000, gross="-.30")])
    assert complete["net"] == Decimal(".21")
    assert complete["duration_seconds"] == 2
    assert closed_position([deal(5, 2, 1, 4000, gross="-.30")]) is None
    result = summaries([complete, loss])
    assert result["win_rate"] == 50
    assert result["net"] == Decimal("-.09")
    assert result["max_drawdown"] == Decimal(".30")
    assert result["profitability"] == "NET LOSS"
    assert summaries([complete])["profit_factor"] is None
    assert summaries([])["net"] is None


def test_binance_income_preserves_asset_and_intentional_range():
    income = [{"kind": kind, "timestamp": when, "asset": asset, "symbol": "BTCUSDT", "value": value}
              for kind, when, asset, value in [
                  ("REALIZED_PNL", 10, "USDT", "3.5"), ("COMMISSION", 11, "USDT", "-.1"),
                  ("FUNDING_FEE", 12, "USDT", "-.02"), ("COMMISSION", 12, "BNB", "-.01"),
                  ("REALIZED_PNL", 30, "USDT", "9.2"),
              ]]
    rows = exchange_performance({"rows": income}, 10, 30)
    assert {row["asset"]: row["net"] for row in rows} == {
        "USDT": Decimal("3.38"), "BNB": Decimal("-.01")
    }


def test_dashboard_reads_share_pending_work_and_bound_response_time():
    async def exercise():
        snapshots = DashboardSnapshots("test-report", fresh_seconds=1, wait_seconds=.03)
        started, release = Event(), Event()
        calls = []

        def load():
            calls.append("current")
            started.set()
            assert release.wait(5)
            return {"status": "ready"}

        try:
            assert await asyncio.gather(*(snapshots.read("current", load) for _ in range(5))) == [None] * 5
            assert await asyncio.to_thread(started.wait, 1)
            assert await snapshots.read("another filter", lambda: calls.append("queued")) is None
            assert calls == ["current"]
            release.set()
            assert await asyncio.wait_for(snapshots.task, 3) == {"status": "ready"}
            assert await snapshots.read("current", load) == {"status": "ready"}
            assert calls == ["current"]
        finally:
            release.set()
            await snapshots.close()

    asyncio.run(exercise())


def test_operator_performance_endpoint_separates_accounts_actual_deals_and_forward_accuracy(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    now = int(time.time() * 1000)
    stamp = now - 40000
    with TestClient(app) as client:
        assert client.get("/api/v1/performance").status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.get("/api/v1/performance?horizon=20").status_code == 422
        with app.state.db.connection() as c:
            c.execute("INSERT INTO brokers VALUES('broker','Fixture Broker')")
            for aid, mode, currency, pnl in (("a", "DEMO", "USD", ".25"), ("b", "LIVE", "EUR", "-.50")):
                c.execute("INSERT INTO credential_refs VALUES(?,'TEST',?)", (aid, utc_now()))
                snapshot = {"account": {"currency": currency, "balance": "200", "equity": "201"},
                            "positions": [{"ticket": 9, "profit": ".80", "swap": "-.01"}],
                            "reconciled": True, "as_of": utc_now()}
                c.execute("INSERT INTO accounts VALUES(?,'broker',?,12,?,?, 'CONNECTED_READ_ONLY',?,"
                          "'terminal64.exe','[]','{}',?,?)", (aid, aid, aid, mode, aid, json.dumps(snapshot), utc_now()))
                for row in (deal(1, 7, 0, stamp, commission="-.10"),
                            deal(2, 7, 1, stamp + 1000, gross=pnl),
                            deal(3, 9, 0, stamp + 2000)):
                    c.execute("INSERT INTO deals VALUES(?,?,?,'BROKER_CONFIRMED',?,?,NULL)",
                              (f"{aid}:{row['ticket']}", aid, row["symbol"], json.dumps(row), utc_now()))
        store = app.state.department_c.store
        signal = dict(id="audited-signal", department="A", mapped_at_ms=stamp, quote_timestamp_ms=stamp,
                      account_id="a", session_id="test-session", action="BUY", status="LIVE_SIGNALS_AVAILABLE",
                      references={"anchor": 3500, "targets": [3502], "stop": 3499})
        store.signal(signal)
        store.signal({**signal, "id": "unapproved-pair", "department": "C",
                      "pair_id": "rejected", "validation": "LEVEL_CONFLICT_ENTRY"})
        store.writer.execute("INSERT INTO observations VALUES(?,?,?,?,?,?)",
                             ("quote", "a", "test-session", stamp+30000, 3501,
                              packed({"quote_valid": True, "bid": 3501})))
        store.commit()
        response = client.get("/api/v1/performance?since=0&until=0&horizon=30")
        assert response.status_code == 200, response.text
        result = response.json()
        assert {(r["mode"], r["currency"]): r["metrics"]["net"] for r in result["totals"]} == {
            ("DEMO", "USD"): .15, ("LIVE", "EUR"): -.60
        }
        assert all(row["open_positions"] == 1 and row["metrics"]["closed"] == 1 for row in result["accounts"])
        dept = result["accuracy"]["cards"][0]
        assert dept["evaluated"] == 1 and dept["correct"] == 1 and dept["accuracy"] is None
        final = result["accuracy"]["cards"][-1]
        assert final["name"] == "Final Department C signals"
        assert final["signals"] == final["evaluated"] == 0

        store.signal({**signal, "id": "approved-pair", "department": "C",
                      "pair_id": "matched", "validation": "APPROVED"})
        store.commit()
        # A different date range changes the snapshot key.
        result = client.get("/api/v1/performance?since=1&until=0&horizon=30").json()
        final = result["accuracy"]["cards"][-1]
        assert final["signals"] == final["evaluated"] == final["correct"] == 1
        assert final["accuracy"] is None
