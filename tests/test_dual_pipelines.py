"""Isolated software replay; fixtures are never claims of live vendor data."""
import copy
import json

import pytest
from test_institutional_engine import BASE, Replay, approval
from test_visual_agents import TRADFYE_PAUSED
from test_visual_engine import NOW, payload

from desitraderpro.institutional.dual_pipelines import DualPipelineManager
from desitraderpro.institutional.models import MarketEvent, SignalConfig


def source_approval(instrument):
    value = approval('tradfye' if instrument == 'BTCUSDT' else 'heatcharting').model_dump()
    if instrument == 'BTCUSDT':
        value['instrument'].update(symbol='BTCUSDT', canonical_symbol='BTCUSDT',
                                   instrument_type='CRYPTO_SPOT')
    return type(approval()).model_validate(value)


class ScopedReplay(Replay):
    def __init__(self, manager, instrument):
        self.instrument = instrument
        super().__init__(manager, source_approval(instrument).source)

    def event(self, offset, kind='quote', **changes):
        row = super().event(offset, kind, **changes).model_dump()
        row['instrument'] = source_approval(self.instrument).instrument
        return MarketEvent.model_validate(row)


@pytest.fixture
def manager(tmp_path):
    value = DualPipelineManager(tmp_path, [source_approval('BTCUSDT'), source_approval('XAUUSD')])
    for instrument in ('BTCUSDT', 'XAUUSD'):
        value.configure(SignalConfig(primary_instrument=instrument, min_confidence=40,
                                     minimum_executions=2, max_age_ms=10000,
                                     tradingagents_review_required=True))
    yield value
    value.close()


def qualified(manager, instrument='XAUUSD', bias='BUY'):
    replay = ScopedReplay(manager, instrument)
    replay.warmup()
    assert replay.momentum(bias) == []
    rows = [row for row in manager.engines[instrument].snapshot()['signals']
            if row['status'] == 'DEVELOPING' and row['bias'] == bias]
    assert len(rows) == 1
    signal = rows[0]
    assert signal['rule_confirmed'] and signal['direction'] is None
    contexts = manager.review_contexts(now_ms=BASE + 1200080)
    context = next(row for row in contexts if row['candidate_id'] == signal['id'])
    return replay, signal, context


def reviewed(context, **changes):
    return {name: context[name] for name in
            ('candidate_id', 'instrument', 'source', 'config_generation')} | {
        'status': 'APPROVED', 'direction': context['candidate']['bias'],
        'candidate': copy.deepcopy(context['candidate']),
        'agents': [{'name': 'Portfolio Manager', 'status': 'APPROVED',
                    'report': 'ISOLATED_TEST_REVIEW'}], **changes}


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
@pytest.mark.parametrize('bias', ['BUY', 'SELL'])
def test_default_tier_b_scoring_qualifies_mandatory_single_source_evidence(manager, instrument, bias):
    # The small replay uses reduced activity and sparse warmup quotes; tier scoring uses defaults.
    manager.configure(SignalConfig(primary_instrument=instrument, minimum_executions=2, max_age_ms=10000,
                                   tradingagents_review_required=True))
    _, signal, context = qualified(manager, instrument, bias)
    assert signal['tier'] == 'B' and signal['confidence'] == 55
    filtering = signal['agent_evidence']['filtering']['details']
    assert filtering['score_threshold'] == 50 and filtering['minimum_groups'] == 3
    assert filtering['evidence_policy'] == 'STRICT_INSTRUMENT_TIER_REQUIREMENTS'
    assert set(filtering['confirmed_groups']) == {'footprint', 'delta', 'structure'}
    assert not signal['evidence']['dom']['available']
    assert not signal['evidence']['absorption']['confirmed']
    assert not signal['confidence_is_probability']
    assert manager.complete_review(reviewed(context), now_ms=BASE + 1200081)['approved']


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
@pytest.mark.parametrize('policy,reason', [
    ({'tier_score_thresholds': {'A': 60, 'B': 56, 'C': 35}}, 'INSUFFICIENT_RESEARCH_SCORE'),
    ({'tier_minimum_groups': {'A': 4, 'B': 4, 'C': 2}}, 'INSUFFICIENT_INDEPENDENT_EVIDENCE_GROUPS'),
])
def test_stricter_tier_b_policy_keeps_mandatory_only_candidate_out_of_review(manager, instrument, policy, reason):
    manager.configure(SignalConfig(primary_instrument=instrument, minimum_executions=2, max_age_ms=10000,
                                   tradingagents_review_required=True, **policy))
    replay = ScopedReplay(manager, instrument)
    replay.warmup()
    assert not replay.momentum()
    signal = next(row for row in manager.engines[instrument].snapshot()['signals'] if row['tier'] == 'B')
    assert signal['status'] == 'DEVELOPING' and not signal['rule_confirmed']
    assert reason in signal['agent_evidence']['decision']['reasons']
    assert not manager.review_contexts(now_ms=BASE + 1200080)


