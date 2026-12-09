import hashlib
import hmac
import io
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.binance_accounts import AccountInput, BinanceAccounts
from desitraderpro.binance_client import (
    ORIGINS,
    BinanceClient,
    Credentials,
    ExchangeError,
    RequestBudget,
)
from desitraderpro.db import Database
from desitraderpro.security import password_hash

KEY = "fixtureOnlyKey0000000001"
SECRET = "fixtureOnlySecret000001"
NEW_KEY = "fixtureOnlyKey0000000002"
NEW_SECRET = "fixtureOnlySecret000002"
API = "/api/v1/binance/accounts"
INPUT = {
    "environment": "DEMO",
    "product": "SPOT",
    "name": "Binance demo",
    "api_key": KEY,
    "api_secret": SECRET,
}
FUTURES_BALANCE = {
    "asset": "USDT",
    "walletBalance": "20.25",
    "marginBalance": "20.15",
    "availableBalance": "19.5",
    "unrealizedProfit": "-0.10",
}
FUTURES_POSITIONS = [
    {"symbol": "ETHUSDT", "positionAmt": "0", "positionSide": "BOTH"},
    {
        "symbol": "BTCUSDT",
        "positionAmt": "-0.002",
        "positionSide": "SHORT",
        "unrealizedProfit": "-0.1",
    },
]
RECEIVED_ORDER = {
    "orderId": 4,
    "symbol": "BTCUSDT",
    "side": "SELL",
    "type": "LIMIT",
    "status": "PARTIALLY_FILLED",
    "price": "78000",
    "origQty": "0.003",
    "executedQty": "0.001",
}
ALGO_ORDER = {
    "algoId": 5,
    "symbol": "BTCUSDT",
    "side": "BUY",
    "orderType": "STOP_MARKET",
    "algoStatus": "NEW",
    "quantity": "0.002",
}


class Exchange(BinanceClient):
    """Substitute a documented response only at the HTTP transport boundary."""

    def __init__(self):
        super().__init__()
        self.calls = []
        self.identity = 458219
        self.error = None
        self.retry_after = 0
        self.trade_allowed = True
        self.withdrawals = False
        self.started = self.release = None
        self.omit_balances = False
        self.futures_balance = FUTURES_BALANCE
        self.config_alias = "abcxyz1234"
        self.balance_aliases = ["fresh1234", "fresh1234"]

    def _http(self, origin, path, weight, query="", key=None, *, method="GET"):
        self.calls.append((origin, path, query, key))
        if path.endswith("/time"):
            assert not query and not key
            return {"serverTime": 1795800000000}
        assert key in (KEY, NEW_KEY)
        plaintext, digest = query.rsplit("&signature=", 1)
        secret = SECRET if key == KEY else NEW_SECRET
        assert hmac.compare_digest(
            digest, hmac.new(secret.encode(), plaintext.encode(), hashlib.sha256).hexdigest()
        )
        assert "recvWindow=3000" in plaintext and "timestamp=17958" in plaintext
        if self.started and key == KEY:
            self.started.set()
            assert self.release.wait(3)
        if self.error:
            error, self.error = self.error, None
            raise ExchangeError(error, self.retry_after)
        if path == "/sapi/v1/account/apiRestrictions":
            return {
                "enableWithdrawals": self.withdrawals,
                "enableReading": True,
                "enableFutures": True,
                "enableSpotAndMarginTrading": self.trade_allowed,
                "ipRestrict": True,
            }
        if path == "/api/v3/account":
            result = {"uid": self.identity, "canTrade": True}
            if not self.omit_balances:
                result["balances"] = [
                    {"asset": "BTC", "free": "0.1", "locked": "0.0001"},
                    {"asset": "USDT", "free": "25.50", "locked": "4.5"},
                ]
            return result
        if path == "/fapi/v1/accountConfig":
            config = {"canTrade": True}
            if self.config_alias is not None:
                config["accountAlias"] = self.config_alias
            return config
        if path == "/fapi/v3/balance":
            return [{"accountAlias": alias} for alias in self.balance_aliases]
        if path == "/fapi/v3/account":
            return {"assets": [self.futures_balance], "positions": FUTURES_POSITIONS}
        if path == "/dapi/v1/account":
            margin = {k: v for k, v in FUTURES_BALANCE.items() if k != "availableBalance"}
            return {
                "canTrade": True,
                "assets": [{**margin, "asset": "BTC"}],
                "positions": [{**FUTURES_POSITIONS[1], "symbol": "BTCUSD_PERP"}],
            }
        if path.endswith("/openOrders"):
            return [RECEIVED_ORDER]
        if path == "/fapi/v1/openAlgoOrders":
            return [ALGO_ORDER]
        raise AssertionError(path)


