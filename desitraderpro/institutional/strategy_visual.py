"""Nine independent strategy observers over current chart-image evidence.

An evidence score is an uncalibrated score, never a win probability. Each agent
can publish without consensus. No code here calls execution. Indicators are
computed from validated MT5 bars when available, or calibrated screenshot OHLC;
unidentified drawn lines are never assigned an indicator name.
"""
import copy
import math
import time
from datetime import datetime, timezone
from statistics import mean, pstdev
from typing import Any

from .strategy_calibration import confidence
from .strategy_features import (
    SPECIALISTS,
    candle_features,
    identified_structures,
    recognized_patterns,
    specialist_values,
    timeframe_layers,
)
from .strategy_levels import references
from .visual_agents import VisualAgent, result

STRATEGIES = (
    ('smc', 'SMC Visual Intelligence'), ('liquidity_sweep', 'Liquidity Sweep Intelligence'),
    ('ema_momentum', 'EMA Momentum Intelligence'), ('vwap_ema', 'VWAP + EMA Visual Intelligence'),
    ('rsi_bollinger', 'RSI + Bollinger Band Intelligence'), ('breakout_momentum', 'Breakout + Momentum Intelligence'),
    ('asian_london', 'Session Intelligence'), ('fibonacci_fvg', 'Auction Intelligence'),
    ('ai_adaptive', 'Adaptive AI Visual Scalping Intelligence'),
)


def ema(values, period):
    value = values[0]
    alpha = 2/(period+1)
    for price in values[1:]:
        value = alpha*price+(1-alpha)*value
    return value


def rsi(values, period=14):
    differences = [b-a for a, b in zip(values, values[1:])]
    gain = mean(max(0, value) for value in differences[:period])
    loss = mean(max(0, -value) for value in differences[:period])
    for value in differences[period:]:
        gain = (gain*(period-1)+max(0, value))/period
        loss = (loss*(period-1)+max(0, -value))/period
    return 100 if loss == 0 and gain else 50 if loss == gain == 0 else 100-100/(1+gain/loss)


