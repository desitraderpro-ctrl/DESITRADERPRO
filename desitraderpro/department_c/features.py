"""Shared calculations on observed broker data, including a forming candle."""
from collections import deque
from math import sqrt
from statistics import mean, pstdev
from typing import Any

from .adapters import number


def clip(value, bound=1):
    return max(-bound, min(bound, value))


def sign(value):
    return 1 if value > 0 else -1 if value < 0 else 0


def ema(values, period):
    result = values[0]
    for value in values[1:]:
        result += 2/(period+1)*(value-result)
    return result


class MarketBuffer:
    def __init__(self):
        self.ticks: deque[dict[str, Any]] = deque(maxlen=50000)
        self.bars: dict[str, dict[int, dict[str, Any]]] = {tf: {} for tf in ("M1", "M5", "M15")}
        self.pairs: deque[tuple[int, float, float]] = deque(maxlen=3600)
        self.identity = None
        self.binance_session = None
        self.regressions = 0
        self.last_regression_at_ms = 0
        self.last_pair_bucket = None

    def tick(self, tick):
        identity = tick["account_id"], tick["session_id"]
        if self.identity != identity:
            self.ticks.clear()
            self.pairs.clear()
            self.bars = {tf: {} for tf in self.bars}
            self.last_pair_bucket = None
            self.identity = identity
        if self.ticks and tick["timestamp_ms"] < self.ticks[-1]["timestamp_ms"]:
            self.regressions += 1
            self.last_regression_at_ms = tick.get("received_at_ms", tick["timestamp_ms"])
            return False
        if self.ticks and (tick["timestamp_ms"], tick.get("sequence"), tick["bid"], tick["ask"]) == (
            self.ticks[-1]["timestamp_ms"], self.ticks[-1].get("sequence"),
            self.ticks[-1]["bid"], self.ticks[-1]["ask"]
        ):
            return False
        self.ticks.append(tick)
        for tf, seconds in (("M1", 60), ("M5", 300), ("M15", 900)):
            stamp = tick["timestamp_ms"]//(seconds*1000)*seconds
            bar = self.bars[tf].setdefault(stamp, {"time": stamp,
                "open": tick["price"], "high": tick["price"], "low": tick["price"],
                "close": tick["price"], "tick_volume": None, "real_volume": None,
                "origin": "DEPARTMENT_C_LIVE_PRICE_OBSERVATIONS", "partial": True})
            bar.update(high=max(bar["high"], tick["price"]), low=min(bar["low"], tick["price"]),
                       close=tick["price"], partial=True)
            if len(self.bars[tf]) > 2000:
                del self.bars[tf][min(self.bars[tf])]
        return True

    def import_bars(self, payload):
        tf = payload.get("timeframe")
        if tf not in self.bars or payload.get("time_basis") != "UTC":
            return 0
        if payload.get("source") != "MT5_BROKER_OHLC" or payload.get("provenance") != "ACTUAL":
            return 0
        count = 0
        now = self.ticks[-1]["timestamp_ms"]//1000 if self.ticks else None
        for raw in payload.get("bars", [])[-1000:]:
            values = {k: number(raw.get(k)) for k in ("open", "high", "low", "close")}
            stamp = raw.get("time")
            if (not isinstance(stamp, int) or (now and stamp > now)
                    or any(v is None or v <= 0 for v in values.values())):
                continue
            if not values["low"] <= min(values["open"], values["close"]) <= max(
                values["open"], values["close"]
            ) <= values["high"]:
                continue
            existing = self.bars[tf].get(stamp)
            interval = {"M1": 60, "M5": 300, "M15": 900}[tf]
            current = {**raw, **values, "origin": "MT5_TERMINAL_AVAILABLE_HISTORY",
                "partial": bool(now is not None and stamp//interval == now//interval)}
            # A polling snapshot must not undo the newer forming-candle quote.
            if existing and self.ticks and stamp == max(self.bars[tf]):
                current.update(high=max(current["high"], existing["high"]),
                    low=min(current["low"], existing["low"]), close=existing["close"])
            self.bars[tf][stamp] = current
            count += 1
        return count

    def synchronize(self, source, config, now):
        result: dict[str, Any] = {"available": False, "status": "WARMING", "pairs": 0,
                  "rolling_basis": None, "basis_deviation": None, "correlation": None,
                  "mapping_beta": None, "relative_volatility": None,
                  "reason": "WAITING_FOR_MT5_QUOTE", "reference_transport": source.get("transport")}
        if not self.ticks:
            return result
        tick = self.ticks[-1]
        if self.binance_session != source.get("session_id"):
            self.pairs.clear()
            self.last_pair_bucket = None
            self.binance_session = source.get("session_id")
        price, stamp = source.get("price"), source.get("timestamp_ms")
        result.update(mt5_price=tick["price"], mt5_age_ms=now-tick["timestamp_ms"])
        if not source.get("connected") or source.get("market_source") != "binance_futures" or source.get("source_symbol") != "XAUUSDT":
            result.update(reason="WAITING_FOR_BINANCE_XAUUSDT", pairs=len(self.pairs))
            return result
        if not price or not isinstance(stamp, int):
            result.update(reason="WAITING_FOR_BINANCE_TRADE", pairs=len(self.pairs))
            return result
        result.update(binance_price=price, basis=tick["price"]-price, binance_age_ms=now-stamp,
                      synchronization_delay_ms=abs(tick["timestamp_ms"]-stamp))
        if not -config.max_clock_lead_ms <= result["mt5_age_ms"] <= config.max_feed_age_ms:
            problem = "MT5_QUOTE_AGE"
        elif not -config.max_clock_lead_ms <= result["binance_age_ms"] <= config.max_feed_age_ms:
            problem = "BINANCE_REFERENCE_AGE"
        elif result["synchronization_delay_ms"] > config.max_alignment_ms:
            problem = "TIMESTAMP_DIFFERENCE"
        else:
            problem = ""
        fresh = not problem
        bucket = tick["timestamp_ms"]//1000
        if fresh and bucket != self.last_pair_bucket:
            self.pairs.append((max(stamp, tick["timestamp_ms"]), tick["price"], price))
            self.last_pair_bucket = bucket
        while self.pairs and now-self.pairs[0][0] > config.rolling_seconds*1000:
            self.pairs.popleft()
        pairs = list(self.pairs)
        result.update(pairs=len(pairs), reason=problem or "COLLECTING_ALIGNED_SAMPLES")
        if len(pairs) < config.min_sync_pairs:
            return result
        span = (pairs[-1][0]-pairs[0][0])/1000
        basis = [m-b for _, m, b in pairs]
        deviation = pstdev(basis)
        mt = [pairs[i][1]/pairs[i-1][1]-1 for i in range(1, len(pairs))]
        bn = [pairs[i][2]/pairs[i-1][2]-1 for i in range(1, len(pairs))]
        vx, vy = pstdev(bn), pstdev(mt)
        mean_bn, mean_mt = mean(bn), mean(mt)
        cov = mean((x-mean_bn)*(y-mean_mt) for x, y in zip(bn, mt))
        correlation = cov/(vx*vy) if vx > 1e-12 and vy > 1e-12 else None
        live_basis = tick["price"]-price
        result.update(rolling_basis=mean(basis), basis_deviation=live_basis-mean(basis),
            basis_z=(live_basis-mean(basis))/max(deviation, .01),
            basis_change=live_basis-basis[0], span_seconds=span,
            mt5_return=pairs[-1][1]/pairs[0][1]-1,
            binance_return=pairs[-1][2]/pairs[0][2]-1,
            relative_movement=(pairs[-1][1]/pairs[0][1]-pairs[-1][2]/pairs[0][2]),
            correlation=correlation, mapping_beta=cov/(vx*vx) if vx > 1e-12 else None,
            relative_volatility=vy/vx if vx > 1e-12 else None)
        reason = (problem or ("COLLECTING_ALIGNED_SAMPLES" if span < config.min_sync_span_seconds else
                  "LOW_RETURN_CORRELATION" if correlation is None or correlation < config.min_correlation else
                  "PRICE_BASIS_OUTLIER" if abs(result["basis_z"]) > config.max_basis_z else ""))
        result["reason"] = reason
        result["available"] = not reason
        result["status"] = "NORMAL" if result["available"] else "POOR_SYNCHRONIZATION"
        return result

    def technical(self):
        output: dict[str, Any] = {"available": False, "timeframes": {}, "tick_count": len(self.ticks)}
        if not self.ticks:
            return output
        for tf in self.bars:
            bars = [self.bars[tf][t] for t in sorted(self.bars[tf])
                    if t*1000 <= self.ticks[-1]["timestamp_ms"]][-150:]
            if len(bars) < 20:
                output["timeframes"][tf] = {"available": False, "bars": len(bars)}
                continue
            seconds = {"M1": 60, "M5": 300, "M15": 900}[tf]
            if bars[-1]["time"]-bars[-2]["time"] > seconds*2:
                output["timeframes"][tf] = {"available": False, "bars": len(bars), "reason": "Recent broker bar gap"}
                continue
            closes = [b["close"] for b in bars]
            tr = [max(bars[i]["high"]-bars[i]["low"], abs(bars[i]["high"]-closes[i-1]),
                      abs(bars[i]["low"]-closes[i-1])) for i in range(1, len(bars))]
            atr = mean(tr[-14:])
            fast, slow = ema(closes, 8), ema(closes, 21)
            slope = fast-ema(closes[:-1], 8)
            changes = [closes[i]-closes[i-1] for i in range(len(closes)-14, len(closes))]
            gain, loss = mean(max(0, c) for c in changes), mean(max(0, -c) for c in changes)
            rsi = 100 if loss == 0 and gain else 50 if loss == gain == 0 else 100-100/(1+gain/loss)
            current = bars[-1]
            extent = max(current["high"]-current["low"], 1e-9)
            body = current["close"]-current["open"]
            resistance, support = max(b["high"] for b in bars[-21:-1]), min(b["low"] for b in bars[-21:-1])
            sweep = 1 if current["low"] < support and current["close"] > support else (
                -1 if current["high"] > resistance and current["close"] < resistance else 0)
            breakout = 1 if current["close"] > resistance and body > .3*atr else (
                -1 if current["close"] < support and body < -.3*atr else 0)
            swings_hi, swings_lo = [], []
            closed = bars[:-1]
            for i in range(2, len(closed)-2):
                if closed[i]["high"] == max(b["high"] for b in closed[i-2:i+3]):
                    swings_hi.append(closed[i]["high"])
                if closed[i]["low"] == min(b["low"] for b in closed[i-2:i+3]):
                    swings_lo.append(closed[i]["low"])
            structure = 0
            if len(swings_hi) >= 2 and len(swings_lo) >= 2:
                structure = 1 if swings_hi[-1] > swings_hi[-2] and swings_lo[-1] > swings_lo[-2] else (
                    -1 if swings_hi[-1] < swings_hi[-2] and swings_lo[-1] < swings_lo[-2] else 0)
            bos = 1 if swings_hi and current["close"] > swings_hi[-1] else (
                -1 if swings_lo and current["close"] < swings_lo[-1] else 0)
            total_volume = sum(b.get("tick_volume") or 0 for b in bars[-20:])
            vwap = sum((b["high"]+b["low"]+b["close"])/3*(b.get("tick_volume") or 0)
                       for b in bars[-20:])/total_volume if total_volume else None
            output["timeframes"][tf] = {"available": True, "bars": len(bars), "atr": atr,
                "ema8": fast, "ema21": slow, "ema_slope": slope, "rsi": rsi,
                "momentum": clip((fast-slow)/max(atr, 1e-9)), "structure": structure,
                "bos": bos, "choch": bos if structure and bos == -structure else 0,
                "support": support, "resistance": resistance, "sweep": sweep, "breakout": breakout,
                "body_ratio": body/extent, "body": body, "range": extent,
                "upper_wick": current["high"]-max(current["open"], current["close"]),
                "lower_wick": min(current["open"], current["close"])-current["low"],
                "vwap": vwap, "vwap_classification": "BROKER_TICK_VOLUME_WEIGHTED_ESTIMATE" if vwap else "UNAVAILABLE",
                "range_expansion": extent/max(mean(tr[-20:]), 1e-9),
                "observed_bar_time": current["time"], "partial_bar": current.get("partial", False),
                "stop_low": min(b["low"] for b in bars[-6:]),
                "stop_high": max(b["high"] for b in bars[-6:]),
                "consecutive_direction": sum(sign(b["close"]-b["open"]) for b in bars[-3:]),
                "equal_highs": sum(abs(b["high"]-resistance) <= .1*atr for b in bars[-21:-1]) >= 2,
                "equal_lows": sum(abs(b["low"]-support) <= .1*atr for b in bars[-21:-1]) >= 2,
                "failed_breakout": bool((current["high"] > resistance and current["close"] < resistance)
                    or (current["low"] < support and current["close"] > support)),
                "retest": bool((bars[-2]["close"] > resistance and current["low"] <= resistance < current["close"])
                    or (bars[-2]["close"] < support and current["high"] >= support > current["close"])),
                "micro_pullback": bool(sign(body) == sign(fast-slow) and sign(bars[-2]["close"]-bars[-2]["open"]) == -sign(body)),
                "price_acceptance": sum(b["close"] > fast for b in bars[-3:]) if fast > slow else sum(b["close"] < fast for b in bars[-3:]),
                "momentum_divergence": sign(closes[-1]-closes[-6]) != sign(slope)}
        m1 = output["timeframes"].get("M1", {})
        output["available"] = bool(m1.get("available") and m1.get("atr", 0) > 0)
        ticks = list(self.ticks)
        def change(seconds):
            old = next((t for t in reversed(ticks) if t["timestamp_ms"] <= ticks[-1]["timestamp_ms"]-seconds*1000), None)
            return ticks[-1]["price"]-old["price"] if old else None
        output.update(change_5s=change(5), change_15s=change(15), change_30s=change(30),
            observed_span_seconds=(ticks[-1]["timestamp_ms"]-ticks[0]["timestamp_ms"])/1000,
            jump=abs(ticks[-1]["price"]-ticks[-2]["price"]) if len(ticks) > 1 else 0)
        return output

    def movement_variation(self, window_seconds=180, gap_ms=2500):
        """Observed one-second price variation, never a probability or fitted model."""
        samples: dict[int, dict[str, Any]] = {}
        if not self.ticks:
            return {"available": False, "reason": "No collected MT5 prices"}
        cutoff = self.ticks[-1]["timestamp_ms"]-window_seconds*1000
        for tick in reversed(self.ticks):
            if tick["timestamp_ms"] < cutoff:
                break
            samples.setdefault(tick["timestamp_ms"]//1000, tick)
        rows = [samples[key] for key in sorted(samples)]
        if len(rows) < 21:
            return {"available": False, "samples": len(rows), "reason": "Collect at least 20 one-second MT5 changes"}
        intervals = [(right["timestamp_ms"]-left["timestamp_ms"])/1000
                     for left, right in zip(rows, rows[1:])]
        if any(not 0 < interval <= gap_ms/1000 for interval in intervals):
            return {"available": False, "samples": len(rows), "reason": "Gap in collected MT5 price variation"}
        increments = [(right["price"]-left["price"])/sqrt(interval)
                      for left, right, interval in zip(rows, rows[1:], intervals)]
        return {"available": True, "samples": len(increments),
                "price_variation_per_sqrt_second": pstdev(increments),
                "span_seconds": (rows[-1]["timestamp_ms"]-rows[0]["timestamp_ms"])/1000,
                "method": "OBSERVED_MT5_ONE_SECOND_VARIATION_PROXY", "probability": None}
