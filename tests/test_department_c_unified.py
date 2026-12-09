import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

from desitraderpro.basket.live import (
    entry_legs,
    exact_inherited_levels,
    inherited_order_plan,
    validate_scalp_execution,
    validate_signal,
)
from desitraderpro.department_c.config import DepartmentCSettings
from desitraderpro.department_c.unified import UnifiedSignalStreams
from desitraderpro.execution_store import ExecutionBlocked

NOW = 1796380000000
SPEC = {"digits": 2, "point": .01, "trade_tick_size": .01}


def source(department, now=NOW, *, suffix="", action="BUY", entry=2500, stop=None, targets=None):
    return dict(department=department, instrument="XAUUSD", source_symbol="XAUUSDT", source_id=department + suffix,
                source_version=1, valid=True, action=action, timeframe="M1", issued_at_ms=now,
                expires_at_ms=now + 120000, confidence=1, original_entry=entry,
                original_stop=stop if stop is not None else (2490 if action == "BUY" else 2510),
                original_targets=targets if targets is not None else
                ([2511, 2515, 2520] if action == "BUY" else [2489, 2485, 2480]))


def update(engine, sources, now=NOW, *, settings=None, session="same-session",
           quote_overrides=None, spec=None, market_overrides=None):
    quote = dict(account_id="fixture", session_id=session, broker_symbol="GOLD",
                 bid=2499.99, ask=2500.01, quote_valid=True, timestamp_ms=now)
    engine.update(sources, {**quote, **(quote_overrides or {})}, settings or DepartmentCSettings(),
                  SPEC if spec is None else spec, now_ms=now,
                  synchronization={"available": False, "reason": "BINANCE_REFERENCE_AGE"},
                  market={"atr": 5, **(market_overrides or {})})
    return engine.snapshot()


@pytest.fixture
def engine(tmp_path):
    stream = UnifiedSignalStreams(tmp_path / "plans.sqlite3")
    yield stream
    stream.close()


@pytest.mark.parametrize(("action_a", "action_b", "expected"), [
    ("BUY", "BUY", "FINAL_BUY"),
    ("SELL", "SELL", "FINAL_SELL"),
    ("BUY", "SELL", "INVALID_DIRECTION_MISMATCH"),
    ("SELL", "BUY", "INVALID_DIRECTION_MISMATCH"),
    ("BUY", None, "WAITING_FOR_A_B"),
    ("SELL", None, "WAITING_FOR_A_B"),
    (None, "BUY", "WAITING_FOR_A_B"),
    (None, "SELL", "WAITING_FOR_A_B"),
    (None, None, "WAITING_FOR_A_B"),
])
def test_directional_consensus_truth_table(engine, action_a, action_b, expected):
    sources = [source(department, action=side)
               for department, side in (("A", action_a), ("B", action_b)) if side]
    engine.update(sources, {}, DepartmentCSettings(), now_ms=NOW)
    snapshot = engine.snapshot()
    assert snapshot["consensus"]["status"] == expected
    assert snapshot["consensus"]["department_a"] == action_a
    assert snapshot["consensus"]["department_b"] == action_b
    assert not snapshot["signals"]
    if expected.startswith("FINAL_"):
        final, = snapshot["confirmed_signals"]
        assert final["action"] == action_a
        assert final["confirmed_at_ms"] == NOW
        assert final["mt5_status"] == "NOT_VALIDATED"
        assert final["source_lineage"]["A"]["source_id"] == "A"
        assert final["source_lineage"]["B"]["source_id"] == "B"
    else:
        assert not snapshot["confirmed_signals"] and not snapshot["history"]
    if expected == "INVALID_DIRECTION_MISMATCH":
        assert {item["state"] for item in snapshot["synchronization_monitor"]["waiting"]} == {
            "OPPOSING_DIRECTIONS"
        }


