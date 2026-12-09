"""Expanded master contract tests. All data is isolated deterministic replay."""
import hashlib
from datetime import datetime, timezone

import pytest

from desitraderpro.institutional.dual_pipelines import DualPipelineManager
from desitraderpro.institutional.strategy_features import LAYERS, SPECIALISTS, timeframe_layers
from desitraderpro.institutional.strategy_levels import references
from desitraderpro.institutional.strategy_visual import NineStrategyEngine
from desitraderpro.institutional.visual_engine import VisualSignalEngine
from desitraderpro.institutional.visual_models import VisualConfig

NOW = int(datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc).timestamp()*1000)


def numerical(count=1440, sell=False):
    bars = []
    for i in range(count):
        close = 2200+i*.07
        b = {'time': NOW//1000-(count-i)*60, 'open': close-.05, 'close': close,
             'high': close+.05, 'low': close-.1, 'real_volume': 10, 'closed': True}
        if sell:
            b.update(open=4600-b['open'], close=4600-b['close'], high=4600-b['low'], low=4600-b['high'])
        bars.append(b)
    return bars


def quote(bars):
    return {'instrument': 'XAUUSD', 'account_id': 'isolated', 'session_id': 's', 'symbol': 'GOLD',
            'broker': 'Replay', 'bid': bars[-1]['close']-.01, 'ask': bars[-1]['close']+.01,
            'timestamp_ms': NOW, 'sequence': 1, 'symbol_spec': {'point': .01, 'trade_tick_size': .01,
            'trade_tick_value': 1., 'trade_stops_level': 20, 'volume_min': .01, 'volume_step': .01}}


def capture(stamp=NOW, visible=True):
    return {'source': 'heatcharting', 'method': 'SCREENSHOT_OCR', 'observation_id': str(stamp),
            'observed_at_ms': stamp, 'state': 'READY' if visible else 'HIDDEN', 'browser_visible': visible,
            'text': 'Instrument: XAUUSD\nTimeframe: M1', 'screenshot_available': True, 'screenshot_hash': 'f'*64,
            'chart_image': {'captured_at_ms': stamp, 'screenshot_hash': 'f'*64, 'pane_id': 'existing-M1',
            'timeframe': 'M1', 'price_axis_verified': False, 'candles': [], 'quality_flags': [],
            'content_hash': hashlib.sha256(str(stamp).encode()).hexdigest()}}


@pytest.mark.parametrize('sell', [False, True])
def test_verified_broker_data_complements_actual_chart_without_ocr_price(tmp_path, sell):
    engine = VisualSignalEngine(tmp_path/'visual.sqlite3', sources=('heatcharting',), master_contract=True)
    try:
        bars = numerical(sell=sell)
        assert engine.observe_broker_quote(quote(bars), NOW)['accepted']
        assert engine.observe_broker_bars({'account_id': 'isolated', 'session_id': 's', 'symbol': 'GOLD',
            'timeframe': 'M1', 'time_basis': 'UTC', 'bars': bars}, NOW)['accepted']
        engine.process(capture(), NOW)
        snapshot = engine.snapshot(now_ms=NOW)
        assert snapshot['agents'] == []
        assert len(snapshot['strategy_agents']) == 9
        assert sum(len(row['details']['specialists']) for row in snapshot['strategy_agents']) == 89
        signals = [s for s in snapshot['signals'] if s['strategy_agent'] == 'strategy_ema_momentum']
        assert signals and signals[0]['direction'] == ('SELL' if sell else 'BUY')
        assert signals[0]['entry'] is not None and signals[0]['execution_eligible'] is False
        assert set(snapshot['ai_market_decision']['mtf_analysis']) == set(LAYERS)
        engine.process(capture(NOW+1000, False), NOW+1000)
        assert all(s['status'] == 'INVALIDATED' for s in engine.snapshot(now_ms=NOW+1000)['signals'])
        assert engine.history('rejected')
    finally:
        engine.close()


