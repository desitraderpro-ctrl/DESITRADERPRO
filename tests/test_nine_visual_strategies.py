"""Isolated historical/synthetic replays; never inserted into the live EA."""
import copy
import hashlib
import json
from datetime import datetime, timezone

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QPainter

from desitraderpro.chart_image import inspect_chart
from desitraderpro.institutional.strategy_visual import NineStrategyEngine, StrategyVisualAgent
from desitraderpro.institutional.visual_engine import VisualSignalEngine
from desitraderpro.institutional.visual_models import BrowserObservation, VisualConfig

NOW = int(datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc).timestamp()*1000)


def bars(count=60, sell=False):
    values = []
    for index in range(count):
        close = 100+index*.2
        opening = close-.18
        values.append({'time': NOW//1000-(count-index-1)*60, 'open': opening,
                       'close': close, 'high': close+.1, 'low': opening-.1, 'real_volume': 10})
    if sell:
        for bar in values:
            bar.update(open=240-bar['open'], close=240-bar['close'],
                       high=240-bar['low'], low=240-bar['high'])
    return values


def frame(values, stamp=NOW, digest='a'*64):
    return {'captured_at_ms': stamp, 'screenshot_hash': 'f'*64, 'pane_id': 'replay-pane',
            'timeframe': 'M1', 'price_axis_verified': True, 'content_hash': digest, 'quality_flags': [],
            'candles': [dict(x=index/len(values), open_y=.6, close_y=.4, high_y=.3, low_y=.7,
                             side='BUY' if bar['close'] > bar['open'] else 'SELL',
                             **{name: bar[name] for name in ('open', 'close', 'high', 'low')})
                        for index, bar in enumerate(values)]}


def context(values=None):
    values = values or bars()
    return {'now': NOW, 'config': VisualConfig(), 'instrument': 'XAUUSD',
            'observations': {'heatcharting': {'id': 'isolated', 'observed_price': values[-1]['close']}},
            'chart_image': frame(values), 'strategy_image_fresh': True,
            'broker_bars': {'bars': values}, 'broker_validation': {'status': 'MATCH'}}


@pytest.mark.parametrize('sell', [False, True])
def test_nine_agents_independent_and_adaptive_does_not_count_correlated_votes(sell):
    engine = NineStrategyEngine()
    rows = engine.analyze(context(bars(sell=sell)))
    assert len(rows) == 9
    assert all(row['processed'] == 1 and row['errors'] == 0 for row in rows)
    momentum = next(row for row in rows if row['key'] == 'strategy_ema_momentum')
    assert momentum['approved'] and momentum['bias'] == ('SELL' if sell else 'BUY')
    assert engine.decision['direction'] == momentum['bias']
    assert engine.decision['independent_confirmations'] == 1
    assert engine.decision['execution_eligible'] is False


def test_agent_failure_is_isolated(monkeypatch):
    engine = NineStrategyEngine()
    def fail(*_args, **_kwargs):
        raise ValueError('isolated failure')
    monkeypatch.setattr(engine.agents[0], 'evaluate', fail)
    rows = engine.analyze(context())
    assert rows[0]['status'] == 'ERROR'
    assert rows[2]['approved']
    assert rows[-1]['status'] != 'ERROR'


@pytest.mark.parametrize('change,reason', [
    ({'strategy_image_fresh': False}, 'FRESH_VISIBLE_XAUUSD_CHART_IMAGE_REQUIRED'),
    ({'instrument': 'BTCUSDT'}, 'FRESH_VISIBLE_XAUUSD_CHART_IMAGE_REQUIRED'),
    ({'broker_validation': {'status': 'DEVIATION'}}, 'BROKER_PRICE_DEVIATION'),
])
def test_missing_or_conflicting_evidence_never_generates_signals(change, reason):
    ctx = context() | change
    rows = NineStrategyEngine().analyze(ctx)
    assert all(not row['approved'] and reason in row['reasons'] for row in rows)


def test_liquidity_sweep_early_then_confirmed():
    values = bars()
    floor = min(bar['low'] for bar in values[-21:-1])
    values[-1].update(open=floor+.7, close=floor+.9, low=floor-1, high=floor+1)
    row = StrategyVisualAgent('liquidity_sweep', 'Liquidity sweep').run(context(values))
    assert row['approved'] and row['bias'] == 'BUY'
    assert row['details']['stage'] == 'CONFIRMED'
    ctx = context(values)
    ctx['config'] = VisualConfig(confirmed_confidence=90)
    assert StrategyVisualAgent('liquidity_sweep', 'Sweep').run(ctx)['details']['stage'] == 'DEVELOPING'


