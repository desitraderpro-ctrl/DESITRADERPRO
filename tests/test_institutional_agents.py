"""Synthetic agent fixtures; never connected to a vendor or live account."""
import copy
from datetime import datetime, timezone

import pytest

from desitraderpro.institutional.agents import (
    AbsorptionExhaustionAgent,
    DeltaCVDAnalysisAgent,
    DOMLiquidityIntelligenceAgent,
    FinalInstitutionalDecisionAgent,
    FootprintIntelligenceAgent,
    MarketDataCaptureAgent,
    MarketStructureSweepAgent,
    MasterSignalController,
    MultiSourceDataValidationAgent,
    SignalFilteringAgent,
    VolumeProfileAuctionAgent,
)
from desitraderpro.institutional.models import Instrument, MarketEvent, SignalConfig

NOW = 1794873600000


def context(**changes):
    instrument = Instrument.model_validate({'symbol': 'XAUUSD', 'canonical_symbol': 'XAUUSD',
        'provider': 'ISOLATED_AGENT_FIXTURE', 'instrument_type': 'SPOT_GOLD', 'tick_size': .01,
        'precision': 2, 'quantity_unit': 'TEST_EXECUTIONS'})
    event = MarketEvent.model_validate({'source': 'heatcharting', 'session_id': 'TEST_STREAM',
        'event_id': 'TEST_EVENT', 'sequence': 1, 'instrument': instrument,
        'timestamp': datetime.fromtimestamp(NOW / 1000, timezone.utc), 'kind': 'trade',
        'quality': 'VERIFIED_EXECUTION', 'price': 100.04, 'quantity': 1, 'side': 'BUY'})
    levels = {10000: {'buy': 0, 'sell': 1}, 10001: {'buy': 10, 'sell': 1},
              10002: {'buy': 10, 'sell': 1}, 10003: {'buy': 10, 'sell': 1}}
    flow = {'available': True, 'timestamp_ms': NOW, 'tick_size': .01, 'session': 'TEST_SESSION',
        'session_coverage': 'OBSERVED_SINCE_FIRST_EVENT', 'delta': 35, 'rolling_delta': 35,
        'session_cvd': 100, 'bullish_divergence': True, 'bearish_divergence': False,
        'negative_weakening': True, 'positive_weakening': False, 'delta_acceleration': 10,
        'bar': {'minute': NOW // 60000, 'session': 'TEST_SESSION', 'open': 100, 'close': 100.04,
                'high': 100.04, 'low': 99.99, 'buy': 40, 'sell': 5, 'executions': 30, 'levels': levels},
        'baseline': {'available': True, 'bars': 20, 'volume': 10, 'absolute_delta': 2},
        'profile': {'poc': 100.01, 'vah': 100.03, 'val': 100., 'vwap': 100.005,
                    'hvn': [100.02], 'lvn': [99.99], 'coverage': 'OBSERVED_EXECUTIONS'}}
    market = {'available': True, 'bullish_swing_break': True, 'bearish_swing_break': False,
              'bullish_reclaim': True, 'bearish_breakdown': False, 'bullish_sweep': True,
              'bearish_sweep': False, 'reference_low': 99.99, 'reference_high': 100.05,
              'displacement_ticks': 4, 'sweep_low': 99.99, 'sweep_high': 100.04}
    components = {'volume_above_baseline': 2, 'aggression_at_extreme': 2, 'low_progress': 3,
                  'repeated_failed_attempts': 2, 'delta_divergence': 2, 'structural_response': 3}
    absorbed = {'available': True, 'bullish': {'score': 14, 'components': components,
                                             'confirmed_price_response': True},
                'bearish': {'score': 0, 'components': {}, 'confirmed_price_response': False}}
    dom = {'available': True, 'timestamp_ms': NOW, 'bids': [[99.99, 30], [99.98, 10]],
           'asks': [[100.05, 10], [100.06, 10]], 'bid_quantity': 40, 'ask_quantity': 20,
           'imbalance': 1 / 3, 'persistent_levels': [], 'iceberg': 'NOT_CONFIRMED',
           'replenishments': [{'side': 'BID', 'price': 99.99, 'executed': 10,
                               'replenished': 10, 'timestamp_ms': NOW}],
           'changes': [{'side': 'ASK', 'price': 100.05, 'net_change': -10, 'cancellations': None}]}
    source_state = {'gap': False, 'quote': (100.03, 100.04), 'quote_ms': NOW, 'last_ms': NOW,
                    'fields': {'quote': NOW, 'trade': NOW, 'book': NOW}}
    return {'event': event, 'now': NOW, 'config': SignalConfig(), 'flow': flow, 'market': market,
            'absorption': absorbed, 'exhaustion': {'available': False}, 'dom': dom,
            'source_state': source_state, 'sources': [], 'references': {'support': 99.99},
            'quote_synchronized': True,
            'agent_results': {key: {'available': True, 'approved': True, 'bias': 'BUY' if key != 'validation' else None,
                                     'status': 'RUNNING'}
                              for key in ('footprint', 'delta', 'absorption', 'dom', 'structure', 'validation')},
            **changes}


