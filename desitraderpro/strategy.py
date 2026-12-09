"""Closed-bar price research. Future bars never enter a decision's input slice."""

from decimal import Decimal

from .models import Bar

VERSION = "liquidity_sweep_mss_fvg_v1.0.0"


def features(bars: list[Bar], swing=2):
    if len(bars) < 20:
        return {"status": "UNAVAILABLE", "reason": "At least 20 closed bars required"}
    highs, lows = [], []
    # A swing is confirmed only after `swing` subsequent CLOSED bars.
    for i in range(swing, len(bars) - swing):
        window = bars[i - swing : i + swing + 1]
        if bars[i].high == max(b.high for b in window):
            highs.append(
                {
                    "time": bars[i].time,
                    "price": str(bars[i].high),
                    "confirmed_at": bars[i + swing].time,
                }
            )
        if bars[i].low == min(b.low for b in window):
            lows.append(
                {
                    "time": bars[i].time,
                    "price": str(bars[i].low),
                    "confirmed_at": bars[i + swing].time,
                }
            )
    fvg = []
    for i in range(2, len(bars)):
        a, c = bars[i - 2], bars[i]
        if c.low > a.high:
            low, high, side = a.high, c.low, "BUY"
        elif c.high < a.low:
            low, high, side = c.high, a.low, "SELL"
        else:
            continue
        later = bars[i + 1 :]
        invalid = any(b.close < low if side == "BUY" else b.close > high for b in later)
        mitigated = any(b.low <= high and b.high >= low for b in later)
        fvg.append(
            {
                "time": c.time,
                "low": str(low),
                "high": str(high),
                "side": side,
                "age_bars": len(bars) - 1 - i,
                "invalidated": invalid,
                "mitigated": mitigated,
            }
        )
    atr = sum((b.high - b.low for b in bars[-14:]), Decimal(0)) / 14
    hi, lo = max(b.high for b in bars[-20:]), min(b.low for b in bars[-20:])
    trend = "UP" if bars[-1].close > bars[-10].close else "DOWN"
    return {
        "status": "DERIVED",
        "method": VERSION,
        "swing_highs": highs[-8:],
        "swing_lows": lows[-8:],
        "fvg": fvg[-12:],
        "atr_proxy": str(atr),
        "equilibrium": str((hi + lo) / 2),
        "zone": "PREMIUM" if bars[-1].close > (hi + lo) / 2 else "DISCOUNT",
        "regime": "RANGE" if abs(bars[-1].close - bars[-10].close) < atr else "TREND",
        "direction": trend,
        "as_of": bars[-1].time,
    }


def evaluate(bars: list[Bar], context: list[Bar] | None = None):
    if len(bars) < 25 or not context or len(context) < 10:
        return None
    current = bars[-1]
    bullish = context[-1].close > context[-10].close
    # Ordered stages: sweep, later impulse/MSS, later completed FVG, then retracement.
    for s in range(max(20, len(bars) - 10), len(bars) - 3):
        prior = bars[s - 20 : s]
        floor, ceiling = min(b.low for b in prior), max(b.high for b in prior)
        sweep = bars[s]
        buy = sweep.low < floor and sweep.close > floor and bullish
        sell = sweep.high > ceiling and sweep.close < ceiling and not bullish
        if not buy and not sell:
            continue
        atr = sum((b.high - b.low for b in prior[-14:]), Decimal(0)) / 14
        if atr <= 0:
            continue
        for d in range(s + 1, len(bars) - 2):
            impulse = bars[d]
            body = impulse.close - impulse.open
            if (buy and body <= atr * Decimal("1.5")) or (sell and -body <= atr * Decimal("1.5")):
                continue
            pivot = (
                max(b.high for b in bars[max(0, s - 3) : s + 1])
                if buy
                else min(b.low for b in bars[max(0, s - 3) : s + 1])
            )
            if (buy and impulse.close <= pivot) or (sell and impulse.close >= pivot):
                continue
            a, c = bars[d - 1], bars[d + 1]
            low, high = (a.high, c.low) if buy else (c.high, a.low)
            if low >= high:
                continue
            later = bars[d + 2 : -1]
            if any(
                (b.close < low if buy else b.close > high) or (b.low <= high and b.high >= low)
                for b in later
            ):
                continue
            if not current.low <= high or not current.high >= low:
                continue
            if (buy and current.close < low) or (sell and current.close > high):
                continue
            entry = (low + high) / 2
            stop = sweep.low - atr * Decimal("0.1") if buy else sweep.high + atr * Decimal("0.1")
            distance = abs(entry - stop)
            target = entry + distance * 2 if buy else entry - distance * 2
            return {
                "strategy": VERSION,
                "side": "BUY" if buy else "SELL",
                "entry_low": str(low),
                "entry_high": str(high),
                "stop": str(stop),
                "target": str(target),
                "created_at": current.time + 300,
                "expires_at": current.time + 600,
                "rationale": [
                    "sweep_reclaim",
                    "displacement_1.5x_range",
                    "MSS",
                    "FVG_first_retrace",
                    "HTF_alignment",
                ],
                "provenance": "DERIVED",
                "status": "CANDIDATE",
                "confidence": None,
            }
    return None


