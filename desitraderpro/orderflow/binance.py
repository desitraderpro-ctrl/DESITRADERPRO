"""Binance Spot public streams. No credentials or execution interface."""
import asyncio
import json
import threading
import time
import urllib.request
from collections import Counter, deque
from decimal import Decimal
from functools import wraps
from uuid import uuid4

import numpy as np
import websockets

from .provenance import aligned, envelope, positive

SOURCE = 'exchange:binance:spot'
SYMBOL = 'BTCUSDT'
GOLD_SOURCE = 'exchange:binance:spot:paxgusdt'
GOLD_SYMBOL = 'PAXGUSDT'
MARKETS = {SOURCE: (SYMBOL, 'BTC'), GOLD_SOURCE: (GOLD_SYMBOL, 'PAXG')}
REST = 'https://data-api.binance.vision/api/v3/'
WS = 'wss://data-stream.binance.vision/stream?streams=btcusdt@aggTrade/btcusdt@bookTicker/btcusdt@depth@100ms'


def locked(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)
    return wrapper


def rest_json(route):
    with urllib.request.urlopen(REST + route, timeout=12) as response:
        return json.load(response)


class DepthBook:
    """Replacement quantities, snapshot bridging and immediate gap invalidation."""
    def __init__(self, tick_size, symbol=SYMBOL):
        self.tick_size = tick_size
        self.symbol = symbol
        self.bids, self.asks = {}, {}
        self.update_id = 0
        self.valid = False
        self.boundaries = {}
        self.lock = threading.RLock()

    def _levels(self, rows):
        result = {}
        for p, q in rows:
            positive(p)
            if not aligned(p, self.tick_size):
                raise ValueError('Depth price does not match exchange tick size')
            price, quantity = Decimal(p), Decimal(q)
            if not quantity.is_finite() or quantity < 0:
                raise ValueError('Invalid depth quantity')
            if quantity:
                result[price] = quantity
        return result

    @locked
    def snapshot(self, payload):
        self.valid = False
        self.update_id = int(payload['lastUpdateId'])
        self.bids, self.asks = self._levels(payload['bids']), self._levels(payload['asks'])
        self.boundaries = {'lowest_snapshot_bid': float(min(self.bids)) if self.bids else None,
                           'highest_snapshot_ask': float(max(self.asks)) if self.asks else None,
                           'snapshot_limit_per_side': 5000}
        self._uncrossed()

    def _uncrossed(self):
        if not self.bids or not self.asks or max(self.bids) >= min(self.asks):
            self.valid = False
            raise ValueError('Empty or crossed exchange book')

    @locked
    def apply(self, payload):
        if payload.get('s') != self.symbol or payload.get('e') != 'depthUpdate':
            self.valid = False
            raise ValueError('Wrong depth source instrument')
        first, last = int(payload['U']), int(payload['u'])
        if first <= 0 or last < first:
            self.valid = False
            raise ValueError('Invalid update range')
        if last <= self.update_id:
            return False
        if first > self.update_id + 1:
            self.valid = False
            raise ValueError('DEPTH_SEQUENCE_GAP')
        if not first <= self.update_id + 1 <= last:
            self.valid = False
            raise ValueError('Snapshot is not bridged by depth update')
        try:
            validated_sides = [self._levels(payload['b']), self._levels(payload['a'])]
        except (ValueError, TypeError, KeyError):
            self.valid = False
            raise
        for table, rows, validated in ((self.bids, payload['b'], validated_sides[0]), (self.asks, payload['a'], validated_sides[1])):
            for price, quantity in rows:
                key = Decimal(price)
                if Decimal(quantity) == 0:
                    table.pop(key, None)
                else:
                    table[key] = validated[key]
        if len(self.bids) + len(self.asks) > 20000:
            self.valid = False
            raise ValueError('Known depth retention reached; resynchronize')
        self._uncrossed()
        self.update_id, self.valid = last, True
        return True

    def levels(self, depth=50):
        with self.lock:
            if not self.valid:
                return []
            bids, asks = list(self.bids.items()), list(self.asks.items())
        return [{'side': side, 'price': float(p), 'volume': float(q)}
                for side, rows, reverse in (('BID', bids, True), ('ASK', asks, False))
                for p, q in sorted(rows, reverse=reverse)[:depth]]


