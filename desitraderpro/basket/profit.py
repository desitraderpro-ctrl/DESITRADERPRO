import math
import time
from typing import Any


def estimated_close_net(mt5, position, mark, deals, reserve_per_lot):
    """Estimate total net on the remaining volume, in deposit currency."""
    owned = [d for d in deals if d.get("position_id") == position.identifier]
    opening = [d for d in owned if d.get("entry") == 0 and d.get("type") in (0, 1)]
    opened = sum(float(d["volume"]) for d in opening)
    if not opened or position.volume <= 0 or position.volume > opened + 1e-7:
        return None
    gross = mt5.order_calc_profit(position.type, position.symbol, position.volume,
                                  position.price_open, mark)
    if gross is None or not math.isfinite(gross):
        return None
    def charge(deal):
        return sum(float(deal.get(field) or 0) for field in ("commission", "fee"))
    entry_cost = (sum(charge(d) for d in opening) + sum(
        min(0, charge(d) + float(d.get("profit") or 0) + float(d.get("swap") or 0))
        for d in owned if d.get("type") not in (0, 1)
    )) / opened
    closing = [d for d in owned if d.get("entry") in (1, 3) and d.get("type") in (0, 1)]
    exited = sum(float(d["volume"]) for d in closing)
    observed_exit_cost = -sum(min(0, charge(d)) for d in closing) / exited if exited else 0
    exit_reserve = max(float(reserve_per_lot), -entry_cost, observed_exit_cost)
    swap = getattr(position, "swap", None)
    if swap is None:
        return None
    value = gross + swap + position.volume * (entry_cost - exit_reserve)
    return value if math.isfinite(value) else None


class BasketProfitCalculator:
    def calculate(
        self,
        positions: list[dict[str, Any]],
        deals: list[dict[str, Any]],
        created_epoch: float,
        now: float | None = None,
    ) -> dict[str, Any]:
        now = time.time() if now is None else now
        gross = sum(float(p.get("profit", 0)) for p in positions)
        swap = sum(float(p.get("swap", 0)) for p in positions)
        costs = sum(float(d.get("commission", 0)) + float(d.get("fee", 0)) for d in deals)
        realized_gross = sum(float(d.get("profit", 0)) + float(d.get("swap", 0)) for d in deals)
        volume = sum(float(p["volume"]) for p in positions)
        weighted = (
            sum(float(p["volume"]) * float(p["price_open"]) for p in positions) / volume
            if volume
            else None
        )
        return {
            "gross_profit": gross,
            "swap": swap,
            "commission_and_fees": costs,
            "realized_pnl": realized_gross + costs,
            "net_pnl": gross + swap + realized_gross + costs,
            "floating_pnl": gross + swap,
            "floating_loss": sum(min(0, float(p.get("profit", 0))) for p in positions),
            "total_lots": volume,
            "weighted_entry": weighted,
            "average_entry": sum(float(p["price_open"]) for p in positions) / len(positions)
            if positions
            else None,
            "positions": len(positions),
            "duration_seconds": max(0, now - created_epoch),
        }
