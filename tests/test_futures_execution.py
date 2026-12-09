import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.basket import futures_execution
from desitraderpro.basket.futures import FuturesCredentials, PreflightError
from desitraderpro.basket.futures_execution import FuturesExecution
from desitraderpro.binance_accounts import fingerprint
from desitraderpro.binance_client import ORIGINS, BinanceClient, ExchangeError
from desitraderpro.db import Database


class Exchange:
    usdm_identity = BinanceClient.usdm_identity

    def __init__(self):
        self.environment = "LIVE"
        self.algos = {}
        self.entries = {}
        self.sent = []
        self.quantities = {"BTCUSDT": "0", "XAUUSDT": "0"}
        self.dual = False
        self.alias = "fixture"
        self.balances = [{"asset": "USDT", "wallet": "1000", "equity": "1000", "available": "1000"}]
        self.lost_batch = False
        self.stop_error = None
        self.entry_style = "LIMIT"
        self.lost_exit = False
        self.lost_cancel = False

    @property
    def quantity(self):
        return self.quantities["BTCUSDT"]

    @quantity.setter
    def quantity(self, value):
        self.quantities["BTCUSDT"] = value

    def snapshot(self, environment, product, creds):
        assert (environment, product) == (self.environment, "USDM")
        assert creds.key == "fixture"
        return self.alias, {
            "permissions": dict(
                key_trade=True, account_trade=True, withdrawals_disabled=True, ip_restricted=True
            ),
            "orders": [],
            "positions": [],
            "balances": self.balances,
        }

    def _signed(self, origin, product, path, weight, credential, *, method="GET", **params):
        assert origin == ORIGINS[self.environment, "USDM"]
        assert product == "USDM" and credential.key == "fixture"
        endpoint = path.rsplit("/", 1)[-1]
        if method in {"POST", "DELETE"}:
            self.sent.append((method, endpoint, params))
        if endpoint == "accountConfig":
            return {}
        if endpoint == "balance":
            return [{"accountAlias": self.alias}]
        if endpoint == "dual":
            return {"dualSidePosition": self.dual}
        if endpoint == "positionRisk":
            return [
                {
                    "symbol": params["symbol"],
                    "positionSide": "BOTH",
                    "positionAmt": self.quantities[params["symbol"]],
                }
            ]
        if endpoint == "algoOrder":
            client_id = params["clientAlgoId"]
            if method == "POST":
                if self.stop_error and params["type"] == "STOP_MARKET":
                    raise self.stop_error
                self.algos[client_id] = {
                    **params,
                    "algoStatus": "NEW",
                    "orderType": params["type"],
                    "closePosition": params.get("closePosition") == "true",
                    "reduceOnly": params.get("reduceOnly") == "true",
                }
            if client_id not in self.algos:
                raise ExchangeError("not_found")
            if method == "DELETE":
                self.algos[client_id]["algoStatus"] = "CANCELED"
            return dict(self.algos[client_id])
        if endpoint == "batchOrders":
            batch = json.loads(params["batchOrders"])
            assert any(
                row["algoStatus"] == "NEW" and row["orderType"] == "STOP_MARKET"
                for row in self.algos.values()
            )
            if self.entry_style == "HYBRID":
                return self.hybrid_batch(batch)
            assert all(
                row["type"] == self.entry_style and row["positionSide"] == "BOTH" for row in batch
            )
            if self.entry_style == "MARKET":
                assert all("price" not in row and "timeInForce" not in row for row in batch)
            else:
                assert all(row["timeInForce"] == "IOC" for row in batch)
            first, second = batch
            accepted = {
                **first,
                "clientOrderId": first["newClientOrderId"],
                "status": "FILLED",
                "executedQty": "0.002",
                "orderId": 101,
            }
            partial = {
                **second,
                "clientOrderId": second["newClientOrderId"],
                "status": "EXPIRED",
                "executedQty": "0.001",
                "orderId": 102,
            }
            self.entries.update(
                {accepted["clientOrderId"]: accepted, partial["clientOrderId"]: partial}
            )
            self.quantities[first["symbol"]] = "0.003" if first["side"] == "BUY" else "-0.003"
            if self.lost_batch:
                raise ExchangeError("network")
            return [accepted, partial]
        if endpoint == "order":
            if method == "POST":
                assert params["reduceOnly"] == "true" and params["side"] == "SELL"
                record = {
                    **params,
                    "reduceOnly": True,
                    "status": "FILLED",
                    "executedQty": self.quantity,
                    "orderId": 110,
                    "clientOrderId": params["newClientOrderId"],
                }
                self.entries[record["clientOrderId"]] = record
                self.quantity = "0"
                if self.lost_exit:
                    raise ExchangeError("network")
                return record
            if params["origClientOrderId"] not in self.entries:
                raise ExchangeError("not_found")
            record = self.entries[params["origClientOrderId"]]
            if method == "DELETE":
                assert record["type"] == "LIMIT" and record["timeInForce"] == "GTD"
                assert record["status"] in {"NEW", "PARTIALLY_FILLED"}
                record["status"] = "CANCELED"
                if self.lost_cancel:
                    self.lost_cancel = False
                    raise ExchangeError("network")
            return dict(record)
        raise AssertionError(path)

    def hybrid_batch(self, batch):
        assert [row["type"] for row in batch] == ["MARKET", "LIMIT"]
        market, pending = batch
        assert pending["timeInForce"] == "GTD" and pending["goodTillDate"] > 1_790_000_600_000
        assert pending["price"] == "99.5" and pending["newOrderRespType"] == "ACK"
        assert "price" not in market and "timeInForce" not in market
        records = []
        for index, (row, status, filled) in enumerate(
            ((market, "FILLED", "0.002"), (pending, "NEW", "0"))
        ):
            record = {
                **row,
                "status": status,
                "orderId": 200 + index,
                "executedQty": filled,
                "clientOrderId": row["newClientOrderId"],
                "origQty": row["quantity"],
            }
            self.entries[record["clientOrderId"]] = record
            records.append(record)
        self.quantity = "0.002"
        if self.lost_batch:
            raise ExchangeError("network")
        return records