@pytest.mark.parametrize(("side", "score"), [
    ("BUY", "e_score"),
    ("SELL", "confidence"),
    ("BUY", "evidence_score"),
    ("SELL", "quality_score"),
])
def test_scores_distant_entries_and_order_flow_cannot_veto_consensus(engine, side, score):
    first = {**source("A", action=side), score: 100}
    second = {**source("B", action=side, entry=2600), score: 0,
              "order_flow": {"trade_count": 0, "rolling_delta": -100}}
    data = update(engine, [first, second], market_overrides={"structure": -1, "momentum": -.5})
    confirmed, = data["confirmed_signals"]
    assert confirmed["consensus_status"] == "FINAL_" + side
    assert confirmed["score_gate_used"] is False
    assert "quality_score" not in confirmed
    assert data["signals"] == [confirmed]


@pytest.mark.parametrize("change", [
    {"symbol": "BTCUSD", "instrument": "BTCUSD", "source_symbol": "BTCUSDT"},
    {"source_symbol": "BTCUSDT"},
    {"source_symbol": "XAUUSD"},
    {"timeframe": "M5"},
    {"source_id": ""},
    {"issued_at_ms": str(NOW)},
    {"issued_at_ms": NOW + 1},
    {"action": "UNKNOWN"},
    {"valid": False},
])
def test_ineligible_publications_leave_consensus_waiting(engine, change):
    data = update(engine, [source("A"), {**source("B"), **change}])
    assert data["consensus"]["status"] == "WAITING_FOR_A_B"
    assert not data["confirmed_signals"] and not data["signals"]


@pytest.mark.parametrize("expired", ["A", "B", "AB"])
def test_expired_publications_cannot_create_a_new_consensus(engine, expired):
    sources = [source(department, NOW - (120000 if department in expired else 0))
               for department in ("A", "B")]
    data = update(engine, sources)
    assert data["consensus"]["status"] == "WAITING_FOR_A_B"
    assert not data["confirmed_signals"] and not data["history"]


@pytest.mark.parametrize("first", ["A", "B"])
def test_individual_expiry_replaces_arrival_window(engine, first):
    initial = source(first)
    assert not update(engine, [initial])["confirmed_signals"]
    second = "B" if first == "A" else "A"
    arrival = NOW + 61000
    final, = update(engine, [initial, source(second, arrival)], arrival)["confirmed_signals"]
    assert final["confirmed_at_ms"] == arrival
    assert final["source_lineage"][first]["arrival_at_ms"] == NOW
    assert final["source_lineage"][second]["arrival_at_ms"] == arrival
    assert final["source_time_difference_ms"] == 61000


def test_uses_latest_publication_even_if_an_older_direction_agrees(engine):
    early = source("A", suffix="-early")
    latest = source("A", NOW + 50, suffix="-latest", action="SELL")
    mismatch = update(engine, [early, latest, source("B")], NOW + 50)
    assert mismatch["consensus"]["status"] == "INVALID_DIRECTION_MISMATCH"
    assert not mismatch["confirmed_signals"]
    final, = update(engine, [early, source("B", NOW + 100, suffix="-sell", action="SELL"), latest],
                    NOW + 100)["confirmed_signals"]
    assert final["source_lineage"]["A"]["source_id"] == latest["source_id"]


def test_fresh_confirmation_can_use_an_unconsumed_active_same_direction_source(engine):
    older = source("A", NOW - 50, suffix="-older")
    latest = source("A", suffix="-latest")
    first, = update(engine, [older, latest, source("B")])["confirmed_signals"]
    assert first["source_lineage"]["A"]["source_id"] == latest["source_id"]

    new_b = source("B", NOW + 100, suffix="-new")
    second, = update(engine, [older, latest, new_b], NOW + 100)["signals"]
    assert second["source_lineage"]["A"]["source_id"] == older["source_id"]
    assert second["source_lineage"]["B"]["source_id"] == new_b["source_id"]
    assert second["id"] != first["id"]
    repeat = update(engine, [latest, older, new_b], NOW + 110)
    assert repeat["signals"] == [second]
    assert engine.connection.execute("SELECT COUNT(*) FROM pairs").fetchone()[0] == 2


