import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.basket.live import (
    DEMO_GLOBAL_KEY,
    GLOBAL_KEY,
    LiveAccountSettings,
    LiveGlobalSettings,
    SignalDistributor,
    account_key,
    check_entry_controls,
    configure,
    disarm,
    distribute,
    managed_accounts,
    ms,
    report,
    require_gold_contract,
    signal_execution_outcomes,
    split_volume,
    validate_signal,
)
from desitraderpro.db import Database, utc_now
from desitraderpro.execution_store import ExecutionBlocked, ExecutionStore


def seed(db, count=1, enabled=1):
    now = utc_now()
    with db.connection() as c:
        c.execute("INSERT INTO brokers VALUES('fixture','ISOLATED')")
        c.execute("INSERT INTO credential_refs VALUES('fixture','TEST_ONLY',?)", (now,))
        for index in range(count):
            aid = f"account-{index:03d}"
            c.execute(
                "INSERT INTO accounts(id,broker_id,nickname,login,server,mode,status,credential_ref,"
                "terminal_path,symbols,risk,created) VALUES(?,'fixture',?,?,'FIXTURE','LIVE',"
                "'CONNECTED_READ_ONLY','fixture','fixture','[]','{}',?)", (aid, aid, index+1, now),
            )
    configure(db, GLOBAL_KEY, LiveGlobalSettings(enabled=True, confirmed=True))
    for index in range(count):
        configure(db, account_key(f"account-{index:03d}"), LiveAccountSettings(
            enabled=index < enabled, confirmed=index < enabled,
            broker_symbol="GOLD" if index % 2 else "XAUUSD.a",
        ))


def signal(**updates):
    now = ms()
    row = dict(id="DC_XAUUSD_000125", source_id="source-125", department="A",
               action="BUY", status="LIVE_SIGNALS_AVAILABLE", valid=True, symbol="XAUUSD",
               timeframe="M1", issued_at_ms=now, expires_at_ms=now+30000,
               references={"anchor": 3500, "stop": 3499, "targets": [3502]})
    return validate_signal({**row, **updates}, now)


def approved_department_c_candidate():
    now = ms()
    return {
        "id": "department-c-fixture", "source_id": "paired-source-fixture", "department": "C",
        "pair_id": "pair-fixture", "action": "BUY", "symbol": "XAUUSD", "timeframe": "M1",
        "status": "LIVE_SIGNALS_AVAILABLE", "validation": "APPROVED", "valid": True,
        "consensus_status": "FINAL_BUY", "issued_at_ms": now, "validated_at_ms": now,
        "expires_at_ms": now + 4434,
        "references": {
            "source": "MT5_BROKER_CONSENSUS", "anchor": 3500, "limit_entry": 3499.9,
            "stop": 3499, "targets": [3502, 3504],
        },
    }