@pytest.fixture
def system(tmp_path, monkeypatch):
    now = [1_790_000_000_000]
    monkeypatch.setattr(futures_execution, "ms", lambda: now[0])
    db = Database(tmp_path / "futures.sqlite3")
    exchange = Exchange()
    risk = {"selected": True, "btc_enabled": True, "revision": 1}
    db.set_setting("fixture-risk", risk)
    signal = {
        "id": "confirmed-ab",
        "source_department": "AB",
        "source_a": "signal-a",
        "source_b": "signal-b",
        "symbol": "BTCUSDT",
        "issued_ms": now[0] + 1,
        "expires_ms": now[0] + 30000,
    }
    account = {
        "id": "desk",
        "enabled": 1,
        "revision": 1,
        "identity_hash": fingerprint("fixture"),
        "environment": "LIVE",
    }
    engine = SimpleNamespace(
        db=db,
        client=exchange,
        accounts=SimpleNamespace(
            exclusive=lambda account_id: nullcontext(),
            _public=lambda data: {"stale": False},
            _audit=lambda *args, **kwargs: None,
        ),
        key=lambda account_id: "fixture-risk",
        _account=lambda account_id: account,
        credentials=lambda acct: FuturesCredentials("fixture", "test-secret", acct["environment"]),
        contracts=lambda environment: {
            symbol: {"status": "TRADING"} for symbol in ("BTCUSDT", "XAUUSDT")
        },
        active_signals=lambda: [signal],
        verify_market_quote=lambda credential, plan: None,
        prepare=lambda *args, **kwargs: {
            "signal": signal.copy(),
            "plan": {
                "side": "BUY",
                "symbol": "BTCUSDT",
                "entry_count": 2,
                "quantity_per_entry": "0.002",
                "margin_reservation_usdt": "100",
                "free_margin_budget_usdt": "980",
                "notional_usdt": "200",
                "limit": "100",
                "stop": "98",
                "target": "103",
                "trailing_enabled": True,
                "trailing_callback_percent": "0.5",
            },
        },
    )
    execution = FuturesExecution(engine, True)
    try:
        yield execution, exchange, now
    finally:
        execution.close()
        db.close()


