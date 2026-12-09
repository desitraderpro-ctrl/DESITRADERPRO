"""Deterministic internal agents sharing one approved normalized event context.

Agents do not fetch data, read browser sessions, call an LLM, or execute orders.
Each produces source-specific evidence; independent quality and decision agents
enforce mandatory checks even when a candidate's own required flag is true.
"""
import copy
import math
import time
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from statistics import mean
from typing import Any

from .calculations import absorption, diagonal_imbalances, exhaustion


@dataclass
class AgentResult:
    agent: str
    status: str
    available: bool
    approved: bool
    source: str
    event_id: str
    timestamp_ms: int
    duration_ms: float
    bias: str | None = None
    reasons: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fresh(stamp, ctx):
    return (isinstance(stamp, (int, float)) and
            -ctx['config'].max_skew_ms <= ctx['now'] - stamp <= ctx['config'].max_age_ms)


def _execution(ctx):
    flow = ctx.get('flow', {})
    return bool(flow.get('available') and _fresh(flow.get('timestamp_ms'), ctx))


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _identity(ctx):
    event = ctx.get('event')
    return getattr(event, 'source', ctx.get('source', 'unknown')), getattr(event, 'event_id', '')


def _metadata(instrument):
    return instrument.model_dump() if hasattr(instrument, 'model_dump') else instrument or {}


class InternalAgent:
    key = ''
    label = ''

    def __init__(self):
        self.states: dict[str, dict[str, Any]] = {}
        self.latest: dict[str, dict[str, Any]] = {}

    def run(self, ctx, **kwargs):
        source, event_id = _identity(ctx)
        state = self.states.setdefault(source, {'processed': 0, 'errors': 0, 'last_success_ms': None,
                                               'last_event_ms': None, 'last_duration_ms': None,
                                               'status': 'WAITING'})
        started = time.perf_counter()
        state['processed'] += 1
        state['last_event_ms'] = ctx['now']
        try:
            available, approved, bias, reasons, details = self.evaluate(ctx, **kwargs)
            status = 'RUNNING' if available else 'WAITING'
            if available:
                state['last_success_ms'] = ctx['now']
        except Exception as error:
            state['errors'] += 1
            status, available, approved, bias = 'ERROR', False, False, None
            reasons, details = ['AGENT_CALCULATION_ERROR'], {'error_type': type(error).__name__}
        duration = (time.perf_counter() - started) * 1000
        state['status'], state['last_duration_ms'] = status, duration
        result = AgentResult(self.key, status, available, approved, source, event_id, ctx['now'],
                             duration, bias, reasons, details).as_dict()
        self.latest[source] = result
        return result

    def evaluate(self, ctx, **kwargs):
        raise NotImplementedError


class MarketDataCaptureAgent(InternalAgent):
    key, label = 'capture', 'Data Capture'

    def evaluate(self, ctx, **kwargs):
        event = ctx['event']
        accepted, duplicate = kwargs['accepted'], kwargs.get('duplicate', False)
        reason = kwargs.get('reason')
        return (accepted, accepted and not duplicate, None,
                [reason] if reason else ['DUPLICATE_ACKNOWLEDGED'] if duplicate else ['VALID_EVENT_DISTRIBUTED'],
                {'kind': event.kind, 'sequence': event.sequence, 'session_id': event.session_id,
                 'source_timestamp': event.timestamp.isoformat(), 'quality': event.quality,
                 'instrument': _metadata(event.instrument), 'duplicate': duplicate,
                 'capture_mode': 'EXISTING_APPROVED_NORMALIZED_EVENT_INPUT'})


