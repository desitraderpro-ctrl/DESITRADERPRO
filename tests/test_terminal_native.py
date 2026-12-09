"""Controlled analytic fixtures stay in isolated tests and never reach the live host."""

import ast
import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from desitraderpro.app import create_app
from desitraderpro.terminal_native import (
    TerminalEngine,
    TerminalObservation,
    TerminalSettings,
    fingerprint,
)

NOW = 1795156830000
NOW = NOW // 60000 * 60000 + 30000


@pytest.mark.parametrize("symbol", ["BTCUSD", "XAUUSD"])
def test_terminal_profile_levels_are_retained_with_bins_and_expire(symbol):
    sample = observed(symbol=symbol)
    profile = {"poc": 3020, "vah": 3028, "val": 3010, "hvn": 3020, "lvn": 3011,
               "updated_at_ms": NOW, "bins": [{"price": 3020, "volume": 1000}],
               "classification": "terminal_candle_distribution_estimate"}
    sample = sample.model_copy(update={"profile": profile})
    result = TerminalEngine(symbol).evaluate(sample, TerminalSettings(), NOW)
    assert result["features"]["volume_profile"]["available"]
    assert result["features"]["profile_levels"] == {k: profile[k] for k in ("poc", "vah", "val", "hvn", "lvn")}
    assert result["features"]["volume_profile"]["bins"] == profile["bins"]
    expired = sample.model_copy(update={"profile": {**profile, "updated_at_ms": NOW - 90001}})
    result = TerminalEngine(symbol).evaluate(expired, TerminalSettings(), NOW)
    assert not result["features"]["volume_profile"]["available"]
    assert all(v is None for v in result["features"]["profile_levels"].values())
    assert "Terminal volume profile is unavailable" in result["quality"]["availability_warnings"]


def observed(direction=1, symbol="XAUUSD", revision=1, now=NOW):
    minute = now // 60000 * 60000
    candles = []
    for i in range(25):
        price = 3000 + direction * i
        candles.append(
            {
                "t": minute - (24 - i) * 60000,
                "o": price,
                "h": price + 2,
                "l": price - 2,
                "c": price + direction,
                "v": 100,
                "q": 300000,
                "d": direction * 180000,
            }
        )
    px = candles[-1]["c"]
    trades = [
        (now - i * 1000, direction * (1000 if i < 10 else 500), px - direction * i * 0.02)
        for i in reversed(range(30))
    ]
    return TerminalObservation(
        symbol=symbol,
        coin="xyz:GOLD" if symbol == "XAUUSD" else "BTC",
        observed_coin="xyz:GOLD" if symbol == "XAUUSD" else "BTC",
        timeframe="1m",
        session_id="ISOLATED_CONTROLLED_TEST",
        revision=revision,
        event_count=revision,
        captured_at_ms=now,
        market_source="binance_futures",
        source_symbol="XAUUSDT" if symbol == "XAUUSD" else "BTCUSDT",
        connected=True,
        access={"footprint": True, "heat": True},
        last_price=px,
        trade_updated_ms=now,
        book_updated_ms=now,
        candle_updated_ms=now,
        candles=candles,
        trades=trades,
        bids=[{"price": px - 0.1, "quantity": 100 if direction > 0 else 1}],
        asks=[{"price": px + 0.1, "quantity": 1 if direction > 0 else 100}],
        book_ready=True,
        footprint_step=0.1,
        cvd={"delta": direction * 20000, "complete": False},
    )


@pytest.mark.parametrize(("direction", "expected"), [(1, "BUY"), (-1, "SELL")])
def test_weighted_direction_confirmation_and_dedup(direction, expected):
    engine = TerminalEngine("XAUUSD")
    cfg = TerminalSettings(warmupSeconds=0, confirmationMs=250, signalThreshold=20)
    first = observed(direction)
    assert engine.evaluate(first, cfg, NOW)["action"] == "WAIT"
    second = observed(direction, revision=2, now=NOW + 300)
    result = engine.evaluate(second, cfg, NOW + 300)
    assert result["action"] == expected, result["reasons"]
    assert result["provenance"]["input_sha256"] == fingerprint(second)
    assert result["provenance"]["mt5_inputs_used"] is False
    assert result["stop_loss_reference"] and len(result["take_profit_references"]) == 2
    assert direction * (result["entry_reference"] - result["stop_loss_reference"]) > 0
    third = engine.evaluate(observed(direction, revision=3, now=NOW + 400), cfg, NOW + 400)
    assert third["signal_id"] == result["signal_id"]