@pytest.mark.parametrize('config', [
    {'tier_score_thresholds': {'A': 60, 'B': 50}},
    {'tier_score_thresholds': {'A': 60, 'B': -1, 'C': 35}},
    {'tier_score_thresholds': {'A': 60, 'B': float('nan'), 'C': 35}},
    {'tier_minimum_groups': {'A': 4, 'B': 3, 'C': 1}},
    {'tier_minimum_groups': {'A': 4, 'B': 3.5, 'C': 2}},
    {'tier_minimum_groups': {'A': 4, 'B': 3, 'C': 2, 'D': 2}},
])
def test_invalid_per_tier_policies_are_rejected(config):
    with pytest.raises(ValueError):
        SignalConfig(**config)


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
@pytest.mark.parametrize('bias', ['BUY', 'SELL'])
def test_rule_candidates_publish_only_after_review_and_fresh_recheck(manager, instrument, bias):
    _, signal, context = qualified(manager, instrument, bias)
    engine = manager.engines[instrument]
    before = engine.history('audit', signal_id=signal['id'])
    assert not any(row['stage'] == 'CONFIRMED' for row in before)
    assert manager.snapshot()['instrument_pipelines'][instrument]['pipeline']['confirmed'] == 0
    assert not manager.review_contexts(now_ms=BASE + 1200080)
    assert context['timeframe'] == 'M1'
    assert context['source_timestamp_ms'] <= BASE + 1200080
    assert len(json.dumps(context)) <= 16000
    assert all(row['source'] == context['source'] for row in context['events'])
    assert manager.complete_review(reviewed(context), now_ms=BASE + 1200081)['approved']
    result = engine.signals[signal['id']]
    assert result['status'] == 'CONFIRMED' and result['direction'] == bias
    assert result['review_status'] == 'APPROVED'
    assert len(result['targets']) == 3
    assert any(row['stage'] == 'PUBLISHED' for row in engine.history('audit', signal_id=signal['id']))
    assert manager.snapshot()['instrument_pipelines'][instrument]['pipeline']['confirmed'] == 1
    assert not manager.complete_review(reviewed(context), now_ms=BASE + 1200082)['approved']
    assert sum(row['stage'] == 'PUBLISHED' for row in engine.history('audit', signal_id=signal['id'])) == 1


def test_market_state_and_configuration_remain_isolated(manager):
    btc = ScopedReplay(manager, 'BTCUSDT')
    gold = ScopedReplay(manager, 'XAUUSD')
    btc.send(0, 'trade', price=100, quantity=7, side='BUY')
    gold.send(0, 'trade', price=100, quantity=3, side='SELL')
    assert manager.engines['BTCUSDT'].sources['tradfye']['flow'].snapshot()['delta'] == 7
    assert manager.engines['XAUUSD'].sources['heatcharting']['flow'].snapshot()['delta'] == -3
    gold_generation = manager.generations['XAUUSD']
    manager.configure(SignalConfig(primary_instrument='BTCUSDT', min_confidence=75))
    assert manager.engines['BTCUSDT'].config.min_confidence == 75
    assert manager.engines['XAUUSD'].config.min_confidence == 40
    assert manager.generations['XAUUSD'] == gold_generation
    assert manager.engines['XAUUSD'].sources['heatcharting']['flow'].snapshot()['delta'] == -3
    assert set(manager.engines['BTCUSDT'].sources) == {'tradfye'}
    assert set(manager.engines['XAUUSD'].sources) == {'heatcharting'}


def test_capture_cache_uses_enabled_sources_and_independent_intervals(manager):
    manager.visuals['BTCUSDT'].configure({'enabled': False, 'observation_interval_ms': 500})
    manager.visuals['XAUUSD'].configure({'enabled': True, 'observation_interval_ms': 2000,
                                       'analysis_interval_ms': 3000})
    config = manager.capture_config()
    assert config['enabled'] and config['observation_interval_ms'] == 2000
    assert config['analysis_interval_ms'] == 3000
    assert not config['source_configs']['tradfye']['enabled']
    assert config['source_configs']['heatcharting']['enabled']
    manager.visuals['XAUUSD'].configure({'enabled': False})
    assert not manager.capture_config()['enabled']


