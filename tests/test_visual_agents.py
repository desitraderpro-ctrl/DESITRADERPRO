"""Isolated visible-text fixtures verify software rules, not live acceptance."""
import copy
import json

import pytest

from desitraderpro.institutional.visual_agents import (
    ConsensusAgent,
    LiquidityAgent,
    OrderFlowAgent,
    TrapAgent,
    create_agents,
    parse_visible,
)
from desitraderpro.institutional.visual_models import BrowserObservation, VisualConfig

NOW = 1794895200000


def observation(text='', **changes):
    return BrowserObservation(source='heatcharting', observation_id='ISOLATED_TEXT_FIXTURE',
                              observed_at_ms=NOW, method='DOM_VISIBLE_TEXT', state='READY', text=text, **changes)


def context(prices=None, extra=''):
    parsed = parse_visible(observation('Instrument: XAUUSD\nTimeframe: M1\nLast: 100.1\nSupport: 99.5\nResistance: 100\nLiquidity support: 99.8\nDelta: 20\nCVD: 30\nM5 trend: bullish\n' + extra))
    parsed.update(id='ISOLATED_FIXTURE', source='heatcharting', method='DOM_VISIBLE_TEXT')
    for name, value in parsed['fields'].items():
        value['evidence_key'] = 'hc-' + name
    second = copy.deepcopy(parsed)
    second.update(source='tradfye', id='INDEPENDENT_FIXTURE')
    for name, value in second['fields'].items():
        value['evidence_key'] = 'tf-' + name
    series = [{'price': price, 'timestamp_ms': NOW - (3 - index) * 1000, 'evidence_key': 'sample-' + str(index)}
              for index, price in enumerate(prices or [99.7, 99.8, 99.9, 100.1])]
    return {'now': NOW, 'config': VisualConfig(), 'observations': {'heatcharting': parsed, 'tradfye': second},
            'samples': {'heatcharting': series, 'tradfye': copy.deepcopy(series)},
            'fresh': {'heatcharting': True, 'tradfye': True}}


@pytest.mark.parametrize('text', ['Gold\nM1\n2450.0', 'XAUUSD\nM1 M5 M15\nBUY SELL\n2450.0', 'Instrument: GC\nTimeframe: M1\nLast: 2450'])
def test_unlabelled_or_unsupported_context_does_not_invent_quote_or_identity(text):
    row = parse_visible(observation(text))
    assert row['instrument'] is None or row['timeframe'] is None or row['observed_price'] is None
    assert 'vendor_signal' not in row['fields']


@pytest.mark.parametrize('text', ['Last: 123O.45', 'Price: 2.450,50', 'Last: 2400k', 'Last: -3'])
def test_ambiguous_ocr_numeric_formats_are_not_partially_parsed_as_prices(text):
    assert parse_visible(observation(text))['observed_price'] is None


def test_real_display_labels_are_preserved_as_visual_not_verified_exchange_data():
    row = parse_visible(observation('Symbol: XAUUSD\nTimeframe: M1\nLast: 2,450.50\nDelta: -12\nSignal: BUY'))
    assert row['instrument'] == 'XAUUSD'
    assert row['observed_price'] == 2450.5
    assert row['fields']['delta']['value'] == -12
    assert all(value['quality'] == 'VISUAL_OBSERVATION' for value in row['fields'].values())
    assert row['fields']['vendor_signal']['value'] == 'BUY'


@pytest.mark.parametrize('label,value,expected,scale', [
    ('Delta', '-2.4K', -2400, 1000),
    ('Cumulative Volume Delta', '1.2M', 1200000, 1000000),
    ('Cumulative Delta', '+1.5b', 1500000000, 1000000000),
    ('CVD', '0', 0, 1),
    ('Buy volume', '2.5 K', 2500, 1000),
    ('Sell volume', '1,200.5', 1200.5, 1),
    ('Volume', '1.2M', 1200000, 1000000),
    ('Bid liquidity', '3K', 3000, 1000),
    ('Ask liquidity', '4K', 4000, 1000),
])
@pytest.mark.parametrize('method', ['DOM_VISIBLE_TEXT', 'SCREENSHOT_OCR'])
def test_labelled_scaled_quantities_keep_visual_unit_and_execution_provenance(label, value, expected, scale, method):
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='SCALED_QUANTITY_FIXTURE',
                        observed_at_ms=NOW, method=method, state='READY',
                        text='Instrument: BTCUSDT\nTimeframe: M1\n' + label + ': ' + value))
    field_name = {'cumulative volume delta': 'cvd', 'cumulative delta': 'cvd'}.get(
        label.lower(), label.lower().replace(' ', '_'))
    item = row['fields'][field_name]
    assert item['value'] == expected and item['display_scale'] == scale
    assert item['provenance'] == item['display_text'] == label + ': ' + value
    assert item['quantity_unit'] == 'UNVERIFIED_DISPLAYED_UNIT'
    assert item['quality'] == 'VISUAL_OBSERVATION'
    assert not item['exchange_execution_volume_verified']
    assert row['observed_price'] is None


