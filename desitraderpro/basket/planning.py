"""Shared entry sizing for read-only demo checks and broker submission."""

from decimal import ROUND_FLOOR, Decimal
from typing import Any

from ..execution_store import ExecutionBlocked
from .config import BasketConfig


def entry_parameters(
    vendor: Any, spec: Any, tick: Any, account: Any, cfg: BasketConfig,
    market: dict[str, Any], side: str, price: float, remaining_lots: float,
    cost_buffer_per_lot: float,
) -> dict[str, float]:
    distance = max(market["atr"] * cfg.stop_atr, spec.trade_stops_level * spec.point * 3,
                   (tick.ask - tick.bid) * 4, spec.trade_tick_size * 20)
    sign = 1 if side == "BUY" else -1
    sl, tp = price - sign * distance, price + sign * distance * 2
    unit_loss = vendor.order_calc_profit(0 if side == "BUY" else 1, spec.name, 1, price, sl)
    if unit_loss is None:
        raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
    volume = cfg.lot
    if cfg.sizing == "EQUITY":
        volume = min(account.balance, account.equity) / 1000 * cfg.equity_lots_per_1000
    elif cfg.sizing == "RISK":
        budget = min(cfg.max_loss_cash, min(account.balance, account.equity) * cfg.risk_percent / 100)
        volume = budget / cfg.max_layers / (abs(unit_loss) + cost_buffer_per_lot)
    step = Decimal(str(spec.volume_step))
    if step <= 0:
        raise ExecutionBlocked("INVALID_VOLUME_SPECIFICATION")
    volume = float((Decimal(str(min(volume, remaining_lots))) / step)
                   .to_integral_value(rounding=ROUND_FLOOR) * step)
    return {"volume": volume, "stop_loss": sl, "take_profit": tp}
