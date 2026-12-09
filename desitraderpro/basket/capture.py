import math
from collections import defaultdict

from ..execution_store import ExecutionBlocked

EPS = 1e-7


def enabled(basket):
    cfg = basket["payload"].get("live_config", {})
    return bool(cfg.get("execution_mode") and "basket_profit_enabled" in cfg)


def costs(deal):
    return sum(float(deal.get(key) or 0) for key in ("commission", "fee"))


def proceeds(deal):
    return costs(deal) + sum(float(deal.get(key) or 0) for key in ("profit", "swap"))


def entry_ledger(basket, commands, deals, positions, *, netting=False):
    """Reconstruct entry allocations from confirmed fills and persisted intents."""
    payload = basket["payload"]
    config = payload["live_config"]
    targets = config.get("individual_targets", [])
    entries = {
        slot["id"]: dict(
            id=slot["id"], filled_volume=0.0, remaining_volume=0.0,
            realized_net=0.0, remaining_cost=0.0, opening_value=0.0, remaining_value=0.0,
            target=(targets[i] if i < len(targets) else None) or config.get("micro_profit_min_net", 0.01),
            opening_deals=[], closing_deals=[],
        )
        for i, slot in enumerate(payload["entries"])
    }
    opening, reductions = {}, {}
    for command in commands:
        result = command["result"]
        raw = result.get("deal_evidence") or []
        evidence = [raw] if isinstance(raw, dict) else raw
        if command["action"] == "ENTRY":
            slot = entries.get(command["payload"].get("basket_execution_id"))
            if slot is None or not result.get("broker_confirmed"):
                continue
            for item in evidence:
                if item.get("order"):
                    opening[("order", item["order"])] = slot
                opening[("ticket", item["ticket"])] = slot
            if result.get("order"):
                opening[("order", result["order"])] = slot
        elif command["action"] == "CLOSE" and command["payload"].get("capture_entry"):
            order = result.get("order") or (evidence[0].get("order") if evidence else None)
            if order:
                reductions[order] = (
                    command["payload"]["capture_entry"], command["payload"]["capture_volume"],
                )

    by_position = defaultdict(list)
    reduction_used = defaultdict(float)
    adjustments = 0.0
    ordered = sorted(deals, key=lambda d: (d.get("time_msc") or 1000 * d.get("time", 0), d["ticket"]))
    for d in ordered:
        pid, kind = d["position_id"], d["type"]
        if kind not in (0, 1):
            adjustments += proceeds(d)
            continue
        volume = float(d["volume"])
        if not math.isfinite(volume) or volume <= 0:
            raise ExecutionBlocked("BASKET_DEAL_VOLUME_INVALID")
        if d["entry"] == 0:
            slot = opening.get(("ticket", d["ticket"])) or opening.get(("order", d.get("order")))
            if (slot is None or slot.get("position_id") not in (None, pid)
                    or d.get("magic") != payload.get("magic") or d["symbol"] != basket["symbol"]
                    or kind != (0 if payload["signal"]["side"] == "BUY" else 1)):
                raise ExecutionBlocked("BASKET_OPENING_DEAL_NOT_OWNED")
            slot.update(position_id=pid, side=kind)
            slot["filled_volume"] += volume
            slot["remaining_volume"] += volume
            fill_value = volume * float(d["price"])
            slot["opening_value"] += fill_value
            slot["remaining_value"] += fill_value
            slot["remaining_cost"] += proceeds(d)
            slot["opening_deals"].append(d["ticket"])
            if not any(item is slot for item in by_position[pid]):
                if by_position[pid] and not netting:
                    raise ExecutionBlocked("BASKET_HEDGING_POSITION_SHARED")
                by_position[pid].append(slot)
        elif d["entry"] in (1, 3):
            remaining = volume
            order = d.get("order")
            allocation = reductions.get(order)
            owned = by_position[pid]
            if allocation:
                entry_id, requested = allocation
                slot = entries.get(entry_id)
                if (slot is None or slot.get("position_id") != pid
                        or volume + reduction_used[order] > requested + EPS):
                    raise ExecutionBlocked("BASKET_CLOSE_ALLOCATION_MISMATCH")
                reduction_used[order] += volume
                owned = [slot]
            for slot in owned:
                if remaining <= EPS:
                    break
                if kind == slot["side"]:
                    raise ExecutionBlocked("BASKET_CLOSE_DIRECTION_MISMATCH")
                taken = min(remaining, slot["remaining_volume"])
                if taken <= EPS:
                    continue
                fraction = taken / slot["remaining_volume"]
                allocated_cost = slot["remaining_cost"] * fraction
                slot["remaining_value"] *= 1 - fraction
                slot["remaining_volume"] = max(0.0, slot["remaining_volume"] - taken)
                slot["remaining_cost"] -= allocated_cost
                slot["realized_net"] += proceeds(d) * taken / volume + allocated_cost
                slot["closing_deals"].append(d["ticket"])
                remaining -= taken
            if remaining > EPS:
                raise ExecutionBlocked("BASKET_CLOSE_VOLUME_UNATTRIBUTED")
        else:
            raise ExecutionBlocked("BASKET_POSITION_REVERSAL")

    live = {pos["identifier"]: pos for pos in positions}
    if set(live) - set(by_position):
        raise ExecutionBlocked("BASKET_LIVE_POSITION_NOT_OWNED")
    for pid, slots in by_position.items():
        pos = live.get(pid)
        volume = sum(s["remaining_volume"] for s in slots)
        if abs(volume - (float(pos["volume"]) if pos else 0)) > EPS:
            raise ExecutionBlocked("BASKET_POSITION_DEALS_OUT_OF_SYNC")
        if pos and (pos["type"] != slots[0]["side"] or pos["symbol"] != basket["symbol"]
                    or pos["magic"] != payload.get("magic")):
            raise ExecutionBlocked("BASKET_POSITION_OWNERSHIP_MISMATCH")
        for slot in slots:
            slot["entry_price"] = slot["opening_value"] / slot["filled_volume"]
            if slot["remaining_volume"] > EPS:
                slot["remaining_entry_price"] = slot["remaining_value"] / slot["remaining_volume"]
            if pos:
                slot.update(position_ticket=pos["ticket"], sl=pos["sl"], tp=pos["tp"])
            if slot["remaining_volume"] <= EPS and slot["closing_deals"]:
                slot["closing_status"] = "CLOSED"
            elif slot["closing_deals"]:
                slot["closing_status"] = "PARTIALLY_CLOSED"
            else:
                slot["closing_status"] = "OPEN"
    return entries, adjustments