@pytest.mark.parametrize('text', ['Delta: 20%', 'Delta: -12 %', 'Delta: 2.4K%',
                                  'Delta percentage: 20', 'CVD: 12 %', 'Volume: 12%'])
def test_percentage_display_cannot_be_read_as_absolute_delta_or_volume(text):
    assert not parse_visible(observation(text))['fields']


def test_scaled_quantity_ambiguity_compares_expanded_values():
    same = parse_visible(observation('Delta: 2.4K\nDelta: 2400'))
    assert same['fields']['delta']['value'] == 2400
    conflicting = parse_visible(observation('Delta: 2.4K\nDelta: 2.5K'))
    assert 'delta' not in conflicting['fields']
    assert 'AMBIGUOUS_DELTA' in conflicting['quality_flags']


TRADFYE_PAUSED = ('SYNCING lag1228ms\nPAUSED—order book resyncing. The call below is from old data: '
                 'ignore it until the feed is live again.\nSignals paused: order book resyncing\n'
                 'Syncing order book…')


@pytest.mark.parametrize('headline,delta,cvd', [
    ('1m candle Δ -33.50 BTC CVD $6.63M POC64965.00', -33.5, 6630000),
    ('1m candle Δ -41.33 BTC CVD -$2.59M POC64965', -41.33, -2590000),
])
def test_observed_tradfye_headline_keeps_btc_delta_and_dollar_cvd_separate(headline, delta, cvd):
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='OBSERVED_HEADLINE_FIXTURE',
        observed_at_ms=NOW, method='DOM_VISIBLE_TEXT', state='READY', text=headline,
        instrument_labels=['BTC/USDT'], selected_timeframes=['M1'],
        source_context={'displayed_quantity_unit': 'USD'}))
    assert row['instrument'] == 'BTCUSDT' and row['timeframe'] == 'M1'
    assert row['fields']['delta']['value'] == delta and row['fields']['delta']['quantity_unit'] == 'BTC'
    assert row['fields']['cvd']['value'] == cvd and row['fields']['cvd']['quantity_unit'] == 'USD'
    assert row['fields']['poc']['value'] == 64965
    assert 'INCOMPATIBLE_DISPLAYED_DELTA_CVD_UNITS' in row['quality_flags']
    row.update(source='tradfye', id='UNIT_FIXTURE')
    for name, item in row['fields'].items():
        item['evidence_key'] = 'ISOLATED_HEADLINE_' + name
    ctx = context()
    ctx['observations'] = {'tradfye': row}
    ctx['fresh'] = {'tradfye': True}
    agent = OrderFlowAgent().evaluate(ctx)
    assert agent['available']
    assert agent['approved'] == (delta < 0 and cvd < 0)
    assert agent['bias'] == ('SELL' if delta < 0 and cvd < 0 else None)
    assert agent['details']['quantity_units'] == {'delta': 'BTC', 'cvd': 'USD', 'buy_volume': None, 'sell_volume': None}
    assert agent['details']['comparison'] == 'SEPARATE_DIRECTIONAL_SIGNS_ONLY_NO_NUMERICAL_SUM'