def test_production_registers_exactly_nine_parents_and_no_excluded_engines(tmp_path):
    manager = DualPipelineManager(tmp_path, [], master_contract=True)
    try:
        snapshot = manager.snapshot()
        assert len(snapshot['agents']) == 9
        assert sum(len(p['agents']) for p in snapshot['instrument_pipelines'].values()) == 9
        assert all(v.agents == [] for v in manager.visuals.values())
        assert all(not hasattr(v, 'controller') for v in manager.engines.values())
        assert len(SPECIALISTS) == 9 and sum(len(v.split('|')) for v in SPECIALISTS.values()) == 89
        assert manager.review_contexts() == []
    finally:
        manager.close()


def test_m1_history_survives_poll_rotation_but_requires_current_quote_and_session(tmp_path):
    engine = VisualSignalEngine(tmp_path/'rotating.sqlite3', master_contract=True)
    try:
        bars = numerical()
        broker = quote(bars)
        assert engine.observe_broker_quote(broker, NOW)['accepted']
        assert engine.observe_broker_bars({'account_id': 'isolated', 'session_id': 's', 'symbol': 'GOLD',
            'timeframe': 'M1', 'time_basis': 'UTC', 'bars': bars}, NOW)['accepted']
        later = NOW+12000
        assert engine.observe_broker_quote(broker | {'timestamp_ms': later, 'sequence': 2}, later)['accepted']
        context = engine._context(later)
        assert context['broker_bars'] is not None
        assert context['broker_bars']['quote']['timestamp_ms'] == later
        assert engine._context(later+5001)['broker_bars'] is None
        engine.broker_quotes['isolated']['session_id'] = 'other-session'
        assert engine._context(later)['broker_bars'] is None
        engine.broker_quotes['isolated']['session_id'] = 's'
        engine.broker_quotes['isolated']['timestamp_ms'] = NOW+90001
        assert engine._context(NOW+90001)['broker_bars'] is None
    finally:
        engine.close()


def test_live_specialist_telemetry_omits_deep_candle_arrays(tmp_path):
    """Six deep timeframe histories must not be copied into every live packet."""
    import json
    engine = VisualSignalEngine(tmp_path/'visual.sqlite3', sources=('heatcharting',), master_contract=True)
    try:
        bars = numerical(count=4320)
        assert engine.observe_broker_quote(quote(bars), NOW)['accepted']
        assert engine.observe_broker_bars({'account_id':'isolated', 'session_id':'s', 'symbol':'GOLD',
            'timeframe':'M1', 'time_basis':'UTC', 'bars':bars}, NOW)['accepted']
        engine.process(capture(), NOW)
        snapshot = engine.snapshot(now_ms=NOW)
        master = snapshot['strategy_agents'][-1]
        mtf = master['details']['specialists'][1]['finding']
        assert set(mtf) == set(LAYERS)
        assert all('bars' not in row for row in mtf.values())
        assert mtf['H1']['bar_count'] == 72
        assert len(json.dumps(snapshot)) < 300000
    finally:
        engine.close()


