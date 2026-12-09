"""Source-isolated, analysis-only signals over approved authoritative events.

Replay fixtures belong in tests. This module never reads browser sessions or calls
broker execution. Research scores and simulations are explicitly uncalibrated.
"""
import copy
import hashlib
import json
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from statistics import mean

from .agents import MasterSignalController
from .calculations import ExecutionFlow, LiquidityIntelligence, structure
from .models import MarketEvent, SignalConfig

ACTIVE = {'DEVELOPING', 'CONFIRMED'}


class SignalEngine:
    def __init__(self, config: SignalConfig, approvals: list, database: Path, *, extended=False,
                 review_required=False, strict_source_routing=False):
        self.review_required = review_required
        self.strict_source_routing = strict_source_routing
        self.lock = threading.RLock()
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS signals (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS rejected_candidates (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS signal_audit (id INTEGER PRIMARY KEY, signal_id TEXT, source TEXT, event_id TEXT, timestamp_ms INTEGER, stage TEXT, reason TEXT)')
        self.db.execute('CREATE INDEX IF NOT EXISTS signal_audit_signal ON signal_audit(signal_id,id)')
        saved = self.db.execute('SELECT payload FROM settings WHERE id=1').fetchone()
        self.config = SignalConfig.model_validate_json(saved[0]) if saved else config
        if saved is None:
            self.db.execute('INSERT INTO settings VALUES (1,?)', (self.config.model_dump_json(),))
            self.db.commit()
        self.approvals = {row.source: row for row in approvals}
        self.controller = MasterSignalController(self.config, extended=extended)
        self.rejected = OrderedDict((key, json.loads(payload)) for key, payload in
                                    self.db.execute('SELECT id,payload FROM rejected_candidates ORDER BY rowid DESC LIMIT 500').fetchall()[::-1])
        self.recent_confirmations: dict[tuple, tuple] = {}
        self.sources = {key: self._source(row) for key, row in self.approvals.items()}
        self.signals = OrderedDict((key, json.loads(payload)) for key, payload in
                                   self.db.execute('SELECT id,payload FROM signals ORDER BY rowid DESC LIMIT 2000').fetchall()[::-1])
        self.latency: dict[str, deque[float]] = {key: deque(maxlen=1000) for key in
                        ('provider_age_ms', 'normalization_ms', 'queue_ms', 'strategy_ms', 'publication_ms')}
        self.revision = 0
        self.last_now = int(time.time() * 1000)
        self.closed = False
        # An application restart breaks observation coverage. Preserve history,
        # but never resume a confirmed observation across an unobserved interval.
        for signal in self.signals.values():
            if signal['status'] in ACTIVE:
                self._transition(signal, 'INVALIDATED', 'APPLICATION_RESTART_COVERAGE_GAP', self.last_now)

    def _source(self, approval):
        return {'approval': approval, 'flow': ExecutionFlow(self.config, approval.instrument),
                'clock_offset_ms': approval.clock_offset_ms,
                'dom': LiquidityIntelligence(self.config, approval.instrument.tick_size),
                'session_id': None, 'retired_sessions': set(), 'sequence': 0, 'last_ms': None,
                'received_ms': None, 'fields': {}, 'references': {}, 'reference_ms': None,
                'provider_event_age_ms': None, 'last_strategy_ms': None,
                'seen': OrderedDict(), 'gap': False, 'rejections': 0, 'last_reason': None,
                'quote': None, 'quote_ms': None}

    def record_latency(self, name, milliseconds):
        with self.lock:
            if name in self.latency and milliseconds >= 0:
                self.latency[name].append(float(milliseconds))

    def _persist(self, signal):
        self.db.execute('INSERT OR REPLACE INTO signals VALUES (?,?)',
                        (signal['id'], json.dumps(signal, allow_nan=False)))
        self.db.commit()
        if len(self.signals) > 2000:
            self.signals.popitem(last=False)

    def _audit(self, signal_id, source, event_id, now, stage, reason=''):
        self.db.execute('INSERT INTO signal_audit(signal_id,source,event_id,timestamp_ms,stage,reason) VALUES (?,?,?,?,?,?)',
                        (signal_id, source, event_id, now, stage, reason))

    def _record_candidate_rejection(self, event, candidate, reasons, agent_decisions, now):
        token = f'{candidate.get("id") or event.session_id}|{event.source}|{candidate.get("bias", "DATA")}|{"|".join(sorted(reasons))}'
        identity = hashlib.sha256(token.encode()).hexdigest()[:24]
        if identity in self.rejected:
            return
        row = {'id': identity, 'signal_id': candidate.get('id'), 'source': event.source,
               'event_id': event.event_id, 'bias': candidate.get('bias'), 'tier': candidate.get('tier'),
               'timestamp_ms': now, 'reasons': list(reasons), 'agent_decisions': agent_decisions,
               'entry': candidate.get('entry'), 'stop': candidate.get('stop'), 'confidence': candidate.get('confidence'),
               'status': 'REJECTED'}
        self.rejected[identity] = row
        self.db.execute('INSERT OR IGNORE INTO rejected_candidates VALUES (?,?)', (identity, json.dumps(row, allow_nan=False)))
        self._audit(candidate.get('id'), event.source, event.event_id, now, 'REJECTED', '; '.join(reasons))
        self.db.commit()
        if len(self.rejected) > 500:
            self.rejected.popitem(last=False)

    def record_capture_rejection(self, event, reason):
        with self.lock:
            now = int(time.time() * 1000)
            self.controller.record_capture(event, False, reason, now)
            self._record_candidate_rejection(event, {}, [reason], {}, now)
            self.revision += 1

    def _transition(self, signal, status, reason, now):
        signal['status'], signal['updated_ms'] = status, now
        signal['history'].append({'status': status, 'reason': reason, 'timestamp_ms': now})
        if status != 'CONFIRMED' and not signal.get('confirmed_ms'):
            signal['direction'] = None
        if status not in ACTIVE and signal.get('confirmed_ms') and not signal['performance'].get('outcome'):
            signal['performance'].update(outcome='CENSORED', reason=reason)
        self._audit(signal['id'], signal['source'], signal.get('source_event_id'), now,
                    'TARGET_HIT' if reason.startswith('TARGET_') else status, reason)
        self._persist(signal)
        self.revision += 1

    def _invalidate_source(self, source, reason, now):
        for signal in self.signals.values():
            if signal['source'] == source and signal['status'] in ACTIVE:
                self._transition(signal, 'INVALIDATED', reason, now)

    def _reject(self, state, reason, now, gap=False, event=None):
        state['rejections'] += 1
        state['last_reason'] = reason
        if gap:
            state['gap'] = True
            self._invalidate_source(state['approval'].source, reason, now)
        self.revision += 1
        if event is not None:
            self.controller.record_capture(event, False, reason, now)
            self._record_candidate_rejection(event, {}, [reason], {}, now)
        return {'accepted': False, 'reason': reason, 'revision': self.revision}

    def process_received(self, event: MarketEvent, received_ms=None):
        return self.process(event, received_ms=received_ms, processing_ms=int(time.time() * 1000))

    def process(self, event: MarketEvent, received_ms=None, processing_ms=None):
        started = time.perf_counter()
        received = int(time.time() * 1000) if received_ms is None else received_ms
        now = received if processing_ms is None else processing_ms
        with self.lock:
            self.last_now = max(self.last_now, now) if received_ms is None else now
            state = self.sources.get(event.source)
            if state is None:
                self.controller.record_capture(event, False, 'NO_APPROVED_SOURCE', now)
                self._record_candidate_rejection(event, {}, ['NO_APPROVED_SOURCE'], {}, now)
                self.revision += 1
                return {'accepted': False, 'reason': 'NO_APPROVED_SOURCE', 'revision': self.revision}
            approval = state['approval']
            if event.instrument != approval.instrument or event.kind not in approval.fields:
                return self._reject(state, 'UNAPPROVED_INSTRUMENT_OR_FIELD', now, event=event)
            digest = hashlib.sha256(event.model_dump_json().encode()).hexdigest()
            key = (event.session_id, event.event_id)
            if key in state['seen']:
                if state['seen'][key] != digest:
                    return self._reject(state, 'CONFLICTING_EVENT_IDENTITY', now, True, event)
                self.controller.record_capture(event, True, 'EXACT_DUPLICATE_ACKNOWLEDGED', now, duplicate=True)
                return {'accepted': True, 'duplicate': True, 'revision': self.revision}
            stamp = int(event.timestamp.timestamp() * 1000) + approval.clock_offset_ms
            age = now - stamp
            if age > self.config.max_age_ms or age < -self.config.max_skew_ms:
                return self._reject(state, 'STALE_OR_FUTURE_EVENT', now, event=event)
            if event.session_id != state['session_id']:
                if event.session_id in state['retired_sessions'] or event.sequence != 1:
                    return self._reject(state, 'NEW_STREAM_REQUIRES_SEQUENCE_ONE', now, event=event)
                if state['session_id'] is not None:
                    state['retired_sessions'].add(state['session_id'])
                    self._invalidate_source(event.source, 'SOURCE_STREAM_RESET', now)
                if len(state['retired_sessions']) >= 1000:
                    return self._reject(state, 'STREAM_RESET_LIMIT_RESTART_REQUIRED', now, True, event)
                retired = state['retired_sessions']
                state = self._source(approval)
                state['retired_sessions'] = retired
                state['session_id'] = event.session_id
                self.sources[event.source] = state
            if state['gap']:
                return self._reject(state, 'SOURCE_GAP_REQUIRES_NEW_STREAM', now, event=event)
            if event.sequence != state['sequence'] + 1:
                return self._reject(state, 'MISSING_OR_OUT_OF_ORDER_SEQUENCE', now, True, event)
            if state['last_ms'] is not None and stamp < state['last_ms']:
                return self._reject(state, 'OUT_OF_ORDER_TIMESTAMP', now, True, event)
            if state['last_ms'] is not None and stamp - state['last_ms'] > self.config.max_age_ms:
                return self._reject(state, 'UNOBSERVED_INTERVAL_REQUIRES_NEW_STREAM', now, True, event)
            try:
                if event.kind == 'trade':
                    state['flow'].add(event, stamp)
                    state['dom'].execution(event, stamp)
                elif event.kind == 'book':
                    state['dom'].book(event, stamp)
                elif event.kind == 'quote':
                    state['quote'], state['quote_ms'] = (event.bid, event.ask), stamp
                else:
                    state['references'], state['reference_ms'] = dict(event.references), stamp
            except ValueError:
                return self._reject(state, 'CALCULATION_COVERAGE_LIMIT', now, True, event)
            state['sequence'], state['last_ms'], state['received_ms'] = event.sequence, stamp, received
            state['provider_event_age_ms'] = received - stamp
            state['fields'][event.kind] = stamp
            state['last_reason'] = None
            state['seen'][key] = digest
            if len(state['seen']) > 20000:
                state['seen'].popitem(last=False)
            self.record_latency('provider_age_ms', max(0, received - stamp))
            self.controller.record_capture(event, True, 'VALIDATED_SOURCE_EVENT', now)
            self._maintain(now)
            self._evaluate(event, state, now)
            self.revision += 1
            state['last_strategy_ms'] = (time.perf_counter() - started) * 1000
            self.record_latency('strategy_ms', state['last_strategy_ms'])
            return {'accepted': True, 'duplicate': False, 'revision': self.revision}

    def _fresh(self, stamp, now):
        return stamp is not None and -self.config.max_skew_ms <= now - stamp <= self.config.max_age_ms

    def _synchronized(self, state, now):
        if state['gap'] or not self._fresh(state['quote_ms'], now):
            return False
        midpoint = mean(state['quote'])
        for other in self.sources.values():
            if other is state or other['gap'] or not self._fresh(other['quote_ms'], now):
                continue
            # Compare prices, never add quantities from independent provider books.
            if abs(state['quote_ms'] - other['quote_ms']) > self.config.max_skew_ms:
                return False
            if abs(midpoint - mean(other['quote'])) > self.config.max_source_deviation_ticks * state['approval'].instrument.tick_size:
                return False
        return True

    def _evaluate(self, event, state, now):
        flow = state['flow'].snapshot()
        references = state['references'] if self._fresh(state['reference_ms'], now) else {}
        market = structure(flow, state['flow'].bars, references, event.instrument.tick_size)
        prior = list(state['flow'].bars)[:-1]
        dom = state['dom'].snapshot(now)
        context = {'event': event, 'now': now, 'config': self.config, 'flow': flow,
                   'strict_source_routing': self.strict_source_routing,
                   'market': market, 'prior_bars': prior, 'dom': dom, 'references': references,
                   'source_state': state, 'quote_synchronized': self._synchronized(state, now),
                   'sources': [{'source': key, 'instrument': row['approval'].instrument,
                                'quote': row['quote'], 'quote_ms': row['quote_ms'], 'gap': row['gap'],
                                'last_ms': row['last_ms'], 'session': row['flow'].session}
                               for key, row in self.sources.items()]}
        agent_results = self.controller.analyze(context)
        if not flow.get('available') or not self._fresh(flow['timestamp_ms'], now):
            return
        if flow['bar']['minute'] != state['last_ms'] // 60000:
            return
        market = agent_results['structure']['details'].get('market', market)
        if not market.get('available'):
            return
        absorbed = agent_results['absorption']['details'].get('absorption', {'available': False})
        exhausted = agent_results['absorption']['details'].get('exhaustion', {'available': False})
        dom = agent_results['dom']['details'].get('dom', {'available': False})
        flow.update({key: value for key, value in agent_results['delta']['details'].items()
                     if key in flow})
        footprint_result = agent_results['footprint']['details'].get('footprint',
                            {'available': False, 'buy_stack': 0, 'sell_stack': 0, 'comparisons': []})
        profile_result = agent_results['profile']['details'].get('profile', flow['profile'])
        for bias in ('BUY', 'SELL'):
            bullish = bias == 'BUY'
            label, side = ('bullish', 'buy') if bullish else ('bearish', 'sell')
            response = market['bullish_swing_break' if bullish else 'bearish_swing_break']
            sweep = market['bullish_sweep' if bullish else 'bearish_sweep']
            footprint = footprint_result
            stacked = footprint[side + '_stack'] >= self.config.stacked_levels
            delta_sign = flow['delta'] > 0 if bullish else flow['delta'] < 0
            delta_confirm = delta_sign and (flow[label + '_divergence'] or
                                            flow['rolling_delta'] * (1 if bullish else -1) > 0)
            base = flow['baseline']
            activity = base['available'] and flow['bar']['executions'] >= self.config.minimum_executions
            volume = activity and flow['bar']['buy'] + flow['bar']['sell'] > base['volume']
            expansion = activity and delta_sign and abs(flow['delta']) > base['absolute_delta']
            absorption_row = absorbed.get(label, {})
            absorption_confirm = (absorption_row.get('score', 0) >= self.config.absorption_confirm_score
                                  and absorption_row.get('components', {}).get('aggression_at_extreme', 0) > 0
                                  and absorption_row.get('confirmed_price_response', False))
            book_side = 'BID' if bullish else 'ASK'
            replenishments = [row for row in dom.get('replenishments', []) if row['side'] == book_side
                               and abs(row['price'] - market['reference_low' if bullish else 'reference_high']) <= 3 * event.instrument.tick_size]
            dom_confirm = bool(replenishments) and response
            displacement = market['displacement_ticks'] * (1 if bullish else -1) >= self.config.displacement_ticks
            profile = profile_result
            levels = dict(references)
            for name in ('poc', 'vah', 'val', 'vwap'):
                if profile.get(name) is not None:
                    levels.setdefault('observed_' + name, profile[name])
            for name in ('hvn', 'lvn'):
                levels.update({f'observed_{name}_{i}': value for i, value in enumerate(profile.get(name, []))})
            bar = flow['bar']
            profile_names = ('poc', 'vah', 'val', 'hvn', 'lvn')
            interaction = any(bar['low'] <= price <= bar['high'] for name, price in levels.items()
                              if any(token in name for token in profile_names))
            qualifies_a = sweep and absorption_confirm and delta_confirm and stacked and response and (dom_confirm or not self.config.tier_a_require_dom)
            qualifies_b = stacked and displacement and expansion and volume and response
            qualifies_c = interaction and response and (stacked or delta_confirm)
            tier = ('A' if qualifies_a else 'B' if qualifies_b else 'C' if qualifies_c else
                    'A' if sweep and absorption_row.get('score', 0) >= 7 else
                    'B' if stacked and displacement else None)
            if tier is None:
                continue
            confirms = {'footprint': stacked and delta_sign, 'delta': delta_confirm,
                        'absorption': absorption_confirm, 'dom': dom_confirm, 'structure': response}
            availability = {'footprint': footprint['available'], 'delta': True,
                            'absorption': absorbed.get('available', False), 'dom': dom['available'], 'structure': True}
            scores = {group: self.config.group_weights[group] if confirms[group] else 0 for group in confirms}
            raw = sum(scores.values())
            # Footprint and delta share the same executions: cap their combined
            # contribution at 35% of total configured weight, not two full votes.
            total_weight = sum(self.config.group_weights.values())
            raw -= max(0, scores['footprint'] + scores['delta'] - total_weight * .35)
            live_sources = sum(self._fresh(s['fields'].get('trade'), now) and not s['gap'] for s in self.sources.values())
            confidence = round(100 * raw / total_weight *
                               (1 if self.strict_source_routing or live_sources >= 2 else .85), 2)
            required = {'A': qualifies_a, 'B': qualifies_b, 'C': qualifies_c}[tier]
            entry = state['quote'][1 if bullish else 0] if self._fresh(state['quote_ms'], now) else event.price
            stop = market['sweep_low' if bullish else 'sweep_high'] + (-1 if bullish else 1) * event.instrument.tick_size
            anchor = round(market['reference_low' if bullish else 'reference_high'] / event.instrument.tick_size)
            recent = self.recent_confirmations.get((event.source, bias))
            if recent and recent[2] == bar['minute'] and (not self._fresh(state['reference_ms'], now)
                    or state['reference_ms'] <= recent[0] or flow['timestamp_ms'] < state['reference_ms']):
                anchor = recent[1]
            token = f'{event.source}|{event.session_id}|{bar["minute"]}|{bias}|{anchor}'
            identity = hashlib.sha256(token.encode()).hexdigest()[:24]
            existing = self.signals.get(identity)
            if entry is None:
                self._record_candidate_rejection(event, {'id': identity, 'bias': bias, 'tier': tier},
                                                 ['INVALID_ENTRY_REFERENCE_UNAVAILABLE'], agent_results, now)
                continue
            risk = (entry - stop) * (1 if bullish else -1)
            if risk <= 0:
                self._record_candidate_rejection(event, {'id': identity, 'bias': bias, 'tier': tier,
                                                        'entry': entry, 'stop': stop},
                                                 ['INVALID_STRUCTURAL_STOP_REFERENCE'], agent_results, now)
                continue
            targets = sorted(((name, price) for name, price in levels.items()
                              if (price - entry) * (1 if bullish else -1) > 0), key=lambda row: abs(row[1] - entry))
            distinct: list[dict] = []
            for name, price in targets:
                if not any(abs(price - target['price']) < event.instrument.tick_size / 2 for target in distinct):
                    distinct.append({'price': price, 'basis': name})
                if len(distinct) == 3:
                    break
            duplicate = bool(existing and existing['status'] != 'DEVELOPING') or bool(
                recent and now - recent[0] < self.config.duplicate_window_ms and recent[1] == anchor)
            candidate = {'id': identity, 'bias': bias, 'tier': tier, 'confidence': confidence,
                         'market_event': {'source': event.source, 'session_id': event.session_id,
                                          'bar_minute': bar['minute'], 'anchor': anchor},
                         'activity': activity, 'required': required, 'confirms': confirms,
                         'availability': availability, 'entry': entry, 'stop': stop, 'targets': distinct,
                         'quote_fresh': self._fresh(state['quote_ms'], now),
                         'trade_fresh': self._fresh(flow['timestamp_ms'], now),
                         'source_sync': self._synchronized(state, now) and state['quote_ms'] is not None
                                        and abs(state['quote_ms'] - flow['timestamp_ms']) <= self.config.max_skew_ms,
                         'duplicate': duplicate,
                         'tier_conditions': {
                             'A': {'liquidity_event': sweep, 'absorption': absorption_confirm, 'delta': delta_confirm,
                                   'footprint': stacked, 'price': response,
                                   'dom_required': self.config.tier_a_require_dom, 'dom': dom_confirm},
                             'B': {'displacement': displacement, 'stacked': stacked, 'delta_expansion': expansion,
                                   'structure': response, 'volume': volume},
                             'C': {'profile_interaction': interaction, 'order_flow': stacked or delta_confirm,
                                   'price': response}}}
            filtered = self.controller.filter(candidate, context, duplicate=duplicate)
            decision = self.controller.decide(candidate, filtered, context)
            agent_evidence = {**agent_results, 'capture': self.controller.agents['capture'].latest.get(event.source, {}),
                              'filtering': filtered, 'decision': decision}
            confirmed = bool(decision['approved'])
            if not confirmed:
                self._record_candidate_rejection(event, candidate, decision['reasons'], agent_evidence, now)
            if duplicate or decision['details'].get('classification') == 'NO TRADE' or tier not in self.config.enabled_tiers:
                continue
            if not existing:
                for stage in ('CAPTURED', 'ANALYZING', 'FILTERED'):
                    self._audit(identity, event.source, event.event_id, now, stage)
            evidence = {group: {'available': availability[group], 'confirmed': confirms[group],
                               'score': scores[group], 'source': event.source,
                               'details': {'footprint': footprint, 'delta': {key: flow[key] for key in
                                   ('delta', 'delta_percentage', 'rolling_delta', 'session_cvd', 'session_coverage',
                                    'bullish_divergence', 'bearish_divergence', 'negative_weakening', 'positive_weakening', 'delta_acceleration')},
                                   'absorption': absorbed, 'dom': dom, 'structure': market}[group]}
                        for group in confirms}
            metrics = {'bar_delta': flow['delta'], 'rolling_delta': flow['rolling_delta'],
                       'session_cvd': flow['session_cvd'], 'delta_percentage': flow['delta_percentage'],
                       'footprint': label if stacked else 'Neutral',
                       'absorption': absorption_row.get('classification', 'Unavailable'),
                       'structure': label if response else 'Unconfirmed', 'dom': book_side if dom_confirm else 'Not confirmed',
                       'profile': profile, 'baseline': base, 'exhaustion': exhausted, 'session': flow['session']}
            signal = existing or {'id': identity, 'source': event.source, 'symbol': self.config.primary_instrument,
                                  'instrument': event.instrument.model_dump(), 'bias': bias, 'timeframe': 'M1',
                                  'timestamp_ms': now, 'history': [], 'performance': {}}
            signal.update(tier=tier, direction=bias if confirmed else None, status='CONFIRMED' if confirmed else 'DEVELOPING',
                          updated_ms=now, source_timestamp=event.timestamp.isoformat(), source_event_id=event.event_id,
                          entry=entry, stop=stop, targets=distinct,
                          risk_reward=[round(abs(t['price'] - entry) / risk, 3) for t in distinct],
                          confidence=confidence, evidence=evidence, metrics=metrics,
                          agent_evidence=agent_evidence, market_session=flow['session'],
                          data_quality={'status': 'VERIFIED_SOURCE_EVENTS', 'quote_fresh': candidate['quote_fresh'],
                                        'execution_fresh': candidate['trade_fresh'], 'source_synchronized': candidate['source_sync'],
                                        'missing_groups': filtered['details'].get('missing_groups', []),
                                        'conflicting_evidence': filtered['details'].get('conflicts', [])},
                          liquidity_event='SWEEP_AND_REPLENISHMENT' if sweep and dom_confirm else 'SWEEP' if sweep else 'Not confirmed',
                          explanation=[f'{group}: {"confirmed" if confirms[group] else "unavailable" if not availability[group] else "unconfirmed"}' for group in confirms]
                          + [f'Activity baseline: {base["bars"]}/{self.config.baseline_bars} comparable bars.',
                             'Execution-derived footprint and delta contributions are capped together.',
                             'One required source per instrument; no cross-source volume merge or source-count penalty.'
                             if self.strict_source_routing else 'Single-source confidence reduction applied.'
                             if live_sources < 2 else 'Two independently monitored sources.',
                             'No verified target available.' if not distinct else 'Targets use observed or source-published reference levels.'])
            signal['deterministic_candidate'] = copy.deepcopy(candidate)
            signal['rule_confirmed'] = confirmed
            signal['confidence_is_probability'] = False
            signal['review_required'] = self.review_required
            signal['publication_basis'] = 'DETERMINISTIC_M1_ORDER_FLOW'
            if confirmed and not self.review_required:
                signal['review_status'] = 'ADVISORY_PENDING'
            if confirmed and self.review_required:
                signal.update(direction=None, status='DEVELOPING',
                              review_status=signal.get('review_status', 'PENDING'),
                              review_required=True)
                confirmed = False
            self.signals[identity] = signal
            if confirmed:
                self.recent_confirmations[(event.source, bias)] = (now, anchor, bar['minute'])
                for stage in ('VALIDATED', 'CONFIRMED', 'PUBLISHED', 'ACTIVE'):
                    self._audit(identity, event.source, event.event_id, now, stage)
                signal['confirmed_ms'] = now
                signal['performance'] = {'mfe': 0., 'mae': 0., 'target_hits': [], 'outcome': None,
                                         'spread': state['quote'][1] - state['quote'][0],
                                         'commission_per_unit': self.config.simulated_commission_per_unit,
                                         'slippage_price': self.config.simulated_slippage_ticks * event.instrument.tick_size,
                                         'simulation_entry': entry + (1 if bullish else -1) * self.config.simulated_slippage_ticks * event.instrument.tick_size,
                                         'coverage': 'CONTINUOUS_VERIFIED_QUOTES_ONLY'}
            if not existing or confirmed:
                signal['history'].append({'status': signal['status'], 'timestamp_ms': now,
                                          'reason': 'REQUIRED_EVIDENCE_CONFIRMED' if confirmed else
                                          'UPSTREAM_TRADINGAGENTS_REVIEW_REQUIRED' if signal.get('rule_confirmed')
                                          and self.review_required else 'CONFIRMATION_INCOMPLETE'})
                self._persist(signal)

    def _maintain(self, now):
        for signal in self.signals.values():
            if signal['status'] not in ACTIVE:
                continue
            state = self.sources.get(signal['source'])
            if state is None or state['gap'] or not self._fresh(state['last_ms'], now):
                self._transition(signal, 'INVALIDATED', 'SOURCE_STALE_OR_DISCONNECTED', now)
                continue
            if not self._synchronized(state, now) and signal['status'] == 'CONFIRMED':
                self._transition(signal, 'INVALIDATED', 'QUOTE_STALE_OR_SOURCE_DESYNCHRONIZED', now)
                continue
            if signal['status'] == 'DEVELOPING' and self._fresh(state['quote_ms'], now):
                sign = 1 if signal['bias'] == 'BUY' else -1
                observed = state['quote'][0 if sign == 1 else 1]
                if (observed - signal['stop']) * sign <= 0:
                    self._transition(signal, 'INVALIDATED', 'DEVELOPING_STRUCTURE_BREACHED', now)
                    continue
            if signal['status'] == 'CONFIRMED' and self._fresh(state['quote_ms'], now):
                sign = 1 if signal['direction'] == 'BUY' else -1
                exit_price = state['quote'][0 if sign == 1 else 1]
                perf = signal['performance']
                move = (exit_price - signal['entry']) * sign
                perf['mfe'], perf['mae'] = max(perf['mfe'], move), max(perf['mae'], -move)
                stop = (exit_price - signal['stop']) * sign <= 0
                hits = [i + 1 for i, target in enumerate(signal['targets'])
                        if (exit_price - target['price']) * sign >= 0]
                new_hits = [index for index in hits if index not in perf['target_hits']]
                expired = now - signal['confirmed_ms'] >= self.config.expiry_ms
                if not stop and new_hits:
                    perf['target_hits'] = sorted(set(perf['target_hits']) | set(hits))
                    for index in new_hits:
                        reason = f'TARGET_{index}_REACHED'
                        signal['lifecycle_status'] = f'TARGET_{index}_HIT'
                        signal['updated_ms'] = now
                        signal['history'].append({'status': signal['lifecycle_status'],
                                                  'reason': reason, 'timestamp_ms': now})
                        self._audit(signal['id'], signal['source'], signal.get('source_event_id'),
                                    now, 'TARGET_HIT', reason)
                    if 'time_to_target_ms' not in perf:
                        perf['time_to_target_ms'] = now - signal['confirmed_ms']
                    self._persist(signal)
                    self.revision += 1
                # Preserve the established first-target simulation independently
                # of continued TP2/TP3 observation. Later prices cannot rewrite it.
                if not perf.get('outcome') and (stop or hits or expired):
                    reason = 'STOP_REFERENCE_BREACHED' if stop else 'TARGET_1_REACHED' if hits else 'SIGNAL_TIME_EXPIRY'
                    perf.update(outcome=reason, exit_price=exit_price, exit_ms=now,
                                simulated_pnl=(exit_price - perf['simulation_entry']) * sign - perf['slippage_price'] - perf['commission_per_unit'])
                    self._persist(signal)
                all_targets_hit = len(perf['target_hits']) == len(signal['targets'])
                if stop or all_targets_hit or expired:
                    reason = 'STOP_REFERENCE_BREACHED' if stop else 'ALL_TARGETS_REACHED' if all_targets_hit else 'SIGNAL_TIME_EXPIRY'
                    signal['lifecycle_status'] = 'STOP_LOSS_HIT' if stop else signal.get('lifecycle_status', 'EXPIRED') if all_targets_hit else 'EXPIRED'
                    self._transition(signal, 'INVALIDATED' if stop else 'EXPIRED', reason, now)
            elif now - signal['timestamp_ms'] >= self.config.expiry_ms:
                self._transition(signal, 'EXPIRED', 'DEVELOPING_SIGNAL_EXPIRY', now)

    def maintain(self):
        with self.lock:
            self.last_now = int(time.time() * 1000)
            self._maintain(self.last_now)

    def configure(self, config):
        with self.lock:
            for source in self.sources:
                self._invalidate_source(source, 'RESEARCH_CONFIGURATION_CHANGED', self.last_now)
            self.config = config
            if self.strict_source_routing:
                self.review_required = config.tradingagents_review_required
            self.controller.config = config
            self.controller.reset_analysis_coverage()
            self.recent_confirmations.clear()
            self.sources = {key: self._source(row) for key, row in self.approvals.items()}
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (1,?)', (config.model_dump_json(),))
            self.db.commit()
            self.revision += 1
            return config.model_dump()

    def _performance(self):
        confirmed = [s for s in self.signals.values() if s.get('confirmed_ms')]
        completed = [s for s in confirmed if s['performance'].get('simulated_pnl') is not None]
        pnl = [s['performance']['simulated_pnl'] for s in completed]
        wins, losses = sum(max(0, p) for p in pnl), -sum(min(0, p) for p in pnl)
        result = {'samples': len(completed), 'confirmed_observations': len(confirmed),
                  'censored': sum(s['performance'].get('outcome') == 'CENSORED' for s in confirmed),
                  'accuracy': 100 * sum(p > 0 for p in pnl) / len(pnl) if pnl else None,
                  'accuracy_definition': 'Positive simulated quote-exit PnL / completed observations, percent',
                  'average_mfe': mean(s['performance']['mfe'] for s in completed) if completed else None,
                  'average_mae': mean(s['performance']['mae'] for s in completed) if completed else None,
                  'average_time_to_target_ms': mean(times) if (times := [s['performance']['time_to_target_ms'] for s in completed if 'time_to_target_ms' in s['performance']]) else None,
                  'expectancy': mean(pnl) if pnl else None, 'profit_factor': wins / losses if losses else None,
                  'simulation_model': 'One unit; enter observed ask for BUY/bid for SELL; exit observed opposite quote at first target, stop breach or expiry; costs captured at confirmation; gaps censored.',
                  'cost_calibration': 'OPERATOR_CONFIGURED_NOT_BROKER_CALIBRATED',
                  'quantity_and_pnl_units': 'Source price units per one simulated unit; not account currency or account profits',
                  'commission_per_unit': self.config.simulated_commission_per_unit,
                  'slippage_ticks_each_side': self.config.simulated_slippage_ticks,
                  'spread': 'ACTUAL_OBSERVED_BID_ASK_AT_ENTRY_AND_EXIT'}
        result['by_tier'] = {tier: {'samples': len(rows), 'expectancy': mean(s['performance']['simulated_pnl'] for s in rows) if rows else None}
                             for tier in ('A', 'B', 'C') for rows in [[s for s in completed if s['tier'] == tier]]}
        result['by_direction'] = {bias: {'samples': len(rows), 'expectancy': mean(s['performance']['simulated_pnl'] for s in rows) if rows else None}
                                  for bias in ('BUY', 'SELL') for rows in [[s for s in completed if s['direction'] == bias]]}
        return result

    def snapshot(self):
        with self.lock:
            now = self.last_now
            sources = []
            for source in ('heatcharting', 'tradfye'):
                state = self.sources.get(source)
                fields = {kind: state is not None and kind in state['approval'].fields for kind in ('quote', 'trade', 'book', 'reference')}
                status = 'UNAVAILABLE_APPROVED_INTERFACE' if state is None else 'DESYNCHRONIZED' if state['gap'] else 'WAITING_FOR_EVENTS' if state['last_ms'] is None else 'LIVE' if self._fresh(state['last_ms'], now) else 'STALE'
                sources.append({'source': source, 'label': 'HeatCharting' if source == 'heatcharting' else 'Tradfye',
                                'status': status, 'reason': state['last_reason'] or status if state else 'NO_APPROVED_INTERFACE_CONFIGURED',
                                'instrument': state['approval'].instrument.model_dump() if state else None,
                                'fields': fields, 'last_event_ms': state['last_ms'] if state else None,
                                'field_timestamps': state['fields'] if state else {},
                                'latency': {'provider_event_age_ms': state['provider_event_age_ms'] if state else None,
                                            'strategy_ms': state['last_strategy_ms'] if state else None,
                                            'network_ms': None,
                                            'receive_timestamp_ms': state['received_ms'] if state else None},
                                'field_health': {kind: 'LIVE' if state and self._fresh(state['fields'].get(kind), now)
                                                 else 'STALE' if state and kind in state['fields'] else 'UNAVAILABLE'
                                                 for kind in ('quote', 'trade', 'book', 'reference')},
                                'clock_note': 'Provider offset configured; event age is not independently measured network latency',
                                'rejected_events': state['rejections'] if state else 0})
            latency = {}
            for key, samples in self.latency.items():
                ordered = sorted(samples)
                latency[key] = {'samples': len(samples), 'last': samples[-1] if samples else None,
                                'p50': ordered[len(ordered) // 2] if ordered else None,
                                'p95': ordered[min(len(ordered) - 1, int(len(ordered) * .95))] if ordered else None}
            controller = self.controller.snapshot(now, sources)
            pipeline = {key: value for key, value in controller.items() if key not in ('agents', 'results')}
            pipeline.update(candidates=controller['candidate_signals'], rejected=controller['rejected_signals'],
                            confirmed=controller['confirmed_signals'], counters_since='APPLICATION_START')
            audit_rows = self.db.execute('SELECT signal_id,source,event_id,timestamp_ms,stage,reason FROM signal_audit ORDER BY id DESC LIMIT 200').fetchall()
            audits = [dict(zip(('signal_id', 'source', 'event_id', 'timestamp_ms', 'stage', 'reason'), row)) for row in audit_rows]
            return copy.deepcopy({'analysis_only': True, 'revision': self.revision, 'sources': sources,
                                  'signals': list(self.signals.values())[::-1], 'latency': latency,
                                  'agents': controller['agents'], 'agent_results': controller['results'],
                                  'pipeline': pipeline,
                                  'rejected_signals': list(self.rejected.values())[::-1], 'audit': audits,
                                  'performance': self._performance(), 'config': self.config.model_dump()})

    def history(self, kind='signals', offset=0, limit=100, signal_id=None):
        with self.lock:
            if kind not in ('signals', 'rejected', 'audit') or not 0 <= offset <= 1000000 or not 1 <= limit <= 500:
                raise ValueError('Invalid history query')
            if kind == 'audit':
                clause, values = ('WHERE signal_id=?', [signal_id]) if signal_id else ('', [])
                rows = self.db.execute('SELECT signal_id,source,event_id,timestamp_ms,stage,reason FROM signal_audit '
                                       + clause + ' ORDER BY id DESC LIMIT ? OFFSET ?', (*values, limit, offset)).fetchall()
                return [dict(zip(('signal_id', 'source', 'event_id', 'timestamp_ms', 'stage', 'reason'), row)) for row in rows]
            table = 'signals' if kind == 'signals' else 'rejected_candidates'
            rows = self.db.execute('SELECT payload FROM ' + table + ' ORDER BY rowid DESC LIMIT ? OFFSET ?',
                                   (limit, offset)).fetchall()
            return [json.loads(row[0]) for row in rows]

    def close(self):
        with self.lock:
            if not self.closed:
                # Persist excursions at shutdown without treating the coverage gap
                # as a simulated exit; restart invalidates active observations.
                for signal in self.signals.values():
                    if signal['status'] in ACTIVE:
                        self._persist(signal)
                self.db.close()
                self.closed = True