class BinanceFeed:
    def __init__(self, analytics, source_id=SOURCE):
        if source_id not in MARKETS:
            raise ValueError('Unsupported public exchange market')
        self.source_id = source_id
        self.symbol, self.quantity_unit = MARKETS[source_id]
        self.ws_url = 'wss://data-stream.binance.vision/stream?streams=' + '/'.join(
            self.symbol.lower() + suffix for suffix in ('@aggTrade', '@bookTicker', '@depth@100ms'))
        self.analytics = analytics
        self.task = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self.state = 'DISCONNECTED'
        self.error = None
        self.session = None
        self.book = None
        self.tick_size = None
        self.last_trade_id = None
        self.last_quote_id = 0
        self.last = {}
        self.latencies: deque[float] = deque(maxlen=2048)
        self.counters: Counter[str] = Counter()
        self.publication_sequence = 0
        self.clock_offset_ms = 0.
        self.clock_uncertainty_ms = None
        self.book_lock = asyncio.Lock()

    def start(self):
        if self.task is not None and not self.task.done():
            return
        # Public TLS/decompression callbacks must not share the host HTTP loop.
        # The provider and its event sink stay the same; only loop ownership moves.
        if self._thread is None or not self._thread.is_alive():
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(target=self._network_loop,
                                            name='binance-public-' + self.symbol.lower(), daemon=True)
            self._thread.start()
        assert self._loop is not None
        self.task = asyncio.run_coroutine_threadsafe(self.run(), self._loop)

    def _network_loop(self):
        loop = self._loop
        assert loop is not None
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.close()

    async def close(self):
        if self.task:
            self.task.cancel()
            try:
                await asyncio.wrap_future(self.task)
            except asyncio.CancelledError:
                pass
        loop, thread = self._loop, self._thread
        if loop is not None and not loop.is_closed():
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            await asyncio.to_thread(thread.join, 3)

    def emit(self, kind, payload):
        if 'provenance' in payload:
            payload['provenance']['connection_id'] = self.session
            payload['provenance']['tick_size'] = self.tick_size
        accepted = self.analytics.submit({'account_id': self.source_id, 'session_id': self.session,
                                         'kind': kind, 'payload': payload})
        if not accepted:
            raise ValueError('ANALYTICS_QUEUE_OVERFLOW')

    def invalidate(self, reason):
        if self.book:
            self.book.valid = False
        self.publication_sequence += 1
        now = int(time.time() * 1000)
        self.emit('book', {'symbol': self.symbol, 'source': 'BINANCE_SPOT_DEPTH',
            'time_msc': now, 'sequence': self.publication_sequence, 'status': 'UNAVAILABLE',
            'levels': [], 'reason': reason,
            'provenance': envelope(self.source_id, 'BINANCE_SPOT', self.symbol, 'DOM_STATUS', 'UNAVAILABLE', None, now, None)})

    def trade(self, payload, received):
        if payload.get('s') != self.symbol or payload.get('e') != 'aggTrade' or type(payload.get('m')) is not bool:
            raise ValueError('Invalid aggregate trade identity or aggressor')
        identifier = int(payload['a'])
        if identifier < 0 or int(payload['l']) < int(payload['f']) or int(payload['f']) < 0:
            raise ValueError('Invalid exchange trade IDs')
        if self.last_trade_id is not None and identifier <= self.last_trade_id:
            self.counters['duplicate_trades'] += 1
            return
        if self.last_trade_id is not None and identifier != self.last_trade_id + 1:
            self.counters['trade_id_gaps'] += 1
            self.emit('trade_gap', {'symbol': self.symbol, 'reason': 'AGGREGATE_TRADE_ID_GAP'})
        price, volume = positive(payload['p']), positive(payload['q'])
        if not aligned(payload['p'], self.tick_size):
            raise ValueError('Trade price does not match exchange tick size')
        stamp = int(payload['T'])
        provenance = envelope(self.source_id, 'BINANCE_SPOT', self.symbol, 'AGGREGATED_EXECUTED_TRADE', 'EXCHANGE_TRADE',
                              stamp, received, identifier, exchange_event_timestamp_ms=payload['E'],
                              first_trade_id=payload['f'], last_trade_id=payload['l'], quantity_unit=self.quantity_unit)
        self.emit('trade', {'symbol': self.symbol, 'time_msc': stamp, 'sequence': identifier,
            'price': price, 'volume': volume, 'side': 'SELL' if payload['m'] else 'BUY',
            'side_method': 'BINANCE_BUYER_IS_MAKER', 'quality': 'EXCHANGE_TRADE',
            'source': 'BINANCE_SPOT_AGGTRADE', 'trade_count': int(payload['l']) - int(payload['f']) + 1,
            'provenance': provenance})
        self.last_trade_id = identifier
        self.last['trade'] = stamp
        self.latencies.append(received + self.clock_offset_ms - stamp)
        self.counters['trades'] += 1

    def quote(self, payload, received):
        if payload.get('s') != self.symbol:
            raise ValueError('Wrong best-quote instrument')
        identifier = int(payload['u'])
        if identifier <= self.last_quote_id:
            return
        bid, ask = positive(payload['b']), positive(payload['a'])
        if ask <= bid or not aligned(payload['b'], self.tick_size) or not aligned(payload['a'], self.tick_size):
            raise ValueError('Crossed or off-tick quote')
        bid_size, ask_size = positive(payload['B']), positive(payload['A'])
        self.emit('tick', {'symbol': self.symbol, 'bid': bid, 'ask': ask, 'last': None,
            'volume': None, 'volume_real': None, 'time_msc': received, 'sequence': identifier,
            'source': 'BINANCE_SPOT_BOOK_TICKER', 'bid_quantity': bid_size, 'ask_quantity': ask_size,
            'provenance': envelope(self.source_id, 'BINANCE_SPOT', self.symbol, 'BEST_QUOTE', 'EXCHANGE_LEVEL2',
                                   None, received, identifier, quantity_unit=self.quantity_unit)})
        self.last_quote_id = identifier
        self.last['quote'] = received
        self.counters['quotes'] += 1

    async def calibrate_clock(self):
        samples = []
        for _ in range(3):
            before = time.time() * 1000
            exchange_clock = await asyncio.to_thread(rest_json, 'time')
            after = time.time() * 1000
            samples.append(((after - before) / 2,
                            float(exchange_clock['serverTime']) - (before + after) / 2))
        self.clock_uncertainty_ms, self.clock_offset_ms = min(samples)

    async def run(self):
        retry = 1
        while True:
            snapshot_task = None
            try:
                self.state = 'CONNECTING'
                await self.calibrate_clock()
                metadata = await asyncio.to_thread(rest_json, 'exchangeInfo?symbol=' + self.symbol)
                filters = metadata['symbols'][0]['filters']
                self.tick_size = next(f['tickSize'] for f in filters if f['filterType'] == 'PRICE_FILTER')
                self.session = str(uuid4())
                self.book = DepthBook(self.tick_size, self.symbol)
                self.last_quote_id = 0
                self.last_trade_id = None
                # A reconnect has unobserved coverage, even when its first ID is new.
                self.emit('symbols', {'specs': [{'name': self.symbol, 'point': float(self.tick_size),
                    'trade_tick_size': float(self.tick_size), 'description': 'Binance Spot ' + self.symbol, 'market_type': 'EXCHANGE',
                    'quantity_unit': self.quantity_unit, 'clock_offset_ms': self.clock_offset_ms}]})
                self.emit('state', {'status': 'CONNECTED_READ_ONLY'})
                async with websockets.connect(self.ws_url, open_timeout=15, ping_interval=20,
                                              ping_timeout=20, max_queue=1024, max_size=2**22,
                                              compression=None) as ws:
                    self.state = 'RECOVERING'
                    self.invalidate('Synchronizing exchange snapshot and buffered updates')
                    buffer: deque[tuple[dict, int]] = deque(maxlen=2048)
                    snapshot_task = asyncio.create_task(asyncio.to_thread(rest_json, 'depth?symbol=' + self.symbol + '&limit=5000'))
                    last_publish = 0.
                    while True:
                        raw = json.loads(await asyncio.wait_for(ws.recv(), 10))
                        received = int(time.time() * 1000)
                        payload, stream = raw['data'], raw['stream']
                        if stream == self.symbol.lower() + '@aggTrade':
                            self.trade(payload, received)
                        elif stream == self.symbol.lower() + '@bookTicker':
                            self.quote(payload, received)
                        elif stream == self.symbol.lower() + '@depth@100ms':
                            if len(buffer) == buffer.maxlen:
                                raise ValueError('DEPTH_BUFFER_OVERFLOW')
                            buffer.append((payload, received))
                            if snapshot_task and snapshot_task.done():
                                self.book.snapshot(snapshot_task.result())
                                snapshot_task = None
                            if snapshot_task is None:
                                try:
                                    while buffer:
                                        update, rx = buffer.popleft()
                                        envelope(self.source_id, 'BINANCE_SPOT', self.symbol, 'DEPTH_UPDATE', 'EXCHANGE_LEVEL2',
                                                 int(update['E']), rx, update['u'])
                                        if self.book.apply(update):
                                            self.last['depth'] = int(update['E'])
                                            self.latencies.append(rx + self.clock_offset_ms - int(update['E']))
                                            self.counters['depth_updates'] += 1
                                    if self.book.valid:
                                        self.state, self.error, retry = 'LIVE', None, 1
                                        if time.monotonic() - last_publish >= .25:
                                            self.publication_sequence += 1
                                            self.emit('book', {'symbol': self.symbol, 'source': 'BINANCE_SPOT_DEPTH',
                                                'time_msc': self.last['depth'], 'sequence': self.publication_sequence,
                                                'status': 'AVAILABLE', 'levels': self.book.levels(50),
                                                'coverage': {**self.book.boundaries, 'analytics_depth_per_side': 50},
                                                'provenance': envelope(self.source_id, 'BINANCE_SPOT', self.symbol, 'SYNCHRONIZED_DOM',
                                                    'EXCHANGE_LEVEL2', self.last['depth'], received, self.book.update_id, quantity_unit=self.quantity_unit)})
                                            last_publish = time.monotonic()
                                except ValueError as error:
                                    self.counters['resynchronizations'] += 1
                                    self.state = 'RECOVERING'
                                    self.invalidate(str(error))
                                    buffer.clear()
                                    snapshot_task = asyncio.create_task(asyncio.to_thread(rest_json, 'depth?symbol=' + self.symbol + '&limit=5000'))
            except asyncio.CancelledError:
                self.state = 'DISCONNECTED'
                self.emit('state', {'status': 'DISCONNECTED'})
                raise
            except Exception as error:
                self.state, self.error = 'DISCONNECTED', type(error).__name__ + ': ' + str(error)[:180]
                self.counters['reconnections'] += 1
                self.invalidate(self.error)
                self.emit('state', {'status': 'DISCONNECTED'})
                await asyncio.sleep(retry)
                retry = min(30, retry * 2)
            finally:
                if snapshot_task and not snapshot_task.done():
                    snapshot_task.cancel()

    def status(self):
        now = int(time.time() * 1000)
        return {'source_id': self.source_id, 'instrument': self.symbol, 'broker_or_exchange': 'BINANCE_SPOT',
                'status': self.state, 'error': self.error, 'order_book_synchronized': bool(self.book and self.book.valid and self.state == 'LIVE' and -5000 <= now + self.clock_offset_ms - self.last.get('depth', 0) <= 2000),
                'tick_size': self.tick_size, 'counters': dict(self.counters),
                'clock_offset_ms': self.clock_offset_ms, 'clock_uncertainty_ms': self.clock_uncertainty_ms,
                'latency_method': 'Receive time adjusted by midpoint estimate of Binance server clock; RTT/2 uncertainty',
                'exchange_trade_and_depth_latency_ms': {
                    'samples': len(self.latencies),
                    **{f'p{p}': float(np.percentile(list(self.latencies), p)) if self.latencies else None for p in (50, 95, 99)}},
                'feeds': {kind: {'age_ms': now - stamp + (self.clock_offset_ms if kind != 'quote' else 0),
                    'status': 'LIVE' if -5000 <= now - stamp + (self.clock_offset_ms if kind != 'quote' else 0) <= 2000 and self.state in ('LIVE', 'RECOVERING') else 'STALE'} for kind, stamp in self.last.items()},
                'quantity_unit': self.quantity_unit, 'public_market_data_only': True, 'automatic_execution': False}