class FootprintIntelligenceAgent(InternalAgent):
    key, label = 'footprint', 'Footprint'

    def evaluate(self, ctx, **kwargs):
        if not _execution(ctx):
            return False, False, None, ['VERIFIED_EXECUTIONS_UNAVAILABLE_OR_STALE'], {}
        flow, cfg = ctx['flow'], ctx['config']
        bar, baseline = flow['bar'], flow.get('baseline', {})
        diagonal = diagonal_imbalances(bar['levels'], cfg)
        total, delta = bar['buy'] + bar['sell'], bar['buy'] - bar['sell']
        activity = bar['executions'] >= cfg.minimum_executions
        baseline_ready = bool(baseline.get('available'))
        aggressive_buy = baseline_ready and bar['buy'] > baseline['volume'] * .5
        aggressive_sell = baseline_ready and bar['sell'] > baseline['volume'] * .5
        buy = activity and diagonal['buy_stack'] >= cfg.stacked_levels and delta > 0
        sell = activity and diagonal['sell_stack'] >= cfg.stacked_levels and delta < 0
        bias = 'BUY' if buy else 'SELL' if sell else None
        market = ctx.get('market', {})
        details = {'footprint': diagonal, 'diagonal': diagonal, 'buy_stack': diagonal['buy_stack'], 'sell_stack': diagonal['sell_stack'],
                   'executions': bar['executions'], 'total_volume': total,
                   'aggressive_buying': aggressive_buy, 'aggressive_selling': aggressive_sell,
                   'initiative_buying': bool(buy and bar['close'] > bar['open']),
                   'initiative_selling': bool(sell and bar['close'] < bar['open']),
                   'bullish_reversal_sequence': bool(aggressive_sell and flow.get('negative_weakening') and buy
                                                     and market.get('bullish_swing_break')),
                   'bearish_reversal_sequence': bool(aggressive_buy and flow.get('positive_weakening') and sell
                                                     and market.get('bearish_swing_break')),
                   'baseline_available': baseline_ready, 'quantity_quality': 'VERIFIED_EXECUTIONS'}
        return diagonal['available'], bool(bias), bias, ['STACKED_EXECUTION_IMBALANCE' if bias else 'FOOTPRINT_CONFIRMATION_INCOMPLETE'], details


class DeltaCVDAnalysisAgent(InternalAgent):
    key, label = 'delta', 'Delta & CVD'

    def evaluate(self, ctx, **kwargs):
        if not _execution(ctx):
            return False, False, None, ['VERIFIED_EXECUTIONS_UNAVAILABLE_OR_STALE'], {}
        flow, bar = ctx['flow'], ctx['flow']['bar']
        delta, total = bar['buy'] - bar['sell'], bar['buy'] + bar['sell']
        if not _number(flow.get('delta')) or not math.isclose(flow['delta'], delta, rel_tol=1e-9, abs_tol=1e-9):
            return True, False, None, ['BAR_DELTA_INCONSISTENT_WITH_EXECUTIONS'], {}
        rolling = flow.get('rolling_delta')
        bullish = delta > 0 and (flow.get('bullish_divergence') or _number(rolling) and rolling > 0)
        bearish = delta < 0 and (flow.get('bearish_divergence') or _number(rolling) and rolling < 0)
        bias = 'BUY' if bullish else 'SELL' if bearish else None
        details = {name: flow.get(name) for name in ('rolling_delta', 'session_cvd', 'session', 'session_coverage',
                   'bullish_divergence', 'bearish_divergence', 'negative_weakening', 'positive_weakening',
                   'delta_acceleration', 'rolling_window_minutes', 'rolling_observed_bars')}
        details.update(delta=delta, bar_delta=delta, delta_percentage=delta / total * 100 if total else None,
                       aggressor_method='VENDOR_EXECUTION_SIDE', estimated_tick_delta=None)
        return True, bool(bias), bias, ['DELTA_DIRECTION_CONFIRMED' if bias else 'DELTA_DIRECTION_UNCONFIRMED'], details


class AbsorptionExhaustionAgent(InternalAgent):
    key, label = 'absorption', 'Absorption'

    def evaluate(self, ctx, **kwargs):
        if not _execution(ctx):
            return False, False, None, ['VERIFIED_EXECUTIONS_UNAVAILABLE_OR_STALE'], {}
        flow, market = ctx['flow'], ctx.get('market', {})
        if 'prior_bars' in ctx:
            absorbed = absorption(flow, market, ctx['prior_bars'])
            exhausted = exhaustion(flow, market, ctx['prior_bars'])
        else:
            absorbed, exhausted = ctx.get('absorption', {}), ctx.get('exhaustion', {})
        if not absorbed.get('available'):
            return False, False, None, ['ABSORPTION_BASELINE_OR_STRUCTURE_UNAVAILABLE'], {'exhaustion': exhausted}
        confirmations = {}
        for label, response in (('bullish', 'bullish_swing_break'), ('bearish', 'bearish_swing_break')):
            evidence = absorbed.get(label, {})
            components = evidence.get('components', {})
            score = sum(components.values())
            confirmations[label] = (score >= ctx['config'].absorption_confirm_score
                                    and components.get('aggression_at_extreme', 0) > 0
                                    and evidence.get('confirmed_price_response', False)
                                    and market.get(response, False))
        conflict = all(confirmations.values())
        bias = None if conflict else 'BUY' if confirmations['bullish'] else 'SELL' if confirmations['bearish'] else None
        return True, bool(bias), bias, ['CONFLICTING_ABSORPTION' if conflict else 'ABSORPTION_WITH_PRICE_RESPONSE' if bias else 'ABSORPTION_UNCONFIRMED'], {
            'absorption': absorbed, 'exhaustion': exhausted, 'confirmed': confirmations,
            'classification_method': 'CONFIGURED_RESEARCH_SCORE_AND_VERIFIED_PRICE_RESPONSE'}