@pytest.mark.parametrize(
    "changes",
    [
        {"trades": []},
        {"connected": False},
        {"candles": []},
        {"trade_updated_ms": NOW - 30000},
        {"timeframe": "5m"},
        {"access": {}},
        {"observed_coin": "BTC"},
    ],
)
def test_missing_stale_locked_or_other_market_produces_wait(changes):
    data = observed().model_dump()
    data.update(changes)
    result = TerminalEngine("XAUUSD").evaluate(
        TerminalObservation(**data), TerminalSettings(warmupSeconds=0, confirmationMs=0), NOW
    )
    assert result["action"] == "WAIT"
    assert not result["ready"]


def test_locked_footprint_and_open_feed_warmup_have_distinct_reasons():
    config = TerminalSettings()
    sample = observed().model_copy(update={"trades": [], "access": {"heat": True}})
    locked = TerminalEngine("XAUUSD").evaluate(sample, config, NOW)
    assert not locked["ready"] and locked["action"] == "WAIT"
    assert "Footprint is locked in News Hunter FX. Sign in and check account access." in locked["reasons"]
    assert "Terminal executions are still warming up" not in locked["reasons"]
    assert "Terminal live window is incomplete" not in locked["reasons"]

    open_feed = sample.model_copy(update={"access": {"footprint": True, "heat": True}})
    warming = TerminalEngine("XAUUSD").evaluate(open_feed, config, NOW)
    assert not warming["ready"] and warming["action"] == "WAIT"
    assert "Terminal executions are still warming up" in warming["reasons"]
    assert "Terminal live window is incomplete" in warming["reasons"]


def test_btc_cannot_be_used_as_gold_and_unknown_credentials_rejected():
    data = observed().model_dump()
    for changes in (
        {"source_symbol": "BTCUSDT"},
        {"coin": "BTC"},
        {"password": "TEST_REJECTED"},
        {"last_price": float("nan")},
    ):
        with pytest.raises(ValidationError):
            TerminalObservation(**(data | changes))
    with pytest.raises(ValueError):
        TerminalEngine("XAUUSD").evaluate(observed(symbol="BTCUSD"), TerminalSettings(), NOW)


def test_changing_mt5_data_cannot_change_terminal_score(tmp_path):
    # The Terminal module has no reference to the independent MT5 quote cache.
    data = observed()
    cfg = TerminalSettings(warmupSeconds=0, confirmationMs=0)
    before = TerminalEngine("XAUUSD").evaluate(data, cfg, NOW)
    mt5_cache = tmp_path / "mt5-quote.json"
    mt5_cache.write_text(json.dumps({"bid": 1, "ask": 9999999}))
    after = TerminalEngine("XAUUSD").evaluate(data, cfg, NOW)
    assert before["score"] == after["score"]
    assert before["factors"] == after["factors"]
    assert before["stop_loss_reference"] == after["stop_loss_reference"]
    source = Path(__file__).parents[1] / "desitraderpro/terminal_native.py"
    tree = ast.parse(source.read_text())
    imports = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not any("mt5" in (name or "") or "marketdata" in (name or "") for name in imports)


def test_repeated_revisions_and_invalid_weights_rejected():
    engine = TerminalEngine("XAUUSD")
    cfg = TerminalSettings()
    engine.evaluate(observed(), cfg, NOW)
    with pytest.raises(ValueError):
        engine.evaluate(observed(), cfg, NOW)
    with pytest.raises(ValidationError):
        TerminalSettings(weights={"mt5": 1})