def test_observed_tradfye_historical_columns_keep_selected_notional_unit_and_percentages():
    text = ('Volume1.08M/695K/1.68M/2.45M\nDelta+424K/+461K/-1.41M/-2.18M\n'
            'Delta%+39%/+66%/-84%/-89%\nCumΔ+9.07M/+9.53M/+8.12M/+5.94M\n19:12 19:13 19:14 19:15')
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='OBSERVED_COLUMN_LABEL_FIXTURE',
        observed_at_ms=NOW, method='SCREENSHOT_OCR', state='READY', text=text,
        instrument_labels=['BTC/USDT'], selected_timeframes=['M1'], source_context={'displayed_quantity_unit': 'USD'}))
    columns = row['timeframe_context']['displayed_footprint_columns']
    assert [value['value'] for value in columns['columns']['delta']] == [424000, 461000, -1410000, -2180000]
    assert [value['value'] for value in columns['columns']['delta_percentage']] == [39, 66, -84, -89]
    assert all(value['quantity_unit'] == 'USD' for value in columns['columns']['cvd'])
    assert columns['displayed_time_labels'] == ['19:12', '19:13', '19:14', '19:15']
    assert not columns['source_timestamps_verified'] and not columns['exchange_execution_volume_verified']
    assert not any(name in row['fields'] for name in ('delta', 'cvd', 'volume'))


def test_equal_displayed_numbers_with_different_units_are_ambiguous():
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='DIFFERENT_UNIT_FIXTURE',
        observed_at_ms=NOW, method='DOM_VISIBLE_TEXT', state='READY', text='Delta: 1 BTC\nDelta: $1'))
    assert 'delta' not in row['fields'] and 'AMBIGUOUS_DELTA_UNITS' in row['quality_flags']


@pytest.mark.parametrize('text', [TRADFYE_PAUSED, 'SYNCING lag1228ms', 'Signals paused: order book resyncing', 'Syncing order book…'])
def test_observed_tradfye_pause_labels_block_feed_status_even_with_live_quote(text):
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='OBSERVED_PAUSE_FIXTURE',
        observed_at_ms=NOW, method='DOM_VISIBLE_TEXT', state='READY', text='Bid:64962\nAsk:64962.01\n' + text,
        instrument_labels=['BTC/USDT'], selected_timeframes=['M1']))
    assert row['observed_price'] == 64962.01
    assert row['vendor_feed']['status'] == 'PAUSED'
    assert 'VENDOR_FEED_PAUSED_OR_RESYNCING' in row['quality_flags']


def test_restored_tradfye_live_does_not_upgrade_vendor_wait_to_confirmed():
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='OBSERVED_LIVE_WAIT_FIXTURE',
        observed_at_ms=NOW, method='DOM_VISIBLE_TEXT', state='READY',
        text='LIVE\nSignal: WAIT\nLeaning sell—not confirmed\nMove to target0.13% too small',
        instrument_labels=['BTC/USDT'], selected_timeframes=['M1']))
    assert row['vendor_feed']['status'] == 'LIVE'
    assert row['fields']['vendor_signal']['value'] == 'WAIT'
    assert 'VENDOR_DECISION_UNCONFIRMED' in row['quality_flags']


def test_multiple_price_contexts_are_explicitly_ambiguous():
    row = parse_visible(observation('Instrument: XAUUSD\nTimeframe: M1\nPrice: 2400\nPrice: 2500'))
    assert row['observed_price'] is None
    assert 'AMBIGUOUS_PRICE' in row['quality_flags']


def test_watchlist_ticker_does_not_map_unlabelled_active_chart_to_xauusd():
    row = parse_visible(observation('Watchlist\nXAUUSD\nBTCUSDT\nTimeframe: M1\nPrice: 100000'))
    assert row['instrument'] is None


def test_main_btc_chart_cannot_borrow_xauusd_watchlist_identity():
    row = parse_visible(observation('Chart: BTCUSDT\nWatchlist\nXAUUSD\nTimeframe: M1\nPrice: 100000'))
    assert row['instrument'] == 'BTCUSDT'


def test_multiple_primary_chart_timeframes_cannot_borrow_m1_for_a_price():
    row = parse_visible(observation('Instrument: XAUUSD\nTimeframe: M1\nTimeframe: H1\nPrice: 2400'))
    assert row['timeframe'] is None
    selected = parse_visible(observation('Price: 2400', instrument_labels=['XAUUSD'], selected_timeframes=['M1', 'H1']))
    assert selected['timeframe'] is None