def test_repoll_restart_and_new_matching_pairs_preserve_source_consumption(tmp_path):
    path = tmp_path / "pairs.sqlite3"
    stream = UnifiedSignalStreams(path)
    sources = [source("A"), source("B")]
    try:
        first, = update(stream, sources)["signals"]
        for seconds in (1, 2, 3):
            current, = update(stream, sources[::-1], NOW + seconds * 1000)["signals"]
            assert current == first
    finally:
        stream.close()

    stream = UnifiedSignalStreams(path)
    try:
        recovered, = update(stream, sources, NOW + 4000)["signals"]
        assert recovered == first
        b2 = source("B", NOW + 4100, suffix="2")
        assert not update(stream, [sources[0], b2], NOW + 4100)["confirmed_signals"]
        a2 = source("A", NOW + 4200, suffix="2")
        second, = update(stream, [a2, b2], NOW + 4200)["signals"]
        assert first["id"] != second["id"]
        seller = [source(dept, NOW + 4300, suffix="3", action="SELL") for dept in ("A", "B")]
        third, = update(stream, seller, NOW + 4300)["signals"]
        assert third["consensus_status"] == "FINAL_SELL"
        assert {second["id"], first["id"], third["id"]} == {
            row["id"] for row in stream.snapshot()["history"]
        }
        assert stream.connection.execute("SELECT count(*) FROM pairs").fetchone()[0] == 3
    finally:
        stream.close()


def test_changed_levels_preserve_the_original_publication(engine):
    initial, b = source("A"), source("B", NOW + 100)
    update(engine, [initial])
    final, = update(engine, [{**initial, "original_entry": 2501}, b], NOW + 100)["confirmed_signals"]
    assert final["source_lineage"]["A"]["original_entry"] == initial["original_entry"]


def test_changed_direction_under_the_same_publication_id_cannot_confirm(engine):
    initial = source("A")
    update(engine, [initial])
    changed = source("A", action="SELL")
    assert not update(engine, [changed, source("B", action="SELL")], NOW + 100)["confirmed_signals"]


@pytest.mark.parametrize("still_live", [True, False])
def test_pricing_rereads_live_sources_and_quote_after_recording_agreement(engine, monkeypatch, still_live):
    settings = DepartmentCSettings()
    sources = [source("A"), {**source("B"), "expires_at_ms": NOW + 500}]
    monkeypatch.setattr("desitraderpro.department_c.unified.time.time", lambda: NOW / 1000)
    engine.observe_publication(sources, settings)
    snapshots = iter(([], sources) if still_live else (sources, []))
    wakeups = []
    engine.on_basket_candidate = lambda: wakeups.append(True)

    def read_market():
        assert not engine.connection.in_transaction
        assert engine.connection.execute("SELECT state FROM pairs").fetchone()[0] == "NOT_VALIDATED"
        quote = dict(account_id="fixture", session_id="same-session", broker_symbol="GOLD",
                     bid=2499.99, ask=2500.01, quote_valid=True, timestamp_ms=NOW + 100)
        return quote, SPEC, {"atr": 5}, {}

    engine.update(lambda: next(snapshots), {}, settings, now_ms=NOW + 100, read_market=read_market)
    snapshot = engine.snapshot()
    if still_live:
        signal, = snapshot["signals"]
        assert signal["validation"] == "APPROVED"
        assert signal["expires_at_ms"] == NOW + 500
        assert signal["quote_timestamp_ms"] == NOW + 100
        assert wakeups == [True]
    else:
        assert not snapshot["signals"] and not wakeups
        history, = snapshot["history"]
        assert history["mt5_validation_reason"] == "SOURCE_INACTIVE_BEFORE_MT5_VALIDATION"


