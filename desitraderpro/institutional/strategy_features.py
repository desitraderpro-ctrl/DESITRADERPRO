"""Candle features and named specialists belonging to the nine strategy parents.

Auction observations belong exclusively to strategy parent 8. UTC
aggregation requires complete closed M1 buckets. Pivot confirmation uses only
already observed closed candles, never future replay bars.
"""
import math
from datetime import datetime, timedelta, timezone
from statistics import mean, pstdev
from typing import Any
from zoneinfo import ZoneInfo

LAYERS = {'M1': 60, 'M3': 180, 'M5': 300, 'M15': 900, 'M30': 1800, 'H1': 3600}
SPECIALISTS = {
    'smc': 'BOS Detection Agent|CHoCH Detection Agent|Order Block Recognition Agent|Fair Value Gap Recognition Agent|Liquidity Pool Recognition Agent|Premium and Discount Agent|Displacement Detection Agent|Swing Structure Agent|Market Structure Shift Agent|Price Rejection Agent',
    'liquidity_sweep': 'Buy-Side Liquidity Agent|Sell-Side Liquidity Agent|Equal High Detection Agent|Equal Low Detection Agent|Liquidity Sweep Agent|Stop-Hunt Pattern Agent|False Breakout Agent|Rejection Candle Agent|Liquidity Reversal Agent|Previous High/Low Agent',
    'ema_momentum': 'EMA 9 Agent|EMA 21 Agent|EMA 50 Agent|EMA Alignment Agent|EMA Crossover Agent|Trend Continuation Agent|Pullback Entry Agent|Momentum Strength Agent|Momentum Exhaustion Agent',
    'vwap_ema': 'VWAP Calculation Agent|VWAP Position Agent|VWAP Slope Agent|VWAP Rejection Agent|VWAP Breakout Agent|EMA Confluence Agent|VWAP Pullback Agent|Trend Continuation Agent',
    'rsi_bollinger': 'RSI Calculation Agent|RSI Overbought Agent|RSI Oversold Agent|RSI Divergence Agent|Bollinger Band Agent|Bollinger Expansion Agent|Bollinger Squeeze Agent|Mean Reversion Agent|Momentum Exhaustion Agent',
    'breakout_momentum': 'Resistance Breakout Agent|Support Breakdown Agent|Range Breakout Agent|Candle Momentum Agent|Breakout Retest Agent|False Breakout Agent|Volatility Expansion Agent|Momentum Continuation Agent|Price Acceleration Agent|ATR Expansion Agent',
    'asian_london': 'Asian Session High Agent|Asian Session Low Agent|London Opening Agent|Session Breakout Agent|Session Liquidity Sweep Agent|Session Reversal Agent|Session Momentum Agent|London Range Agent|New York Opening Agent',
    'fibonacci_fvg': 'Auction Value Area Agent|Market Profile Reference Agent|TPO Observation Agent|Footprint Observation Agent|Fibonacci Retracement Agent|Fibonacci 50% Agent|Fibonacci 61.8% Agent|Fibonacci 78.6% Agent|Auction Imbalance Agent|Auction Acceptance and Rejection Agent',
    'ai_adaptive': 'Visual Chart Intelligence Agent|Multi-Timeframe Analysis Agent|Market Regime Detection Agent|Bullish Probability Agent|Bearish Probability Agent|Strategy Agreement Agent|Conflicting Evidence Agent|Signal Confidence Agent|Entry Optimization Agent|Stop Loss Optimization Agent|Take Profit Optimization Agent|Adaptive Strategy Selection Agent|Signal Lifecycle Agent|Final AI Decision Agent',
}


def ema(values, period):
    value, alpha = values[0], 2/(period+1)
    for item in values[1:]:
        value += alpha*(item-value)
    return value


