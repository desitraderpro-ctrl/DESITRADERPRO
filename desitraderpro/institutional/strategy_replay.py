"""Offline chronological OHLC replay and out-of-sample score calibration.

This module never submits browser, broker or execution events. Candle-range
outcomes cannot prove fill order; an ambiguous stop/target candle is charged as
a stop. Measured live slippage and account drawdown remain unavailable.
"""
import hashlib
import json
from statistics import mean
from typing import Any

from .strategy_features import finite_bars
from .strategy_visual import NineStrategyEngine
from .visual_models import VisualConfig


def isotonic(samples):
    groups = []
    for score, outcome in sorted(samples):
        groups.append([score, score, float(outcome), 1])
        while len(groups) >= 2 and groups[-2][2]/groups[-2][3] > groups[-1][2]/groups[-1][3]:
            b, a = groups.pop(), groups.pop()
            groups.append([a[0], b[1], a[2]+b[2], a[3]+b[3]])
    return [{'min_score': a, 'max_score': b, 'probability': total/count, 'samples': count}
            for a, b, total, count in groups]


def probability(model, score):
    return min(model, key=lambda group: min(abs(score-group['min_score']), abs(score-group['max_score'])))['probability']


def calibrate(records, minimum_train=200, minimum_test=100):
    cutoff = int(len(records)*.65)
    train, test = records[:cutoff], records[cutoff:]
    if test:
        # Embargo labels whose observation horizon overlaps the test interval.
        train = [row for row in train if row['outcome_timestamp_ms'] < test[0]['timestamp_ms']]
    if len(train) < minimum_train or len(test) < minimum_test:
        return {'status': 'INSUFFICIENT_OUT_OF_SAMPLE_DATA', 'training_samples': len(train),
                'test_samples': len(test), 'confidence_is_profit_probability': False}
    model = isotonic([(row['score'], row['directional_outcome']) for row in train])
    baseline = mean(row['directional_outcome'] for row in train)
    error = mean((probability(model, row['score'])-row['directional_outcome'])**2 for row in test)
    base_error = mean((baseline-row['directional_outcome'])**2 for row in test)
    adequate = error <= base_error
    return {'status': 'OOS_VALIDATED' if adequate else 'OOS_CALIBRATION_FAILED', 'training_samples': len(train),
            'test_samples': len(test), 'brier_score': error, 'baseline_brier_score': base_error,
            'model': model if adequate else [], 'target': 'COST_ADJUSTED_DIRECTION_AT_FIXED_HORIZON',
            'confidence_is_profit_probability': False, 'chronological_split': True, 'horizon_embargo': True}