def test_stack_threshold_changes_scoring_and_m1_gaps_wait():
    sample = observed()
    common = {"warmupSeconds": 0, "confirmationMs": 0}
    low = TerminalEngine("XAUUSD").evaluate(
        sample, TerminalSettings(**common, stackedLevels=2), NOW
    )
    high = TerminalEngine("XAUUSD").evaluate(
        sample, TerminalSettings(**common, stackedLevels=10), NOW
    )
    assert low["score"] > high["score"]
    data = sample.model_dump()
    for i, c in enumerate(data["candles"]):
        c["t"] -= (len(data["candles"]) - 1 - i) * 240000
    result = TerminalEngine("XAUUSD").evaluate(
        TerminalObservation(**data), TerminalSettings(**common), NOW
    )
    assert (
        result["action"] == "WAIT"
        and "Terminal M1 candle sequence is incomplete" in result["reasons"]
    )


def test_native_ingestion_trace_persistence_and_mt5_isolation(tmp_path, monkeypatch):
    monkeypatch.setattr("desitraderpro.newshunter.time.time", lambda: NOW / 1000)
    app = create_app(tmp_path, start_workers=False)
    service = app.state.newshunter
    prefix = "/api/v1/institutional/newshunter"
    with TestClient(app) as client:
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        service.settings(TerminalSettings(warmupSeconds=0, confirmationMs=0, signalThreshold=20))
        service.start()
        sample = observed()
        assert service.offer_terminal(sample)
        deadline = time.monotonic() + 5
        while not service.snapshot()["history"] and time.monotonic() < deadline:
            time.sleep(0.02)
        original = client.get(prefix).json()["snapshot"]["symbols"]["XAUUSD"]
        assert original["action"] == "BUY"
        app.state.db.set_setting(
            "quote_cache", {"MT5:GOLD": {"bid": 1, "ask": 999999, "source": "MT5"}}
        )
        app.state.db.set_setting(
            "mt5_symbol_aliases", {"GOLD": {"available": True, "symbol": "TEST_MT5"}}
        )
        unchanged = client.get(prefix).json()["snapshot"]["symbols"]["XAUUSD"]
        assert (
            unchanged["score"] == original["score"]
            and unchanged["provenance"] == original["provenance"]
        )
        assert app.state.institutional.running
        assert app.state.institutional.offer_broker_quote(
            {
                "instrument": "XAUUSD",
                "account_id": "ISOLATED",
                "session_id": "ISOLATED_MT5",
                "symbol": "GOLD",
                "broker": "TEST_BROKER",
                "bid": 1.0,
                "ask": 2.0,
                "timestamp_ms": NOW,
                "sequence": 1,
                "symbol_spec": {"point": 0.01, "digits": 2},
            }
        )
        deadline = time.monotonic() + 3
        while (
            "ISOLATED" not in app.state.institutional.dual.visuals["XAUUSD"].broker_quotes
            and time.monotonic() < deadline
        ):
            time.sleep(0.02)
        assert (
            app.state.institutional.dual.visuals["XAUUSD"].broker_quotes["ISOLATED"]["bid"] == 1.0
        )
        assert (
            client.get(prefix).json()["snapshot"]["symbols"]["XAUUSD"]["score"] == original["score"]
        )
        trace = client.get(prefix + "/trace/" + original["signal_id"]).json()
        assert (
            fingerprint(TerminalObservation(**trace["terminal_input"]))
            == original["generation_input_sha256"]
        )
        assert trace["config"]["weights"] == service.config["weights"]
        assert trace["terminal_input"]["coin"] == "xyz:GOLD"
        assert client.get(prefix + "/observation/XAUUSD").json()[
            "terminal_input"
        ] == sample.model_dump(mode="json")
        assert (
            client.post(prefix + "/observation/XAUUSD", json=sample.model_dump()).status_code == 405
        )
        assert not service.offer_terminal(sample)
        assert len(service.snapshot()["history"]) == 1
        assert service.process is None
        asyncio.run(service.close())
