"""Two isolated source contexts inside the existing analysis service.

Numerical signals and visual decision support retain separate evidence.
Browser observations never become verified executions or broker orders.
"""
import copy
import hashlib
import heapq
import json
import threading
import time
from collections import OrderedDict, deque
from datetime import datetime
from itertools import islice
from pathlib import Path
from typing import Any

from .calculations import structure
from .engine import SignalEngine
from .models import MarketEvent, SignalConfig
from .visual_engine import VisualSignalEngine

PIPELINE_SOURCES = {'BTCUSDT': 'tradfye', 'XAUUSD': 'heatcharting'}


def pipeline_instrument(instrument):
    if instrument not in PIPELINE_SOURCES:
        raise ValueError('Only BTCUSDT and XAUUSD analysis pipelines are supported')
    return instrument


def proposal_version(signal):
    fields = {name: signal.get(name) for name in
              ('id', 'source', 'symbol', 'bias', 'tier', 'entry', 'stop', 'targets')}
    candidate = signal.get('deterministic_candidate', {})
    fields['market_event'] = candidate.get('market_event')
    fields['tier_conditions'] = candidate.get('tier_conditions', {}).get(signal.get('tier'))
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:24]


def merged_history(stores, kind, offset, limit, signal_id=None):
    """Merge durable pages without loading the permanent audit into memory."""
    if not 0 <= offset <= 1000000 or not 1 <= limit <= 500:
        raise ValueError('Invalid history query')

    def pages(instrument, engine):
        cursor = 0
        while cursor <= 1000000:
            arguments = (kind, cursor, 500)
            rows = engine.history(*arguments, signal_id) if isinstance(engine, SignalEngine) else engine.history(*arguments)
            if not rows:
                return
            for row in rows:
                yield row | {'pipeline_instrument': instrument}
            cursor += len(rows)
            if len(rows) < 500:
                return

    rows = heapq.merge(*(pages(instrument, engine) for instrument, engine in stores.items()),
                       key=lambda row: row.get('timestamp_ms', row.get('created_at_ms', row.get('observed_at_ms', 0))),
                       reverse=True)
    return list(islice(rows, offset, offset + limit))


class DualVisualFacade:
    def __init__(self, manager):
        self.manager = manager

    @property
    def revision(self):
        return sum(engine.revision for engine in self.manager.visuals.values())

    def process(self, payload):
        source = payload.get('source')
        instrument = next((key for key, value in PIPELINE_SOURCES.items() if value == source), None)
        if instrument is None:
            raise ValueError('Unsupported browser observation source')
        result = self.manager.visuals[instrument].process(payload)
        self.manager.enforce_vendor_pause(instrument)
        return result

    def observe_verified_price(self, event):
        instrument = self.manager.route(event)
        return self.manager.visuals[instrument].observe_verified_price(event)

    def configure(self, body):
        # Legacy control remains a shared capture control; independent strategy
        # settings use the instrument routes.
        values = [engine.configure(body) for engine in self.manager.visuals.values()]
        return values[0]

    def maintain(self):
        for engine in self.manager.visuals.values():
            engine.maintain()

    def snapshot(self, captured=None):
        captured = captured if captured is not None else {
            instrument: engine.snapshot() for instrument, engine in self.manager.visuals.items()}
        snapshots = list(captured.values())
        return {'sources': {key: value for row in snapshots for key, value in row['sources'].items()},
                'strategy_agents': [agent for row in snapshots for agent in row.get('strategy_agents', [])],
                'ai_market_decision': next((row.get('ai_market_decision', {}) for row in snapshots if row.get('strategy_agents')), {}),
                'architecture': 'NINE_MAIN_STRATEGY_AGENTS' if self.manager.master_contract else 'LEGACY',
                'rejected_signals': [entry for row in snapshots for entry in row.get('rejected_signals', [])],
                'agents': [agent | {'instrument': instrument}
                           for instrument, snapshot in captured.items()
                           for agent in snapshot['agents']],
                **{name: sorted([entry for row in snapshots for entry in row[name]],
                               key=lambda entry: entry.get('created_at_ms', entry.get('observed_at_ms', 0)),
                               reverse=True)[:500]
                   for name in ('signals', 'observations', 'decisions', 'notifications')},
                'performance': {'samples': 0, 'accuracy': None,
                                'unavailable_reason': 'VISUAL_CANDIDATES_REQUIRE_VERIFIED_EXECUTION_EVIDENCE'},
                'config': snapshots[0]['config'], 'revision': self.revision,
                'processing_ms': max((row['processing_ms'] or 0 for row in snapshots), default=0),
                'origin': 'SOURCE_ISOLATED_LIVE_BROWSER_VISIBLE_EVIDENCE',
                'confidence_is_probability': False}

    def history(self, kind='signals', offset=0, limit=100):
        return merged_history(self.manager.visuals, kind, offset, limit)

    def close(self):
        # Manager owns the stores and closes them once.
        return None


