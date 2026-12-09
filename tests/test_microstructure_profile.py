import pytest

from desitraderpro.microstructure.config import AnalyticsConfig
from desitraderpro.microstructure.profile import Profile, ProfileEngine, price_level, value_area


def test_price_bins_do_not_round_across_tick_boundary():
    assert price_level(1.2345, .0001) == 12345
    assert price_level(100.19, .01, 10) == 1001


def test_value_area_contiguous_and_deterministic_ties():
    assert value_area({100: 1, 101: 2, 102: 10, 103: 2, 104: 1}) == {
        'poc': 102, 'vah': 103, 'val': 101, 'total': 16, 'included_fraction': .875}
    assert value_area({100: 5, 101: 5})['poc'] == 100


def test_tpo_counts_each_price_once_per_bracket():
    p = Profile(AnalyticsConfig(ticks_per_level=1), 1, 0)
    for stamp in (0, 1000, 5000, 1800000):
        p.add(100, 2, stamp)
    s = p.snapshot()
    assert s['levels'] == [{'price': 100, 'volume': 8, 'tpo': 2}]
    assert s['initial_balance']['high'] == 100
    assert s['poor_high'] and s['poor_low']
    assert not s['excess_high']


def test_price_level_capacity_is_explicit_and_bounded():
    p = Profile(AnalyticsConfig(max_levels=64, ticks_per_level=1), 1)
    for i in range(100):
        p.add(100 + i, 1, i * 1000)
    assert len(p.volume) == 64
    assert p.snapshot()['rejected_levels'] == 36


def test_fixed_range_uses_only_requested_retained_observations():
    engine = ProfileEngine(AnalyticsConfig(ticks_per_level=1), 1)
    result = engine.fixed_range([(100, 1, 1000), (101, 4, 2000), (102, 2, 3000)], 1500, 2500)
    assert result['volume']['poc'] == 101
    assert result['volume']['total'] == 4
    with pytest.raises(ValueError):
        engine.fixed_range([], 1, 0)
