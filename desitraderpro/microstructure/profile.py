import math
from collections import deque
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from .vwap import calendar_windows


def price_level(price, tick_size, ticks_per_level=1):
    step = Decimal(str(tick_size)) * ticks_per_level
    if step <= 0:
        raise ValueError('Broker tick size is required')
    return int((Decimal(str(price)) / step).to_integral_value(rounding=ROUND_FLOOR))


def value_area(values, fraction=.70, ordered_keys=None):
    """Contiguous expansion from modal bin; equal sides are included together."""
    keys = ordered_keys if ordered_keys is not None else sorted(k for k, v in values.items() if v > 0)
    if not keys:
        return {'poc': None, 'vah': None, 'val': None, 'total': 0}
    counts = [values[k] for k in keys]
    left = right = counts.index(max(counts))
    poc = keys[left]
    mass, total = counts[left], sum(counts)
    target, last = total * fraction, len(keys) - 1
    while mass < target and (left > 0 or right < last):
        below = counts[left - 1] if left > 0 else -1
        above = counts[right + 1] if right < last else -1
        if below >= above and left > 0:
            left -= 1
            mass += counts[left]
        if above >= below and right < last:
            right += 1
            mass += counts[right]
    return {'poc': poc, 'vah': keys[right], 'val': keys[left], 'total': total,
            'included_fraction': mass / total}


class Profile:
    def __init__(self, config, tick_size, start=0):
        self.config, self.tick_size, self.start = config, tick_size, start
        self.step = float(Decimal(str(tick_size)) * config.ticks_per_level)
        self.volume = {}
        self.tpo = {}
        self.last_tpo = {}
        self.ib_high = self.ib_low = None
        self.first_ms = self.last_ms = None
        self.rejected_levels = 0

    def add(self, price, weight, stamp_ms):
        if not math.isfinite(price) or not math.isfinite(weight) or price <= 0 or weight <= 0:
            raise ValueError('Invalid profile observation')
        level = price_level(price, self.tick_size, self.config.ticks_per_level)
        if level not in self.volume and len(self.volume) >= self.config.max_levels:
            self.rejected_levels += 1
            return
        if self.first_ms is None:
            self.first_ms = stamp_ms
        self.last_ms = stamp_ms
        self.volume[level] = self.volume.get(level, 0) + weight
        bracket = int((stamp_ms / 1000 - self.start) // (self.config.tpo_minutes * 60))
        if self.last_tpo.get(level) != bracket:
            self.tpo[level] = self.tpo.get(level, 0) + 1
            self.last_tpo[level] = bracket
        if self.start <= stamp_ms / 1000 < self.start + self.config.initial_balance_minutes * 60:
            self.ib_high = price if self.ib_high is None else max(self.ib_high, price)
            self.ib_low = price if self.ib_low is None else min(self.ib_low, price)

    def snapshot(self):
        if not self.volume:
            return {'available': False, 'levels': []}
        keys = sorted(self.volume)
        va, tpo_va = value_area(self.volume, self.config.value_area, keys), value_area(self.tpo, self.config.value_area, keys)
        def prices(zone):
            return {k: v * self.step if k in ('poc', 'vah', 'val') and v is not None else v for k, v in zone.items()}
        mean = sum(self.volume.values()) / len(keys)
        high_nodes, low_nodes = [], []
        counts = [self.volume[k] for k in keys]
        last = len(keys) - 1
        high_cut, low_cut = mean * 1.5, mean * .5
        for i, level in enumerate(keys):
            volume = counts[i]
            if last and volume >= high_cut and (i == 0 or volume >= counts[i-1]) and (i == last or volume >= counts[i+1]):
                high_nodes.append(level * self.step)
            if last and volume <= low_cut and (i == 0 or volume <= counts[i-1]) and (i == last or volume <= counts[i+1]):
                low_nodes.append(level * self.step)
        low_tail = []
        for level in keys:
            if self.tpo[level] != 1:
                break
            low_tail.append(level)
        high_tail = []
        for level in reversed(keys):
            if self.tpo[level] != 1:
                break
            high_tail.append(level)
        edges = set(low_tail + high_tail)
        return {'available': True, 'start_utc': self.start, 'first_ms': self.first_ms,
                'last_ms': self.last_ms, 'step': self.step, 'volume': prices(va), 'tpo': prices(tpo_va),
                'levels': [{'price': k * self.step, 'volume': self.volume[k], 'tpo': self.tpo[k]} for k in keys],
                'hvn': high_nodes, 'lvn': low_nodes,
                'single_prints': [k * self.step for k in keys if self.tpo[k] == 1 and k not in edges],
                'poor_high': self.tpo[keys[-1]] >= 2, 'poor_low': self.tpo[keys[0]] >= 2,
                'excess_high': len(high_tail) >= 2 and len(high_tail) < len(keys),
                'excess_low': len(low_tail) >= 2 and len(low_tail) < len(keys),
                'initial_balance': {'high': self.ib_high, 'low': self.ib_low,
                    'coverage_complete': self.first_ms <= self.start * 1000 + 1000 and self.last_ms >= (self.start + self.config.initial_balance_minutes * 60) * 1000},
                'rejected_levels': self.rejected_levels,
                'coverage': 'OBSERVED_PRICE_LEVELS_ONLY', 'method': 'poc_contiguous_tie_expand_v1'}


class ProfileEngine:
    def __init__(self, config, tick_size):
        self.config, self.tick_size = config, tick_size
        self.windows = {}
        self.completed: deque[dict[str, Any]] = deque(maxlen=32)
        self.unpersisted_overflows = 0

    def add(self, price, weight, stamp_ms):
        for name, start in calendar_windows(stamp_ms / 1000, self.config).items():
            if name.startswith('anchor:') or stamp_ms < start * 1000:
                continue
            if name not in self.windows or self.windows[name].start != start:
                if name in self.windows:
                    if len(self.completed) == self.completed.maxlen:
                        self.unpersisted_overflows += 1
                    self.completed.append({'period': name, **self.windows[name].snapshot()})
                self.windows[name] = Profile(self.config, self.tick_size, start)
            self.windows[name].add(price, weight, stamp_ms)

    def snapshot(self):
        return {name: profile.snapshot() for name, profile in self.windows.items()}

    def fixed_range(self, observations, start_ms, end_ms):
        if start_ms >= end_ms:
            raise ValueError('Range start must precede end')
        profile = Profile(self.config, self.tick_size, start_ms // 1000)
        for price, weight, stamp_ms in observations:
            if start_ms <= stamp_ms <= end_ms:
                profile.add(price, weight, stamp_ms)
        return {**profile.snapshot(), 'requested_start_ms': start_ms, 'requested_end_ms': end_ms,
                'coverage': 'RETAINED_OBSERVATIONS_ONLY'}