def test_never_trades_before_explicit_start_and_reconciles_after_stop_and_restart(system):
    execution, exchange, now = system
    execution.process("desk")
    assert not exchange.sent
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    basket = execution._open("desk")
    assert basket["state"] == "PROTECTED"
    assert basket["position_quantity"] == "0.003"
    assert [entry["filled"] for entry in basket["entries"]] == ["0.002", "0.001"]
    assert [kind for method, kind, _ in exchange.sent] == [
        "algoOrder",
        "batchOrders",
        "algoOrder",
        "algoOrder",
    ]
    assert [row["orderType"] for row in exchange.algos.values()] == [
        "STOP_MARKET",
        "TAKE_PROFIT_MARKET",
        "TRAILING_STOP_MARKET",
    ]
    execution.stop_account("desk")
    assert execution.read()["enabled_accounts"] == []
    restart = FuturesExecution(execution.engine, True)
    assert restart.read()["enabled_accounts"] == []
    exchange.quantity = "0"
    restart.process("desk")
    assert restart._open("desk")["state"] == "VERIFY_FLAT"
    now[0] += 5_000
    restart.process("desk")
    assert restart._open("desk")["state"] == "CLEANUP"
    restart.process("desk")
    assert restart._open("desk") is None
    assert restart.read()["baskets"][0]["state"] == "CLOSED"
    assert sum(path == "batchOrders" for _, path, _ in exchange.sent) == 1


def test_batch_timeout_reconciles_original_order_ids_without_resubmission(system):
    execution, exchange, now = system
    exchange.lost_batch = True
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    assert execution.read()["enabled_accounts"] == []
    assert execution._open("desk")["state"] == "PROTECTED"
    assert [entry["exchange_order_id"] for entry in execution._open("desk")["entries"]] == [
        "101",
        "102",
    ]
    execution.process("desk")
    assert sum(path == "batchOrders" for _, path, _ in exchange.sent) == 1


def test_missing_initial_stop_and_wrong_position_mode_block_entry(system):
    execution, exchange, now = system
    exchange.dual = True
    with pytest.raises(PreflightError, match="One-way Mode"):
        execution.start_account("desk", "START LIVE FUTURES")
    assert not exchange.sent
    exchange.dual = False
    exchange.stop_error = ExchangeError("network")
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    execution.process("desk")
    assert execution.read()["enabled_accounts"] == []
    assert execution._open("desk")["state"] == "CLEANUP"
    assert not any(path == "batchOrders" for _, path, _ in exchange.sent)


def test_confirmed_rejection_of_initial_stop_finishes_without_submitting_entries(system):
    execution, exchange, now = system
    exchange.stop_error = ExchangeError("order_rejected", exchange_code=-2021)
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    state = execution.read()
    assert state["enabled_accounts"] == []
    assert execution._open("desk") is None
    assert state["baskets"][0]["state"] == "NO_FILL"
    assert [path for _, path, _ in exchange.sent] == ["algoOrder"]


def test_emergency_stop_between_protection_and_entry_survives_reset(system, monkeypatch):
    execution, exchange, now = system
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    position = execution.position

    def trip_emergency_stop(basket, credential):
        execution.db.set_setting("kill_switch", True)
        execution.stop_all("The workspace emergency stop is active.")
        execution.db.set_setting("kill_switch", False)
        return position(basket, credential)

    monkeypatch.setattr(execution, "position", trip_emergency_stop)
    execution.process("desk")
    execution.process("desk")
    execution.process("desk")
    assert execution._open("desk") is None
    assert execution.read()["enabled_accounts"] == []
    assert not any(path == "batchOrders" for _, path, _ in exchange.sent)


def test_lost_protection_submits_one_reduce_only_exit_and_reconciles(system):
    execution, exchange, now = system
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    stop_id = execution._open("desk")["stop_id"]
    exchange.algos[stop_id]["algoStatus"] = "CANCELED"
    exchange.lost_exit = True
    execution.process("desk")
    execution.process("desk")
    now[0] += 5000
    execution.process("desk")
    execution.process("desk")
    assert execution.read()["enabled_accounts"] == []
    assert execution._open("desk") is None
    assert (
        sum(method == "POST" and endpoint == "order" for method, endpoint, _ in exchange.sent) == 1
    )


