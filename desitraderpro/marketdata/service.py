"""Independent quote analytics; never imports or calls a broker order sender."""
import asyncio
import json
import math
import queue
import threading
import time
from collections import deque
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..microstructure.config import AnalyticsConfig
from ..microstructure.flow import BookEngine
from ..mt5_connector import symbol_mapping
from .analytics import ESTIMATE_NOTE, QuoteAnalytics
from .normalization import TickNormalizer
from .providers import BIQUOTE_SOURCE, BiQuoteProvider
from .storage import MarketStore


class MarketEventQueue:
    """Bounded FIFO with C-level reentrant publication, without Queue.mutex.

    A fixed token pool bounds waiting events. Processing and disk writes never
    hold the publisher's token operation, including callbacks on the HTTP loop.
    """
    def __init__(self, capacity):
        self.items: queue.SimpleQueue = queue.SimpleQueue()
        self.tokens: queue.SimpleQueue = queue.SimpleQueue()
        for _ in range(capacity):
            self.tokens.put(None)

    def put_nowait(self, value):
        try:
            self.tokens.get_nowait()
        except queue.Empty:
            raise queue.Full from None
        try:
            self.items.put(value)
        except BaseException:
            self.tokens.put(None)
            raise

    def get(self, timeout=None):
        value = self.items.get(timeout=timeout)
        self.tokens.put(None)
        return value

    def empty(self):
        return self.items.empty()

    def qsize(self):
        return self.items.qsize()


