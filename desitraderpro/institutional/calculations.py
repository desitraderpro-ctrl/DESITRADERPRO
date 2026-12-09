"""Incremental calculations over authoritative executions; no quote-volume inference."""
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from statistics import mean
from typing import Any
from zoneinfo import ZoneInfo

from ..microstructure.profile import price_level, value_area


def session_key(stamp_ms, config):
    local = datetime.fromtimestamp(stamp_ms / 1000, timezone.utc).astimezone(ZoneInfo(config.session_timezone))
    reset = local.replace(hour=config.session_reset_hour, minute=0, second=0, microsecond=0)
    if local < reset:
        reset -= timedelta(days=1)
    return reset.isoformat()


def diagonal_imbalances(levels, config):
    """Ask at p+tick against Bid at p; absent price bins are unavailable."""
    buy, sell, comparisons = [], [], []
    for lower in sorted(levels):
        upper = lower + 1
        if upper not in levels:
            continue
        bid, ask = levels[lower]['sell'], levels[upper]['buy']
        bullish = ask >= config.minimum_level_volume and ask > bid and ask >= config.imbalance_ratio * bid
        bearish = bid >= config.minimum_level_volume and bid > ask and bid >= config.imbalance_ratio * ask
        if bullish:
            buy.append(upper)
        if bearish:
            sell.append(lower)
        comparisons.append({'bid_level': lower, 'ask_level': upper, 'bid_volume': bid,
                            'ask_volume': ask, 'bullish': bullish, 'bearish': bearish})

    def run(values):
        maximum = length = 0
        last = None
        for value in values:
            length = length + 1 if last is not None and value == last + 1 else 1
            maximum, last = max(maximum, length), value
        return maximum

    return {'buy_stack': run(buy), 'sell_stack': run(sell), 'comparisons': comparisons,
            'available': bool(comparisons), 'method': 'diagonal_adjacent_verified_execution_bins'}