class DOMLiquidityIntelligenceAgent(InternalAgent):
    key, label = 'dom', 'DOM Intelligence'

    def evaluate(self, ctx, **kwargs):
        dom, market = ctx.get('dom', {}), ctx.get('market', {})
        if not dom.get('available') or not _fresh(dom.get('timestamp_ms'), ctx):
            return False, False, None, ['GENUINE_DOM_UNAVAILABLE_OR_STALE'], {'cancellations': None}
        step = ctx['flow'].get('tick_size', 0)
        confirmed = {}
        for label, book_side, anchor, response in (
            ('bullish', 'BID', 'reference_low', 'bullish_swing_break'),
            ('bearish', 'ASK', 'reference_high', 'bearish_swing_break')):
            near = [row for row in dom.get('replenishments', []) if row['side'] == book_side
                    and _number(market.get(anchor)) and abs(row['price'] - market[anchor]) <= 3 * step
                    and row.get('executed', 0) > 0 and row.get('replenished', 0) > 0
                    and _fresh(row.get('timestamp_ms'), ctx)]
            confirmed[label] = bool(near and market.get(response))
        conflict = all(confirmed.values())
        bias = None if conflict else 'BUY' if confirmed['bullish'] else 'SELL' if confirmed['bearish'] else None
        concentration = {}
        for side in ('bids', 'asks'):
            quantities = [level[1] for level in dom.get(side, [])]
            concentration[side] = max(quantities) / mean(quantities) if quantities and mean(quantities) else None
        details = dict(dom)
        details.update(dom=dict(dom), confirmed=confirmed, concentration_vs_nearby_mean=concentration,
                       pulling=[row for row in dom.get('changes', []) if row.get('net_change', 0) < 0],
                       pulling_quality='NET_CHANGE_NOT_CONFIRMED_CANCELLATION', cancellations=None)
        return True, bool(bias), bias, ['CONFLICTING_DOM_RESPONSES' if conflict else 'EXECUTION_BACKED_REPLENISHMENT_AND_RESPONSE' if bias else 'DOM_RESPONSE_UNCONFIRMED'], details


class VolumeProfileAuctionAgent(InternalAgent):
    key, label = 'profile', 'Volume Profile'

    def __init__(self):
        super().__init__()
        self.profiles: dict[str, dict[str, Any]] = {}

    def evaluate(self, ctx, **kwargs):
        if not _execution(ctx):
            return False, False, None, ['VERIFIED_PROFILE_EXECUTIONS_UNAVAILABLE_OR_STALE'], {}
        source, _ = _identity(ctx)
        flow, bar = ctx['flow'], ctx['flow']['bar']
        profile, session = flow.get('profile', {}), flow.get('session')
        if not _number(profile.get('poc')):
            return False, False, None, ['OBSERVED_POC_UNAVAILABLE'], {}
        stream = getattr(ctx.get('event'), 'session_id', '')
        previous = self.profiles.get(source)
        # A transport reset is a coverage gap, not a full previous auction.
        if previous and previous['stream'] != stream:
            previous = None
        previous_session = previous.get('previous_session') if previous else None
        if previous and previous['session'] != session:
            previous_session = previous['profile']
        migration = None
        if previous and previous['session'] == session:
            migration = profile['poc'] - previous['profile']['poc']
        interaction = {name: value for name, value in profile.items() if name in ('poc', 'vah', 'val', 'vwap')
                       and _number(value) and bar['low'] <= value <= bar['high']}
        for name in ('hvn', 'lvn'):
            interaction[name] = [value for value in profile.get(name, []) if bar['low'] <= value <= bar['high']]
        vah, val, close = profile.get('vah'), profile.get('val'), bar['close']
        inside = _number(vah) and _number(val) and val <= close <= vah
        closes = [row['close'] for row in ctx.get('prior_bars', [])[-2:]] + [close]
        accepted_above = len(closes) == 3 and _number(vah) and all(price > vah for price in closes)
        accepted_below = len(closes) == 3 and _number(val) and all(price < val for price in closes)
        rejected_low = _number(val) and bar['low'] < val and close > val
        rejected_high = _number(vah) and bar['high'] > vah and close < vah
        bias = 'BUY' if accepted_above or rejected_low else 'SELL' if accepted_below or rejected_high else None
        self.profiles[source] = {'session': session, 'stream': stream, 'profile': copy.deepcopy(profile),
                                 'previous_session': copy.deepcopy(previous_session)}
        return True, bool(bias), bias, ['OBSERVED_AUCTION_DIRECTION' if bias else 'PROFILE_DIRECTION_UNCONFIRMED'], {
            'profile': profile, 'developing_poc': profile['poc'], 'session_profile': profile,
            'previous_session_profile': previous_session, 'previous_session_poc': previous_session.get('poc') if previous_session else None,
            'poc_migration': migration, 'interactions': interaction, 'inside_value_area': inside,
            'acceptance_above': accepted_above, 'acceptance_below': accepted_below,
            'rejection_of_low': rejected_low, 'rejection_of_high': rejected_high,
            'inference_quality': 'OBSERVED_EXECUTION_PROFILE_AND_PRICE_RESPONSE_RESEARCH',
            'coverage': flow.get('session_coverage')}


