"""Approved synthetic replay fixtures remain isolated from all live app data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

from desitraderpro.institutional.engine import SignalEngine
from desitraderpro.institutional.models import Instrument, MarketEvent, SignalConfig, SourceApproval

BASE = 1794873600000


def approval(source='heatcharting'):
    return SourceApproval.model_validate({'source': source, 'approved': True,
        'documentation_url': 'https://example.org/test-replay-only', 'approved_interface': 'ISOLATED_TEST',
        'instrument': Instrument.model_validate({'symbol': 'XAUUSD', 'canonical_symbol': 'XAUUSD',
            'provider': 'ISOLATED_TEST', 'instrument_type': 'SPOT_GOLD', 'tick_size': .01,
            'precision': 2, 'quantity_unit': 'TEST_UNIT'}),
        'fields': ['quote', 'trade', 'book', 'reference'], 'aggressor_method': 'VENDOR_EXECUTION_SIDE',
        'contiguous_sequence': True})


class Replay:
    def __init__(self, engine, source='heatcharting'):
        self.engine, self.source, self.sequence = engine, source, 0
        self.last = None

    def event(self, offset, kind='quote', **changes):
        self.sequence += 1
        payload = {'bid': 100., 'ask': 100.01} if kind == 'quote' else {}
        return MarketEvent.model_validate({'source': self.source, 'session_id': 'TEST_REPLAY',
            'event_id': str(self.sequence), 'sequence': self.sequence, 'instrument': approval().instrument,
            'timestamp': datetime.fromtimestamp((BASE + offset) / 1000, timezone.utc), 'kind': kind,
            'quality': {'trade': 'VERIFIED_EXECUTION', 'quote': 'VERIFIED_QUOTE',
                        'book': 'VERIFIED_BOOK', 'reference': 'VERIFIED_REFERENCE'}[kind], **payload, **changes})

    def send(self, offset, kind='quote', **changes):
        self.last = self.event(offset, kind, **changes)
        result = self.engine.process(self.last, BASE + offset)
        assert result['accepted'], result
        return result

    def warmup(self):
        for minute in range(20):
            start = minute * 60000
            self.send(start)
            self.send(start + 10, 'trade', price=99.99, quantity=2, side='SELL', execution_count=2)
            self.send(start + 20, 'trade', price=100., quantity=2, side='BUY', execution_count=2)
            for second in (10, 20, 30, 40, 50):
                self.send(start + second * 1000)

    def momentum(self, bias='BUY'):
        start = 20 * 60000
        self.send(start)
        self.send(start + 10, 'reference', references={'poc': 100.1, 'vah': 100.2, 'hvn': 100.3,
                                                     'val': 99.8, 'lvn': 99.7, 'support': 99.99,
                                                     'previous_day_low': 99.6})
        if bias == 'BUY':
            trades = [(100., 1, 'SELL'), (100.01, 10, 'BUY'), (100.01, 1, 'SELL'),
                      (100.02, 10, 'BUY'), (100.02, 1, 'SELL'), (100.03, 10, 'BUY')]
        else:
            self.send(start + 15, bid=99.97, ask=99.98)
            trades = [(100., 1, 'BUY'), (99.99, 10, 'SELL'), (99.99, 1, 'BUY'),
                      (99.98, 10, 'SELL'), (99.98, 1, 'BUY'), (99.97, 10, 'SELL')]
        for index, (price, quantity, side) in enumerate(trades):
            if index == 5 and bias == 'BUY':
                self.send(start + 65, bid=100.02, ask=100.03)
            self.send(start + 20 + index * 10, 'trade', price=price, quantity=quantity,
                      side=side, execution_count=3)
        self.send(start + 80, bid=100.03 if bias == 'BUY' else 99.97, ask=100.04 if bias == 'BUY' else 99.98)
        return [s for s in self.engine.snapshot()['signals'] if s['status'] == 'CONFIRMED' and s['direction'] == bias]


@pytest.fixture
def engine(tmp_path):
    instance = SignalEngine(SignalConfig(min_confidence=40, minimum_executions=2, max_age_ms=10000),
                            [approval()], tmp_path / 'signals.sqlite3')
    yield instance
    instance.close()


def test_unapproved_source_never_generates_signals(tmp_path):
    instance = SignalEngine(SignalConfig(), [], tmp_path / 'empty.sqlite3')
    event = Replay(instance).event(0, 'trade', price=100, quantity=1000, side='BUY')
    assert instance.process(event, BASE)['reason'] == 'NO_APPROVED_SOURCE'
    assert instance.snapshot()['signals'] == []
    assert instance.snapshot()['performance']['accuracy'] is None
    instance.close()


@pytest.mark.parametrize('bias', ['BUY', 'SELL'])
def test_replay_confirms_momentum_with_provenance_and_no_duplicates(engine, bias):
    replay = Replay(engine)
    replay.warmup()
    signals = replay.momentum(bias)
    assert len(signals) == 1
    signal = signals[0]
    assert signal['tier'] == 'B'
    assert signal['evidence']['footprint']['confirmed']
    assert signal['evidence']['delta']['confirmed']
    assert signal['evidence']['structure']['confirmed']
    assert signal['instrument']['provider'] == 'ISOLATED_TEST'
    assert signal['source_timestamp'].endswith('+00:00')
    assert signal['confidence'] == 46.75
    assert len(signal['targets']) == 3
    assert engine.process(replay.last, BASE + 1200080)['duplicate']
    assert len([s for s in engine.snapshot()['signals'] if s['direction'] == bias]) == 1


def test_default_threshold_keeps_mandatory_only_momentum_developing(engine):
    engine.configure(SignalConfig(minimum_executions=2, max_age_ms=10000))
    replay = Replay(engine)
    replay.warmup()
    assert not replay.momentum()
    signal = engine.snapshot()['signals'][0]
    assert signal['status'] == 'DEVELOPING' and signal['direction'] is None
    assert not signal['performance']
    replay.send(1200090, bid=99.97, ask=99.98)
    assert engine.snapshot()['signals'][0]['status'] == 'INVALIDATED'


def test_sequence_gap_invalidates_and_requires_new_stream(engine):
    replay = Replay(engine)
    replay.warmup()
    replay.momentum()
    event = replay.event(1200090).model_copy(update={'sequence': replay.sequence + 1})
    assert engine.process(event, BASE + 1200090)['reason'] == 'MISSING_OR_OUT_OF_ORDER_SEQUENCE'
    assert all(s['status'] == 'INVALIDATED' for s in engine.snapshot()['signals'])
    assert engine.process(replay.event(1200100), BASE + 1200100)['reason'] == 'SOURCE_GAP_REQUIRES_NEW_STREAM'
    reset = replay.event(1200110).model_copy(update={'session_id': 'NEW_TEST_STREAM', 'sequence': 1, 'event_id': 'new'})
    assert engine.process(reset, BASE + 1200110)['accepted']
    assert engine.snapshot()['sources'][0]['status'] == 'LIVE'
    old = replay.event(1200120).model_copy(update={'sequence': 1})
    assert engine.process(old, BASE + 1200120)['reason'] == 'NEW_STREAM_REQUIRES_SEQUENCE_ONE'


@pytest.mark.parametrize('age', [10001, -501])
def test_stale_and_future_events_never_enter_calculations(engine, age):
    replay = Replay(engine)
    event = replay.event(0, 'trade', price=100, quantity=100, side='BUY')
    assert engine.process(event, BASE + age)['reason'] == 'STALE_OR_FUTURE_EVENT'
    assert engine.sources['heatcharting']['flow'].snapshot() == {'available': False}


def test_quote_synchronization_and_independent_source_volumes(engine):
    engine.approvals['tradfye'] = approval('tradfye')
    engine.sources['tradfye'] = engine._source(engine.approvals['tradfye'])
    first, second = Replay(engine), Replay(engine, 'tradfye')
    first.send(0, 'trade', price=100, quantity=10, side='BUY')
    second.send(10, 'trade', price=102, quantity=7, side='SELL')
    first.send(20)
    second.send(30, bid=102, ask=102.01)
    assert not engine._synchronized(engine.sources['heatcharting'], BASE + 30)
    assert engine.sources['heatcharting']['flow'].snapshot()['session_cvd'] == 10
    assert engine.sources['tradfye']['flow'].snapshot()['session_cvd'] == -7


def test_stop_and_cost_adjusted_simulation_are_observations(engine):
    engine.configure(SignalConfig(min_confidence=40, minimum_executions=2, max_age_ms=10000,
                                  simulated_commission_per_unit=.01, simulated_slippage_ticks=1))
    replay = Replay(engine)
    replay.warmup()
    signal = replay.momentum()[0]
    replay.send(1200090, bid=99.97, ask=99.98)
    signal = next(s for s in engine.snapshot()['signals'] if s['id'] == signal['id'])
    assert signal['status'] == 'INVALIDATED'
    perf = signal['performance']
    assert perf['outcome'] == 'STOP_REFERENCE_BREACHED'
    assert perf['simulated_pnl'] == pytest.approx(99.97 - perf['simulation_entry'] - .02)
    assert engine.snapshot()['performance']['samples'] == 1
    assert engine.snapshot()['performance']['profit_factor'] == 0


def test_target_exit_and_restart_history(engine, tmp_path):
    replay = Replay(engine)
    replay.warmup()
    signal = replay.momentum()[0]
    replay.send(1200090, bid=100.1, ask=100.11)
    stored = next(s for s in engine.snapshot()['signals'] if s['id'] == signal['id'])
    assert stored['status'] == 'CONFIRMED'
    assert stored['lifecycle_status'] == 'TARGET_1_HIT'
    assert stored['performance']['target_hits'] == [1]
    assert stored['performance']['time_to_target_ms'] >= 0
    engine.close()
    reopened = SignalEngine(SignalConfig(), [approval()], tmp_path / 'signals.sqlite3')
    assert any(s['id'] == signal['id'] for s in reopened.snapshot()['signals'])
    assert reopened.config.min_confidence == 40
    reopened.close()


def test_conflicting_duplicate_invalidates_and_concurrent_exact_retry_is_idempotent(engine):
    replay = Replay(engine)
    event = replay.event(0, 'trade', price=100, quantity=10, side='BUY')
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: engine.process(event, BASE), range(20)))
    assert sum(not result.get('duplicate', False) for result in results) == 1
    assert engine.sources['heatcharting']['flow'].snapshot()['delta'] == 10
    assert engine.process(event.model_copy(update={'quantity': 11}), BASE)['reason'] == 'CONFLICTING_EVENT_IDENTITY'


def test_configuration_invalidation_and_restart_censor_missing_coverage(engine, tmp_path):
    replay = Replay(engine)
    replay.warmup()
    signal = replay.momentum()[0]
    engine.close()
    reopened = SignalEngine(SignalConfig(), [approval()], tmp_path / 'signals.sqlite3')
    restored = next(s for s in reopened.snapshot()['signals'] if s['id'] == signal['id'])
    assert restored['status'] == 'INVALIDATED'
    assert restored['performance']['outcome'] == 'CENSORED'
    assert reopened.snapshot()['performance']['samples'] == 0
    reopened.close()


def test_tier_a_requires_absorption_extreme_and_full_swing_response(engine):
    engine.configure(SignalConfig(minimum_executions=2, max_age_ms=10000))
    replay = Replay(engine)
    replay.warmup()
    start = 1200000
    replay.send(start)
    replay.send(start + 10, 'reference', references={'support': 99.99, 'poc': 100.1, 'vah': 100.2})
    replay.send(start + 15, 'trade', price=99.97, quantity=10, side='SELL', execution_count=3)
    trades = [(100., 1, 'SELL'), (100.01, 10, 'BUY'), (100.01, 1, 'SELL'),
              (100.02, 10, 'BUY'), (100.02, 1, 'SELL'), (100.03, 10, 'BUY')]
    for index, (price, quantity, side) in enumerate(trades):
        if index == 5:
            replay.send(start + 65, bid=100.02, ask=100.03)
        replay.send(start + 20 + index * 10, 'trade', price=price, quantity=quantity,
                    side=side, execution_count=3)
    signal = next(s for s in engine.snapshot()['signals'] if s['status'] == 'CONFIRMED')
    assert signal['tier'] == 'A' and signal['direction'] == 'BUY'
    assert signal['evidence']['absorption']['confirmed']
    assert signal['liquidity_event'] == 'SWEEP'
    assert signal['confidence'] >= 60


def test_tier_c_profile_interaction_needs_independent_order_flow_and_price_response(engine):
    engine.configure(SignalConfig(min_confidence=20, minimum_groups=2, minimum_executions=2,
                                  max_age_ms=10000))
    replay = Replay(engine)
    replay.warmup()
    replay.send(1200000)
    replay.send(1200010, 'reference', references={'poc': 100.1, 'hvn': 100.2})
    replay.send(1200015, bid=100.01, ask=100.02)
    replay.send(1200020, 'trade', price=100, quantity=1, side='SELL', execution_count=2)
    replay.send(1200030, 'trade', price=100.02, quantity=10, side='BUY', execution_count=2)
    signal = next(s for s in engine.snapshot()['signals'] if s['status'] == 'CONFIRMED')
    assert signal['tier'] == 'C'
    assert signal['evidence']['delta']['confirmed']
    assert signal['evidence']['structure']['confirmed']
    assert not signal['evidence']['footprint']['confirmed']


def test_expiry_uses_fresh_quotes_and_configuration_invalidates_history(engine):
    engine.configure(SignalConfig(min_confidence=40, minimum_executions=2,
                                  max_age_ms=10000, expiry_ms=1000))
    replay = Replay(engine)
    replay.warmup()
    signal = replay.momentum()[0]
    replay.send(1201100, bid=100.03, ask=100.04)
    result = next(s for s in engine.snapshot()['signals'] if s['id'] == signal['id'])
    assert result['status'] == 'EXPIRED'
    assert result['performance']['outcome'] == 'SIGNAL_TIME_EXPIRY'
    assert engine.snapshot()['performance']['samples'] == 1


def test_ten_agent_pipeline_approvals_and_permanent_lifecycle_audit(engine):
    replay = Replay(engine)
    replay.warmup()
    signal = replay.momentum()[0]
    assert set(signal['agent_evidence']) == {'capture', 'footprint', 'delta', 'absorption', 'dom',
                                            'profile', 'structure', 'validation', 'filtering', 'decision'}
    assert signal['agent_evidence']['validation']['approved']
    assert signal['agent_evidence']['filtering']['approved']
    assert signal['agent_evidence']['decision']['details']['classification'] == 'CONFIRMED BUY'
    stages = {row['stage'] for row in engine.history('audit', signal_id=signal['id'])}
    assert {'CAPTURED', 'ANALYZING', 'FILTERED', 'VALIDATED', 'CONFIRMED', 'PUBLISHED', 'ACTIVE'} <= stages
    snapshot = engine.snapshot()
    assert len(snapshot['agents']) == 10
    assert snapshot['pipeline']['confirmed'] == 1
    assert next(row for row in snapshot['agents'] if row['id'] == 'dom')['status'] == 'WAITING'


def test_independent_agent_failure_cannot_publish_confirmed_signal(engine, monkeypatch):
    replay = Replay(engine)
    replay.warmup()
    def fail(ctx, **kwargs):
        raise ArithmeticError('ISOLATED_TEST_FAILURE')
    monkeypatch.setattr(engine.controller.agents['delta'], 'evaluate', fail)
    assert not replay.momentum()
    snapshot = engine.snapshot()
    assert next(row for row in snapshot['agents'] if row['id'] == 'delta')['status'] == 'ERROR'
    assert any(any('delta' in reason for reason in row['reasons']) for row in snapshot['rejected_signals'])
    assert engine.history('rejected')


def test_dom_requirement_and_disabled_tiers_are_enforced(engine):
    engine.configure(SignalConfig(min_confidence=20, minimum_executions=2, max_age_ms=10000,
                                  enabled_tiers=['A'], tier_a_require_dom=True))
    replay = Replay(engine)
    replay.warmup()
    assert not replay.momentum()
    assert not engine.snapshot()['signals']
    assert any('TIER_DISABLED_OR_UNKNOWN' in row['reasons'] for row in engine.history('rejected'))


def test_rejections_persist_after_restart_and_invalid_pagination_fails(engine, tmp_path):
    event = Replay(engine).event(0)
    engine.process(event, BASE + 10001)
    before = engine.history('rejected')
    assert before and 'STALE_OR_FUTURE_EVENT' in before[0]['reasons']
    engine.close()
    reopened = SignalEngine(SignalConfig(), [approval()], tmp_path / 'signals.sqlite3')
    assert reopened.history('rejected')[0]['id'] == before[0]['id']
    assert not any(row['status'] == 'RUNNING' for row in reopened.snapshot()['agents'])
    with pytest.raises(ValueError):
        reopened.history('audit', limit=501)
    reopened.close()


def test_audit_and_history_are_retained_beyond_in_memory_window(engine):
    for index in range(2001):
        signal = {'id': str(index), 'status': 'EXPIRED', 'source': 'heatcharting', 'history': [], 'performance': {}}
        engine.signals[signal['id']] = signal
        engine._persist(signal)
    assert len(engine.signals) == 2000
    assert engine.db.execute('SELECT COUNT(*) FROM signals').fetchone()[0] == 2001
    assert engine.history('signals', offset=2000)[0]['id'] == '0'


def test_queue_delay_cannot_turn_old_event_into_current_signal(engine, monkeypatch):
    event = Replay(engine).event(0, 'trade', price=100, quantity=10, side='BUY')
    monkeypatch.setattr('desitraderpro.institutional.engine.time.time', lambda: (BASE + 10001) / 1000)
    result = engine.process_received(event, received_ms=BASE)
    assert result['reason'] == 'STALE_OR_FUTURE_EVENT'
    assert engine.sources['heatcharting']['flow'].snapshot() == {'available': False}
