"""Controlled fixtures exercise the Terminal strategy path in isolation only."""

import asyncio
import threading
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from desitraderpro.app import create_app
from desitraderpro.newshunter import NewsHunterService
from desitraderpro.terminal_native import TerminalObservation, TerminalSettings, fingerprint
from desitraderpro.terminal_scalping import (
    PIPELINE,
    ScalpingSettings,
    TerminalScalpEngine,
    TerminalScalpingService,
)

NOW = 1795149430000
NOW = NOW // 60000 * 60000 + 30000


def observation(symbol="XAUUSD", direction=1, revision=1, now=NOW):
    base = 3500 if symbol == "XAUUSD" else 62000
    scale = 1 if symbol == "XAUUSD" else 30
    candles = []
    for i in range(80):
        close = base + direction * i * 0.2 * scale
        opened = close - direction * 0.35 * scale
        candles.append(
            {
                "t": now // 60000 * 60000 - (79 - i) * 60000,
                "o": opened,
                "c": close,
                "h": max(opened, close) + 0.15 * scale,
                "l": min(opened, close) - 0.15 * scale,
                "v": 20,
            }
        )
    return TerminalObservation(
        symbol=symbol,
        coin="BTC" if symbol == "BTCUSD" else "xyz:GOLD",
        observed_coin="BTC" if symbol == "BTCUSD" else "xyz:GOLD",
        timeframe="1m",
        session_id="ISOLATED_TERMINAL_SCALPING",
        revision=revision,
        event_count=revision,
        captured_at_ms=now,
        market_source="binance_futures",
        source_symbol="BTCUSDT" if symbol == "BTCUSD" else "XAUUSDT",
        connected=True,
        access={"chart": True, "footprint": True},
        last_price=candles[-1]["c"],
        trade_updated_ms=now,
        book_updated_ms=now,
        candle_updated_ms=now,
        candles=candles,
        trades=[(now - i * 1000, direction * 500, candles[-1]["c"]) for i in reversed(range(50))],
    )


def test_each_scalp_evaluation_hashes_input_once_with_matching_signal_traces(monkeypatch):
    from unittest.mock import Mock

    import desitraderpro.terminal_scalping as module

    counted = Mock(wraps=fingerprint)
    monkeypatch.setattr(module, "fingerprint", counted)
    engine, config = TerminalScalpEngine("XAUUSD"), ScalpingSettings()
    engine.evaluate(observation(), config, NOW)
    counted.reset_mock()
    obs = observation(revision=2, now=NOW + 300)
    latest, published, _ = engine.evaluate(obs, config, NOW + 300)
    assert published
    counted.assert_called_once_with(obs)
    expected = fingerprint(obs)
    assert latest["provenance"]["input_sha256"] == expected
    assert all(row["input_sha256"] == row["provenance"]["input_sha256"] == expected
               for row, _ in published)


def test_terminal_workers_reuse_audit_for_each_accepted_revision(tmp_path, monkeypatch):
    parent = NewsHunterService(tmp_path, tmp_path / "terminal")
    observations = [observation(revision=1), observation(revision=2, now=NOW + 300)]
    expected = [(obs.model_dump(), fingerprint(obs)) for obs in observations]
    dump = TerminalObservation.model_dump
    serialized = []

    def count_dump(self, *args, **kwargs):
        serialized.append(self.revision)
        return dump(self, *args, **kwargs)

    monkeypatch.setattr(TerminalObservation, "model_dump", count_dump)
    parent.start()
    try:
        for obs, (payload, digest) in zip(observations, expected):
            monkeypatch.setattr(time, "time", lambda stamp=obs.captured_at_ms: stamp / 1000)
            assert parent.offer_terminal(obs)
            deadline = time.monotonic() + 5
            native, scalping = {}, {}
            while time.monotonic() < deadline:
                native = parent.snapshot()["snapshot"]["symbols"]["XAUUSD"].get("provenance", {})
                scalping = parent.scalping.snapshot()["markets"]["XAUUSD"].get("provenance", {})
                if native.get("revision") == scalping.get("revision") == obs.revision:
                    break
                time.sleep(0.02)
            assert native.get("input_sha256") == scalping.get("input_sha256") == digest
            assert parent.inputs["XAUUSD"] == payload
        assert serialized == [1, 2]
    finally:
        asyncio.run(parent.close())