def test_consensus_commits_before_broker_pricing_and_only_once(engine, monkeypatch):
    sources = [source("A"), {**source("B", NOW + 100), "expires_at_ms": NOW + 240}]
    original = engine._price
    statements = []
    engine.connection.set_trace_callback(statements.append)

    def check_commit(row, *args):
        assert not engine.connection.in_transaction
        stored = engine.connection.execute("SELECT final FROM pairs WHERE id=?", (row["pair_id"],)).fetchone()
        assert json.loads(stored[0])["consensus_status"] == "FINAL_BUY"
        return original(row, *args)

    monkeypatch.setattr(engine, "_price", check_commit)
    update(engine, sources[:1])
    update(engine, sources[:1], NOW + 75)
    first, = update(engine, sources, NOW + 110, quote_overrides={"quote_valid": False})["confirmed_signals"]
    assert first["mt5_status"] == "NOT_VALIDATED"
    approved, = update(engine, sources[::-1], NOW + 130)["signals"]
    assert (approved["id"], approved["confirmed_at_ms"], approved["expires_at_ms"]) == (
        first["id"], NOW + 110, NOW + 240
    )
    assert statements.count("BEGIN IMMEDIATE") == 2
    assert not update(engine, sources, NOW + 240)["confirmed_signals"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_fresh_mt5_quote_prices_a_frozen_plan_and_leaves_source_levels_exact(engine, side):
    direction = 1 if side == "BUY" else -1
    a = source("A", action=side)
    b = source("B", NOW + 50, action=side, entry=2500 + direction * .655,
               stop=2500 - direction * 3.003, targets=[2500 + direction * gap for gap in (8.126, 15.745, 18)])
    now = NOW + 50
    stale = update(engine, [a, b], now, quote_overrides={"timestamp_ms": now - 4000})
    earlier, = stale["confirmed_signals"]
    assert earlier["reasons"] == ["FEED_STALE"]
    assert "references" not in earlier and "mt5_price_preview" not in earlier and not stale["signals"]
    with pytest.raises(ExecutionBlocked, match="DEPARTMENT_C_SIGNAL_INVALID"):
        validate_signal(earlier, now)
    broker_quote = {"bid": 2511.98, "ask": 2512.02}
    fresh, = update(engine, [a, b], now + 20, quote_overrides=broker_quote)["signals"]
    assert (fresh["id"], fresh["confirmed_at_ms"]) == (earlier["id"], now)
    assert fresh["risk_geometry_source"] == "B"
    refs = fresh["references"]
    assert refs["entry"] == broker_quote["ask" if side == "BUY" else "bid"]
    assert refs["source"] == "MT5_BROKER_CONSENSUS"
    assert direction * (refs["entry"] - refs["stop"]) > 0
    assert len(refs["targets"]) == 3
    assert all(direction * (right-left) > 0 for left, right in zip([refs["entry"], *refs["targets"]], refs["targets"]))
    assert all(Decimal(str(p)) % Decimal(".01") == 0 for p in [refs["entry"], refs["stop"], *refs["targets"]])
    assert direction * (refs["entry"] - refs["limit_entry"]) > 0
    assert all(fresh["source_lineage"]["B"][key] == b[key]
               for key in ("original_entry", "original_stop", "original_targets"))
    routed = validate_signal(fresh, now + 20)
    assert routed["limit_anchor"] == refs["limit_entry"] and routed["target"] == refs["targets"][0]
    assert routed["mapped_account_id"] is None
    validate_scalp_execution(routed, SimpleNamespace(**broker_quote), refs["entry"])
    second_broker = SimpleNamespace(digits=2, trade_tick_size=.05)
    assert exact_inherited_levels(inherited_order_plan(routed, second_broker), second_broker)
    moved_quote = {key: value + .02 for key, value in broker_quote.items()}
    moved, = update(engine, [a, b], now + 50, quote_overrides=moved_quote)["signals"]
    assert moved["references"] == refs and moved["validated_at_ms"] == fresh["validated_at_ms"]
    with pytest.raises(ExecutionBlocked, match="DEPARTMENT_C_PRICE_DEVIATION"):
        validate_scalp_execution(routed, SimpleNamespace(bid=2515, ask=2515.02), 2515.02)


@pytest.mark.parametrize(("kwargs", "status", "reason", "has_preview"), [
    (dict(spec={}), "NOT_VALIDATED", "BROKER_SPECIFICATION_PENDING", False),
    (dict(market_overrides={"atr": None}), "NOT_VALIDATED", "WAITING_FOR_MT5_M1_RISK_REFERENCE", True),
    (dict(market_overrides={"atr": .5}), "EXECUTION_REJECTED", "STOP_DISTANCE_EXCEEDS_VOLATILITY", True),
    (dict(quote_overrides={"unexpected_jump": True}), "EXECUTION_REJECTED", "ABNORMAL_MT5_PRICE_JUMP", False),
    (dict(quote_overrides={"bid": 2498.9, "ask": 2501.1}), "EXECUTION_REJECTED", "INSUFFICIENT_NET_RISK_REWARD", True),
    (dict(spec={"digits": 0, "trade_tick_size": .01}), "EXECUTION_REJECTED", "BROKER_TICK_ALIGNMENT_INVALID", False),
])
def test_broker_pricing_failures_leave_direction_visible(engine, kwargs, status, reason, has_preview):
    data = update(engine, [source("A"), source("B")], **kwargs)
    assert not data["signals"]
    confirmation, = data["confirmed_signals"]
    assert confirmation["consensus_status"] == "FINAL_BUY"
    assert confirmation["mt5_status"] == status and confirmation["reasons"] == [reason]
    assert ("mt5_price_preview" in confirmation) is has_preview
    assert "references" not in confirmation
    pair, = data["synchronization_monitor"]["pairs"]
    assert pair["state"] == reason and pair["confirmed"] and pair["assessment"] is not None


def test_unusable_source_prices_only_affect_broker_pricing(engine):
    a, b = source("A", targets=[]), source("B", targets=["malformed", None])
    first, = update(engine, [a, b])["confirmed_signals"]
    assert first["consensus_status"] == "FINAL_BUY"
    assert first["mt5_status"] == "NOT_VALIDATED"
    assert "references" not in first
    assert "mt5_price_preview" not in first


def test_first_broker_preview_is_immutable_and_separate_from_the_approved_prices(engine):
    rows = [source("A", action="SELL"), source("B", action="SELL")]
    first, = update(engine, rows, market_overrides={"atr": None})["confirmed_signals"]
    preview = first["mt5_price_preview"]
    assert preview["entry"] == 2499.99 and preview["quote_timestamp_ms"] == NOW
    assert preview["source"] == "MT5_BROKER_CONSENSUS" and preview["broker_symbol"] == "GOLD"
    assert preview["stop"] > preview["entry"] > preview["targets"][0]
    assert len(preview["targets"]) == 3
    with pytest.raises(ExecutionBlocked, match="DEPARTMENT_C_SIGNAL_INVALID"):
        validate_signal(first, NOW)

    stale, = update(engine, rows, NOW + 4000, quote_overrides={"timestamp_ms": NOW})["confirmed_signals"]
    assert stale["mt5_price_preview"] == preview and "references" not in stale
    approved, = update(engine, rows, NOW + 4500, quote_overrides={"bid": 2510, "ask": 2510.02})["signals"]
    assert approved["mt5_price_preview"] == preview
    assert approved["references"]["entry"] == 2510
    assert validate_signal(approved, NOW + 4500)["anchor"] == 2510


def test_mt5_quote_after_pair_expiry_cannot_backfill_order_levels(engine):
    rows = [source("A"), source("B")]
    settings = DepartmentCSettings(final_signal_lifetime_seconds=1)
    first, = update(engine, rows, settings=settings, quote_overrides={"quote_valid": False})["confirmed_signals"]
    expired = update(engine, rows, NOW + 1001, settings=settings)
    history, = expired["history"]
    assert not expired["confirmed_signals"] and not expired["signals"]
    assert history["id"] == first["id"]
    assert "mt5_price_preview" not in history and "references" not in history


def test_existing_waiting_pair_persists_first_preview_without_a_status_change(engine):
    rows = [source("A"), source("B")]
    snapshot = update(engine, rows, market_overrides={"atr": None})
    assert snapshot["confirmed_signals"][0]["reasons"] == ["WAITING_FOR_MT5_M1_RISK_REFERENCE"]
    with engine.connection as db:
        db.execute("UPDATE pairs SET final=json_remove(final, '$.mt5_price_preview')")
    update(engine, rows, NOW + 1000, market_overrides={"atr": None})
    with engine.connection as db:
        stamp, = db.execute("SELECT json_extract(final, '$.mt5_price_preview.quote_timestamp_ms') FROM pairs").fetchone()
    assert stamp == NOW + 1000


def test_other_complete_template_can_supply_missing_broker_geometry(engine):
    a = source("A", targets=[2511, 2515])
    b = source("B", NOW + 1, targets=[2511])
    final, = update(engine, [a, b], NOW + 1)["signals"]
    assert final["risk_geometry_source"] == "A"
    assert len(final["references"]["targets"]) == 2


def test_frozen_prices_never_follow_a_new_broker_session(engine):
    rows = [source("A"), source("B")]
    first, = update(engine, rows)["signals"]
    moved = update(engine, rows, NOW + 1, session="different-session")
    assert not moved["signals"]
    final, = moved["confirmed_signals"]
    assert final["id"] == first["id"] and final["references"] == first["references"]
    assert final["reasons"] == ["BROKER_SESSION_CHANGED"]


def test_source_previews_recover_then_expire(engine):
    rows = [source("A"), source("B")]
    stale = update(engine, rows, quote_overrides={"timestamp_ms": NOW - 4000})
    assert all(stale[key][0]["mt5_preview_status"] == "WAITING_FOR_FRESH_MT5_QUOTE"
               for key in ("department_a", "department_b"))
    fresh = update(engine, rows, NOW + 100)
    assert all(fresh[key][0]["mt5_preview"]["entry"] == 2500.01
               for key in ("department_a", "department_b"))
    expired = update(engine, rows, NOW + 120000)
    for key in ("department_a", "department_b"):
        assert expired[key][0]["mt5_preview"] is None
        assert expired[key][0]["mt5_preview_status"] == "SIGNAL_EXPIRED"


def test_rejected_pair_remains_in_history_after_expiry_and_restart(tmp_path):
    path = tmp_path / "pairs.sqlite3"
    stream = UnifiedSignalStreams(path)
    stop = 2490.001
    a, b = source("A", stop=stop), source("B")
    try:
        data = update(stream, [a, b], market_overrides={"atr": .1})
        final, = data["confirmed_signals"]
        assert final["mt5_status"] == "EXECUTION_REJECTED"
        assert data["department_a"][0]["original_stop"] == stop
    finally:
        stream.close()
    stream = UnifiedSignalStreams(path)
    try:
        data = update(stream, [], NOW + 121000)
        assert not data["signals"] and not data["recent_validated"] and not data["confirmed_signals"]
        history, = data["history"]
        assert history["id"] == final["id"] and history["status"] == "SIGNAL_EXPIRED"
        assert history["mt5_price_preview"] == final["mt5_price_preview"]
        assert data["department_a"][0]["original_stop"] == stop
        assert data["department_b"][0]["mt5_preview"] is None
        assert data["synchronization_monitor"]["pairs"][0]["expired"]
    finally:
        stream.close()


@pytest.mark.parametrize("expired", ["A", "B", "AB"])
def test_expired_sources_cannot_approve_or_extend_a_published_final(engine, expired):
    sources = [source(label) for label in ("A", "B")]
    final, = update(engine, sources)["signals"]
    shortened = [{**row, "expires_at_ms": NOW + 100} if row["department"] in expired else row for row in sources]
    assert update(engine, shortened, NOW + 20)["signals"][0]["expires_at_ms"] == NOW + 100
    assert not update(engine, shortened, NOW + 100)["signals"]
    after = update(engine, sources, NOW + 101)
    assert not after["signals"] and not after["confirmed_signals"]
    with pytest.raises(ExecutionBlocked, match="DEPARTMENT_C_SIGNAL_INVALID"):
        validate_signal(final, final["expires_at_ms"])


def test_original_tick_grid_error_behavior():
    signal = dict(anchor=2500.25, stop=2490, target=2510)
    assert exact_inherited_levels(signal, SimpleNamespace(digits=2, trade_tick_size=.05)) == (2490, 2510)
    with pytest.raises(ExecutionBlocked, match="INHERITED_LEVEL_OFF_BROKER_GRID"):
        exact_inherited_levels(signal, SimpleNamespace(digits=2, trade_tick_size=.1))


@pytest.mark.parametrize(("market", "limit", "expected"), [
    (True, True, ["MARKET", "LIMIT", "MARKET"]),
    (True, False, ["MARKET"] * 3),
    (False, True, ["LIMIT"] * 3),
    (False, False, []),
])
def test_market_and_limit_share_original_entry_count(market, limit, expected):
    assert entry_legs({"market_enabled": market, "limit_enabled": limit}, 3) == expected

