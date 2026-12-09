"""Deterministic calculation fixtures; these events never enter a live feed."""
from collections import deque
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from desitraderpro.institutional.calculations import (
    ExecutionFlow,
    LiquidityIntelligence,
    absorption,
    diagonal_imbalances,
    exhaustion,
    session_key,
    structure,
)
from desitraderpro.institutional.models import Instrument, MarketEvent, SignalConfig


def instrument(**changes):
    return Instrument.model_validate({'symbol': 'XAUUSD', 'canonical_symbol': 'XAUUSD',
        'provider': 'TEST_REPLAY', 'instrument_type': 'SPOT_GOLD', 'tick_size': .01,
        'precision': 2, 'quantity_unit': 'TEST_EXECUTIONS', **changes})


def event(ms=1794873600000, sequence=1, kind='trade', **changes):
    quality = {'trade': 'VERIFIED_EXECUTION', 'quote': 'VERIFIED_QUOTE',
               'book': 'VERIFIED_BOOK', 'reference': 'VERIFIED_REFERENCE'}[kind]
    payload = {'price': 100., 'quantity': 10., 'side': 'BUY'} if kind == 'trade' else {}
    return MarketEvent.model_validate({'source': 'heatcharting', 'session_id': 'test-replay',
        'event_id': str(sequence), 'sequence': sequence, 'instrument': instrument(),
        'timestamp': datetime.fromtimestamp(ms / 1000, timezone.utc), 'kind': kind,
        'quality': quality, **payload, **changes})


def row(minute, price=100., buy=1., sell=1., session='test'):
    return {'minute': minute, 'session': session, 'open': price, 'close': price,
            'high': price + 1, 'low': price - 1, 'buy': buy, 'sell': sell, 'cvd': buy - sell,
            'levels': {}, 'executions': 2}


def test_diagonal_not_same_level_and_zero_side_observations():
    cfg = SignalConfig()
    levels = {100: {'buy': 100, 'sell': 10}, 101: {'buy': 30, 'sell': 1},
              102: {'buy': 3, 'sell': 0}, 103: {'buy': 1, 'sell': 0}}
    result = diagonal_imbalances(levels, cfg)
    assert result['buy_stack'] == 3
    assert result['sell_stack'] == 0
    assert result['comparisons'][0]['ask_volume'] == 30
    assert result['comparisons'][0]['bid_volume'] == 10
    assert not diagonal_imbalances({100: levels[100], 102: levels[102]}, cfg)['available']


def test_diagonal_sell_stack_and_minimum_volume():
    cfg = SignalConfig(minimum_level_volume=2)
    levels = {100: {'buy': 1, 'sell': 9}, 101: {'buy': 3, 'sell': 9},
              102: {'buy': 3, 'sell': 9}, 103: {'buy': 3, 'sell': 0}}
    assert diagonal_imbalances(levels, cfg)['sell_stack'] == 3
    assert diagonal_imbalances({1: {'sell': 0, 'buy': 0}, 2: {'sell': 0, 'buy': 1}}, cfg)['buy_stack'] == 0


def test_delta_percentage_profile_and_session_reset():
    cfg = SignalConfig()
    flow = ExecutionFlow(cfg, instrument())
    stamp = 1794873600000
    flow.add(event(stamp, quantity=30), stamp)
    flow.add(event(stamp + 1, 2, side='SELL', quantity=10), stamp + 1)
    snap = flow.snapshot()
    assert snap['delta'] == snap['session_cvd'] == 20
    assert snap['delta_percentage'] == 50
    assert snap['profile']['poc'] == 100
    assert snap['profile']['vwap'] == 100
    assert snap['session_coverage'] == 'OBSERVED_SINCE_FIRST_EVENT'
    next_day = stamp + 86400000
    flow.add(event(next_day, 3, side='SELL', quantity=7, price=101), next_day)
    snap = flow.snapshot()
    assert snap['session_cvd'] == -7
    assert snap['rolling_delta'] == -7
    assert snap['delta_acceleration'] is None
    assert snap['profile']['poc'] == 101


def test_rolling_window_is_minutes_and_no_empty_bars_fabricated():
    flow = ExecutionFlow(SignalConfig(), instrument())
    stamp = 1794873600000
    for sequence, minute in enumerate([0, 1, 8], 1):
        flow.add(event(stamp + minute * 60000, sequence, quantity=sequence), stamp + minute * 60000)
    assert len(flow.bars) == 3
    assert flow.snapshot()['rolling_delta'] == 3
    assert flow.snapshot()['rolling_observed_bars'] == 1


