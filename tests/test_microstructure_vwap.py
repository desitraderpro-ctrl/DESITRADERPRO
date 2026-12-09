from datetime import datetime, timezone

import pytest

from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.vwap import VWAPEngine, WeightedMoments, calendar_windows


def test_weighted_moments_match_independent_two_pass_reference():
    samples = [(100.2, 4), (101.8, 2), (99.4, 5), (104.1, 7)]
    mean = sum(p * w for p, w in samples) / sum(w for _, w in samples)
    variance = sum(w * (p - mean) ** 2 for p, w in samples) / sum(w for _, w in samples)
    engine = WeightedMoments()
    for i, (price, weight) in enumerate(samples):
        engine.add(price, weight, 1000 + i * 100)
    result = engine.snapshot()
    assert result['vwap'] == pytest.approx(mean)
    assert result['variance'] == pytest.approx(variance)
    assert result['bands']['-3'] == pytest.approx(mean - 3 * variance ** .5)
    assert result['bands']['3'] == pytest.approx(mean + 3 * variance ** .5)
    assert result['weight'] == 18


def test_variance_is_stable_at_large_absolute_price():
    engine = WeightedMoments()
    for i, price in enumerate([1e9 + .1, 1e9 + .2, 1e9 + .3]):
        engine.add(price, 1, i)
    assert engine.snapshot()['variance'] == pytest.approx(1 / 150, rel=1e-5)


def test_daily_reset_anchor_and_session_timezone():
    at = int(datetime(2026, 11, 14, 23, 59, tzinfo=timezone.utc).timestamp())
    engine = VWAPEngine(AnalyticsConfig(anchors=[at]))
    engine.add(100, 2, at * 1000)
    engine.add(110, 2, (at + 120) * 1000)
    assert engine.snapshot()['daily']['vwap'] == 110
    assert engine.snapshot()[f'anchor:{at}']['vwap'] == 105
    assert engine.snapshot()['weekly']['vwap'] == 105


def test_dst_session_resets_by_local_calendar_not_86400_seconds():
    config = AnalyticsConfig(timezone='America/New_York', session_start='17:00')
    before = datetime(2026, 3, 7, 23, tzinfo=timezone.utc).timestamp()
    after = datetime(2026, 3, 8, 23, tzinfo=timezone.utc).timestamp()
    first, second = (calendar_windows(t, config)['session'] for t in (before, after))
    assert second - first == 23 * 3600


@pytest.mark.parametrize('price,weight', [(0, 1), (1, 0), (float('nan'), 1), (1, float('inf'))])
def test_invalid_moments_rejected(price, weight):
    with pytest.raises(ValueError):
        WeightedMoments().add(price, weight, 1)


def test_cross_and_zero_variance():
    engine = WeightedMoments()
    engine.add(100, 1, 0)
    engine.add(99, 1, 60000)
    engine.add(102, 1, 120000)
    assert engine.snapshot()['cross'] == 'ABOVE'
    assert engine.snapshot()['slope_per_minute'] == pytest.approx(5 / 6)