def test_tightly_paired_chart_title_and_selected_instrument_are_supported():
    assert parse_visible(observation('XAUUSD · M1\nLast: 2400'))['instrument'] == 'XAUUSD'
    assert parse_visible(observation('Last: 2400', instrument_labels=['XAUUSD'], selected_timeframes=['M1']))['timeframe'] == 'M1'


# Copied schema from the real 17 November live browser inspection, with prices
# varied in tests. These are parser fixtures, not a claim of live acceptance.
HEAT_LEGEND = 'Gold Spot / U.S. Dollar\n30m\nXAU\nTime price opportunity\nO\n3877.54\nH\n3877.54\nL\n3874.66\nC\n3875.00\n-2.54 (-0.07%)\nV 1.51K\n3875.00\nSELL\n0.01\n3875.01\nBUY'


def test_observed_heat_schema_preserves_original_symbol_and_spot_description():
    row = parse_visible(observation(HEAT_LEGEND))
    assert row['instrument'] == 'XAUUSD'
    assert row['original_symbol'] == 'XAU'
    assert row['instrument_description'] == 'Gold Spot / U.S. Dollar'
    assert row['mapping_basis'] == 'OBSERVED_HEATCHARTING_XAU_GOLD_SPOT_US_DOLLAR_LEGEND'
    assert row['timeframe'] == 'M30'
    assert row['fields']['bid']['value'] == 3875.00
    assert row['fields']['ask']['value'] == 3875.01
    assert row['observed_price_kind'] == 'ASK'
    assert 'vendor_signal' not in row['fields']


def test_heat_ocr_whitespace_layout_keeps_exact_legend_and_quote_requirements():
    row = parse_visible(BrowserObservation(source='heatcharting', observation_id='COPIED_OCR_LAYOUT_SCHEMA',
              observed_at_ms=NOW, method='SCREENSHOT_OCR', state='READY',
              text=HEAT_LEGEND.replace('\n', ' ')))
    assert row['instrument'] == 'XAUUSD'
    assert row['timeframe'] == 'M30'
    assert row['fields']['bid']['value'] == 3875
    assert row['fields']['ask']['value'] == 3875.01
    assert 'vendor_signal' not in row['fields']


def test_heat_chart_legend_frame_wins_over_available_toolbar_buttons():
    row = parse_visible(observation('XAU\n1m\n5m\n15m\n1h\n30m\n' + HEAT_LEGEND, selected_timeframes=['M1']))
    assert row['timeframe'] == 'M30'


def test_heat_ohlc_is_a_displayed_bar_reference_not_a_live_quote_or_full_bar():
    no_quotes = HEAT_LEGEND[:HEAT_LEGEND.index('\n3875.00\nSELL')]
    row = parse_visible(observation(no_quotes))
    assert row['fields']['bar_close']['value'] == 3875
    assert 'POSSIBLY_HOVERED' in row['fields']['bar_close']['coverage']
    assert row['observed_price'] is None
    assert 'price' not in row['fields']
    assert row['fields']['displayed_volume']['value'] == 1510
    assert row['fields']['displayed_volume']['quantity_unit'] == 'UNVERIFIED_DISPLAYED_UNIT'
    assert not row['fields']['displayed_volume']['exchange_execution_volume_verified']


def heat_panes():
    # Pane types/labels match the observed website; numbers are isolated fixtures.
    return [{'id': 'tpo', 'header_text': 'Gold Spot / U.S. Dollar\n30m\nXAU',
             'text': 'Gold Spot / U.S. Dollar\n30m\nXAU\nTime price opportunity\nO3867.64 H3870.00 L3860.00 C3862.00\nDelta: -20K'},
            {'id': 'footprint', 'header_text': 'Gold Spot / U.S. Dollar\n1m\nXAU',
             'text': 'Gold Spot / U.S. Dollar\n1m\nXAU\nVolume\nO3860.76 H3862.00 L3860.00 C3861.00\nVol20 25.95\nDelta: 2.4K\n171127/136203\nRecent trade coverage · Zoom in for bid×ask'},
            {'id': 'heatmap', 'header_text': 'Gold Spot / U.S. Dollar\n1m\nXAU',
             'text': 'Gold Spot / U.S. Dollar\n1m\nXAU\nLiquidity heatmap'}]


