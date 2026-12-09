import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_mt5_execution import Record, SyntheticMT5, add_account

from desitraderpro.app import create_app
from desitraderpro.basket import live, pairs
from desitraderpro.db import Database
from desitraderpro.execution_store import ExecutionBlocked
from desitraderpro.mt5_connector import BrokerClock
from desitraderpro.mt5_execution import MT5ExecutionAdapter


def original(dept, family="BTC", side="BUY", identifier="receipt", now=None):
    now = live.ms() if now is None else now
    market = "BTCUSDT" if family == "BTC" else "XAUUSDT"
    symbol = "BTCUSD" if family == "BTC" else "XAUUSD"
    anchor = 100
    stop, target = (99, 102) if side == "BUY" else (101, 98)
    common = dict(symbol=symbol, source_symbol=market, action=side, issued_at_ms=now,
                  expires_at_ms=now + 15000, provenance={"source_symbol": market}, confidence=65)
    if dept == "A":
        return dict(**common, id=identifier, status="ACTIVE", timeframe="M1",
                    entry=anchor, stop=stop, targets=[target])
    return dict(**common, signal_id=identifier, ready=True, quality={"timeframe": "1m"},
                entry_reference=anchor, stop_loss_reference=stop, take_profit_references=[target])


@pytest.mark.parametrize("pair,family", [("BTCUSD", "BTC"), ("BTCUSDT", "BTC"), ("XAUUSDT", "XAU")])
def test_pair_filter_and_conflict_policy_are_independent(pair, family):
    now = live.ms()
    rows = [pairs.normalize(dept, original(dept, instrument, side, now=now), now, 10000)
            for dept, side in (("A", "BUY"), ("B", "SELL")) for instrument in ("BTC", "XAU")]
    config = pairs.PairSelection(policy="INDEPENDENT").model_dump()
    results = list(pairs.decisions(rows, config, pair, now))
    assert {s["source_department"] for s, result in results if result == "ACCEPTED"} == {"A", "B"}
    assert {s["family"] for s, result in results if result == "ACCEPTED"} == {family}
    assert sum(result == "PAIR_MISMATCH" for _, result in results) == 2
    results = list(pairs.decisions(rows, {**config, "policy": "AGREEMENT"}, pair, now))
    assert {result for _, result in results} == {"PAIR_MISMATCH", "DEPARTMENT_CONFLICT"}
    results = list(pairs.decisions(rows, {**config, "policy": "PRIORITY"}, pair, now + 500))
    assert [s["source_department"] for s, result in results if result == "ACCEPTED"] == ["A"]
    results = list(pairs.decisions(rows, {**config, "policy": "LATEST"}, pair, now + 500))
    assert [s["source_department"] for s, result in results if result == "ACCEPTED"] == ["B"]


def test_invalid_stale_and_gold_usd_sources_are_rejected():
    now = live.ms()
    for change in ({"source_symbol": "xyz:GOLD", "provenance": {"source_symbol": "xyz:GOLD"}},
                   {"expires_at_ms": now - 1}, {"action": "WAIT"}, {"stop": 105}):
        with pytest.raises(ValueError):
            pairs.normalize("A", {**original("A", "XAU", now=now), **change}, now, 10000)


def test_broker_btc_usd_cfd_requires_corrobating_catalog_fields():
    contract = {"name": "BTCUSD", "currency_base": "USD", "currency_profit": "USD",
                "description": "Bitcoin vs US Dollar", "path": "Cryptocurrencies/Standard/BTCUSD",
                "custom": False, "trade_calc_mode": 4}
    assert pairs.contract_matches(contract, "BTCUSD")
    pairs.verify_contract(Record(**contract), "BTCUSD")
    for override in ({"description": "Other contract"}, {"path": "FX/Standard/BTCUSD"},
                     {"custom": True}, {"currency_profit": "USDT"}, {"name": "BTCUSDT"}):
        assert not pairs.contract_matches({**contract, **override}, "BTCUSD")
    for pair in ("BTCUSDT", "XAUUSDT"):
        with pytest.raises(ExecutionBlocked, match="PAIR_BROKER_CONTRACT_MISMATCH"):
            pairs.verify_contract(Record(**contract), pair)


class DemoBTC(SyntheticMT5):
    def __init__(self, path, login, balance):
        super().__init__(path)
        self.account.login = login
        self.account.balance = self.account.equity = self.account.margin_free = balance
        self.account.margin = 0
        self.account.margin_mode = 2
        self.spec.name = "BTCUSD.a"
        self.spec.point = self.spec.trade_tick_size = .01
        self.spec.digits = 2
        self.spec.trade_stops_level = 1
        self.spec.currency_base, self.spec.currency_profit = "BTC", "USD"
        self.spec.trade_contract_size = 1

    def symbol_info(self, symbol):
        return self.spec if symbol == self.spec.name else None

    def symbol_select(self, symbol, visible):
        return symbol == self.spec.name

    def symbol_info_tick(self, symbol):
        return Record(bid=100.0, ask=100.01, time_msc=live.ms())

    def order_calc_profit(self, side, symbol, volume, entry, stop):
        return (stop-entry)*100*volume*(1 if side == self.ORDER_TYPE_BUY else -1)