class ExecutionFlow:
    def __init__(self, config, instrument):
        self.config, self.instrument = config, instrument
        self.bars: deque[dict[str, Any]] = deque(maxlen=5000)
        self.session_cvd = 0.
        self.session = None
        self.profile: Counter[int] = Counter()
        self.price_volume = self.volume = 0.
        self.session_first_ms = None
        self.last_ms = None
        self.retained_cells = 0
        self.baseline_minute = None
        self.baseline_cache: dict[str, Any] = {}

    def add(self, event, stamp_ms):
        if event.kind != 'trade' or event.price is None or event.quantity is None:
            raise ValueError('Authoritative execution required')
        if self.last_ms is not None and stamp_ms < self.last_ms:
            raise ValueError('Out-of-order execution timestamp')
        level = price_level(event.price, self.instrument.tick_size)
        current_session = session_key(stamp_ms, self.config)
        minute = stamp_ms // 60000
        same_bar = bool(self.bars and self.bars[-1]['minute'] == minute)
        if current_session == self.session and level not in self.profile and len(self.profile) >= self.config.max_profile_levels:
            raise ValueError('Observed session profile level limit reached; reset feed coverage')
        if same_bar and level not in self.bars[-1]['levels'] and len(self.bars[-1]['levels']) >= self.config.max_bar_levels:
            raise ValueError('Footprint level limit reached; reset feed coverage')
        if current_session != self.session:
            self.session = current_session
            self.session_cvd = self.price_volume = self.volume = 0.
            self.profile.clear()
            self.session_first_ms = stamp_ms
        quantity = event.quantity
        price = event.price
        self.session_cvd += quantity if event.side == 'BUY' else -quantity
        self.profile[level] += quantity
        self.volume += quantity
        self.price_volume += price * quantity
        if not self.bars or self.bars[-1]['minute'] != minute:
            local = datetime.fromtimestamp(stamp_ms / 1000, timezone.utc).astimezone(ZoneInfo(self.config.session_timezone))
            if len(self.bars) == self.bars.maxlen:
                self.retained_cells -= len(self.bars[0]['levels'])
            self.bars.append({'minute': minute, 'session': current_session,
                              'activity_bucket': (local.hour * 60 + local.minute) // self.config.activity_bucket_minutes,
                              'open': price, 'high': price, 'low': price, 'close': price,
                              'buy': 0., 'sell': 0., 'executions': 0, 'levels': {}, 'cvd': 0.,
                              'low_cvd': self.session_cvd, 'high_cvd': self.session_cvd,
                              'buy_first': None, 'sell_first': None, 'buy_high': None, 'sell_low': None})
        bar = self.bars[-1]
        if price <= bar['low']:
            bar['low_cvd'] = self.session_cvd if price < bar['low'] else min(bar['low_cvd'], self.session_cvd)
        if price >= bar['high']:
            bar['high_cvd'] = self.session_cvd if price > bar['high'] else max(bar['high_cvd'], self.session_cvd)
        bar['high'], bar['low'], bar['close'] = max(bar['high'], price), min(bar['low'], price), price
        field = 'buy' if event.side == 'BUY' else 'sell'
        bar[field] += quantity
        bar['executions'] += event.execution_count
        bar['cvd'] = self.session_cvd
        if bar[field + '_first'] is None:
            bar[field + '_first'] = price
        extremum = field + ('_high' if field == 'buy' else '_low')
        bar[extremum] = price if bar[extremum] is None else (max if field == 'buy' else min)(bar[extremum], price)
        if level not in bar['levels']:
            self.retained_cells += 1
        cell = bar['levels'].setdefault(level, {'buy': 0., 'sell': 0.})
        cell[field] += quantity
        while self.retained_cells > self.config.max_retained_cells and len(self.bars) > 1:
            self.retained_cells -= len(self.bars.popleft()['levels'])
            self.baseline_minute = None
        self.last_ms = stamp_ms

    def snapshot(self):
        if not self.bars:
            return {'available': False}
        config, bar = self.config, self.bars[-1]
        history = list(self.bars)[:-1]
        # Match local session hour/time-of-day. Never silently fill a thin baseline.
        if self.baseline_minute != bar['minute']:
            comparable = [row for row in history if row['activity_bucket'] == bar['activity_bucket']][-config.baseline_bars:]
            self.baseline_cache = {'available': len(comparable) == config.baseline_bars, 'bars': len(comparable),
                                  'volume': mean(row['buy'] + row['sell'] for row in comparable) if comparable else None,
                                  'absolute_delta': mean(abs(row['buy'] - row['sell']) for row in comparable) if comparable else None,
                                  'method': 'session_timezone_time_of_day_bucket'}
            self.baseline_minute = bar['minute']
        total, delta = bar['buy'] + bar['sell'], bar['buy'] - bar['sell']
        same_session = [row for row in history if row['session'] == self.session]
        prior_delta = same_session[-1]['buy'] - same_session[-1]['sell'] if same_session else None
        rolling = [row for row in same_session + [bar]
                   if bar['minute'] - row['minute'] < config.rolling_bars]
        baseline = dict(self.baseline_cache)
        older = [row for row in same_session if config.divergence_min_bars
                 <= bar['minute'] - row['minute'] <= config.divergence_max_bars]
        bullish = bearish = False
        if older:
            low, high = min(older, key=lambda row: row['low']), max(older, key=lambda row: row['high'])
            bullish = bar['low'] < low['low'] and bar['low_cvd'] > low.get('low_cvd', low['cvd'])
            bearish = bar['high'] > high['high'] and bar['high_cvd'] < high.get('high_cvd', high['cvd'])
        va = value_area(dict(self.profile))
        step = self.instrument.tick_size
        profile = {key: value * step if key in ('poc', 'vah', 'val') and value is not None else value
                   for key, value in va.items()}
        average = mean(self.profile.values()) if self.profile else 0
        profile['hvn'] = [key * step for key, value in self.profile.items() if value >= average * 1.5]
        profile['lvn'] = [key * step for key, value in self.profile.items() if value <= average * .5]
        profile['vwap'] = self.price_volume / self.volume if self.volume else None
        profile['coverage'] = 'OBSERVED_EXECUTIONS_SINCE_SESSION_FIRST_EVENT'
        return {'available': True, 'bar': bar, 'baseline': baseline,
                'tick_size': step, 'timestamp_ms': self.last_ms,
                'delta': delta, 'delta_percentage': delta / total * 100 if total else None,
                'rolling_delta': sum(row['buy'] - row['sell'] for row in rolling),
                'rolling_window_minutes': config.rolling_bars, 'rolling_observed_bars': len(rolling),
                'session_cvd': self.session_cvd, 'session': self.session,
                'session_first_ms': self.session_first_ms, 'session_coverage': 'OBSERVED_SINCE_FIRST_EVENT',
                'bullish_divergence': bullish, 'bearish_divergence': bearish,
                'negative_weakening': prior_delta is not None and prior_delta < delta <= 0,
                'positive_weakening': prior_delta is not None and prior_delta > delta >= 0,
                'delta_acceleration': delta - prior_delta if prior_delta is not None else None,
                'footprint': diagonal_imbalances(bar['levels'], config), 'profile': profile}