@pytest.mark.parametrize(
    ("balance", "reason"),
    [
        (None, "has not reported a USDT Futures balance"),
        ({"wallet": "0", "equity": "0", "available": "0"}, "wallet has 0 USDT"),
        ({"wallet": "100", "equity": "100", "available": "20"}, "20 USDT free-margin reserve"),
        ({"wallet": "100", "equity": "100", "available": None}, "complete USDT margin data"),
    ],
)
def test_start_and_verify_block_when_usdt_margin_is_unavailable(system, balance, reason):
    execution, exchange, _ = system
    exchange.balances = [{"asset": "USDT", **balance}] if balance is not None else []
    for operation in (
        lambda account_id: execution.start_account(account_id, "START LIVE FUTURES"),
        execution.verify_account,
    ):
        with pytest.raises(PreflightError, match=reason):
            operation("desk")
    assert execution.read()["enabled_accounts"] == []
    assert not exchange.sent


def test_verify_account_checks_permissions_without_arming_or_placing_orders(system):
    execution, exchange, _ = system
    assert execution.verify_account("desk")["verified_at"]
    assert execution.read()["enabled_accounts"] == []
    assert not exchange.sent

    exchange.dual = True
    with pytest.raises(PreflightError, match="One-way Mode"):
        execution.verify_account("desk")
    assert not exchange.sent


def test_wrong_identity_blocks_start_and_active_basket_actions(system):
    execution, exchange, now = system
    exchange.alias = "different"
    with pytest.raises(PreflightError, match="identity changed"):
        execution.verify_account("desk")
    with pytest.raises(PreflightError, match="identity changed"):
        execution.start_account("desk", "START LIVE FUTURES")
    assert not exchange.sent

    exchange.alias = "fixture"
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    assert execution._open("desk")["state"] == "PROTECTED"
    sent = list(exchange.sent)
    exchange.alias = "different"
    execution.process("desk")
    assert exchange.sent == sent
    assert execution.read()["enabled_accounts"] == []
    assert execution.read()["messages"]["desk"] == "Binance account identity changed."


def start_hybrid(system):
    execution, exchange, now = system
    prepare = execution.engine.prepare

    def hybrid(*args, **kwargs):
        report = prepare(*args, **kwargs)
        report["plan"].update(
            strategy="MARKET_AND_LIMIT",
            pending_limit_ttl_seconds=5,
            entry_orders=[
                {"kind": "MARKET", "quantity": "0.002", "price": None},
                {"kind": "LIMIT_GTD", "quantity": "0.003", "price": "99.5"},
            ],
        )
        return report

    execution.engine.prepare = hybrid
    exchange.entry_style = "HYBRID"
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    return execution._open("desk")


def test_same_batch_market_and_pending_limit_with_partial_fill_and_expiry(system):
    execution, exchange, now = system
    basket = start_hybrid(system)
    assert basket["state"] == "PROTECTED_PENDING_LIMITS"
    assert [entry["state"] for entry in basket["entries"]] == ["FILLED", "NEW"]
    assert [path for _, path, _ in exchange.sent].count("batchOrders") == 1
    assert any(row["orderType"] == "STOP_MARKET" for row in exchange.algos.values())
    assert not any(row["orderType"] == "TRAILING_STOP_MARKET" for row in exchange.algos.values())

    pending = exchange.entries[basket["entries"][1]["id"]]
    pending.update(status="PARTIALLY_FILLED", executedQty="0.001")
    exchange.quantity = "0.003"
    execution.process("desk")
    assert execution._open("desk")["entries"][1]["state"] == "PARTIALLY_FILLED"
    now[0] += 5000
    execution.process("desk")
    execution.process("desk")
    basket = execution._open("desk")
    assert basket["state"] == "PROTECTED"
    assert basket["entries"][1]["state"] == "CANCELED"
    assert basket["position_quantity"] == "0.003"
    assert sum(method == "DELETE" and path == "order" for method, path, _ in exchange.sent) == 1


