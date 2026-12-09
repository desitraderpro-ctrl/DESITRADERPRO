"""Conservative OHLC research with decisions taken before the execution bar."""

from typing import Any

from .analysis import AIDecisionEngine, MarketConditionAnalyzer
from .config import BasketReplayRequest


def simulate(request: BasketReplayRequest, max_layers: int) -> dict[str, Any]:
    r, cfg = request, request.config
    if any(a.time >= b.time for a, b in zip(r.bars, r.bars[1:])):
        raise ValueError("Replay requires unique ascending timestamps")
    analyzer, decision = MarketConditionAnalyzer(), AIDecisionEngine()
    cash, peak, drawdown = r.initial_equity, r.initial_equity, 0.0
    positions: list[dict[str, Any]] = []
    cycles: list[dict[str, Any]] = []
    cycle: dict[str, Any] = {}
    maximum_layers, maximum_exposure = 0, 0.0
    faults: list[dict[str, Any]] = []
    for i in range(220, len(r.bars)):
        b = r.bars[i]
        # Signal uses only the prior closed bars. Fill uses the next bar's open.
        market = analyzer.analyze(r.bars[max(0, i - 350) : i])
        fault = r.fault_events.get(i)
        spread = r.spread * (5 if fault == "SPREAD_EXPANSION" else 1)
        if fault:
            faults.append({"bar": i, "event": fault})
        if positions:
            buy = cycle["side"] == "BUY"
            stop_hit = any(
                float(b.low) <= p["stop"] if buy else float(b.high) >= p["stop"] for p in positions
            )
            price = (
                min(p["stop"] for p in positions)
                if stop_hit and buy
                else max(p["stop"] for p in positions)
                if stop_hit
                else float(b.close)
            )
            units = sum((price - p["entry"]) * (1 if buy else -1) * p["volume"] for p in positions)
            mark = units * r.tick_value / r.tick_size - cycle["entry_costs"]
            mark += (
                r.swap_per_lot_day
                * sum(p["volume"] for p in positions)
                * (b.time - cycle["time"])
                / 86400
            )
            cycle["mfe"] = max(cycle["mfe"], mark)
            close_reason = None
            if stop_hit or mark <= -cfg.max_loss_cash:
                close_reason = "STOP"
            elif mark >= cfg.target_cash:
                close_reason = "TARGET"
            elif (
                cycle["mfe"] >= cfg.trailing_activation
                and mark <= cycle["mfe"] - cfg.trailing_distance
            ):
                close_reason = "TRAILING"
            elif cycle["mfe"] >= cfg.break_even_activation and mark <= 0:
                close_reason = "BREAK_EVEN"
            elif b.time - cycle["time"] >= cfg.max_duration_seconds:
                close_reason = "TIME"
            elif cfg.reversal_exit and market["regime"] == (
                "STRONG_BEARISH" if buy else "STRONG_BULLISH"
            ):
                close_reason = "REVERSAL"
            elif cfg.volatility_exit and market["regime"] == "HIGH_VOLATILITY":
                close_reason = "VOLATILITY"
            if close_reason and fault != "DISCONNECT":
                volume = sum(p["volume"] for p in positions)
                exit_costs = volume * (
                    r.commission_per_lot_side
                    + (r.slippage + (0 if buy else spread)) * r.tick_value / r.tick_size
                )
                net = mark - exit_costs
                cash += net
                cycles.append(
                    {
                        "net_pnl": net,
                        "layers": cycle["layers"],
                        "duration_seconds": b.time - cycle["time"],
                        "reason": close_reason,
                    }
                )
                positions = []
                cycle = {}
                peak = max(peak, cash)
                drawdown = max(drawdown, peak - cash)
                continue
            peak = max(peak, cash + mark)
            drawdown = max(drawdown, peak - cash - mark)
        if fault in ("DISCONNECT", "REJECT", "SPREAD_EXPANSION"):
            continue
        side = cycle.get("side")
        signal = decision.decide(market, cfg.strategy, side, bool(positions))
        if not signal["allowed"]:
            continue
        side = side or signal["side"]
        sign = 1 if side == "BUY" else -1
        price = float(b.open) + (spread if side == "BUY" else 0) + sign * r.slippage
        volume = cfg.lot
        if cfg.sizing == "EQUITY":
            volume = min(cash, cash + (mark if positions else 0)) / 1000 * cfg.equity_lots_per_1000
        elif cfg.sizing == "RISK":
            per_lot = market["atr"] * cfg.stop_atr * r.tick_value / r.tick_size
            per_lot += r.commission_per_lot_side * 2 + r.slippage * r.tick_value / r.tick_size
            volume = min(cfg.max_loss_cash, cash * cfg.risk_percent / 100) / cfg.max_layers / per_lot
        volume *= 0.5 if fault == "PARTIAL" else 1
        volume_sum = sum(p["volume"] for p in positions)
        if positions:
            distance = (price - positions[-1]["entry"]) * sign
            if (
                len(positions) >= max_layers
                or not cfg.min_distance_atr * market["atr"]
                <= distance
                <= cfg.max_distance_atr * market["atr"]
            ):
                continue
        if volume_sum + volume > cfg.max_lots:
            continue
        stop = price - sign * market["atr"] * cfg.stop_atr
        risk = (volume_sum + volume) * market["atr"] * cfg.stop_atr * r.tick_value / r.tick_size
        risk += (volume_sum + volume) * r.commission_per_lot_side * 2
        if risk > min(cfg.max_loss_cash, cash * cfg.risk_percent / 100):
            continue
        if not positions:
            cycle = {"time": b.time, "side": side, "entry_costs": 0.0, "mfe": 0.0, "layers": 0}
        cycle["entry_costs"] += volume * r.commission_per_lot_side
        cycle["layers"] += 1
        positions.append({"entry": price, "stop": stop, "volume": volume})
        maximum_layers = max(maximum_layers, len(positions))
        maximum_exposure = max(maximum_exposure, volume_sum + volume)
    pnls = [c["net_pnl"] for c in cycles]
    positive, negative = sum(max(p, 0) for p in pnls), -sum(min(p, 0) for p in pnls)
    return {
        "net_profit": cash - r.initial_equity,
        "max_drawdown": drawdown,
        "profit_factor": positive / negative if negative else None,
        "average_basket_profit": positive / sum(p > 0 for p in pnls) if positive else None,
        "average_basket_loss": -negative / sum(p < 0 for p in pnls) if negative else None,
        "win_rate": sum(p > 0 for p in pnls) / len(pnls) * 100 if pnls else None,
        "recovery_factor": (cash - r.initial_equity) / drawdown if drawdown else None,
        "max_layers": maximum_layers,
        "max_exposure_lots": maximum_exposure,
        "average_holding_seconds": sum(c["duration_seconds"] for c in cycles) / len(cycles)
        if cycles
        else None,
        "cycles": cycles,
        "open_positions": positions,
        "fault_events": faults,
    }


def basket_replay(request: BasketReplayRequest) -> dict[str, Any]:
    return {
        "status": "RESEARCH_ONLY",
        "basket": simulate(request, request.config.max_layers),
        "single_position_baseline": simulate(request, 1),
        "assumptions": request.model_dump(exclude={"bars"}),
        "limitations": "OHLC stop-first approximation; target and software exits sampled at close. Fault events are synthetic, not broker evidence. Final open positions excluded from realized profit. No out-of-sample profitability approval.",
    }