def test_mtf_complete_buckets_no_future_leakage_and_missing_minutes():
    bars = numerical()
    layers = timeframe_layers(bars, NOW)
    assert all(v['status'] == 'READY' for v in layers.values())
    assert layers['M3']['bar_count'] == 480 and layers['H1']['bar_count'] == 24
    future = bars+[{**bars[-1], 'time': NOW//1000+60, 'close': 9000, 'high': 9001}]
    assert timeframe_layers(future, NOW) == layers
    missing = timeframe_layers(bars[:-2]+bars[-1:], NOW)
    assert missing['M3']['bar_count'] == 479
    assert all(b['time']+v['seconds'] <= NOW//1000 for v in missing.values() for b in v['bars'])
    stale = timeframe_layers(bars, NOW+7200000)
    assert all(v['status'] == 'STALE' for v in stale.values())


def test_visual_only_never_publishes_numerical_prices_and_never_confirms():
    geometry = [{'x': i/60, 'open_y': .8-i*.004, 'close_y': .795-i*.004,
        'high_y': .79-i*.004, 'low_y': .805-i*.004, 'side': 'BUY'} for i in range(60)]
    ctx = {'master_contract': True, 'now': NOW, 'config': VisualConfig(), 'instrument': 'XAUUSD',
        'observations': {'heatcharting': {'id': 'isolated', 'observed_price': None}},
        'chart_image': capture()['chart_image'] | {'candles': geometry}, 'strategy_image_fresh': True,
        'broker_validation': {'status': 'UNAVAILABLE'}}
    rows = NineStrategyEngine().analyze(ctx)
    active = [v for v in rows if v['approved']]
    assert active
    assert all(v['details']['entry'] is None and v['details']['stop'] is None and v['details']['tp2'] is None for v in active)
    assert all(v['details']['stage'] == 'DEVELOPING' and v['details']['data_quality'] == 'VISUAL_ONLY' for v in active)


def test_contract_rounding_spread_stop_restrictions_and_missing_specs():
    bars = numerical(60)
    ctx = {'config': VisualConfig(), 'now': NOW, 'mtf': {}}
    facts = {'quote': quote(bars), 'atr': .4}
    levels = references(ctx, facts, 'BUY', None, bars[-1]['close']-.1)
    assert levels['entry']-levels['stop'] >= .2
    assert abs(levels['stop']/.01-round(levels['stop']/.01)) < 1e-7
    assert levels['minimum_lot'] == .01 and levels['position_size'] is None
    facts['quote']['symbol_spec'] = {}
    assert references(ctx, facts, 'BUY', None, 1)['entry'] is None


def test_configurable_session_timezone_and_invalid_window():
    assert VisualConfig(session_timezone='Asia/Kolkata').session_timezone == 'Asia/Kolkata'
    with pytest.raises(ValueError):
        VisualConfig(asian_start_hour=8, asian_end_hour=1)


@pytest.mark.parametrize('side', ['BUY', 'SELL'])
def test_three_targets_are_ordered_tick_aligned_and_reference_actual_quote(side):
    bars = numerical(sell=side == 'SELL')
    broker = quote(bars)
    entry = broker['ask'] if side == 'BUY' else broker['bid']
    sign = 1 if side == 'BUY' else -1
    levels = references({'config': VisualConfig(), 'mtf': {}}, {'quote': broker, 'atr': .4},
                        side, None, entry-sign*.4)
    assert levels['entry'] == pytest.approx(entry, abs=.011)
    distances = [(levels[key]-levels['entry'])*sign for key in ('tp1', 'tp2', 'tp3')]
    assert 0 < distances[0] < distances[1] < distances[2]
    assert levels['risk_reward'] == [1., 2., 3.]
    assert all(value/.01 == pytest.approx(round(value/.01)) for value in
               [levels[k] for k in ('entry', 'stop', 'tp1', 'tp2', 'tp3')])
    assert levels['execution_eligible'] is False


def autonomous_context(stamp=NOW):
    bars = [bar | {'time': bar['time']+(stamp-NOW)//1000} for bar in numerical()]
    broker = quote(bars) | {'timestamp_ms': stamp}
    return {'master_contract': True, 'now': stamp, 'config': VisualConfig(),
        'instrument': 'XAUUSD', 'chart_image': capture(stamp)['chart_image'],
        'strategy_image_fresh': True, 'broker_bars': {'bars': bars, 'quote': broker},
        'observations': {'heatcharting': {'id': 'isolated-capture', 'instrument': 'XAUUSD', 'timeframe': 'M1',
            'observed_at_ms': stamp, 'observed_price': bars[-1]['close']}},
        'broker_validation': {'status': 'MATCH'}}


@pytest.mark.parametrize('date', ['2026-11-18T13:30:00+00:00', '2026-07-15T12:30:00+00:00'])
def test_new_york_open_is_dst_aware_and_remains_one_of_nine_agents(date):
    stamp = int(datetime.fromisoformat(date).timestamp()*1000)
    engine = NineStrategyEngine()
    rows = engine.analyze(autonomous_context(stamp))
    session = rows[6]
    assert len(rows) == 9 and rows[7]['label'] == 'Auction Intelligence'
    assert session['label'] == 'Session Intelligence'
    assert session['details']['specialists'][8]['finding']['opening_window'] is True
    assert session['details']['session'] == 'New York'
    assert set(session['details']['mtf_analysis']) == set(LAYERS)
    assert len(rows[-1]['details']['synthesized_agents']) == 8


def test_auction_requires_real_scoped_references_and_never_invents_footprints():
    ctx = autonomous_context()
    price = ctx['broker_bars']['bars'][-1]['close']
    row = ctx['observations']['heatcharting']
    row['fields'] = {key: {'value': value, 'provenance': key+' visible label'}
        for key, value in [('val', price-.2), ('vah', price+.2), ('poc', price)]}
    engine = NineStrategyEngine()
    rows = engine.analyze(ctx)
    specialists = rows[7]['details']['specialists']
    assert specialists[0]['available'] is True
    assert specialists[0]['finding']['quality'] == 'OBSERVED_VENDOR_LABELS_NOT_VERIFIED_VOLUME_DISTRIBUTION'
    assert specialists[2]['available'] is False and specialists[2]['finding'] is None
    assert specialists[3]['available'] is False and specialists[3]['finding'] is None
    row['instrument'] = 'BTCUSDT'
    assert engine.analyze(ctx)[7]['details']['specialists'][0]['available'] is False


def test_confirmed_levels_are_stable_and_broker_target_outcomes_are_identity_bound(tmp_path):
    engine = VisualSignalEngine(tmp_path/'outcome.sqlite3', sources=('heatcharting',), master_contract=True)
    try:
        bars = numerical()
        for bar in bars[-6:]:
            bar.update(open=bar['close']-.09, high=bar['close']+.01, low=bar['close']-.1)
        broker = quote(bars)
        engine.observe_broker_quote(broker, NOW)
        engine.observe_broker_bars({'account_id': 'isolated', 'session_id': 's', 'symbol': 'GOLD',
            'timeframe': 'M1', 'time_basis': 'UTC', 'bars': bars}, NOW)
        engine.process(capture(), NOW)
        signal = next(row for row in engine.records['signals'].values()
                      if row['strategy_agent'] == 'strategy_ema_momentum')
        assert signal['status'] == 'CONFIRMED'
        fixed = {k: signal[k] for k in ('entry', 'stop', 'tp1', 'tp2', 'tp3')}
        later = NOW+1000
        engine.process(capture(later), later)
        assert {k: signal[k] for k in fixed} == fixed
        wrong = broker | {'timestamp_ms': later+1, 'sequence': 2, 'account_id': 'different',
                          'bid': fixed['tp3']+.01, 'ask': fixed['tp3']+.03}
        engine._observe_strategy_outcomes(wrong, later+1)
        assert not signal.get('target_progress')
        target1 = broker | {'timestamp_ms': later+2, 'sequence': 2,
                           'bid': fixed['tp1']+.01, 'ask': fixed['tp1']+.03}
        engine.observe_broker_quote(target1, later+2)
        assert signal['target_progress'] == 1 and signal['status'] == 'CONFIRMED'
        engine.observe_broker_quote(target1 | {'sequence': 3, 'timestamp_ms': later+3,
            'bid': fixed['tp3']+.01, 'ask': fixed['tp3']+.03}, later+3)
        assert signal['status'] == 'TARGET_HIT'
        assert signal['target_progress'] == 3 and signal['outcome']['realized_r'] == pytest.approx(3)
        assert signal['execution_eligible'] is False
    finally:
        engine.close()


def test_structure_changes_are_recorded_and_never_claim_drawings_applied(tmp_path):
    engine = VisualSignalEngine(tmp_path/'structures.sqlite3', sources=('heatcharting',), master_contract=True)
    try:
        ctx = autonomous_context()
        engine.observe_broker_quote(ctx['broker_bars']['quote'], NOW)
        engine.observe_broker_bars({'account_id':'isolated', 'session_id':'s', 'symbol':'GOLD',
            'timeframe':'M1', 'time_basis':'UTC', 'bars':ctx['broker_bars']['bars']}, NOW)
        engine.process(capture(), NOW)
        activity = engine.snapshot(NOW)['activity']
        assert activity['structures'] and engine.history('structures')
        assert activity['drawings_applied'] == 0
        assert activity['candle_recognition_status'] == 'UNSUPPORTED_OR_UNAVAILABLE_CANDLE_MORPHOLOGY'
        assert all(v['basis'] == 'VALIDATED_MT5_M1_BARS_AND_CURRENT_CHART_IMAGE' for v in activity['structures'])
        assert engine.snapshot(NOW+5001)['activity']['structures'] == []
    finally:
        engine.close()