def test_cvd_divergence_uses_actual_m1_separation():
    flow = ExecutionFlow(SignalConfig(), instrument())
    stamp = 1794873600000
    flow.add(event(stamp, side='SELL', quantity=20), stamp)
    for minute in (1, 2, 3):
        t = stamp + minute * 60000
        flow.add(event(t, minute + 1, price=101, quantity=20), t)
    t = stamp + 4 * 60000
    flow.add(event(t, 5, price=99, side='SELL', quantity=1), t)
    assert flow.snapshot()['bullish_divergence']
    assert not flow.snapshot()['bearish_divergence']
    t = stamp + 20 * 60000
    flow.add(event(t, 6, price=98, side='SELL', quantity=1), t)
    assert not flow.snapshot()['bullish_divergence']


def test_time_of_day_baseline_needs_twenty_completed_comparable_bars():
    flow = ExecutionFlow(SignalConfig(), instrument())
    stamp = 1794873600000
    for minute in range(20):
        t = stamp + minute * 60000
        flow.add(event(t, minute + 1, quantity=minute + 1), t)
    assert not flow.snapshot()['baseline']['available']
    t = stamp + 20 * 60000
    flow.add(event(t, 21), t)
    baseline = flow.snapshot()['baseline']
    assert baseline['available'] and baseline['bars'] == 20
    assert baseline['volume'] == 10.5
    t = stamp + 60 * 60000
    flow.add(event(t, 22), t)
    assert not flow.snapshot()['baseline']['available']


def test_session_reset_timezone_and_dst():
    cfg = SignalConfig(session_timezone='America/New_York', session_reset_hour=17)
    before = int(datetime(2026, 11, 17, 21, 59, tzinfo=timezone.utc).timestamp() * 1000)
    after = before + 60000
    assert session_key(before, cfg).startswith('2026-11-16T17:00:00-05:00')
    assert session_key(after, cfg).startswith('2026-11-17T17:00:00-05:00')


def test_flow_rejects_out_of_order_and_nonexecutions_without_mutation():
    flow = ExecutionFlow(SignalConfig(), instrument())
    stamp = 1794873600000
    flow.add(event(stamp), stamp)
    with pytest.raises(ValueError, match='Out-of-order'):
        flow.add(event(stamp - 1, 2), stamp - 1)
    with pytest.raises(ValueError, match='Authoritative'):
        flow.add(event(stamp + 1, 3, 'quote', bid=100, ask=100.01), stamp + 1)
    assert flow.volume == 10


def test_profile_and_bar_level_limits_reject_whole_event():
    cfg = SignalConfig(max_profile_levels=16, max_bar_levels=4)
    flow = ExecutionFlow(cfg, instrument())
    stamp = 1794873600000
    for sequence in range(1, 5):
        flow.add(event(stamp + sequence, sequence, price=100 + sequence / 100), stamp + sequence)
    with pytest.raises(ValueError, match='Footprint level limit'):
        flow.add(event(stamp + 5, 5, price=100.05), stamp + 5)
    assert flow.volume == 40
    for sequence in range(5, 17):
        t = stamp + sequence * 60000
        flow.add(event(t, sequence, price=100 + sequence / 100), t)
    with pytest.raises(ValueError, match='profile level limit'):
        t = stamp + 17 * 60000
        flow.add(event(t, 17, price=100.17), t)
    assert len(flow.profile) == 16


def test_retained_footprint_cell_memory_is_bounded():
    cfg = SignalConfig(max_retained_cells=64)
    flow = ExecutionFlow(cfg, instrument())
    stamp = 1794873600000
    for minute in range(100):
        t = stamp + minute * 60000
        flow.add(event(t, minute + 1), t)
    assert flow.retained_cells == len(flow.bars) == 64


def book_event(stamp, sequence, bid_quantity=10., ask_quantity=10.):
    return event(stamp, sequence, 'book', levels=[
        {'side': 'BID', 'price': 100, 'quantity': bid_quantity},
        {'side': 'ASK', 'price': 100.01, 'quantity': ask_quantity}])


def test_dom_sequence_matches_same_timestamp_execution_only_once():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    dom.execution(event(t, 2, side='SELL', price=100, quantity=5), t)
    dom.book(book_event(t, 3), t)
    snapshot = dom.snapshot(t)
    assert snapshot['replenishments'][0]['executed'] == 5
    assert snapshot['replenishments'][0]['replenished'] == 5
    dom.book(book_event(t, 4), t)
    assert len(dom.snapshot(t)['replenishments']) == 1
    assert dom.snapshot(t)['cancellations'] is None


def test_dom_increase_without_execution_is_not_replenishment():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    dom.book(book_event(t + 1, 2, bid_quantity=100), t + 1)
    snapshot = dom.snapshot(t + 1)
    assert not snapshot['replenishments']
    assert snapshot['changes'][0]['classification'] == 'NET_CHANGE_NOT_ORDER_ID_CLASSIFIED'
    assert snapshot['iceberg'] == 'NOT_CONFIRMED'
    assert not dom.snapshot(t + 3000)['available']