def test_publication_keeps_signal_reads_and_intake_available_during_journal_write(tmp_path, monkeypatch):
    write_started, release_write, published = threading.Event(), threading.Event(), threading.Event()
    service = TerminalScalpingService(tmp_path, published.set)
    obs = observation(now=int(time.time() * 1000))
    signal = {"id": "fixture", "status": "ACTIVE", "expires_at_ms": obs.captured_at_ms + 60000}
    latest = {"ready": True, "provenance": {"captured_at_ms": obs.captured_at_ms}}
    writes = []

    def persist(row, *_):
        writes.append(row["status"])
        if row["status"] == "ACTIVE":
            write_started.set()
            release_write.wait(5)

    monkeypatch.setattr(service.engines["XAUUSD"], "evaluate", lambda *_: (latest, [(signal, {})], []))
    monkeypatch.setattr(service, "_persist", persist)
    monkeypatch.setattr(service, "_monitor", lambda: None)
    try:
        service.start()
        assert service.offer_terminal(obs)
        assert write_started.wait(2)
        assert service.condition.acquire(timeout=1)
        try:
            assert not service.history and not published.is_set()
            assert service.offer_terminal(observation("BTCUSD", now=obs.captured_at_ms))
        finally:
            service.condition.release()
        release_write.set()
        assert published.wait(2)
        assert service.history[0]["status"] == "ACTIVE"
        service.settings(ScalpingSettings())
        assert service.history[0]["status"] == "INVALIDATED"
        assert writes == ["ACTIVE", "INVALIDATED"]
    finally:
        release_write.set()
        asyncio.run(service.close())


@pytest.mark.parametrize("symbol", ["XAUUSD", "BTCUSD"])
@pytest.mark.parametrize("direction", [1, -1])
def test_nine_actual_strategies_publish_separate_intrabar_scalps(symbol, direction):
    engine = TerminalScalpEngine(symbol)
    config = ScalpingSettings()
    latest, published, _ = engine.evaluate(observation(symbol, direction), config, NOW)
    assert len(latest["agents"]) == 9
    assert sum(len(a["details"]["specialists"]) for a in latest["agents"]) == 89
    assert not published
    latest, published, _ = engine.evaluate(
        observation(symbol, direction, 2, NOW + 300), config, NOW + 300
    )
    expected = "BUY" if direction == 1 else "SELL"
    assert published, [(a["key"], a["reasons"], a.get("details")) for a in latest["agents"]]
    ema = next(s for s, a in published if s["strategy_agent"] == "strategy_ema_momentum")
    assert ema["action"] == expected and ema["symbol"] == symbol and ema["pipeline"] == PIPELINE
    assert ema["entry"] == observation(symbol, direction).last_price
    assert direction * (ema["entry"] - ema["stop"]) > 0
    assert ema["expires_at_ms"] - ema["issued_at_ms"] == 60000
    assert ema["provenance"]["mt5_inputs_used"] is False
    assert ema["provenance"]["news_hunter_signals_used"] is False
    assert not ema["execution_eligible"]
    _, duplicate, _ = engine.evaluate(
        observation(symbol, direction, 3, NOW + 400), config, NOW + 400
    )
    assert not duplicate
    assert all(a.get("errors", 0) == 0 for a in latest["agents"])


@pytest.mark.parametrize(
    "changes",
    [
        {"connected": False},
        {"access": {}},
        {"trade_updated_ms": NOW - 10000},
        {"captured_at_ms": NOW - 10000},
        {"timeframe": "5m"},
        {"candles": []},
        {"observed_coin": "BTC"},
        {"last_price": None},
    ],
)
def test_missing_terminal_inputs_wait_in_all_nine_agents(changes):
    o = observation().model_copy(update=changes)
    latest, published, _ = TerminalScalpEngine("XAUUSD").evaluate(o, ScalpingSettings(), NOW)
    assert latest["action"] == "WAIT" and not latest["ready"] and not published
    assert all(a["action"] == "WAIT" for a in latest["agents"])


def test_symbols_gaps_and_source_changes_are_isolated():
    gold = TerminalScalpEngine("XAUUSD")
    btc = TerminalScalpEngine("BTCUSD")
    config = ScalpingSettings()
    with pytest.raises(ValueError):
        btc.evaluate(observation(), config, NOW)
    for revision, now in ((1, NOW), (2, NOW + 300)):
        gold.evaluate(observation(revision=revision, now=now), config, now)
    assert gold.active and not btc.active
    gap = observation(revision=3, now=NOW + 400)
    gap = gap.model_copy(update={"candles": gap.candles[:-2] + gap.candles[-1:]})
    latest, signals, updates = gold.evaluate(gap, config, NOW + 400)
    assert not signals and not latest["ready"] and updates
    assert all(s["status"] == "INVALIDATED" for s in updates)
    assert not gold.active
    switched = observation(revision=4, now=NOW + 500).model_copy(
        update={"session_id": "NEW_ISOLATED_SESSION"}
    )
    latest, signals, _ = gold.evaluate(switched, config, NOW + 500)
    assert not signals and "Terminal source changed" in latest["reasons"][0]