def test_smc_and_breakout_confirm_directional_displacement():
    values = bars()
    values[-1].update(open=111, close=113, high=113.1, low=110.9)
    for name in ('smc', 'breakout_momentum'):
        row = StrategyVisualAgent(name, name).run(context(values))
        assert row['approved'] and row['bias'] == 'BUY'
        assert row['details']['stage'] == 'CONFIRMED'


def test_real_volume_vwap_and_unknown_volume():
    ctx = context()
    agent = StrategyVisualAgent('vwap_ema', 'VWAP')
    assert agent.run(ctx)['approved']
    ctx['broker_bars']['bars'] = [bar | {'real_volume': 0} for bar in ctx['broker_bars']['bars']]
    row = agent.run(ctx)
    assert not row['approved'] and row['reasons'] == ['REAL_VOLUME_VWAP_UNAVAILABLE_ON_THIS_BROKER']


def test_session_requires_full_utc_history_and_handles_london_day():
    row = StrategyVisualAgent('asian_london', 'Asian London').run(context())
    assert row['reasons'] == ['COMPLETE_ASIAN_M1_SESSION_HISTORY_REQUIRED']
    values = bars(601)
    values[-1].update(open=220, close=230, high=231, low=219)
    row = StrategyVisualAgent('asian_london', 'Asian London').run(context(values))
    assert row['approved'] and row['bias'] == 'BUY'
    assert row['details']['session_timezone'] == 'Europe/London'


def test_rsi_band_rejection():
    values = [{'time': NOW//1000-(50-index)*60, 'open': 100, 'close': 100, 'high': 100.2,
               'low': 99.8, 'real_volume': 10} for index in range(51)]
    values[-2].update(open=100, close=90, high=100, low=89.9)
    values[-1].update(open=90, close=91, high=91.2, low=89.5)
    row = StrategyVisualAgent('rsi_bollinger', 'RSI BB').run(context(values))
    assert row['approved'] and row['bias'] == 'BUY'
    assert row['details']['rsi'] < 35


def test_auction_agent_waits_without_auction_or_fibonacci_confirmation():
    agent = StrategyVisualAgent('fibonacci_fvg', 'Fib FVG')
    values = bars()
    row = agent.run(context(values))
    assert not row['approved']
    assert row['reasons'] == ['NO_AUCTION_OR_FIBONACCI_RETRACEMENT_CONFIRMATION']
    values = [{'time': NOW//1000-(59-index)*60, 'open': 110, 'close': 110.1,
               'high': 110.3, 'low': 109.9, 'real_volume': 10} for index in range(60)]
    values[30].update(open=101, close=101.2, low=100, high=102)
    values[50].update(open=119.2, close=119.5, low=119, high=120)
    values[56].update(open=109.1, close=109.8, low=109, high=109.9)
    values[58].update(open=110.7, close=111, low=110.5, high=111.5)
    row = agent.run(context(values))
    assert row['approved'] and row['bias'] == 'BUY'
    assert row['details']['stage'] == 'DEVELOPING'
    values[-1].update(open=110.05, low=109.91)
    row = agent.run(context(values))
    assert row['details']['stage'] == 'CONFIRMED'


def event(values, stamp=NOW, digest='a'*64, **changes):
    return {'source': 'heatcharting', 'method': 'SCREENSHOT_OCR', 'state': 'READY',
            'observation_id': str(stamp), 'observed_at_ms': stamp, 'browser_visible': True,
            'screenshot_available': True, 'screenshot_hash': 'f'*64,
            'text': f"Instrument: XAUUSD\nTimeframe: M1\nLast: {values[-1]['close']}",
            'chart_image': frame(values, stamp, digest), **changes}


def test_image_cannot_belong_to_another_observation():
    with pytest.raises(ValueError, match='exact captured screenshot'):
        BrowserObservation.model_validate(event(bars(), screenshot_hash='b'*64))


def test_signal_updates_in_place_then_invalidates_when_hidden(tmp_path):
    engine = VisualSignalEngine(tmp_path/'test.sqlite3', sources=('heatcharting',))
    try:
        values = bars()
        engine.process(event(values), now_ms=NOW)
        first = [row for row in engine.snapshot(now_ms=NOW)['signals'] if row.get('strategy_agent')]
        assert first
        values[-1].update(close=112.1, high=112.2)
        engine.process(event(values, NOW+2000, 'b'*64), now_ms=NOW+2000)
        second = [row for row in engine.snapshot(now_ms=NOW+2000)['signals'] if row.get('strategy_agent')]
        assert {row['id'] for row in first} == {row['id'] for row in second}
        assert all(row['execution_eligible'] is False for row in second)
        engine.process(event(values, NOW+3000, 'b'*64, state='HIDDEN', browser_visible=False), now_ms=NOW+3000)
        assert all(row['status'] == 'INVALIDATED' for row in engine.snapshot(now_ms=NOW+3000)['signals'])
        assert engine.strategy_engine.decision['direction'] == 'NEUTRAL'
        assert engine.history('signals')
    finally:
        engine.close()