@pytest.mark.parametrize("product", ["SPOT", "USDM", "COINM"])
def test_signed_demo_endpoints_and_product_snapshots(product):
    exchange = Exchange()
    identity, snapshot = exchange.snapshot("DEMO", product, Credentials(KEY, SECRET))
    assert {origin for origin, *_ in exchange.calls} == {ORIGINS["DEMO", product]}
    assert snapshot["permissions"]["key_trade"] is None
    assert snapshot["orders"][0]["filled"] == "0.001"
    if product == "SPOT":
        assert identity == "458219"
        assert snapshot["balances"][0]["wallet"] == "0.1001"
        assert snapshot["positions"] is None
    else:
        assert len(snapshot["positions"]) == 1
        assert snapshot["positions"][0]["side"] == "SHORT"
        assert snapshot["positions"][0]["quantity"] == "-0.002"
    if product == "USDM":
        assert identity == "abcxyz1234"
        assert snapshot["orders"][1]["type"] == "STOP_MARKET"
    if product == "COINM":
        assert snapshot["balances"][0]["available"] is None


def test_usdm_snapshot_preserves_exchange_reported_zero_usdt():
    exchange = Exchange()
    exchange.futures_balance = {**dict.fromkeys(FUTURES_BALANCE, "0.00000000"), "asset": "USDT"}
    _, snapshot = exchange.snapshot("LIVE", "USDM", Credentials(KEY, SECRET))
    assert snapshot["balances"] == [
        {
            "asset": "USDT",
            "wallet": "0.00000000",
            "available": "0.00000000",
            "equity": "0.00000000",
            "unrealized": "0.00000000",
        }
    ]


def test_exchange_timestamp_resync_is_read_only():
    exchange = Exchange()
    exchange.error = "time"
    exchange.snapshot("DEMO", "SPOT", Credentials(KEY, SECRET))
    assert [path for _, path, *_ in exchange.calls] == [
        "/api/v3/time",
        "/api/v3/account",
        "/api/v3/time",
        "/api/v3/account",
        "/api/v3/openOrders",
    ]


def test_production_permissions_are_verified_before_access():
    exchange = Exchange()
    exchange.withdrawals = True
    with pytest.raises(ExchangeError, match="withdrawals disabled"):
        exchange.snapshot("LIVE", "USDM", Credentials(KEY, SECRET))
    assert {origin for origin, *_ in exchange.calls} == {ORIGINS["LIVE", "SPOT"]}
    exchange.withdrawals = False
    exchange.trade_allowed = False
    _, snapshot = exchange.snapshot("LIVE", "SPOT", Credentials(KEY, SECRET))
    assert snapshot["permissions"] == {
        "account_trade": True,
        "key_trade": False,
        "ip_restricted": True,
        "withdrawals_disabled": True,
    }


