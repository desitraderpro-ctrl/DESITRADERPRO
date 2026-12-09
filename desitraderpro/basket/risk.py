import math
from typing import Any

from ..execution_store import ExecutionBlocked
from ..models import RiskProfile
from .config import BasketConfig


def finite(value: Any) -> float:
    n = float(value)
    if not math.isfinite(n):
        raise ExecutionBlocked("NON_FINITE_BASKET_INPUT")
    return n


class BasketRiskManager:
    """Additional basket budgets; the official adapter retains all account checks."""

    def __init__(self, manager: Any, adapter: Any):
        self.manager, self.adapter = manager, adapter

    def validate(self, basket: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
        a, b = self.adapter, basket
        account = a.mt5.account_info()
        cfg = BasketConfig.model_validate(b["payload"]["config"])
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"]).model_dump(mode="json")
        # Netting merges unrelated entries into one identifier. Ownership cannot be proved.
        if getattr(account, "margin_mode", None) != getattr(
            a.mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2
        ):
            raise ExecutionBlocked("BASKET_REQUIRES_HEDGING_ACCOUNT")
        if b["state"] not in ("ANALYZING", "ACTIVE", "MANAGING", "ENTRY_PENDING", "LAYER_PENDING"):
            raise ExecutionBlocked("BASKET_NOT_ACCEPTING_ENTRIES")
        control = self.manager.control(a.aid)
        if control["layering_paused"] and b["payload"]["layers"]:
            raise ExecutionBlocked("BASKET_LAYERING_PAUSED")
        if not b["payload"].get("acceptance"):
            if not self.manager.enabled(a.aid):
                raise ExecutionBlocked("BASKET_ENGINE_OFF")
            if control["layering_paused"] and b["payload"]["layers"]:
                raise ExecutionBlocked("BASKET_LAYERING_PAUSED")
        elif account.trade_mode != a.mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
        ids = set(b["payload"]["position_ids"])
        positions = [p for p in a.positions if p.identifier in ids]
        if b["strategy"] == "HEDGE" and not any(
            p.symbol == b["symbol"]
            and p.magic == 231813
            and p.type != request["type"] % 2
            and p.identifier not in ids
            for p in a.positions
        ):
            raise ExecutionBlocked("HEDGE_REQUIRES_OPPOSING_STRATEGY_EXPOSURE")
        pending = [o for o in a.orders if o.ticket in b["payload"]["order_tickets"]]
        live_volume = sum(finite(p.volume) for p in positions) + sum(
            finite(o.volume_current) for o in pending
        )
        if b["payload"]["layers"] >= cfg.max_layers:
            raise ExecutionBlocked("BASKET_LAYER_LIMIT")
        if live_volume + finite(request["volume"]) > cfg.max_lots + 1e-8:
            raise ExecutionBlocked("BASKET_VOLUME_LIMIT")
        symbol = b["symbol"]
        spec = a.mt5.symbol_info(symbol)
        currencies = {
            getattr(spec, "currency_base", symbol),
            getattr(spec, "currency_profit", symbol),
        }
        groups = self.manager.settings(a.aid).correlation_groups
        correlated_symbols = {s for g in groups if symbol in g for s in g}
        budget = (
            min(finite(account.equity), finite(account.balance))
            * min(cfg.risk_percent, float(profile["risk_percent"]))
            / 100
        )
        budget = min(budget, cfg.max_loss_cash)
        all_risk, basket_risk, correlated_risk = 0.0, 0.0, 0.0
        currency_exposure: dict[str, float] = {}
        for p in a.positions + a.orders:
            volume = finite(p.volume if hasattr(p, "volume") else p.volume_current)
            p_spec = a.mt5.symbol_info(p.symbol)
            if p_spec is None or not finite(p.sl):
                raise ExecutionBlocked("UNPROTECTED_ACCOUNT_EXPOSURE")
            side = p.type % 2
            profit = a.mt5.order_calc_profit(side, p.symbol, volume, p.price_open, p.sl)
            if profit is None:
                raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
            risk = max(0, -finite(profit)) + volume * float(profile["cost_buffer_per_lot"])
            all_risk += risk
            if getattr(p, "identifier", None) in ids or p.ticket in b["payload"]["order_tickets"]:
                basket_risk += risk
            p_currencies = {
                getattr(p_spec, "currency_base", p.symbol),
                getattr(p_spec, "currency_profit", p.symbol),
            }
            if currencies & p_currencies or p.symbol in correlated_symbols:
                correlated_risk += risk
            # Gross directional currency units; intentionally not summed across currencies.
            contract = finite(getattr(p_spec, "trade_contract_size", 0))
            units = volume * contract * (1 if side == 0 else -1)
            for currency, amount in (
                (getattr(p_spec, "currency_base", p.symbol), units),
                (getattr(p_spec, "currency_profit", p.symbol), -units * finite(p.price_open)),
            ):
                currency_exposure[currency] = currency_exposure.get(currency, 0) + amount
        loss = a.mt5.order_calc_profit(
            request["type"] % 2, symbol, request["volume"], request["price"], request["sl"]
        )
        if loss is None:
            raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
        spec_point = finite(spec.point)
        proposed = max(0, -finite(loss)) + finite(request["volume"]) * float(
            profile["cost_buffer_per_lot"]
        )
        proposed += finite(request["volume"]) * abs(
            finite(
                a.mt5.order_calc_profit(
                    request["type"] % 2,
                    symbol,
                    1,
                    request["price"],
                    request["price"] - spec_point * request["deviation"],
                )
            )
        )
        realized_loss = max(0, -b["payload"].get("metrics", {}).get("realized_pnl", 0))
        if basket_risk + proposed + realized_loss > budget + 1e-7:
            raise ExecutionBlocked("BASKET_RISK_BUDGET")
        correlated_cap = (
            min(account.equity, account.balance)
            * self.manager.settings(a.aid).max_correlated_risk_percent
            / 100
        )
        if correlated_risk + proposed > correlated_cap + 1e-7:
            raise ExecutionBlocked("CORRELATED_BASKET_EXPOSURE")
        # Total stop risk is also bounded by the remaining daily-loss budget.
        remaining = (
            min(account.equity, account.balance)
            * max(
                0,
                float(profile["daily_loss_percent"])
                - a.db.setting(f"execution_risk:{a.aid}", {}).get("daily_loss_percent", 0),
            )
            / 100
        )
        if all_risk + proposed > remaining + 1e-7:
            raise ExecutionBlocked("AGGREGATE_ACCOUNT_RISK")
        return {
            "basket_stop_risk": basket_risk + proposed,
            "budget": budget,
            "correlated_stop_risk": correlated_risk + proposed,
            "currency_units": currency_exposure,
        }