def test_real_heat_multi_pane_layout_preserves_frames_and_m1_aggregate_provenance():
    row = parse_visible(observation('Toolbar 1m\nUnscoped Delta: 999K', selected_timeframes=['M1', 'M30'],
        source_context={'scope_status': 'MULTI_CHART_LEGENDS', 'chart_panes': json.dumps(heat_panes())}))
    assert row['instrument'] == 'XAUUSD' and row['timeframe'] == 'M1'
    assert row['timeframes'] == ['M1', 'M30']
    panes = row['timeframe_context']['panes']
    assert [pane['timeframe'] for pane in panes] == ['M30', 'M1', 'M1']
    assert panes[0]['fields']['delta']['value'] == -20000
    assert row['fields']['delta']['value'] == 2400
    assert row['fields']['delta']['pane_id'] == 'footprint'
    indicator = row['fields']['displayed_volume_indicator']
    assert indicator['value'] == 25.95 and indicator['displayed_parameter'] == 20
    assert indicator['quantity_unit'] == 'UNVERIFIED_DISPLAYED_UNIT'
    assert not indicator['exchange_execution_volume_verified']
    assert row['observed_price'] is None
    assert 'FOOTPRINT_CELLS_UNVERIFIED' in row['quality_flags']
    assert 'DOM_DEPTH_UNVERIFIED' in row['quality_flags']
    assert not any(key in row['fields'] for key in ('footprint', 'executions', 'book'))


def test_scoped_multi_pane_ocr_does_not_borrow_dom_bar_values_or_tpo_delta():
    panes = heat_panes()
    panes[0]['ocr_text'] = '30m XAU Tim O3867.64 H3870.00 L3860.00 C3862.00\nDelta: -20K'
    panes[1]['ocr_text'] = '1m XAU Volu O3860.76 H3862.00 L3860.00 C3861.00\nVol20 25.95'
    panes[2]['ocr_text'] = '1m XAU\nLiquidity heatmap'
    row = parse_visible(BrowserObservation(source='heatcharting', observation_id='MULTI_PANE_OCR_FIXTURE',
        observed_at_ms=NOW, method='SCREENSHOT_OCR', state='READY', text='unscoped Delta: 999K',
        source_context={'scope_status': 'MULTI_CHART_LEGENDS', 'chart_panes': json.dumps(panes)}))
    assert row['timeframe'] == 'M1' and row['timeframes'] == ['M1', 'M30']
    assert 'delta' not in row['fields']
    assert row['fields']['bar_close']['value'] == 3861
    assert row['fields']['displayed_volume_indicator']['value'] == 25.95


def test_missing_ocr_pane_coordinates_never_borrow_whole_viewport_quantities():
    row = parse_visible(BrowserObservation(source='heatcharting', observation_id='UNSCOPED_PANE_OCR',
        observed_at_ms=NOW, method='SCREENSHOT_OCR', state='READY', text='Delta: 999K\nVol20 25.95',
        source_context={'scope_status': 'MULTI_CHART_LEGENDS', 'chart_panes': json.dumps(heat_panes())}))
    assert row['instrument'] == 'XAUUSD' and row['timeframe'] == 'M1'
    assert not row['fields']
    assert 'PANE_OCR_VALUES_UNAVAILABLE' in row['quality_flags']


def test_conflicting_m1_pane_bar_values_cannot_be_collapsed_into_one_bar():
    panes = heat_panes()
    panes[2]['text'] += '\nO3860.76 H3862.00 L3860.00 C3860.50'
    row = parse_visible(observation('', source_context={'chart_panes': json.dumps(panes)}))
    assert 'bar_close' not in row['fields']
    assert 'AMBIGUOUS_PRIMARY_PANE_BAR_CLOSE' in row['quality_flags']
    assert row['timeframe_context']['panes'][1]['fields']['bar_close']['value'] == 3861
    assert row['timeframe_context']['panes'][2]['fields']['bar_close']['value'] == 3860.5


def test_unrelated_sidebar_quote_labels_cannot_fill_missing_scoped_heat_quotes():
    header = HEAT_LEGEND[:HEAT_LEGEND.index('\n3875.00\nSELL')]
    row = parse_visible(observation(header + '\nSidebar\nBid: 999\nAsk: 1000',
              source_context={'scope_status': 'SINGLE_CHART_LEGEND', 'chart_header_text': header, 'quote_text': '', 'route_kind': 'chart'}))
    assert row['instrument'] == 'XAUUSD'
    assert row['observed_price'] is None
    assert 'bid' not in row['fields'] and 'ask' not in row['fields']