def test_http_rejects_redirects_and_sanitizes_rate_limit(monkeypatch):
    client = BinanceClient()
    origin = ORIGINS["DEMO", "SPOT"]
    seen = []

    def reject(req, timeout):
        seen.append(req)
        raise HTTPError(
            req.full_url, 429, SECRET, {"Retry-After": "90"}, io.BytesIO(SECRET.encode())
        )

    monkeypatch.setattr(client.opener, "open", reject)
    with pytest.raises(ExchangeError) as first:
        client._http(origin, "/api/v3/account", 20, "signature=falsesignature", KEY)
    assert first.value.retry_after == 90
    assert all(value not in str(first.value) for value in (SECRET, KEY, "falsesignature"))
    with pytest.raises(ExchangeError, match="capacity"):
        client._http(origin, "/api/v3/account", 20, key=KEY)
    assert len(seen) == 1
    assert urlsplit(seen[0].full_url).netloc == "testnet.binance.vision"
    assert seen[0].get_method() == "GET"
    # The urllib redirect handler would issue a second request if it accepted the location.
    redirect_handler = next(h for h in client.opener.handlers if hasattr(h, "redirect_request"))
    assert (
        redirect_handler.redirect_request(seen[0], None, 302, "", {}, "https://example.com") is None
    )


def test_budget_counts_weights_and_defers_until_window_expires(monkeypatch):
    tick = 100.0
    monkeypatch.setattr("desitraderpro.binance_client.time.monotonic", lambda: tick)
    budget = RequestBudget(100)
    budget.reserve(75)
    with pytest.raises(ExchangeError) as limited:
        budget.reserve(30)
    assert limited.value.retry_after == 60
    tick += 61
    budget.reserve(30)


def test_existing_usdm_account_binds_balance_v3_identity_on_sync(tmp_path):
    exchange = Exchange()
    db = Database(tmp_path / "app.sqlite3")
    try:
        manager = BinanceAccounts(db, exchange)
        account = manager.add(AccountInput(**{**INPUT, "product": "USDM"}))
        aid = account["id"]
        # A connected workspace from before the fix can have no stored account alias.
        with db.connection() as conn:
            conn.execute(
                "UPDATE binance_accounts SET identity_hash=NULL, identity_mask=NULL WHERE id=?",
                (aid,),
            )
        exchange.config_alias = None
        manager.sync(aid)
        verified = manager.details(aid)
        assert verified["status"] == "CONNECTED" and not verified["stale"]
        assert verified["identity_mask"] == "••••1234"
        assert exchange.usdm_identity("LIVE", Credentials(KEY, SECRET)) == "fresh1234"

        exchange.balance_aliases = ["different", "different"]
        manager.sync(aid)
        rejected = manager.details(aid)
        assert rejected["status"] == "CREDENTIALS_REQUIRED"
        assert rejected["identity_mask"] == verified["identity_mask"]
        assert rejected["synced_at"] == verified["synced_at"]
    finally:
        db.close()


@pytest.mark.parametrize("aliases", [[], [None], ["alias", None], ["alias", "different"]])
def test_usdm_rejects_missing_or_inconsistent_balance_aliases(aliases):
    exchange = Exchange()
    exchange.config_alias = None
    exchange.balance_aliases = aliases
    with pytest.raises(ExchangeError, match="consistent USD-M Futures account identity"):
        exchange.usdm_identity("LIVE", Credentials(KEY, SECRET))


def test_malformed_payload_cannot_replace_a_snapshot(tmp_path):
    exchange = Exchange()
    db = Database(tmp_path / "app.sqlite3")
    try:
        manager = BinanceAccounts(db, exchange)
        account = manager.add(AccountInput(**INPUT))
        previous_sync = account["synced_at"]
        exchange.omit_balances = True
        manager.sync(account["id"])
        after = manager.details(account["id"])
        assert after["status"] == "SYNC_ERROR" and after["stale"]
        assert after["synced_at"] == previous_sync and after["balances"] == account["balances"]
        assert manager.list()["summary"]["totals"] == []
    finally:
        db.close()