def test_pending_cancel_is_scoped_and_reconciles_lost_reply_after_restart(system):
    execution, exchange, _ = system
    basket = start_hybrid(system)
    with pytest.raises(futures_execution.HTTPException) as wrong_account:
        execution.request_cancel_pending("other-desk", basket["id"])
    assert wrong_account.value.status_code == 404
    assert execution.request_cancel_pending("desk", basket["id"])["state"] == "CANCEL_REQUESTED"
    exchange.lost_cancel = True
    restarted = FuturesExecution(execution.engine, True)
    try:
        restarted.process("desk")
        restarted.process("desk")
        after = restarted._open("desk")
        assert after["entries"][1]["state"] == "CANCELED"
        assert after["position_quantity"] == "0.002"
        assert sum(method == "DELETE" and path == "order" for method, path, _ in exchange.sent) == 1
        assert [path for _, path, _ in exchange.sent].count("batchOrders") == 1
    finally:
        restarted.close()


def test_protective_close_cancels_resting_entries_before_reducing_a_late_fill(system):
    execution, exchange, _ = system
    basket = start_hybrid(system)
    exchange.algos[basket["stop_id"]]["algoStatus"] = "FINISHED"
    exchange.quantity = "0"
    execution.process("desk")
    assert execution._open("desk")["entries"][1]["state"] == "CANCELED"
    assert not any(method == "POST" and path == "order" for method, path, _ in exchange.sent)
    # A partially filled LIMIT can report its last fill in the cancel result.
    basket = execution._open("desk")
    basket["entries"][1]["filled"] = "0.001"
    execution._save(basket, basket["state"], basket["message"])
    exchange.quantity = "0.001"
    execution.process("desk")
    assert execution._open("desk")["exit_reason"] == "PENDING_EXIT"
    assert exchange.quantity == "0"


def test_market_entry_payload_still_reconciles_with_protection(system):
    execution, exchange, now = system
    prepare = execution.engine.prepare

    def market_plan(*args, **kwargs):
        report = prepare(*args, **kwargs)
        report["plan"]["strategy"] = "MARKET"
        return report

    execution.engine.prepare = market_plan
    exchange.entry_style = "MARKET"
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    assert execution._open("desk")["state"] == "PROTECTED"


def test_operator_close_is_account_scoped_and_idempotent(system):
    execution, exchange, now = system
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    execution.process("desk")
    basket = execution._open("desk")
    with pytest.raises(futures_execution.HTTPException) as wrong_account:
        execution.request_close("another-account", basket["id"])
    assert wrong_account.value.status_code == 404
    for _ in range(2):
        assert execution.request_close("desk", basket["id"])["state"] == "CLOSE_REQUESTED"
    exchange.lost_exit = True
    execution.process("desk")
    execution.process("desk")
    now[0] += 5000
    execution.process("desk")
    execution.process("desk")
    assert execution.read()["baskets"][0]["state"] == "CLOSED"
    assert execution.read()["baskets"][0]["exit_reason"] == "OPERATOR"
    assert (
        sum(method == "POST" and endpoint == "order" for method, endpoint, _ in exchange.sent) == 1
    )


def enable_gold(execution):
    risk = execution.db.setting("fixture-risk", {})
    execution.db.set_setting("fixture-risk", {**risk, "gold_enabled": True})


@pytest.mark.parametrize("btc_side", ["BUY", "SELL"])
def test_both_contracts_reach_exchange_and_reconcile_independent_baskets(
    system, monkeypatch, btc_side
):
    execution, exchange, now = system
    enable_gold(execution)
    original = execution.engine.active_signals()[0]
    signals = {
        "BTCUSDT": {**original, "side": btc_side},
        "XAUUSDT": {
            **original,
            "id": "gold",
            "symbol": "XAUUSDT",
            "side": "SELL" if btc_side == "BUY" else "BUY",
        },
    }
    prepare = execution.engine.prepare
    original_signed = exchange._signed
    both_submitting = Barrier(2)

    def prepare_for_symbol(account_id, symbol, *args, **kwargs):
        report = prepare(account_id, symbol, *args, **kwargs)
        report["signal"] = signals[symbol]
        report["plan"].update(symbol=symbol, side=signals[symbol]["side"])
        return report

    def concurrent_signed(origin, product, path, weight, credential, **params):
        if path.endswith("/batchOrders"):
            both_submitting.wait(6)
        return original_signed(origin, product, path, weight, credential, **params)

    monkeypatch.setattr(execution.engine, "prepare", prepare_for_symbol)
    monkeypatch.setattr(execution.engine, "active_signals", lambda: list(signals.values()))
    monkeypatch.setattr(exchange, "_signed", concurrent_signed)
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    pending = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        execution.schedule(pool, pending, {})
        for request in pending.values():
            request.result()
    baskets = {row["symbol"]: row for row in execution.read()["baskets"]}
    assert len(baskets) == 2 and len({row["id"] for row in baskets.values()}) == 2
    for symbol, basket in baskets.items():
        assert basket["signal"]["id"] == signals[symbol]["id"]
        assert basket["state"] == "PROTECTED"
        assert basket["position_quantity"] == exchange.quantities[symbol]
    assert sum(path == "batchOrders" for _, path, _ in exchange.sent) == 2