def test_dom_potential_iceberg_requires_repeated_executions():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    for i in range(3):
        dom.execution(event(t + i + 1, 2 + i * 2, side='SELL', quantity=10), t + i + 1)
        dom.book(book_event(t + i + 1, 3 + i * 2), t + i + 1)
    assert dom.snapshot(t + 4)['iceberg'] == 'POTENTIAL_ICEBERG_INFERENCE'
    with pytest.raises(ValueError, match='Out-of-order'):
        dom.book(book_event(t, 1), t)


def test_dom_execution_buffer_loss_never_confirms_replenishment():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    dom.executions = deque(maxlen=2)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    for seq in range(2, 5):
        dom.execution(event(t + seq, seq, side='SELL', quantity=10), t + seq)
    dom.book(book_event(t + 5, 5), t + 5)
    assert not dom.snapshot(t + 5)['replenishments']


@pytest.mark.parametrize('bias', ['bullish', 'bearish'])
def test_structure_sweep_and_response_for_both_directions(bias):
    bars = [row(i, price=100 + i / 10) for i in range(3)]
    current = row(3)
    current.update(low=98, high=102, close=101 if bias == 'bullish' else 99)
    bars.append(current)
    market = structure({'available': True}, bars, {'support': 99, 'resistance': 101}, .01)
    assert market[bias + '_sweep']
    assert market['bullish_reclaim' if bias == 'bullish' else 'bearish_breakdown']
    bars[0]['session'] = 'old'
    assert not structure({'available': True}, bars, {}, .01)['available']


def absorption_case(bias, response=True):
    bullish = bias == 'bullish'
    previous = [row(i, buy=10, sell=10) for i in range(20)]
    bar = row(20, buy=10 if bullish else 100, sell=100 if bullish else 10)
    bar.update(low=99, high=101, close=100.2 if bullish else 99.8,
               sell_first=99.02, sell_low=99, buy_first=100.98, buy_high=101,
               levels={9900: {'buy': 0, 'sell': 100}, 10100: {'buy': 100, 'sell': 0}})
    flow = {'available': True, 'bar': bar, 'tick_size': .01,
            'baseline': {'available': True, 'volume': 20},
            'bullish_divergence': bullish, 'bearish_divergence': not bullish}
    market = {'available': True, 'reference_low': 99, 'reference_high': 101,
              'bullish_sweep': bullish, 'bearish_sweep': not bullish,
              'bullish_reclaim': response and bullish, 'bearish_breakdown': response and not bullish}
    return flow, market, previous


@pytest.mark.parametrize('bias', ['bullish', 'bearish'])
def test_absorption_requires_extreme_aggression_and_price_response(bias):
    flow, market, previous = absorption_case(bias)
    snapshot = absorption(flow, market, previous)[bias]
    assert snapshot['score'] == 14
    assert snapshot['confirmed_price_response']
    assert snapshot['aggression_at_extreme'] == 100
    market['bullish_reclaim' if bias == 'bullish' else 'bearish_breakdown'] = False
    assert not absorption(flow, market, previous)[bias]['confirmed_price_response']
    flow['bar']['levels'] = {}
    snapshot = absorption(flow, market, previous)[bias]
    assert snapshot['components']['aggression_at_extreme'] == 0
    assert snapshot['components']['low_progress'] == 0


def test_high_volume_and_missing_baseline_cannot_confirm_absorption():
    flow, market, previous = absorption_case('bullish', response=False)
    flow['bullish_divergence'] = False
    market['bullish_sweep'] = False
    flow['bar']['levels'] = {}
    previous = [row(i, price=110) for i in range(20)]
    assert absorption(flow, market, previous)['bullish']['score'] == 2
    flow['baseline']['available'] = False
    assert not absorption(flow, market, previous)['available']


@pytest.mark.parametrize('bias', ['bullish', 'bearish'])
def test_exhaustion_is_diminished_aggression_with_rejected_extreme(bias):
    flow, market, previous = absorption_case(bias)
    side = 'sell' if bias == 'bullish' else 'buy'
    previous[-1][side] = 100
    flow['bar'][side] = 20
    result = exhaustion(flow, market, previous)[bias]
    assert result['candidate'] and result['confirmed_price_response']
    assert result['classification'] == 'RESEARCH_EXHAUSTION_WITH_PRICE_RESPONSE'
    flow['bar'][side] = 75
    assert not exhaustion(flow, market, previous)[bias]['candidate']


@pytest.mark.parametrize('changes', [
    {'price': float('nan')}, {'quantity': float('inf')}, {'timestamp': datetime(2026, 1, 1)},
    {'price': 100.005}, {'instrument': instrument(tick_size=.1, precision=1), 'price': 100.01},
    {'bid': 100}, {'references': {'support': 100}}, {'quality': 'VERIFIED_QUOTE'},
])
def test_invalid_execution_payload_rejected(changes):
    with pytest.raises(ValidationError):
        event(**changes)