def aggregate_bars(bars: list[Bar], seconds: int, cutoff: int):
    groups: dict[int, list[Bar]] = {}
    for b in bars:
        key = b.time // seconds * seconds
        if key + seconds > cutoff:
            continue  # Never include an incomplete higher-timeframe bar.
        groups.setdefault(key, []).append(b)
    return [
        Bar(
            time=k,
            open=v[0].open,
            high=max(b.high for b in v),
            low=min(b.low for b in v),
            close=v[-1].close,
            tick_volume=sum(b.tick_volume for b in v),
        )
        for k, v in sorted(groups.items())
    ]


def replay(request):
    bars = request.bars
    if any(bars[i].time >= bars[i + 1].time for i in range(len(bars) - 1)):
        raise ValueError("Replay bars must have unique ascending UTC timestamps")
    trades, position = [], None
    for i in range(30, len(bars)):
        b = bars[i]
        if position:
            buy = position["side"] == "BUY"
            stopped = b.low <= position["stop"] if buy else b.high >= position["stop"]
            target = b.high >= position["target"] if buy else b.low <= position["target"]
            if stopped or target:
                # If both occur in a bar, conservatively assume stop first.
                exit_price = position["stop"] if stopped else position["target"]
                pnl = (
                    (exit_price - position["entry"]) * (1 if buy else -1)
                    - request.spread
                    - request.commission
                    - request.slippage
                )
                trades.append(
                    {
                        "entry_time": position["time"],
                        "exit_time": b.time,
                        "side": position["side"],
                        "net_price_units": str(pnl),
                        "exit_reason": "STOP" if stopped else "TARGET",
                    }
                )
                position = None
            continue
        known = bars[:i]  # signal at prior close, entry at next open.
        context = aggregate_bars(known, 3600, b.time)
        signal = evaluate(known, context)
        if signal and Decimal(signal["entry_low"]) <= b.open <= Decimal(signal["entry_high"]):
            position = {
                "entry": b.open,
                "stop": Decimal(signal["stop"]),
                "target": Decimal(signal["target"]),
                "time": b.time,
                "side": signal["side"],
            }
    pnls = [Decimal(t["net_price_units"]) for t in trades]
    wins, losses = (
        sum((p for p in pnls if p > 0), Decimal(0)),
        -sum((p for p in pnls if p < 0), Decimal(0)),
    )
    equity, peak, dd = Decimal(0), Decimal(0), Decimal(0)
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        dd = max(dd, peak - equity)
    return {
        "label": request.label,
        "symbol": request.symbol,
        "source": "USER_HISTORICAL_IMPORT",
        "status": "RESEARCH_ONLY",
        "strategy": VERSION,
        "bar_count": len(bars),
        "trades": trades,
        "open_position": bool(position),
        "trade_count": len(trades),
        "net_price_units": str(sum(pnls)),
        "expectancy_price_units": str(sum(pnls) / len(pnls)) if pnls else None,
        "profit_factor": str(wins / losses) if losses else None,
        "max_drawdown_price_units": str(dd),
        "limitations": "OHLC conservative replay; price-unit costs, no tick path, latency, swap or broker fill simulation. Not a production backtest approval.",
    }
