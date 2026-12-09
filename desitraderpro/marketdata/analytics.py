import math
from collections import deque
from typing import Any

from ..microstructure.flow import FootprintEngine, executed_trade
from ..microstructure.profile import Profile, ProfileEngine

ESTIMATE_NOTE = 'ESTIMATED QUOTE ACTIVITY: one observation per quote; midpoint uptick = buy proxy, downtick = sell proxy, unchanged midpoint carries the last direction. Initial neutral observations do not contribute to delta. These are not executed trades or traded volume.'


class QuoteAnalytics:
    """Quote proxies are physically separate from verified executed-trade analytics."""
    def __init__(self, config, spec):
        self.config, self.spec = config, spec
        self.step = float(spec.get('trade_tick_size') or spec.get('point') or .01)
        self.flow = FootprintEngine(config, self.step)
        self.profile = ProfileEngine(config, self.step)
        self.broker_profile = ProfileEngine(config, self.step)
        self.ticks: deque[dict[str, Any]] = deque(maxlen=20000)
        self.direction = 0
        self.neutral = self.observed = 0
        self.latest = None
        self.cached = {}

    def add(self, tick):
        price, stamp = (tick['bid'] + tick['ask']) / 2, tick['time_msc']
        if self.latest:
            previous = (self.latest['bid'] + self.latest['ask']) / 2
            self.direction = 1 if price > previous else -1 if price < previous else self.direction
        self.observed += 1
        self.profile.add(price, 1., stamp)
        # MqlTick.volume is the last deal's volume, not activity of this quote.
        # Count it only on a source event that reports an actual trade update.
        trade = executed_trade({'source': tick.get('transport_source'), 'flags': tick.get('flags'),
                                'time_msc': stamp, 'last': tick.get('last'),
                                'volume': tick.get('tick_volume'), 'volume_real': tick.get('real_volume')})
        if trade:
            self.broker_profile.add(trade['price'], trade['volume'], stamp)
        if self.direction:
            self.flow.add({'time_msc': stamp, 'price': price, 'volume': 1.,
                           'side': 'BUY' if self.direction > 0 else 'SELL', 'source': tick['source_id'],
                           'side_method': 'MIDPOINT_TICK_DIRECTION_PROXY', 'quality': 'ESTIMATED'})
        else:
            self.neutral += 1
        self.ticks.append(tick)
        self.latest = tick
        self.cached.clear()

    def range_profile(self, start, end):
        result = Profile(self.config, self.step, start/1000)
        for tick in self.ticks:
            if start <= tick['time_msc'] <= end:
                result.add((tick['bid']+tick['ask'])/2, 1., tick['time_msc'])
        return {**result.snapshot(), 'classification': 'ESTIMATED', 'quantity_unit': 'QUOTE_OBSERVATIONS',
                'range_complete': bool(self.ticks and self.ticks[0]['time_msc'] <= start),
                'coverage': 'Retained quote observations only; maximum 20,000'}

    def statistics(self, now):
        ticks = [t for t in self.ticks if 0 <= now-t['time_msc'] <= 10000]
        if not ticks:
            return {'status': 'UNAVAILABLE', 'window_seconds': 10, 'tick_rate': 0,
                    'observed_ticks': self.observed, 'market_regime': 'INSUFFICIENT_DATA'}
        prices = [(t['bid']+t['ask'])/2 for t in ticks]
        changes = [b-a for a, b in zip(prices, prices[1:])]
        elapsed = (ticks[-1]['time_msc']-ticks[0]['time_msc'])/1000
        velocity = (prices[-1]-prices[0])/elapsed if elapsed > 0 else 0
        velocities = [(prices[i]-prices[i-1])/((ticks[i]['time_msc']-ticks[i-1]['time_msc'])/1000)
                      for i in range(1, len(ticks)) if ticks[i]['time_msc'] > ticks[i-1]['time_msc']]
        acceleration = (velocities[-1]-velocities[0])/elapsed if len(velocities)>1 and elapsed>0 else 0
        avg = sum(changes)/len(changes) if changes else 0
        volatility = math.sqrt(sum((v-avg)**2 for v in changes)/len(changes)) if changes else 0
        spread = [t['spread'] for t in ticks]
        up, down = sum(v>0 for v in changes), sum(v<0 for v in changes)
        threshold = self.step*self.config.ticks_per_level
        return {'status': 'OBSERVED', 'window_seconds': 10, 'observed_ticks': self.observed,
                'tick_rate': len(ticks)/10, 'quote_update_frequency_hz': len(ticks)/10,
                'velocity_price_per_second': velocity, 'acceleration_price_per_second2': acceleration,
                'volatility_price_stddev': volatility, 'tick_imbalance': (up-down)/(up+down) if up+down else 0,
                'spread_min': min(spread), 'spread_max': max(spread), 'spread_mean': sum(spread)/len(spread),
                'spread_latest': spread[-1], 'high': max(prices), 'low': min(prices),
                'market_regime': 'TRENDING_PROXY' if abs(prices[-1]-prices[0])>threshold*2 else 'VOLATILE_PROXY' if volatility>threshold else 'RANGING_PROXY',
                'regime_threshold_price': threshold, 'classification': 'ESTIMATED'}

    def snapshot(self, now, seconds=60, session='session', bar_limit=120):
        self.flow.ensure_period(seconds)
        flow = self.flow.snapshot(now, seconds, bar_limit)
        bars = flow['periods'].get(str(seconds), {}).get('bars', [])
        flow['status'] = 'ESTIMATED' if flow['status'] == 'LIVE' else flow['status']
        if flow.get('absorption'):
            flow['absorption'] = 'CONCENTRATED_QUOTE_ACTIVITY_PROXY'
        if flow.get('exhaustion'):
            flow['exhaustion'] = 'DECLINING_QUOTE_ACTIVITY_PROXY'
        flow.update(bars=bars, classification='ESTIMATED', method='MIDPOINT_TICK_DIRECTION_PROXY',
                    genuine_trade_side_volume=False, quantity_unit='QUOTE_OBSERVATIONS',
                    observed_ticks=self.observed, neutral_observations=self.neutral, warning=ESTIMATE_NOTE,
                    coverage='OBSERVED_QUOTES_SINCE_CONNECTION_OR_CONFIGURATION')
        series = [{k: b.get(k) for k in ('time', 'cvd', 'session_cvd', 'delta', 'buy', 'sell')} for b in bars]
        momentum = bars[-1]['delta']-bars[-2]['delta'] if len(bars)>1 else None
        delta = {'status': flow['status'], 'mode': 'ESTIMATED', 'classification': 'ESTIMATED',
                 'quantity_unit': 'QUOTE_OBSERVATIONS', 'method': 'MIDPOINT_TICK_DIRECTION_PROXY',
                 'genuine_executed_delta': False,
                 'value': flow['cvd'], 'session_delta': flow['session_cvd'], 'buy': flow['buy_volume'],
                 'sell': flow['sell_volume'], 'series': series, 'momentum': momentum,
                 'reversal': bool(len(bars)>1 and bars[-1]['delta']*bars[-2]['delta']<0),
                 'exhaustion': flow.get('exhaustion'), 'divergence': flow['periods'].get(str(seconds), {}).get('delta_divergence')}
        selected_profile = self.profile.windows.get(session)
        profile = selected_profile.snapshot() if selected_profile else {}
        selected_broker_profile = self.broker_profile.windows.get(session)
        broker_profile = selected_broker_profile.snapshot() if selected_broker_profile else {'available': False, 'volume': {'total': 0}, 'levels': []}
        return {'footprint': flow, 'cvd': delta,
                'volume_profile': {**profile, 'method': 'QUOTE_COUNT', 'classification': 'ESTIMATED', 'quantity_unit': 'QUOTE_OBSERVATIONS'},
                'broker_volume_profile': {**broker_profile,
                    'method': 'BROKER_REPORTED_EXECUTED_VOLUME', 'classification': 'BROKER_REPORTED',
                    'quantity_unit': 'BROKER_TRADE_UNITS', 'centralized_exchange_volume': False,
                    'warning': 'Only LAST/VOLUME trade updates at the actual trade price; ordinary quotes do not contribute.'},
                'statistics': self.statistics(now), 'quantity_unit': 'QUOTE_OBSERVATIONS',
                'analytics_mode': 'ESTIMATED', 'classification_note': ESTIMATE_NOTE}

    def signals(self, now, source):
        recent = [t for t in self.ticks if 0 <= now-t['time_msc'] <= 10000]
        if len(recent)<10:
            return []
        prices = [(t['bid']+t['ask'])/2 for t in recent]
        half = len(prices)//2
        old, new = prices[:half], prices[half:]
        step = self.step*self.config.ticks_per_level
        flow = self.flow.snapshot(now, 60, 3)
        kinds = []
        if max(prices)-min(prices) <= 2*step and abs(flow['classified_cvd']) >= self.config.large_trade_volume:
            kinds.append(('ABSORPTION', 'Potential buying absorption proxy' if self.direction>0 else 'Potential selling absorption proxy'))
        if max(new)>max(old) and new[-1]<max(old):
            kinds.extend([('FAILED_BREAKOUT', 'Potential failed upward breakout'), ('STOP_RUN', 'Possible upside stop run proxy')])
        if min(new)<min(old) and new[-1]>min(old):
            kinds.extend([('FAILED_BREAKOUT', 'Potential failed downward breakout'), ('STOP_RUN', 'Possible downside stop run proxy')])
        if abs(prices[-1]-prices[-2])>step:
            kinds.append(('PRICE_REJECTION', 'Potential aggressive price rejection proxy'))
        if flow.get('exhaustion'):
            kinds.append(('EXHAUSTION', 'Potential quote activity exhaustion'))
        if flow['periods'].get('60', {}).get('delta_divergence'):
            kinds.append(('DELTA_DIVERGENCE', 'Potential quote-delta divergence'))
        score = min(.95, len(recent)/(len(recent)+20))
        return [{'kind': kind, 'label': label, 'timestamp_ms': recent[-1]['time_msc'],
                 'price': prices[-1], 'source': source, 'classification': 'ESTIMATED', 'data_quality': recent[-1]['data_quality'],
                 'confidence_score': score, 'confidence_method': 'Observation sufficiency n/(n+20), capped .95; not probability or validated prediction',
                 'status': 'POTENTIAL', 'detection_conditions': label,
                 'evidence': {'quotes': len(recent), 'price_range': max(prices)-min(prices), 'aggregation_step': step,
                              'tick_delta': flow['classified_cvd'], 'actual_executions': False},
                 'limitation': 'Quote-only proxy; absorption and stop runs cannot be confirmed'} for kind, label in kinds]