@pytest.mark.parametrize('text', ['Gold\n1m\nXAU\n3875\nSELL\n0.01\n3875.01\nBUY',
                                  'Gold Futures / U.S. Dollar\n1m\nXAU\n3875\nSELL\n0.01\n3875.01\nBUY',
                                  'Gold Spot / U.S. Dollar\n1m\nGC\n3875\nSELL\n0.01\n3875.01\nBUY'])
def test_generic_gold_xau_or_futures_do_not_borrow_the_spot_mapping(text):
    assert parse_visible(observation(text))['instrument'] is None


def test_scoped_heat_quote_buttons_support_no_spread_label_without_manufacturing_it():
    row = parse_visible(observation('', source_context={'scope_status': 'SINGLE_CHART_LEGEND',
              'chart_header_text': HEAT_LEGEND, 'quote_text': '3880.22\nSELL\n3880.25\nBUY', 'route_kind': 'chart'}))
    assert row['fields']['bid']['value'] == 3880.22
    assert row['fields']['ask']['value'] == 3880.25
    assert 'displayed_spread' not in row['fields']
    assert 'vendor_signal' not in row['fields']


def test_scoped_ambiguous_heat_chart_cannot_confirm_its_mapping():
    row = parse_visible(observation(HEAT_LEGEND, source_context={'scope_status': 'AMBIGUOUS'}))
    assert row['instrument'] is None
    assert 'AMBIGUOUS_SOURCE_CHART_CONTEXT' in row['quality_flags']


def test_trad_shared_frame_is_separate_from_profile_local_frame_and_empty_market():
    captured = 'Select market\n--\nbid\n--\nask\n--\nTimeframe\n1m\n5m\n15m\n30m\nProfile\nTimeframe: M30\nLOADING\nCVD\n--\nPOC\n--'
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='COPIED_LIVE_SCHEMA', observed_at_ms=NOW,
              method='DOM_VISIBLE_TEXT', state='READY', text=captured,
              source_context={'shared_timeframe_text': '1m', 'selected_market_text': 'Select market', 'route_kind': 'terminal'}))
    assert row['timeframe'] == 'M1'
    assert row['instrument'] is None and row['observed_price'] is None
    assert 'MARKET_NOT_SELECTED' in row['quality_flags']
    assert 'cvd' not in row['fields'] and 'poc' not in row['fields']


def test_trad_selected_non_gold_market_cannot_borrow_other_chart_identity():
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='SCOPED_NON_GOLD', observed_at_ms=NOW,
              method='DOM_VISIBLE_TEXT', state='READY', text='Instrument: XAUUSD\nTimeframe: M1\nLast: 2400',
              source_context={'selected_market_text': 'BTCUSDT', 'shared_timeframe_text': '1m'}))
    assert row['instrument'] is None
    assert row['original_symbol'] == 'BTCUSDT'


@pytest.mark.parametrize('price', [100.1, 64265.8])
def test_incompatible_source_prices_are_missing_evidence_not_compared_or_scored(price):
    ctx, rows = context(), {}
    ctx['observations']['tradfye']['instrument'] = None
    ctx['observations']['tradfye']['original_symbol'] = 'BTC'
    ctx['observations']['tradfye']['observed_price'] = price
    for agent in create_agents():
        kwargs = {'structure': rows['visual_structure']} if agent.key == 'visual_risk' else {'agents': rows} if agent.key == 'visual_consensus' else {}
        rows[agent.key] = agent.run(ctx, **kwargs)
    row = rows['visual_consensus']
    assert not row['approved']
    assert 'SOURCE_PRICE_CONFLICT' not in row['reasons']
    assert 'source_agreement' not in row['details']['available_evidence']
    assert 'source_agreement' in row['details']['missing_evidence']
    assert row['details']['source_comparison_status'] == 'UNAVAILABLE_INCOMPATIBLE_OR_STALE_CONTEXT'


