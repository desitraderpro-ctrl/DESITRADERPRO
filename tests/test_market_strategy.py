from decimal import Decimal

import pytest

from desitraderpro.market import TickPipeline, vwap
from desitraderpro.models import Bar, ReplayRequest, Tick
from desitraderpro.strategy import aggregate_bars, evaluate, features, replay


def tick(**changes):
    data = dict(
        account_id="a",
        session_id="s",
        symbol="GOLD.a",
        bid="100",
        ask="100.10",
        time_msc=1_700_000_000_000,
        sequence=1,
        source="MT5_MQL5_ON_TICK",
    )
    data.update(changes)
    return Tick(**data)


def test_identity_staleness_and_ordering():
    p = TickPipeline()
    now = tick().time_msc
    assert p.ingest(tick(), "a", "s", ["GOLD.a"], now)
    assert not p.ingest(tick(), "a", "s", ["GOLD.a"], now)
    assert not p.ingest(tick(sequence=2, time_msc=now - 1), "a", "s", ["GOLD.a"], now)
    assert not p.ingest(tick(account_id="wrong"), "a", "s", ["GOLD.a"], now)
    assert not p.ingest(tick(sequence=3), "a", "s", ["GOLD.a"], now + 6000)
    assert not p.ingest(tick(ask="99"), "a", "s", ["GOLD.a"], now)
    assert p.counters["accepted"] == 1


def test_bounded_retention_explicit_counter_and_source_separation():
    p = TickPipeline(capacity=2)
    now = tick().time_msc
    for n in range(1, 4):
        p.ingest(tick(sequence=n), "a", "s", ["GOLD.a"], now)
    assert len(p.buffer) == 2 and p.counters["evicted"] == 1
    p.aggregate(tick(), "M1")
    p.aggregate(tick(account_id="b", bid="200", ask="201"), "M1")
    assert p.bars[("a", "GOLD.a", "M1")]["close"] == Decimal("100")
    assert p.bars[("b", "GOLD.a", "M1")]["close"] == Decimal("200")


def sample_bars(n=100):
    return [
        Bar(
            time=1700000100 + i * 300, open="100", high="102", low="98", close="101", tick_volume=12
        )
        for i in range(n)
    ]


def test_incomplete_htf_bar_excluded():
    bars = sample_bars()
    cutoff = bars[-1].time
    assert all(b.time + 3600 <= cutoff for b in aggregate_bars(bars, 3600, cutoff))


def test_swing_confirmation_uses_closed_future_offset_only():
    bars = sample_bars()
    f = features(bars)
    assert all(s["confirmed_at"] <= bars[-1].time for s in f["swing_highs"])
    assert f["status"] == "DERIVED"


def test_vwap_source_is_honest():
    values = [b.model_dump() for b in sample_bars(3)]
    assert vwap(values)["method"] == "tick_volume_weighted_proxy_v1"
    assert vwap(values, real_volume=True)["status"] == "UNAVAILABLE"


def test_replay_is_deterministic_and_no_trades_for_flat_market():
    request = ReplayRequest(
        symbol="FIXTURE",
        bars=sample_bars(),
        spread="0.1",
        commission="0.1",
        slippage="0.1",
        label="Synthetic test fixture",
    )
    result = replay(request)
    assert result == replay(request)
    assert result["trade_count"] == 0
    assert result["status"] == "RESEARCH_ONLY"
    assert result["profit_factor"] is None


def test_positive_primary_setup_and_invalidation():
    bars = sample_bars(21)
    t = bars[-1].time
    bars += [
        Bar(time=t + 300, open=99, high=100, low=97, close=99),
        Bar(time=t + 600, open=99, high=107, low=99, close=106),
        Bar(time=t + 900, open=104, high=107, low=103, close=105),
        Bar(time=t + 1200, open=104, high=104, low=101, close=102),
    ]
    context = [
        Bar(time=1700000000 + i * 3600, open=100 + i, high=102 + i, low=99 + i, close=101 + i)
        for i in range(10)
    ]
    signal = evaluate(bars, context)
    assert signal and signal["side"] == "BUY"
    assert signal["entry_low"] == "100" and signal["entry_high"] == "103"
    assert signal["created_at"] == bars[-1].time + 300
    bars[-1] = Bar(time=bars[-1].time, open=104, high=104, low=98, close=99)
    assert evaluate(bars, context) is None


def test_replay_rejects_reordered_or_duplicate_time():
    bars = sample_bars()
    bars[1] = bars[0]
    with pytest.raises(ValueError):
        replay(
            ReplayRequest(
                symbol="FIXTURE", bars=bars, spread=0, commission=0, slippage=0, label="Fixture"
            )
        )