def rsi(values, period=14):
    changes = [b-a for a, b in zip(values, values[1:])]
    gain = mean(max(0, value) for value in changes[:period])
    loss = mean(max(0, -value) for value in changes[:period])
    for value in changes[period:]:
        gain = (gain*(period-1)+max(0, value))/period
        loss = (loss*(period-1)+max(0, -value))/period
    return 50 if gain == loss == 0 else 100 if loss == 0 else 100-100/(1+gain/loss)


def pivots(bars, radius=2):
    highs, lows = [], []
    for index in range(radius, len(bars)-radius):
        window = bars[index-radius:index+radius+1]
        if all(bars[index]['high'] > b['high'] for j, b in enumerate(window) if j != radius):
            highs.append({'index': index, 'price': bars[index]['high'], 'time': bars[index].get('time')})
        if all(bars[index]['low'] < b['low'] for j, b in enumerate(window) if j != radius):
            lows.append({'index': index, 'price': bars[index]['low'], 'time': bars[index].get('time')})
    return highs, lows


def timeframe_layers(bars, now, max_age_ms=5000):
    layers = {}
    for frame, seconds in LAYERS.items():
        buckets: dict[int, list[dict[str, Any]]] = {}
        for bar in bars:
            stamp = bar.get('time')
            if not isinstance(stamp, (int, float)) or stamp*1000+60000 > now:
                continue
            buckets.setdefault(int(stamp)//seconds*seconds, []).append(bar)
        complete = []
        for stamp, group in sorted(buckets.items()):
            group = sorted(group, key=lambda b: b['time'])
            if [b['time'] for b in group] != list(range(stamp, stamp+seconds, 60)):
                continue
            complete.append({'time': stamp, 'open': group[0]['open'], 'high': max(b['high'] for b in group),
                             'low': min(b['low'] for b in group), 'close': group[-1]['close'],
                             'real_volume': sum(b.get('real_volume', 0) for b in group), 'closed': True})
        age = now-(complete[-1]['time']+seconds)*1000 if complete else None
        fresh = age is not None and 0 <= age <= seconds*1000+max_age_ms
        bias = None
        if fresh and len(complete) >= 6:
            closes = [b['close'] for b in complete]
            delta = closes[-1]-mean(closes[-6:])
            scale = mean(b['high']-b['low'] for b in complete[-14:])
            bias = 'BUY' if delta > scale*.1 else 'SELL' if delta < -scale*.1 else 'NEUTRAL'
        hi, lo = pivots(complete)
        layers[frame] = {'timeframe': frame, 'instrument': 'XAUUSD', 'seconds': seconds,
            'status': 'READY' if fresh and bias else 'STALE' if age is not None and not fresh else 'INSUFFICIENT_HISTORY',
            'bias': bias, 'bars': complete, 'bar_count': len(complete), 'source_timestamp_ms': (complete[-1]['time']+seconds)*1000 if complete else None,
            'observation_timestamp_ms': now, 'age_ms': age, 'verification_status': 'VERIFIED_MT5_OHLC_AGGREGATION',
            'support': lo[-1]['price'] if lo else min((b['low'] for b in complete[-20:]), default=None),
            'resistance': hi[-1]['price'] if hi else max((b['high'] for b in complete[-20:]), default=None),
            'ema_alignment': ('BUY' if ema([b['close'] for b in complete], 9) > ema([b['close'] for b in complete], 21) else 'SELL') if len(complete) >= 21 else None}
    return layers


def candle_features(f, ctx):
    bars, price = f['bars'], f['price']
    closes = [b['close'] for b in bars]
    closed = [b for b in bars if b.get('closed', b.get('time', 0)*1000+60000 <= ctx['now'])]
    hi, lo = pivots(closed)
    last, previous, atr = f['last'], bars[-2], f['atr']
    side = f['side']
    sign = 1 if side == 'BUY' else -1
    upper_wick = last['high']-max(last['open'], last['close'])
    lower_wick = min(last['open'], last['close'])-last['low']
    rejection = lower_wick > f['body'] if side == 'BUY' else upper_wick > f['body']
    trend = 'BUY' if closes[-2] > closes[-6] else 'SELL'
    bos = f['breakout']
    equal_high = sum(abs(b['high']-f['high']) <= atr*.1 for b in bars[-21:-1])
    equal_low = sum(abs(b['low']-f['low']) <= atr*.1 for b in bars[-21:-1])
    displacement = f['body'] >= atr*.65
    opposite = [b for b in bars[-10:-1] if (b['close'] < b['open']) == (side == 'BUY')]
    gaps = f['fvg']
    indicators: dict[str, Any] = {str(n): ema(closes, n) if len(closes) >= n else None for n in (9, 21, 50)}
    alignment = 'BUY' if all(v is not None for v in indicators.values()) and indicators['9'] > indicators['21'] > indicators['50'] else 'SELL' if all(v is not None for v in indicators.values()) and indicators['9'] < indicators['21'] < indicators['50'] else None
    crossover = None
    if len(closes) >= 22:
        prior_diff = ema(closes[:-1], 9)-ema(closes[:-1], 21)
        current_diff = indicators['9']-indicators['21']
        crossover = 'BUY' if prior_diff <= 0 < current_diff else 'SELL' if prior_diff >= 0 > current_diff else None
    strength = rsi(closes) if len(closes) >= 15 else None
    divergence = None
    if strength is not None and len(closes) >= 22:
        # Compare RSI at confirmed price pivots of the same kind.
        for points, direction in ((lo, 'BUY'), (hi, 'SELL')):
            if len(points) >= 2 and points[-2]['index'] >= 14:
                a, b = points[-2:]
                ra, rb = rsi([v['close'] for v in closed[:a['index']+1]]), rsi([v['close'] for v in closed[:b['index']+1]])
                if (b['price'] < a['price'] and rb > ra) if direction == 'BUY' else (b['price'] > a['price'] and rb < ra):
                    divergence = direction
    bands = None
    squeeze = expansion = False
    if len(closes) >= 40:
        mid, sd = mean(closes[-20:]), pstdev(closes[-20:])
        before = pstdev(closes[-40:-20])
        bands = {'middle': mid, 'upper': mid+2*sd, 'lower': mid-2*sd, 'width': 4*sd}
        squeeze, expansion = sd < before*.7, sd > before*1.25
    timed = bool(all(b.get('time') for b in bars)) and not f.get('visual_only')
    london = ZoneInfo(ctx['config'].session_timezone)
    local = datetime.fromtimestamp(ctx['now']/1000, london)
    asian = [b for b in bars if timed and (dt := datetime.fromtimestamp(b['time'], london)).date() == local.date() and ctx['config'].asian_start_hour <= dt.hour < ctx['config'].asian_end_hour]
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    start = (midnight+timedelta(hours=ctx['config'].asian_start_hour)).astimezone(timezone.utc).timestamp()
    end = (midnight+timedelta(hours=ctx['config'].asian_end_hour)).astimezone(timezone.utc).timestamp()
    expected = int((end-start)//60)
    session_complete = timed and [b['time'] for b in asian] == list(range(int(start), int(end), 60)) and len(asian) == expected
    ah, al = (max(b['high'] for b in asian), min(b['low'] for b in asian)) if session_complete else (None, None)
    london_open = ctx['config'].london_start_hour <= local.hour < ctx['config'].london_end_hour
    ny_local = datetime.fromtimestamp(ctx['now']/1000, ZoneInfo(ctx['config'].new_york_timezone))
    new_york_open = ctx['config'].new_york_start_hour <= ny_local.hour < ctx['config'].new_york_end_hour
    london_start = (midnight+timedelta(hours=ctx['config'].london_start_hour)).astimezone(timezone.utc).timestamp()
    london_end = (midnight+timedelta(hours=ctx['config'].london_end_hour)).astimezone(timezone.utc).timestamp()
    london_bars = [b for b in closed if timed and london_start <= b['time'] < london_end]
    london_complete = timed and [b['time'] for b in london_bars] == list(range(int(london_start), int(london_end), 60))
    london_range = {'high': max(b['high'] for b in london_bars), 'low': min(b['low'] for b in london_bars)} if london_complete else None
    reference_high, reference_low = (london_range['high'], london_range['low']) if new_york_open and london_range else (ah, al)
    session_side = 'BUY' if reference_high is not None and price > reference_high else 'SELL' if reference_low is not None and price < reference_low else None
    session_sweep = 'BUY' if reference_low is not None and last['low'] < reference_low < price else 'SELL' if reference_high is not None and last['high'] > reference_high > price else None
    session_side = 'BUY' if ah is not None and price > ah else 'SELL' if al is not None and price < al else None
    session_sweep = 'BUY' if al is not None and last['low'] < al < price else 'SELL' if ah is not None and last['high'] > ah > price else None
    day = datetime.fromtimestamp(ctx['now']/1000, timezone.utc).date()
    volume_bars = [b for b in bars if timed and datetime.fromtimestamp(b['time'], timezone.utc).date() == day]
    vwap = prior_vwap = None
    if volume_bars and all(b.get('real_volume', 0) > 0 for b in volume_bars):
        def weighted(items):
            return sum((b['high']+b['low']+b['close'])/3*b['real_volume'] for b in items)/sum(b['real_volume'] for b in items)
        vwap = weighted(volume_bars)
        prior_vwap = weighted(volume_bars[:-1]) if len(volume_bars) > 1 else vwap
    impulse = None
    if hi and lo:
        high, low = hi[-1], lo[-1]
        width = high['price']-low['price']
        if width >= atr*2:
            direction = 'BUY' if high['index'] > low['index'] else 'SELL'
            impulse = {'side': direction, 'low': low['price'], 'high': high['price'],
                'levels': {str(q): high['price']-width*q if direction == 'BUY' else low['price']+width*q for q in (.5, .618, .786)},
                'extension': low['price']+width*1.618 if direction == 'BUY' else high['price']-width*1.618}
    mitigated = []
    for index in range(max(2, len(bars)-30), len(bars)):
        a, c = bars[index-2], bars[index]
        gap_direction = 'BUY' if c['low'] > a['high'] else 'SELL' if c['high'] < a['low'] else None
        if not gap_direction:
            continue
        floor, ceiling = (a['high'], c['low']) if gap_direction == 'BUY' else (c['high'], a['low'])
        later = bars[index+1:]
        full = any(b['low'] <= floor if gap_direction == 'BUY' else b['high'] >= ceiling for b in later)
        partial = any(b['low'] < ceiling if gap_direction == 'BUY' else b['high'] > floor for b in later)
        if partial:
            mitigated.append({'side': gap_direction, 'low': floor, 'high': ceiling, 'status': 'FULLY_MITIGATED' if full else 'PARTIALLY_MITIGATED'})
    prior_high = max(b['high'] for b in bars[-22:-2])
    prior_low = min(b['low'] for b in bars[-22:-2])
    retest = 'BUY' if previous['close'] > prior_high and last['low'] <= prior_high <= price else 'SELL' if previous['close'] < prior_low and last['high'] >= prior_low >= price else None
    previous_day = [b for b in bars if timed and datetime.fromtimestamp(b['time'], timezone.utc).date() < day]
    return {'bos': bos, 'choch': bos if bos and bos != trend else None, 'order_block': opposite[-1] if opposite and displacement else None,
        'fvg': gaps, 'liquidity_pools': {'above': f['high'], 'below': f['low']}, 'premium_discount': 'DISCOUNT' if price < (f['high']+f['low'])/2 else 'PREMIUM',
        'displacement': displacement, 'swing_highs': hi, 'swing_lows': lo, 'rejection': rejection, 'equal_highs': equal_high >= 2, 'equal_lows': equal_low >= 2,
        'sweep': f['sweep'], 'false_breakout': f['sweep'], 'ema': indicators, 'alignment': alignment, 'crossover': crossover,
        'continuation': side == trend, 'pullback': indicators['21'] is not None and abs(price-indicators['21']) <= atr*.5,
        'momentum_strength': f['body_strength'], 'exhaustion': f['body_strength'] < .3 and max(upper_wick, lower_wick) > f['body'],
        'rsi': strength, 'divergence': divergence, 'bands': bands, 'squeeze': squeeze, 'band_expansion': expansion,
        'mean_reversion': bool(bands and (last['low'] < bands['lower'] < price or last['high'] > bands['upper'] > price)),
        'vwap': vwap, 'vwap_slope': vwap-prior_vwap if vwap is not None else None,
        'vwap_rejection': bool(vwap is not None and (last['low'] <= vwap < price or last['high'] >= vwap > price)),
        'vwap_breakout': ('BUY' if previous['close'] <= vwap < price else 'SELL' if previous['close'] >= vwap > price else None) if vwap else None,
        'vwap_pullback': vwap is not None and abs(price-vwap) <= atr*.3,
        'retest': retest, 'volatility_expansion': last['high']-last['low'] > atr*1.2,
        'acceleration': (closes[-1]-closes[-2]-(closes[-2]-closes[-3]))*sign > atr*.1,
        'atr_expansion': mean(b['high']-b['low'] for b in bars[-5:]) > mean(b['high']-b['low'] for b in bars[-20:-5])*1.2,
        'asian_high': ah, 'asian_low': al, 'london_open': london_open, 'session_breakout': session_side, 'session_sweep': session_sweep,
        'session_complete': session_complete, 'session_timezone': str(london), 'new_york_open': new_york_open,
        'new_york_timezone': str(ctx['config'].new_york_timezone), 'london_range': london_range,
        'session_reference_high': reference_high, 'session_reference_low': reference_low,
        'impulse': impulse, 'fvg_mitigated': mitigated,
        'auction': auction_observations(f, ctx),
        'previous_high_low': {'high': max(b['high'] for b in previous_day), 'low': min(b['low'] for b in previous_day)} if previous_day else None}


def auction_observations(f, ctx):
    """Use explicit same-market vendor labels; quote activity is not footprint volume."""
    row = ctx.get('observations', {}).get('heatcharting', {})
    output: dict[str, Any] = {'value_area': None, 'tpo': None, 'footprint': None, 'imbalances': None,
              'acceptance_rejection': None, 'volume_profile': None,
              'status': 'SOURCE_DISTRIBUTIONS_UNAVAILABLE',
              'missing': ['True volume-at-price distribution', 'TPO time-at-price distribution',
                          'Genuine bid/ask footprint executions and imbalances']}
    if f.get('terminal_native'):
        analytics = ctx.get('terminal_analytics', {})
        profile = analytics.get('profile') or {}
        values: dict[str, Any] = {key:profile.get(key) for key in ('vah','val','poc')}
        if (all(isinstance(v,(int,float)) and math.isfinite(v) and v > 0 for v in values.values())
                and values['val'] <= values['poc'] <= values['vah'] and values['val'] < values['vah']
                and -1000 <= ctx['now']-profile.get('updated_at_ms',0) <= 90000):
            output['value_area'] = values | {'source':'News Hunter FX Terminal',
                'quality':'TERMINAL_CANDLE_DISTRIBUTION_ESTIMATE',
                'source_timestamp_ms':profile['updated_at_ms']}
            output['volume_profile'] = profile
            last, prior, price = f['last'], f['bars'][-2], f['price']
            output['acceptance_rejection'] = (
                'BUY' if last['low'] < values['val'] < price and f['side']=='BUY' else
                'SELL' if last['high'] > values['vah'] > price and f['side']=='SELL' else
                'BUY' if prior['close'] > values['vah'] and price > values['vah'] and f['side']=='BUY' else
                'SELL' if prior['close'] < values['val'] and price < values['val'] and f['side']=='SELL' else None)
            output['status'] = 'TERMINAL_VALUE_AREA_REFERENCES_AVAILABLE'
        if analytics.get('access', {}).get('footprint'):
            trades = [t for t in analytics.get('trades', []) if ctx['now']//60000*60000 <= t[0] <= ctx['now']+1000]
            if trades:
                output['footprint'] = {'buy_notional':sum(t[1] for t in trades if t[1]>0),
                    'sell_notional':sum(-t[1] for t in trades if t[1]<0),'executions':len(trades),
                    'classification':'DERIVED_FROM_TERMINAL_SIGNED_EXECUTIONS', 'partial_bar':True}
        return output
    if (row.get('instrument') != 'XAUUSD' or not ctx.get('strategy_image_fresh')
            or not 0 <= ctx['now']-row.get('observed_at_ms', 0) <= ctx['config'].max_age_ms):
        return output
    fields = row.get('fields', {})
    values = {key: fields.get(key, {}).get('value') for key in ('vah', 'val', 'poc')}
    if (all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in values.values())
            and values['val'] <= values['poc'] <= values['vah']
            and values['val'] < values['vah']
            and all(abs(v-f['price']) <= max(f['atr']*30, ctx['config'].max_source_deviation) for v in values.values())):
        output['value_area'] = values | {'source': 'heatcharting',
            'observed_at_ms': row['observed_at_ms'], 'source_timestamp_ms': row.get('source_timestamp_ms'),
            'quality': 'OBSERVED_VENDOR_LABELS_NOT_VERIFIED_VOLUME_DISTRIBUTION',
            'provenance': {k: fields[k].get('provenance') for k in values}}
        last, prior = f['last'], f['bars'][-2]
        output['acceptance_rejection'] = (
            'BUY' if last['low'] < values['val'] < f['price'] and f['side'] == 'BUY' else
            'SELL' if last['high'] > values['vah'] > f['price'] and f['side'] == 'SELL' else
            'BUY' if prior['close'] > values['vah'] and f['price'] > values['vah'] and f['side'] == 'BUY' else
            'SELL' if prior['close'] < values['val'] and f['price'] < values['val'] and f['side'] == 'SELL' else None)
        output['status'] = 'VISIBLE_VALUE_AREA_REFERENCES_AVAILABLE'
    return output


def identified_structures(f, g, now):
    """Bounded current structures. Numerical levels never masquerade as image recognition."""
    if f.get('visual_only'):
        return []
    structures = []
    def add(kind, low, high=None, side=None, **extra):
        if low is None:
            return
        structures.append({'key': kind+':'+str(side or ''), 'kind': kind, 'low': low,
            'high': low if high is None else high, 'direction': side,
            'detected_at_ms': now, 'chart_timestamp_ms': f['frame']['captured_at_ms'],
            'basis': f['basis'], 'chart_object_status': 'NOT_APPLIED_SUPPORTED_VENDOR_INTERFACE_UNAVAILABLE', **extra})
    add('SUPPORT', f['low'])
    add('RESISTANCE', f['high'])
    add('BUY_SIDE_LIQUIDITY', f['high'])
    add('SELL_SIDE_LIQUIDITY', f['low'])
    for key, value in (('ASIAN_HIGH', g['asian_high']), ('ASIAN_LOW', g['asian_low'])):
        add(key, value)
    if g['london_range']:
        add('LONDON_HIGH', g['london_range']['high'])
        add('LONDON_LOW', g['london_range']['low'])
    if g['equal_highs']:
        add('EQUAL_HIGHS', f['high'])
    if g['equal_lows']:
        add('EQUAL_LOWS', f['low'])
    if g['bos']:
        add('BOS', f['high'] if g['bos'] == 'BUY' else f['low'], side=g['bos'])
    if g['choch']:
        add('CHOCH_CANDIDATE', f['high'] if g['choch'] == 'BUY' else f['low'], side=g['choch'])
    if g['order_block']:
        block = g['order_block']
        add('DEMAND_ORDER_BLOCK_CANDIDATE' if f['side'] == 'BUY' else 'SUPPLY_ORDER_BLOCK_CANDIDATE', block['low'], block['high'], f['side'])
    for gap in g['fvg'][-6:]:
        add('FVG_'+str(gap['index']), gap['low'], gap['high'], gap['side'])
    if g['retest']:
        add('BREAKOUT_RETEST', f['high'] if g['retest'] == 'BUY' else f['low'], side=g['retest'])
    if g['impulse']:
        for ratio, value in g['impulse']['levels'].items():
            add('FIBONACCI_'+ratio, value, side=g['impulse']['side'])
    for kind, points in (('RISING_TRENDLINE', g['swing_lows']), ('FALLING_TRENDLINE', g['swing_highs'])):
        if len(points) >= 2:
            a, b = points[-2:]
            if (b['price'] > a['price']) if kind == 'RISING_TRENDLINE' else (b['price'] < a['price']):
                add(kind, min(a['price'], b['price']), max(a['price'], b['price']), anchors=[a, b])
    return structures[:40]


def recognized_patterns(f, g, now):
    image = [] if f.get('terminal_native') else f['frame'].get('candles', [])
    patterns: list[dict[str, Any]] = []
    if f.get('terminal_native') and len(f['bars']) >= 2:
        last, prior = f['bars'][-2:][::-1]
        body = abs(last['open']-last['close'])
        span = last['high']-last['low']
        if span > 0 and body/span < .15:
            patterns.append({'pattern':'DOJI','timestamp_ms':now,'basis':'TERMINAL_OHLC'})
        if (last['close']-last['open'])*(prior['close']-prior['open']) < 0 and min(last['open'],last['close']) <= min(prior['open'],prior['close']) and max(last['open'],last['close']) >= max(prior['open'],prior['close']):
            patterns.append({'pattern':'ENGULFING','direction':'BUY' if last['close']>last['open'] else 'SELL',
                             'timestamp_ms':now,'basis':'TERMINAL_OHLC'})
    if len(image) >= 2:
        last, prior = image[-1], image[-2]
        body = abs(last['open_y']-last['close_y'])
        lower = last['low_y']-max(last['open_y'], last['close_y'])
        upper = min(last['open_y'], last['close_y'])-last['high_y']
        if lower > max(body*2, .002):
            patterns.append({'pattern': 'LOWER_WICK_REJECTION', 'direction': 'BUY'})
        if upper > max(body*2, .002):
            patterns.append({'pattern': 'UPPER_WICK_REJECTION', 'direction': 'SELL'})
        if (last['side'] != prior['side'] and min(last['open_y'], last['close_y']) <= min(prior['open_y'], prior['close_y'])
                and max(last['open_y'], last['close_y']) >= max(prior['open_y'], prior['close_y']) and body > .002):
            patterns.append({'pattern': 'ENGULFING_CANDLE', 'direction': last['side']})
    for pattern in patterns:
        pattern.update(basis='TERMINAL_OHLC' if f.get('terminal_native') else 'ACTUAL_SCREENSHOT_CANDLE_GEOMETRY', chart_timestamp_ms=f['frame']['captured_at_ms'],
            timeframe=f['frame']['timeframe'],
            detected_at_ms=now, price=f['price'] if f['frame'].get('price_axis_verified') else None)
    for key in ('sweep', 'retest', 'bos', 'choch'):
        if g[key]:
            patterns.append({'pattern': key.upper(), 'direction': g[key], 'basis': f['basis'],
                'price': f['price'] if not f.get('visual_only') else None,
                'detected_at_ms': now, 'chart_timestamp_ms': f['frame']['captured_at_ms']})
    return patterns


def specialist_values(name, g, f, ctx, agents):
    """Each tuple is an availability-aware finding for the corresponding name."""
    impulse = g['impulse']
    fib = [abs(f['price']-impulse['levels'][str(q)]) <= f['atr']*.25 if impulse else None for q in (.5, .618, .786)]
    values = {
        'smc': [g['bos'], g['choch'], g['order_block'], g['fvg'], g['liquidity_pools'], g['premium_discount'], g['displacement'], g['swing_highs'] or g['swing_lows'], g['choch'], g['rejection']],
        'liquidity_sweep': [g['liquidity_pools']['above'], g['liquidity_pools']['below'], g['equal_highs'], g['equal_lows'], g['sweep'], g['sweep'] and g['rejection'], g['false_breakout'], g['rejection'], g['sweep'] and g['rejection'], g['previous_high_low']],
        'ema_momentum': [g['ema']['9'], g['ema']['21'], g['ema']['50'], g['alignment'], g['crossover'], g['continuation'], g['pullback'], g['momentum_strength'], g['exhaustion']],
        'vwap_ema': [g['vwap'], ('ABOVE' if f['price'] > g['vwap'] else 'BELOW') if g['vwap'] is not None else None, g['vwap_slope'], g['vwap_rejection'] if g['vwap'] is not None else None, g['vwap_breakout'], g['alignment'], g['vwap_pullback'] if g['vwap'] is not None else None, g['continuation']],
        'rsi_bollinger': [g['rsi'], g['rsi'] > 65 if g['rsi'] is not None else None, g['rsi'] < 35 if g['rsi'] is not None else None, g['divergence'], g['bands'], g['band_expansion'], g['squeeze'], g['mean_reversion'], g['exhaustion']],
        'breakout_momentum': [g['bos'] == 'BUY', g['bos'] == 'SELL', g['bos'], g['momentum_strength'], g['retest'], g['false_breakout'], g['volatility_expansion'], g['continuation'], g['acceleration'], g['atr_expansion']],
        'asian_london': [g['asian_high'], g['asian_low'], g['london_open'], g['session_breakout'], g['session_sweep'], g['session_sweep'] and g['rejection'], g['continuation'] if g['session_complete'] else None, g['london_range'], {'timezone': g['new_york_timezone'], 'opening_window': g['new_york_open']}],
        'fibonacci_fvg': [g['auction'].get('value_area'), g['auction'].get('value_area'), g['auction'].get('tpo'), g['auction'].get('footprint'), impulse['levels'] if impulse else None, *fib, g['auction'].get('imbalances'), g['auction'].get('acceptance_rejection')],
    }
    if name == 'ai_adaptive':
        active = [v for v in agents.values() if v.get('approved')]
        directions = {v['bias'] for v in active}
        calibrated = ctx.get('calibration', {})
        mtf_summary = {key: {k: v for k, v in layer.items() if k != 'bars'}
                       for key, layer in ctx.get('mtf', {}).items()}
        values[name] = [bool(f['frame']), mtf_summary, f['regime'], calibrated.get('bullish_probability'), calibrated.get('bearish_probability'),
            {'agreeing': [v['key'] for v in active], 'independent_sources': 1 if active else 0}, sorted(directions) if len(directions) > 1 else [],
            calibrated.get('confidence'), max(active, key=lambda v: v['details']['confidence'])['details'].get('entry_zone') if active else None,
            max(active, key=lambda v: v['details']['confidence'])['details'].get('stop') if active else None,
            max(active, key=lambda v: v['details']['confidence'])['details'].get('tp2') if active else None,
            [v['key'] for v in active], {'expiry_ms': ctx['config'].expiry_ms,
                **({'terminal_data_fresh':ctx.get('terminal_data_fresh',False)} if f.get('terminal_native') else {'image_fresh': ctx.get('strategy_image_fresh', False)})},
            max(active, key=lambda v: v['details']['confidence'])['bias'] if active else 'NEUTRAL']
    assert len(values[name]) == len(SPECIALISTS[name].split('|'))
    return values[name]


def finite_bars(bars):
    return all(all(isinstance(b.get(k), (int, float)) and math.isfinite(b[k]) for k in ('open', 'high', 'low', 'close')) and b['low'] <= min(b['open'], b['close']) <= max(b['open'], b['close']) <= b['high'] for b in bars)