def test_trad_dropdown_glyph_is_not_part_of_original_market_symbol():
    row = parse_visible(BrowserObservation(source='tradfye', observation_id='OBSERVED_CAPTION_SCHEMA', observed_at_ms=NOW,
              method='DOM_VISIBLE_TEXT', state='READY', text='',
              source_context={'selected_market_text': 'BTC\n▾', 'shared_timeframe_text': '1m'}))
    assert row['original_symbol'] == 'BTC'
    assert row['instrument'] is None and row['mapping_basis'] is None


def test_visible_source_context_rejects_unknown_or_oversized_keys():
    with pytest.raises(ValueError):
        observation(source_context={'private_state': 'never read'})
    with pytest.raises(ValueError):
        observation(source_context={'chart_header_text': 'x' * 8193})


def test_only_source_labelled_timezone_timestamp_is_a_source_time():
    assert parse_visible(observation('Clock: 2026-11-17T10:00:00Z'))['source_timestamp_ms'] is None
    assert parse_visible(observation('Source timestamp: 2026-11-17T10:00:00Z'))['source_timestamp_ms'] is not None
    assert parse_visible(observation('Source time: 10:00'))['source_timestamp_ms'] is None


def test_all_eleven_agents_evaluate_actual_context_and_derivation_types():
    ctx, rows = context(), {}
    agents = create_agents()
    for agent in agents:
        kwargs = {'structure': rows['visual_structure']} if agent.key == 'visual_risk' else {'agents': rows} if agent.key == 'visual_consensus' else {}
        rows[agent.key] = agent.run(ctx, **kwargs)
    assert len(rows) == 11
    assert rows['visual_structure']['details']['event'] == 'BREAKOUT'
    assert rows['visual_consensus']['approved']
    assert rows['visual_risk']['details']['position_size'] is None
    assert rows['visual_risk']['details']['type'] == 'SUGGESTED_TRADE_LEVELS'
    assert not rows['visual_orderflow']['details']['aggressor_side_verified']
    assert 'momentum' in rows['visual_consensus']['details']['correlated_evidence_not_counted']


def test_missing_dom_quantities_and_support_do_not_become_real_liquidity():
    ctx = context()
    ctx['observations']['heatcharting']['fields'].pop('liquidity_support')
    row = LiquidityAgent().run(ctx)
    assert not row['available']
    assert not row['details']['genuine_order_book']


def test_conflicting_delta_and_cvd_are_explicitly_rejected_evidence():
    ctx = context()
    ctx['observations']['heatcharting']['fields']['cvd']['value'] = -30
    row = OrderFlowAgent().run(ctx)
    assert row['available'] and not row['approved']
    assert 'CONFLICTING_DISPLAYED_ORDERFLOW' in row['reasons']


def test_supported_failed_breakout_is_a_potential_trap_not_verified_execution():
    ctx = context([99.8, 100.1, 100.2, 99.9])
    row = TrapAgent().run(ctx)
    assert row['bias'] == 'SELL'
    assert row['details']['event'] == 'POTENTIAL_BULL_TRAP'
    assert not row['details']['confirmed_execution_trap']


def test_consensus_rechecks_missing_sources_even_when_other_agents_claim_approved():
    ctx = context()
    ctx['observations'].pop('tradfye')
    row = ConsensusAgent().run(ctx, agents={'visual_structure': {'approved': True, 'bias': 'BUY'},
                                          'visual_risk': {'approved': True, 'bias': 'BUY'}})
    assert not row['approved'] and row['details']['direction'] == 'WAIT'
    assert 'MISSING_OR_STALE_TRADFYE' in row['reasons']


def test_agent_failure_is_contained_with_independent_health(monkeypatch):
    agent = LiquidityAgent()
    def fail(_ctx, **kwargs):
        raise RuntimeError('sensitive browser text is never logged')
    monkeypatch.setattr(agent, 'evaluate', fail)
    row = agent.run(context())
    assert row['status'] == 'ERROR' and row['errors'] == 1
    assert not row['approved']
    assert OrderFlowAgent().run(context())['status'] == 'RUNNING'


@pytest.mark.parametrize('config', [{'min_confidence': -1}, {'observation_interval_ms': 10}, {'weights': {'structure': 100}}, {'minimum_samples': 1}])
def test_invalid_configuration_is_rejected(config):
    with pytest.raises(ValueError):
        VisualConfig.model_validate(config)
