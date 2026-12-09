"""Analytical trade references from verified broker prices and contract metadata."""
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal


def references(ctx, facts, side, zone, structural_stop, method='STRUCTURAL_ENTRY_ZONE'):
    if facts.get('terminal_native'):
        options = ctx['scalping_config']
        sign = 1 if side == 'BUY' else -1
        entry, atr = facts['price'], facts['atr']
        recent = facts['bars'][-options.stopLookback:]
        anchor = min(b['low'] for b in recent) if side == 'BUY' else max(b['high'] for b in recent)
        stop = anchor-sign*atr*options.stopAtrBuffer
        risk = (entry-stop)*sign
        if not options.minStopAtr*atr <= risk <= options.maxStopAtr*atr:
            return {'entry': None, 'stop': None, 'tp1': None, 'tp2': None, 'tp3': None,
                    'levels_status': 'LOCAL_M1_STOP_OUTSIDE_SCALPING_LIMITS', 'execution_eligible': False}
        targets = [entry+sign*risk*ratio for ratio in options.targetRR]
        if stop <= 0 or min(targets) <= 0:
            return {'entry': None, 'stop': None, 'tp1': None, 'tp2': None, 'tp3': None,
                    'levels_status': 'INVALID_TERMINAL_SCALPING_REFERENCES', 'execution_eligible': False}
        return {'entry': entry, 'entry_zone': [entry-atr*.05, entry+atr*.05], 'stop': stop,
                **{f'tp{i+1}': price for i, price in enumerate(targets)}, 'risk_reward': options.targetRR,
                'entry_method': 'TERMINAL_LAST_EXECUTION_REFERENCE', 'levels_status': 'TERMINAL_LOCAL_M1_REFERENCES',
                'price_verification': 'OFFICIAL_TERMINAL_STATE', 'max_hold_seconds': options.maxHoldSeconds,
                'execution_eligible': False, 'position_size': None}
    quote = facts.get('quote')
    unavailable = {'entry': None, 'entry_zone': None, 'stop': None, 'tp1': None, 'tp2': None, 'tp3': None,
                   'risk_reward': None, 'entry_method': method, 'levels_status': 'UNAVAILABLE_VERIFIED_PRICE_OR_CONTRACT_REQUIRED'}
    if not quote or facts.get('visual_only'):
        return unavailable
    spec = quote.get('symbol_spec', {})
    tick = spec.get('trade_tick_size') or spec.get('tick_size')
    point = spec.get('point')
    if not tick or not point or tick <= 0 or point <= 0:
        return unavailable
    sign = 1 if side == 'BUY' else -1
    spread = quote['ask']-quote['bid']
    slippage = ctx['config'].assumed_slippage_ticks*tick
    latency = ctx['config'].assumed_latency_ms/60000*facts['atr']
    min_stop = spec.get('trade_stops_level', spec.get('stops_level', 0))*point
    entry = quote['ask'] if side == 'BUY' else quote['bid']
    buffer = max(ctx['config'].stop_buffer, facts['atr']*ctx['config'].atr_stop_buffer, spread+slippage+latency)
    stop = min(structural_stop-buffer, quote['bid']-min_stop-tick) if side == 'BUY' else max(structural_stop+buffer, quote['ask']+min_stop+tick)
    step = Decimal(str(tick))
    def quantize(value, upward):
        return float((Decimal(str(value))/step).to_integral_value(rounding=ROUND_CEILING if upward else ROUND_FLOOR)*step)
    stop = quantize(stop, side == 'SELL')
    entry = quantize(entry, side == 'BUY')
    risk = (entry-stop)*sign
    if risk <= 0 or stop <= 0:
        return unavailable | {'levels_status': 'INVALID_STRUCTURAL_RISK'}
    target1, target2, target3 = entry+sign*risk, entry+sign*risk*2, entry+sign*risk*3
    if min(target1, target2, target3) <= 0:
        return unavailable | {'levels_status': 'INVALID_STRUCTURAL_TARGET'}
    candidates = [layer.get('resistance' if side == 'BUY' else 'support') for layer in ctx.get('mtf', {}).values() if layer.get('status') == 'READY']
    candidates = [v for v in candidates if v is not None and max(min_stop, risk*.5) <= (v-entry)*sign < risk*2]
    if candidates:
        target1 = min(candidates, key=lambda v: abs(v-entry))
    zone = zone or [entry-facts['atr']*.1, entry+facts['atr']*.1]
    return {'entry': entry, 'entry_zone': [quantize(min(zone), False), quantize(max(zone), True)],
        'stop': stop, 'tp1': quantize(target1, side == 'BUY'), 'tp2': quantize(target2, side == 'BUY'),
        'tp3': quantize(target3, side == 'BUY'),
        'risk_reward': [round(abs(target1-entry)/risk, 2), 2., 3.], 'entry_method': method,
        'levels_status': 'VERIFIED_QUOTE_STRUCTURAL_REFERENCES', 'price_verification': 'VERIFIED_MT5_QUOTE',
        'spread': spread, 'slippage_assumption_price': slippage, 'latency_assumption_ms': ctx['config'].assumed_latency_ms,
        'latency_allowance_price': latency, 'broker_minimum_stop_distance': min_stop, 'tick_size': tick,
        'tick_value': spec.get('trade_tick_value', spec.get('tick_value')), 'minimum_lot': spec.get('volume_min'),
        'lot_step': spec.get('volume_step'), 'position_size': None,
        'execution_costs_status': 'ASSUMPTIONS_NOT_MEASURED_FILLS', 'execution_eligible': False}