def market(ctx):
    terminal = ctx.get('terminal_bars')
    row = ctx.get('observations', {}).get('heatcharting', {})
    frame = ctx.get('terminal_chart') if terminal else ctx.get('chart_image')
    if terminal and (ctx.get('instrument') not in ('XAUUSD', 'BTCUSD') or not ctx.get('terminal_data_fresh') or not frame):
        return None, 'FRESH_BOUND_TERMINAL_M1_DATA_REQUIRED'
    if not terminal and (ctx.get('instrument') != 'XAUUSD' or not ctx.get('strategy_image_fresh') or not frame):
        return None, 'FRESH_VISIBLE_XAUUSD_CHART_IMAGE_REQUIRED'
    candles = frame['candles']
    contract = ctx.get('master_contract', False)
    broker = None if terminal else ctx.get('broker_bars')
    quote = broker.get('quote') if broker else None
    visual_only = contract and not quote and not terminal
    partial_image = 'PARTIAL_CANDLE_SEQUENCE' in frame.get('quality_flags', [])
    if partial_image and not broker:
        return None, 'COMPLETE_CANDLE_SEQUENCE_OR_VERIFIED_BROKER_BARS_REQUIRED'
    if frame.get('timeframe') != 'M1' and not quote:
        return None, 'VERIFIED_M1_DATA_REQUIRED_FOR_HIGHER_TIMEFRAME_VISUAL_CONTEXT'
    if len(candles) < 6 and not (contract and broker and quote):
        return None, 'CANDLE_MORPHOLOGY_UNAVAILABLE'
    if visual_only:
        # Dimensionless geometry is never published as an instrument price.
        bars = [{'open': 1-v['open_y'], 'close': 1-v['close_y'], 'high': 1-v['high_y'],
                 'low': 1-v['low_y']} for v in candles]
    else:
        bars = terminal['bars'] if terminal else broker['bars'] if broker else candles if frame.get('price_axis_verified') else []
    if not bars or any(any(not isinstance(bar.get(k), (int, float)) or not math.isfinite(bar[k])
                           for k in ('open', 'high', 'low', 'close')) for bar in bars):
        return None, 'CALIBRATED_CHART_PRICE_AXIS_OR_FRESH_MT5_BARS_REQUIRED'
    price = ctx.get('terminal_price') if terminal else (quote['bid']+quote['ask'])/2 if contract and quote else bars[-1]['close'] if visual_only else row.get('observed_price')
    if price is None or abs(bars[-1]['close']-price) > ctx['config'].max_source_deviation:
        return None, 'CHART_AND_CANDLE_PRICE_DEVIATION'
    if not terminal and ctx['broker_validation']['status'] == 'DEVIATION':
        return None, 'BROKER_PRICE_DEVIATION'
    last = bars[-1]
    numeric_side = 'BUY' if last['close'] > last['open'] else 'SELL' if last['close'] < last['open'] else None
    if numeric_side and candles and not partial_image and frame.get('timeframe') == 'M1' and not ctx.get('closed_evaluation') and candles[-1]['side'] != numeric_side:
        return None, 'CHART_CANDLE_AND_NUMERICAL_DIRECTION_CONFLICT'
    if len(bars) < 6:
        return None, 'AT_LEAST_SIX_CANDLES_REQUIRED'
    prior = bars[-21:-1]
    low, high = min(bar['low'] for bar in prior), max(bar['high'] for bar in prior)
    atr = mean(bar['high']-bar['low'] for bar in bars[-14:])
    if atr <= 0 or high <= low:
        return None, 'ZERO_CANDLE_RANGE'
    body = abs(last['close']-last['open'])
    sign = 1 if numeric_side == 'BUY' else -1
    fvg = []
    for index in range(max(2, len(bars)-8), len(bars)):
        a, c = bars[index-2], bars[index]
        if c['low'] > a['high']:
            side, floor, ceiling = 'BUY', a['high'], c['low']
        elif c['high'] < a['low']:
            side, floor, ceiling = 'SELL', c['high'], a['low']
        else:
            continue
        later = bars[index+1:]
        if contract and any(bar['low'] <= floor if side == 'BUY' else bar['high'] >= ceiling for bar in later):
            continue
        if any(bar['close'] < floor if side == 'BUY' else bar['close'] > ceiling for bar in later):
            continue
        if index < len(bars)-8:
            continue
        fvg.append({'side': side, 'low': floor, 'high': ceiling, 'index': index})
    sweep = 'BUY' if last['low'] < low and price > low else 'SELL' if last['high'] > high and price < high else None
    breakout = 'BUY' if price > high else 'SELL' if price < low else None
    return {'row': row, 'frame': frame, 'bars': bars, 'last': last, 'price': price, 'low': low, 'high': high,
            'atr': atr, 'body_strength': body/max(last['high']-last['low'], .000001), 'side': numeric_side,
            'body': body, 'sign': sign, 'sweep': sweep, 'breakout': breakout, 'fvg': fvg,
            'basis': 'OFFICIAL_TERMINAL_M1_CANDLE_STATE' if terminal else 'VISUAL_ONLY_RELATIVE_CANDLE_GEOMETRY' if visual_only else 'VALIDATED_MT5_M1_BARS_AND_CURRENT_CHART_IMAGE' if broker else 'OCR_CALIBRATED_SCREENSHOT_CANDLES',
            'quote': quote, 'visual_only': visual_only,
            'terminal_native': bool(terminal),
            'regime': 'TREND' if abs(price-bars[-6]['close']) > atr else 'RANGE',
            'evidence_key': frame['content_hash']}, None


