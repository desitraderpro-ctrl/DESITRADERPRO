"""Deterministic fixtures. No synthetic result is real broker acceptance."""

import math
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_mt5_execution import SyntheticMT5, add_account

from desitraderpro.app import create_app
from desitraderpro.basket.analysis import AIDecisionEngine, MarketConditionAnalyzer
from desitraderpro.basket.backtest import basket_replay
from desitraderpro.basket.config import BasketConfig, BasketReplayRequest, BasketSettings
from desitraderpro.basket.exit import DynamicBasketExitEngine, PositionLayeringEngine
from desitraderpro.basket.profit import BasketProfitCalculator
from desitraderpro.basket.service import BasketService
from desitraderpro.basket.store import BasketManager
from desitraderpro.db import Database
from desitraderpro.execution_store import ExecutionBlocked
from desitraderpro.models import Bar, RiskProfile
from desitraderpro.mt5_connector import BrokerClock
from desitraderpro.mt5_execution import MT5ExecutionAdapter


class BasketMT5(SyntheticMT5):
    ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 2

    def __init__(self, path):
        super().__init__(path)
        self.account.margin_mode = 2
        self.spec.currency_base, self.spec.currency_profit = "EUR", "USD"
        self.spec.trade_contract_size = 100000
        self.partial_close = False
        self.lost_response = False

    def history_deals_get(self, *args, ticket=None, position=None):
        return tuple(
            d
            for d in self.deals
            if (ticket is None or d.ticket == ticket)
            and (position is None or d.position_id == position)
        )

    def order_send(self, request):
        prior = next((p for p in self.open_positions if p.ticket == request.get("position")), None)
        result = super().order_send(request)
        if prior and self.partial_close and request["action"] == self.TRADE_ACTION_DEAL:
            prior.volume /= 2
            self.open_positions.append(prior)
            self.deals[-1].volume = prior.volume
            result.volume = prior.volume
            result.retcode = self.TRADE_RETCODE_DONE_PARTIAL
            self.partial_close = False
        return None if self.lost_response else result