class MarketStructureSweepAgent(InternalAgent):
    key, label = 'structure', 'Market Structure'

    def __init__(self):
        super().__init__()
        self.bias_by_stream: dict[tuple[str, str], str] = {}

    def evaluate(self, ctx, **kwargs):
        market, flow = ctx.get('market', {}), ctx.get('flow', {})
        if not _execution(ctx) or not market.get('available'):
            return False, False, None, ['CONTIGUOUS_M1_STRUCTURE_UNAVAILABLE'], {}
        source, _ = _identity(ctx)
        stream = getattr(ctx.get('event'), 'session_id', '')
        key = (source, stream)
        buy, sell = bool(market.get('bullish_swing_break')), bool(market.get('bearish_swing_break'))
        bias = 'BUY' if buy and not sell else 'SELL' if sell and not buy else None
        previous = self.bias_by_stream.get(key)
        change = bool(bias and previous and bias != previous)
        if bias:
            self.bias_by_stream[key] = bias
        vwap = flow.get('profile', {}).get('vwap')
        bar = flow['bar']
        details = dict(market)
        details.update(market=dict(market), change_of_character=change, previous_structure_bias=previous,
                       stop_run_candidate=bool(market.get('bullish_sweep') or market.get('bearish_sweep')),
                       liquidity_sweep_with_structure=bool(bias and (market.get('bullish_sweep') if buy else market.get('bearish_sweep'))),
                       vwap_reclaim=bool(_number(vwap) and bar['low'] < vwap < bar['close']),
                       vwap_rejection=bool(_number(vwap) and bar['high'] > vwap > bar['close']),
                       verified_references=ctx.get('references', {}), quality='OBSERVED_PRICE_STRUCTURE_NOT_ORDER_STOP_EXECUTIONS')
        return True, bool(bias), bias, ['CONFLICTING_STRUCTURE' if buy and sell else 'M1_SWING_BREAK_CONFIRMED' if bias else 'M1_SWING_BREAK_UNCONFIRMED'], details


