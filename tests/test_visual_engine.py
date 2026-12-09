"""Isolated replay fixtures exercise visual software behavior, never live acceptance."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from test_visual_agents import TRADFYE_PAUSED, heat_panes

from desitraderpro.institutional.visual_engine import VisualSignalEngine

NOW = 1794895200000


def payload(source='heatcharting', price=100.1, timestamp=NOW, extra='', **changes):
    return {'source': source, 'observation_id': 'ISOLATED_' + source + '_' + str(timestamp),
            'observed_at_ms': timestamp, 'method': 'DOM_VISIBLE_TEXT', 'state': 'READY',
            'text': f'Instrument: XAUUSD\nTimeframe: M1\nLast: {price}\nSupport: 99.5\nResistance: 100\nLiquidity support: 99.8\nDelta: {timestamp - NOW + 20}\nCVD: {timestamp - NOW + 30}\nM5 trend: bullish\n' + extra,
            **changes}


@pytest.fixture
def engine(tmp_path):
    value = VisualSignalEngine(tmp_path / 'isolated-visual.sqlite3', {'analysis_interval_ms': 1000})
    yield value
    value.close()


def seed(value, reverse=False):
    for index, price in enumerate([99.7, 99.8, 99.9, 100.1]):
        for source in ('heatcharting', 'tradfye'):
            event = payload(source, price, NOW + index * 1000)
            if reverse:
                event['text'] = event['text'].replace('bullish', 'bearish').replace('Delta:', 'Delta: -').replace('CVD:', 'CVD: -')
            value.process(event, now_ms=NOW + index * 1000)
    return value.snapshot(now_ms=NOW + 3000)


def test_pipeline_has_eleven_independent_agents_and_visually_labelled_signal(engine):
    snapshot = seed(engine)
    assert len(snapshot['agents']) == 11
    assert snapshot['signals']
    signal = snapshot['signals'][0]
    assert signal['direction'] == 'BUY' and signal['origin'] == 'VISUAL_CONSENSUS'
    assert signal['data_quality'] == 'VISUAL_OBSERVATION'
    assert signal['observed_data']['heatcharting']['observed_price'] == 100.1
    assert signal['suggested_trade_levels']['position_size'] is None
    assert not snapshot['sources']['heatcharting']['capabilities']['verified_book']['available']
    assert snapshot['performance']['accuracy'] is None


def test_static_captures_do_not_refresh_price_fact_or_generate_duplicate_alerts(engine):
    before = seed(engine)
    count = len(before['signals'])
    for index in range(4, 8):
        engine.process(payload('heatcharting', 100.1, NOW + index * 1000,
                               text=payload('heatcharting', 100.1, NOW + 3000)['text']), now_ms=NOW + index * 1000)
    after = engine.snapshot(now_ms=NOW + 7000)
    assert len(after['signals']) == count
    assert after['sources']['heatcharting']['last_price_change_ms'] == NOW + 3000
    assert len([row for row in after['notifications'] if row['type'] == 'CONFIRMED_BUY']) == count


def test_displayed_numbers_without_chart_identity_wait_for_context_instead_of_claiming_staleness(engine):
    engine.process(payload(text='Bid: 64714.90\nAsk: 64715.00\nPOC: 64700'), now_ms=NOW)
    source = engine.snapshot(now_ms=NOW + 100)['sources']['heatcharting']
    assert source['status'] == 'WAITING_FOR_MARKET_CONTEXT'
    assert not source['connected']
    assert source['dom_available']
    assert source['instrument'] is None and source['timeframe'] is None
    assert engine.snapshot(now_ms=NOW + 100)['signals'] == []


def test_stale_content_invalidates_signal_and_emits_one_stale_notification(engine):
    seed(engine)
    engine.maintain(now_ms=NOW + 20000)
    engine.maintain(now_ms=NOW + 21000)
    snapshot = engine.snapshot(now_ms=NOW + 21000)
    assert all(row['status'] == 'INVALIDATED' for row in snapshot['signals'])
    assert snapshot['sources']['heatcharting']['status'] == 'STALE'
    assert len([row for row in snapshot['notifications'] if row['source'] == 'heatcharting' and row['type'] == 'SOURCE_STALE']) == 1
    assert not any(row['approved'] for row in snapshot['agents'] if row['key'].endswith('_visual'))


def test_single_source_and_missing_fields_produce_wait_without_fabricated_history(engine):
    engine.process(payload(), now_ms=NOW)
    snapshot = engine.snapshot(now_ms=NOW)
    assert not snapshot['signals']
    assert snapshot['decisions'][0]['direction'] == 'WAIT'
    assert 'MISSING_OR_STALE_TRADFYE' in snapshot['decisions'][0]['reasons']
    assert engine.history('signals') == []


def test_missing_price_and_unknown_instrument_do_not_report_connected(engine):
    engine.process(payload(text='Gold\nM1 M5\n2400.0'), now_ms=NOW)
    row = engine.snapshot(now_ms=NOW)['sources']['heatcharting']
    assert not row['connected']
    assert row['observed_price'] is None and row['instrument'] is None
    assert row['capabilities']['dom_observation']['available']


def test_multi_pane_context_survives_dom_ocr_merge_without_verified_feed_or_signal(engine):
    panes = heat_panes()
    context = {'scope_status': 'MULTI_CHART_LEGENDS', 'chart_panes': json.dumps(panes),
               'quote_text': '3861.00\nSELL\n3861.01\nBUY'}
    assert engine.process(payload(text='', source_context=context), now_ms=NOW)['accepted']
    for pane in panes:
        pane['ocr_text'] = '30m XAU\nTime price opportunity' if pane['id'] == 'tpo' else '1m XAU\nVol20 25.95'
    context['chart_panes'] = json.dumps(panes)
    assert engine.process(payload(timestamp=NOW + 500, observation_id='MULTI_PANE_OCR',
        method='SCREENSHOT_OCR', text='Vol20 25.95', source_context=context), now_ms=NOW + 500)['accepted']
    snapshot = engine.snapshot(now_ms=NOW + 500)
    source = snapshot['sources']['heatcharting']
    assert source['timeframe'] == 'M1'
    assert [pane['timeframe'] for pane in source['timeframe_context']['panes']] == ['M30', 'M1', 'M1']
    assert not source['capabilities']['verified_trades']['available']
    assert not source['capabilities']['verified_book']['available']
    assert snapshot['observations'][0]['timeframes'] == ['M1', 'M30']
    assert not snapshot['signals']


def test_vendor_pause_invalidates_signals_and_stays_blocked_until_explicit_live(engine):
    seed(engine)
    engine.process(payload('tradfye', 101, NOW + 4000, extra=TRADFYE_PAUSED), now_ms=NOW + 4000)
    snapshot = engine.snapshot(now_ms=NOW + 4000)
    assert snapshot['sources']['tradfye']['status'] == 'PAUSED'
    assert not snapshot['sources']['tradfye']['connected']
    assert all(signal['status'] == 'INVALIDATED' for signal in snapshot['signals'])
    assert next(agent for agent in snapshot['agents'] if agent['key'] == 'tradfye_visual')['status'] == 'PAUSED'
    engine.process(payload('tradfye', 102, NOW + 11000), now_ms=NOW + 11000)
    assert engine.snapshot(now_ms=NOW + 11000)['sources']['tradfye']['status'] == 'PAUSED'
    engine.process(payload('tradfye', 103, NOW + 12000,
        extra='LIVE\nSignal: WAIT\nLeaning sell—not confirmed'), now_ms=NOW + 12000)
    snapshot = engine.snapshot(now_ms=NOW + 12000)
    assert snapshot['sources']['tradfye']['status'] == 'OBSERVING'
    assert snapshot['sources']['tradfye']['vendor_feed']['status'] == 'LIVE'
    assert len(engine.samples['tradfye']) == 1
    assert not any(signal['status'] == 'CONFIRMED' for signal in snapshot['signals'])
    assert 'VENDOR_SIGNAL_ELIGIBILITY_BLOCKED_TRADFYE' in snapshot['decisions'][0]['reasons']
    engine.process(payload('tradfye', 102, NOW + 11500, observation_id='OLDER_PAUSED_OCR',
        method='SCREENSHOT_OCR', extra=TRADFYE_PAUSED), now_ms=NOW + 12000)
    assert engine.snapshot(now_ms=NOW + 12000)['sources']['tradfye']['vendor_feed']['status'] == 'LIVE'


def test_stale_future_and_same_method_out_of_order_rejected(engine):
    assert not engine.process(payload(timestamp=NOW - 10000), now_ms=NOW)['accepted']
    assert not engine.process(payload(timestamp=NOW + 10000), now_ms=NOW)['accepted']
    engine.process(payload(timestamp=NOW + 1000), now_ms=NOW + 1000)
    assert engine.process(payload(timestamp=NOW + 500), now_ms=NOW + 1000)['reason'] == 'OUT_OF_ORDER_BROWSER_OBSERVATION'


def test_exact_identity_retry_is_processed_once(engine):
    event = payload()
    engine.process(event, now_ms=NOW)
    count = engine.sources['heatcharting']['observations_processed']
    assert engine.process(event, now_ms=NOW)['duplicate']
    assert engine.sources['heatcharting']['observations_processed'] == count


def test_conflicting_source_prices_never_confirm(engine):
    for index, price in enumerate([99.7, 99.8, 99.9, 100.1]):
        engine.process(payload(price=price, timestamp=NOW + index * 1000), now_ms=NOW + index * 1000)
        engine.process(payload('tradfye', price + 10, NOW + index * 1000), now_ms=NOW + index * 1000)
    assert not engine.snapshot(now_ms=NOW + 3000)['signals']
    assert 'SOURCE_PRICE_CONFLICT' in engine.snapshot(now_ms=NOW + 3000)['decisions'][0]['reasons']


def test_opposing_visual_evidence_does_not_pass_majority_vote(engine):
    seed(engine, reverse=True)
    snapshot = engine.snapshot(now_ms=NOW + 3000)
    assert not snapshot['signals']
    assert 'CONFLICTING_DIRECTIONAL_EVIDENCE' in snapshot['decisions'][0]['reasons']


def test_visual_price_proximity_does_not_mark_targets_or_research_wins(engine):
    seed(engine)
    engine.process(payload(price=110, timestamp=NOW + 4000), now_ms=NOW + 4000)
    snapshot = engine.snapshot(now_ms=NOW + 4000)
    assert not any(row['status'] == 'TARGET_HIT' for row in snapshot['signals'])
    assert snapshot['performance']['accuracy'] is None


def test_verified_subsequent_quote_evaluates_reference_outcome_only(engine):
    signal = seed(engine)['signals'][0]
    quote = SimpleNamespace(source='heatcharting', session_id='ISOLATED_APPROVED_FIXTURE', event_id='QUOTE_1',
                            kind='quote', quality='VERIFIED_QUOTE', timestamp=datetime.fromtimestamp((NOW + 4000) / 1000, timezone.utc),
                            instrument=SimpleNamespace(canonical_symbol='XAUUSD'), bid=signal['tp2'] + .1, ask=signal['tp2'] + .2)
    assert engine.observe_verified_price(quote, now_ms=NOW + 4000)['accepted']
    snapshot = engine.snapshot(now_ms=NOW + 4000)
    assert snapshot['signals'][0]['status'] == 'TARGET_HIT'
    assert snapshot['performance']['accuracy'] == 100
    assert snapshot['performance']['result_type'] == 'SIMULATED_PRICE_REFERENCE_OUTCOMES_NOT_BROKER_EXECUTIONS'
    assert snapshot['performance']['historical_win_probability'] is None


def test_unverified_quote_cannot_evaluate_any_outcome(engine):
    seed(engine)
    assert not engine.observe_verified_price(SimpleNamespace(kind='quote', quality='VISUAL_OBSERVATION'))['accepted']
    assert engine.snapshot(now_ms=NOW + 3000)['performance']['samples'] == 0


def test_confirmed_sell_uses_independent_bearish_visible_evidence(engine):
    for index, price in enumerate([100.3, 100.2, 100.1, 99.9]):
        for source in ('heatcharting', 'tradfye'):
            text = f'Instrument: XAUUSD\nTimeframe: M1\nLast: {price}\nSupport: 100\nResistance: 100.5\nLiquidity resistance: 100.2\nDelta: {-20 - index}\nCVD: {-30 - index}\nM5 trend: bearish'
            engine.process(payload(source, price, NOW + index * 1000, text=text), now_ms=NOW + index * 1000)
    signal = engine.snapshot(now_ms=NOW + 3000)['signals'][0]
    assert signal['direction'] == 'SELL'
    assert signal['stop'] > signal['entry'] > signal['tp1'] > signal['tp2']
    assert signal['data_quality'] == 'VISUAL_OBSERVATION'


def test_verified_stop_outcome_is_separate_from_visual_invalidation(engine):
    signal = seed(engine)['signals'][0]
    quote = SimpleNamespace(source='heatcharting', session_id='ISOLATED_APPROVED_FIXTURE', event_id='STOP_QUOTE',
                            kind='quote', quality='VERIFIED_QUOTE', timestamp=datetime.fromtimestamp((NOW + 4000) / 1000, timezone.utc),
                            instrument=SimpleNamespace(canonical_symbol='XAUUSD'), bid=signal['stop'] - .1, ask=signal['stop'])
    engine.observe_verified_price(quote, now_ms=NOW + 4000)
    row = engine.snapshot(now_ms=NOW + 4000)['signals'][0]
    assert row['status'] == 'INVALIDATED'
    assert row['outcome']['result'] == 'STOP_HIT'
    assert engine.snapshot(now_ms=NOW + 4000)['performance']['accuracy'] == 0
    assert engine.observe_verified_price(quote, now_ms=NOW + 4000)['duplicate']


def test_signal_expiration_persists_and_does_not_duplicate_notifications(engine):
    engine.configure({'expiry_ms': 1000})
    seed(engine)
    engine.maintain(now_ms=NOW + 4500)
    engine.maintain(now_ms=NOW + 5000)
    assert engine.history('signals')[0]['status'] == 'EXPIRED'
    assert len([row for row in engine.history('notifications') if row['type'] == 'SIGNAL_EXPIRED']) == 1


def test_restart_keeps_real_generated_history_but_invalidates_active_coverage(tmp_path):
    database = tmp_path / 'ISOLATED_RESTART.sqlite3'
    value = VisualSignalEngine(database, {'analysis_interval_ms': 1000})
    seed(value)
    value.close()
    restarted = VisualSignalEngine(database)
    try:
        assert restarted.history('signals')[0]['status'] == 'INVALIDATED'
        assert not restarted.snapshot()['sources']['heatcharting']['connected']
        assert restarted.history('audit')
    finally:
        restarted.close()


def test_delayed_ocr_enriches_missing_field_and_keeps_newer_dom_price(engine):
    engine.process(payload(price=100, timestamp=NOW, browser_generation=1), now_ms=NOW)
    engine.process(payload(price=101, timestamp=NOW + 1000, browser_generation=1,
                           text='Instrument: XAUUSD\nTimeframe: M1\nLast: 101'), now_ms=NOW + 1000)
    response = engine.process(payload(timestamp=NOW + 500, observation_id='LATE_OCR', method='SCREENSHOT_OCR', browser_generation=1,
                                      text='Instrument: XAUUSD\nTimeframe: M1\nLast: 100\nDelta: 55'), now_ms=NOW + 1500)
    assert response['accepted']
    observed = engine.latest['heatcharting']
    assert observed['observed_price'] == 101
    assert observed['fields']['delta']['value'] == 55
    assert observed['fields']['delta']['observed_at_ms'] == NOW + 500
    assert observed['fields']['price']['observed_at_ms'] == NOW + 1000


def test_recent_ocr_quote_survives_next_dom_capture_without_quote(engine):
    engine.process(payload(text='Instrument: XAUUSD\nTimeframe: M1', browser_generation=1), now_ms=NOW)
    engine.process(payload(timestamp=NOW + 500, method='SCREENSHOT_OCR', observation_id='OCR', browser_generation=1), now_ms=NOW + 1000)
    engine.process(payload(timestamp=NOW + 1000, text='Instrument: XAUUSD\nTimeframe: M1', browser_generation=1), now_ms=NOW + 1000)
    assert engine.latest['heatcharting']['observed_price'] == 100.1
    assert engine.sources['heatcharting']['last_price_change_ms'] == NOW + 500


def test_empty_ocr_unavailable_report_cannot_erase_good_dom_evidence(engine):
    engine.process(payload(), now_ms=NOW)
    engine.process(payload(timestamp=NOW + 500, observation_id='OCR_UNAVAILABLE', method='SCREENSHOT_OCR', state='UNAVAILABLE', text='', error_code='OCR_NOT_INSTALLED'), now_ms=NOW + 1000)
    assert engine.latest['heatcharting']['observed_price'] == 100.1
    assert engine.sources['heatcharting']['last_observation_ms'] == NOW
    assert engine.sources['heatcharting']['ocr_error_code'] == 'OCR_NOT_INSTALLED'


def test_old_browser_generation_ocr_cannot_enter_new_session(engine):
    engine.process(payload(browser_generation=2), now_ms=NOW)
    result = engine.process(payload(timestamp=NOW + 500, observation_id='OLD_OCR', method='SCREENSHOT_OCR', browser_generation=1), now_ms=NOW + 1000)
    assert not result['accepted'] and result['reason'] == 'RETIRED_BROWSER_GENERATION'


def test_hidden_dom_can_observe_changed_fields_without_claiming_raster(engine):
    engine.process(payload(state='HIDDEN', browser_visible=False, screenshot_available=False), now_ms=NOW)
    row = engine.snapshot(now_ms=NOW)['sources']['heatcharting']
    assert row['connected']
    assert row['capabilities']['dom_observation']['available']
    assert not row['capabilities']['visual_observation']['available']


def test_disconnection_and_reconnection_reset_sample_coverage(engine):
    seed(engine)
    engine.process(payload(timestamp=NOW + 4000, state='DISCONNECTED', text=''), now_ms=NOW + 4000)
    engine.process(payload(timestamp=NOW + 5000), now_ms=NOW + 5000)
    assert len(engine.samples['heatcharting']) == 1
    assert all(row['status'] == 'INVALIDATED' for row in engine.snapshot(now_ms=NOW + 5000)['signals'])


def test_configuration_validation_history_bounds_and_disabled_state(engine):
    with pytest.raises(ValueError):
        engine.configure({'min_confidence': 101})
    with pytest.raises(ValueError):
        engine.history('signals', limit=501)
    engine.configure({'enabled': False})
    seed(engine)
    snapshot = engine.snapshot(now_ms=NOW + 3000)
    assert not snapshot['signals'] and not snapshot['sources']['heatcharting']['connected']


def test_copied_heat_live_schema_flows_to_visual_state_without_waiving_other_source(engine):
    # Copied visible schema; this isolated parser replay is not live acceptance.
    header = 'Gold Spot / U.S. Dollar\n1m\nXAU\nTime price opportunity\nO\n3877.54\nH\n3877.54\nL\n3874.66\nC\n3875.00\nV 1.51K'
    event = payload(text='', source_context={'scope_status': 'SINGLE_CHART_LEGEND',
                    'chart_header_text': header, 'quote_text': '3875.00\nSELL\n0.01\n3875.01\nBUY', 'route_kind': 'chart'})
    engine.process(event, now_ms=NOW)
    snapshot = engine.snapshot(now_ms=NOW)
    row = snapshot['sources']['heatcharting']
    assert row['instrument'] == 'XAUUSD' and row['original_symbol'] == 'XAU'
    assert row['timeframe_context']['chart_timeframe'] == 'M1'
    assert row['instrument_description'] == 'Gold Spot / U.S. Dollar'
    assert row['connected'] and row['observed_price'] == 3875.01
    assert not snapshot['signals']
    assert 'MISSING_OR_STALE_TRADFYE' in snapshot['decisions'][0]['reasons']
    assert not row['capabilities']['numerical_feed']['available']


def test_copied_heat_hovered_bar_close_never_enters_price_sample_history(engine):
    header = 'Gold Spot / U.S. Dollar\n1m\nXAU\nO\n3877\nH\n3878\nL\n3874\nC\n3875\nV 1.51K'
    engine.process(payload(text=header), now_ms=NOW)
    assert not engine.samples['heatcharting']
    assert engine.snapshot(now_ms=NOW)['sources']['heatcharting']['status'] == 'WAITING_FOR_MARKET_CONTEXT'