def proposal(ctx, facts, side, score, evidence, condition, zone=None, stop=None, **details):
    if side not in ('BUY', 'SELL') or not evidence:
        return result(available=True, reasons=['NO_APPLICABLE_SETUP'], details={'market_condition': facts['regime']})
    score = min(95., max(0., float(score)))
    mtf = ctx.get('mtf', {})
    agreement = [key for key, layer in mtf.items() if layer.get('status') == 'READY' and layer.get('bias') == side]
    conflicts = [key for key, layer in mtf.items() if layer.get('status') == 'READY' and layer.get('bias') in ('BUY', 'SELL') and layer['bias'] != side]
    if ctx.get('master_contract'):
        score = max(0., score-5*sum(frame in ('M15', 'M30', 'H1') for frame in conflicts))
        if facts.get('quote'):
            spread = facts['quote']['ask']-facts['quote']['bid']
            if spread > ctx['config'].max_spread:
                return result(available=True, reasons=['BROKER_SPREAD_EXCEEDS_ANALYSIS_LIMIT'])
            score = max(0., score-min(15, spread/facts['atr']*5))
    if score < ctx['config'].early_confidence:
        return result(available=True, reasons=['BELOW_EARLY_EVIDENCE_THRESHOLD'], details={'confidence': score})
    stage = 'CONFIRMED' if score >= ctx['config'].confirmed_confidence and details.pop('confirmation', False) else 'DEVELOPING'
    if ctx.get('master_contract') and not ctx.get('terminal_aggressive') and (facts.get('visual_only') or not facts['last'].get('closed', facts['last'].get('time', 0)*1000+60000 <= ctx['now'])):
        stage = 'DEVELOPING'
    sign = 1 if side == 'BUY' else -1
    zone = zone or [facts['price']-facts['atr']*.1, facts['price']+facts['atr']*.1]
    entry = mean(zone)
    stop = stop if stop is not None else (min(facts['low'], facts['last']['low'])-ctx['config'].stop_buffer if side == 'BUY' else
                                        max(facts['high'], facts['last']['high'])+ctx['config'].stop_buffer)
    risk = (entry-stop)*sign
    if risk <= 0 or min(zone) <= 0 or entry+sign*risk*2 <= 0:
        return result(available=True, reasons=['STRUCTURAL_RISK_LEVELS_INVALID'])
    reasons = list(evidence) + [f"Numerical basis: {facts['basis']}",
        'Actual Terminal candle bodies and wicks analyzed' if facts.get('terminal_native') else 'Fresh chart candle bodies and wicks inspected' if facts['frame']['candles'] else
        'Actual chart captured; candle morphology unavailable on this layout; price structure uses verified MT5 bars']
    trade_levels = references(ctx, facts, side, zone, stop, details.pop('entry_method', 'STRUCTURAL_ENTRY_ZONE')) if ctx.get('master_contract') else {}
    model = ctx.get('calibration_models', {}).get(ctx.get('strategy_key'))
    calibrated_score = confidence(model, score) if model else None
    return result(available=True, approved=True, bias=side, reasons=reasons,
                  evidence_keys=[facts['evidence_key']],
                  details={'stage': stage, 'confidence': score, 'entry_zone': zone, 'entry': entry, 'stop': stop,
                           'tp1': entry+sign*risk, 'tp2': entry+sign*risk*2, 'tp3': entry+sign*risk*3, 'risk_reward': [1., 2., 3.],
                           'market_condition': condition, 'regime': facts['regime'], 'basis': facts['basis'],
                           'chart_timestamp_ms': facts['frame']['captured_at_ms'],
                           'mtf_agreement': agreement, 'mtf_conflicts': conflicts,
                           'setup_quality': 'HIGH' if score >= 75 else 'MEDIUM' if score >= 55 else 'LOW',
                           'data_quality': 'OBSERVED_TERMINAL_STATE' if facts.get('terminal_native') else 'VISUAL_ONLY' if facts.get('visual_only') else 'VERIFIED_NUMERICAL_WITH_VISUAL_CONTEXT',
                           'verification_status': 'TERMINAL_SOURCE_BOUND' if facts.get('terminal_native') else 'UNVERIFIED' if facts.get('visual_only') else 'VERIFIED_MT5_PRICES' if facts.get('quote') else 'UNVERIFIED',
                           'confidence_status': 'OOS_CALIBRATED_DIRECTIONAL_SCORE' if model else 'UNCALIBRATED_EVIDENCE_SCORE',
                           'calibrated_confidence': calibrated_score, 'evidence_strength': score,
                           **details, **trade_levels})