class MultiSourceDataValidationAgent(InternalAgent):
    key, label = 'validation', 'Data Validation'

    def evaluate(self, ctx, **kwargs):
        event, current, cfg = ctx['event'], ctx.get('source_state', {}), ctx['config']
        reasons = []
        instrument = _metadata(event.instrument)
        expected = cfg.primary_instrument
        market_types = {'XAUUSD': ('SPOT_GOLD', 'GOLD_CFD'),
                        'BTCUSDT': ('CRYPTO_SPOT', 'CRYPTO_PERPETUAL')}
        if (instrument.get('canonical_symbol') != expected
                or instrument.get('instrument_type') not in market_types.get(expected, ())):
            reasons.append('UNSUPPORTED_PRIMARY_INSTRUMENT_OR_BASIS')
        if current.get('gap'):
            reasons.append('SOURCE_SEQUENCE_GAP')
        offset = current.get('clock_offset_ms', getattr(current.get('approval'), 'clock_offset_ms', 0))
        source_event_ms = int(event.timestamp.timestamp() * 1000) + offset
        if not _fresh(source_event_ms, ctx):
            reasons.append('SOURCE_EVENT_TIMESTAMP_STALE_OR_FUTURE')
        if current.get('last_ms') != source_event_ms:
            reasons.append('SOURCE_EVENT_TIMESTAMP_CONTEXT_MISMATCH')
        if not _fresh(current.get('last_ms'), ctx):
            reasons.append('CURRENT_SOURCE_STALE_OR_UNAVAILABLE')
        quote, quote_ms = current.get('quote'), current.get('quote_ms')
        valid_quote = (isinstance(quote, (list, tuple)) and len(quote) == 2
                       and all(_number(price) and price > 0 for price in quote) and quote[0] <= quote[1])
        if not valid_quote or not _fresh(quote_ms, ctx):
            reasons.append('CURRENT_QUOTE_UNAVAILABLE_OR_STALE')
        comparisons = []
        for other in ctx.get('sources', []):
            if other.get('source') == event.source:
                continue
            other_instrument = _metadata(other.get('instrument'))
            if other_instrument.get('canonical_symbol') != instrument.get('canonical_symbol'):
                comparisons.append({'source': other.get('source'), 'status': 'DIFFERENT_INSTRUMENT_QUANTITIES_ISOLATED'})
                continue
            if other.get('gap') or not _fresh(other.get('quote_ms'), ctx):
                comparisons.append({'source': other.get('source'), 'status': 'UNAVAILABLE_REFERENCE'})
                continue
            current_session, other_session = ctx.get('flow', {}).get('session'), other.get('session')
            if current_session is not None and other_session is not None and current_session != other_session:
                reasons.append('CROSS_SOURCE_ANALYSIS_SESSION_MISMATCH')
            other_quote = other.get('quote')
            if not valid_quote or not other_quote or not all(_number(p) for p in other_quote):
                continue
            deviation = abs(mean(quote) - mean(other_quote)) / instrument['tick_size']
            skew = abs(quote_ms - other['quote_ms'])
            if skew > cfg.max_skew_ms:
                reasons.append('CROSS_SOURCE_TIMESTAMP_SKEW')
            if deviation > cfg.max_source_deviation_ticks:
                reasons.append('CROSS_SOURCE_ABNORMAL_PRICE_DEVIATION')
            comparisons.append({'source': other.get('source'), 'deviation_ticks': deviation, 'skew_ms': skew,
                                'quantities_merged': False})
        if ctx.get('quote_synchronized') is False and valid_quote:
            reasons.append('MASTER_SOURCE_SYNCHRONIZATION_FAILED')
        return _fresh(current.get('last_ms'), ctx), not reasons, None, reasons or ['SOURCE_MAPPING_AND_CLOCK_CHECKS_PASSED'], {
            'instrument': instrument, 'source_last_ms': current.get('last_ms'), 'quote_ms': quote_ms,
            'source_event_ms': source_event_ms, 'clock_offset_ms': offset,
            'comparisons': comparisons, 'session': ctx.get('flow', {}).get('session'),
            'missing_fields': [name for name in ('quote', 'trade', 'book', 'reference')
                               if not _fresh(current.get('fields', {}).get(name), ctx)],
            'network_latency_ms': None, 'basis_translation': 'UNSUPPORTED_FOR_FUTURES_AND_PERPETUALS'}