class FeedSettings(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    market_enabled: bool = True
    xm_enabled: bool = True
    external_enabled: bool = False
    footprint_enabled: bool = True
    profile_enabled: bool = True
    delta_enabled: bool = True
    dom_enabled: bool = True
    liquidity_enabled: bool = True
    signals_enabled: bool = False
    automatic_execution: bool = False
    primary_source: str = ''
    symbol: str = ''
    max_age_ms: int = Field(default=5000, ge=100, le=30000)
    fresh_age_ms: int = Field(default=2000, ge=100, le=30000)
    gap_ms: int = Field(default=10000, ge=1000, le=3600000)
    retention: int = Field(default=200000, ge=1000, le=10000000)
    max_spread_points: float = Field(default=100, gt=0, le=100000)
    paper_equity: float = Field(default=10000, gt=0)
    paper_risk_percent: float = Field(default=1, gt=0, le=5)
    paper_max_positions: int = Field(default=1, ge=1, le=10)
    paper_volume: float = Field(default=.01, gt=0)
    paper_stop_points: float = Field(default=500, gt=0)
    paper_target_points: float = Field(default=1000, gt=0)
    signal_delta_threshold: float = Field(default=100, gt=0)

    @model_validator(mode='after')
    def freshness_thresholds(self):
        if self.fresh_age_ms > self.max_age_ms:
            raise ValueError('Fresh threshold must not exceed the stale threshold')
        return self


class MarketDataService:
    def __init__(self, path, db, analytics):
        self.db, self.analytics = db, analytics
        saved = db.setting('xauusd_feed_configuration', {})
        # Restart never resumes automatic execution, including paper automation.
        self.config = FeedSettings.model_validate({**saved, 'automatic_execution': False})
        self.store = MarketStore(path, self.config.retention)
        self.normalizer = TickNormalizer(self.config.max_age_ms, self.config.gap_ms)
        self.lock = threading.RLock()
        # Quotes must not wait for the SQLite writer when no paper position
        # needs marking. Restore persisted opens and update this set under the
        # same service lock used by order creation and tick processing.
        with self.store.connection() as paper_db:
            self.open_paper = {(source, symbol) for source, symbol, payload in
                paper_db.execute("SELECT source,symbol,payload FROM market_signals WHERE event_key LIKE 'paper:%'")
                if json.loads(payload).get('state') == 'OPEN'}
        self.streams, self.latest, self.states, self.jobs = {}, {}, {}, {}
        self.specs, self.stream_configs = {}, {}
        self.books = {}
        self.brokers = {a['id']: a['broker'] for a in db.accounts()}
        self.events = MarketEventQueue(8192)
        self.stopping = threading.Event()
        self.errors: deque[dict[str, Any]] = deque(maxlen=100)
        self.timings: deque[float] = deque(maxlen=2000)
        self.processed = self.dropped = 0
        self.external = BiQuoteProvider(self.submit)
        self.external.fresh_age_ms, self.external.max_age_ms = self.config.fresh_age_ms, self.config.max_age_ms
        self.thread = threading.Thread(target=self._run, name='xauusd-analytics', daemon=True)
        self.thread.start()

    async def start(self):
        if self.config.market_enabled and self.config.external_enabled:
            await self.external.connect()

    async def close(self):
        await self.external.disconnect()
        self.stopping.set()
        await asyncio.to_thread(self.thread.join, 10)
        await asyncio.to_thread(self.store.close)

    def configure(self, changes):
        with self.lock:
            proposed = FeedSettings.model_validate({**self.config.model_dump(), **changes})
            if proposed.symbol and not proposed.primary_source:
                raise ValueError('Choose the XM account for this symbol')
            if proposed.primary_source:
                account = next((a for a in self.db.accounts() if a['id'] == proposed.primary_source), None)
                if not account or account['broker'].upper() != 'XM':
                    raise ValueError('The execution price source must be an existing XM account')
                gold_symbols = symbol_mapping([v for (a, _), v in self.analytics.specs.items() if a == proposed.primary_source])['XAUUSD']['alternatives']
                if proposed.symbol and proposed.symbol not in gold_symbols:
                    raise ValueError('Select an exact discovered XM symbol')
            self.config = proposed
            self.normalizer.max_age_ms, self.normalizer.gap_ms = proposed.max_age_ms, proposed.gap_ms
            self.external.fresh_age_ms, self.external.max_age_ms = proposed.fresh_age_ms, proposed.max_age_ms
            self.store.retention = proposed.retention
            self.db.set_setting('xauusd_feed_configuration', proposed.model_dump())
            stamp = int(time.time()*1000)
            self.store.submit('feed_configuration', 'configuration', '', stamp, str(uuid4()), proposed.model_dump())
        return {**proposed.model_dump(), 'execution_mode': 'PAPER', 'real_money_execution': False}

    async def update(self, changes):
        result = self.configure(changes)
        if self.config.market_enabled and self.config.external_enabled:
            await self.external.connect()
        else:
            await self.external.disconnect()
        return result

    def primary(self):
        accounts = [a for a in self.db.accounts() if a['broker'].upper() == 'XM']
        account = next((a for a in accounts if a['id'] == self.config.primary_source), accounts[0] if accounts else None)
        if not account:
            return None, None
        specs = [v for (a, _), v in self.analytics.specs.items() if a == account['id']]
        choice = self.config.symbol or symbol_mapping(specs)['XAUUSD']['symbol']
        return account['id'], choice

    def submit(self, event):
        if event['kind'] not in ('tick', 'market_tick', 'market_tick_batch', 'external_tick', 'symbols', 'state', 'error', 'book', 'bridge', 'market_data', 'historical_ticks'):
            return
        try:
            self.events.put_nowait((event, int(time.time()*1000)))
        except queue.Full:
            self.dropped += 1

    def _run(self):
        while not self.stopping.is_set() or not self.events.empty():
            try:
                event, received = self.events.get(timeout=.2)
            except queue.Empty:
                continue
            started = time.perf_counter()
            try:
                with self.lock:
                    self.process(event, received)
                self.processed += 1
            except Exception as exc:
                self.errors.append({'code': type(exc).__name__, 'timestamp_ms': received})
            finally:
                self.timings.append((time.perf_counter()-started)*1000)

    def process(self, event, received):
        source, raw, kind = event['account_id'], event['payload'], event['kind']
        if kind == 'market_tick_batch':
            # Preserve the same per-observation analytics; batch only the process transport.
            for observation in raw.get('ticks', []):
                self.process({**event, 'kind': 'market_tick', 'payload': observation}, received)
            return
        if kind == 'bridge':
            self.states.setdefault(source, {})['native_bridge'] = {
                k: raw[k] for k in ('status', 'symbol_sessions', 'received_at_ms', 'last_tick_ms', 'symbols') if k in raw}
            return
        if kind == 'symbols':
            self.brokers.update({a['id']: a['broker'] for a in self.db.accounts()})
            for spec in raw['specs']:
                self.specs[source, spec['name']] = spec
            return
        if kind in ('state', 'error', 'market_data'):
            prior = self.states.get(source, {})
            allowed = ('status', 'code', 'retrying', 'reconnect_delay_seconds', 'last_tick_utc', 'received_ticks', 'clock_method', 'broker_utc_offset_seconds')
            state = {**prior, **{k: raw[k] for k in allowed if k in raw}, 'updated_ms': received}
            if kind == 'market_data':
                # Connector activity (STREAMING/WAITING) is not account connectivity.
                state['feed_status'] = raw.get('status', 'UNKNOWN')
                if 'status' in prior:
                    state['status'] = prior['status']
                else:
                    state.pop('status', None)
            if kind == 'error':
                state['status'] = 'DISCONNECTED'
            state['reconnections'] = prior.get('reconnections', 0) + int(kind == 'state' and raw.get('status') == 'RECONNECTING')
            self.states[source] = state
            self.store.submit('provider_status', source, '', received, str(received), state)
            return
        if kind == 'historical_ticks':
            for row in raw.get('ticks', []):
                self.ingest(source, row, received, historical=True)
            self.jobs[raw['job_id']] = {k: v for k, v in raw.items() if k != 'ticks'}
            while len(self.jobs) > 100:
                self.jobs.pop(next(iter(self.jobs)))
            return
        if not self.config.market_enabled or (source != BIQUOTE_SOURCE and not self.config.xm_enabled) or (source == BIQUOTE_SOURCE and not self.config.external_enabled):
            return
        if kind == 'book':
            if self.config.dom_enabled:
                book = self.books.setdefault((source, raw['symbol']), BookEngine(AnalyticsConfig(max_age_ms=self.config.max_age_ms)))
                if -1000 <= received-int(raw['time_msc']) <= self.config.max_age_ms and book.add(raw, event.get('session_id')):
                    self.store.submit('market_depth_snapshots', source, raw['symbol'], raw['time_msc'],
                                      f"{event.get('session_id')}:{raw.get('source')}:{raw.get('sequence')}:{raw['time_msc']}", raw)
                else:
                    self.store.submit('data_quality_events', source, raw['symbol'], received, str(uuid4()),
                                      {'code': 'INVALID_OR_STALE_DEPTH', 'reason': book.reason})
            return
        # Official connector emits market_tick before the execution freshness filter.
        if kind != 'tick' or raw.get('source') not in ('MT5_PYTHON_COPY_TICKS', 'MT5_POLL_SNAPSHOT', 'MT5_MQL5_COPY_TICKS', 'MT5_MQL5_ON_TICK'):
            self.ingest(source, {**raw, 'session_id': event.get('session_id')}, received)

    def ingest(self, source, raw, received, historical=False):
        # Only market fields are retained; account IDs, logins and credentials are not raw quote data.
        safe = {k: v for k, v in raw.items() if k in ('symbol', 'bid', 'ask', 'last', 'volume', 'volume_real',
            'time', 'time_msc', 'broker_time_msc', 'broker_utc_offset_seconds', 'timestamp', 'flags', 'sequence',
            'tick_ordinal', 'source', 'timestamp_basis', 'marketState', 'stale', 'session_id', 'sequence_scope',
            'raw_time', 'raw_time_msc', 'received_at_ms', 'terminal_received_at_ms',
            'market_session_open', 'market_session_evidence', 'market_session_checked_at_ms')}
        try:
            tick = self.normalizer.normalize(source, {**safe, 'broker': self.brokers.get(source)}, received, historical)
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            code = str(exc) if str(exc) in ('INVALID_PRICE', 'LOCKED_QUOTE', 'CROSSED_QUOTE', 'INVALID_TIMESTAMP', 'NONFINITE_VALUE', 'TIMESTAMP_TIMEZONE_REQUIRED', 'INVALID_SYMBOL') else type(exc).__name__
            self.store.submit('data_quality_events', source, str(safe.get('symbol', '')), received, str(uuid4()),
                              {'code': code, 'raw': safe, 'received_ms': received})
            return None
        self.store.submit('market_ticks', source, tick['symbol'], tick['time_msc'], tick['event_key'], {'tick': tick, 'raw': safe})
        if tick['issues']:
            self.store.submit('data_quality_events', source, tick['symbol'], received, str(uuid4()),
                              {'issues': tick['issues'], 'gap': tick['gap'], 'timestamp_ms': received})
        if historical or set(tick['issues']) & {'DUPLICATE', 'TIMESTAMP_REGRESSION', 'SEQUENCE_REGRESSION', 'FUTURE_TIMESTAMP'}:
            return tick
        key = source, tick['symbol']
        self.latest[key] = tick
        if key not in self.streams:
            spec = self.specs.get(key) or self.analytics.specs.get(key) or {'point': .001, 'trade_tick_size': .001}
            config = self.stream_configs.get(key) or AnalyticsConfig(footprint_seconds=[1, 60, 180, 300, 900, 1800, 3600], max_age_ms=self.config.max_age_ms)
            self.streams[key] = QuoteAnalytics(config, spec)
        stream = self.streams[key]
        stream.add(tick)
        # Persist reproducible derived revisions, at most once per source second.
        second = tick['time_msc']//1000
        if getattr(stream, 'persisted_second', None) != second:
            stream.persisted_second = second
            # Store the forming bar and preceding closed bar revision. Raw
            # ticks retain the full replay; rebuilding 120 chart bars for
            # every symbol/second monopolized ingestion and bloated SQLite.
            result = stream.snapshot(tick['time_msc'], bar_limit=2)
            for table, section in [('footprint_bars', 'footprint'), ('volume_profiles', 'volume_profile'), ('cumulative_delta', 'cvd')]:
                self.store.submit(table, source, tick['symbol'], tick['time_msc'], tick['event_key'],
                                  {'configuration': stream.config.model_dump(), 'data': result[section]})
            if self.config.signals_enabled:
                for signal in stream.signals(received, source):
                    self.store.submit('market_signals', source, tick['symbol'], tick['time_msc'], f"{second}:{signal['kind']}", signal)
            if self.config.automatic_execution and self.config.signals_enabled and source == self.primary()[0]:
                delta = result['cvd']['series'][-1]['delta'] if result['cvd']['series'] else 0
                if abs(delta or 0) >= self.config.signal_delta_threshold:
                    side = 'BUY' if delta > 0 else 'SELL'
                    price, point = tick['ask'] if side == 'BUY' else tick['bid'], stream.step
                    sign = 1 if side == 'BUY' else -1
                    self.paper(source, tick['symbol'], side, self.config.paper_volume,
                               price-sign*point*self.config.paper_stop_points, price+sign*point*self.config.paper_target_points,
                               f'auto:{source}:{tick["symbol"]}:{second//60}')
        self.mark_paper(source, tick)
        return tick

    def latest_for(self, source):
        with self.lock:
            return next((t for (s, _), t in reversed(list(self.latest.items())) if s == source), None)

    def source_status(self, source):
        if source == BIQUOTE_SOURCE:
            return self.external.get_status()
        account: dict[str, Any] = next((a for a in self.db.accounts() if a['id'] == source), {})
        state = self.states.get(source, {})
        return {**state, 'source_id': source, 'broker': account.get('broker'),
                'connection_status': state.get('status', account.get('status', 'UNAVAILABLE')), 'execution_mode': 'PAPER'}

    def quote_health(self, source, symbol, now=None):
        now = int(time.time()*1000) if now is None else now
        latest = self.latest.get((source, symbol))
        age = now-latest['time_msc'] if latest else None
        external = source == BIQUOTE_SOURCE
        connected = (self.external.get_status()['status'] == 'CONNECTED') if external else self.source_status(source)['connection_status'] in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED')
        enabled = self.config.market_enabled and (self.config.external_enabled if external else self.config.xm_enabled)
        evidence = self.states.get(source, {}).get('native_bridge', {}).get('symbol_sessions', {}).get(symbol, {})
        if not evidence and latest:
            evidence = latest
        closed = evidence.get('market_session_open') is False and evidence.get('market_session_evidence') == 'MT5_SYMBOL_SESSION_QUOTE' and 0 <= now-evidence.get('market_session_checked_at_ms', 0) <= 60000
        freshness = ('DISABLED' if not enabled else 'DISCONNECTED' if not connected else 'MARKET_CLOSED' if closed
                     else 'WAITING_FOR_TICKS' if not latest or age is None else 'STALE' if age > self.config.max_age_ms or age < -1000 or 'STALE' in latest['issues']
                     else 'DELAYED' if age > self.config.fresh_age_ms else 'FRESH')
        return {'status': freshness, 'quote_age_ms': age, 'source_timestamp_ms': latest['time_msc'] if latest else None,
                'received_timestamp_ms': latest['received_ms'] if latest else None,
                'connection_status': 'CONNECTED' if connected else 'DISCONNECTED', 'enabled': enabled,
                'market_session_evidence': evidence.get('market_session_evidence') if closed else None,
                'fresh_age_ms': self.config.fresh_age_ms, 'max_age_ms': self.config.max_age_ms}

    def quote_snapshot(self, source, symbol, seconds=60, session='session'):
        if not 1 <= seconds <= 86400:
            raise ValueError('Invalid timeframe')
        with self.lock:
            now = int(time.time()*1000)
            stream = self.streams.get((source, symbol))
            latest = self.latest.get((source, symbol))
            result = stream.snapshot(now, seconds, session) if stream else {}
            health = self.quote_health(source, symbol, now)
            status = 'UNAVAILABLE' if not latest else 'STALE' if now-latest['time_msc'] > self.config.max_age_ms or 'STALE' in latest['issues'] else 'DEGRADED' if latest['issues'] else 'LIVE'
            if not self.config.market_enabled or (not self.config.xm_enabled and source != BIQUOTE_SOURCE) or (source == BIQUOTE_SOURCE and not self.config.external_enabled):
                status = 'DISABLED'
            elif source == BIQUOTE_SOURCE and self.external.get_status()['status'] != 'CONNECTED':
                status = 'DISCONNECTED'
            elif source != BIQUOTE_SOURCE and self.source_status(source)['connection_status'] not in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED'):
                status = 'DISCONNECTED'
            if health['status'] == 'MARKET_CLOSED':
                status = 'MARKET_CLOSED'
            if result:
                for section, enabled in [('footprint', self.config.footprint_enabled), ('cvd', self.config.delta_enabled)]:
                    result[section]['status'] = ('ESTIMATED' if status == 'LIVE' else status) if enabled else 'DISABLED'
                    if not enabled:
                        result[section]['bars' if section == 'footprint' else 'series'] = []
                if not self.config.profile_enabled:
                    result['volume_profile'] = {'available': False, 'levels': [], 'status': 'DISABLED'}
                result['analytics'] = {'status': status, 'events': stream.signals(now, source) if stream is not None and self.config.signals_enabled else [],
                                       'method': 'QUOTE_PROXY', 'warning': ESTIMATE_NOTE}
            return {**result, 'status': status, 'quote': latest, 'price': (latest['bid']+latest['ask'])/2 if latest else None,
                    'configuration': stream.config.model_dump() if stream else AnalyticsConfig().model_dump(),
                    'classification_note': ESTIMATE_NOTE, 'analytics_mode': 'ESTIMATED',
                    'quote_age_ms': health['quote_age_ms'], 'quote_status': health['status'], 'quote_health': health,
                    'received_events': stream.observed if stream else 0,
                    'transport_source': latest.get('transport_source') if latest else None}

    def configure_chart(self, source, symbol, settings):
        with self.lock:
            config = AnalyticsConfig.model_validate(settings)
            self.stream_configs[source, symbol] = config
            previous = self.streams.get((source, symbol))
            if previous:
                rebuilt = QuoteAnalytics(config, previous.spec)
                for tick in previous.ticks:
                    rebuilt.add(tick)
                self.streams[source, symbol] = rebuilt

    def comparison(self):
        source, symbol = self.primary()
        xm, external = self.latest.get((source, symbol)), self.latest.get((BIQUOTE_SOURCE, 'XAUUSD'))
        now = int(time.time()*1000)
        primary_health = self.quote_health(source, symbol, now)
        secondary_health = self.quote_health(BIQUOTE_SOURCE, 'XAUUSD', now)
        fresh = bool(primary_health['status'] in ('FRESH', 'DELAYED') and secondary_health['status'] in ('FRESH', 'DELAYED')
                     and self.config.market_enabled and self.config.xm_enabled and self.config.external_enabled
                     and self.external.state == 'CONNECTED'
                     and self.source_status(source)['connection_status'] in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED')
                     and xm and external and all(not t['issues'] and 0 <= now-t['time_msc'] <= self.config.max_age_ms for t in (xm, external)))
        comparison_status = ('AVAILABLE' if fresh else 'SECONDARY_FEED_UNAVAILABLE' if not external or secondary_health['status'] in ('DISABLED', 'DISCONNECTED', 'WAITING_FOR_TICKS')
                             else 'PRIMARY_FEED_UNAVAILABLE' if primary_health['status'] in ('DISABLED', 'DISCONNECTED', 'WAITING_FOR_TICKS')
                             else 'SECONDARY_FEED_STALE' if secondary_health['status'] not in ('FRESH', 'DELAYED') else 'PRIMARY_FEED_STALE')
        return {'primary_source': source, 'primary_symbol': symbol, 'xm': xm, 'external': external,
                'status': comparison_status, 'primary_health': primary_health, 'secondary_health': secondary_health,
                'mid_difference': ((xm['bid']+xm['ask'])-(external['bid']+external['ask']))/2 if fresh and xm is not None and external is not None else None,
                'timestamp_difference_ms': xm['time_msc']-external['time_msc'] if xm and external else None,
                'sources_combined': False, 'external_use': 'COMPARISON_ONLY'}

    def diagnostics(self):
        with self.lock:
            times = sorted(self.timings)
            source, symbol = self.primary()
            primary_health = self.quote_health(source, symbol)
            return {'configuration': {**self.config.model_dump(), 'execution_mode': 'PAPER'},
                    'comparison': self.comparison(), 'xm': {**self.source_status(source), 'quote_status': primary_health['status'],
                        'quote_age_ms': primary_health['quote_age_ms'], 'quote_health': primary_health}, 'external': self.external.get_status(),
                    'capabilities': self.external.get_capabilities(), 'storage': self.store.health(),
                    'statistics': self.quote_snapshot(source, symbol).get('statistics', {}),
                    'quality_events': self.store.read('data_quality_events', source or '', symbol or '', limit=100),
                    'jobs': list(self.jobs.values())[-20:], 'last_errors': list(self.errors)[-10:],
                    'performance': {'processed_events': self.processed, 'dropped_events': self.dropped,
                        'queue_length': self.events.qsize(), 'measured_processing_p95_ms': times[int((len(times)-1)*.95)] if times else None,
                        'sample_count': len(times)}, 'automatic_real_money_execution': False}

    def records(self, source, symbol, start=0, end=4102444800000, count=5000):
        if start < 0 or start >= end or not 1 <= count <= 20000:
            raise ValueError('Invalid historical range or record count')
        return self.store.read('market_ticks', source, symbol, start, end, count)

    def replay(self, source, symbol, start, end, seconds=60, count=5000):
        rows = self.records(source, symbol, start, end, count)
        config = self.stream_configs.get((source, symbol)) or AnalyticsConfig(footprint_seconds=[1, 60, 180, 300, 900, 1800, 3600])
        stream = QuoteAnalytics(config, self.specs.get((source, symbol)) or self.analytics.specs.get((source, symbol)) or {'point': .001})
        for row in rows:
            if not set(row['tick']['issues']) & {'DUPLICATE', 'TIMESTAMP_REGRESSION', 'FUTURE_TIMESTAMP'}:
                stream.add(row['tick'])
        now = rows[-1]['tick']['time_msc'] if rows else end
        result = {**stream.snapshot(now, seconds), 'status': 'RECORDED_REPLAY', 'source_id': source, 'symbol': symbol,
                  'records': len(rows), 'record_limit_reached': len(rows) == count, 'automatic_execution': False,
                  'timeframe_seconds': seconds, 'data_quality': 'ESTIMATED', 'coverage': 'STORED_QUOTES_ONLY',
                  'analytics': {'status': 'RECORDED_REPLAY', 'events': stream.signals(now, source)},
                  'dom': {'status': 'UNAVAILABLE'}, 'heatmap': {'status': 'UNAVAILABLE', 'snapshots': []},
                  'imbalance': {'status': 'UNAVAILABLE', 'series': []}}
        from ..microstructure.flow import BookEngine
        book = BookEngine(config)
        for depth in self.store.read('market_depth_snapshots', source, symbol, start, end, count):
            book.add(depth, 'RECORDED_REPLAY')
        dom = book.snapshot(now)
        result.update(dom=dom, heatmap={'status': dom['status'], 'snapshots': dom['heatmap']},
                      imbalance={'status': dom['status'], 'series': dom['series'], 'value': dom['imbalance']})
        self.store.submit('historical_replay_sessions', source, symbol, int(time.time()*1000), str(uuid4()),
                          {'start_ms': start, 'end_ms': end, 'count': len(rows), 'configuration': config.model_dump()})
        return result

    def paper(self, source, symbol, side, volume, sl, tp, key):
        """Atomic idempotent decision log; fills are explicit quote-based paper models."""
        with self.lock, self.store.connection() as db:
            event_key = 'paper:'+key
            previous = db.execute('SELECT payload FROM market_signals WHERE source=? AND symbol=? AND event_key=?', (source, symbol, event_key)).fetchone()
            if previous:
                existing = json.loads(previous[0])
                if existing.get('state') == 'OPEN':
                    self.open_paper.add((source, symbol))
                return existing
            tick = self.latest.get((source, symbol))
            spec = self.specs.get((source, symbol)) or self.analytics.specs.get((source, symbol), {})
            account: dict[str, Any] = next((a for a in self.db.accounts() if a['id'] == source), {})
            reasons, now = [], int(time.time()*1000)
            if (source, symbol) != self.primary():
                reasons.append('XM_PRIMARY_REQUIRED')
            if not self.config.market_enabled or not self.config.xm_enabled:
                reasons.append('FEED_DISABLED')
            if self.source_status(source).get('connection_status') not in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED'):
                reasons.append('PRIMARY_DISCONNECTED')
            if not tick or not 0 <= now-tick['time_msc'] <= self.config.max_age_ms or tick['issues']:
                reasons.append('INVALID_OR_STALE_TICK')
            if self.store.health()['status'] != 'OK' or self.dropped:
                reasons.append('STORAGE_OR_FEED_LOSS')
            permissions = (account.get('snapshot') or {}).get('account', {})
            if not permissions.get('trade_allowed') or not permissions.get('trade_expert'):
                reasons.append('ACCOUNT_PERMISSION_REQUIRED')
            mode = spec.get('trade_mode', 0)
            if mode != 4 and not (mode == 1 and side == 'BUY' or mode == 2 and side == 'SELL'):
                reasons.append('SYMBOL_PERMISSION_REQUIRED')
            if side not in ('BUY', 'SELL') or any(not math.isfinite(v) or v <= 0 for v in (volume, sl, tp)):
                reasons.append('INVALID_ORDER')
            point, step = float(spec.get('point') or 0), float(spec.get('volume_step') or 0)
            if not step or not float(spec.get('volume_min', 0)) <= volume <= float(spec.get('volume_max', 0)) or abs(volume/step-round(volume/step)) > 1e-6:
                reasons.append('INVALID_VOLUME')
            entry = tick['ask' if side == 'BUY' else 'bid'] if tick else None
            if tick and (not point or tick['spread']/point > self.config.max_spread_points):
                reasons.append('SPREAD_LIMIT')
            minimum = float(spec.get('trade_stops_level') or 0)*point
            if entry and tick is not None and not ((sl < tick['bid'] and tp > tick['ask'] and tick['bid']-sl >= minimum and tp-tick['bid'] >= minimum) if side == 'BUY' else (sl > tick['ask'] and tp < tick['bid'] and sl-tick['ask'] >= minimum and tick['ask']-tp >= minimum)):
                reasons.append('INVALID_STOPS')
            value, size = float(spec.get('trade_tick_value_loss') or spec.get('trade_tick_value') or 0), float(spec.get('trade_tick_size') or 0)
            risk = abs(entry-sl)/size*value*volume if entry and size and value else None
            if risk is None or risk > self.config.paper_equity*self.config.paper_risk_percent/100:
                reasons.append('RISK_LIMIT_OR_SPEC_UNAVAILABLE')
            open_rows = [json.loads(r[0]) for r in db.execute("SELECT payload FROM market_signals WHERE event_key LIKE 'paper:%'")]
            opened = [r for r in open_rows if r.get('state') == 'OPEN']
            if len(opened) >= self.config.paper_max_positions:
                reasons.append('POSITION_LIMIT')
            if risk and risk+sum(r.get('risk', 0) for r in opened) > self.config.paper_equity*self.config.paper_risk_percent/100:
                reasons.append('AGGREGATE_RISK_LIMIT')
            result = {'id': key, 'source_id': source, 'symbol': symbol, 'mode': 'PAPER', 'state': 'REJECTED' if reasons else 'OPEN',
                      'side': side, 'volume': volume, 'entry': entry, 'stop_loss': sl, 'take_profit': tp, 'risk': risk,
                      'timestamp_ms': now, 'reasons': reasons, 'fill_model': 'Observed ask for buys / bid for sells; no commission or slippage model',
                      'broker_order_sent': False}
            db.execute('INSERT INTO market_signals(source,symbol,stamp,event_key,payload) VALUES(?,?,?,?,?)',
                       (source, symbol, now, event_key, json.dumps(result, allow_nan=False)))
            if result['state'] == 'OPEN':
                self.open_paper.add((source, symbol))
            return result

    def paper_records(self):
        with self.store.connection() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT payload FROM market_signals WHERE event_key LIKE 'paper:%' ORDER BY id DESC LIMIT 100")]

    def mark_paper(self, source, tick):
        key = source, tick['symbol']
        if key not in self.open_paper:
            return
        if tick['data_quality'] != 'VALID' or not 0 <= int(time.time()*1000)-tick['time_msc'] <= self.config.max_age_ms:
            return
        still_open = False
        with self.store.connection() as db:
            rows = db.execute("SELECT id,payload FROM market_signals WHERE source=? AND symbol=? AND event_key LIKE 'paper:%'", (source, tick['symbol'])).fetchall()
            for row_id, payload in rows:
                order = json.loads(payload)
                if order['state'] != 'OPEN':
                    continue
                price = tick['bid'] if order['side'] == 'BUY' else tick['ask']
                hit_sl = price <= order['stop_loss'] if order['side'] == 'BUY' else price >= order['stop_loss']
                hit_tp = price >= order['take_profit'] if order['side'] == 'BUY' else price <= order['take_profit']
                if hit_sl or hit_tp:
                    order.update(state='CLOSED', exit=price, closed_ms=tick['time_msc'], close_reason='STOP_LOSS' if hit_sl else 'TAKE_PROFIT')
                    db.execute('UPDATE market_signals SET payload=? WHERE id=?', (json.dumps(order), row_id))
                else:
                    still_open = True
        if not still_open:
            self.open_paper.discard(key)