class StrategyVisualAgent(VisualAgent):
    def __init__(self, name, label):
        super().__init__()
        self.name, self.key, self.label = name, 'strategy_'+name, label
        self.specialists: list[dict[str, Any]] = [{'key': self.key+':'+str(index+1), 'label': label, 'parent_agent': self.key,
            'processed': 0, 'errors': 0, 'status': 'WAITING', 'available': False}
            for index, label in enumerate(SPECIALISTS[name].split('|'))]

    def evaluate(self, ctx, **kwargs):
        facts, reason = ctx.get('_facts') or market(ctx)
        if facts is None:
            for child in self.specialists:
                child.update(status='WAITING', available=False, finding=None, reasons=[reason], observation_timestamp_ms=ctx['now'])
            return result(reasons=[reason], details={'specialists': copy.deepcopy(self.specialists)})
        features = ctx.get('_features') or candle_features(facts, ctx)
        values = specialist_values(self.name, features, facts, ctx, kwargs.get('agents', {}))
        for index, (child, finding) in enumerate(zip(self.specialists, values)):
            started = time.perf_counter()
            child['processed'] += 1
            available = not (self.name == 'vwap_ema' and features['vwap'] is None or self.name == 'ai_adaptive' and ('Probability' in child['label'] or 'Confidence' in child['label']) and finding is None)
            if self.name == 'ema_momentum':
                available = len(facts['bars']) >= (9, 21, 50, 50, 22, 6, 21, 6, 6)[index]
            elif self.name == 'rsi_bollinger':
                available = len(facts['bars']) >= (15, 15, 15, 22, 20, 40, 40, 20, 6)[index]
            elif self.name == 'asian_london' and index in (0, 1, 3, 4, 5, 6):
                available = features['session_complete']
            elif self.name == 'asian_london' and index == 7:
                available = features['london_range'] is not None
            elif self.name == 'fibonacci_fvg':
                available = finding is not None
            elif self.name == 'liquidity_sweep' and index == 9:
                available = features['previous_high_low'] is not None
            elif self.name == 'ai_adaptive' and index in (8, 9, 10):
                available = finding is not None
            child.update(available=available, status='RUNNING' if available else 'WAITING', finding=finding,
                supporting=bool(finding), reasons=[] if available else ['REQUIRED_VOLUME_OR_CALIBRATION_UNAVAILABLE'],
                observation_timestamp_ms=ctx['now'], chart_capture_timestamp_ms=facts['frame']['captured_at_ms'],
                duration_ms=(time.perf_counter()-started)*1000,
                data_quality='OBSERVED_TERMINAL_STATE' if facts.get('terminal_native') else 'VISUAL_ONLY' if facts.get('visual_only') else 'VERIFIED_NUMERICAL_WITH_VISUAL_CONTEXT',
                verification_status='TERMINAL_SOURCE_BOUND' if facts.get('terminal_native') else 'UNVERIFIED' if facts.get('visual_only') else 'VERIFIED_MT5_OHLC' if facts.get('quote') else 'UNVERIFIED')
            if available:
                child['last_success_ms'] = ctx['now']
        ctx = ctx | {'features': features, 'strategy_key': self.key}
        if self.name == 'ai_adaptive':
            evaluated = self.adaptive(ctx, facts, kwargs.get('agents', {}))
        else:
            evaluated = getattr(self, self.name)(ctx, facts)
            closed_facts = ctx.get('_closed_facts')
            if ctx.get('master_contract') and evaluated['approved'] and closed_facts and not facts.get('visual_only'):
                confirmed = getattr(self, self.name)(ctx | {'features': ctx['_closed_features']}, closed_facts)
                if confirmed['approved'] and confirmed['bias'] == evaluated['bias'] and confirmed['details']['stage'] == 'CONFIRMED':
                    evaluated['details'].update(stage='CONFIRMED', confirmation_basis='CLOSED_M1_STRATEGY_CORROBORATION',
                        confirmation_candle_timestamp_ms=(closed_facts['last']['time']+60)*1000)
        evaluated['details']['specialists'] = copy.deepcopy(self.specialists)
        evaluated['details']['mtf_analysis'] = {key: {k: v for k, v in layer.items() if k in ('bias', 'status', 'bar_count', 'age_ms')}
                                              for key, layer in ctx.get('mtf', {}).items()}
        evaluated['details']['analysis_state'] = ('CONFIRMED' if evaluated['approved'] and evaluated['details'].get('stage') == 'CONFIRMED'
            else 'WAITING_FOR_CONFIRMATION' if evaluated['approved'] else 'SCANNING')
        evaluated['details']['contributing_specialists'] = [child['label'] for child in self.specialists if child.get('supporting')]
        return evaluated

    def smc(self, ctx, f):
        side = f['sweep'] or f['breakout']
        evidence = []
        if f['sweep']:
            evidence.append('Sell-side liquidity sweep and recovery' if side == 'BUY' else 'Buy-side liquidity sweep and rejection')
        if f['breakout']:
            evidence.append('BOS above prior range high' if side == 'BUY' else 'BOS below prior range low')
        if not side:
            near = next((gap for gap in reversed(f['fvg']) if gap['low'] <= f['price'] <= gap['high']), None)
            if near:
                side = near['side']
                evidence.append('Price retraced into an uninvalidated FVG')
        if not side:
            return result(available=True, reasons=['NO_SMC_STRUCTURE_SETUP'])
        gaps = [gap for gap in f['fvg'] if gap['side'] == side]
        if gaps:
            evidence.append('Three-candle fair value gap in setup direction')
        displacement = f['body'] >= f['atr']*.65 and f['side'] == side
        if displacement:
            evidence.append('Directional candle displacement')
        blocks = [bar for bar in f['bars'][-10:-1] if (bar['close'] < bar['open']) == (side == 'BUY')]
        block = blocks[-1] if blocks and displacement else None
        if block:
            evidence.append('Opposing candle before displacement is an order-block candidate')
        previous_trend = 'BUY' if f['bars'][-2]['close'] > f['bars'][-6]['close'] else 'SELL'
        if f['breakout'] and previous_trend != side:
            evidence.append('CHoCH candidate against the previous local trend')
        return proposal(ctx, f, side, 52+12*bool(gaps)+14*displacement+6*bool(f['sweep']), evidence,
                        'SMC reversal' if f['sweep'] else 'SMC continuation', confirmation=displacement,
                        fvg=gaps, order_block=block, premium_discount='DISCOUNT' if f['price'] < (f['high']+f['low'])/2 else 'PREMIUM')

    def liquidity_sweep(self, ctx, f):
        if not f['sweep']:
            return result(available=True, reasons=['NO_SWEEP_AND_RANGE_RECOVERY'])
        side = f['sweep']
        wick = min(f['last']['open'], f['price'])-f['last']['low'] if side == 'BUY' else f['last']['high']-max(f['last']['open'], f['price'])
        rejected = wick > f['body']*.7
        equals = sum(abs(bar['low' if side == 'BUY' else 'high']-f['low' if side == 'BUY' else 'high']) < f['atr']*.1 for bar in f['bars'][-21:-1])
        return proposal(ctx, f, side, 60+14*rejected+6*(equals >= 2),
                        ['Prior low swept and recovered' if side == 'BUY' else 'Prior high swept and rejected',
                         'False breakout recovered inside the range'] + (['Extended rejection wick'] if rejected else []),
                        'Liquidity reversal', confirmation=rejected and f['side'] == side,
                        equal_high_low_count=equals)

    def ema_momentum(self, ctx, f):
        closes = [bar['close'] for bar in f['bars']]
        if len(closes) < 50:
            return result(reasons=['EMA_9_21_50_REQUIRES_FIFTY_OBSERVED_CANDLES'])
        e9, e21, e50 = [ema(closes, period) for period in (9, 21, 50)]
        side = 'BUY' if e9 > e21 > e50 else 'SELL' if e9 < e21 < e50 else None
        aligned = side and f['side'] == side
        pullback = abs(f['price']-e21) <= f['atr']*.5
        features = ctx.get('features', {})
        extra = (['EMA 9/21 crossover in setup direction'] if features.get('crossover') == side else [])
        if features.get('exhaustion'):
            extra.append('Momentum exhaustion weakens continuation evidence')
        return proposal(ctx, f, side, 60+12*bool(aligned)+8*pullback,
                        ['Numerically computed EMA 9/21/50 alignment'] + (['Pullback toward EMA 21'] if pullback else ['Trend continuation'])+extra,
                        'EMA momentum', confirmation=bool(aligned) and f['body_strength'] >= .5,
                        ema9=e9, ema21=e21, ema50=e50, indicator_identity='COMPUTED_FROM_CANDLES_NOT_UNIDENTIFIED_LINES')

    def vwap_ema(self, ctx, f):
        if len(f['bars']) < 21 or not all(bar.get('time') for bar in f['bars']):
            return result(reasons=['TIMESTAMPED_BROKER_VOLUME_REQUIRED_FOR_VWAP'])
        now_day = datetime.fromtimestamp(ctx['now']/1000, timezone.utc).date()
        bars = [bar for bar in f['bars'] if datetime.fromtimestamp(bar['time'], timezone.utc).date() == now_day]
        if not bars or not all(bar.get('real_volume', 0) > 0 for bar in bars):
            return result(reasons=['REAL_VOLUME_VWAP_UNAVAILABLE_ON_THIS_BROKER'])
        def weighted(items):
            return sum((bar['high']+bar['low']+bar['close'])/3*bar['real_volume'] for bar in items)/sum(bar['real_volume'] for bar in items)
        value = weighted(bars)
        prior = weighted(bars[:-1]) if len(bars) > 1 else value
        e9, e21 = ema([bar['close'] for bar in f['bars']], 9), ema([bar['close'] for bar in f['bars']], 21)
        side = 'BUY' if f['price'] > value and e9 > e21 else 'SELL' if f['price'] < value and e9 < e21 else None
        slope_agrees = bool(side and (value-prior)*(1 if side == 'BUY' else -1) > 0)
        return proposal(ctx, f, side, 60+15*slope_agrees, ['Price and computed EMA alignment relative to '+('Terminal-volume' if f.get('terminal_native') else 'real-volume')+' VWAP'],
                        'VWAP continuation', confirmation=slope_agrees and f['side'] == side,
                        vwap=value, slope=value-prior, volume_coverage='AVAILABLE_UTC_DAY_TERMINAL_BARS' if f.get('terminal_native') else 'AVAILABLE_UTC_DAY_BROKER_BARS')

    def rsi_bollinger(self, ctx, f):
        closes = [bar['close'] for bar in f['bars']]
        if len(closes) < 21:
            return result(reasons=['RSI_AND_BOLLINGER_REQUIRE_TWENTY_ONE_CANDLES'])
        middle, deviation = mean(closes[-20:]), pstdev(closes[-20:])
        upper, lower = middle+2*deviation, middle-2*deviation
        strength = rsi(closes)
        side = 'BUY' if strength < 35 and f['last']['low'] <= lower else 'SELL' if strength > 65 and f['last']['high'] >= upper else None
        rejection = bool(side and f['side'] == side and lower < f['price'] < upper)
        divergence = ctx.get('features', {}).get('divergence') == side if side else False
        return proposal(ctx, f, side, 55+18*rejection+8*divergence, ['RSI extreme and Bollinger band touch']+
                        (['Band rejection toward the mean'] if rejection else [])+(['RSI divergence'] if divergence else []),
                        'Mean reversion', confirmation=rejection, rsi=strength, upper=upper, lower=lower,
                        middle=middle, band_width=upper-lower)

    def breakout_momentum(self, ctx, f):
        retest = ctx.get('features', {}).get('retest')
        side = f['breakout'] or retest
        early = False
        if not side and f['side']:
            side = f['side']
            edge = f['high'] if side == 'BUY' else f['low']
            early = abs(f['price']-edge) <= f['atr']*.25 and f['body_strength'] >= .55
            if not early:
                side = None
        strong = f['body'] >= f['atr']*.65 and f['side'] == side
        expansion = f['last']['high']-f['last']['low'] > f['atr']*1.2
        return proposal(ctx, f, side, (48 if early else 60)+14*strong+8*expansion,
                        ['Retest recovered the broken structural level' if retest else 'Developing test of the range boundary' if early else 'Price crossed the prior range boundary']+
                        (['Strong directional momentum candle'] if strong else [])+(['Volatility expansion'] if expansion else []),
                        'Breakout retest' if retest else 'Developing breakout' if early else 'Momentum breakout', confirmation=bool(f['breakout'] or retest) and strong,
                        entry_method='BREAKOUT_RETEST' if retest else 'MARKET_ENTRY_CANDIDATE',
                        range_low=f['low'], range_high=f['high'])

    def asian_london(self, ctx, f):
        if not all(bar.get('time') for bar in f['bars']):
            return result(reasons=['VERIFIED_UTC_BAR_TIMES_REQUIRED_FOR_SESSIONS'])
        g = ctx['features']
        if not (g['london_open'] or g['new_york_open']):
            return result(available=True, reasons=['OUTSIDE_LONDON_AND_NEW_YORK_OPEN_WINDOWS'])
        if not g['session_complete']:
            return result(reasons=['COMPLETE_ASIAN_M1_SESSION_HISTORY_REQUIRED'])
        high, low = g['session_reference_high'], g['session_reference_low']
        session = 'New York' if g['new_york_open'] else 'London'
        reference = 'London' if g['new_york_open'] and g['london_range'] else 'Asian'
        side = 'BUY' if f['price'] > high or (f['last']['low'] < low < f['price']) else 'SELL' if f['price'] < low or (f['last']['high'] > high > f['price']) else None
        return proposal(ctx, f, side, 60+15*(side == f['side']), [session+' open test of the complete verified '+reference+' session range'],
                        session+' session liquidity', confirmation=side == f['side'] and f['body_strength'] >= .5,
                        asian_high=g['asian_high'], asian_low=g['asian_low'], london_range=g['london_range'],
                        session_timezone=g['session_timezone'], new_york_timezone=g['new_york_timezone'], session=session)

    def fibonacci_fvg(self, ctx, f):
        auction = ctx['features']['auction']
        value_area = auction['value_area']
        side = auction['acceptance_rejection']
        if side and value_area:
            recovered = value_area['val'] < f['price'] < value_area['vah']
            return proposal(ctx, f, side, 62+14*(f['side'] == side)+6*(f['body_strength'] >= .5),
                [('Actual Terminal VAH/VAL/POC estimate' if f.get('terminal_native') else 'Vendor-displayed VAH/VAL/POC with scoped visible provenance'),
                 'Value-area rejection recovered inside value' if recovered else 'Two observed closes accepted beyond value'],
                'Auction rejection' if recovered else 'Auction acceptance',
                confirmation=f['side'] == side and f['body_strength'] >= .5,
                auction=auction, source_quality='TERMINAL_CANDLE_DISTRIBUTION_ESTIMATE' if f.get('terminal_native') else 'VISIBLE_REFERENCES_NOT_VERIFIED_EXECUTION_VOLUME')
        bars = f['bars'][-30:]
        lo_index = min(range(len(bars)), key=lambda i: bars[i]['low'])
        hi_index = max(range(len(bars)), key=lambda i: bars[i]['high'])
        side = 'BUY' if lo_index < hi_index else 'SELL'
        low, high = bars[lo_index]['low'], bars[hi_index]['high']
        width = high-low
        if width < f['atr']*2:
            return result(available=True, reasons=['NO_CLEAR_FIBONACCI_IMPULSE'])
        levels = {str(ratio): high-width*ratio if side == 'BUY' else low+width*ratio for ratio in (.5, .618, .786)}
        if ctx.get('master_contract'):
            impulse = ctx.get('features', {}).get('impulse')
            if not impulse:
                return result(available=True, reasons=['CONFIRMED_SWING_POINTS_REQUIRED_FOR_FIBONACCI'])
            low, high, side, levels = impulse['low'], impulse['high'], impulse['side'], impulse['levels']
        near = min(levels.values(), key=lambda value: abs(value-f['price']))
        gap = next((gap for gap in reversed(f['fvg']) if gap['side'] == side and gap['low'] <= f['price'] <= gap['high']), None)
        if abs(f['price']-near) > f['atr']*.25:
            return result(available=True, reasons=['NO_AUCTION_OR_FIBONACCI_RETRACEMENT_CONFIRMATION'], details={'fibonacci': levels, 'auction': auction})
        rejected = f['side'] == side and ctx['features']['rejection']
        return proposal(ctx, f, side, 52+16*rejected+8*bool(gap), ['Confirmed swing retracement at a computed Fibonacci level']+
                        (['Rejection candle supports retracement entry'] if rejected else [])+
                        (['Uninvalidated FVG overlaps current price'] if gap else []),
                        'Auction Fibonacci retracement', zone=[gap['low'], gap['high']] if gap else None, confirmation=rejected,
                        fibonacci=levels, impulse_low=low, impulse_high=high, auction=auction)

    def adaptive(self, ctx, f, agents):
        active = [row for row in agents.values() if row.get('approved')]
        buy = sum(row['details']['confidence'] for row in active if row['bias'] == 'BUY')
        sell = sum(row['details']['confidence'] for row in active if row['bias'] == 'SELL')
        side = 'BUY' if buy > sell else 'SELL' if sell > buy else None
        chosen = [row for row in active if row['bias'] == side]
        if not chosen:
            return result(available=True, reasons=['NO_DIRECTIONAL_STRATEGY_EVIDENCE'], details={'buy_strength': 0, 'sell_strength': 0})
        strongest = max(chosen, key=lambda row: row['details']['confidence'])
        conflicts = [row['key'] for row in active if row['bias'] != side]
        score = max(0, strongest['details']['confidence']-len(conflicts)*8)
        details = copy.deepcopy(strongest['details'])
        confirmed = any(row['details']['stage'] == 'CONFIRMED' for row in chosen) and not conflicts
        details.update(stage='CONFIRMED' if confirmed and score >= ctx['config'].confirmed_confidence else 'DEVELOPING',
                       confidence=score, selected_strategies=[row['key'] for row in chosen], conflicting_strategies=conflicts,
                       buy_strength=round(buy/max(1, buy+sell)*100, 1), sell_strength=round(sell/max(1, buy+sell)*100, 1),
                       independent_confirmations=len({e for row in chosen for e in row.get('evidence_keys', [])}))
        details.update(primary_strategy=strongest['key'],
            synthesized_agents=[row['key'] for row in agents.values()],
            reversal_probability=None, breakout_probability=None,
            probability_status='OUT_OF_SAMPLE_CALIBRATION_UNAVAILABLE')
        model = ctx.get('calibration_models', {}).get(self.key)
        details.update(calibrated_confidence=confidence(model, score) if model else None,
                       confidence_status='OOS_CALIBRATED_DIRECTIONAL_SCORE' if model else 'UNCALIBRATED_EVIDENCE_SCORE')
        return result(available=True, approved=score >= ctx['config'].early_confidence, bias=side,
                      reasons=['Strongest applicable strategy: '+strongest['label'], 'Agreement is correlated when agents use the same chart'],
                      details=details, evidence_keys=[f['evidence_key']])


