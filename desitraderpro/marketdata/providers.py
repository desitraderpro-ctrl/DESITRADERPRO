import asyncio
import json
import random
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod

import websockets

BIQUOTE_SOURCE = 'external:biquote'
BIQUOTE_DOCS = 'https://biquote.io/docs/'
BIQUOTE_HUB = 'wss://biquote.io/hubs/tick'


class MarketProvider(ABC):
    @abstractmethod
    async def connect(self): ...

    @abstractmethod
    async def disconnect(self): ...

    @abstractmethod
    async def subscribe(self, symbol): ...

    @abstractmethod
    def get_status(self): ...

    @abstractmethod
    def get_latest_tick(self): ...

    @abstractmethod
    def get_capabilities(self): ...


class XMProvider(MarketProvider):
    """Facade over the application's existing worker, never another MT5 initialize."""
    def __init__(self, source, service, connect_worker, select_symbols):
        self.source, self.service = source, service
        self.connect_worker, self.select_symbols = connect_worker, select_symbols

    async def connect(self):
        await asyncio.to_thread(self.connect_worker, self.source)

    async def disconnect(self):
        self.service.configure({'xm_enabled': False})

    async def subscribe(self, symbol):
        await asyncio.to_thread(self.select_symbols, self.source, symbol)

    def get_status(self):
        return self.service.source_status(self.source)

    def get_latest_tick(self):
        return self.service.latest_for(self.source)

    def get_capabilities(self):
        return {'quotes': True, 'historical_ticks': True, 'dom': 'MEASURED_PER_SYMBOL',
                'executed_volume': 'ONLY_WHEN_PROVIDER_SUPPLIES_VALID_TRADE_FLAGS_AND_QUANTITY',
                'execution_price_source': True, 'connection': 'EXISTING_ACCOUNT_WORKER'}