def candidate(**changes):
    return {'id': 'TEST_SIGNAL', 'bias': 'BUY', 'tier': 'A', 'confidence': 80,
            'activity': True, 'required': True, 'entry': 100.04, 'stop': 99.98,
            'targets': [{'price': 100.1, 'basis': 'TEST_REFERENCE'},
                        {'price': 100.2, 'basis': 'TEST_REFERENCE_2'}],
            'quote_fresh': True, 'trade_fresh': True, 'source_sync': True, 'duplicate': False,
            'confirms': dict.fromkeys(('footprint', 'delta', 'absorption', 'dom', 'structure'), True),
            'availability': dict.fromkeys(('footprint', 'delta', 'absorption', 'dom', 'structure'), True),
            'tier_conditions': {'A': {'liquidity_event': True, 'absorption': True, 'delta': True,
                                      'footprint': True, 'price': True, 'dom_required': False, 'dom': True}},
            **changes}


def test_capture_preserves_original_identity_and_distinguishes_duplicate():
    ctx = context()
    capture = MarketDataCaptureAgent()
    result = capture.run(ctx, accepted=True, reason=None)
    assert result['approved'] and result['details']['sequence'] == 1
    assert result['details']['source_timestamp'] == ctx['event'].timestamp.isoformat()
    repeated = capture.run(ctx, accepted=True, reason=None, duplicate=True)
    assert repeated['available'] and not repeated['approved']
    assert repeated['reasons'] == ['DUPLICATE_ACKNOWLEDGED']


@pytest.mark.parametrize('missing', ['footprint', 'delta', 'structure'])
def test_strict_tier_b_score_never_substitutes_for_missing_mandatory_agent(missing):
    ctx = context(strict_source_routing=True)
    ctx['agent_results'][missing].update(available=False, approved=False, status='WAITING')
    proposal = candidate(tier='B', confidence=100, tier_conditions={'B': dict.fromkeys(
        ('displacement', 'stacked', 'delta_expansion', 'structure', 'volume'), True)})
    filtered = SignalFilteringAgent().run(ctx, candidate=proposal)
    assert not filtered['approved']
    assert 'MISSING_MANDATORY_AGENT_EVIDENCE:' + missing in filtered['reasons']
    decision = FinalInstitutionalDecisionAgent().run(ctx, candidate=proposal, filter_result=filtered)
    assert not decision['approved']


@pytest.mark.parametrize('missing', ['displacement', 'stacked', 'delta_expansion', 'structure', 'volume'])
def test_strict_tier_b_requires_every_mandatory_condition_even_with_high_score(missing):
    ctx = context(strict_source_routing=True)
    conditions = dict.fromkeys(('displacement', 'stacked', 'delta_expansion', 'structure', 'volume'), True)
    conditions[missing] = False
    proposal = candidate(tier='B', confidence=100, tier_conditions={'B': conditions})
    filtered = SignalFilteringAgent().run(ctx, candidate=proposal)
    decision = FinalInstitutionalDecisionAgent().run(ctx, candidate=proposal, filter_result=filtered)
    assert not decision['approved']
    assert 'MANDATORY_TIER_CONDITION_MISSING:' + missing in decision['reasons']


def test_footprint_recomputes_diagonal_from_execution_bins():
    ctx = context()
    ctx['flow']['footprint'] = {'buy_stack': 999}  # A forged cache cannot override raw bins.
    result = FootprintIntelligenceAgent().run(ctx)
    assert result['approved'] and result['bias'] == 'BUY'
    assert result['details']['footprint']['buy_stack'] == 3
    assert result['details']['initiative_buying']