def replay(bars, *, instrument='XAUUSD', timeframe='M1', provenance=None, spread=.2,
           slippage=.02, commission_per_unit=0., horizon=5, step=5):
    if instrument != 'XAUUSD' or timeframe != 'M1' or not provenance:
        raise ValueError('Identified XAUUSD M1 historical provenance is required')
    if len(bars) < 60 or not finite_bars(bars) or any(b['time'] <= a['time'] or (b['time']-a['time']) % 60 for a, b in zip(bars, bars[1:])):
        raise ValueError('Ordered finite UTC M1 history is required')
    if not 1 <= horizon <= 60 or not 1 <= step <= 60 or min(spread, slippage, commission_per_unit) < 0:
        raise ValueError('Invalid replay costs or horizon')
    engine, records = NineStrategyEngine(), []
    by_agent: dict[str, list[dict[str, Any]]] = {}
    missed, benchmark = 0, 0
    for index in range(50, len(bars)-horizon, step):
        history = [dict(b, closed=True) for b in bars[max(0, index-1439):index+1]]
        now = (history[-1]['time']+60)*1000
        digest = hashlib.sha256(str(now).encode()).hexdigest()
        quote = {'bid': history[-1]['close']-spread/2, 'ask': history[-1]['close']+spread/2,
                 'symbol_spec': {'point': .01, 'trade_tick_size': .01, 'trade_stops_level': 0}}
        ctx = {'master_contract': True, 'now': now, 'config': VisualConfig.model_validate({}), 'instrument': 'XAUUSD',
            'observations': {'heatcharting': {'id': 'OFFLINE_REPLAY', 'observed_price': None}},
            'chart_image': {'captured_at_ms': now, 'content_hash': digest, 'timeframe': 'M1', 'candles': [],
                            'provenance': 'OFFLINE_OHLC_REPLAY_NOT_A_LIVE_SCREENSHOT'},
            'strategy_image_fresh': True, 'broker_bars': {'bars': history, 'quote': quote},
            'broker_validation': {'status': 'MATCH'}}
        rows = engine.analyze(ctx)
        active = [row for row in rows if row['approved'] and row['details'].get('entry') is not None]
        future = bars[index+1:index+1+horizon]
        atr = mean(b['high']-b['low'] for b in history[-14:])
        movement = future[-1]['close']-history[-1]['close']
        if abs(movement) > atr+spread:
            benchmark += 1
            expected = 'BUY' if movement > 0 else 'SELL'
            missed += not any(row['bias'] == expected for row in active)
        examples = []
        for row in active:
            d, sign = row['details'], 1 if row['bias'] == 'BUY' else -1
            entry = d['entry']+sign*slippage
            exit_price = future[-1]['close']
            outcome = 'HORIZON_EXIT'
            for bar in future:
                stop = bar['low'] <= d['stop'] if sign == 1 else bar['high'] >= d['stop']
                target = bar['high'] >= d['tp1'] if sign == 1 else bar['low'] <= d['tp1']
                if stop or target:
                    outcome = 'AMBIGUOUS_STOP_ASSUMED' if stop and target else 'STOP' if stop else 'TARGET'
                    exit_price = d['stop'] if stop else d['tp1']
                    break
            pnl = (exit_price-entry)*sign-slippage-commission_per_unit*2
            example = {'agent': row['key'], 'timestamp_ms': now, 'outcome_timestamp_ms': (future[-1]['time']+60)*1000,
                'score': d['confidence'], 'direction': row['bias'], 'outcome': outcome, 'net_price_units': pnl,
                'directional_outcome': int(movement*sign > spread+slippage*2+commission_per_unit*2)}
            by_agent.setdefault(row['key'], []).append(example)
            examples.append(example)
        # One independent calibration observation per chart/time, never nine correlated votes.
        if examples:
            chosen = next((r for r in examples if r['agent'] == 'strategy_ai_adaptive'), max(examples, key=lambda r: r['score']))
            records.append(chosen)
    summaries = {}
    for agent, rows in by_agent.items():
        equity = peak = drawdown = 0.
        for row in rows:
            equity += row['net_price_units']
            peak = max(peak, equity)
            drawdown = max(drawdown, peak-equity)
        summaries[agent] = {'samples': len(rows), 'winning': sum(r['net_price_units'] > 0 for r in rows),
            'losing': sum(r['net_price_units'] <= 0 for r in rows), 'false_signal_count': sum(not r['directional_outcome'] for r in rows),
            'spread_adjusted_expectancy_price_units': mean(r['net_price_units'] for r in rows),
            'maximum_drawdown_price_units': drawdown, 'ambiguous_outcomes': sum(r['outcome'] == 'AMBIGUOUS_STOP_ASSUMED' for r in rows)}
    return {'kind': 'OFFLINE_CHRONOLOGICAL_XAUUSD_REPLAY', 'instrument': instrument, 'timeframe': timeframe,
        'provenance': provenance, 'dataset_sha256': hashlib.sha256(json.dumps(bars, sort_keys=True).encode()).hexdigest(),
        'bar_count': len(bars), 'cost_assumptions': {'spread': spread, 'slippage_each_side': slippage, 'commission_per_unit_each_side': commission_per_unit},
        'strategy_results': summaries, 'directional_opportunity_benchmark': benchmark, 'missed_opportunities': missed,
        'calibration': calibrate(records), 'calibration_records': records,
        'strategy_calibration': {key: calibrate(rows) for key, rows in by_agent.items()},
        'live_visual_recognition_verified': False, 'demo_execution_verified': False,
        'performance_status': 'REPLAY_SIMULATION_NOT_PROFITABILITY_CERTIFICATION'}
