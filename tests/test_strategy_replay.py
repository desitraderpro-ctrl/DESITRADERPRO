import pytest

from desitraderpro.institutional.strategy_replay import calibrate, isotonic, probability, replay


def test_isotonic_pooling_is_monotonic_and_oos_uses_horizon_embargo():
    model = isotonic([(40, 1), (50, 0), (70, 1), (90, 1)])
    assert probability(model, 45) == .5
    assert all(b['probability'] >= a['probability'] for a, b in zip(model, model[1:]))
    records = [{'timestamp_ms': i*60000, 'outcome_timestamp_ms': (i+5)*60000,
                'score': 50 if i % 2 else 80, 'directional_outcome': int(i % 2 == 0)} for i in range(600)]
    result = calibrate(records)
    assert result['status'] == 'OOS_VALIDATED' and result['horizon_embargo']
    assert result['training_samples'] < 390 and result['test_samples'] == 210
    assert result['brier_score'] == 0
    assert calibrate(records[:20])['status'] == 'INSUFFICIENT_OUT_OF_SAMPLE_DATA'


def test_replay_records_costs_wins_losses_without_claiming_live_visual_evidence():
    bars = []
    for index in range(220):
        close = 2300+index*.03 if index < 140 else 2304.2-(index-140)*.08
        opening = close-.02 if index < 140 else close+.04
        bars.append({'time': 1794900000+index*60, 'open': opening, 'close': close,
                     'high': max(opening, close)+.05, 'low': min(opening, close)-.05, 'real_volume': 0})
    result = replay(bars, provenance='ISOLATED_DETERMINISTIC_TEST', spread=.02, slippage=.01)
    assert result['strategy_results']
    assert sum(row['winning'] for row in result['strategy_results'].values()) > 0
    assert sum(row['losing'] for row in result['strategy_results'].values()) > 0
    assert result['live_visual_recognition_verified'] is False
    assert result['demo_execution_verified'] is False
    assert result['calibration']['status'] == 'INSUFFICIENT_OUT_OF_SAMPLE_DATA'
    assert result['cost_assumptions']['spread'] == .02
    with pytest.raises(ValueError):
        replay(bars, instrument='BTCUSDT', provenance='test')
