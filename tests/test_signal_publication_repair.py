"""Software replay validation, never a claim of current vendor signals."""
import copy

import pytest
from test_dual_pipelines import ScopedReplay, reviewed, source_approval
from test_institutional_agents import candidate, context
from test_institutional_engine import BASE, Replay, approval

from desitraderpro.institutional.agents import SignalFilteringAgent
from desitraderpro.institutional.dual_pipelines import DualPipelineManager
from desitraderpro.institutional.engine import SignalEngine
from desitraderpro.institutional.models import SignalConfig


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
@pytest.mark.parametrize('bias', ['BUY', 'SELL'])
@pytest.mark.parametrize('tiers', [['A', 'B', 'C'], ['B']])
def test_advisory_default_publishes_without_waiting_for_provider(tmp_path, instrument, bias, tiers):
    manager = DualPipelineManager(tmp_path, [source_approval(instrument)])
    try:
        assert not manager.engines[instrument].review_required
        manager.configure(SignalConfig(primary_instrument=instrument, minimum_executions=2,
                                       max_age_ms=10000, enabled_tiers=tiers))
        replay = ScopedReplay(manager, instrument)
        replay.warmup()
        signals = replay.momentum(bias)
        assert len(signals) == 1
        signal = signals[0]
        assert signal['tier'] == ('C' if 'C' in tiers else 'B')
        assert signal['confidence'] == (40 if 'C' in tiers else 55) and signal['rule_confirmed']
        assert signal['direction'] == bias and not signal['review_required']
        assert signal['review_status'] == 'ADVISORY_PENDING'
        assert len(signal['targets']) >= 2
        engine = manager.engines[instrument]
        assert sum(row['stage'] == 'PUBLISHED' for row in engine.history('audit')) == 1
        proposal = next(row for row in manager.review_contexts(now_ms=BASE + 1200080)
                        if row['candidate_id'] == signal['id'])
        immutable = {name: copy.deepcopy(signal[name]) for name in
                     ('entry', 'stop', 'targets', 'direction', 'confirmed_ms')}
        result = manager.complete_review(reviewed(proposal, status='ERROR', direction=None),
                                         now_ms=BASE + 1200081)
        assert result['advisory'] and result['context_completed']
        current = engine.signals[signal['id']]
        assert current['status'] == 'CONFIRMED' and current['review_status'] == 'ADVISORY_ERROR'
        assert {name: current[name] for name in immutable} == immutable
        assert sum(row['stage'] == 'PUBLISHED' for row in engine.history('audit')) == 1
        manager.complete_review(reviewed(proposal), now_ms=BASE + 1300081)
        assert engine.signals[signal['id']]['status'] == 'INVALIDATED'
        assert sum(row['stage'] == 'PUBLISHED' for row in engine.history('audit')) == 1
    finally:
        manager.close()


@pytest.mark.parametrize('targets,reason', [
    ([], 'TWO_VERIFIED_TARGET_REFERENCES_REQUIRED'),
    ([{'price': 100.1, 'basis': 'poc'}], 'TWO_VERIFIED_TARGET_REFERENCES_REQUIRED'),
    ([{'price': 100.1, 'basis': 'poc'}, {'price': 100.1, 'basis': 'vwap'}],
     'TARGET_REFERENCE_BASIS_OR_UNIQUENESS_INVALID'),
    ([{'price': 100.1}, {'price': 100.2, 'basis': 'hvn'}],
     'TARGET_REFERENCE_BASIS_OR_UNIQUENESS_INVALID'),
    ([{'price': 100.1, 'basis': 'poc'}, {'price': 99.9, 'basis': 'hvn'}],
     'INVALID_TARGET_REFERENCE'),
])
def test_incomplete_or_invalid_targets_cannot_confirm(targets, reason):
    result = SignalFilteringAgent().run(context(), candidate=candidate(targets=targets))
    assert not result['approved'] and reason in result['reasons']


@pytest.mark.parametrize('bias', ['BUY', 'SELL'])
def test_target_monitoring_continues_and_first_target_simulation_is_immutable(tmp_path, bias):
    engine = SignalEngine(SignalConfig(min_confidence=40, minimum_executions=2,
                                      max_age_ms=10000), [approval()], tmp_path / 'signals.db')
    try:
        replay = Replay(engine)
        replay.warmup()
        signal = replay.momentum(bias)[0]
        sign = 1 if bias == 'BUY' else -1
        first_result = None
        for index, target in enumerate(signal['targets'], 1):
            price = target['price']
            quote = {'bid': price, 'ask': round(price + .01, 2)} if sign == 1 else {
                'bid': round(price - .01, 2), 'ask': price}
            replay.send(1200090 + index * 10, **quote)
            current = engine.signals[signal['id']]
            assert current['lifecycle_status'] == f'TARGET_{index}_HIT'
            assert current['performance']['target_hits'] == list(range(1, index + 1))
            simulation = {name: current['performance'][name] for name in
                          ('simulated_pnl', 'exit_price', 'exit_ms', 'outcome')}
            if first_result is None:
                first_result = simulation
            assert simulation == first_result
            assert current['status'] == ('EXPIRED' if index == len(signal['targets']) else 'CONFIRMED')
        assert sum(row['stage'] == 'TARGET_HIT' for row in engine.history('audit', signal_id=signal['id'])) == 3
        assert engine.snapshot()['performance']['samples'] == 1
    finally:
        engine.close()


def test_mandatory_review_policy_survives_restart(tmp_path):
    manager = DualPipelineManager(tmp_path, [])
    manager.configure(SignalConfig(primary_instrument='BTCUSDT', tradingagents_review_required=True))
    manager.close()
    restored = DualPipelineManager(tmp_path, [])
    try:
        assert restored.engines['BTCUSDT'].review_required
        assert not restored.engines['XAUUSD'].review_required
    finally:
        restored.close()