def _candidate_reasons(candidate, ctx):
    cfg = ctx['config']
    tier = candidate.get('tier')
    threshold = cfg.tier_score_thresholds.get(tier, cfg.min_confidence) if ctx.get('strict_source_routing') else cfg.min_confidence
    required_groups = cfg.tier_minimum_groups.get(tier, cfg.minimum_groups) if ctx.get('strict_source_routing') else cfg.minimum_groups
    reasons = []
    if candidate.get('duplicate'):
        reasons.append('DUPLICATE_UNDERLYING_EVENT')
    if not candidate.get('activity'):
        reasons.append('INSUFFICIENT_VERIFIED_EXECUTION_ACTIVITY')
    if not _number(candidate.get('confidence')) or candidate['confidence'] < threshold:
        reasons.append('INSUFFICIENT_RESEARCH_SCORE')
    if sum(bool(value) for value in candidate.get('confirms', {}).values()) < required_groups:
        reasons.append('INSUFFICIENT_INDEPENDENT_EVIDENCE_GROUPS')
    if not candidate.get('quote_fresh') or not candidate.get('trade_fresh'):
        reasons.append('STALE_OR_UNAVAILABLE_QUOTE_EXECUTIONS')
    if not candidate.get('source_sync'):
        reasons.append('SOURCE_DESYNCHRONIZED')
    if candidate.get('conflicts'):
        reasons.append('CONFLICTING_MANDATORY_EVIDENCE')
    mandatory = {'A': ['footprint', 'delta', 'absorption', 'structure'],
                 'B': ['footprint', 'delta', 'structure'],
                 'C': ['structure']}.get(candidate.get('tier'), [])
    if candidate.get('tier') == 'C':
        mandatory += ['footprint'] if candidate.get('confirms', {}).get('footprint') else ['delta']
    if candidate.get('tier') == 'A' and candidate.get('tier_conditions', {}).get('A', {}).get('dom_required'):
        mandatory += ['dom']
    for group in mandatory:
        result = ctx.get('agent_results', {}).get(group)
        if ctx.get('agent_results') is not None and (not result or result.get('status') == 'ERROR' or not result.get('available')):
            reasons.append('MISSING_MANDATORY_AGENT_EVIDENCE:' + group)
        elif result and not result.get('approved'):
            reasons.append('MANDATORY_AGENT_APPROVAL_MISSING:' + group)
        elif result and result.get('approved') and result.get('bias') not in (None, candidate.get('bias')):
            reasons.append('CONFLICTING_MANDATORY_AGENT_DIRECTION:' + group)
    entry, stop, bias = candidate.get('entry'), candidate.get('stop'), candidate.get('bias')
    if bias not in ('BUY', 'SELL') or not _number(entry) or not _number(stop) or entry <= 0 or stop <= 0:
        reasons.append('INVALID_ENTRY_OR_INVALIDATION_REFERENCE')
    elif (entry - stop) * (1 if bias == 'BUY' else -1) <= 0:
        reasons.append('INVALID_STRUCTURAL_STOP_DIRECTION')
    targets = candidate.get('targets', [])
    if len(targets) < 2:
        reasons.append('TWO_VERIFIED_TARGET_REFERENCES_REQUIRED')
    prices = []
    for target in targets:
        price = target.get('price')
        if not _number(price) or not _number(entry) or bias not in ('BUY', 'SELL') or (price - entry) * (1 if bias == 'BUY' else -1) <= 0:
            reasons.append('INVALID_TARGET_REFERENCE')
            break
        if not target.get('basis') or price in prices:
            reasons.append('TARGET_REFERENCE_BASIS_OR_UNIQUENESS_INVALID')
            break
        prices.append(price)
    tier = candidate.get('tier')
    eligible = getattr(cfg, 'eligible_tiers', getattr(cfg, 'enabled_tiers', ['A', 'B', 'C']))
    if tier not in eligible:
        reasons.append('TIER_DISABLED_OR_UNKNOWN')
    return reasons


class SignalFilteringAgent(InternalAgent):
    key, label = 'filtering', 'Signal Filtering'

    def evaluate(self, ctx, **kwargs):
        candidate = kwargs['candidate']
        reasons = _candidate_reasons(candidate, ctx)
        if kwargs.get('duplicate') and 'DUPLICATE_UNDERLYING_EVENT' not in reasons:
            reasons.append('DUPLICATE_UNDERLYING_EVENT')
        validation = ctx.get('agent_results', {}).get('validation')
        if validation and not validation['approved']:
            reasons.append('INDEPENDENT_DATA_VALIDATION_REJECTED')
        return True, not reasons, candidate.get('bias'), reasons or ['QUALITY_FILTER_PASSED'], {
            'candidate_id': candidate.get('id'), 'tier': candidate.get('tier'),
            'available_groups': [name for name, value in candidate.get('availability', {}).items() if value],
            'missing_groups': [name for name, value in candidate.get('availability', {}).items() if not value],
            'confirmed_groups': [name for name, value in candidate.get('confirms', {}).items() if value],
            'conflicts': candidate.get('conflicts', []), 'confidence': candidate.get('confidence'),
            'score_threshold': ctx['config'].tier_score_thresholds.get(candidate.get('tier'), ctx['config'].min_confidence)
                               if ctx.get('strict_source_routing') else ctx['config'].min_confidence,
            'minimum_groups': ctx['config'].tier_minimum_groups.get(candidate.get('tier'), ctx['config'].minimum_groups)
                              if ctx.get('strict_source_routing') else ctx['config'].minimum_groups,
            'evidence_policy': 'STRICT_INSTRUMENT_TIER_REQUIREMENTS' if ctx.get('strict_source_routing') else 'LEGACY_GLOBAL_REQUIREMENTS'}