def test_distributor_routes_fresh_signal_while_dashboard_snapshot_is_blocked(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    seed(db)
    candidate = approved_department_c_candidate()
    entered, release, notified = Event(), Event(), Event()

    def snapshot():
        entered.set()
        release.wait(5)
        return {"signals": [candidate]}

    department = SimpleNamespace(
        basket_candidate_ids=lambda: (candidate["id"],),
        order_candidate=lambda identity, *, refresh: candidate,
        live_snapshot=snapshot,
    )
    jobs = []

    def notify(account, job):
        jobs.append((account, job))
        notified.set()

    distributor = SignalDistributor(db, department, notify)
    with ThreadPoolExecutor(max_workers=1) as pool:
        dashboard = pool.submit(department.live_snapshot)
        try:
            assert entered.wait(2)
            distributor.thread.start()
            assert notified.wait(2)
            assert not dashboard.done()
            assert jobs[0][0] == "account-000"
            assert jobs[0][1]["kind"] == "live_basket"
            assert distributor.last_attempt["status"] == "QUEUED"
            assert distributor.last_attempt["signal_id"] == candidate["id"]
        finally:
            release.set()
            distributor.close()


def test_distributor_retries_busy_journal_and_commits_only_once(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    seed(db)
    candidate = approved_department_c_candidate()
    department = SimpleNamespace(
        basket_candidate_ids=lambda: (candidate["id"],),
        order_candidate=lambda identity, *, refresh: candidate,
    )
    jobs = []
    notified = Event()

    def notify(account, job):
        jobs.append(job["basket_id"])
        notified.set()

    distributor = SignalDistributor(db, department, notify)
    try:
        with db.connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            distributor.thread.start()
            deadline = time.monotonic() + 2
            while not distributor.last_attempt and time.monotonic() < deadline:
                time.sleep(0.01)
            assert distributor.last_attempt["status"] == "RETRYING"
            assert distributor.last_attempt["reason"] == "EXECUTION_JOURNAL_BUSY"
            assert connection.execute("SELECT COUNT(*) FROM basket_live_signals").fetchone()[0] == 0
        assert notified.wait(2)
        assert distributor.last_attempt["status"] == "QUEUED"
    finally:
        distributor.close()
    # Losing the process cache cannot cause an already committed signal to be broadcast again.
    assert distribute(db, validate_signal(candidate, ms())) == []
    with db.read_connection() as connection:
        assert connection.execute("SELECT COUNT(*) FROM basket_live_signals").fetchone()[0] == 1
        assert connection.execute("SELECT basket_id FROM basket_live_jobs").fetchone()[0] == jobs[0]
        assert len(jobs) == 1


def test_fanout_persists_25_of_100_accounts_and_125_intentions(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    seed(db, 100, 25)
    jobs = distribute(db, signal())
    assert len(jobs) == 25
    assert distribute(db, signal(id="remapped-after-source-reconnect")) == []
    assert len(managed_accounts(db)) == 25
    output = report(db, "AVAILABLE", None)
    assert len(output["accounts"]) == 100
    assert len(output["signals"]) == 1
    baskets = output["signals"][0]["baskets"]
    assert {b["symbol"] for b in baskets} == {"XAUUSD.a", "GOLD"}
    assert sum(len(b["entries"]) for b in baskets) == 125
    assert len({e["id"] for b in baskets for e in b["entries"]}) == 125
    assert {e["state"] for b in baskets for e in b["entries"]} == {"QUEUED"}
    assert output["status"] == "LIVE ACCOUNT CHECK REQUIRED"


def test_department_c_reports_confirmed_entry_deals_after_broker_reconciliation(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    seed(db, count=2, enabled=2)
    routed = signal(department="C")
    jobs = distribute(db, routed)
    store = ExecutionStore(db)
    commands = []
    for account, basket in jobs:
        cid, _ = store.submit(account, "ENTRY", {"basket_id": basket, "order_type": "LIMIT"}, "fixture")
        commands.append(cid)
    rejected, broker = commands
    store.finish(rejected, "REJECTED", {"reason": "INSUFFICIENT_MARGIN", "broker_confirmed": False})
    store.finish(broker, "PENDING", {"order": 78, "broker_confirmed": True})
    pending = signal_execution_outcomes(db)[routed["id"]]
    assert pending["mt5_execution_detail"] == "PENDING_LIMIT_ORDER"
    assert len(pending["mt5_baskets"]) == 2 and "mt5_status" not in pending
    store.finish(broker, "UNKNOWN", {"order": 78, "deal": 81, "broker_confirmed": False})
    uncertain = signal_execution_outcomes(db)[routed["id"]]
    assert uncertain["mt5_execution_detail"] == "BROKER_OUTCOME_UNCONFIRMED" and "mt5_status" not in uncertain
    store.finish(broker, "PARTIALLY_FILLED", {"order": 78, "deal": 81, "broker_confirmed": True, "filled_volume": .01})
    assert signal_execution_outcomes(db)[routed["id"]]["mt5_status"] == "EXECUTED"


@pytest.mark.parametrize(("state", "reason", "expected"), [
    ("REJECTED", "INSUFFICIENT_MARGIN", "EXECUTION_REJECTED"),
    ("REJECTED", "EXECUTION_EXCEPTION", "EXECUTION_FAILED"),
])
def test_department_c_reports_terminal_entry_failures(tmp_path, state, reason, expected):
    db = Database(tmp_path / "host.sqlite3")
    seed(db)
    routed = signal(department="C")
    [(account, basket)] = distribute(db, routed)
    store = ExecutionStore(db)
    cid, _ = store.submit(account, "ENTRY", {"basket_id": basket, "order_type": "MARKET"}, "fixture")
    store.finish(cid, state, {"reason": reason, "broker_confirmed": False})
    outcome = signal_execution_outcomes(db)[routed["id"]]
    assert outcome["mt5_status"] == expected and outcome["mt5_execution_reason"] == reason


def test_live_status_distinguishes_demo_only_and_verified_live(tmp_path, monkeypatch):
    checked_ms = int(time.time() * 1000)
    monkeypatch.setattr("desitraderpro.basket.live.ms", lambda: checked_ms)
    db = Database(tmp_path / "host.sqlite3")
    seed(db, enabled=0)
    assert report(db, "AVAILABLE", None)["status"] == "LIVE ACCOUNT ENROLLMENT REQUIRED"
    aid = "account-000"
    configure(db, account_key(aid), LiveAccountSettings(
        enabled=True, confirmed=True, broker_symbol="GOLD", execution_mode="MEDIUM"
    ))
    assert report(db, "AVAILABLE", None)["status"] == "LIVE ACCOUNT CHECK REQUIRED"
    store = ExecutionStore(db)
    with db.connection() as c:
        c.execute("INSERT INTO execution_controls VALUES(?,?)", (aid, json.dumps({
            **store.defaults(),
            "verification": {"operational": True, "checked_epoch": checked_ms / 1000, "identity": {"mode": "LIVE"}},
        })))
    assert report(db, "AVAILABLE", None)["status"] == "LIVE ACTIVE"
    assert report(db, "UNAVAILABLE", None)["status"] == "LIVE WAITING FOR FEED"
    db.set_setting("kill_switch", True)
    assert report(db, "AVAILABLE", None)["status"] == "LIVE EMERGENCY STOP ACTIVE"
    db.set_setting("kill_switch", False)
    with db.connection() as c:
        c.execute("UPDATE accounts SET mode='DEMO'")
    assert report(db, "AVAILABLE", None)["status"] == "LIVE ACCOUNT REQUIRED"


@pytest.mark.parametrize("change", [
    {"timeframe": "M5"}, {"action": "WAIT"}, {"id": ""}, {"valid": False},
    {"expires_at_ms": 1}, {"references": {"anchor": 3500, "stop": 3501}},
])
def test_invalid_signal_never_becomes_an_intent(change):
    with pytest.raises(ExecutionBlocked):
        signal(**change)


def test_legacy_mt5_basket_start_cannot_enable_live_account(tmp_path):
    db = Database(tmp_path / "desitraderpro.sqlite3")
    seed(db)
    db.close()
    app = create_app(tmp_path, start_workers=False)
    base = "/api/v1/accounts/account-000/baskets"
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        response = client.post(base + "/switch", json={"enabled": True})
        assert response.status_code == 409
        assert "MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY" in response.text


def test_basket_status_does_not_wait_for_department_c_signal_processing(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        department = app.state.department_c
        department.config = department.config.model_copy(update={"enabled": True})
        with department.live_lock:
            department.live_quote = {"timestamp_ms": ms(), "quote_valid": True}
            fresh = pool.submit(client.get, "/api/v1/basket-engine").result(timeout=8)
            assert fresh.status_code == 200
            assert fresh.json()["department_status"] == "AVAILABLE"
            assert fresh.json()["department_feed"]["eligible_signals"] == 0

            department.live_quote = {"timestamp_ms": ms() - department.config.max_feed_age_ms - 1,
                                     "quote_valid": True}
            stale = pool.submit(client.get, "/api/v1/basket-engine").result(timeout=8)
            assert stale.status_code == 200
            assert stale.json()["department_status"] == "UNAVAILABLE"
            assert stale.json()["department_feed"]["status"] == "FEED_STALE"


def test_volume_split_is_rounded_down_and_shared():
    assert split_volume(0.079, 0.01, 1, 0.01, 5, False) == [.02, .02, .01, .01, .01]
    assert split_volume(0.029, 0.01, 1, 0.01, 5, True) == [.01, .01]
    with pytest.raises(ExecutionBlocked, match="MINIMUM_LOT"):
        split_volume(0.049, 0.01, 1, 0.01, 5, False)


def test_usd_settled_gold_requires_the_native_demo_spot_metal_contract():
    gold = dict(currency_base="USD", currency_profit="USD", name="GOLD", description="GOLD",
                path=r"Derivatives\Spot Metals\GOLD", custom=False, trade_calc_mode=4, trade_contract_size=100.)
    require_gold_contract(SimpleNamespace(**gold), "DEMO")
    with pytest.raises(ExecutionBlocked, match="BROKER_SYMBOL_IS_NOT_GOLD"):
        require_gold_contract(SimpleNamespace(**gold), "LIVE")
    for change in ({"name": "BarrickGold"}, {"path": "Stocks/GOLD"}, {"custom": True},
                   {"currency_profit": "EUR"}, {"trade_calc_mode": 2}, {"trade_contract_size": 1}):
        with pytest.raises(ExecutionBlocked, match="BROKER_SYMBOL_IS_NOT_GOLD"):
            require_gold_contract(SimpleNamespace(**{**gold, **change}), "DEMO")


def test_enabling_entries_does_not_replay_a_signal_already_published(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    old = signal(issued_at_ms=ms()-100)
    seed(db)
    assert distribute(db, old) == []
    assert len(distribute(db, signal())) == 1


def test_demo_enrollment_is_mode_scoped_at_distribution_and_admission(tmp_path):
    db = Database(tmp_path / "host.sqlite3")
    seed(db, 3, 3)
    with db.connection() as c:
        c.execute("UPDATE accounts SET mode='DEMO' WHERE id!='account-002'")
    disarm(db)
    old = signal(issued_at_ms=ms()-100)
    configure(db, DEMO_GLOBAL_KEY, LiveGlobalSettings(enabled=True, confirmed=True))
    for aid in ("account-000", "account-001"):
        configure(db, account_key(aid, "DEMO"), LiveAccountSettings(
            enabled=True, confirmed=True, trades_per_signal=2, broker_symbol="GOLD"))
    assert not distribute(db, old)
    event = signal()
    jobs = distribute(db, event)
    assert [aid for aid, _ in jobs] == ["account-000", "account-001"]
    assert not distribute(db, event)
    with db.connection() as c:
        row = dict(c.execute("SELECT * FROM baskets WHERE id=?", (jobs[0][1],)).fetchone())
        row["payload"] = json.loads(row["payload"])
        assert row["payload"]["account_mode"] == "DEMO"
        assert len(row["payload"]["entries"]) == 2
        assert check_entry_controls(c, row)["enabled"]
        c.execute("UPDATE accounts SET mode='LIVE' WHERE id=?", (row["account_id"],))
        with pytest.raises(ExecutionBlocked, match="BASKET_ACCOUNT_MODE_MISMATCH"):
            check_entry_controls(c, row)
        c.execute("UPDATE accounts SET mode='DEMO' WHERE id=?", (row["account_id"],))
    disarm(db)
    with db.read_connection() as c, pytest.raises(ExecutionBlocked, match="GLOBAL_OFF"):
        check_entry_controls(c, row)


def test_demo_api_requires_fresh_authorization_and_enforces_selected_mode(tmp_path):
    db = Database(tmp_path / "desitraderpro.sqlite3")
    seed(db, 2, 0)
    with db.connection() as c:
        c.execute("UPDATE accounts SET mode='DEMO' WHERE id='account-000'")
    db.close()
    app = create_app(tmp_path, start_workers=False)
    path = "/api/v1/basket-engine"
    body = {"enabled": True, "confirmed": True, "broker_symbol": "GOLD", "trades_per_signal": 2}
    with TestClient(app) as client:
        assert client.put(path + "/settings?mode=DEMO", json={"enabled": True, "confirmed": True}).status_code != 200
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.put(path + "/accounts/account-001?mode=DEMO", json=body).json()["code"] == "DEMO_ACCOUNT_REQUIRED"
        assert client.put(path + "/accounts/account-000", json=body).json()["code"] == "LIVE_ACCOUNT_REQUIRED"
        demo = path + "/accounts/account-000?mode=DEMO"
        assert client.put(demo, json=body).json()["code"] == "ACCOUNT_AUTHORIZATION_REQUIRED"
        store = app.state.execution
        verification = {"identity": {"mode": "DEMO", "broker": "fixture"}, "operational": True,
                        "errors": [], "checked_epoch": ms()/1000}
        digest = store.verified("account-000", verification)
        store.authorize("account-000", confirmed=True, identity_hash=digest)
        assert client.put(demo, json=body).status_code == 200
        assert client.put(path + "/settings?mode=DEMO", json={"enabled": True}).status_code == 409
        assert client.put(path + "/settings?mode=DEMO", json={"enabled": True, "confirmed": True}).status_code == 200
        output = client.get(path).json()
        assert output["demo_global_config"]["enabled"] and not output["global_config"]["enabled"]
        store.verified("account-000", {**verification, "checked_epoch": ms()/1000-30})
        assert client.put(demo, json=body).json()["code"] == "FRESH_EXECUTION_VERIFICATION_REQUIRED"
        assert client.put(demo, json={"enabled": False}).status_code == 200


def test_worker_submissions_can_overlap_and_stop_blocks_unadmitted_job(tmp_path, monkeypatch):
    db = Database(tmp_path / "host.sqlite3")
    seed(db, 4, 4)
    jobs = distribute(db, signal())
    store = ExecutionStore(db)
    monkeypatch.setattr(store, "gate", lambda *args, **kwargs: {})
    prepared = []
    with db.read_connection() as c:
        for aid, bid in jobs:
            p = json.loads(c.execute("SELECT payload FROM baskets WHERE id=?", (bid,)).fetchone()[0])
            payload = {"basket_live": True, "basket_id": bid, "basket_execution_id": p["entries"][0]["id"]}
            rid, _ = store.submit(aid, "ENTRY", payload, p["entries"][0]["id"], 30000)
            record = store.claim(rid, aid)
            prepared.append((aid, rid, record["payload"]))
    vendor = Barrier(3)

    def submit(args):
        store.admit_live_basket(*args)
        # Calls into separate MT5 workers may overlap after the durable admission commits.
        vendor.wait(timeout=5)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(submit, args) for args in prepared[:3]]
        for job in futures:
            job.result(timeout=6)
    disarm(db)
    with pytest.raises(ExecutionBlocked, match="GLOBAL_OFF"):
        store.admit_live_basket(*prepared[-1])
    for _, rid, _ in prepared[:3]:
        assert store.command(rid)["state"] == "SUBMITTING"


def test_endpoint_rejects_unconfirmed_enable_and_leaves_global_off_on_restart(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.get("/api/v1/basket-engine").json()["status"] == "LIVE ACCOUNT REQUIRED"
        assert client.put("/api/v1/basket-engine/settings", json={"enabled": True}).status_code == 409
        assert client.put("/api/v1/basket-engine/settings", json={
            "enabled": True, "confirmed": True,
        }).status_code == 200
    restarted = create_app(tmp_path, start_workers=False)
    with TestClient(restarted) as client:
        client.cookies.set("dtp_session", restarted.state.sessions.create("operator"))
        assert client.get("/api/v1/basket-engine").json()["global_config"]["enabled"] is False


def test_limit_cancel_api_is_scoped_to_the_owning_basket_and_limit_ticket(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        db = app.state.db
        seed(db, 2, 1)
        [(account, basket)] = distribute(db, signal())
        with db.connection() as c:
            actual = [{"ticket": 123, "type": 2}, {"ticket": 124, "type": 4}]
            c.execute("UPDATE baskets SET payload=json_set(payload,'$.pending_orders',json(?)) WHERE id=?",
                      (json.dumps(actual), basket))
        base = f"/api/v1/basket-engine/accounts/{account}/baskets/{basket}/limits/"
        client.cookies.set("dtp_session", app.state.sessions.create("viewer"))
        assert client.post(base+"123/cancel", json={"confirmed": True}).status_code == 403
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.post(base+"123/cancel", json={"confirmed": False}).json()["code"] == (
            "EXPLICIT_LIMIT_CANCEL_CONFIRMATION_REQUIRED")
        assert client.post(base+"124/cancel", json={"confirmed": True}).json()["code"] == (
            "BASKET_PENDING_LIMIT_NOT_FOUND")
        wrong_account = base.replace(account, "account-001")
        assert client.post(wrong_account+"123/cancel", json={"confirmed": True}).json()["code"] == "BASKET_NOT_FOUND"
        assert [order["ticket"] for order in report(db, "AVAILABLE", None)["pending_limits"]] == [123]
        assert not app.state.execution.commands(account)