def test_symbol_requests_progress_while_another_symbol_is_waiting(system, monkeypatch):
    execution, _, now = system
    enable_gold(execution)
    original = execution.engine.active_signals()[0]
    gold = {**original, "id": "gold", "symbol": "XAUUSDT"}
    execution.engine.active_signals = lambda: [original, gold]
    entered, release, finished = Event(), Event(), Event()

    def submit(account, risk, session, signal):
        if signal["symbol"] == "BTCUSDT":
            entered.set()
            assert release.wait(6)
        else:
            assert entered.wait(6)
            finished.set()

    monkeypatch.setattr(execution, "submit_signal", submit)
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    pending = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            execution.schedule(pool, pending, {})
            assert entered.wait(6)
            assert finished.wait(6)
        finally:
            release.set()
        for request in pending.values():
            request.result()
    execution.stop_symbol("desk", "BTCUSDT", "Bitcoin recovery required")
    assert execution.read()["enabled_contracts"] == {"desk": ["XAUUSDT"]}


@pytest.mark.parametrize(("margin", "admitted"), [("120", 2), ("70", 1)])
def test_two_symbol_admission_reserves_shared_margin_atomically(system, margin, admitted):
    execution, _, now = system
    enable_gold(execution)
    execution.start_account("desk", "START LIVE FUTURES")
    now[0] += 2
    session = execution.sessions["desk"]
    account = execution.engine._account("desk")
    start = Barrier(2)

    def admit(symbol):
        start.wait(5)
        basket = {
            "id": symbol,
            "symbol": symbol,
            "state": "ARMING_STOP",
            "signal": {"id": "signal-" + symbol, "expires_ms": now[0] + 5000},
            "plan": {
                "margin_reservation_usdt": margin,
                "free_margin_budget_usdt": "240",
                "notional_usdt": "130",
            },
        }
        if admitted == 1:
            # Both candidates individually fit. Together they exceed the account budget.
            basket["plan"]["free_margin_budget_usdt"] = "100"
        try:
            return execution.reserve(account, session, basket)
        except PreflightError as exc:
            assert "Insufficient account margin" in str(exc)
            return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(admit, ["BTCUSDT", "XAUUSDT"])) == admitted


def test_legacy_demo_account_cannot_start_new_entries(system):
    execution, exchange, _ = system
    execution.engine._account("desk")["environment"] = "DEMO"
    with pytest.raises(PreflightError, match="require a production Binance account"):
        execution.start_account("desk", "START LIVE FUTURES")
    assert execution.read()["enabled_accounts"] == []
    assert not exchange.sent


def test_api_requires_operator_exact_confirmation_and_running_worker(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    route = "/api/v1/basket-engine/futures/accounts/desk/execution/start"
    verify = route.removesuffix("/start") + "/verify"
    with TestClient(app) as client:
        assert client.get(verify).status_code == 401
        assert client.post(route, json={"confirmation": "START LIVE FUTURES"}).status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        assert client.get(verify).status_code == 503
        assert client.post(route, json={"confirmation": "start"}).status_code == 422
        assert client.post(route, json={"confirmation": "START LIVE FUTURES"}).status_code == 503
        assert (
            client.get("/api/v1/basket-engine/futures").json()["execution"]["enabled_accounts"]
            == []
        )