class LiquidityIntelligence:
    def __init__(self, config, step):
        self.config, self.step = config, step
        self.levels: dict[tuple[str, int], float] = {}
        self.first_seen: dict[tuple[str, int], int] = {}
        self.executions: deque[tuple] = deque(maxlen=10000)
        self.replenishments: deque[dict[str, Any]] = deque(maxlen=100)
        self.changes: deque[dict[str, Any]] = deque(maxlen=100)
        self.last_ms = None
        self.last_sequence = None
        self.matching_complete = True

    def execution(self, event, stamp_ms):
        if event.kind != 'trade' or event.price is None or event.quantity is None:
            raise ValueError('Authoritative execution required')
        if len(self.executions) == self.executions.maxlen and self.last_sequence is not None and self.executions[0][1] > self.last_sequence:
            self.matching_complete = False
        self.executions.append((stamp_ms, event.sequence, 'ASK' if event.side == 'BUY' else 'BID',
                                price_level(event.price, self.step), event.quantity))

    def book(self, event, stamp_ms):
        if self.last_ms is not None and (stamp_ms < self.last_ms or event.sequence <= self.last_sequence):
            raise ValueError('Out-of-order book event')
        current = {(row.side, price_level(row.price, self.step)): row.quantity for row in event.levels if row.quantity}
        interval_fresh = self.last_ms is not None and stamp_ms - self.last_ms <= self.config.max_age_ms
        for key, quantity in current.items():
            if key not in self.levels:
                self.first_seen[key] = stamp_ms
            previous = self.levels.get(key)
            if previous is None:
                continue
            executed = sum(q for t, sequence, side, level, q in self.executions
                           if (side, level) == key and self.last_sequence < sequence < event.sequence
                           and self.last_ms <= t <= stamp_ms
                           and stamp_ms - t <= self.config.max_age_ms) if self.matching_complete and interval_fresh else 0.
            replenished = max(0., quantity - previous + executed)
            if executed and replenished > 0:
                self.replenishments.append({'side': key[0], 'price': key[1] * self.step,
                                            'executed': executed, 'replenished': replenished,
                                            'visible_before': previous, 'timestamp_ms': stamp_ms})
            if quantity != previous:
                self.changes.append({'side': key[0], 'price': key[1] * self.step,
                                     'net_change': quantity - previous, 'executed': executed,
                                     'cancellations': None, 'classification': 'NET_CHANGE_NOT_ORDER_ID_CLASSIFIED',
                                     'timestamp_ms': stamp_ms})
        for key, quantity in self.levels.items():
            if key in current:
                continue
            self.changes.append({'side': key[0], 'price': key[1] * self.step,
                                 'net_change': -quantity, 'executed': None,
                                 'cancellations': None, 'classification': 'NET_REMOVAL_NOT_ORDER_ID_CLASSIFIED',
                                 'timestamp_ms': stamp_ms})
        self.first_seen = {key: self.first_seen[key] for key in current}
        self.levels, self.last_ms = current, stamp_ms
        self.last_sequence = event.sequence
        self.executions.clear()
        self.matching_complete = True

    def snapshot(self, now_ms):
        available = self.last_ms is not None and 0 <= now_ms - self.last_ms <= self.config.max_age_ms
        if not available:
            return {'available': False, 'status': 'UNAVAILABLE' if self.last_ms is None else 'STALE',
                    'cancellations': None, 'iceberg': 'UNAVAILABLE'}
        bids = sorted(((p * self.step, q) for (s, p), q in self.levels.items() if s == 'BID'), reverse=True)[:self.config.depth_levels]
        asks = sorted((p * self.step, q) for (s, p), q in self.levels.items() if s == 'ASK')[:self.config.depth_levels]
        bid, ask = sum(q for _, q in bids), sum(q for _, q in asks)
        recent = [row for row in self.replenishments if 0 <= now_ms - row['timestamp_ms'] <= self.config.max_age_ms
                  and (row['side'], price_level(row['price'], self.step)) in self.levels]
        counts = Counter((row['side'], row['price']) for row in recent)
        iceberg = any(count >= 3 and sum(row['executed'] for row in recent if (row['side'], row['price']) == key)
                      >= 3 * max(row['visible_before'] for row in recent if (row['side'], row['price']) == key)
                      for key, count in counts.items())
        return {'available': True, 'status': 'LIVE', 'bid_quantity': bid, 'ask_quantity': ask,
                'imbalance': (bid - ask) / (bid + ask) if bid + ask else None,
                'bids': bids, 'asks': asks, 'replenishments': recent,
                'changes': [row for row in self.changes if 0 <= now_ms - row['timestamp_ms'] <= self.config.max_age_ms],
                'persistent_levels': [{'side': s, 'price': p * self.step, 'age_ms': now_ms - first}
                                      for (s, p), first in self.first_seen.items() if now_ms - first >= 500],
                'iceberg': 'POTENTIAL_ICEBERG_INFERENCE' if iceberg else 'NOT_CONFIRMED',
                'cancellations': None, 'cancellation_status': 'UNAVAILABLE_WITHOUT_ORDER_ID_EVENTS',
                'timestamp_ms': self.last_ms}