def test_frozen_image_and_expiry_do_not_generate_duplicates(tmp_path):
    engine = VisualSignalEngine(tmp_path/'test.sqlite3', {'expiry_ms': 2000}, sources=('heatcharting',))
    try:
        values = bars()
        engine.process(event(values), now_ms=NOW)
        count = len(engine.snapshot(now_ms=NOW)['signals'])
        engine.process(event(values, NOW+2000), now_ms=NOW+2000)
        assert len(engine.snapshot(now_ms=NOW+2000)['signals']) == count
        assert all(row['status'] == 'EXPIRED' for row in engine.snapshot(now_ms=NOW+2000)['signals'])
        for index in range(1, 7):
            values[-1].update(close=values[-1]['close']+.01, high=values[-1]['high']+.01)
            # Keep morphology unchanged: a changing quote/timer cannot renew it.
            value = event(values, NOW+index*2000)
            engine.process(value, now_ms=NOW+index*2000)
        assert engine._strategy_image_fresh(NOW+12000) is False
    finally:
        engine.close()


def test_broker_bar_identity_and_freshness(tmp_path):
    engine = VisualSignalEngine(tmp_path/'test.sqlite3', sources=('heatcharting',))
    try:
        values = bars()
        payload = {'account_id': 'replay', 'session_id': 's', 'symbol': 'GOLD', 'timeframe': 'M1',
                   'time_basis': 'UTC', 'bars': values}
        assert not engine.observe_broker_bars(payload, NOW)['accepted']
        engine.observe_broker_quote({'account_id': 'replay', 'session_id': 's', 'symbol': 'GOLD',
                                     'instrument': 'XAUUSD', 'broker': 'Replay', 'bid': 111.7,
                                     'ask': 111.9, 'timestamp_ms': NOW, 'sequence': 1}, NOW)
        assert engine.observe_broker_bars(payload, NOW)['accepted']
        actual_shape = copy.deepcopy(payload)
        actual_shape['bars'] = [bar | {'broker_time': bar['time']+7200, 'spread': 10, 'closed': index < len(values)-1}
                               for index, bar in enumerate(values)]
        assert engine.observe_broker_bars(actual_shape, NOW)['accepted']
        assert not engine.observe_broker_bars(payload | {'session_id': 'other'}, NOW)['accepted']
        assert not engine.observe_broker_bars(payload, NOW+10000)['accepted']
        malformed = copy.deepcopy(payload)
        malformed['bars'][-1]['time'] += 120
        assert not engine.observe_broker_bars(malformed, NOW)['accepted']
    finally:
        engine.close()


def test_pixel_reader_extracts_bodies_wicks_and_calibrated_axis():
    image = QImage(800, 600, QImage.Format.Format_RGBA8888)
    image.fill(QColor('#101820'))
    painter = QPainter(image)
    for index in range(10):
        x, y = 50+index*45, 320-index*10
        painter.fillRect(x+3, y-6, 2, 35, QColor('#20cc55'))
        painter.fillRect(x, y, 8, 20, QColor('#20cc55'))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, 'PNG')
    png = bytes(buffer.data())
    context_value = {'chart_panes': json.dumps([{'id': 'pane1', 'timeframe': 'M1',
                      'header_text': 'Gold Spot / U.S. Dollar 1m XAU',
                      'bounds': {'x': 0, 'y': 0, 'width': 800, 'height': 600}}])}
    ocr = {'lines': [{'words': [{'text': str(price), 'bounds': {'x': 750, 'y': y-5, 'width': 45, 'height': 10}}]} for y, price in [(100, 150.00), (200, 140.00), (300, 130.00)]]}
    # OCR contract expects two or three decimal price places.
    for line in ocr['lines']:
        line['words'][0]['text'] = f"{float(line['words'][0]['text']):.2f}"
    frame_value = inspect_chart(png, ocr, context_value, 1, 1, NOW, hashlib.sha256(png).hexdigest())
    assert frame_value and len(frame_value['candles']) == 10
    assert frame_value['price_axis_verified']
    assert all(bar['high'] > bar['close'] > bar['open'] > bar['low'] for bar in frame_value['candles'])
    assert inspect_chart(png, ocr, {'chart_panes': '[]'}, 1, 1, NOW, 'f'*64) is None
