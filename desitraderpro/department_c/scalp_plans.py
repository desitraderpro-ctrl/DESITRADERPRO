"""Price and validate MT5 orders for an already confirmed direction."""

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from math import isfinite

from .adapters import number


def broker_conditions(action, quote, specification, settings, market, now):
    bid, ask = number(quote.get("bid")), number(quote.get("ask"))
    stamp = quote.get("timestamp_ms")
    if (not bid or not ask or not 0 < bid <= ask or not quote.get("quote_valid")
            or not isinstance(stamp, int)
            or not -settings.max_clock_lead_ms <= now - stamp <= settings.max_feed_age_ms):
        return "FEED_STALE", {}
    if quote.get("unexpected_jump"):
        return "ABNORMAL_MT5_PRICE_JUMP", {}
    if not all(quote.get(key) for key in ("account_id", "session_id", "broker_symbol")):
        return "BROKER_QUOTE_IDENTITY_UNAVAILABLE", {}
    tick = number(specification.get("trade_tick_size")) or number(specification.get("point"))
    digits = specification.get("digits")
    point = number(specification.get("point")) or tick
    if not tick or tick <= 0 or not point or point <= 0 or not isinstance(digits, int) or digits < 0:
        return "BROKER_SPECIFICATION_PENDING", {}
    direction = 1 if action == "BUY" else -1
    spread = ask - bid
    conditions = dict(mt5_bid=bid, mt5_ask=ask, spread=spread,
                      execution_price=ask if direction > 0 else bid, direction=direction,
                      tick_size=tick, broker_digits=digits)
    atr = number(market.get("atr"))
    if not atr or atr <= 0:
        return "WAITING_FOR_MT5_M1_RISK_REFERENCE", conditions

    cost = spread + (settings.commission_price or 0) + (settings.slippage_price or 0)
    distance = min(settings.max_entry_deviation_price, max(2 * tick, atr * .5 - spread))
    stop_gap = point * max(number(specification.get("trade_stops_level")) or 0,
                           number(specification.get("trade_freeze_level")) or 0, 0)
    conditions.update(atr=atr, entry_band=distance, stop_gap=stop_gap, estimated_cost_price=cost,
                      non_spread_cost_price=(settings.commission_price or 0) + (settings.slippage_price or 0),
                      max_stop_distance=settings.max_stop_atr * atr, min_net_rr=settings.min_plan_net_rr)
    return None, conditions


def source_plan(source, direction):
    entry, stop = number(source.get("original_entry")), number(source.get("original_stop"))
    raw_targets = source.get("original_targets")
    if entry is None or stop is None or not isinstance(raw_targets, (list, tuple)) or not raw_targets:
        return {"reason": "PLAN_INCOMPLETE"}
    if raw_targets[0] is None:
        return {"reason": "PLAN_INCOMPLETE"}
    targets = [number(target) for target in raw_targets if target is not None]
    if any(target is None for target in targets):
        return {"reason": "PLAN_INCOMPLETE"}
    if (min(entry, stop, *targets) <= 0 or direction * (entry - stop) <= 0
            or any(direction * (target - entry) <= 0 for target in targets)):
        return {"reason": "PLAN_GEOMETRY_INVALID"}
    return {"entry": entry, "stop": stop, "targets": targets}


def align_broker_levels(entry, stop, targets, direction, tick_size, digits):
    """Adapt an order to its broker grid while retaining its source plan."""
    tick = Decimal(str(tick_size))
    if not tick.is_finite() or tick <= 0 or digits < 0:
        return {"reason": "BROKER_TICK_ALIGNMENT_INVALID"}

    toward_market_risk = ROUND_CEILING if direction > 0 else ROUND_FLOOR
    toward_limit_entry = ROUND_FLOOR if direction > 0 else ROUND_CEILING
    entry = snap_to_tick(entry, tick, toward_limit_entry)
    stop = snap_to_tick(stop, tick, toward_market_risk)
    targets = [snap_to_tick(target, tick, toward_limit_entry) for target in targets]
    if (not targets or min(entry, stop, *targets) <= 0
            or any(round(level, digits) != level for level in (entry, stop, *targets))
            or direction * (entry - stop) <= 0
            or any(direction * (target - previous) <= 0
                   for previous, target in zip([entry, *targets], targets))):
        return {"reason": "BROKER_TICK_ALIGNMENT_INVALID"}
    return {"entry": entry, "stop": stop, "targets": targets}