def eligible_market():
    return {"atr": 0.0005, "as_of": int(time.time() // 300) * 300 - 300,
            "regime": "STRONG_BULLISH", "higher_highs": True, "higher_lows": True,
            "lower_highs": False, "lower_lows": False, "macd_histogram": 0.0001,
            "rsi": 60, "stochastic": 70, "volume_ratio": 1, "volatility_ratio": 1,
            "pullback_buy": True, "pullback_sell": False,
            "breakout_buy": True, "breakout_sell": False}


@pytest.fixture
def basket_execution(tmp_path):
    db = Database(tmp_path / "db.sqlite3")
    config = add_account(db, tmp_path)
    with db.connection() as c:
        c.execute(
            "UPDATE accounts SET risk=? WHERE id='a'",
            (RiskProfile(max_positions=6, max_per_symbol=5).model_dump_json(),),
        )
    clock = BrokerClock()
    clock.native(0)
    vendor = BasketMT5(tmp_path)
    adapter = MT5ExecutionAdapter(vendor, config, db, clock, tmp_path)
    adapter.verify()
    adapter.store.record_acceptance(
        "a",
        {
            "passed": True,
            "source": "MT5_BROKER",
            "entry_deal": 1,
            "close_deal": 2,
            "fixture_only": True,
        },
    )
    adapter.store.authorize(
        "a", confirmed=True, identity_hash=adapter.store.control("a")["identity_hash"]
    )
    adapter.baskets.manager.configure("a", BasketSettings(symbols=["EURUSD"]))
    adapter.baskets.markets["EURUSD"] = eligible_market()
    return adapter, vendor, db


def basket(adapter, key=None):
    return adapter.baskets.manager.create(
        "a", "EURUSD", "TREND", key or str(uuid4()), acceptance=True
    )


def enter(adapter, b, bar=100):
    adapter.baskets.manager.save(b, "ANALYZING" if not b["payload"]["layers"] else "ACTIVE")
    return adapter.baskets.entry(b, {"atr": 0.0005, "as_of": bar}, {"allowed": True, "side": "BUY"})


def refresh(adapter, b):
    adapter.reconcile()
    return adapter.baskets.recovery.reconcile(adapter.baskets.manager.get("a", b["id"]))


def test_two_layers_have_persistent_position_and_deal_mapping(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    assert enter(a, b)["state"] == "FILLED"
    b = refresh(a, b)
    assert b["state"] == "ACTIVE" and b["payload"]["layers"] == 1
    assert enter(a, b, 200)["state"] == "FILLED"
    b = refresh(a, b)
    assert len(b["payload"]["position_ids"]) == 2
    assert len(b["payload"]["deal_tickets"]) == 2
    assert b["payload"]["metrics"]["total_lots"] == pytest.approx(0.02)
    a.baskets.manager.request_close("a", b["id"])
    a.baskets.tick()
    b = a.baskets.manager.get("a", b["id"])
    assert b["state"] == "CLOSED" and not v.open_positions
    assert len(b["payload"]["deal_tickets"]) == 4
    assert b["payload"]["realized_pnl"] == pytest.approx(-0.04)
    assert a.store.verify_chain()


def test_partial_close_retains_active_positions_until_confirmed(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    enter(a, b)
    b = refresh(a, b)
    v.partial_close = True
    a.baskets.manager.request_close("a", b["id"])
    a.baskets.tick()
    b = a.baskets.manager.get("a", b["id"])
    assert b["state"] == "PARTIALLY_CLOSED"
    assert len(v.open_positions) == 1 and v.open_positions[0].volume == 0.005
    a.baskets.tick()
    assert a.baskets.manager.get("a", b["id"])["state"] == "CLOSED"


def test_unknown_entry_blocks_retries_and_restart_recovers(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    v.lost_response = True
    result = enter(a, b)
    assert result["state"] == "UNKNOWN"
    b = refresh(a, b)
    assert b["state"] == "RECOVERY_REQUIRED"
    sends = len(v.sends)
    a.baskets.tick()
    assert len(v.sends) == sends
    v.lost_response = False
    a.recover()
    restarted = BasketService(a)
    b = restarted.recovery.reconcile(restarted.manager.get("a", b["id"]))
    assert b["state"] == "ACTIVE" and len(b["payload"]["position_ids"]) == 1
    assert len(v.sends) == sends


def test_empty_snapshot_without_close_deals_is_not_closed(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    enter(a, b)
    b = refresh(a, b)
    v.open_positions = []
    a.baskets.manager.request_close("a", b["id"])
    b = refresh(a, b)
    assert b["state"] == "RECOVERY_REQUIRED"


def test_other_strategy_position_is_preserved_and_cannot_be_closed(basket_execution):
    a, v, db = basket_execution
    one, two = basket(a), basket(a)
    enter(a, one)
    one = refresh(a, one)
    enter(a, two, 201)
    two = refresh(a, two)
    foreign_ticket = v.open_positions[1].ticket
    rejected = a.baskets.execution.send(one, "CLOSE", {"ticket": foreign_ticket}, "foreign-fixture")
    assert rejected["state"] == "REJECTED"
    a.baskets.manager.request_close("a", one["id"])
    a.baskets.tick()
    assert any(p.ticket == foreign_ticket for p in v.open_positions)


@pytest.mark.parametrize(
    "condition,expected",
    [
        ("NETTING", "BASKET_REQUIRES_HEDGING_ACCOUNT"),
        ("LOT_CAP", "BASKET_VOLUME_LIMIT"),
        ("LOSS_CAP", "BASKET_RISK_BUDGET"),
        ("KILL", "KILL_SWITCH_ACTIVE"),
        ("AUTH", "ACCOUNT_AUTHORIZATION_REQUIRED"),
        ("STALE", "STALE_QUOTE"),
        ("ACCOUNT_POSITIONS", "SYMBOL_LIMIT"),
    ],
)
def test_basket_reuses_existing_risk_and_authorization(basket_execution, condition, expected):
    a, v, db = basket_execution
    b = basket(a)
    if condition == "NETTING":
        v.account.margin_mode = 0
    if condition == "LOT_CAP":
        b["payload"]["config"]["max_lots"] = 0.005
    if condition == "LOSS_CAP":
        b["payload"]["config"]["max_loss_cash"] = 0.1
    if condition == "KILL":
        db.set_setting("kill_switch", True)
    if condition == "AUTH":
        a.store.disarm("a", revoke=True)
    if condition == "STALE":
        v.quote_age = 6000
    if condition == "ACCOUNT_POSITIONS":
        enter(a, b)
        b = refresh(a, b)
        with db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id='a'", (RiskProfile().model_dump_json(),))
    try:
        result = enter(a, b, 202)
        assert result["state"] == "REJECTED" and result["result"]["reason"] == expected
    except (ExecutionBlocked, ValidationError) as exc:
        if condition == "LOT_CAP":
            assert isinstance(exc, ValidationError)
        else:
            assert str(exc) == expected


def test_creation_duplicate_and_cross_account_isolation(basket_execution, tmp_path):
    a, v, db = basket_execution
    one = basket(a, "same-key")
    assert basket(a, "same-key")["id"] == one["id"]
    add_account(db, tmp_path, aid="other", login=124)
    with pytest.raises(ExecutionBlocked, match="BASKET_NOT_FOUND"):
        a.baskets.manager.get("other", one["id"])
    assert not a.baskets.manager.list("other")
    rid = enter(a, one)
    assert len(a.baskets.manager.commands(one["id"])) == 1
    assert a.execute(rid["id"])["id"] == rid["id"]
    assert len(v.sends) == 1


def test_exit_intent_is_an_entry_barrier_and_restart_disarms(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    a.baskets.manager.request_close("a", b["id"])
    a.baskets.manager.save(b, "ENTRY_PENDING")
    with pytest.raises(ExecutionBlocked, match="BASKET_NOT_ACCEPTING_ENTRIES"):
        a.store.submit("a", "ENTRY", {"basket_id": b["id"]}, "late-entry")
    assert not v.sends
    a.store.toggle("a", True)
    db.set_setting("paused", False)
    db.set_setting("basket_acceptance_v1:Synthetic Broker", {"passed": True, "fixture_only": True})
    a.baskets.manager.switch("a", True)
    assert a.baskets.manager.enabled("a")
    a.store.disarm_all()
    assert not a.baskets.manager.enabled("a")


def test_kill_switch_cancels_and_liquidates_only_owned_baskets(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    enter(a, b)
    b = refresh(a, b)
    a.baskets.manager.configure(
        "a", BasketSettings(symbols=["EURUSD"], emergency_policy="LIQUIDATE")
    )
    db.set_setting("kill_switch", True)
    a.store.disarm("a", revoke=True)
    a.baskets.tick()
    assert a.baskets.manager.get("a", b["id"])["state"] == "CLOSED"
    assert not v.open_positions


def test_profit_uses_floating_swap_and_all_deal_costs_without_duplication():
    metrics = BasketProfitCalculator().calculate(
        [
            {"volume": 0.01, "price_open": 100, "profit": 5, "swap": -0.2},
            {"volume": 0.02, "price_open": 110, "profit": -1, "swap": -0.1},
        ],
        [{"profit": 2, "swap": -0.3, "commission": -0.1, "fee": -0.05}],
        10,
        70,
    )
    assert metrics["net_pnl"] == pytest.approx(5.25)
    assert metrics["weighted_entry"] == pytest.approx(106.6666667)
    assert metrics["average_entry"] == 105
    assert metrics["duration_seconds"] == 60


def test_pending_cancel_and_basket_stop_modification(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    a.baskets.manager.save(b, "ANALYZING")
    result = a.baskets.entry(
        b, {"atr": 0.0005, "as_of": 100}, {"allowed": True, "side": "BUY"}, "LIMIT", 1.0995
    )
    assert result["state"] == "PENDING"
    b = refresh(a, b)
    assert len(b["payload"]["pending_orders"]) == 1
    a.baskets.manager.request_close("a", b["id"])
    a.baskets.tick()
    a.recover()
    a.baskets.tick()
    assert a.baskets.manager.get("a", b["id"])["state"] == "CLOSED"
    b = basket(a)
    enter(a, b)
    b = refresh(a, b)
    result = a.baskets.execution.send(
        b,
        "MODIFY",
        {"ticket": v.open_positions[0].ticket, "stop_loss": 1.0995, "take_profit": 1.103},
        "basket-modification",
    )
    assert result["state"] == "MODIFIED"


def test_correlated_risk_and_pause_layering(basket_execution):
    a, v, db = basket_execution
    b = basket(a)
    enter(a, b)
    b = refresh(a, b)
    db.set_setting("basket_control:a", {"layering_paused": True})
    result = enter(a, b, 200)
    assert result["result"]["reason"] == "BASKET_LAYERING_PAUSED"
    db.set_setting("basket_control:a", {"layering_paused": False})
    a.baskets.manager.configure(
        "a", BasketSettings(symbols=["EURUSD"], max_correlated_risk_percent=0.01)
    )
    result = enter(a, b, 300)
    assert result["result"]["reason"] == "CORRELATED_BASKET_EXPOSURE"


def test_legacy_basket_requires_own_acceptance_after_account_authorization(basket_execution, tmp_path):
    a, v, db = basket_execution
    a.store.toggle("a", True)
    db.set_setting("paused", False)
    with pytest.raises(ExecutionBlocked, match="BASKET_DEMO_ACCEPTANCE_REQUIRED"):
        a.baskets.manager.switch("a", True)
    add_account(db, tmp_path, aid="live", mode="LIVE", login=125)
    with pytest.raises(ExecutionBlocked, match="ACCOUNT_AUTHORIZATION_REQUIRED"):
        a.baskets.manager.switch("live", True)
    assert not a.baskets.manager.enabled("live")
    cfg = {"id": "live", "login": 125, "server": "Fixture-LIVE", "mode": "LIVE"}
    v.account.login, v.account.server, v.account.trade_mode = 125, "Fixture-LIVE", 2
    live = MT5ExecutionAdapter(v, cfg, db, a.clock, tmp_path)
    live.verify()
    live.store.authorize("live", confirmed=True,
                         identity_hash=live.store.control("live")["identity_hash"])
    assert live.store.status("live")["state"] == "LIVE_EXECUTION_READY"
    assert not live.baskets.manager.enabled("live")
    live.store.toggle("live", True)
    with pytest.raises(ExecutionBlocked, match="BASKET_DEMO_ACCEPTANCE_REQUIRED"):
        live.baskets.manager.switch("live", True)


@pytest.mark.parametrize(
    "pnl,mfe,duration,regime,expected",
    [
        (-10, 0, 0, "SIDEWAYS", "BASKET_STOP_LOSS"),
        (5, 5, 0, "SIDEWAYS", "BASKET_TAKE_PROFIT"),
        (2, 3.5, 0, "SIDEWAYS", "TRAILING_PROFIT"),
        (0, 2.5, 0, "SIDEWAYS", "BREAK_EVEN"),
        (1, 1, 14401, "SIDEWAYS", "TIME_EXIT"),
        (1, 1, 0, "STRONG_BEARISH", "TREND_REVERSAL"),
        (1, 1, 0, "HIGH_VOLATILITY", "VOLATILITY_EXIT"),
    ],
)
def test_exit_conditions(pnl, mfe, duration, regime, expected):
    b = {
        "payload": {
            "config": BasketConfig().model_dump(),
            "metrics": {"net_pnl": pnl, "duration_seconds": duration},
            "mfe": mfe,
            "side": "BUY",
        }
    }
    assert DynamicBasketExitEngine().reason(b, {"regime": regime}) == expected


def test_layering_requires_favorable_distance_and_trend():
    b = {
        "state": "ACTIVE",
        "payload": {
            "config": BasketConfig().model_dump(),
            "side": "BUY",
            "layers": 1,
            "last_layer_price": 100,
        },
    }
    layering = PositionLayeringEngine()
    assert not layering.allowed(b, {"atr": 1}, 99)[0]
    assert layering.allowed(b, {"atr": 1}, 101)[0]
    assert not layering.allowed(b, {"atr": 1}, 104)[0]
    assert not layering.allowed(b, {"atr": 1}, 101, paused=True)[0]
    b["state"] = "EXIT_PENDING"
    assert not layering.allowed(b, {"atr": 1}, 101)[0]
    assert not AIDecisionEngine().decide({"regime": "HIGH_VOLATILITY"}, "TREND", "BUY", True)[
        "allowed"
    ]


def candles(count=250):
    bars = []
    for i in range(count):
        value = 1.1 + i * 0.00001 + math.sin(i / 3) * 0.0001
        bars.append(
            Bar(
                time=10000 + i * 300,
                open=value,
                close=value + 0.00001,
                high=value + 0.00005,
                low=value - 0.00005,
                tick_volume=100 + i % 10,
            )
        )
    return bars


def test_indicators_closed_history_and_replay_costs_and_baseline():
    bars = candles()
    analysis = MarketConditionAnalyzer().analyze(bars)
    assert all(n in analysis["ema"] for n in (9, 21, 50, 200))
    assert 0 <= analysis["rsi"] <= 100 and analysis["atr"] > 0
    assert MarketConditionAnalyzer().analyze(bars[:219])["regime"] == "NO_TRADE"
    request = BasketReplayRequest(
        bars=bars,
        tick_size=0.00001,
        tick_value=1,
        spread=0.0001,
        fault_events={221: "PARTIAL", 222: "DISCONNECT", 223: "REJECT", 224: "SPREAD_EXPANSION"},
    )
    report = basket_replay(request)
    assert report["status"] == "RESEARCH_ONLY"
    assert report["single_position_baseline"]["max_layers"] <= 1
    assert len(report["basket"]["fault_events"]) == 4
    with pytest.raises(ValueError):
        basket_replay(request.model_copy(update={"bars": list(reversed(bars))}))
    with pytest.raises(ValidationError):
        BasketConfig(trailing_distance=float("inf"))


def test_basket_api_authentication_configuration_and_close_confirmation(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        assert client.get("/api/v1/accounts/a/baskets").status_code == 401
        client.post("/api/v1/auth/setup", json={"password": str(uuid4())})
        add_account(app.state.db, tmp_path)
        response = client.put("/api/v1/accounts/a/baskets/settings", json={"symbols": ["EURUSD"]})
        assert response.status_code == 200
        manager = BasketManager(app.state.db)
        b = manager.create("a", "EURUSD", "TREND", "api-fixture", acceptance=True)
        assert (
            client.post(
                f"/api/v1/accounts/a/baskets/{b['id']}/close", json={"confirmed": False}
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/api/v1/accounts/a/baskets/{b['id']}/close", json={"confirmed": True}
            ).status_code
            == 202
        )
        assert (
            client.post("/api/v1/accounts/a/baskets/switch", json={"enabled": True}).status_code
            == 409
        )
        assert (
            client.put(
                "/api/v1/accounts/a/baskets/settings", json={"symbols": ["UNKNOWN"]}
            ).status_code
            == 409
        )


def test_broker_readiness_never_places_orders_and_explains_limits(basket_execution):
    adapter, vendor, db = basket_execution
    before = (list(vendor.deals), list(vendor.open_positions))
    report = adapter.baskets.preflight()
    assert report["source"] == "MT5_BROKER"
    assert report["hedging_account"]
    assert report["symbols"]["EURUSD"]["eligible"]
    assert adapter.baskets.manager.readiness("a")["can_test"]
    with db.connection() as c:
        c.execute("UPDATE accounts SET risk=? WHERE id='a'", (RiskProfile().model_dump_json(),))
    ready = adapter.baskets.manager.readiness("a")
    assert not ready["can_test"]
    assert not next(c for c in ready["checks"] if c["id"] == "positions")["passed"]
    assert (vendor.deals, vendor.open_positions) == before


@pytest.mark.parametrize("condition, reason", [("stale", "STALE_QUOTE"), ("spread", "SPREAD_LIMIT"), ("invalid", "BROKER_QUOTE_UNAVAILABLE")])
def test_broker_readiness_rejects_ineligible_quotes(basket_execution, condition, reason):
    adapter, vendor, _ = basket_execution
    if condition == "stale":
        vendor.quote_age = 20000
    elif condition == "spread":
        vendor.spec.point = 0.00000001
    else:
        vendor.spec.point = float("nan")
    quote = adapter.baskets.preflight()["symbols"]["EURUSD"]
    assert not quote["eligible"] and reason in quote["reasons"]
    assert not adapter.baskets.manager.readiness("a")["can_test"]


def test_demo_api_rejects_limits_and_stale_quote_without_creating_cycle(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post("/api/v1/auth/setup", json={"password": str(uuid4())})
        config = add_account(app.state.db, tmp_path)
        clock = BrokerClock()
        clock.native(0)
        vendor = BasketMT5(tmp_path)
        adapter = MT5ExecutionAdapter(vendor, config, app.state.db, clock, tmp_path)
        adapter.verify()
        adapter.store.record_acceptance("a", {"passed": True, "source": "MT5_BROKER", "entry_deal": 1, "close_deal": 2})
        adapter.store.authorize("a", confirmed=True, identity_hash=adapter.store.control("a")["identity_hash"])
        adapter.baskets.manager.configure("a", BasketSettings(symbols=["EURUSD"]))
        adapter.baskets.markets["EURUSD"] = eligible_market()
        body = {"confirmed": True, "symbol": "EURUSD", "strategy": "TREND", "idempotency_key": "api-readiness-fixture"}
        endpoint = "/api/v1/accounts/a/baskets/demo-test"
        with app.state.db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id='a'", (RiskProfile().model_dump_json(),))
        response = client.post(endpoint, json=body)
        assert response.status_code == 409
        assert response.json()["code"] == "DEMO_TEST_REQUIRES_TWO_POSITION_ACCOUNT_LIMIT"
        with app.state.db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id='a'", (RiskProfile(max_per_symbol=2).model_dump_json(),))
        vendor.quote_age = 20000
        adapter.baskets.preflight()
        response = client.post(endpoint, json=body)
        assert response.status_code == 409 and response.json()["code"] == "STALE_QUOTE"
        assert not adapter.baskets.manager.list("a") and not vendor.sends
        vendor.quote_age = 0
        adapter.baskets.preflight()
        assert client.post(endpoint, json=body).status_code == 202
        assert not vendor.sends  # The API queues a cycle; only the account worker may execute it.


def test_readiness_uses_strategy_spread_cap_even_when_account_cap_passes(basket_execution):
    adapter, vendor, db = basket_execution
    with db.connection() as c:
        c.execute("UPDATE accounts SET risk=? WHERE id='a'", (RiskProfile(max_per_symbol=2, max_spread_points=2000).model_dump_json(),))
    tick = vendor.symbol_info_tick("EURUSD")
    vendor.spec.point = (tick.ask - tick.bid) / 1697
    report = adapter.baskets.preflight()
    assert report["symbols"]["EURUSD"]["eligible"]
    ready = adapter.baskets.manager.readiness("a", "EURUSD", "TREND")
    assert not ready["can_test"] and not ready["can_start"]
    quote = ready["setups"][0]["quote"]
    assert quote["effective_spread_cap_points"] == 30
    assert "BASKET_SPREAD_LIMIT" in quote["reasons"]
    assert not vendor.sends and not adapter.baskets.manager.list("a")


def test_readiness_matches_selected_strategy_and_volume_capacity(basket_execution):
    adapter, _, _ = basket_execution
    manager = adapter.baskets.manager
    manager.configure("a", BasketSettings(symbols=["EURUSD"], strategies=[
        BasketConfig(strategy="TREND", max_layers=1),
        BasketConfig(strategy="PULLBACK", max_layers=2, max_lots=0.02),
        BasketConfig(strategy="BREAKOUT", max_layers=2, max_lots=0.01),
    ]))
    adapter.baskets.preflight()
    assert not manager.readiness("a", "EURUSD", "TREND")["can_test"]
    assert manager.readiness("a", "EURUSD", "PULLBACK")["can_test"]
    assert not manager.readiness("a", "EURUSD", "BREAKOUT")["can_test"]
    assert not manager.readiness("a", "GBPUSD", "PULLBACK")["can_test"]
    manager.configure("a", BasketSettings(symbols=["EURUSD"], strategies=[
        BasketConfig(sizing="RISK", lot=0.01, max_lots=0.01),
    ]))
    assert not manager.readiness("a", "EURUSD", "TREND")["can_test"]
    assert not next(c for c in manager.readiness("a", "EURUSD", "TREND")["checks"]
                    if c["id"] == "test_volume")["passed"]


def test_engine_readiness_distinguishes_test_prerequisites_from_activation(basket_execution):
    adapter, vendor, db = basket_execution
    manager = adapter.baskets.manager
    adapter.baskets.preflight()
    ready = manager.readiness("a")
    assert ready["can_test"] and not ready["can_start"]
    blocking = {c["id"] for c in ready["engine_checks"] if not c["passed"]}
    assert {"basket_acceptance", "auto", "pause"} <= blocking
    db.set_setting("basket_acceptance_v1:Synthetic Broker", {"passed": True, "fixture_only": True})
    assert not manager.readiness("a")["can_start"]
    adapter.store.toggle("a", True)
    db.set_setting("paused", False)
    assert manager.readiness("a")["can_start"]
    manager.switch("a", True)
    assert manager.enabled("a")
    adapter.store.disarm("a", "RISK_PROFILE_CHANGED", revoke=True)
    db.set_setting("paused", True)
    ready = manager.readiness("a")
    assert not ready["can_start"] and not ready["can_test"]
    assert not manager.enabled("a") and not vendor.sends


def test_demo_verification_progress_does_not_imply_acceptance(basket_execution):
    adapter, _, _ = basket_execution
    manager = adapter.baskets.manager
    b = basket(adapter)
    b["payload"]["last_decision"] = {"allowed": False, "reasons": ["NO_TRADE"]}
    manager.save(b, "ANALYZING")
    ready = manager.readiness("a")
    assert ready["test"]["layers"] == 0
    assert ready["test"]["state"] == "ANALYZING"
    assert ready["test"]["reasons"] == ["NO_TRADE"]
    assert not ready["can_start"] and not manager.acceptance("a")


@pytest.mark.parametrize("condition,blocked", [
    ("signal", "strategy_signal"), ("history", "market_history"),
    ("risk", "test_risk"), ("margin", "test_margin"), ("capacity", "test_capacity"),
])
def test_demo_preflight_requires_signal_and_both_layer_capacity(basket_execution, condition, blocked):
    a, vendor, db = basket_execution
    if condition == "signal":
        a.baskets.markets["EURUSD"]["regime"] = "SIDEWAYS"
    elif condition == "history":
        a.baskets.markets["EURUSD"]["as_of"] = 1
    elif condition == "risk":
        a.baskets.manager.configure("a", BasketSettings(symbols=["EURUSD"],
            strategies=[BasketConfig(max_loss_cash=1.5)]))
    elif condition == "margin":
        vendor.account.margin_free = 2000
    elif condition == "capacity":
        b = basket(a)
        enter(a, b)
        with db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id='a'",
                      (RiskProfile(max_positions=2, max_per_symbol=2).model_dump_json(),))
    before = (len(vendor.sends), len(a.baskets.manager.list("a")))
    a.baskets.preflight()
    ready = a.baskets.manager.readiness("a", "EURUSD", "TREND")
    assert not ready["can_test"]
    assert not next(c for c in ready["checks"] if c["id"] == blocked)["passed"]
    assert (len(vendor.sends), len(a.baskets.manager.list("a"))) == before
    if condition == "risk":
        plan = ready["setups"][0]["entry_plan"]
        assert plan["planned_volume"] == 0.01
        assert plan["two_layer_stop_risk"] > plan["basket_risk_budget"]
        assert plan["two_layer_stop_risk"] / 2 < plan["basket_risk_budget"]


@pytest.mark.parametrize("condition,code", [
    ("signal", "BASKET_DEMO_SIGNAL_REQUIRED"),
    ("risk", "BASKET_DEMO_TWO_LAYER_RISK"),
    ("history", "BASKET_DEMO_MARKET_HISTORY_REQUIRED"),
    ("margin", "BASKET_DEMO_MARGIN_REQUIRED"),
])
def test_demo_api_rejects_impossible_setup_before_creating_cycle(tmp_path, condition, code):
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.post("/api/v1/auth/setup", json={"password": str(uuid4())})
        config = add_account(app.state.db, tmp_path)
        with app.state.db.connection() as c:
            c.execute("UPDATE accounts SET risk=? WHERE id='a'",
                      (RiskProfile(max_positions=2, max_per_symbol=2).model_dump_json(),))
        clock = BrokerClock()
        clock.native(0)
        vendor = BasketMT5(tmp_path)
        a = MT5ExecutionAdapter(vendor, config, app.state.db, clock, tmp_path)
        a.verify()
        a.store.record_acceptance("a", {"passed": True, "source": "MT5_BROKER",
                                      "entry_deal": 1, "close_deal": 2, "fixture_only": True})
        a.store.authorize("a", confirmed=True, identity_hash=a.store.control("a")["identity_hash"])
        a.baskets.manager.configure("a", BasketSettings(symbols=["EURUSD"],
            strategies=[BasketConfig(max_loss_cash=1.5 if condition == "risk" else 10)]))
        a.baskets.markets["EURUSD"] = eligible_market()
        if condition == "signal":
            a.baskets.markets["EURUSD"]["regime"] = "SIDEWAYS"
        if condition == "history":
            a.baskets.markets["EURUSD"]["as_of"] = 1
        if condition == "margin":
            vendor.account.margin_free = 2000
        a.baskets.preflight()
        response = client.post("/api/v1/accounts/a/baskets/demo-test", json={
            "confirmed": True, "symbol": "EURUSD", "strategy": "TREND",
            "idempotency_key": "ineligible-" + condition})
        assert response.status_code == 409 and response.json()["code"] == code
        assert not a.baskets.manager.list("a") and not vendor.sends


def test_invalid_broker_point_does_not_crash_history_preflight(basket_execution):
    a, vendor, _ = basket_execution
    vendor.spec.point = 0
    a.baskets.markets.clear()
    def unexpected_history(*args):
        pytest.fail("Invalid quote must be rejected before history calculation")
    vendor.copy_rates_from_pos = unexpected_history
    report = a.baskets.preflight()
    assert report["symbols"]["EURUSD"]["reasons"] == ["BROKER_QUOTE_UNAVAILABLE"]
    assert not a.baskets.manager.readiness("a")["can_test"] and not vendor.sends
