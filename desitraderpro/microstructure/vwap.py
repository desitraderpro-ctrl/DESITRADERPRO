import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def calendar_windows(stamp, config):
    """UTC start times for local civil sessions; DST boundaries use calendar arithmetic."""
    zone = ZoneInfo(config.timezone)
    local = datetime.fromtimestamp(stamp, zone)
    hour, minute = map(int, config.session_start.split(':'))
    session = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if local < session:
        session -= timedelta(days=1)
    day = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    return {'session': int(session.timestamp()), 'daily': int(day.timestamp()),
            'weekly': int(week.timestamp()), 'monthly': int(month.timestamp()),
            'composite': 0, **{f'anchor:{a}': a for a in config.anchors}}


class WeightedMoments:
    """Weighted population variance with O(1) weighted Welford updates."""

    def __init__(self):
        self.weight = self.mean = self.m2 = 0.0
        self.count = 0
        self.first_ms = self.last_ms = None
        self.last_price = None
        self.slope = 0.0
        self.cross = None

    def add(self, price, weight, stamp_ms):
        if not all(math.isfinite(v) for v in (price, weight)) or price <= 0 or weight <= 0:
            raise ValueError('Positive finite price and volume required')
        previous_mean, previous_price = self.mean, self.last_price
        previous_ms = self.last_ms
        total = self.weight + weight
        delta = price - self.mean
        self.mean += delta * weight / total
        self.m2 += weight * delta * (price - self.mean)
        self.weight = total
        self.count += 1
        if self.first_ms is None:
            self.first_ms = stamp_ms
        self.cross = None
        if previous_price is not None and self.count > 2:
            if previous_price <= previous_mean and price > self.mean:
                self.cross = 'ABOVE'
            elif previous_price >= previous_mean and price < self.mean:
                self.cross = 'BELOW'
        if previous_ms is not None and stamp_ms > previous_ms:
            self.slope = (self.mean - previous_mean) / ((stamp_ms - previous_ms) / 60000)
        self.last_ms, self.last_price = stamp_ms, price

    def snapshot(self):
        if not self.weight:
            return {'available': False}
        assert self.last_price is not None
        variance = max(0, self.m2 / self.weight)
        deviation = math.sqrt(variance)
        return {'available': True, 'vwap': self.mean, 'variance': variance, 'stddev': deviation,
                'bands': {str(n): self.mean + n * deviation for n in (-3, -2, -1, 1, 2, 3)},
                'slope_per_minute': self.slope, 'distance': self.last_price - self.mean,
                'distance_stddev': (self.last_price - self.mean) / deviation if deviation else None,
                'cross': self.cross, 'weight': self.weight, 'observations': self.count,
                'first_ms': self.first_ms, 'last_ms': self.last_ms}


class VWAPEngine:
    def __init__(self, config):
        self.config = config
        self.windows = {}

    def add(self, price, weight, stamp_ms):
        for name, start in calendar_windows(stamp_ms / 1000, self.config).items():
            if name == 'monthly' or stamp_ms < start * 1000:
                continue
            if name not in self.windows or self.windows[name][0] != start:
                self.windows[name] = (start, WeightedMoments())
            self.windows[name][1].add(price, weight, stamp_ms)

    def snapshot(self):
        return {name: {'start_utc': start, **moments.snapshot(),
                       'coverage': 'OBSERVED_SINCE_CONNECTION_OR_CONFIG_CHANGE'}
                for name, (start, moments) in self.windows.items()}