def test_scalp_reference_lifecycle_and_time_limit():
    engine = TerminalScalpEngine("XAUUSD")
    config = ScalpingSettings()
    engine.evaluate(observation(), config, NOW)
    _, published, _ = engine.evaluate(observation(revision=2, now=NOW + 300), config, NOW + 300)
    signal = next(s for s, a in published if s["strategy_agent"] == "strategy_ema_momentum")
    updates = engine._lifecycle(
        observation().model_copy(update={"last_price": signal["stop"] - 0.01}), NOW + 500, []
    )
    assert next(s for s in updates if s["id"] == signal["id"])["status"] == "STOP_REFERENCE_CROSSED"
    engine.evaluate(observation(now=NOW + 60000, revision=3), config, NOW + 60000)
    _, published, _ = engine.evaluate(observation(now=NOW + 60300, revision=4), config, NOW + 60300)
    assert published
    updates = engine._lifecycle(observation(now=NOW + 120301), NOW + 120301, [])
    assert updates and all(s["status"] == "EXPIRED" for s in updates)


def test_authenticated_routes_provenance_and_both_old_pipelines_remain(tmp_path, monkeypatch):
    monkeypatch.setattr("desitraderpro.terminal_scalping.time.time", lambda: NOW / 1000)
    app = create_app(tmp_path, start_workers=False)
    prefix = "/api/v1/signals/terminal-scalping"
    with TestClient(app) as client:
        assert client.get(prefix).status_code == 401
        client.cookies.set("dtp_session", app.state.sessions.create("operator"))
        parent = app.state.newshunter
        service = parent.scalping
        parent.start()
        original_parent_config = parent.config.copy()
        try:
            for revision, now in ((1, NOW), (2, NOW + 300)):
                monkeypatch.setattr(
                    "desitraderpro.terminal_scalping.time.time", lambda n=now: n / 1000
                )
                assert parent.offer_terminal(observation(revision=revision, now=now))
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    latest = client.get(prefix).json()
                    if (
                        latest["markets"]["XAUUSD"].get("provenance", {}).get("revision")
                        == revision
                    ):
                        break
                    time.sleep(0.02)
            assert latest["history"]
            signal = next(
                s for s in latest["history"] if s["strategy_agent"] == "strategy_ema_momentum"
            )
            trace = client.get(prefix + "/trace/" + signal["id"]).json()
            assert (
                fingerprint(TerminalObservation(**trace["terminal_input"]))
                == signal["input_sha256"]
            )
            assert trace["signal"]["pipeline"] == PIPELINE
            assert trace["terminal_input"]["coin"] == "xyz:GOLD"
            assert (
                client.get("/api/v1/institutional/newshunter/trace/" + signal["id"]).status_code
                == 404
            )
            assert client.post(prefix, json=observation().model_dump()).status_code == 405
            assert client.get(prefix + "/trace/../../settings").status_code in (400, 404)
            own_config = service.config.model_dump()
            parent.settings(TerminalSettings(signalThreshold=95))
            assert service.config.model_dump() == own_config
            assert app.state.institutional.running
            app.state.db.set_setting("quote_cache", {"MT5:GOLD": {"bid": 1, "ask": 999999}})
            assert (
                client.get(prefix).json()["history"][0]["input_sha256"]
                == latest["history"][0]["input_sha256"]
            )
            assert (
                client.post(
                    prefix + "/settings", json=ScalpingSettings(confidenceThreshold=60).model_dump()
                ).status_code
                == 200
            )
            assert parent.config["signalThreshold"] == 95
            assert original_parent_config != parent.config
            reloaded = TerminalScalpingService(service.data)
            assert len({s["id"] for s in reloaded.history}) == len(reloaded.history)
        finally:
            asyncio.run(parent.close())


def test_invalid_settings_rejected():
    for values in (
        {"targetRR": [2, 1, 0.8]},
        {"minStopAtr": 2, "maxStopAtr": 1},
        {"mode": "swing"},
        {"mt5": True},
    ):
        with pytest.raises(ValidationError):
            ScalpingSettings(**values)


def test_signal_invalidates_when_market_updates_stop(tmp_path, monkeypatch):
    service = TerminalScalpingService(tmp_path)
    engine = service.engines["XAUUSD"]
    engine.evaluate(observation(), service.config, NOW)
    latest, published, _ = engine.evaluate(
        observation(revision=2, now=NOW + 300), service.config, NOW + 300
    )
    service.latest["XAUUSD"] = latest
    for signal, agent in published:
        service._persist(signal, observation(revision=2, now=NOW + 300), service.config, agent)
        service.history.append(signal.copy())
    assert engine.active
    monkeypatch.setattr("desitraderpro.terminal_scalping.time.time", lambda: (NOW + 6000) / 1000)
    service._maintain()
    assert not engine.active
    assert all(s["status"] == "INVALIDATED" for s in service.history)
    assert service.snapshot()["markets"]["XAUUSD"]["action"] == "WAIT"