class FinalInstitutionalDecisionAgent(InternalAgent):
    key, label = 'decision', 'Final Decision'

    def evaluate(self, ctx, **kwargs):
        candidate, filtered = kwargs['candidate'], kwargs['filter_result']
        reasons = _candidate_reasons(candidate, ctx)
        if not filtered.get('approved'):
            reasons.extend(filtered.get('reasons') or ['QUALITY_FILTER_REJECTED'])
        validation = ctx.get('agent_results', {}).get('validation')
        if not validation or not validation.get('approved'):
            reasons.append('INDEPENDENT_DATA_VALIDATION_REJECTED')
        conditions = candidate.get('tier_conditions', {}).get(candidate.get('tier'), {})
        keys = {'A': ('liquidity_event', 'absorption', 'delta', 'footprint', 'price'),
                'B': ('displacement', 'stacked', 'delta_expansion', 'structure', 'volume'),
                'C': ('profile_interaction', 'order_flow', 'price')}.get(candidate.get('tier'), ())
        missing = [key for key in keys if not conditions.get(key)]
        if not keys:
            missing.append('known_tier')
        if candidate.get('tier') == 'A' and conditions.get('dom_required') and not conditions.get('dom'):
            missing.append('dom')
        reasons += ['MANDATORY_TIER_CONDITION_MISSING:' + key for key in missing]
        if candidate.get('status') in ('INVALIDATED', 'EXPIRED'):
            classification = candidate['status']
            reasons.append('CANDIDATE_LIFECYCLE_TERMINAL')
        elif not reasons:
            classification = 'CONFIRMED ' + candidate['bias']
        else:
            hard = any(reason.startswith(('INVALID_', 'STALE_', 'SOURCE_', 'DUPLICATE_', 'CONFLICTING_', 'INDEPENDENT_DATA_')) for reason in reasons)
            classification = 'NO TRADE' if hard or candidate.get('bias') not in ('BUY', 'SELL') else 'DEVELOPING ' + candidate['bias']
        return True, not reasons, candidate.get('bias'), list(dict.fromkeys(reasons)) or ['FINAL_MANDATORY_CHECKS_PASSED'], {
            'classification': classification, 'candidate_id': candidate.get('id'),
            'tier': candidate.get('tier'), 'tier_conditions': conditions, 'missing_conditions': missing,
            'mandatory_checks_independently_evaluated': True}


class ExhaustionMomentumAgent(InternalAgent):
    key, label = 'exhaustion_momentum', 'Exhaustion & Momentum'

    def evaluate(self, ctx, **kwargs):
        if not _execution(ctx):
            return False, False, None, ['VERIFIED_EXECUTIONS_UNAVAILABLE_OR_STALE'], {}
        flow, market = ctx['flow'], ctx.get('market', {})
        exhausted = exhaustion(flow, market, ctx.get('prior_bars', []))
        baseline = flow.get('baseline', {})
        bar = flow['bar']
        expanding = bool(baseline.get('available') and baseline.get('volume') is not None
                         and bar['buy'] + bar['sell'] > baseline['volume'])
        displacement = market.get('displacement_ticks')
        bias = ('BUY' if displacement >= ctx['config'].displacement_ticks else
                'SELL' if displacement <= -ctx['config'].displacement_ticks else None) if _number(displacement) else None
        return True, bool(bias and expanding), bias, ['MOMENTUM_VOLUME_CONFIRMED' if bias and expanding else 'MOMENTUM_OR_VOLUME_UNCONFIRMED'], {
            'exhaustion': exhausted, 'volume_expansion': expanding,
            'displacement_ticks': displacement, 'delta_acceleration': flow.get('delta_acceleration'),
            'evidence_lineage': 'SAME_EXECUTIONS_AS_DELTA_AND_FOOTPRINT_NOT_AN_ADDITIONAL_SCORE'}


