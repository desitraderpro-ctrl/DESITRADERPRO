from collections import Counter, deque
from decimal import Decimal

from .models import Tick

TIMEFRAMES = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


class TickPipeline:
    def __init__(self, capacity=10000):
        self.buffer: deque[Tick] = deque(maxlen=capacity)
        self.last = {}
        self.counters: Counter[str] = Counter()
        self.bars = {}

    def ingest(self, tick: Tick, expected_account, expected_session, allowed, now_ms):
        reason = None
        key = (tick.account_id, tick.session_id, tick.symbol)
        prior = self.last.get(key)
        if tick.account_id != expected_account or tick.session_id != expected_session:
            reason = "wrong_identity"
        elif tick.symbol not in allowed:
            reason = "unmapped_symbol"
        elif tick.ask < tick.bid:
            reason = "crossed_quote"
        elif tick.time_msc > now_ms + 1000:
            reason = "clock_skew"
        elif now_ms - tick.time_msc > 5000:
            reason = "stale"
        elif prior and (tick.sequence <= prior[0] or tick.time_msc < prior[1]):
            reason = "duplicate_or_out_of_order"
        if reason:
            self.counters[reason] += 1
            return False
        if len(self.buffer) == self.buffer.maxlen:
            self.counters["evicted"] += 1
        self.last[key] = (tick.sequence, tick.time_msc)
        self.buffer.append(tick)
        self.counters["accepted"] += 1
        return True

    def aggregate(self, tick: Tick, timeframe):
        interval = TIMEFRAMES[timeframe]
        bucket = tick.time_msc // 1000 // interval * interval
        key = (tick.account_id, tick.symbol, timeframe)
        bar = self.bars.get(key)
        closed = None
        if not bar or bar["time"] != bucket:
            closed = bar
            bar = {
                "time": bucket,
                "open": tick.bid,
                "high": tick.bid,
                "low": tick.bid,
                "close": tick.bid,
                "tick_volume": 0,
                "real_volume": None,
                "account_id": tick.account_id,
                "symbol": tick.symbol,
                "source": tick.source,
                "provenance": "DERIVED",
                "method": "bid_ohlc_utc_v1",
            }
            self.bars[key] = bar
        bar["high"] = max(bar["high"], tick.bid)
        bar["low"] = min(bar["low"], tick.bid)
        bar["close"] = tick.bid
        bar["tick_volume"] += 1
        return closed


def vwap(bars, real_volume=False):
    volume_key = "real_volume" if real_volume else "tick_volume"
    values = [
        (Decimal(str(b["high"])) + Decimal(str(b["low"])) + Decimal(str(b["close"]))) / 3
        for b in bars
    ]
    volumes = [b.get(volume_key) for b in bars]
    if any(v is None for v in volumes):
        return {"status": "UNAVAILABLE", "reason": "Required volume source is missing"}
    weights = [Decimal(str(v)) for v in volumes]
    if not sum(weights):
        return {"status": "UNAVAILABLE", "reason": "No positive volume"}
    return {
        "status": "DERIVED",
        "value": str(sum(p * v for p, v in zip(values, weights)) / sum(weights)),
        "method": "real_volume_vwap_v1" if real_volume else "tick_volume_weighted_proxy_v1",
        "source": "broker_real_volume" if real_volume else "broker_tick_count",
    }
