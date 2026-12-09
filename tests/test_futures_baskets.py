from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from desitraderpro.app import create_app
from desitraderpro.basket.futures_signals import FuturesSignals
from desitraderpro.db import Database
from desitraderpro.basket.futures import (
    FuturesRisk,
    PreflightError,
    daily_performance,
    find_signal,
    independent_signals,
    plan_orders,
)

NOW = 1_790_000_000_000


def feed(department, market="BTCUSDT", action="BUY", **changes):
    row = {
        "symbol": "BTCUSD" if market != "XAUUSDT" else "XAUUSD",
        "source_symbol": market,
        "provenance": {"source_symbol": market},
        "issued_at_ms": NOW - 100,
        "expires_at_ms": NOW + 10_000,
        "id": "id-" + department,
        "signal_id": "id-" + department,
        "timeframe": "M1",
        "quality": {"timeframe": "M1"},
        "status": "ACTIVE",
        "ready": True,
        "action": action,
        "confidence": 80,
        "entry": 100,
        "stop": 99 if action == "BUY" else 101,
        "targets": [102 if action == "BUY" else 98],
    }
    return department, {**row, **changes}


def test_sources_remain_independent_when_missing_or_opposing():
    for symbol in ("BTCUSDT", "XAUUSDT"):
        a = feed("A", symbol)
        b = feed("B", symbol, action="SELL", confidence=32.1)
        only_a = independent_signals([a], NOW)
        only_b = independent_signals([b], NOW)
        assert find_signal(only_a, symbol, "A", None)["side"] == "BUY"
        assert find_signal(only_b, symbol, "B", None)["side"] == "SELL"
        both = independent_signals([a, b], NOW)
        assert len(both) == 2
        assert find_signal(both, symbol, "A", None) == only_a[0]
        assert find_signal(both, symbol, "B", None) == only_b[0]
        assert only_a[0]["id"] != only_b[0]["id"]
        with pytest.raises(PreflightError, match="Choose a finalized"):
            find_signal(both, symbol, None, None)


@pytest.mark.parametrize(
    "row",
    [
        feed("B", "BTCUSD"),
        feed("B", expires_at_ms=NOW - 1),
        feed("B", provenance={"source_symbol": "BTCUSD"}),
        feed("B", targets=[]),
        feed("A", status="INVALIDATED"),
    ],
)
def test_bad_publication_does_not_block_other_department(row):
    signals = independent_signals([feed("A"), row], NOW)
    assert [signal["source_department"] for signal in signals] == ["A"]


@pytest.fixture
def finalizer(tmp_path):
    db = Database(tmp_path / "signals.sqlite3")
    try:
        yield FuturesSignals(db)
    finally:
        db.close()