def test_delta_independently_checks_arithmetic_and_estimate_separation():
    ctx = context()
    agent = DeltaCVDAnalysisAgent()
    result = agent.run(ctx)
    assert result['details']['delta'] == 35
    assert result['details']['delta_percentage'] == pytest.approx(35 / 45 * 100)
    assert result['details']['estimated_tick_delta'] is None
    ctx['flow']['delta'] = 36
    rejected = agent.run(ctx)
    assert not rejected['approved']
    assert rejected['reasons'] == ['BAR_DELTA_INCONSISTENT_WITH_EXECUTIONS']


@pytest.mark.parametrize('agent_class', [FootprintIntelligenceAgent, DeltaCVDAnalysisAgent,
    AbsorptionExhaustionAgent, VolumeProfileAuctionAgent, MarketStructureSweepAgent])
def test_execution_agents_wait_when_data_unavailable_or_stale(agent_class):
    ctx = context()
    ctx['flow']['timestamp_ms'] = NOW - 3000
    result = agent_class().run(ctx)
    assert result['status'] == 'WAITING' and not result['approved'] and not result['available']


def test_absorption_cannot_confirm_volume_alone_or_false_stated_score():
    ctx = context()
    agent = AbsorptionExhaustionAgent()
    assert agent.run(ctx)['approved']
    ctx['absorption']['bullish']['components'] = {'volume_above_baseline': 2}
    result = agent.run(ctx)
    assert not result['approved']  # The supplied score remains 14, but is not trusted.
    ctx['absorption']['bullish']['components']['aggression_at_extreme'] = 2
    ctx['market']['bullish_swing_break'] = False
    assert not agent.run(ctx)['approved']


def test_dom_execution_matching_response_and_cancellation_limits():
    ctx = context()
    agent = DOMLiquidityIntelligenceAgent()
    result = agent.run(ctx)
    assert result['approved'] and result['bias'] == 'BUY'
    assert result['details']['cancellations'] is None
    assert result['details']['dom']['replenishments'][0]['executed'] == 10
    ctx['dom']['replenishments'][0]['executed'] = 0
    assert not agent.run(ctx)['approved']
    ctx['dom']['timestamp_ms'] = NOW - 3000
    assert agent.run(ctx)['status'] == 'WAITING'


def test_profile_preserves_observed_previous_session_and_discards_transport_reset():
    ctx = context()
    agent = VolumeProfileAuctionAgent()
    first = agent.run(ctx)
    assert first['details']['previous_session_poc'] is None
    ctx['flow']['profile']['poc'] = 100.02
    assert agent.run(ctx)['details']['poc_migration'] == pytest.approx(.01)
    ctx['flow']['session'] = 'NEXT_SESSION'
    ctx['flow']['profile']['poc'] = 100.03
    next_session = agent.run(ctx)
    assert next_session['details']['previous_session_poc'] == 100.02
    assert next_session['details']['poc_migration'] is None
    ctx['event'] = ctx['event'].model_copy(update={'session_id': 'RESET_STREAM'})
    assert agent.run(ctx)['details']['previous_session_poc'] is None


def test_structure_change_of_character_requires_opposite_swing_break():
    ctx = context()
    agent = MarketStructureSweepAgent()
    assert not agent.run(ctx)['details']['change_of_character']
    ctx['market'].update(bullish_swing_break=False, bearish_swing_break=True)
    result = agent.run(ctx)
    assert result['bias'] == 'SELL' and result['details']['change_of_character']
    assert result['details']['market']['bearish_swing_break']
    ctx['market'].update(bearish_swing_break=False, bearish_sweep=True)
    assert not agent.run(ctx)['approved']  # A wick/sweep candidate alone is insufficient.


def test_validation_checks_price_skew_without_merging_quantities():
    ctx = context()
    ctx['sources'] = [{'source': 'tradfye', 'instrument': ctx['event'].instrument,
                       'quote': (101., 101.01), 'quote_ms': NOW, 'gap': False}]
    result = MultiSourceDataValidationAgent().run(ctx)
    assert not result['approved']
    assert 'CROSS_SOURCE_ABNORMAL_PRICE_DEVIATION' in result['reasons']
    assert result['details']['comparisons'][0]['quantities_merged'] is False
    ctx['sources'][0]['quote'] = (100.03, 100.04)
    ctx['sources'][0]['quote_ms'] = NOW - 1000
    assert 'CROSS_SOURCE_TIMESTAMP_SKEW' in MultiSourceDataValidationAgent().run(ctx)['reasons']