@pytest.mark.parametrize('instrument,wrong_source', [('BTCUSDT', 'heatcharting'), ('XAUUSD', 'tradfye')])
def test_foreign_source_cannot_enter_either_instrument_state(manager, instrument, wrong_source):
    row = ScopedReplay(manager, instrument).event(0, 'trade', price=100, quantity=8, side='BUY')
    row = MarketEvent.model_validate(row.model_dump() | {'source': wrong_source})
    result = manager.process(row, received_ms=BASE)
    assert not result['accepted'] and result['reason'].startswith('SOURCE_ROUTING_REJECTED')
    assert manager.events[instrument] == manager.events['XAUUSD' if instrument == 'BTCUSDT' else 'BTCUSDT']
    assert all(not state['flow'].snapshot()['available'] for engine in manager.engines.values()
               for state in engine.sources.values())
    assert manager.engines[instrument].history('rejected')[0]['reasons'][0].startswith('SOURCE_ROUTING_REJECTED')


@pytest.mark.parametrize('change', [
    {'source': 'tradfye'}, {'config_generation': -1}, {'direction': 'SELL'}, {'status': 'REJECTED'},
])
def test_review_mismatch_and_rejection_never_confirm(manager, change):
    _, signal, context = qualified(manager)
    result = manager.complete_review(reviewed(context, **change), now_ms=BASE + 1200081)
    assert not result['approved']
    current = manager.engines['XAUUSD'].signals[signal['id']]
    assert current['status'] != 'CONFIRMED'
    assert not any(row['stage'] == 'PUBLISHED' for row in manager.engines['XAUUSD'].history('audit', signal_id=signal['id']))


def test_stale_review_is_rejected_and_invalidated(manager):
    _, signal, context = qualified(manager)
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1300081)
    assert not result['approved']
    assert manager.engines['XAUUSD'].signals[signal['id']]['status'] == 'INVALIDATED'


def test_review_after_expiry_cannot_revive_candidate(manager):
    _, signal, context = qualified(manager)
    engine = manager.engines['XAUUSD']
    with engine.lock:
        engine.signals[signal['id']]['timestamp_ms'] = BASE + 1000000
        engine.config.expiry_ms = 1000
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200081)
    assert not result['approved']
    assert engine.signals[signal['id']]['status'] == 'EXPIRED'


def test_approved_llm_cannot_override_changed_mandatory_evidence(manager):
    _, signal, context = qualified(manager)
    current = manager.engines['XAUUSD'].signals[signal['id']]
    current['deterministic_candidate']['tier_conditions']['B']['volume'] = False
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200081)
    assert not result['approved']
    assert 'REVIEW_PROPOSAL_CHANGED_OR_CURRENT_EVIDENCE_UNAVAILABLE' in result['reasons']
    assert current['status'] == 'DEVELOPING'


def test_stop_breach_invalidates_pending_review(manager):
    replay, signal, context = qualified(manager)
    replay.send(1200090, bid=99.97, ask=99.98)
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200091)
    assert not result['approved']
    assert manager.engines['XAUUSD'].signals[signal['id']]['status'] == 'INVALIDATED'


def test_changed_price_reference_requires_a_new_immutable_proposal_review(manager):
    replay, signal, context = qualified(manager)
    replay.send(1200090, bid=100.04, ask=100.05)
    current = manager.engines['XAUUSD'].signals[signal['id']]
    assert current['entry'] != context['candidate']['entry']
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200091)
    assert not result['approved']
    assert current['status'] == 'DEVELOPING' and current['direction'] is None
    retry = manager.review_contexts(now_ms=BASE + 1200092)
    assert len(retry) == 1
    assert retry[0]['candidate_version'] != context['candidate_version']
    assert retry[0]['candidate']['entry'] == 100.05


def test_no_trade_review_is_terminal_rejection(manager):
    _, signal, context = qualified(manager)
    result = manager.complete_review(reviewed(context, status='NO_TRADE', direction=None), now_ms=BASE + 1200081)
    assert not result['approved']
    assert manager.engines['XAUUSD'].signals[signal['id']]['status'] == 'REJECTED'


