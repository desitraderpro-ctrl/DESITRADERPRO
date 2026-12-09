import math
from collections import deque
from typing import Any

from .profile import price_level, value_area
from .vwap import calendar_windows


def executed_trade(tick, infer_side=False):
    """MT5 quote updates, snapshots and old frames never become executed trades."""
    flags = tick.get('flags')
    if tick.get('source') not in ('MT5_MQL5_ON_TICK', 'MT5_MQL5_COPY_TICKS', 'MT5_PYTHON_COPY_TICKS', 'HISTORICAL_REPLAY'):
        return None
    if flags is None or not int(flags) & (8 | 16):
        return None
    price = float(tick.get('last') or 0)
    volume = float(tick.get('volume_real') or tick.get('volume') or 0)
    if not math.isfinite(price) or not math.isfinite(volume) or min(price, volume) <= 0:
        return None
    side, method = 'UNKNOWN', 'UNAVAILABLE'
    buy, sell = bool(int(flags) & 32), bool(int(flags) & 64)
    if buy != sell:
        side, method = ('BUY' if buy else 'SELL'), 'PROVIDER_FLAGS'
    elif infer_side and not (buy and sell):
        bid, ask = float(tick.get('bid') or 0), float(tick.get('ask') or 0)
        if ask > bid > 0 and price >= ask:
            side, method = 'BUY', 'QUOTE_RULE_ESTIMATED'
        elif ask > bid > 0 and price <= bid:
            side, method = 'SELL', 'QUOTE_RULE_ESTIMATED'
    return {'time_msc': tick['time_msc'], 'price': price, 'volume': volume,
            'side': side, 'side_method': method, 'source': tick['source'],
            'quality': 'ESTIMATED' if method == 'QUOTE_RULE_ESTIMATED' else 'ACTUAL'}