@pytest.mark.parametrize("symbol", ["BTCUSDT", "XAUUSDT"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_finalizes_an_independent_directional_pair_once(finalizer, symbol, side):
    a = feed("A", symbol, side, confidence=-10)
    b = feed("B", symbol, side, confidence="ignored")
    only_b = independent_signals([b], NOW)
    assert finalizer.update(only_b, NOW) == []
    both = independent_signals([b, a], NOW)
    (final,) = finalizer.update(both, NOW)
    assert final["side"] == side and final["symbol"] == symbol
    assert final["source_a"] == "id-A" and final["source_b"] == "id-B"
    assert "confidence" not in final
    restart = FuturesSignals(finalizer.db)
    assert restart.update(both, NOW + 1) == [final]
    reused = independent_signals([a, feed("B", symbol, side, signal_id="different")], NOW)
    assert restart.update(reused, NOW + 1) == []
    panels = restart.panels([final], NOW)
    assert panels[symbol]["history"] == [{**final, "signal_state": "READY"}]
    assert all(not panel["history"] for key, panel in panels.items() if key != symbol)
    assert restart.update(both, final["expires_ms"]) == []


def test_gold_pair_survives_department_b_snapshot_refresh_without_extending_validity(finalizer):
    b = feed("B", "XAUUSDT", action="SELL")
    assert finalizer.update(independent_signals([b], NOW), NOW) == []

    a = feed("A", "XAUUSDT", action="SELL")
    refreshed_b = ("B", {**b[1], "expires_at_ms": NOW + 20_000})
    sources = independent_signals([a, refreshed_b], NOW + 500)
    (final,) = finalizer.update(sources, NOW + 500)
    assert final["side"] == "SELL"
    assert final["expires_ms"] == NOW + 10_000
    assert finalizer.update(sources, NOW + 1_000) == [final]

    changed_b = ("B", {**refreshed_b[1], "entry": "100.1"})
    assert finalizer.update(independent_signals([a, changed_b], NOW + 2_000), NOW + 2_000) == []
    assert finalizer.update(sources, NOW + 10_000) == []


@pytest.mark.parametrize(
    ("second", "elapsed", "accepted"),
    [
        (feed("B"), 60_000, True),
        (feed("B"), 60_001, False),
        (feed("B", action="SELL"), 1, False),
        (feed("B", market="XAUUSDT"), 1, False),
        (feed("A"), 1, False),
    ],
)
def test_sync_requires_exact_symbol_direction_distinct_department_and_window(
    finalizer, second, elapsed, accepted
):
    a = feed("A", issued_at_ms=NOW - 100 - elapsed)
    sources = independent_signals([second, a], NOW)
    finals = finalizer.update(sources, NOW)
    assert bool(finals) == accepted


RULES = {
    "filters": [
        {"filterType": "PRICE_FILTER", "tickSize": "0.01", "minPrice": "1", "maxPrice": "50000"},
        {"filterType": "LOT_SIZE", "minQty": "0.01", "maxQty": "100", "stepSize": "0.01"},
        {"filterType": "MIN_NOTIONAL", "notional": "5"},
    ]
}
BOOK = {"T": NOW, "bids": [["99.99", "10"]], "asks": [["100", "10"]]}
CONFIG = {"symbol": "BTCUSDT", "marginType": "ISOLATED", "leverage": 2, "maxNotionalValue": "10000"}


def plan(equity, *, risk=None, book=None, config=None, action="BUY"):
    signal = independent_signals([feed("A", action=action)], NOW)[0]
    return plan_orders(
        signal,
        RULES,
        BOOK if book is None else book,
        {"equity": equity, "wallet": equity, "available": equity},
        CONFIG if config is None else config,
        Decimal("0.0004"),
        Decimal("10000"),
        FuturesRisk.model_validate(risk or {"max_notional_usdt": "2000"}),
        NOW,
    )


@pytest.mark.parametrize("action", ["BUY", "SELL"])
def test_sizing_uses_each_accounts_equity_and_enforces_loss_budget(action):
    small, large = plan("600", action=action), plan("1200", action=action)
    assert small["entry_count"] == 3
    assert small["strategy"] == "LIMIT_IOC"
    assert Decimal(small["quantity_per_entry"]) < Decimal(large["quantity_per_entry"])
    assert Decimal(small["estimated_risk_usdt"]) <= Decimal("1.50")
    assert Decimal(large["estimated_risk_usdt"]) <= Decimal("3")


@pytest.mark.parametrize(
    ("override", "reason"),
    [
        ({"book": {**BOOK, "T": 1}}, "stale"),
        ({"book": {**BOOK, "asks": [["100", "0.01"]]}}, "depth"),
        ({"book": {**BOOK, "bids": [["95", "10"]]}}, "spread"),
        ({"config": {**CONFIG, "marginType": "CROSSED"}}, "isolated"),
        ({"config": {**CONFIG, "leverage": 4}}, "leverage"),
        ({"risk": {"entries_override": 5, "max_notional_usdt": "10"}}, "minimum entries"),
    ],
)
def test_invalid_market_or_margin_cannot_be_prepared(override, reason):
    with pytest.raises(PreflightError, match=reason):
        plan("1000", **override)


def test_daily_pnl_is_revision_freshness_and_currency_scoped():
    ledger = {
        "revision": 3,
        "complete": True,
        "since": NOW - 86_400_000,
        "until": NOW - 100,
        "rows": [
            {"timestamp": NOW - 1000, "asset": "USDT", "symbol": "BTCUSDT", "value": "1.25"},
            {"timestamp": NOW - 2000, "asset": "USDT", "symbol": "BTCUSDT", "value": "-0.11"},
            {"timestamp": NOW - 2000, "asset": "USDT", "symbol": "XAUUSDT", "value": "-2"},
            {"timestamp": NOW - 2000, "asset": "BNB", "symbol": "XAUUSDT", "value": "-0.02"},
        ],
    }
    summary = daily_performance(ledger, 3, NOW)
    assert summary["net_usdt"] == "-0.86"
    assert summary["symbol_net_usdt"] == {"BTCUSDT": "1.14", "XAUUSDT": "-2"}
    assert summary["has_other_assets"] is True
    assert daily_performance(ledger, 4, NOW) is None
    assert daily_performance(ledger, 3, NOW + 610_000) is None


def test_agent_can_shift_to_pending_limits_when_immediate_depth_is_thin():
    observation = independent_signals([feed("A")], NOW)[0]
    market_filter = {
        "filterType": "MARKET_LOT_SIZE",
        "minQty": "0.1",
        "maxQty": "1",
        "stepSize": "0.1",
    }
    rules = {"filters": [*RULES["filters"], market_filter]}
    book = {**BOOK, "asks": [["100", "0.5"]]}
    scope = {
        "market_enabled": True,
        "pending_limit_enabled": True,
        "entries": 3,
        "max_quantity": "1.2",
    }

    def allocate(adaptive, **settings):
        risk = FuturesRisk.model_validate(
            {"symbols": {"BTCUSDT": {**scope, **settings, "agent_enabled": adaptive}}}
        )
        return plan_orders(
            observation,
            rules,
            book,
            {"equity": "1000", "wallet": "1000", "available": "1000"},
            CONFIG,
            Decimal("0.0004"),
            Decimal("10000"),
            risk,
            NOW,
        )

    with pytest.raises(PreflightError, match="depth"):
        allocate(False)
    result = allocate(True)
    assert result["strategy"] == "MARKET_AND_LIMIT"
    assert [order["kind"] for order in result["entry_orders"]] == [
        "MARKET",
        "LIMIT_GTD",
        "LIMIT_GTD",
    ]
    assert result["orchestration"]["pending_limit_entries"] == 2
    assert all(Decimal(order["price"]) < 100 for order in result["entry_orders"][1:])
    assert sum(Decimal(order["quantity"]) for order in result["entry_orders"]) <= Decimal("1.2")
    pending_only = allocate(False, market_enabled=False)
    assert {order["kind"] for order in pending_only["entry_orders"]} == {"LIMIT_GTD"}
    with pytest.raises(PreflightError, match="Enable Market or Pending Limit"):
        allocate(True, market_enabled=False, pending_limit_enabled=False)


def test_market_uses_market_lot_filter_and_contract_specific_size():
    signal = independent_signals([feed("A")], NOW)[0]
    risk = FuturesRisk.model_validate(
        {
            "symbols": {
                "BTCUSDT": {
                    "entry_style": "MARKET",
                    "entries": 2,
                    "max_quantity": "1.2",
                }
            }
        }
    )
    market_filter = {
        "filterType": "MARKET_LOT_SIZE",
        "minQty": "0.1",
        "maxQty": "0.5",
        "stepSize": "0.1",
    }
    rules = {"filters": [*RULES["filters"], market_filter]}
    planned = plan_orders(
        signal,
        rules,
        BOOK,
        {"equity": "1000", "wallet": "1000", "available": "1000"},
        CONFIG,
        Decimal("0.0004"),
        Decimal("10000"),
        risk,
        NOW,
    )
    assert planned["strategy"] == "MARKET"
    assert planned["entry_count"] == 2
    assert planned["quantity_per_entry"] == "0.5"


def test_futures_api_separates_product_and_stores_account_configuration(tmp_path):
    app = create_app(tmp_path, start_workers=False)
    from desitraderpro.db import Database

    base = "/api/v1/basket-engine/futures"
    with TestClient(app) as client:
        assert client.get(base).status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        db = Database(tmp_path / "desitraderpro.sqlite3")
        try:
            with db.connection() as conn:
                for aid, product in (("usdm", "USDM"), ("spot", "SPOT")):
                    conn.execute(
                        """INSERT INTO binance_accounts
                           (id,name,environment,product,status,key_fingerprint,key_mask,created)
                           VALUES(?,?,'LIVE',?,'DISCONNECTED',?,'masked','1')""",
                        (aid, aid, product, aid),
                    )
            response = client.get(base)
            assert response.status_code == 200
            assert response.json()["entry_state"] == "PREFLIGHT_ONLY"
            assert [account["id"] for account in response.json()["accounts"]] == ["usdm"]
            assert client.put(base + "/accounts/spot", json={"selected": True}).status_code == 409
            assert (
                client.put(
                    base + "/accounts/usdm", json={"selected": True, "entries_override": 6}
                ).status_code
                == 422
            )
            saved = client.put(
                base + "/accounts/usdm", json={"selected": True, "entries_override": 3}
            )
            assert saved.status_code == 200
            assert saved.json()["revision"] == 1
            assert db.setting("binance_usdm_basket:usdm")["entries_override"] == 3
            status = client.post(base + "/accounts/usdm/preflight/BTCUSDT")
            assert status.status_code == 409
            assert client.post(base + "/accounts/usdm/preflight/XAUUSD").status_code == 422
        finally:
            db.close()


def test_authenticated_preflight_uses_get_only_and_persists_distinct_account_plans(
    tmp_path, monkeypatch
):
    import json
    import time

    from desitraderpro.basket import futures
    from desitraderpro.binance_accounts import BinanceCredentialVault, fingerprint
    from desitraderpro.binance_client import BinanceClient, Credentials
    from desitraderpro.db import Database, utc_now

    view = {
        "permissions": {
            "account_trade": True,
            "key_trade": True,
            "withdrawals_disabled": True,
            "ip_restricted": True,
        },
        "positions": [],
        "orders": [],
    }
    expected_accounts = {
        "fixture-key-a": ("binance-a", "600"),
        "fixture-key-b": ("binance-b", "1200"),
    }
    for fixture_name, replacement in (
        (
            "source_rows",
            lambda terminal, now: [feed("A"), feed("B", confidence=0)],
        ),
        ("ms", lambda: NOW),
    ):
        monkeypatch.setattr(futures, fixture_name, replacement)

    def snapshot(self, environment, product, credentials):
        assert (environment, product) == ("LIVE", "USDM")
        alias, equity = expected_accounts[credentials.key]
        return alias, {
            **view,
            "balances": [
                {
                    "asset": "USDT",
                    "equity": equity,
                    "wallet": equity,
                    "available": equity,
                    "unrealized": "0",
                }
            ],
        }

    def public(self, origin, path, weight, query="", key=None, *, method="GET"):
        assert origin == futures.ORIGIN and method == "GET" and key is None
        if path == "/fapi/v1/exchangeInfo":
            return {
                "symbols": [
                    {
                        **RULES,
                        "symbol": "BTCUSDT",
                        "marginAsset": "USDT",
                        "quoteAsset": "USDT",
                        "status": "TRADING",
                        "orderTypes": ["LIMIT"],
                        "timeInForce": ["IOC"],
                    }
                ]
            }
        assert path == "/fapi/v1/depth"
        return BOOK

    def signed(self, origin, product, path, weight, credentials, *, method="GET", **params):
        assert (origin, product, method) == (futures.ORIGIN, "USDM", "GET")
        assert params == {"symbol": "BTCUSDT"} and credentials.key in expected_accounts
        return {
            "/fapi/v1/symbolConfig": [CONFIG],
            "/fapi/v1/commissionRate": {"takerCommissionRate": "0.0004"},
            "/fapi/v1/leverageBracket": {
                "brackets": [{"initialLeverage": 2, "notionalCap": "10000"}]
            },
        }[path]

    monkeypatch.setattr(BinanceClient, "snapshot", snapshot)
    monkeypatch.setattr(BinanceClient, "_http", public)
    monkeypatch.setattr(BinanceClient, "_signed", signed)
    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        db = Database(tmp_path / "desitraderpro.sqlite3")
        try:
            created = utc_now()
            with db.connection() as conn:
                for key, (alias, _) in expected_accounts.items():
                    credentials = Credentials(key, "fixture-secret")
                    _, data = snapshot(None, "LIVE", "USDM", credentials)
                    conn.execute(
                        """INSERT INTO binance_accounts
                           (id,name,environment,product,status,key_fingerprint,key_mask,
                            created,next_sync,identity_hash)
                           VALUES(?,?,'LIVE','USDM','CONNECTED',?,'masked',?,?,?)""",
                        (alias, alias, key, created, time.time() + 60, fingerprint(alias)),
                    )
                    conn.execute(
                        "INSERT INTO binance_credentials VALUES(?,?)",
                        (alias, BinanceCredentialVault.encrypt(credentials)),
                    )
                    conn.execute(
                        "INSERT INTO binance_account_snapshots VALUES(?,?,?)",
                        (alias, json.dumps(data), created),
                    )

            plans = []
            for alias, _ in expected_accounts.values():
                base = "/api/v1/basket-engine/futures/accounts/" + alias
                assert (
                    client.put(
                        base,
                        json={
                            "selected": True,
                            "max_notional_usdt": "2000",
                            "trailing_enabled": True,
                            "trailing_callback_percent": "0.7",
                        },
                    ).status_code
                    == 200
                )
                preflight = base + "/preflight/BTCUSDT"
                response = client.post(preflight)
                assert response.status_code == 200, response.text
                plan = response.json()
                assert plan["state"] == "PREPARED" and plan["account_id"] == alias
                assert client.post(preflight).json()["id"] == plan["id"]
                assert plan["signal"]["source_department"] == "AB"
                assert plan["plan"]["trailing_enabled"] is True
                assert plan["plan"]["trailing_callback_percent"] == "0.7"
                for department in ("A", "B"):
                    assert client.post(preflight + "?department=" + department).status_code == 409
                plans.append(plan)
            assert plans[0]["signal"]["id"] == plans[1]["signal"]["id"]
            assert Decimal(plans[0]["plan"]["quantity_per_entry"]) < Decimal(
                plans[1]["plan"]["quantity_per_entry"]
            )
            with db.read_connection() as conn:
                assert (
                    conn.execute("SELECT count(*) FROM binance_usdm_basket_preflights").fetchone()[
                        0
                    ]
                    == 2
                )
                assert conn.execute("SELECT count(*) FROM binance_spot_orders").fetchone()[0] == 0
        finally:
            db.close()