def test_validation_identifies_different_instruments_and_missing_quotes():
    ctx = context()
    ctx['sources'] = [{'source': 'tradfye', 'instrument': {'canonical_symbol': 'BTCUSDT'},
                       'quote': (80000, 80001), 'quote_ms': NOW, 'gap': False}]
    result = MultiSourceDataValidationAgent().run(ctx)
    assert result['approved']
    assert result['details']['comparisons'][0]['status'] == 'DIFFERENT_INSTRUMENT_QUANTITIES_ISOLATED'
    ctx['source_state']['quote'] = None
    assert not MultiSourceDataValidationAgent().run(ctx)['approved']


@pytest.mark.parametrize('changes,reason', [
    ({'duplicate': True}, 'DUPLICATE_UNDERLYING_EVENT'),
    ({'activity': False}, 'INSUFFICIENT_VERIFIED_EXECUTION_ACTIVITY'),
    ({'confidence': 5}, 'INSUFFICIENT_RESEARCH_SCORE'),
    ({'quote_fresh': False}, 'STALE_OR_UNAVAILABLE_QUOTE_EXECUTIONS'),
    ({'source_sync': False}, 'SOURCE_DESYNCHRONIZED'),
    ({'stop': 100.1}, 'INVALID_STRUCTURAL_STOP_DIRECTION'),
    ({'targets': [{'price': 99.9}]}, 'INVALID_TARGET_REFERENCE'),
])
def test_filter_rejects_invalid_candidate_conditions(changes, reason):
    result = SignalFilteringAgent().run(context(), candidate=candidate(**changes))
    assert not result['approved'] and reason in result['reasons']


def test_conflicting_mandatory_agent_blocks_but_missing_optional_dom_does_not():
    ctx = context()
    ctx['agent_results'] = {'delta': {'available': True, 'approved': True, 'bias': 'SELL', 'status': 'RUNNING'}}
    result = SignalFilteringAgent().run(ctx, candidate=candidate())
    assert 'CONFLICTING_MANDATORY_AGENT_DIRECTION:delta' in result['reasons']
    ctx = context()
    ctx['agent_results']['dom'] = {'available': False, 'approved': False, 'bias': None, 'status': 'WAITING'}
    optional = candidate()
    optional['confirms']['dom'] = False
    optional['availability']['dom'] = False
    assert SignalFilteringAgent().run(ctx, candidate=optional)['approved']


@pytest.mark.parametrize('tier,conditions', [
    ('A', {'liquidity_event': True, 'absorption': True, 'delta': True, 'footprint': True, 'price': True}),
    ('B', {'displacement': True, 'stacked': True, 'delta_expansion': True, 'structure': True, 'volume': True}),
    ('C', {'profile_interaction': True, 'order_flow': True, 'price': True}),
])
def test_final_agent_independently_enforces_each_tier(tier, conditions):
    ctx = context()
    signal = candidate(tier=tier, tier_conditions={tier: conditions})
    filtered = {'approved': True}
    agent = FinalInstitutionalDecisionAgent()
    assert agent.run(ctx, candidate=signal, filter_result=filtered)['details']['classification'] == 'CONFIRMED BUY'
    signal['tier_conditions'][tier][next(iter(conditions))] = False
    result = agent.run(ctx, candidate=signal, filter_result=filtered)
    assert not result['approved']
    assert result['details']['classification'] == 'DEVELOPING BUY'


def test_final_agent_cannot_override_filter_or_invalid_lifecycle():
    agent = FinalInstitutionalDecisionAgent()
    blocked = agent.run(context(), candidate=candidate(), filter_result={'approved': False, 'reasons': ['SOURCE_DESYNCHRONIZED']})
    assert blocked['details']['classification'] == 'NO TRADE'
    assert not blocked['approved']
    terminal = agent.run(context(), candidate=candidate(status='EXPIRED'), filter_result={'approved': True})
    assert terminal['details']['classification'] == 'EXPIRED' and not terminal['approved']