def snap_to_tick(level, tick, rounding):
    steps = (Decimal(str(level)) / tick).to_integral_value(rounding=rounding)
    return float(steps * tick)


def project_risk_levels(anchor, source_entry, source_stop, source_targets):
    """Apply the source's relative risk geometry to an actual MT5 quote."""
    ratio = Decimal(str(anchor)) / Decimal(str(source_entry))
    stop = float(ratio * Decimal(str(source_stop)))
    targets = [float(ratio * Decimal(str(target))) for target in source_targets]
    if not all(isfinite(level) and level > 0 for level in (stop, *targets)):
        return None
    return {"entry": anchor, "stop": stop, "targets": targets}


def broker_plan(source, conditions, *, risk_blocker=None):
    direction = conditions["direction"]
    plan = source_plan(source, direction)
    if "reason" in plan:
        return plan
    targets = plan["targets"]
    if any(direction * (nxt - prev) <= 0 for prev, nxt in zip(targets, targets[1:])):
        return {"reason": "PLAN_GEOMETRY_INVALID"}
    mapped = project_risk_levels(conditions["execution_price"], plan["entry"], plan["stop"], targets)
    if mapped is None:
        return {"reason": "PLAN_GEOMETRY_INVALID"}
    normalized = align_broker_levels(**mapped, direction=direction, tick_size=conditions["tick_size"],
                                     digits=conditions["broker_digits"])
    if "reason" in normalized:
        return normalized
    if len(targets) < 2:
        return {**normalized, "reason": "PLAN_INCOMPLETE"}
    if risk_blocker:
        return {**normalized, "reason": risk_blocker}
    return {**normalized, **check_broker_plan(normalized, conditions)}


def passive_limit_price(conditions):
    """Keep a pending leg on the passive side of the quote and broker gap."""
    tick = Decimal(str(conditions["tick_size"]))
    bid, ask, gap = (Decimal(str(conditions[key])) for key in ("mt5_bid", "mt5_ask", "stop_gap"))
    if conditions["direction"] > 0:
        return snap_to_tick(min(bid, ask - gap - tick), tick, ROUND_FLOOR)
    return snap_to_tick(max(ask, bid + gap + tick), tick, ROUND_CEILING)


def check_broker_plan(plan, conditions):
    direction = conditions["direction"]
    entry, stop, targets = (plan[key] for key in ("entry", "stop", "targets"))
    market_price = conditions["execution_price"]
    deviation = abs(entry - market_price)
    if deviation > conditions["entry_band"]:
        return {"reason": "WAITING_FOR_ENTRY", "entry_deviation": deviation}
    bid, ask, gap = (conditions[key] for key in ("mt5_bid", "mt5_ask", "stop_gap"))
    lowest, highest = min(entry, bid), max(entry, ask)
    if direction > 0 and (stop >= lowest - gap or targets[0] <= highest + gap) or (
        direction < 0 and (stop <= highest + gap or targets[0] >= lowest - gap)
    ):
        return {"reason": "BROKER_PROTECTIVE_DISTANCE"}
    risk = max(direction * (market_price - stop), direction * (entry - stop))
    if risk > conditions["max_stop_distance"]:
        return {"reason": "STOP_DISTANCE_EXCEEDS_VOLATILITY"}
    cost = conditions["estimated_cost_price"]
    # Price the weaker of the two entries and stress reward by spread and configured costs.
    risk_reward = [(min(direction * (target - market_price), direction * (target - entry)) - cost)
                   / (risk + cost) for target in targets]
    if risk_reward[0] < conditions["min_net_rr"]:
        return {"reason": "INSUFFICIENT_NET_RISK_REWARD", "risk_reward": risk_reward}

    return dict(reason="VALID_COMPLETE_PLAN", entry_deviation=deviation, risk_reward=risk_reward)