def test_api_encryption_and_account_actions(tmp_path, monkeypatch):
    exchange = Exchange()
    monkeypatch.setattr("desitraderpro.binance_accounts.BinanceClient", lambda: exchange)
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        assert client.get(API).status_code == 401
        assert client.post(
            "/api/v1/auth/setup", json={"password": "local operator fixture password"}
        ).is_success
        for product in ("SPOT", "USDM", "COINM"):
            demo = client.post(API, json={**INPUT, "product": product})
            assert demo.status_code == 422 and "production Binance" in demo.json()["detail"]
        assert not exchange.calls
        production = {**INPUT, "environment": "LIVE"}
        invalid = client.post(API, json={**production, "api_secret": "bad$@secret-test-value"})
        assert invalid.status_code == 422 and "bad$@secret-test-value" not in invalid.text
        exchange.error = "access"
        rejected = client.post(API, json=production)
        assert rejected.status_code == 422 and not client.get(API).json()["accounts"]
        connected = client.post(API, json=production)
        assert connected.status_code == 201, connected.text
        account = connected.json()
        aid = account["id"]
        path = API + "/" + aid
        assert account["mode"] == "READ_ONLY" and not account["stale"]
        assert account["identity_mask"] == "••••8219"
        assert account["position_count"] is None and account["order_count"] == 1
        assert client.post(API, json=production).status_code == 409
        assert client.get(path).json()["orders"][0]["status"] == "PARTIALLY_FILLED"
        for private in (KEY, SECRET):
            assert private not in connected.text and private not in client.get(API).text

        db = Database(tmp_path / "desitraderpro.sqlite3")
        try:
            with db.read_connection() as conn:
                ciphertext = conn.execute("SELECT ciphertext FROM binance_credentials").fetchone()[
                    0
                ]
                assert all(value.encode() not in ciphertext for value in (KEY, SECRET))
                assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
            assert (
                client.patch(path, json={"name": "New display name"}).json()["name"]
                == "New display name"
            )
            assert client.post(path + "/disconnect").json()["status"] == "DISCONNECTED"
            assert client.post(path + "/refresh").status_code == 409
            rotation = {"api_key": NEW_KEY, "api_secret": NEW_SECRET}
            exchange.identity += 1
            assert client.put(path + "/credentials", json=rotation).status_code == 422
            exchange.identity -= 1
            assert client.put(path + "/credentials", json=rotation).status_code == 200
            assert client.get(path).json()["balances"] is None
            assert client.post(path + "/connect").json()["status"] == "SYNC_PENDING"
            manager = BinanceAccounts(db, exchange)
            manager.sync(aid)
            assert exchange.calls[-1][-1] == NEW_KEY
            assert client.get(path).json()["status"] == "CONNECTED"
            assert client.delete(path).status_code == 204
            assert client.get(path).status_code == 404
            with db.read_connection() as conn:
                assert conn.execute("SELECT COUNT(*) FROM binance_credentials").fetchone()[0] == 0
                assert (
                    conn.execute("SELECT COUNT(*) FROM binance_account_snapshots").fetchone()[0]
                    == 0
                )
                actions = conn.execute(
                    "SELECT action,payload FROM audit_logs WHERE object_id=?", (aid,)
                ).fetchall()
                assert "BINANCE_CREDENTIALS_ROTATED" in [row["action"] for row in actions]
                assert all(
                    secret not in str(tuple(row))
                    for secret in (KEY, SECRET, NEW_KEY, NEW_SECRET)
                    for row in actions
                )
        finally:
            db.close()