def register(db, root, aid, login, balance):
    config = add_account(db, root, aid=aid, login=login)
    vendor = DemoBTC(root, login, balance)
    with db.connection() as c:
        c.execute("UPDATE accounts SET symbols=? WHERE id=?", (json.dumps([vendor.spec.name]), aid))
        c.execute("INSERT INTO symbol_mappings VALUES(?,?,?,?,?,?,?)",
                  (aid+"-symbol", aid, vendor.spec.name, "CATALOG", json.dumps(vars(vendor.spec)),
                   "2026-01-01T00:00:00Z", None))
    clock = BrokerClock()
    clock.native(0)
    adapter = MT5ExecutionAdapter(vendor, config, db, clock, root)
    adapter.verify()
    adapter.store.authorize(aid, confirmed=True, identity_hash=adapter.store.control(aid)["identity_hash"])
    return adapter, vendor


def test_legacy_demo_pair_jobs_cannot_submit_on_mt5(tmp_path):
    db = Database(tmp_path / "pair-workspace.sqlite3")
    xm, xv = register(db, tmp_path, "xm", 101, 2000)
    vantage, vv = register(db, tmp_path, "vantage", 102, 4000)
    _, excluded = register(db, tmp_path, "excluded", 103, 5000)
    db.set_setting("paused", False)
    with pytest.raises(ExecutionBlocked, match="PAIR_BROKER_SYMBOL_UNVERIFIED"):
        pairs.configure(db, pairs.PairSelection(mappings={"xm": {"BTCUSDT": "BTCUSD.a"}}))
    config = pairs.configure(db, pairs.PairSelection(
        enabled=True, confirmed=True, accounts=["xm", "vantage"], pairs=["BTCUSD", "BTCUSDT"],
    ))
    now = live.ms()
    signal = pairs.normalize("A", original("A", now=now), now, 15000)
    jobs = dict(pairs.distribute(db, config, "BTCUSD", signal))
    assert jobs.keys() == {"xm", "vantage"}
    assert pairs.distribute(db, config, "BTCUSD", signal) == []
    assert pairs.distribute(db, config, "BTCUSDT", signal) == []
    assert pairs.distribute(db, config, "XAUUSDT", signal) == []
    for adapter, aid in ((xm, "xm"), (vantage, "vantage")):
        with pytest.raises(ExecutionBlocked, match="MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY"):
            adapter.baskets.live.enter(adapter.baskets.manager.get(aid, jobs[aid]))
        assert adapter.baskets.manager.commands(jobs[aid]) == []
    assert not xv.sends and not vv.sends and not excluded.sends
    assert not live.report(db, "AVAILABLE", None)["signals"]
    duplicate = {**signal, "original_signal_id": "other-department", "source_department": "B"}
    assert pairs.distribute(db, config, "BTCUSD", duplicate) == []
    pairs.disarm(db)
    with db.read_connection() as c, pytest.raises(ExecutionBlocked, match="MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY"):
        live.check_entry_controls(c, xm.baskets.manager.get("xm", jobs["xm"]))
    assert pairs.report(db, type("Report", (), {"monitor": [], "last_error": None})())["config"]["enabled"] is False


def test_operator_pair_settings_do_not_change_department_c(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/basket-engine/pairs").status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.put("/api/v1/basket-engine/pairs", json={"enabled": True}).status_code == 409
        response = client.put("/api/v1/basket-engine/pairs", json={"pairs": ["BTCUSD", "XAUUSDT"]})
        assert response.status_code == 200
        assert response.json()["config"]["pairs"] == ["BTCUSD", "XAUUSDT"]
        assert response.json()["config"]["enabled"] is False
        assert client.get("/api/v1/basket-engine").json()["global_config"]["enabled"] is False


@pytest.mark.parametrize("side,mark,original,target", [(0, 103, 99, 102.5), (1, 97, 101, 97.5)])
def test_trailing_tightens_without_crossing_broker_gap(side, mark, original, target):
    specs = SimpleNamespace(point=.01, digits=2, trade_tick_size=.01, trade_stops_level=2, trade_freeze_level=2)
    tick = Record(bid=mark, ask=mark)
    sent = []
    adapter = SimpleNamespace(
        mt5=SimpleNamespace(ORDER_TYPE_BUY=0), db=SimpleNamespace(setting=lambda _key, default: default),
        reduction_quote=lambda symbol, profile: (specs, tick),
    )
    manager = SimpleNamespace(commands=lambda basket_id: [])
    basket = {"id": "basket", "symbol": "BTCUSD", "strategy": pairs.STRATEGY,
              "payload": {"live_config": pairs.PairRisk(trailing_enabled=True).model_dump()}}
    legacy = SimpleNamespace(execution=SimpleNamespace(send=lambda *request: sent.append(request)))
    worker = live.LiveBasketWorker(adapter, manager)
    position = {"type": side, "price_open": 100, "sl": original, "tp": 110, "ticket": 1}
    worker.trail(basket, legacy, [position], None)
    assert sent[0][2]["stop_loss"] == target
    position["sl"] = mark
    worker.trail(basket, legacy, [position], None)
    assert len(sent) == 1