def structure(flow, bars, references, step):
    if not flow.get('available') or len(bars) < 4:
        return {'available': False}
    current, prior = bars[-1], list(bars)[-4:-1]
    if any(row.get('session') != current.get('session') for row in prior):
        return {'available': False, 'reason': 'Session structure warmup required'}
    if [row['minute'] for row in prior] != list(range(current['minute'] - 3, current['minute'])):
        return {'available': False, 'reason': 'Three consecutive observed M1 bars required'}
    low, high = min(row['low'] for row in prior), max(row['high'] for row in prior)
    reference_low = references.get('support', references.get('previous_session_low', low))
    reference_high = references.get('resistance', references.get('previous_session_high', high))
    bullish_sweep = current['low'] < reference_low and current['close'] > reference_low
    bearish_sweep = current['high'] > reference_high and current['close'] < reference_high
    return {'available': True, 'low': low, 'high': high,
            'bullish_sweep': bullish_sweep, 'bearish_sweep': bearish_sweep,
            'bullish_reclaim': current['close'] > max(row['close'] for row in prior),
            'bearish_breakdown': current['close'] < min(row['close'] for row in prior),
            'bullish_swing_break': current['close'] > high,
            'bearish_swing_break': current['close'] < low,
            'displacement_ticks': (current['close'] - current['open']) / step,
            'sweep_low': current['low'], 'sweep_high': current['high'],
            'reference_low': reference_low, 'reference_high': reference_high,
            'anchor': prior[-1]['minute']}