def test_precision_artifacts_are_normalized_without_changing_tick_grid():
    value = event(price=100.01999999999999)
    assert value.price == 100.02


@pytest.mark.parametrize('symbol', ['BTC/USDT', 'XAUT/USDT', 'PAXGUSDT', 'GC', 'MGC'])
def test_unrelated_instruments_cannot_be_renamed_xauusd(symbol):
    with pytest.raises(ValidationError):
        instrument(symbol=symbol)


def test_invalid_timezone_and_reference_values_are_validation_errors():
    with pytest.raises(ValidationError):
        SignalConfig(session_timezone='Not/AZone')
    with pytest.raises(ValidationError):
        event(kind='reference', references={'support': float('nan')})
    with pytest.raises(ValidationError):
        instrument(tick_size=.001, precision=2)


def test_rebound_delta_cannot_manufacture_swing_cvd_divergence():
    flow = ExecutionFlow(SignalConfig(), instrument())
    t = 1794873600000
    flow.add(event(t, 1, side='SELL', quantity=20), t)
    for minute in (1, 2, 3):
        stamp = t + minute * 60000
        flow.add(event(stamp, minute + 1, price=101, quantity=20), stamp)
    stamp = t + 4 * 60000
    flow.add(event(stamp, 5, price=99, side='SELL', quantity=100), stamp)
    flow.add(event(stamp + 1, 6, price=101, quantity=100), stamp + 1)
    snap = flow.snapshot()
    assert snap['bar']['cvd'] > flow.bars[0]['cvd']
    assert snap['bar']['low_cvd'] < flow.bars[0]['low_cvd']
    assert not snap['bullish_divergence']


def test_dom_stale_previous_book_cannot_confirm_replenishment():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    dom.execution(event(t + 3000, 2, side='SELL', quantity=5), t + 3000)
    dom.book(book_event(t + 3001, 3), t + 3001)
    assert not dom.snapshot(t + 3001)['replenishments']


def test_removed_dom_level_is_net_removal_and_loses_replenishment_evidence():
    dom = LiquidityIntelligence(SignalConfig(), .01)
    t = 1794873600000
    dom.book(book_event(t, 1), t)
    dom.execution(event(t + 1, 2, side='SELL', quantity=5), t + 1)
    dom.book(book_event(t + 2, 3), t + 2)
    assert dom.snapshot(t + 2)['replenishments']
    replacement = event(t + 3, 4, 'book', levels=[
        {'side': 'BID', 'price': 99.99, 'quantity': 10},
        {'side': 'ASK', 'price': 100.01, 'quantity': 10}])
    dom.book(replacement, t + 3)
    snap = dom.snapshot(t + 3)
    assert not snap['replenishments']
    removal = next(change for change in snap['changes'] if change['price'] == 100)
    assert removal['net_change'] == -10
    assert removal['cancellations'] is None
    assert removal['classification'] == 'NET_REMOVAL_NOT_ORDER_ID_CLASSIFIED'


def test_structure_requires_contiguous_observed_minutes_and_exposes_swing_break():
    bars = [row(i, price=100 + i / 10) for i in range(3)]
    current = row(3, price=102)
    bars.append(current)
    market = structure({'available': True}, bars, {}, .01)
    assert market['bullish_swing_break']
    assert not market['bearish_swing_break']
    bars[0]['minute'] = -10
    assert not structure({'available': True}, bars, {}, .01)['available']


def test_absorption_does_not_count_prior_session_failed_attempts():
    flow, market, previous = absorption_case('bullish')
    for prior in previous:
        prior['session'] = 'old'
    result = absorption(flow, market, previous)['bullish']
    assert result['components']['repeated_failed_attempts'] == 0
    assert result['components']['low_progress'] == 0


def test_exhaustion_cannot_compare_nonadjacent_minutes():
    flow, market, previous = absorption_case('bullish')
    previous[-1]['sell'] = 100
    flow['bar']['sell'] = 20
    previous[-1]['minute'] = 10
    assert not exhaustion(flow, market, previous)['available']


def test_developing_volume_never_enters_completed_baseline_before_next_minute():
    flow = ExecutionFlow(SignalConfig(), instrument())
    t = 1794873600000
    for minute in range(21):
        stamp = t + minute * 60000
        flow.add(event(stamp, minute + 1, quantity=10), stamp)
    assert flow.snapshot()['baseline']['volume'] == 10
    stamp = t + 20 * 60000 + 1
    flow.add(event(stamp, 22, quantity=90), stamp)
    assert flow.snapshot()['baseline']['volume'] == 10
    stamp = t + 21 * 60000
    flow.add(event(stamp, 23, quantity=1), stamp)
    assert flow.snapshot()['baseline']['volume'] == 14.5