class DualPipelineManager:
    def __init__(self, directory: Path, approvals, approval_error=None, *, master_contract=False):
        self.lock = threading.RLock()
        self.master_contract = master_contract
        self.directory = directory
        self.engines: dict[str, Any] = {}
        self.visuals: dict[str, VisualSignalEngine] = {}
        self.generations: dict[str, int] = {}
        self.events: dict[str, deque[dict]] = {}
        self.review_requested: OrderedDict[tuple, bool] = OrderedDict()
        self.retry_after: dict[tuple, int] = {}
        self.visual_context_last: dict[str, int] = {}
        self.review: Any = None
        self.approval_error = approval_error
        self.closed = False
        self.extra_revision = 0
        self.review_audit: deque[dict] = deque(maxlen=200)
        for instrument, source in PIPELINE_SOURCES.items():
            scoped = directory / 'pipelines' / instrument.lower()
            scoped.mkdir(parents=True, exist_ok=True)
            selected = [row for row in approvals if row.source == source
                        and row.instrument.canonical_symbol == instrument]
            if master_contract:
                from .strategy_archive import StrategyArchive
                self.engines[instrument] = StrategyArchive(SignalConfig.model_validate({'primary_instrument': instrument}), scoped/'signals.sqlite3')
            else:
                self.engines[instrument] = SignalEngine(
                    SignalConfig.model_validate({'primary_instrument': instrument}), selected, scoped / 'signals.sqlite3',
                    extended=True, review_required=False, strict_source_routing=True)
            self.engines[instrument].review_required = self.engines[instrument].config.tradingagents_review_required
            if self.engines[instrument].config.primary_instrument != instrument:
                raise ValueError('Persisted pipeline instrument identity is inconsistent')
            self.visuals[instrument] = VisualSignalEngine(
                scoped / 'visual.sqlite3', sources=(source,), instrument=instrument, preliminary=False, master_contract=master_contract)
            self.generations[instrument] = time.time_ns()
            self.events[instrument] = deque(maxlen=128)
        self.visual = DualVisualFacade(self)

    @property
    def revision(self):
        return sum(engine.revision for engine in self.engines.values()) + self.extra_revision

    def route(self, event):
        instrument = pipeline_instrument(event.instrument.canonical_symbol)
        if event.source != PIPELINE_SOURCES[instrument]:
            raise ValueError('SOURCE_ROUTING_REJECTED:' + instrument + '_REQUIRES_' +
                             PIPELINE_SOURCES[instrument].upper())
        return instrument

    def record_capture_rejection(self, event, reason):
        instrument = pipeline_instrument(event.instrument.canonical_symbol)
        self.engines[instrument].record_capture_rejection(event, reason)

    def record_latency(self, name, milliseconds):
        # Queue/publication are shared application measurements. Provider and
        # strategy latency remain measured by each independent engine.
        for engine in self.engines.values():
            engine.record_latency(name, milliseconds)

    def process_received(self, event, received_ms=None):
        return self.process(event, received_ms=received_ms, processing_ms=int(time.time() * 1000))

    def process(self, event, received_ms=None, processing_ms=None):
        try:
            instrument = self.route(event)
        except ValueError as error:
            self.record_capture_rejection(event, str(error))
            return {'accepted': False, 'reason': str(error), 'revision': self.revision}
        engine = self.engines[instrument]
        result = engine.process(event, received_ms=received_ms, processing_ms=processing_ms)
        if result.get('accepted') and not result.get('duplicate'):
            self.events[instrument].append(event.model_dump(mode='json'))
        self.enforce_vendor_pause(instrument, received_ms)
        return result | {'instrument': instrument, 'revision': self.revision}

    def vendor_paused(self, instrument):
        source = PIPELINE_SOURCES[instrument]
        return self.visuals[instrument].sources[source].get('vendor_feed', {}).get('status') == 'PAUSED'

    def enforce_vendor_pause(self, instrument, now_ms=None):
        if not self.vendor_paused(instrument):
            return
        now = int(time.time()*1000) if now_ms is None else now_ms
        engine = self.engines[instrument]
        with engine.lock:
            for signal in engine.signals.values():
                if signal['status'] in {'DEVELOPING', 'CONFIRMED', 'ACTIVE', 'PUBLISHED'}:
                    engine._transition(signal, 'INVALIDATED', 'VENDOR_FEED_PAUSED_OR_RESYNCING', now)
            engine.db.commit()

    @property
    def config(self):
        return self.engines['XAUUSD'].config

    def capture_config(self):
        """Return a cacheable native capture configuration, with no database reads."""
        configs = {PIPELINE_SOURCES[instrument]: engine.config.model_dump()
                   for instrument, engine in self.visuals.items()}
        enabled = [value for value in configs.values() if value['enabled']]
        shared = dict(next(iter(configs.values())))
        shared.update(enabled=bool(enabled), source_configs=configs,
                      observation_interval_ms=min((value['observation_interval_ms'] for value in enabled), default=1000),
                      analysis_interval_ms=min((value['analysis_interval_ms'] for value in enabled), default=1500))
        return shared

    @property
    def sources(self):
        """Compatibility inspection view; calculations retain isolated engines."""
        return {source: state for engine in self.engines.values()
                for source, state in engine.sources.items()}

    def configure(self, config):
        instrument = pipeline_instrument(config.primary_instrument)
        with self.lock:
            result = self.engines[instrument].configure(config)
            self.generations[instrument] += 1
            self.events[instrument].clear()
            return result

    def configure_pipeline(self, instrument, config):
        if config.primary_instrument != pipeline_instrument(instrument):
            raise ValueError('Configuration instrument must match its pipeline')
        return self.configure(config)

    def review_contexts(self, now_ms=None):
        if self.master_contract:
            return []
        """Bound immutable candidate contexts; never invoke LLMs per tick."""
        now = int(time.time() * 1000) if now_ms is None else now_ms
        contexts = []
        for instrument, engine in self.engines.items():
            if self.vendor_paused(instrument):
                self.enforce_vendor_pause(instrument, now)
                continue
            with engine.lock:
                engine._maintain(now)
                for signal in engine.signals.values():
                    key = (instrument, self.generations[instrument], signal['id'])
                    eligible_status = 'DEVELOPING' if engine.review_required else 'CONFIRMED'
                    if (signal['status'] != eligible_status or not signal.get('rule_confirmed')
                            or key in self.review_requested
                            or self.retry_after.get(key, 0) > now):
                        continue
                    candidate = copy.deepcopy(signal)
                    context = {'candidate_id': signal['id'], 'instrument': instrument,
                               'candidate_version': proposal_version(signal),
                               'source': PIPELINE_SOURCES[instrument],
                               'timeframe': 'M1', 'created_at_ms': signal['timestamp_ms'],
                               'source_timestamp_ms': int(datetime.fromisoformat(signal['source_timestamp']).timestamp() * 1000),
                               'config_generation': self.generations[instrument],
                               'candidate': candidate,
                               'market': {'source': PIPELINE_SOURCES[instrument],
                                          'instrument': instrument, 'timeframe': 'M1',
                                          'metrics': copy.deepcopy(signal.get('metrics', {}))},
                               'events': list(self.events[instrument])[-8:]}
                    # Retain compact but complete tier gates and agent decisions.
                    # Deep footprint cells are evidence detail, not mandatory for
                    # explaining already calculated decisions.
                    if len(json.dumps(context)) > 16000:
                        context['events'] = []
                        context['candidate'] = {name: copy.deepcopy(signal.get(name)) for name in
                            ('id', 'source', 'symbol', 'bias', 'tier', 'entry', 'stop', 'targets',
                             'risk_reward', 'confidence', 'data_quality', 'rule_confirmed',
                             'deterministic_candidate', 'source_timestamp', 'source_event_id')}
                        context['candidate']['agent_evidence'] = {
                            name: {key: value.get(key) for key in
                                   ('agent', 'label', 'status', 'available', 'approved', 'bias', 'reasons')}
                            for name, value in signal.get('agent_evidence', {}).items()}
                    if len(json.dumps(context)) > 16000:
                        context['market']['metrics'] = {name: signal.get('metrics', {}).get(name)
                            for name in ('bar_delta', 'rolling_delta', 'session_cvd', 'delta_percentage',
                                         'footprint', 'absorption', 'structure', 'dom', 'session')}
                    if len(json.dumps(context)) > 16000:
                        signal['review_status'] = 'CONTEXT_TOO_LARGE'
                        engine._persist(signal)
                        continue
                    self.review_requested[key] = True
                    while len(self.review_requested) > 20000:
                        self.review_requested.popitem(last=False)
                    contexts.append(context)
            visual = self.visuals[instrument]
            source = PIPELINE_SOURCES[instrument]
            with visual.lock:
                observed = visual.latest.get(source)
                if (observed and visual._fresh(source, now)
                        and now - self.visual_context_last.get(instrument, 0) >= 120000):
                    candidate_id = 'visual-context-' + instrument.lower() + '-' + hashlib.sha256(
                        (str(observed['evidence_id']) + ':' + str(now // 120000)).encode()).hexdigest()[:24]
                    price = observed['observed_price']
                    context = {'review_kind': 'VISUAL_CONTEXT', 'candidate_id': candidate_id,
                        'instrument': instrument, 'source': source, 'timeframe': 'M1',
                        'created_at_ms': now, 'observed_at_ms': observed['observed_at_ms'],
                        'source_timestamp_ms': observed.get('source_timestamp_ms'),
                        'source_timestamp_verified': False,
                        'config_generation': self.generations[instrument],
                        'candidate': {'id': candidate_id, 'source': source, 'symbol': instrument,
                                      'bias': None, 'status': 'DEVELOPING', 'data_quality': 'VISUAL_ONLY',
                                      'entry': price, 'stop': None, 'targets': [],
                                      'actionable': False, 'rule_confirmed': False},
                        'market': {'instrument': instrument, 'source': source, 'timeframe': 'M1',
                                   'observed_price': price, 'observed_at_ms': observed['observed_at_ms'],
                                   'fields': copy.deepcopy(observed.get('fields', {})),
                                   'quality_flags': copy.deepcopy(observed.get('quality_flags', [])),
                                   'data_quality': 'VISUAL_OBSERVATION_UNVERIFIED_EXECUTIONS',
                                   'missing_evidence': ['VERIFIED_AGGRESSOR_EXECUTIONS', 'GENUINE_DOM',
                                                        'VERIFIED_SOURCE_CLOCK'],
                                   'scope': 'CONTEXT_ONLY_NO_ACTIONABLE_SIGNAL'},
                        'events': []}
                    if len(json.dumps(context)) <= 16000:
                        self.visual_context_last[instrument] = now
                        contexts.append(context)
        return contexts

    def review_enqueue_failed(self, context):
        if context.get('review_kind') == 'VISUAL_CONTEXT':
            self.visual_context_last[context['instrument']] -= 115000
            return
        key = (context['instrument'], context['config_generation'], context['candidate_id'])
        self.review_requested.pop(key, None)

    def _fresh_candidate(self, instrument, signal, now):
        """Recompute mandatory evidence from current source state, without fetching."""
        engine = self.engines[instrument]
        source = PIPELINE_SOURCES[instrument]
        state = engine.sources.get(source)
        if not state or not self.events[instrument]:
            return None, None
        event = MarketEvent.model_validate(self.events[instrument][-1])
        flow = state['flow'].snapshot()
        if not flow.get('available'):
            return None, None
        references = state['references'] if engine._fresh(state['reference_ms'], now) else {}
        market = structure(flow, state['flow'].bars, references, event.instrument.tick_size)
        context = {'event': event, 'now': now, 'config': engine.config, 'flow': flow,
                   'strict_source_routing': True,
                   'market': market, 'prior_bars': list(state['flow'].bars)[:-1],
                   'dom': state['dom'].snapshot(now), 'references': references,
                   'source_state': state, 'quote_synchronized': engine._synchronized(state, now),
                   'sources': [{'source': source, 'instrument': event.instrument,
                                'quote': state['quote'], 'quote_ms': state['quote_ms'],
                                'gap': state['gap'], 'last_ms': state['last_ms'],
                                'session': state['flow'].session}]}
        results = engine.controller.analyze(context)
        if not market.get('available'):
            return None, context
        candidate = copy.deepcopy(signal.get('deterministic_candidate', {}))
        market_event = candidate.get('market_event', {})
        if (market_event.get('session_id') != state['session_id']
                or market_event.get('bar_minute') != flow['bar']['minute']):
            return None, context
        bullish = signal['bias'] == 'BUY'
        sign, label, side = (1, 'bullish', 'buy') if bullish else (-1, 'bearish', 'sell')
        market = results['structure']['details'].get('market', market)
        footprint = results['footprint']['details'].get('footprint', {})
        stacked = footprint.get(side + '_stack', 0) >= engine.config.stacked_levels
        response = market['bullish_swing_break' if bullish else 'bearish_swing_break']
        sweep = market['bullish_sweep' if bullish else 'bearish_sweep']
        delta_sign = flow['delta'] * sign > 0
        delta = delta_sign and (flow[label + '_divergence'] or flow['rolling_delta'] * sign > 0)
        baseline = flow['baseline']
        activity = baseline['available'] and flow['bar']['executions'] >= engine.config.minimum_executions
        volume = activity and flow['bar']['buy'] + flow['bar']['sell'] > baseline['volume']
        expansion = activity and delta_sign and abs(flow['delta']) > baseline['absolute_delta']
        absorbed = results['absorption']['details'].get('absorption', {})
        absorption_row = absorbed.get(label, {})
        absorption = (absorption_row.get('score', 0) >= engine.config.absorption_confirm_score
                      and absorption_row.get('components', {}).get('aggression_at_extreme', 0) > 0
                      and absorption_row.get('confirmed_price_response', False))
        dom = results['dom']['details'].get('dom', {})
        replenishments = [row for row in dom.get('replenishments', [])
                          if row['side'] == ('BID' if bullish else 'ASK') and
                          abs(row['price'] - market['reference_low' if bullish else 'reference_high']) <= 3 * event.instrument.tick_size]
        dom_confirm = bool(replenishments) and response
        displacement = market['displacement_ticks'] * sign >= engine.config.displacement_ticks
        profile = results['profile']['details'].get('profile', flow['profile'])
        levels = dict(references)
        for name in ('poc', 'vah', 'val', 'vwap'):
            if profile.get(name) is not None:
                levels.setdefault('observed_' + name, profile[name])
        for name in ('hvn', 'lvn'):
            levels.update({f'observed_{name}_{index}': value for index, value in enumerate(profile.get(name, []))})
        interaction = any(flow['bar']['low'] <= price <= flow['bar']['high']
                          for name, price in levels.items()
                          if any(token in name for token in ('poc', 'vah', 'val', 'hvn', 'lvn')))
        conditions = {'A': {'liquidity_event': sweep, 'absorption': absorption, 'delta': delta,
                            'footprint': stacked, 'price': response,
                            'dom_required': engine.config.tier_a_require_dom, 'dom': dom_confirm},
                      'B': {'displacement': displacement, 'stacked': stacked, 'delta_expansion': expansion,
                            'structure': response, 'volume': volume},
                      'C': {'profile_interaction': interaction, 'order_flow': stacked or delta, 'price': response}}
        confirms = {'footprint': stacked and delta_sign, 'delta': delta, 'absorption': absorption,
                    'dom': dom_confirm, 'structure': response}
        scores = {group: engine.config.group_weights[group] if confirms[group] else 0 for group in confirms}
        weight = sum(engine.config.group_weights.values())
        raw = sum(scores.values()) - max(0, scores['footprint'] + scores['delta'] - weight * .35)
        candidate.update(duplicate=False, status=signal['status'], tier_conditions=conditions,
                         activity=activity, confirms=confirms, confidence=round(100 * raw / weight, 2),
                         quote_fresh=engine._fresh(state['quote_ms'], now),
                         trade_fresh=engine._fresh(flow['timestamp_ms'], now),
                         source_sync=not state['gap'] and engine._synchronized(state, now)
                                     and state['quote_ms'] is not None
                                     and abs(state['quote_ms'] - flow['timestamp_ms']) <= engine.config.max_skew_ms)
        candidate['entry'] = state['quote'][1 if bullish else 0] if candidate['quote_fresh'] else event.price
        candidate['stop'] = market['sweep_low' if bullish else 'sweep_high'] - sign * event.instrument.tick_size
        targets = sorted(((name, price) for name, price in levels.items()
                          if candidate['entry'] is not None and (price - candidate['entry']) * sign > 0),
                         key=lambda row: abs(row[1] - candidate['entry']))
        distinct: list[dict] = []
        for name, price in targets:
            if not any(abs(price - target['price']) < event.instrument.tick_size / 2 for target in distinct):
                distinct.append({'price': price, 'basis': name})
            if len(distinct) == 3:
                break
        candidate['targets'] = distinct
        return candidate, context

    def complete_review(self, result, now_ms=None):
        """A review cannot revive terminal or changed candidates."""
        now = int(time.time() * 1000) if now_ms is None else now_ms
        instrument = pipeline_instrument(result.get('instrument'))
        engine = self.engines[instrument]
        with engine.lock:
            if result.get('review_kind') == 'VISUAL_CONTEXT':
                valid = (result.get('source') == PIPELINE_SOURCES[instrument]
                         and result.get('config_generation') == self.generations[instrument])
                reason = 'CONTEXT_ONLY_NO_SIGNAL_PUBLICATION' if valid else 'CONTEXT_SOURCE_OR_GENERATION_CHANGED'
                engine._audit(result.get('candidate_id'), result.get('source'), None, now,
                              'REVIEW_CONTEXT_COMPLETED', reason)
                engine.db.commit()
                self.extra_revision += 1
                return {'candidate_id': result.get('candidate_id'), 'instrument': instrument,
                        'approved': False, 'actionable': False, 'context_completed': valid,
                        'reasons': [reason]}
            engine._maintain(now)
            signal = engine.signals.get(result.get('candidate_id'))
            if not engine.review_required:
                valid = bool(signal and result.get('source') == PIPELINE_SOURCES[instrument]
                             and result.get('config_generation') == self.generations[instrument]
                             and isinstance(result.get('candidate'), dict)
                             and proposal_version(result['candidate']) == proposal_version(signal))
                if valid and signal is not None:
                    signal['review_status'] = 'ADVISORY_' + result.get('status', 'ERROR')
                    signal['tradingagents_review'] = copy.deepcopy(result)
                    engine._persist(signal)
                    engine.revision += 1
                reason = 'ADVISORY_REVIEW_NO_SIGNAL_MUTATION' if valid else 'ADVISORY_CONTEXT_MISMATCH'
                engine._audit(result.get('candidate_id'), result.get('source'),
                              signal.get('source_event_id') if signal else None, now,
                              'ADVISORY_REVIEW_COMPLETED', reason)
                engine.db.commit()
                self.extra_revision += 1
                return {'candidate_id': result.get('candidate_id'), 'instrument': instrument,
                        'approved': False, 'context_completed': valid, 'advisory': True,
                        'reasons': [reason]}
            reasons = []
            if self.vendor_paused(instrument):
                self.enforce_vendor_pause(instrument, now)
                reasons.append('VENDOR_FEED_PAUSED_OR_RESYNCING')
            elif not signal:
                reasons.append('REVIEW_CANDIDATE_MISSING')
            elif result.get('source') != PIPELINE_SOURCES[instrument]:
                reasons.append('REVIEW_SOURCE_MISMATCH')
            elif result.get('config_generation') != self.generations[instrument]:
                reasons.append('REVIEW_CONFIGURATION_CHANGED')
            elif signal['status'] != 'DEVELOPING':
                reasons.append('REVIEW_CANDIDATE_TERMINAL_OR_ALREADY_PUBLISHED')
            elif now - signal['timestamp_ms'] >= engine.config.expiry_ms:
                engine._transition(signal, 'EXPIRED', 'REVIEW_COMPLETED_AFTER_EXPIRY', now)
                reasons.append('REVIEW_CANDIDATE_EXPIRED')
            elif result.get('status') not in ('APPROVED', 'CONFIRMED') or result.get('direction') != signal['bias']:
                signal['review_status'] = result.get('status', 'ERROR')
                signal['tradingagents_review'] = copy.deepcopy(result)
                if result.get('status') in ('REJECTED', 'NO TRADE', 'NO_TRADE', 'DISAGREED'):
                    engine._transition(signal, 'REJECTED', 'TRADINGAGENTS_REVIEW_REJECTED', now)
                else:
                    engine._persist(signal)
                    key = (instrument, self.generations[instrument], signal['id'])
                    self.review_requested.pop(key, None)
                    self.retry_after[key] = now + 5000
                reasons.append('TRADINGAGENTS_REVIEW_NOT_APPROVED')
            else:
                state = engine.sources.get(signal['source'])
                reviewed = result.get('candidate')
                candidate, context = self._fresh_candidate(instrument, signal, now)
                if candidate is not None and context is not None:
                    filtered = engine.controller.filter(candidate, context)
                    decision = engine.controller.decide(candidate, filtered, context)
                refreshed = {**signal, **(candidate or {}), 'deterministic_candidate': candidate or {}}
                if (not isinstance(reviewed, dict) or proposal_version(reviewed) != proposal_version(signal)
                        or candidate is None or proposal_version(reviewed) != proposal_version(refreshed)):
                    reasons.append('REVIEW_PROPOSAL_CHANGED_OR_CURRENT_EVIDENCE_UNAVAILABLE')
                    key = (instrument, self.generations[instrument], signal['id'])
                    self.review_requested.pop(key, None)
                    signal['review_status'] = 'PROPOSAL_CHANGED'
                    signal['tradingagents_review'] = copy.deepcopy(result)
                    if candidate is not None and context is not None:
                        signal['rule_confirmed'] = decision.get('approved', False)
                        for field in ('entry', 'stop', 'targets', 'confidence'):
                            signal[field] = candidate[field]
                        risk = abs(signal['entry'] - signal['stop']) if signal['entry'] is not None else 0
                        signal['risk_reward'] = [round(abs(target['price'] - signal['entry']) / risk, 3)
                                                 for target in signal['targets']] if risk else []
                        signal['deterministic_candidate'] = candidate
                        signal['agent_evidence'] = {**context['agent_results'], 'filtering': filtered,
                                                   'decision': decision,
                                                   'capture': signal['agent_evidence'].get('capture', {})}
                        signal['updated_ms'] = now
                    else:
                        signal['rule_confirmed'] = False
                    engine._persist(signal)
                else:
                    if not signal.get('rule_confirmed') or not decision.get('approved'):
                        reasons.extend(decision.get('reasons', ['DETERMINISTIC_RECHECK_FAILED']))
                        signal['rule_confirmed'] = False
                if not reasons and (not state or (state['quote'][0 if signal['bias'] == 'BUY' else 1] - signal['stop']) * (1 if signal['bias'] == 'BUY' else -1) <= 0):
                    reasons.append('REVIEW_STRUCTURAL_STOP_BREACHED')
                if not reasons and candidate is not None and context is not None and state is not None:
                    signal.update(status='CONFIRMED', direction=signal['bias'], confirmed_ms=now,
                                  updated_ms=now, review_status='APPROVED',
                                  tradingagents_review=copy.deepcopy(result))
                    signal['agent_evidence'] = {**context['agent_results'], 'filtering': filtered,
                                               'decision': decision,
                                               'capture': signal['agent_evidence'].get('capture', {})}
                    signal['deterministic_candidate'] = candidate
                    signal['confidence'] = candidate['confidence']
                    market_event = candidate['market_event']
                    engine.recent_confirmations[(signal['source'], signal['bias'])] = (
                        now, market_event['anchor'], market_event['bar_minute'])
                    signal['performance'] = {'mfe': 0., 'mae': 0., 'target_hits': [], 'outcome': None,
                        'spread': state['quote'][1] - state['quote'][0],
                        'commission_per_unit': engine.config.simulated_commission_per_unit,
                        'slippage_price': engine.config.simulated_slippage_ticks * state['approval'].instrument.tick_size,
                        'simulation_entry': signal['entry'] + (1 if signal['bias'] == 'BUY' else -1) * engine.config.simulated_slippage_ticks * state['approval'].instrument.tick_size,
                        'coverage': 'CONTINUOUS_VERIFIED_QUOTES_ONLY'}
                    for stage in ('VALIDATED', 'CONFIRMED', 'PUBLISHED', 'ACTIVE'):
                        engine._audit(signal['id'], signal['source'], signal['source_event_id'], now,
                                      stage, 'UPSTREAM_REVIEW_AND_FRESH_MANDATORY_CHECKS_PASSED')
                    signal['history'].append({'status': 'CONFIRMED', 'timestamp_ms': now,
                                              'reason': 'TRADINGAGENTS_REVIEW_APPROVED'})
                    engine._persist(signal)
                    engine.revision += 1
            row = {'candidate_id': result.get('candidate_id'), 'instrument': instrument,
                   'source': result.get('source'), 'timestamp_ms': now,
                   'approved': not reasons, 'reasons': reasons}
            self.review_audit.append(row)
            engine._audit(result.get('candidate_id'), result.get('source'),
                          signal.get('source_event_id') if signal else None, now,
                          'REVIEW_APPROVED' if not reasons else 'REVIEW_REJECTED', '; '.join(reasons))
            engine.db.commit()
            self.extra_revision += 1
            return row

    def maintain(self):
        for engine in self.engines.values():
            engine.maintain()

    def snapshot(self):
        pipelines = {}
        for instrument, engine in self.engines.items():
            row = engine.snapshot()
            row['sources'] = [source for source in row['sources']
                              if source['source'] == PIPELINE_SOURCES[instrument]]
            row.update(instrument=instrument, source=PIPELINE_SOURCES[instrument], timeframe='M1',
                       config_generation=self.generations[instrument],
                       source_state=row['sources'][0] if row['sources'] else {},
                       visual=self.visuals[instrument].snapshot(),
                       review=self.review.snapshot(instrument) if self.review else
                       {'status': 'UNAVAILABLE', 'enabled': False, 'error': 'REVIEW_SERVICE_UNAVAILABLE'})
            if self.master_contract:
                visual = row['visual']
                row['agents'] = [agent | {'id': agent['key'], 'instrument': instrument} for agent in visual['strategy_agents']]
                row['architecture'] = 'NINE_MAIN_STRATEGY_AGENTS'
                validation = visual['broker_validation']
                quote = bool(validation.get('quotes'))
                row['sources'] = [{'source': PIPELINE_SOURCES[instrument], 'instrument': instrument,
                    'status': 'VERIFIED_MT5_QUOTE' if quote else 'VISUAL_ONLY' if visual.get('chart_image') else 'UNAVAILABLE',
                    'fields': {'quote': quote, 'trade': False, 'book': False, 'reference': quote},
                    'reason': 'BROKER_OHLC_AND_VISIBLE_CHART_CONTEXT' if quote else 'VERIFIED_MT5_QUOTE_UNAVAILABLE',
                    'provider_verified': quote, 'quote_source': 'MT5' if quote else None}]
                row['rejected_signals'] = visual.get('rejected_signals', [])
            row['pipeline']['confirmed'] = sum(bool(signal.get('confirmed_ms')) for signal in row['signals'])
            row['pipeline']['confirmed_signals'] = row['pipeline']['confirmed']
            for agent in row['agents']:
                agent['instrument'] = instrument
                agent['sources'] = {key: value for key, value in agent.get('sources', {}).items()
                                    if key == PIPELINE_SOURCES[instrument]}
                if agent['id'] == 'decision':
                    agent['confirmed'] = row['pipeline']['confirmed']
            row['agent_results'] = {key: value for key, value in row['agent_results'].items()
                                    if key == PIPELINE_SOURCES[instrument]}
            pipelines[instrument] = row
        # Each pipeline snapshot already owns its values. Only this outer map changes.
        legacy = dict(pipelines['XAUUSD'])
        legacy.update(instrument_pipelines=pipelines, analysis_only=True, revision=self.revision,
                      sources=sorted([source for row in pipelines.values() for source in row['sources']],
                                     key=lambda source: source['source']),
                      signals=sorted([signal for row in pipelines.values() for signal in row['signals']],
                                     key=lambda signal: signal.get('timestamp_ms', 0), reverse=True),
                      rejected_signals=[signal | {'pipeline_instrument': instrument}
                                        for instrument, row in pipelines.items() for signal in row['rejected_signals']],
                      review_audit=list(self.review_audit))
        return legacy

    def history(self, kind='signals', offset=0, limit=100, signal_id=None, instrument=None):
        if instrument is not None:
            return self.engines[pipeline_instrument(instrument)].history(kind, offset, limit, signal_id)
        return merged_history(self.engines, kind, offset, limit, signal_id)

    def close(self):
        if not self.closed:
            self.closed = True
            for engine in self.engines.values():
                engine.close()
            for visual in self.visuals.values():
                visual.close()