class NineStrategyEngine:
    def __init__(self, enabled=True):
        self.agents = [StrategyVisualAgent(name, label) for name, label in STRATEGIES] if enabled else []
        self.latest = []
        self.decision = {}
        self.structures: list[dict] = []
        self.patterns: list[dict] = []
        self.structure_events: list[dict] = []

    def analyze(self, ctx):
        terminal = ctx.get('terminal_bars')
        broker = terminal or ctx.get('broker_bars')
        layers = timeframe_layers(broker['bars'], ctx['now'], ctx['config'].max_age_ms) if broker else {}
        if terminal:
            layers = {key: layer | {'instrument': ctx['instrument'], 'verification_status': 'TERMINAL_M1_OHLC_AGGREGATION'} for key, layer in layers.items()}
        ctx = ctx | {'mtf': layers}
        facts = market(ctx)
        if facts[0]:
            ctx = ctx | {'_facts': facts, '_features': candle_features(facts[0], ctx)}
        previous = {v['key']: v for v in self.structures}
        self.structures = identified_structures(facts[0], ctx['_features'], ctx['now']) if facts[0] else []
        self.patterns = recognized_patterns(facts[0], ctx['_features'], ctx['now']) if facts[0] else []
        current = {v['key']: v for v in self.structures}
        for key in previous.keys() | current.keys():
            before, after = previous.get(key), current.get(key)
            if before and after:
                after['first_detected_at_ms'] = before.get('first_detected_at_ms', before['detected_at_ms'])
            if not before or not after or any(before.get(k) != after.get(k) for k in ('low', 'high', 'direction', 'anchors')):
                self.structure_events.append({'key': key, 'timestamp_ms': ctx['now'],
                    'event': 'REMOVED' if not after else 'UPDATED' if before else 'IDENTIFIED',
                    'structure': after or before})
        self.structure_events = self.structure_events[-60:]
        if ctx.get('master_contract') and broker:
            closed = [b for b in broker['bars'] if b['time']*1000+60000 <= ctx['now']]
            if len(closed) >= 6:
                closed_facts, _ = market(ctx | {('terminal_bars' if terminal else 'broker_bars'): broker | {'bars': closed}, 'closed_evaluation': True})
                if closed_facts:
                    ctx = ctx | {'_closed_facts': closed_facts, '_closed_features': candle_features(closed_facts, ctx)}
        rows: dict[str, dict] = {}
        for agent in self.agents:
            rows[agent.key] = agent.run(ctx, agents=rows)
        self.latest = list(rows.values())
        adaptive = self.latest[-1]
        details = adaptive['details']
        self.decision = {'direction': adaptive['bias'] if adaptive['approved'] else 'NEUTRAL',
                         'timestamp_ms': ctx['now'], 'chart_timestamp_ms': (ctx.get('terminal_chart') or ctx.get('chart_image', {})).get('captured_at_ms'),
                         'buy_strength': details.get('buy_strength', 0), 'sell_strength': details.get('sell_strength', 0),
                         'market_regime': details.get('regime', 'UNAVAILABLE'),
                         'active_strategy_count': sum(row['approved'] for row in self.latest[:-1]),
                         'independent_confirmations': details.get('independent_confirmations', 0),
                         'conflicting_signals': details.get('conflicting_strategies', []),
                         'confidence': details.get('confidence', 0), 'entry_zone': details.get('entry_zone'),
                         'stop': details.get('stop'), 'take_profit': details.get('tp2'),
                         'tp1': details.get('tp1'), 'tp2': details.get('tp2'), 'tp3': details.get('tp3'),
                         'primary_strategy': details.get('primary_strategy'),
                         'synthesized_agents': details.get('synthesized_agents', []),
                         'selected_strategies': details.get('selected_strategies', []),
                         'mtf_analysis': {key: {k: v for k, v in layer.items() if k != 'bars'} for key, layer in ctx['mtf'].items()},
                         'mtf_agreement': details.get('mtf_agreement', []), 'mtf_conflicts': details.get('mtf_conflicts', []),
                         'active_main_agents': sum(row['available'] for row in self.latest),
                         'active_specialist_subagents': sum(child.get('available', False) for agent in self.agents for child in agent.specialists),
                         'specialist_subagent_count': sum(len(agent.specialists) for agent in self.agents),
                         'confidence_status': details.get('confidence_status', 'UNCALIBRATED_EVIDENCE_SCORE'),
                         'calibrated_confidence': details.get('calibrated_confidence'),
                         'setup_status': 'VALID_SETUP' if adaptive['approved'] else 'NO_VALID_SETUP',
                         'explanation': adaptive['reasons'], 'confidence_is_probability': False,
                         'execution_eligible': False}
        return self.latest

    def snapshot(self):
        return [copy.deepcopy(agent.latest) if agent.latest else {'key': agent.key, 'label': agent.label,
                'status': 'WAITING', 'approved': False, 'available': False, 'reasons': ['NO_CHART_IMAGE_ANALYZED'],
                'processed': 0, 'errors': 0, 'last_success_ms': None, 'duration_ms': None,
                'details': {'specialists': copy.deepcopy(agent.specialists)}} for agent in self.agents]