def test_system_health_reports_binance_snapshots_for_operator_only(tmp_path, monkeypatch):
    route = "/api/v1/system/health/binance"
    monkeypatch.setattr("desitraderpro.binance_accounts.BinanceClient", Exchange)
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        assert client.get(route).status_code == 401
        client.cookies.set("dtp_session", client.app.state.sessions.create("companion"))
        assert client.get(route).status_code == 403
        client.cookies.set("dtp_session", client.app.state.sessions.create("operator"))
        assert client.get(route).json()["accounts"] == []
        connected = client.post(
            API, json={**INPUT, "product": "USDM", "environment": "LIVE"}
        )
        assert connected.status_code == 201
        health = client.get(route).json()
        assert health["sync_worker_running"] is False
        assert health["futures_worker_running"] is False
        account = health["accounts"][0]
        assert not account["stale"] and account["synced_at"] and account["next_sync_at"]
        assert account["permissions"]["key_trade"] and not account["auto_bot_on"]
        assert "execution worker is stopped" in account["entry_blocker"]
        assert {"key_mask", "identity_hash", "balances", "ciphertext"}.isdisjoint(account)


def test_companion_cannot_read_or_modify_binance_accounts(tmp_path):
    db = Database(tmp_path / "desitraderpro.sqlite3")
    db.set_setting("companion_hash", password_hash("companion fixture password"))
    db.close()
    with TestClient(
        create_app(tmp_path, scope="companion", start_workers=False), base_url="https://testserver"
    ) as client:
        assert client.post(
            "/api/v1/auth/login", json={"password": "companion fixture password"}
        ).is_success
        assert client.get(API).status_code == 403
        assert client.post(API, json=INPUT).status_code == 403


def test_migration_preserves_mt5_and_is_idempotent(tmp_path):
    path = tmp_path / "app.sqlite3"
    original = Database(path)
    original.set_setting("data_auto_connect_accounts", ["mt5-existing"])
    with original.connection() as conn:
        for table in (
            "binance_spot_orders",
            "binance_account_snapshots",
            "binance_credentials",
            "binance_accounts",
        ):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("DELETE FROM schema_migrations WHERE version>=5")
        conn.execute("INSERT INTO brokers VALUES('broker', 'MT5 broker')")
    original.close()
    for _ in range(2):
        current = Database(path)
        try:
            assert current.setting("data_auto_connect_accounts") == ["mt5-existing"]
            with current.read_connection() as conn:
                assert conn.execute("SELECT name FROM brokers").fetchone()[0] == "MT5 broker"
                assert conn.execute("SELECT COUNT(*) FROM binance_credentials").fetchone()[0] == 0
                assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        finally:
            current.close()


def test_delayed_result_cannot_overwrite_disconnected_account(tmp_path):
    db = Database(tmp_path / "app.sqlite3")
    exchange = Exchange()
    manager = BinanceAccounts(db, exchange)
    try:
        aid = manager.add(AccountInput(**INPUT))["id"]
        exchange.started, exchange.release = threading.Event(), threading.Event()
        worker = threading.Thread(target=manager.sync, args=(aid,))
        worker.start()
        assert exchange.started.wait(3)
        manager.set_connected(aid, False)
        exchange.release.set()
        worker.join(3)
        assert not worker.is_alive()
        account = manager.details(aid)
        assert account["status"] == "DISCONNECTED" and account["stale"]
    finally:
        db.close()


def test_background_recovers_pending_and_keeps_retry_after(tmp_path):
    db = Database(tmp_path / "app.sqlite3")
    exchange = Exchange()
    manager = BinanceAccounts(db, exchange)
    try:
        aid = manager.add(AccountInput(**INPUT))["id"]
        exchange.error = "limited"
        exchange.retry_after = 180
        manager.start()
        deadline = time.monotonic() + 4
        while manager.details(aid)["status"] == "SYNC_PENDING" and time.monotonic() < deadline:
            time.sleep(0.025)
        assert manager.details(aid)["status"] == "SYNC_ERROR"
        with db.read_connection() as conn:
            assert (
                conn.execute("SELECT next_sync FROM binance_accounts").fetchone()[0]
                > time.time() + 175
            )
    finally:
        manager.close()
        db.close()