class BiQuoteProvider(MarketProvider):
    """Official public SignalR JSON protocol. No credentials, no execution API."""
    def __init__(self, emit):
        self.emit = emit
        self.symbol = 'XAUUSD'
        self.task = None
        self.latest = None
        self.state = 'DISABLED'
        self.error = None
        self.reconnections = self.messages = 0
        self.subscribed = False
        self.connected_at = None
        self.fresh_age_ms, self.max_age_ms = 2000, 5000

    async def connect(self):
        if not self.task or self.task.done():
            self.task = asyncio.create_task(self.run(), name='biquote-public-quotes')

    async def disconnect(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        self.task = None
        self.state, self.subscribed = 'DISABLED', False

    async def subscribe(self, symbol):
        if symbol != 'XAUUSD':
            raise ValueError('Only the verified XAUUSD subscription is supported')
        self.symbol = symbol
        await self.connect()

    def get_status(self):
        age = None
        if self.latest:
            from datetime import datetime
            try:
                age = time.time()*1000-datetime.fromisoformat(self.latest['timestamp'].replace('Z', '+00:00')).timestamp()*1000
            except (ValueError, KeyError, TypeError):
                pass
        freshness = ('DISABLED' if self.state == 'DISABLED' else 'DISCONNECTED' if self.state != 'CONNECTED'
                     else 'WAITING_FOR_TICKS' if age is None else 'STALE' if age > self.max_age_ms or age < -1000
                     else 'DELAYED' if age > self.fresh_age_ms else 'FRESH')
        return {'source_id': BIQUOTE_SOURCE, 'status': self.state, 'quote_status': freshness,
                'market_state': (self.latest or {}).get('marketState', 'UNKNOWN'), 'age_ms': age,
                'last_error': self.error, 'reconnections': self.reconnections, 'messages': self.messages,
                'subscription_confirmed': self.subscribed, 'connected_at_ms': self.connected_at,
                'authentication': 'PUBLIC_NO_KEY', 'documentation': BIQUOTE_DOCS,
                'volume_status': 'UNAVAILABLE', 'dom_status': 'UNAVAILABLE'}

    def get_latest_tick(self):
        return dict(self.latest) if self.latest else None

    def get_capabilities(self):
        return {'quotes': True, 'historical_ticks': True, 'history_limit': 1000,
                'executed_volume': False, 'aggressor_side': False, 'dom': False,
                'execution_price_source': False, 'comparison_only': True,
                'transport': 'SIGNALR_JSON', 'hub': BIQUOTE_HUB,
                'rest_rate_limit_per_minute': 15000, 'stream_rate_limit': 'NOT_COUNTED_PER_OFFICIAL_DOCS',
                'free_tier': 'PUBLIC_READ_ENDPOINTS_NO_KEY; no availability guarantee assumed'}

    @staticmethod
    def rest(path):
        # Callers supply only the fixed documented read paths below.
        request = urllib.request.Request('https://biquote.io' + path, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    def receive(self, raw):
        if not isinstance(raw, dict) or raw.get('symbol') != self.symbol:
            raise ValueError('BIQUOTE_WRONG_SYMBOL_OR_MESSAGE')
        # The normalizer performs price/time validation; retain every received raw quote.
        self.latest = dict(raw)
        self.messages += 1
        self.emit({'account_id': BIQUOTE_SOURCE, 'kind': 'external_tick', 'payload': raw,
                   'session_id': str(self.connected_at)})

    async def run(self):
        retry = 1
        while True:
            try:
                self.state, self.subscribed = 'CONNECTING', False
                snapshot = await asyncio.to_thread(self.rest, '/api/XAUUSD')
                await asyncio.to_thread(self.receive, snapshot)
                async with websockets.connect(BIQUOTE_HUB, open_timeout=15, max_size=1048576,
                                              max_queue=256, ping_interval=20) as ws:
                    await ws.send(json.dumps({'protocol': 'json', 'version': 1}) + '\x1e')
                    buffer = ''
                    handshaken = False
                    while True:
                        try:
                            frame = await asyncio.wait_for(ws.recv(), 15)
                        except asyncio.TimeoutError:
                            await ws.send('{"type":6}\x1e')
                            frame = await asyncio.wait_for(ws.recv(), 20)
                        if not isinstance(frame, str):
                            raise ValueError('BIQUOTE_EXPECTED_JSON_TEXT')
                        buffer += frame
                        if len(buffer) > 1048576:
                            raise ValueError('BIQUOTE_FRAME_LIMIT')
                        while '\x1e' in buffer:
                            part, buffer = buffer.split('\x1e', 1)
                            message = json.loads(part)
                            if not handshaken:
                                if message != {}:
                                    raise ValueError('BIQUOTE_HANDSHAKE_REJECTED')
                                handshaken = True
                                self.connected_at = int(time.time()*1000)
                                await ws.send(json.dumps({'type': 1, 'invocationId': 'subscribe', 'target': 'Subscribe', 'arguments': [[self.symbol]]}) + '\x1e')
                            elif message.get('type') == 3 and message.get('invocationId') == 'subscribe':
                                if message.get('error'):
                                    raise ValueError('BIQUOTE_SUBSCRIPTION_REJECTED')
                                self.subscribed = True
                                self.state, self.error, retry = 'CONNECTED', None, 1
                            elif message.get('type') == 1 and message.get('target') == 'ReceiveTick':
                                arguments = message.get('arguments')
                                if not isinstance(arguments, list) or len(arguments) != 1:
                                    raise ValueError('BIQUOTE_MALFORMED_TICK')
                                await asyncio.to_thread(self.receive, arguments[0])
                            elif message.get('type') == 7:
                                raise ConnectionError('BIQUOTE_SERVER_CLOSED')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.state, self.error, self.subscribed = 'UNAVAILABLE', type(exc).__name__, False
                self.reconnections += 1
                # Respect HTTP retry guidance; never log responses or connection tokens.
                delay = retry
                if isinstance(exc, urllib.error.HTTPError):
                    try:
                        delay = max(delay, min(300, int(exc.headers.get('Retry-After', '60'))))
                    except ValueError:
                        delay = 60
                await asyncio.sleep(delay + random.random())
                retry = min(retry * 2, 60)