def test_master_fanout_stats_monitor_and_error_isolation():
    ctx = context()
    master = MasterSignalController(ctx['config'])
    master.record_capture(ctx['event'], True, None, NOW)
    result = master.analyze(ctx)
    assert len(result) == 7
    assert result['footprint']['approved'] and result['delta']['approved']
    filtered = master.filter(candidate(), ctx)
    decision = master.decide(candidate(), filtered, ctx)
    assert decision['approved']
    master.record_capture(ctx['event'], True, None, NOW, duplicate=True)
    health = [{'source': 'heatcharting', 'status': 'LIVE',
               'field_health': dict.fromkeys(('quote', 'trade', 'book'), 'LIVE')},
              {'source': 'tradfye', 'status': 'UNAVAILABLE_APPROVED_INTERFACE'}]
    snapshot = master.snapshot(NOW, health)
    assert len(snapshot['agents']) == 10
    assert snapshot['events_received'] == 2 and snapshot['events_processed'] == 1
    assert snapshot['candidate_signals'] == 1 and snapshot['confirmed_signals'] == 1
    assert all(row['status'] in ('RUNNING', 'WAITING') for row in snapshot['agents'])
    stale = master.snapshot(NOW + 3000, health)
    assert not any(row['status'] == 'RUNNING' for row in stale['agents'])
    disconnected = master.snapshot(NOW, [])
    assert disconnected['agents'][0]['status'] == 'DISCONNECTED'
    malformed = copy.deepcopy(ctx)
    del malformed['flow']['bar']['levels']
    results = master.analyze(malformed)
    assert results['footprint']['status'] == 'ERROR'
    assert results['delta']['status'] == 'RUNNING'
    assert results['footprint']['details'] == {'error_type': 'KeyError'}
    assert master.snapshot(NOW, health)['agents'][1]['errors'] == 1


def test_rejection_and_confirmation_counter_deduplication():
    ctx = context()
    master = MasterSignalController(ctx['config'])
    for _ in range(3):
        master.filter(candidate(confidence=0), ctx)
    assert master.counters['candidate_signals'] == 1 and master.counters['rejected_signals'] == 1
    for _ in range(3):
        filtered = master.filter(candidate(), ctx)
        master.decide(candidate(), filtered, ctx)
    assert master.counters['confirmed_signals'] == 1


def test_required_agent_unapproved_cannot_be_counted_as_confirmation():
    ctx = context()
    ctx['agent_results']['delta']['approved'] = False
    result = SignalFilteringAgent().run(ctx, candidate=candidate())
    assert not result['approved']
    assert 'MANDATORY_AGENT_APPROVAL_MISSING:delta' in result['reasons']


def test_final_decision_cannot_accept_forged_filter_when_validation_rejects():
    ctx = context()
    ctx['agent_results']['validation']['approved'] = False
    result = FinalInstitutionalDecisionAgent().run(ctx, candidate=candidate(), filter_result={'approved': True})
    assert not result['approved'] and result['details']['classification'] == 'NO TRADE'
    assert 'INDEPENDENT_DATA_VALIDATION_REJECTED' in result['reasons']


def test_controller_identity_memory_remains_bounded():
    master = MasterSignalController(SignalConfig())
    for index in range(20005):
        master._remember(master.candidate_ids, str(index))
    assert len(master.candidate_ids) == 20000
    assert '0' not in master.candidate_ids and '20004' in master.candidate_ids


def test_validation_independently_checks_corrected_source_event_time():
    ctx = context()
    ctx['event'] = ctx['event'].model_copy(update={'timestamp': datetime.fromtimestamp((NOW - 5000) / 1000, timezone.utc)})
    result = MultiSourceDataValidationAgent().run(ctx)
    assert not result['approved']
    assert 'SOURCE_EVENT_TIMESTAMP_STALE_OR_FUTURE' in result['reasons']
    assert 'SOURCE_EVENT_TIMESTAMP_CONTEXT_MISMATCH' in result['reasons']
    ctx['source_state']['clock_offset_ms'] = 5000
    corrected = MultiSourceDataValidationAgent().run(ctx)
    assert corrected['approved']
    assert corrected['details']['source_event_ms'] == NOW


def test_validation_analysis_sessions_must_align_when_both_observed():
    ctx = context()
    ctx['sources'] = [{'source': 'tradfye', 'instrument': ctx['event'].instrument,
                       'quote': (100.03, 100.04), 'quote_ms': NOW, 'gap': False,
                       'session': 'DIFFERENT_ANALYSIS_SESSION'}]
    result = MultiSourceDataValidationAgent().run(ctx)
    assert not result['approved'] and 'CROSS_SOURCE_ANALYSIS_SESSION_MISMATCH' in result['reasons']
    ctx['sources'][0]['session'] = None
    assert MultiSourceDataValidationAgent().run(ctx)['approved']
