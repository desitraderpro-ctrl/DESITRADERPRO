"""Isolated software contracts; these fixtures are never live market evidence."""
import json

import pytest
from test_visual_engine import NOW, payload

from desitraderpro.browser_observation import scoped_ocr_context
from desitraderpro.institutional.visual_agents import parse_visible
from desitraderpro.institutional.visual_engine import VisualSignalEngine
from desitraderpro.institutional.visual_models import BrowserObservation


@pytest.fixture
def visual(tmp_path):
    engine = VisualSignalEngine(tmp_path / 'visual.sqlite3', {'analysis_interval_ms': 1000}, sources=('heatcharting',))
    yield engine
    engine.close()


def seed(engine):
    for index, price in enumerate([99.7, 99.8, 99.9, 100.1]):
        engine.process(payload(price=price, timestamp=NOW + index * 1000), now_ms=NOW + index * 1000)
    return engine.snapshot(now_ms=NOW + 3000)


def broker(**changes):
    return {'instrument': 'XAUUSD', 'account_id': 'ISOLATED_XM', 'session_id': 'ISOLATED_SESSION',
            'symbol': 'GOLD', 'broker': 'XM', 'bid': 100.08, 'ask': 100.12,
            'timestamp_ms': NOW + 3000, 'sequence': 1, **changes}


def test_single_assigned_source_publishes_grounded_levels_without_claiming_second_market(visual):
    snapshot = seed(visual)
    signal = snapshot['signals'][0]
    assert signal['status'] == 'CONFIRMED' and signal['actionable']
    assert not signal['execution_eligible']
    assert signal['source_websites'] == ['heatcharting']
    assert signal['entry'] > signal['stop'] and signal['entry'] < signal['tp1'] < signal['tp2']
    assert signal['suggested_trade_levels']['target_basis'] == ['CALCULATED_1R', 'CALCULATED_2R']
    assert signal['broker_validation']['status'] == 'UNAVAILABLE'
    assert snapshot['decisions'][0]['action'] == 'BUY'


def test_missing_evidence_and_wrong_bitcoin_quote_currency_return_hold(visual):
    visual.process(payload(text='Instrument: BTCUSD\nTimeframe: M1\nLast: 100'), now_ms=NOW)
    snapshot = visual.snapshot(now_ms=NOW)
    assert not snapshot['signals']
    assert snapshot['decisions'][0]['action'] == 'HOLD'
    assert not snapshot['sources']['heatcharting']['connected']


def test_connected_mt5_deviation_invalidates_existing_visual_signal(visual):
    seed(visual)
    assert visual.observe_broker_quote(broker(bid=110, ask=110.1), now_ms=NOW + 3000)['accepted']
    snapshot = visual.snapshot(now_ms=NOW + 3000)
    assert snapshot['broker_validation']['status'] == 'DEVIATION'
    assert snapshot['signals'][0]['status'] == 'INVALIDATED'
    visual.maintain(now_ms=NOW + 3001)
    assert visual.snapshot(now_ms=NOW + 3001)['decisions'][0]['action'] == 'HOLD'


def test_broker_quotes_keep_identity_age_and_sequence_and_do_not_verify_fills(visual):
    seed(visual)
    assert visual.observe_broker_quote(broker(), now_ms=NOW + 3000)['accepted']
    assert visual.snapshot(now_ms=NOW + 3000)['broker_validation']['status'] == 'MATCH'
    assert not visual.observe_broker_quote(broker(), now_ms=NOW + 3000)['accepted']
    assert not visual.observe_broker_quote(broker(sequence=2, timestamp_ms=NOW), now_ms=NOW + 10000)['accepted']
    assert visual.snapshot(now_ms=NOW + 10000)['broker_validation']['status'] == 'STALE'
    assert visual.snapshot(now_ms=NOW + 3000)['performance']['samples'] == 0
    with pytest.raises(ValueError):
        visual.observe_broker_quote(broker(bid=102, ask=101), now_ms=NOW + 3000)


def axis_context(countdown=True, axis=True):
    context = {'chart_panes': json.dumps([{'id': 'pane-1', 'header_text': 'Gold Spot / U.S. Dollar\n1m\nXAU',
        'bounds': {'x': 0, 'y': 0, 'width': 400, 'height': 300}}])}
    words = [{'text': '3791.12', 'bounds': {'x': 350 if axis else 150, 'y': 100, 'width': 45, 'height': 12}}]
    if countdown:
        words.append({'text': '00:11', 'bounds': {'x': 350 if axis else 150, 'y': 116, 'width': 35, 'height': 12}})
    return scoped_ocr_context({'lines': [{'words': words}]}, context, 1, 1)


@pytest.mark.parametrize('countdown,axis,expected', [(True, True, 3791.12), (False, True, None), (True, False, None)])
def test_only_spatially_scoped_axis_badge_with_countdown_is_current_ocr_price(countdown, axis, expected):
    observation = BrowserObservation(source='heatcharting', observation_id='ISOLATED_BADGE', observed_at_ms=NOW,
        method='SCREENSHOT_OCR', state='READY', source_context=axis_context(countdown, axis))
    row = parse_visible(observation)
    assert row['observed_price'] == expected
    if expected:
        assert row['fields']['price']['coverage'] == 'VISIBLE_PRICE_AXIS_BADGE_WITH_CANDLE_COUNTDOWN'
        assert not row['fields']['price']['visually_estimated']