class SpotExchange(Exchange):
    def __init__(self):
        super().__init__()
        self.submissions = 0
        self.orders = {}
        self.lost_ack = False
        self.state = "NEW"

    def _http(self, origin, path, weight, query="", key=None, *, method="GET"):
        from urllib.parse import parse_qs

        if path == "/api/v3/exchangeInfo":
            assert origin == ORIGINS["LIVE", "SPOT"] and key is None
            return {
                "symbols": [
                    {
                        "symbol": "BTCUSDT",
                        "status": "TRADING",
                        "orderTypes": ["LIMIT"],
                        "isSpotTradingAllowed": True,
                        "baseAsset": "BTC",
                        "quoteAsset": "USDT",
                        "filters": [
                            {
                                "filterType": "PRICE_FILTER",
                                "minPrice": "0.01",
                                "maxPrice": "1000000.00",
                                "tickSize": "0.01",
                            },
                            {
                                "filterType": "LOT_SIZE",
                                "minQty": "0.00001",
                                "maxQty": "100",
                                "stepSize": "0.00001",
                            },
                            {
                                "filterType": "NOTIONAL",
                                "minNotional": "5.00",
                                "maxNotional": "1000000",
                            },
                        ],
                    }
                ]
            }
        if path not in ("/api/v3/order", "/api/v3/myTrades"):
            return super()._http(origin, path, weight, query, key, method=method)
        assert origin == ORIGINS["LIVE", "SPOT"] and key == KEY
        plaintext, digest = query.rsplit("&signature=", 1)
        assert hmac.compare_digest(
            digest, hmac.new(SECRET.encode(), plaintext.encode(), hashlib.sha256).hexdigest()
        )
        params = {field: values[0] for field, values in parse_qs(plaintext).items()}
        if path == "/api/v3/myTrades":
            return [
                {
                    "orderId": int(params["orderId"]),
                    "id": 861,
                    "price": "75000.00",
                    "qty": "0.0001",
                    "commission": "0.00000001",
                    "commissionAsset": "BTC",
                }
            ]
        if method == "POST":
            self.submissions += 1
            client_id = params["newClientOrderId"]
            assert params["type"] == "LIMIT" and params["timeInForce"] == "GTC"
            payload = {
                "symbol": params["symbol"],
                "orderId": 4000 + self.submissions,
                "clientOrderId": client_id,
                "side": params["side"],
                "type": "LIMIT",
                "status": "NEW",
                "origQty": params["quantity"],
                "price": params["price"],
                "executedQty": "0.00000",
                "cummulativeQuoteQty": "0.00000",
            }
            self.orders[client_id] = payload
            if self.lost_ack:
                raise ExchangeError("network")
            return payload
        client_id = params.get("origClientOrderId")
        if client_id is None:
            client_id = next(
                (
                    cid
                    for cid, record in self.orders.items()
                    if str(record["orderId"]) == params["orderId"]
                ),
                None,
            )
        if client_id not in self.orders:
            raise ExchangeError("not_found")
        payload = self.orders[client_id]
        if method == "DELETE":
            self.state = "CANCELED"
            return {
                **payload,
                "origClientOrderId": client_id,
                "clientOrderId": "cancelled",
                "status": "CANCELED",
                "executedQty": "0.0001",
                "cummulativeQuoteQty": "7.5",
            }
        if self.state == "PARTIALLY_FILLED":
            return {
                **payload,
                "status": self.state,
                "executedQty": "0.0001",
                "cummulativeQuoteQty": "7.5",
            }
        return payload