def mark_ledger(mt5, entries, adjustments, positions, deals, tick, reserve_per_lot):
    """Compute entry estimates and aggregate broker-basis liquidation value."""
    live = {p["identifier"]: p for p in positions}
    closing = [d for d in deals if d["type"] in (0, 1) and d["entry"] in (1, 3)]
    observed_volume = sum(float(d["volume"]) for d in closing)
    observed_cost = -sum(min(0.0, costs(d)) for d in closing) / observed_volume if observed_volume else 0
    actual_floating = defaultdict(float)
    marked_entries = defaultdict(list)
    for entry in entries.values():
        volume = entry["remaining_volume"]
        if volume <= EPS:
            continue
        pos = live[entry["position_id"]]
        mark = tick.bid if entry["side"] == 0 else tick.ask
        swap = pos.get("swap")
        if swap is None or not math.isfinite(float(swap)):
            return None
        gross = mt5.order_calc_profit(entry["side"], pos["symbol"], volume,
                                      entry["remaining_entry_price"], mark)
        if gross is None or not math.isfinite(gross):
            return None
        unit_cost = entry["remaining_cost"] / volume
        reserve = max(float(reserve_per_lot), -unit_cost, observed_cost)
        running_cost = volume * (float(swap) / pos["volume"] + unit_cost - reserve)
        entry.update(mark=mark, floating_net=gross + running_cost)
        actual_floating[entry["position_id"]] += running_cost
        marked_entries[entry["position_id"]].append((entry, running_cost))
    for pid, pos in live.items():
        mark = tick.bid if pos["type"] == 0 else tick.ask
        gross = mt5.order_calc_profit(pos["type"], pos["symbol"], pos["volume"], pos["price_open"], mark)
        if gross is None or not math.isfinite(gross):
            return None
        actual_floating[pid] += gross
        for entry, running_cost in marked_entries[pid]:
            aggregate_share = gross * entry["remaining_volume"] / pos["volume"] + running_cost
            entry["executable_net"] = min(entry["floating_net"], aggregate_share)
    realized = adjustments + sum(e["realized_net"] for e in entries.values())
    floating = sum(actual_floating.values())
    return dict(realized_net=realized, floating_net=floating, net_pnl=realized + floating,
                entries=list(entries.values()))


def reached(net, target):
    return net >= target - 1e-9


def partial_volume(spec, desired, full):
    """Validate reduction and remainder against the broker's volume grid."""
    step, minimum = float(spec.volume_step), float(spec.volume_min)
    if not all(math.isfinite(v) and v > 0 for v in (step, minimum, desired, full)):
        raise ExecutionBlocked("BASKET_CLOSE_VOLUME_INVALID")
    remainder = full - desired
    if (desired < minimum - EPS or remainder < -EPS or desired > spec.volume_max + EPS
            or abs(desired / step - round(desired / step)) > EPS
            or (remainder > EPS and (remainder < minimum - EPS
                or abs(remainder / step - round(remainder / step)) > EPS))):
        raise ExecutionBlocked("BASKET_CLOSE_VOLUME_INVALID")
    return round(desired, 10)