def test_vendor_pause_blocks_queued_numerical_review_and_live_does_not_revive_signal(manager):
    _, signal, context = qualified(manager, 'BTCUSDT')
    event = payload('tradfye', 100.1, BASE + 1200080, extra=TRADFYE_PAUSED)
    event['text'] = event['text'].replace('XAUUSD', 'BTCUSDT')
    manager.visuals['BTCUSDT'].process(event, now_ms=BASE + 1200080)
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200081)
    assert not result['approved'] and 'VENDOR_FEED_PAUSED_OR_RESYNCING' in result['reasons']
    assert manager.engines['BTCUSDT'].signals[signal['id']]['status'] == 'INVALIDATED'
    assert not manager.review_contexts(now_ms=BASE + 1200082)
    event = payload('tradfye', 100.2, BASE + 1200090, extra='LIVE\nSignal: WAIT\nLeaning sell—not confirmed')
    event['text'] = event['text'].replace('XAUUSD', 'BTCUSDT')
    manager.visuals['BTCUSDT'].process(event, now_ms=BASE + 1200090)
    assert not manager.vendor_paused('BTCUSDT')
    assert not manager.complete_review(reviewed(context), now_ms=BASE + 1200091)['approved']


def test_replenished_review_uses_fresh_market_evidence_not_stored_approval_flags(manager):
    _, signal, context = qualified(manager)
    engine = manager.engines['XAUUSD']
    flow = engine.sources['heatcharting']['flow']
    # Corrupt only the current test replay state after the context was frozen;
    # previously stored candidate approvals must not cover the new state.
    flow.bars[-1]['buy'] = 0
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200081)
    assert not result['approved']
    assert engine.signals[signal['id']]['status'] != 'CONFIRMED'


def test_configuration_change_during_review_cannot_publish(manager):
    _, signal, context = qualified(manager)
    manager.configure(SignalConfig(primary_instrument='XAUUSD', min_confidence=70,
                                   tradingagents_review_required=True))
    result = manager.complete_review(reviewed(context), now_ms=BASE + 1200081)
    assert not result['approved'] and 'REVIEW_CONFIGURATION_CHANGED' in result['reasons']
    assert manager.engines['XAUUSD'].signals[signal['id']]['status'] == 'INVALIDATED'


def test_visual_sources_are_separate_and_do_not_manufacture_executions(manager):
    btc, gold = manager.visuals['BTCUSDT'], manager.visuals['XAUUSD']
    btc.configure({'analysis_interval_ms': 1000})
    for index, price in enumerate([99.7, 99.8, 99.9, 100.1]):
        event = payload('tradfye', price, NOW + index * 1000)
        event['text'] = event['text'].replace('XAUUSD', 'BTCUSDT')
        btc.process(event, now_ms=NOW + index * 1000)
    snapshot = btc.snapshot(now_ms=NOW + 3000)
    assert set(snapshot['sources']) == {'tradfye'}
    assert all(row['instrument'] == 'BTCUSDT' for row in snapshot['observations'])
    assert snapshot['signals']
    assert all(row['status'] == 'CONFIRMED' and row['actionable'] and not row['execution_eligible']
               for row in snapshot['signals'])
    assert gold.snapshot(now_ms=NOW + 3000)['observations'] == []
    assert not any(state['fields'] for engine in manager.engines.values() for state in engine.sources.values())
    assert btc.process(payload('heatcharting'), now_ms=NOW)['reason'] == 'SOURCE_ROUTING_REJECTED'


def test_visual_context_executes_optional_research_without_any_signal_publication(manager):
    event = payload('tradfye', 100.1, NOW)
    event['text'] = event['text'].replace('XAUUSD', 'BTCUSDT')
    manager.visuals['BTCUSDT'].process(event, now_ms=NOW)
    contexts = manager.review_contexts(now_ms=NOW)
    assert len(contexts) == 1
    context = contexts[0]
    assert context['review_kind'] == 'VISUAL_CONTEXT'
    assert context['source'] == 'tradfye' and context['instrument'] == 'BTCUSDT'
    assert context['candidate']['bias'] is None
    assert context['candidate']['stop'] is None and context['candidate']['targets'] == []
    assert context['source_timestamp_ms'] is None and not context['source_timestamp_verified']
    assert not manager.review_contexts(now_ms=NOW + 1)
    result = reviewed(context, direction='BUY', review_kind='VISUAL_CONTEXT')
    decision = manager.complete_review(result, now_ms=NOW + 2)
    assert decision['context_completed'] and not decision['approved'] and not decision['actionable']
    assert all(not engine.signals for engine in manager.engines.values())
    assert manager.engines['BTCUSDT'].history('audit')[0]['stage'] == 'REVIEW_CONTEXT_COMPLETED'