class MasterSignalController:
    """One event fan-out and ordered validation/filter/decision dependencies."""
    def __init__(self, config, *, extended=False):
        self.config = config
        instances = [MarketDataCaptureAgent(), FootprintIntelligenceAgent(), DeltaCVDAnalysisAgent(),
                     AbsorptionExhaustionAgent(), DOMLiquidityIntelligenceAgent(), VolumeProfileAuctionAgent(),
                     MarketStructureSweepAgent(), MultiSourceDataValidationAgent(), SignalFilteringAgent(),
                     FinalInstitutionalDecisionAgent()]
        self.agents = {agent.key: agent for agent in instances}
        if extended:
            self.agents['exhaustion_momentum'] = ExhaustionMomentumAgent()
        self.counters = {'events_received': 0, 'events_processed': 0, 'candidate_signals': 0,
                         'rejected_signals': 0, 'confirmed_signals': 0}
        self.candidate_ids: OrderedDict[str, None] = OrderedDict()
        self.rejected_ids: OrderedDict[str, None] = OrderedDict()
        self.confirmed_ids: OrderedDict[str, None] = OrderedDict()

    def reset_analysis_coverage(self):
        for agent in self.agents.values():
            if isinstance(agent, VolumeProfileAuctionAgent):
                agent.profiles.clear()
            elif isinstance(agent, MarketStructureSweepAgent):
                agent.bias_by_stream.clear()

    def _remember(self, identities, identity):
        if not identity or identity in identities:
            return False
        identities[identity] = None
        if len(identities) > 20000:
            identities.popitem(last=False)
        return True

    def record_capture(self, event, accepted, reason, now, duplicate=False):
        self.counters['events_received'] += 1
        if accepted and not duplicate:
            self.counters['events_processed'] += 1
        ctx = {'event': event, 'now': now, 'config': self.config}
        return self.agents['capture'].run(ctx, accepted=accepted, reason=reason, duplicate=duplicate)

    def analyze(self, ctx):
        result = {}
        for key in ('footprint', 'delta', 'absorption', 'dom', 'profile', 'structure', 'validation'):
            result[key] = self.agents[key].run(ctx)
        if 'exhaustion_momentum' in self.agents:
            result['exhaustion_momentum'] = self.agents['exhaustion_momentum'].run(ctx)
        ctx['agent_results'] = result
        return result

    def filter(self, candidate, context, duplicate=False):
        identity = candidate.get('id', '')
        if self._remember(self.candidate_ids, identity):
            self.counters['candidate_signals'] += 1
        result = self.agents['filtering'].run(context, candidate=candidate, duplicate=duplicate)
        if not result['approved'] and self._remember(self.rejected_ids, identity):
            self.counters['rejected_signals'] += 1
        return result

    def decide(self, candidate, filter_result, context):
        result = self.agents['decision'].run(context, candidate=candidate, filter_result=filter_result)
        identity = candidate.get('id', '')
        if result['approved'] and self._remember(self.confirmed_ids, identity):
            self.counters['confirmed_signals'] += 1
        return result

    def snapshot(self, now, source_health):
        health = {row['source']: row for row in source_health}
        rows = []
        for key, agent in self.agents.items():
            per_source = {}
            for source in ('heatcharting', 'tradfye'):
                state = dict(agent.states.get(source, {'processed': 0, 'errors': 0, 'last_success_ms': None,
                                                     'last_event_ms': None, 'last_duration_ms': None,
                                                     'status': 'WAITING'}))
                connection = health.get(source, {}).get('status', 'UNAVAILABLE_APPROVED_INTERFACE')
                required = 'book' if key == 'dom' else 'trade' if key in ('footprint', 'delta', 'absorption', 'profile', 'structure') else 'quote' if key in ('validation', 'filtering', 'decision') else None
                field_health = health.get(source, {}).get('field_health', {})
                if state['status'] != 'ERROR':
                    if connection != 'LIVE':
                        state['status'] = 'DISCONNECTED' if key == 'capture' else 'WAITING'
                    elif required and field_health and field_health.get(required) != 'LIVE':
                        state['status'] = 'WAITING'
                    elif not isinstance(state['last_event_ms'], (int, float)) or now - state['last_event_ms'] > self.config.max_age_ms:
                        state['status'] = 'WAITING'
                state['source_connectivity'] = connection
                per_source[source] = state
            statuses = [state['status'] for state in per_source.values()]
            status = 'ERROR' if 'ERROR' in statuses else 'RUNNING' if 'RUNNING' in statuses else 'DISCONNECTED' if key == 'capture' else 'WAITING'
            durations = [state['last_duration_ms'] for state in per_source.values() if state['last_duration_ms'] is not None]
            updates = [state['last_success_ms'] for state in per_source.values() if state['last_success_ms'] is not None]
            current_reasons = [reason for result in agent.latest.values() for reason in result.get('reasons', [])]
            rows.append({'agent': key, 'id': key, 'label': agent.label, 'name': agent.label, 'status': status,
                         'events_received': sum(state['processed'] for state in per_source.values()),
                         'events_processed': sum(state['processed'] for state in per_source.values()),
                         'candidates': self.counters['candidate_signals'] if key in ('filtering', 'decision') else 0,
                         'rejected': self.counters['rejected_signals'] if key == 'filtering' else 0,
                         'confirmed': self.counters['confirmed_signals'] if key == 'decision' else 0,
                         'errors': sum(state['errors'] for state in per_source.values()),
                         'last_success_ms': max(updates) if updates else None,
                         'processing_latency_ms': max(durations) if durations else None,
                         'latency_ms': max(durations) if durations else None,
                         'reason': 'SOURCE_OR_REQUIRED_DATA_UNAVAILABLE' if status in ('WAITING', 'DISCONNECTED') else
                                   ', '.join(dict.fromkeys(current_reasons)),
                         'sources': per_source})
        return {'agents': rows, **self.counters,
                'results': {source: {key: copy.deepcopy(agent.latest[source]) for key, agent in self.agents.items()
                                    if source in agent.latest} for source in ('heatcharting', 'tradfye')}}