class BookEngine:
    def __init__(self, config):
        self.config = config
        self.status = 'NOT CONFIGURED'
        self.reason: str | None = 'Waiting for measured DOM capability'
        self.levels = {}
        self.history: deque[dict[str, Any]] = deque(maxlen=240)
        self.series: deque[dict[str, Any]] = deque(maxlen=1200)
        self.changes: deque[dict[str, Any]] = deque(maxlen=100)
        self.last_ms = None
        self.replenishments = 0
        self.last_sequence = 0
        self.session = None
        self.source = 'MT5_MQL5_MARKET_BOOK'
        self.coverage = None
        self.provenance = None
        self.symbol = None
        self.rejected = 0
        self.received = 0

    def add(self, payload, session):
        reset = self.session != session or self.source != payload.get('source', 'MT5_MQL5_MARKET_BOOK')
        try:
            sequence, stamp = int(payload['sequence']), int(payload['time_msc'])
            if sequence < 1 or stamp <= 0:
                raise ValueError('INVALID_DEPTH_TIMESTAMP_OR_SEQUENCE')
            if not reset and (sequence <= self.last_sequence or self.last_ms is not None and stamp < self.last_ms):
                return False
            if not reset and self.symbol and payload.get('symbol') and self.symbol != payload['symbol']:
                raise ValueError('DEPTH_SYMBOL_MISMATCH')
            current = {}
            for row in payload.get('levels', []):
                side, price, volume = row['side'], float(row['price']), float(row['volume'])
                if side not in ('BID', 'ASK') or not all(math.isfinite(v) and v > 0 for v in (price, volume)):
                    raise ValueError('INVALID_DEPTH_LEVEL')
                if (side, price) in current:
                    raise ValueError('DUPLICATE_DEPTH_LEVEL')
                current[side, price] = volume
            bids = [p for s, p in current if s == 'BID']
            asks = [p for s, p in current if s == 'ASK']
            if payload.get('status') == 'AVAILABLE' and (not bids or not asks):
                raise ValueError('BOTH_DEPTH_SIDES_REQUIRED')
            if bids and asks and max(bids) >= min(asks):
                raise ValueError('CROSSED_OR_LOCKED_DEPTH')
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            self.status, self.reason = 'UNAVAILABLE', str(exc)
            self.levels.clear()
            self.rejected += 1
            return False
        if reset:
            self.levels.clear()
            self.history.clear()
            self.series.clear()
            self.changes.clear()
            self.replenishments = self.last_sequence = 0
            self.session = session
        self.last_sequence, self.last_ms = sequence, stamp
        self.received += 1
        self.symbol = payload.get('symbol', self.symbol)
        self.source = payload.get('source', 'MT5_MQL5_MARKET_BOOK')
        self.coverage, self.provenance = payload.get('coverage'), payload.get('provenance')
        self.status = 'LIVE' if payload['status'] == 'AVAILABLE' and payload['levels'] else 'UNAVAILABLE'
        self.reason = None if self.status == 'LIVE' else payload.get('reason', 'Broker returned no order-book depth')
        if self.status != 'LIVE':
            self.levels.clear()
            return True
        for key in (set(self.levels) | set(current)) if self.levels else ():
            difference = current.get(key, 0) - self.levels.get(key, 0)
            if difference:
                self.changes.append({'side': key[0], 'price': key[1], 'change': difference,
                                     'kind': 'STACKING' if difference > 0 else 'PULLING',
                                     'time_msc': self.last_ms})
                if difference > 0 and any(c['side'] == key[0] and c['price'] == key[1] and c['change'] < 0
                                         for c in list(self.changes)[-20:]):
                    self.replenishments += 1
        self.levels = current
        bid_depth = sum(v for (s, _), v in current.items() if s == 'BID')
        ask_depth = sum(v for (s, _), v in current.items() if s == 'ASK')
        if not self.series or self.last_ms // 1000 > self.series[-1]['time']:
            self.series.append({'time': self.last_ms // 1000, 'bid': bid_depth, 'ask': ask_depth,
                                'imbalance': (bid_depth - ask_depth) / (bid_depth + ask_depth) if bid_depth + ask_depth else None})
        # Heatmap snapshots are sampled at 250ms; all received updates contribute to changes.
        if not self.history or self.last_ms - self.history[-1]['time_msc'] >= 250:
            normalized_levels = [{**r, 'price': float(r['price']), 'volume': float(r['volume'])} for r in payload['levels']]
            bid_levels = sorted((r for r in normalized_levels if r['side'] == 'BID'), key=lambda r: -r['price'])[:50]
            ask_levels = sorted((r for r in normalized_levels if r['side'] == 'ASK'), key=lambda r: r['price'])[:50]
            self.history.append({'time_msc': self.last_ms, 'levels': bid_levels + ask_levels,
                                 'source': self.source, 'sequence': sequence})
        return True

    def snapshot(self, now_ms):
        status = self.status
        if status == 'LIVE' and (self.last_ms is None or not -1000 <= now_ms - self.last_ms <= self.config.max_age_ms):
            status = 'STALE'
        bids = [{'price': p, 'volume': v} for (s, p), v in self.levels.items() if s == 'BID']
        asks = [{'price': p, 'volume': v} for (s, p), v in self.levels.items() if s == 'ASK']
        bid_sum, ask_sum = sum(x['volume'] for x in bids), sum(x['volume'] for x in asks)
        total = bid_sum + ask_sum
        return {'status': status, 'reason': self.reason, 'source': self.source,
                'last_ms': self.last_ms, 'bids': sorted(bids, key=lambda x: -x['price']),
                'asks': sorted(asks, key=lambda x: x['price']),
                'bid_liquidity': bid_sum, 'ask_liquidity': ask_sum,
                'imbalance': (bid_sum - ask_sum) / total if total and bids and asks and status == 'LIVE' else None,
                'spread': min(x['price'] for x in asks) - max(x['price'] for x in bids) if bids and asks else None,
                'concentration': max(self.levels.values()) / total if total else None,
                'large_orders': [{'side': s, 'price': p, 'volume': v} for (s, p), v in self.levels.items() if v >= self.config.large_order_volume],
                'changes': list(self.changes)[-40:], 'heatmap': list(self.history),
                'observed_replenishments': self.replenishments,
                'series': list(self.series), 'coverage': self.coverage, 'provenance': self.provenance,
                'rejected_snapshots': self.rejected, 'received_events': self.received, 'symbol': self.symbol,
                'availability_status': 'LIVE_UPDATING' if status == 'LIVE' else 'STALE' if status == 'STALE' else 'BROKER_DOM_UNAVAILABLE',
                'timestamp_resolution_ms': 1 if self.source == 'BINANCE_SPOT_DEPTH' else 1000}


