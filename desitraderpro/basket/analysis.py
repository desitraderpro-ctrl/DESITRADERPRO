"""Explainable indicators over ordered, closed candles only; no fitted model."""

import math
from typing import Any

from ..models import Bar


def ema(values: list[float], period: int) -> list[float]:
    out = [values[0]]
    alpha = 2 / (period + 1)
    for value in values[1:]:
        out.append(value * alpha + out[-1] * (1 - alpha))
    return out


class MarketConditionAnalyzer:
    def analyze(
        self, bars: list[Bar], spread_points: float = 0, max_spread: float = 30
    ) -> dict[str, Any]:
        if len(bars) < 220:
            return {"regime": "NO_TRADE", "reason": "220 closed bars required"}
        if any(a.time >= b.time for a, b in zip(bars, bars[1:])):
            raise ValueError("Candles must have unique ascending timestamps")
        closes = [float(b.close) for b in bars]
        highs, lows = [float(b.high) for b in bars], [float(b.low) for b in bars]
        if not all(math.isfinite(v) and v > 0 for v in closes + highs + lows):
            raise ValueError("Finite positive OHLC required")
        avgs = {n: ema(closes, n)[-1] for n in (9, 21, 50, 200)}
        changes = [b - a for a, b in zip(closes, closes[1:])]
        gain, loss = sum(max(v, 0) for v in changes[-14:]), sum(max(-v, 0) for v in changes[-14:])
        rsi = 100 * gain / (gain + loss) if gain + loss else 50
        fast, slow = ema(closes, 12), ema(closes, 26)
        macd = [a - b for a, b in zip(fast, slow)]
        histogram = macd[-1] - ema(macd, 9)[-1]
        range14 = max(highs[-14:]) - min(lows[-14:])
        stochastic = 100 * (closes[-1] - min(lows[-14:])) / range14 if range14 else 50
        ranges = [
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            for i in range(1, len(bars))
        ]
        atr, prior_atr = sum(ranges[-14:]) / 14, sum(ranges[-42:-14]) / 28
        volatility_ratio = atr / prior_atr if prior_atr else 0
        volumes = [
            float(b.real_volume if b.real_volume is not None else b.tick_volume) for b in bars
        ]
        short, long = sum(volumes[-5:]) / 5, sum(volumes[-20:]) / 20
        volume_ratio = short / long if long else 0
        # Structure is confirmed by a two-bar right-hand window available at decision time.
        swing_hi, swing_lo = [], []
        for i in range(2, len(bars) - 2):
            if highs[i] > max(highs[i - 2 : i]) and highs[i] >= max(highs[i + 1 : i + 3]):
                swing_hi.append(highs[i])
            if lows[i] < min(lows[i - 2 : i]) and lows[i] <= min(lows[i + 1 : i + 3]):
                swing_lo.append(lows[i])
        hh = len(swing_hi) >= 2 and swing_hi[-1] > swing_hi[-2]
        hl = len(swing_lo) >= 2 and swing_lo[-1] > swing_lo[-2]
        lh = len(swing_hi) >= 2 and swing_hi[-1] < swing_hi[-2]
        ll = len(swing_lo) >= 2 and swing_lo[-1] < swing_lo[-2]
        up = avgs[9] > avgs[21] > avgs[50] > avgs[200]
        down = avgs[9] < avgs[21] < avgs[50] < avgs[200]
        regime = "SIDEWAYS"
        if spread_points > max_spread or atr <= 0:
            regime = "NO_TRADE"
        elif volatility_ratio > 2:
            regime = "HIGH_VOLATILITY"
        elif volatility_ratio < 0.5:
            regime = "LOW_VOLATILITY"
        elif up:
            regime = (
                "STRONG_BULLISH" if hh and hl and histogram > 0 and rsi >= 50 else "WEAK_BULLISH"
            )
        elif down:
            regime = (
                "STRONG_BEARISH" if lh and ll and histogram < 0 and rsi <= 50 else "WEAK_BEARISH"
            )
        support, resistance = min(lows[-21:-1]), max(highs[-21:-1])
        return {
            "regime": regime,
            "as_of": bars[-1].time,
            "close": closes[-1],
            "ema": avgs,
            "rsi": rsi,
            "macd": macd[-1],
            "macd_histogram": histogram,
            "stochastic": stochastic,
            "atr": atr,
            "volatility_ratio": volatility_ratio,
            "volume_ratio": volume_ratio,
            "volume_oscillator": (volume_ratio - 1) * 100,
            "higher_highs": hh,
            "higher_lows": hl,
            "lower_highs": lh,
            "lower_lows": ll,
            "support": support,
            "resistance": resistance,
            "breakout_buy": closes[-1] > resistance,
            "breakout_sell": closes[-1] < support,
            "pullback_buy": lows[-1] <= avgs[21] < closes[-1],
            "pullback_sell": highs[-1] >= avgs[21] > closes[-1],
            "spread_points": spread_points,
            "source": "CLOSED_BAR_DETERMINISTIC_V1",
        }


class AIDecisionEngine:
    def decide(
        self, market: dict[str, Any], strategy: str, side: str | None = None, layering: bool = False
    ) -> dict[str, Any]:
        regime = market["regime"]
        if regime in ("NO_TRADE", "HIGH_VOLATILITY", "LOW_VOLATILITY"):
            return {"allowed": False, "reasons": [regime]}
        bullish = regime == "STRONG_BULLISH"
        bearish = regime == "STRONG_BEARISH"
        direction = side or ("BUY" if bullish else "SELL" if bearish else "BUY")
        trend = bullish if direction == "BUY" else bearish
        structure = (
            market["higher_highs"] and market["higher_lows"]
            if direction == "BUY"
            else market["lower_highs"] and market["lower_lows"]
        )
        momentum = (
            market["macd_histogram"] > 0 if direction == "BUY" else market["macd_histogram"] < 0
        )
        if strategy == "MEAN_REVERSION" and not layering:
            direction = side or ("BUY" if market["rsi"] < 30 else "SELL")
            setup = regime == "SIDEWAYS" and (
                market["rsi"] < 30 and market["stochastic"] < 20
                if direction == "BUY"
                else market["rsi"] > 70 and market["stochastic"] > 80
            )
        elif strategy == "PULLBACK":
            setup = trend and market["pullback_buy" if direction == "BUY" else "pullback_sell"]
        elif strategy == "BREAKOUT":
            setup = trend and market["breakout_buy" if direction == "BUY" else "breakout_sell"]
        else:
            setup = trend and structure and momentum
        checks = {
            "STRATEGY_SETUP": bool(setup),
            "VOLUME_CONFIRMATION": market["volume_ratio"] >= 0.8,
            "VOLATILITY_CONFIRMATION": 0.5 <= market["volatility_ratio"] <= 2,
        }
        if layering:
            checks.update(
                TREND_CONFIRMATION=trend,
                STRUCTURE_CONFIRMATION=structure,
                MOMENTUM_CONFIRMATION=momentum,
            )
        return {
            "allowed": all(checks.values()),
            "side": direction,
            "reasons": [k for k, passed in checks.items() if not passed],
            "checks": checks,
            "regime": regime,
        }