def test_production_spot_order_and_ambiguity_recovery(tmp_path, monkeypatch):
    from uuid import uuid4

    exchange = SpotExchange()
    monkeypatch.setattr("desitraderpro.binance_accounts.BinanceClient", lambda: exchange)
    activate = {
        "symbol": "BTCUSDT",
        "max_order_value": "20",
        "max_open_orders": 2,
        "confirmed": True,
    }
    request = {
        "symbol": "BTCUSDT",
        "side": "BUY",
        "quantity": "0.0002",
        "price": "75000.00",
        "confirmed": True,
        "request_id": str(uuid4()),
    }
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        assert client.post(
            "/api/v1/auth/setup", json={"password": "local operator fixture password"}
        ).is_success
        connected = client.post(API, json={**INPUT, "environment": "LIVE"})
        assert connected.status_code == 201, connected.text
        account = API + "/" + connected.json()["id"]
        spot = account + "/spot"
        assert client.post(spot + "/orders", json=request).status_code == 409
        assert (
            client.post(spot + "/activate", json={**activate, "confirmed": False}).status_code
            == 422
        )
        exchange.trade_allowed = False
        assert client.post(spot + "/activate", json=activate).status_code == 409
        exchange.trade_allowed = True
        assert (
            client.post(spot + "/activate", json=activate).json()["activation"]["quote_asset"]
            == "USDT"
        )
        assert (
            client.post(spot + "/orders", json={**request, "price": "75000.001"}).status_code == 422
        )
        assert (
            client.post(spot + "/orders", json={**request, "quantity": "0.0003"}).status_code == 422
        )
        assert exchange.submissions == 0
        exchange.lost_ack = True
        first = client.post(spot + "/orders", json=request)
        assert first.status_code == 200, first.text
        assert first.json()["state"] == "UNKNOWN"
        assert client.post(spot + "/orders", json=request).json()["state"] == "UNKNOWN"
        assert (
            client.post(spot + "/orders", json={**request, "request_id": str(uuid4())}).status_code
            == 409
        )
        assert client.delete(account).status_code == 409
        assert exchange.submissions == 1
        record = spot + "/orders/" + first.json()["client_id"]

    # Restart drops live activation. The persisted unknown order can still be queried.
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        assert client.post(
            "/api/v1/auth/login", json={"password": "local operator fixture password"}
        ).is_success
        assert client.get(spot).json()["activation"] is None
        assert client.post(spot + "/orders", json=request).json()["state"] == "UNKNOWN"
        exchange.state = "PARTIALLY_FILLED"
        result = client.post(record + "/reconcile").json()
        assert result["state"] == "PARTIALLY_FILLED" and result["filled_qty"] == "0.0001"
        assert result["exchange_order_id"] == "4001" and result["average_fill_price"] == "75000"
        assert result["fills"][0]["commission_asset"] == "BTC"
        assert client.post(record + "/cancel", json={"confirmed": False}).status_code == 422
        cancelled = client.post(record + "/cancel", json={"confirmed": True})
        assert cancelled.status_code == 200, cancelled.text
        assert (
            cancelled.json()["state"] == "CANCELED" and cancelled.json()["filled_qty"] == "0.0001"
        )
        assert exchange.submissions == 1


def test_production_order_paths_reject_demo_and_futures(tmp_path, monkeypatch):
    exchange = Exchange()
    monkeypatch.setattr("desitraderpro.binance_accounts.BinanceClient", lambda: exchange)
    activate = {
        "symbol": "BTCUSDT",
        "max_order_value": "20",
        "max_open_orders": 2,
        "confirmed": True,
    }
    with TestClient(create_app(tmp_path, start_workers=False)) as client:
        assert client.post(
            "/api/v1/auth/setup", json={"password": "local operator fixture password"}
        ).is_success
        db = Database(tmp_path / "desitraderpro.sqlite3")
        try:
            demo = BinanceAccounts(db).add(AccountInput(**INPUT))
        finally:
            db.close()
        futures = client.post(API, json={**INPUT, "environment": "LIVE", "product": "USDM"})
        assert futures.status_code == 201, futures.text
        for account in (demo, futures.json()):
            path = API + "/" + account["id"] + "/spot"
            assert client.post(path + "/activate", json=activate).status_code == 409