class FootprintEngine:
    def __init__(self, config, tick_size):
        self.config, self.tick_size = config, tick_size
        self.tape: deque[dict[str, Any]] = deque(maxlen=10000)
        self.periods: dict[int, deque[dict[str, Any]]] = {seconds: deque(maxlen=120) for seconds in config.footprint_seconds}
        self.cvd = 0.0
        self.unknown_volume = 0.0
        self.inferred_volume = 0.0
        self.trade_count = 0
        self.level_overflows = 0
        self.session_start = None
        self.session_cvd = 0.
        self.buy_volume = self.sell_volume = 0.
        self.last_ms = 0

    def ensure_period(self, seconds):
        if seconds in self.periods:
            return
        standard = {60, 180, 300, 900, 1800, 3600, 14400}
        if len(self.periods) >= 8:
            removable = next((p for p in self.periods if p not in standard), None)
            if removable is not None:
                self.periods.pop(removable)
        seed = FootprintEngine(self.config.model_copy(update={'footprint_seconds': [seconds]}), self.tick_size)
        seed.cvd = self.cvd - sum(t['volume'] * (1 if t['side'] == 'BUY' else -1 if t['side'] == 'SELL' else 0) for t in self.tape)
        seed.session_start = self.session_start
        seed.session_cvd = self.session_cvd - sum(t['volume'] * (1 if t['side'] == 'BUY' else -1 if t['side'] == 'SELL' else 0)
            for t in self.tape if calendar_windows(t['time_msc'] / 1000, self.config)['session'] == self.session_start)
        for trade in self.tape:
            seed.add(trade)
        self.periods[seconds] = seed.periods[seconds]

    def add(self, trade):
        if trade['time_msc'] < self.last_ms:
            return False
        self.last_ms = trade['time_msc']
        session = calendar_windows(trade['time_msc'] / 1000, self.config)['session']
        if session != self.session_start:
            self.session_start, self.session_cvd = session, 0.
        self.tape.append(trade)
        self.trade_count += trade.get('trade_count', 1)
        side, volume = trade['side'], trade['volume']
        delta = volume if side == 'BUY' else -volume if side == 'SELL' else 0
        self.cvd += delta
        self.session_cvd += delta
        self.buy_volume += volume if side == 'BUY' else 0
        self.sell_volume += volume if side == 'SELL' else 0
        if side == 'UNKNOWN':
            self.unknown_volume += volume
        if trade['quality'] == 'ESTIMATED':
            self.inferred_volume += volume
        level = price_level(trade['price'], self.tick_size, self.config.ticks_per_level)
        for seconds, bars in self.periods.items():
            start = trade['time_msc'] // (seconds * 1000) * seconds
            if not bars or bars[-1]['time'] != start:
                bars.append({'time': start, 'open': trade['price'], 'high': trade['price'],
                             'low': trade['price'], 'close': trade['price'], 'buy': 0., 'sell': 0.,
                             'unknown': 0., 'trades': 0, 'levels': {}})
            bar = bars[-1]
            bar['high'], bar['low'], bar['close'] = max(bar['high'], trade['price']), min(bar['low'], trade['price']), trade['price']
            bar['buy' if side == 'BUY' else 'sell' if side == 'SELL' else 'unknown'] += volume
            bar['trades'] += trade.get('trade_count', 1)
            bar['cvd'], bar['session_cvd'] = self.cvd, self.session_cvd
            bar['session_start'] = self.session_start
            if level not in bar['levels'] and len(bar['levels']) >= min(self.config.max_levels, 512):
                self.level_overflows += 1
                continue
            cell = bar['levels'].setdefault(level, {'buy': 0., 'sell': 0., 'unknown': 0.})
            cell['buy' if side == 'BUY' else 'sell' if side == 'SELL' else 'unknown'] += volume
        return True

    def snapshot(self, now_ms, selected=None, limit=6):
        status = 'UNAVAILABLE' if not self.trade_count or self.unknown_volume or self.level_overflows else 'ESTIMATED' if self.inferred_volume else 'LIVE'
        if self.tape and now_ms - self.tape[-1]['time_msc'] > self.config.max_age_ms:
            status = 'STALE'
        output = {}
        for seconds, bars in self.periods.items():
            if selected is not None and seconds != selected:
                continue
            rows = []
            for bar in list(bars)[-limit:]:
                cells: list[dict[str, Any]] = []
                stacks: list[dict[str, Any]] = []
                run_side: str | None = None
                run_levels: list[int] = []
                for level, cell in sorted(bar['levels'].items()):
                    dominant, opposing = max(cell['buy'], cell['sell']), min(cell['buy'], cell['sell'])
                    side = 'BUY' if cell['buy'] > cell['sell'] else 'SELL'
                    qualifies = not cell['unknown'] and dominant >= self.config.imbalance_min_volume and dominant >= self.config.imbalance_ratio * opposing and dominant > opposing
                    if qualifies and (side != run_side or run_levels and level != run_levels[-1] + 1):
                        if len(run_levels) >= self.config.stacked_levels:
                            stacks.append({'side': run_side, 'levels': list(run_levels)})
                        run_levels = []
                    if qualifies:
                        run_side = side
                        run_levels.append(level)
                    else:
                        if len(run_levels) >= self.config.stacked_levels:
                            stacks.append({'side': run_side, 'levels': list(run_levels)})
                        run_levels = []
                        run_side = None
                    cells.append({'price': level * self.tick_size * self.config.ticks_per_level, **cell,
                                  'delta': cell['buy'] - cell['sell'] if not cell['unknown'] else None,
                                  'imbalance': side if qualifies else None,
                                  'ratio': dominant / opposing if opposing else None,
                                  'zero_opposing_volume': opposing == 0})
                if len(run_levels) >= self.config.stacked_levels:
                    stacks.append({'side': run_side, 'levels': list(run_levels)})
                total = bar['buy'] + bar['sell'] + bar['unknown']
                for i, cell in enumerate(cells):
                    below = cells[i - 1] if i and cells[i - 1]['price'] == cell['price'] - self.tick_size * self.config.ticks_per_level else None
                    above = cells[i + 1] if i + 1 < len(cells) and cells[i + 1]['price'] == cell['price'] + self.tick_size * self.config.ticks_per_level else None
                    ask_imbalance = bool(below and not cell['unknown'] and not below['unknown'] and cell['buy'] >= self.config.imbalance_min_volume
                        and cell['buy'] > below['sell'] and cell['buy'] >= self.config.imbalance_ratio * below['sell'])
                    bid_imbalance = bool(above and not cell['unknown'] and not above['unknown'] and cell['sell'] >= self.config.imbalance_min_volume
                        and cell['sell'] > above['buy'] and cell['sell'] >= self.config.imbalance_ratio * above['buy'])
                    cell['diagonal_imbalance'] = 'BOTH' if ask_imbalance and bid_imbalance else 'BUY' if ask_imbalance else 'SELL' if bid_imbalance else None
                area = value_area({c['price']: c['buy'] + c['sell'] + c['unknown'] for c in cells}, self.config.value_area)
                diagonal_stacks = []
                for side in ('BUY', 'SELL'):
                    run: list[float] = []
                    for c in cells:
                        if c['diagonal_imbalance'] in (side, 'BOTH'):
                            if run and abs(c['price'] - run[-1] - self.tick_size * self.config.ticks_per_level) > 1e-7:
                                if len(run) >= self.config.stacked_levels:
                                    diagonal_stacks.append({'side': side, 'prices': run})
                                run = []
                            run.append(c['price'])
                        else:
                            if len(run) >= self.config.stacked_levels:
                                diagonal_stacks.append({'side': side, 'prices': run})
                            run = []
                    if len(run) >= self.config.stacked_levels:
                        diagonal_stacks.append({'side': side, 'prices': run})
                rows.append({**{k: v for k, v in bar.items() if k != 'levels'}, 'levels': cells,
                             'delta': bar['buy'] - bar['sell'] if not bar['unknown'] else None,
                             'stacked_imbalances': stacks,
                             'diagonal_stacked_imbalances': diagonal_stacks, 'value_area': area,
                             'volume_concentration': max((c['buy'] + c['sell'] + c['unknown'] for c in cells), default=0) / total if total else None})
            divergence = None
            closed = [r for r in rows if (r['time'] + seconds) * 1000 <= now_ms and r['delta'] is not None]
            if len(closed) >= 2:
                prior, last = closed[-2:]
                if last['close'] > prior['close'] and last['delta'] < 0:
                    divergence = 'BEARISH_HYPOTHESIS'
                elif last['close'] < prior['close'] and last['delta'] > 0:
                    divergence = 'BULLISH_HYPOTHESIS'
            output[str(seconds)] = {'bars': rows, 'delta_divergence': divergence}
        recent = [t for t in self.tape if now_ms - t['time_msc'] <= 10000]
        absorption = None
        if recent:
            movement = max(t['price'] for t in recent) - min(t['price'] for t in recent)
            buy = sum(t['volume'] for t in recent if t['side'] == 'BUY')
            sell = sum(t['volume'] for t in recent if t['side'] == 'SELL')
            if movement <= self.tick_size * self.config.ticks_per_level * 2 and max(buy, sell) >= self.config.large_trade_volume:
                absorption = 'BUYING_ABSORBED_HYPOTHESIS' if buy > sell else 'SELLING_ABSORBED_HYPOTHESIS'
        clusters: dict[tuple[int, int, str], dict[str, Any]] = {}
        for trade in recent:
            key = (trade['time_msc'] // 1000, price_level(trade['price'], self.tick_size, self.config.ticks_per_level), trade['side'])
            cluster = clusters.setdefault(key, {'start_ms': key[0] * 1000, 'price': key[1] * self.tick_size * self.config.ticks_per_level,
                                                'side': key[2], 'volume': 0., 'trades': 0})
            cluster['volume'] += trade['volume']
            cluster['trades'] += 1
        tape_status = 'UNAVAILABLE' if not self.tape else 'STALE' if now_ms - self.tape[-1]['time_msc'] > self.config.max_age_ms else 'ESTIMATED' if self.inferred_volume else 'LIVE'
        return {'tape_status': tape_status, 'last_ms': self.tape[-1]['time_msc'] if self.tape else None,
                'aggressor_status': 'UNAVAILABLE' if self.unknown_volume or not self.trade_count else 'ESTIMATED' if self.inferred_volume else 'LIVE',
                'clusters': [c for c in clusters.values() if c['trades'] >= 2 and c['volume'] >= self.config.large_trade_volume],
                'status': status, 'reason': 'Price-level retention exceeded; increase aggregation and reset the observed window' if self.level_overflows else 'Genuine executed volume and known aggressor side required' if status == 'UNAVAILABLE' else None,
                'trade_count': self.trade_count, 'tape': list(self.tape)[-100:], 'periods': output,
                'buy_volume': self.buy_volume, 'sell_volume': self.sell_volume, 'session_cvd': self.session_cvd,
                'session_start': self.session_start, 'bar_retention': 120,
                'cvd': self.cvd if not self.unknown_volume else None, 'classified_cvd': self.cvd,
                'unknown_volume': self.unknown_volume, 'inferred_volume': self.inferred_volume,
                'large_trades': [t for t in recent if t['volume'] >= self.config.large_trade_volume],
                'trade_frequency_per_second': len(recent) / 10, 'absorption': absorption,
                'exhaustion': self._exhaustion(now_ms), 'level_overflows': self.level_overflows,
                'method': 'executed_trade_same_level_imbalance_v1',
                'coverage': 'OBSERVED_TRADES_SINCE_CONNECTION'}

    def _exhaustion(self, now_ms):
        previous = [t for t in self.tape if 5000 < now_ms - t['time_msc'] <= 10000]
        current = [t for t in self.tape if 0 <= now_ms - t['time_msc'] <= 5000]
        if len(previous) < 5 or not current:
            return None
        old_volume = sum(t['volume'] for t in previous)
        volume = sum(t['volume'] for t in current)
        if old_volume >= self.config.large_trade_volume and volume < old_volume * .25:
            return 'DECLINING_EXECUTED_ACTIVITY_HYPOTHESIS'
        return None