def absorption(flow, market, previous_bars):
    if not flow.get('available') or not market.get('available') or not flow['baseline']['available']:
        return {'available': False}
    bar, baseline = flow['bar'], flow['baseline']
    previous_bars = [row for row in previous_bars if row.get('session') == bar.get('session')
                     and 0 < bar['minute'] - row['minute'] <= 20]
    total = bar['buy'] + bar['sell']
    result: dict[str, Any] = {'available': True}
    for bias, side, sweep, reclaim, divergence in (
        ('bullish', 'sell', 'bullish_sweep', 'bullish_reclaim', 'bullish_divergence'),
        ('bearish', 'buy', 'bearish_sweep', 'bearish_breakdown', 'bearish_divergence')):
        first = bar.get(side + '_first')
        extreme = bar.get(side + ('_low' if side == 'sell' else '_high'))
        progress = abs(extreme - first) if extreme is not None and first is not None else abs(bar['close'] - bar['open'])
        typical_range = mean(row['high'] - row['low'] for row in previous_bars[-20:]) if previous_bars else 0
        step = flow.get('tick_size', 0.)
        edge = bar['low'] if side == 'sell' else bar['high']
        at_extreme = sum(cell[side] for level, cell in bar.get('levels', {}).items()
                         if abs(level * step - edge) <= 2 * step) if step else 0.
        failed = sum(row['low'] <= market['reference_low'] and row['close'] > market['reference_low']
                     if bias == 'bullish' else row['high'] >= market['reference_high'] and row['close'] < market['reference_high']
                     for row in previous_bars if bar['minute'] - row['minute'] <= 5)
        failed += int(bar['low'] <= market['reference_low'] and bar['close'] > market['reference_low']
                      if bias == 'bullish' else bar['high'] >= market['reference_high'] and bar['close'] < market['reference_high'])
        components = {'volume_above_baseline': 2 if total > baseline['volume'] else 0,
                      'aggression_at_extreme': 2 if at_extreme > baseline['volume'] * .5 and market[sweep] else 0,
                      'low_progress': 3 if at_extreme > baseline['volume'] * .5 and typical_range > 0 and progress <= typical_range * .5 else 0,
                      'repeated_failed_attempts': 2 if failed >= 2 else 0,
                      'delta_divergence': 2 if flow[divergence] else 0,
                      'structural_response': 3 if market[reclaim] else 0}
        score = sum(components.values())
        result[bias] = {'score': score, 'components': components,
                        'aggression_at_extreme': at_extreme, 'aggression_price_progress': progress,
                        'confirmed_price_response': market[reclaim],
                        'classification': 'HIGH_CONFLUENCE' if score >= 12 else 'STRONG' if score >= 9 else 'CANDIDATE' if score >= 7 else 'NOT_CONFIRMED'}
    return result


def exhaustion(flow, market, previous_bars):
    """Research candidate: diminished authoritative aggression and rejected extreme."""
    if not flow.get('available') or not market.get('available') or not flow['baseline']['available'] or not previous_bars:
        return {'available': False}
    bar, previous = flow['bar'], previous_bars[-1]
    if previous.get('session') != bar.get('session') or bar['minute'] - previous['minute'] != 1:
        return {'available': False}
    result: dict[str, Any] = {'available': True}
    for bias, side, sweep, response in (('bullish', 'sell', 'bullish_sweep', 'bullish_reclaim'),
                                      ('bearish', 'buy', 'bearish_sweep', 'bearish_breakdown')):
        weakening = bar[side] < previous[side] * .5 and previous[side] > flow['baseline']['volume'] * .5
        rejected = bool(market[sweep])
        candidate = weakening and rejected
        result[bias] = {'candidate': candidate, 'confirmed_price_response': candidate and bool(market[response]),
                        'previous_aggressive_volume': previous[side], 'current_aggressive_volume': bar[side],
                        'classification': 'RESEARCH_EXHAUSTION_WITH_PRICE_RESPONSE' if candidate and market[response]
                        else 'CANDIDATE' if candidate else 'NOT_CONFIRMED'}
    return result