def test_history_and_configuration_survive_restart_without_loading_legacy_mixed_history(tmp_path):
    (tmp_path / 'institutional-signals.sqlite3').write_text('LEGACY_MIXED_SOURCE_SENTINEL')
    value = DualPipelineManager(tmp_path, [source_approval('BTCUSDT'), source_approval('XAUUSD')])
    value.configure(SignalConfig(primary_instrument='BTCUSDT', min_confidence=40,
                                 minimum_executions=2, max_age_ms=10000,
                                 tradingagents_review_required=True))
    _, signal, _ = qualified(value, 'BTCUSDT')
    value.close()
    restored = DualPipelineManager(tmp_path, [source_approval('BTCUSDT'), source_approval('XAUUSD')])
    try:
        assert restored.engines['BTCUSDT'].config.min_confidence == 40
        assert restored.engines['XAUUSD'].config.min_confidence == 60
        assert restored.engines['BTCUSDT'].history()[0]['id'] == signal['id']
        assert restored.engines['BTCUSDT'].history()[0]['status'] == 'INVALIDATED'
        assert restored.engines['XAUUSD'].history() == []
        assert (tmp_path / 'institutional-signals.sqlite3').read_text() == 'LEGACY_MIXED_SOURCE_SENTINEL'
    finally:
        restored.close()


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
def test_duplicate_gap_disconnect_and_reconnection_reset_only_originating_stream(manager, instrument):
    replay = ScopedReplay(manager, instrument)
    replay.send(0, 'trade', price=100, quantity=4, side='BUY')
    initial = replay.last
    assert manager.process(initial, received_ms=BASE)['duplicate']
    engine = manager.engines[instrument]
    assert engine.sources[replay.source]['flow'].snapshot()['delta'] == 4
    gap = replay.event(10).model_copy(update={'sequence': 3})
    assert not manager.process(gap, received_ms=BASE + 10)['accepted']
    assert engine.sources[replay.source]['gap']
    new = replay.event(20, 'trade', price=100, quantity=2, side='SELL').model_copy(
        update={'session_id': 'INDEPENDENT_RECONNECTED_STREAM', 'sequence': 1})
    assert manager.process(new, received_ms=BASE + 20)['accepted']
    assert not engine.sources[replay.source]['gap']
    assert engine.sources[replay.source]['flow'].snapshot()['delta'] == -2
    other = manager.engines['XAUUSD' if instrument == 'BTCUSDT' else 'BTCUSDT']
    assert all(state['last_ms'] is None for state in other.sources.values())


def test_instrument_routes_keep_existing_authentication_and_independent_config(tmp_path):
    from fastapi.testclient import TestClient

    from desitraderpro.app import create_app

    app = create_app(tmp_path, start_workers=False)
    with TestClient(app) as client:
        path = '/api/v1/institutional/pipelines/BTCUSDT'
        config = SignalConfig.model_validate({'primary_instrument': 'BTCUSDT', 'min_confidence': 71})
        assert client.get(path + '/history').status_code == 401
        client.cookies.set('dtp_session', app.state.sessions.create('viewer'))
        assert client.put(path + '/config', json=config.model_dump()).status_code == 403
        client.cookies.set('dtp_session', app.state.sessions.create('operator'))
        assert client.put(path + '/config', json=config.model_dump()).status_code == 200
        snapshot = client.get('/api/v1/institutional/snapshot').json()
        assert snapshot['instrument_pipelines']['BTCUSDT']['config']['min_confidence'] == 71
        assert snapshot['instrument_pipelines']['XAUUSD']['config']['min_confidence'] == 60
        assert snapshot['external_websites_enabled'] is False
        assert snapshot['instrument_pipelines']['BTCUSDT']['source'] == 'mt5'
        assert snapshot['instrument_pipelines']['XAUUSD']['source'] == 'mt5'
        bad = client.put(path + '/config', json=SignalConfig.model_validate({}).model_dump())
        assert bad.status_code == 422
        assert client.get(path + '/history').json() == []
        assert client.get(path + '/visual/history').json() == []
        assert client.get('/api/v1/institutional/pipelines/GC/history').status_code == 422
        assert client.put(path + '/visual/config', json={'minimum_price_move': 5}).status_code == 200
        assert app.state.institutional.visual_capture_config['enabled'] is False
        next_snapshot = client.get('/api/v1/institutional/snapshot').json()
        assert next_snapshot['instrument_pipelines']['BTCUSDT']['visual']['config']['minimum_price_move'] == 5
        assert next_snapshot['instrument_pipelines']['XAUUSD']['visual']['config']['minimum_price_move'] == .05
        assert all(not row['signals'] for row in next_snapshot['instrument_pipelines'].values())
