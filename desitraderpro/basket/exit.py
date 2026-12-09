from typing import Any

from .config import BasketConfig


class DynamicBasketExitEngine:
    def reason(self, basket: dict[str, Any], market: dict[str, Any] | None = None) -> str | None:
        p = basket["payload"]
        cfg, m = BasketConfig.model_validate(p["config"]), p["metrics"]
        pnl = m["net_pnl"]
        if pnl <= -cfg.max_loss_cash:
            return "BASKET_STOP_LOSS"
        if pnl >= cfg.target_cash:
            return "BASKET_TAKE_PROFIT"
        if p["mfe"] >= cfg.trailing_activation and pnl <= p["mfe"] - cfg.trailing_distance:
            return "TRAILING_PROFIT"
        if p["mfe"] >= cfg.break_even_activation and pnl <= 0:
            return "BREAK_EVEN"
        if m["duration_seconds"] >= cfg.max_duration_seconds:
            return "TIME_EXIT"
        if market:
            if cfg.volatility_exit and market["regime"] == "HIGH_VOLATILITY":
                return "VOLATILITY_EXIT"
            reverse = "STRONG_BEARISH" if p["side"] == "BUY" else "STRONG_BULLISH"
            if cfg.reversal_exit and market["regime"] == reverse:
                return "TREND_REVERSAL"
        return None


class PositionLayeringEngine:
    def allowed(
        self, basket: dict[str, Any], market: dict[str, Any], price: float, paused: bool = False
    ) -> tuple[bool, str]:
        p, cfg = basket["payload"], BasketConfig.model_validate(basket["payload"]["config"])
        if paused or basket["state"] not in ("ACTIVE", "MANAGING"):
            return False, "LAYERING_PAUSED_OR_CLOSING"
        if p["layers"] >= cfg.max_layers:
            return False, "MAX_LAYERS"
        if p["last_layer_price"] is None or market.get("atr", 0) <= 0:
            return False, "LAYER_REFERENCE_UNAVAILABLE"
        # Pyramiding only in a favorable direction; loss alone can never trigger a layer.
        distance = (price - p["last_layer_price"]) * (1 if p["side"] == "BUY" else -1)
        if (
            not cfg.min_distance_atr * market["atr"]
            <= distance
            <= cfg.max_distance_atr * market["atr"]
        ):
            return False, "LAYER_DISTANCE"
        return True, "FAVORABLE_DISTANCE_CONFIRMED"
