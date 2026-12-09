import copy
import math
import queue
import threading
import time
from collections import Counter, deque
from typing import Any

import psutil

from ..orderflow.provenance import envelope
from .config import AnalyticsConfig
from .filter import micro_confirmation
from .flow import BookEngine, FootprintEngine, executed_trade
from .gate import write_gate
from .identity import ObservationIdentities
from .profile import ProfileEngine
from .storage import AnalyticsHistory
from .vwap import VWAPEngine


def percentiles(values):
    ordered = sorted(values)
    return {f'p{n}': ordered[min(len(ordered) - 1, math.ceil(len(ordered) * n / 100) - 1)] if ordered else None for n in (50, 95, 99)}


class StreamAnalytics:
    def __init__(self, config, spec, session=None):
        self.config, self.spec, self.session = config, spec, session
        self.tick_size = float(spec.get('trade_tick_size') or spec.get('point') or 0)
        if self.tick_size <= 0:
            raise ValueError('Broker symbol tick size required')
        self.vwap = VWAPEngine(config)
        self.profile = ProfileEngine(config, self.tick_size)
        self.flow = FootprintEngine(config, self.tick_size)
        self.book = BookEngine(config)
        self.observations: deque[tuple[float, float, int]] = deque(maxlen=20000)
        self.last_tick = None
        self.last_sequence = 0
        self.tick_observations = ObservationIdentities()
        self.last_trade_sequence = -1
        self.last_trade_ms = 0
        self.trade_complete = True
        self.counters: Counter[str] = Counter()
        self.trend = None
        self.trend_ms = None
        self.dirty = True

    def tick(self, payload, session, now_ms):
        stamp, sequence = int(payload['time_msc']), int(payload['sequence'])
        if self.session is None:
            self.session = session
        if session != self.session:
            self.counters['wrong_session'] += 1
            return False
        if self.last_tick and (sequence <= self.last_sequence or stamp < self.last_tick['time_msc']):
            self.counters['duplicate_or_out_of_order'] += 1
            return False
        if stamp > now_ms + 1000 or now_ms - stamp > 5000:
            self.counters['invalid_age'] += 1
            return False
        bid, ask = float(payload['bid']), float(payload['ask'])
        if not all(math.isfinite(v) for v in (bid, ask)) or bid <= 0 or ask < bid:
            self.counters['invalid_quote'] += 1
            return False
        # Worker sequence is a delivery sequence, not a broker observation ID.
        # Deduplicate the raw broker fields across native/Python handover while
        # retaining the canonical CopyTicks ordinal for distinct same-ms rows.
        # Without an ordinal, identical raw observations cannot be distinguished.
        try:
            quantities = tuple(float(payload.get(name) or 0) for name in ('last', 'volume', 'volume_real'))
            if not all(math.isfinite(v) and v >= 0 for v in quantities):
                raise ValueError('Invalid tick quantities')
            ordinal = payload.get('tick_ordinal')
            if ordinal is not None and (isinstance(ordinal, bool) or int(ordinal) != ordinal or ordinal < 1):
                raise ValueError('Invalid tick ordinal')
            identity = (payload.get('symbol'), int(payload.get('broker_time_msc') or stamp), bid, ask,
                        *quantities, int(payload['flags']) if payload.get('flags') is not None else None)
        except (ValueError, TypeError, OverflowError):
            self.counters['invalid_observation'] += 1
            return False
        self.last_sequence = sequence
        _, duplicate = self.tick_observations.observe(identity, ordinal)
        if duplicate:
            self.counters['duplicate_observations'] += 1
            return False
        self.last_tick, self.last_sequence = dict(payload), sequence
        trade = executed_trade(payload, self.config.infer_trade_side)
        if trade:
            self.flow.add(trade)
        weight = 1.0 if self.config.volume_source == 'QUOTE_COUNT' else trade['volume'] if trade else None
        price = {'BID': bid, 'ASK': ask, 'MID': (bid + ask) / 2,
                 'TRADE': trade['price'] if trade else None}[self.config.price_source]
        if price is not None and weight is not None:
            self.vwap.add(price, weight, stamp)
            self.profile.add(price, weight, stamp)
            if len(self.observations) == self.observations.maxlen:
                self.counters['observation_retention_evicted'] += 1
            self.observations.append((price, weight, stamp))
        self.counters['ticks'] += 1
        self.counters['executed_trades' if trade else 'quote_only_updates'] += 1
        self.dirty = True
        return True

    def trade(self, payload, now_ms, historical=False):
        stamp, sequence = int(payload['time_msc']), int(payload['sequence'])
        if sequence <= self.last_trade_sequence or stamp < self.last_trade_ms:
            self.counters['duplicate_or_out_of_order_trades'] += 1
            return False
        if not historical and (stamp > now_ms + 1000 or now_ms - stamp > 5000):
            self.counters['invalid_trade_age'] += 1
            return False
        if (payload.get('source') != 'BINANCE_SPOT_AGGTRADE'
                or payload.get('side_method') != 'BINANCE_BUYER_IS_MAKER'
                or payload.get('side') not in ('BUY', 'SELL')
                or payload.get('quality') != 'EXCHANGE_TRADE'
                or payload.get('provenance', {}).get('validation_status') != 'VALIDATED'):
            self.counters['invalid_exchange_trade'] += 1
            return False
        price, weight = float(payload['price']), float(payload['volume'])
        if not all(math.isfinite(v) and v > 0 for v in (price, weight)):
            return False
        self.flow.add(payload)
        self.vwap.add(price, weight, stamp)
        self.profile.add(price, weight, stamp)
        self.observations.append((price, weight, stamp))
        self.last_trade_sequence, self.last_trade_ms = sequence, stamp
        self.counters['executed_trades'] += 1
        self.dirty = True
        return True

    def bars(self, payload):
        if payload.get('timeframe') != 'H1' or payload.get('time_basis') != 'UTC':
            return
        closed = [b for b in payload.get('bars', []) if b.get('closed', True)]
        if len(closed) >= 20:
            prices = [float(b['close']) for b in closed[-20:]]
            fast, slow = sum(prices[-5:]) / 5, sum(prices) / 20
            self.trend = 1 if fast > slow else -1 if fast < slow else 0
            self.trend_ms = (closed[-1]['time'] + 3600) * 1000
            self.dirty = True

    def snapshot(self, now_ms, connected=True, complete=True):
        quote = self.last_tick
        fresh = bool(quote and now_ms - quote['time_msc'] <= self.config.max_age_ms)
        estimated = self.config.volume_source == 'QUOTE_COUNT'
        status = 'DISCONNECTED' if not connected else 'STALE' if quote and not fresh else 'ESTIMATED' if quote and estimated else 'LIVE' if quote else 'UNAVAILABLE'
        source_now = now_ms + self.spec.get('clock_offset_ms', 0)
        vwap, profiles, flow, book = self.vwap.snapshot(), self.profile.snapshot(), self.flow.snapshot(source_now), self.book.snapshot(source_now)
        if not self.trade_complete:
            flow['status'] = 'UNAVAILABLE'
            flow['reason'] = 'Unobserved trade ID gap; coverage is incomplete'
            flow['coverage_complete'] = False
        if not complete:
            status = 'UNAVAILABLE'
        if not connected:
            book['status'] = flow['status'] = flow['tape_status'] = 'DISCONNECTED'
        if not complete:
            book['status'] = flow['status'] = flow['tape_status'] = 'UNAVAILABLE'
        if book['status'] != 'LIVE':
            book['imbalance'] = None
        quote_price = (float(quote['bid']) + float(quote['ask'])) / 2 if quote else None
        spread = (float(quote['ask']) - float(quote['bid'])) / float(self.spec.get('point') or self.tick_size) if quote else None
        session = vwap.get('session', {})
        zones = profiles.get('session', {})
        quality = 'ESTIMATED' if estimated else 'ACTUAL'
        if not vwap and fresh:
            status = 'UNAVAILABLE'
        factors: dict[str, Any] = {name: None for name in self.config.filter_weights}
        if self.trend_ms is not None and 0 <= now_ms - self.trend_ms <= 7200000:
            factors['trend'] = {'value': self.trend, 'quality': 'ACTUAL', 'method': 'closed_H1_SMA5_vs_SMA20'}
        if quote_price is not None and session.get('available'):
            factors['vwap'] = {'value': 1 if quote_price > session['vwap'] else -1 if quote_price < session['vwap'] else 0, 'quality': quality}
            z = session.get('distance_stddev')
            if z is not None:
                factors['deviation'] = {'value': 0 if abs(z) > 3 else factors['vwap']['value'], 'quality': quality}
        for name, key in (('volume_profile', 'volume'), ('market_profile', 'tpo')):
            area = zones.get(key, {})
            if quote_price is not None and area.get('poc') is not None:
                factors[name] = {'value': 1 if quote_price > area['vah'] else -1 if quote_price < area['val'] else 0, 'quality': quality}
        if book['status'] == 'LIVE' and book['imbalance'] is not None:
            factors['book'] = {'value': book['imbalance'], 'quality': 'ACTUAL'}
        if flow['status'] in ('LIVE', 'ESTIMATED') and flow['cvd'] is not None:
            factors['delta'] = {'value': 1 if flow['cvd'] > 0 else -1 if flow['cvd'] < 0 else 0, 'quality': 'ESTIMATED' if flow['inferred_volume'] else 'ACTUAL'}
        if flow['absorption'] and flow['status'] == 'LIVE':
            factors['absorption'] = {'value': -1 if flow['absorption'].startswith('BUYING') else 1,
                'quality': 'ACTUAL', 'method': 'POTENTIAL_ABSORPTION_FROM_OBSERVED_EXECUTIONS',
                'statistically_calibrated': False}
        profile_drops = sum(p.get('rejected_levels', 0) for p in profiles.values())
        confirmation = micro_confirmation(factors, self.config, fresh=fresh and connected,
            spread_ok=spread is not None and spread <= self.config.max_spread_points,
            data_complete=complete and not profile_drops and not self.flow.level_overflows)
        return {'status': status, 'configuration': self.config.model_dump(), 'session_id': self.session,
                'source': quote.get('source') if quote else None, 'quote': quote,
                'price': quote_price, 'spread_points': spread,
                'last_ms': quote['time_msc'] if quote else None,
                'volume_method': 'OBSERVED_QUOTE_COUNT_ESTIMATE' if estimated else 'GENUINE_EXECUTED_TRADE_VOLUME',
                'coverage': 'PARTIAL: observed since connection/configuration, not a complete historical session',
                'vwap': {'status': status if vwap else 'UNAVAILABLE', 'windows': vwap},
                'profiles': {'status': 'UNAVAILABLE' if profile_drops else status if profiles else 'UNAVAILABLE', 'windows': profiles},
                'book': book, 'footprint': flow, 'micro_filter': confirmation,
                'counters': dict(self.counters), 'tick_size': self.tick_size,
                'unpersisted_profile_overflows': self.profile.unpersisted_overflows,
                'range_retention': len(self.observations), 'generated_at_ms': now_ms}


class AnalyticsService:
    def __init__(self, path, capacity=4096):
        self.history = AnalyticsHistory(path)
        self.configs = {k: AnalyticsConfig.model_validate(v) for k, v in self.history.configurations().items()}
        self.queue: queue.Queue[tuple[int, dict[str, Any]]] = queue.Queue(maxsize=capacity)
        self.lock = threading.RLock()
        self.streams: dict[tuple[str, str], StreamAnalytics] = {}
        self.specs: dict[tuple[str, str], dict[str, Any]] = self.history.specifications()
        self.sessions = {}
        self.identities = {}
        self.connected = {}
        self.cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.gate_directory = self.history.path.parent / 'gates'
        self.counters: Counter[str] = Counter()
        self.metrics: dict[str, deque[float]] = {k: deque(maxlen=2048) for k in ('feed_ms', 'queue_ms', 'tick_ms', 'dom_ms', 'analytics_ms', 'dashboard_ms')}
        self.overloaded_accounts = set()
        self.last_error = None
        self.last_history = 0.
        self.cpu_percent = 0.
        self.last_cpu = 0.
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name='microstructure-engine', daemon=True)
        self.thread.start()

    def submit(self, event):
        if event.get('kind') in ('tick', 'book') and 'provenance' not in event['payload']:
            payload = dict(event['payload'])
            now = int(time.time() * 1000)
            identity = self.identities.get(event['account_id'], {})
            kind = event['kind']
            try:
                payload['provenance'] = envelope(event['account_id'], identity.get('broker', 'MT5_BROKER'),
                    payload['symbol'], 'TICK' if kind == 'tick' else 'DOM',
                    'BROKER_TICK' if kind == 'tick' else 'BROKER_DOM' if payload.get('levels') else 'UNAVAILABLE',
                    None if payload.get('timestamp_method') == 'LOCAL_RECEIPT_POLL' else int(payload.get('broker_time_msc') or payload['time_msc']),
                    now, payload.get('sequence'), normalized_ms=int(payload['time_msc']),
                    normalization_method='BROKER_UTC_OFFSET' if payload.get('broker_time_msc') else 'SOURCE_UTC_OR_LOCAL_RECEIPT',
                    broker_utc_offset_seconds=payload.get('broker_utc_offset_seconds'),
                    terminal_identity=event.get('session_id'), original_source=payload.get('source'),
                    tick_size=self.specs.get((event['account_id'], payload['symbol']), {}).get('trade_tick_size'),
                    quantity_unit='BROKER_SUPPLIED_UNITS', timestamp_resolution_ms=1000 if payload.get('source') == 'MT5_MQL5_MARKET_BOOK' else 1)
                event = {**event, 'payload': payload}
            except (ValueError, KeyError, TypeError):
                self.counters['invalid_provenance'] += 1
                return False
        try:
            self.queue.put_nowait((time.perf_counter_ns(), event))
            self.counters['submitted'] += 1
            self.counters['max_queue_depth'] = max(self.counters['max_queue_depth'], self.queue.qsize())
            return True
        except queue.Full:
            self.counters['dropped_events'] += 1
            self.overloaded_accounts.add(event['account_id'])
            return False

    def configure(self, account, symbol, settings):
        key = (account, symbol)
        with self.lock:
            if key not in self.specs:
                raise ValueError('Connect the broker and select a discovered symbol first')
            config = AnalyticsConfig.model_validate(settings)
            if not self.history.submit(account, symbol, 'config', int(time.time() * 1000), config.model_dump()):
                raise ValueError('History queue is full; configuration was not applied')
            self.configs[key] = config
            previous = self.streams.get(key)
            rebuilt = StreamAnalytics(config, self.specs[key], self.sessions.get(account))
            # Re-bin the retained real observations when changing chart settings.
            # A change of price/quantity methodology requires a new observed window.
            if previous and (config.price_source, config.volume_source) == (previous.config.price_source, previous.config.volume_source):
                for price, weight, stamp in previous.observations:
                    rebuilt.vwap.add(price, weight, stamp)
                    rebuilt.profile.add(price, weight, stamp)
                    rebuilt.observations.append((price, weight, stamp))
                for trade in previous.flow.tape:
                    rebuilt.flow.add(trade)
                for name in ('last_tick', 'last_sequence', 'tick_observations', 'last_trade_sequence', 'last_trade_ms', 'trade_complete', 'trend', 'trend_ms'):
                    setattr(rebuilt, name, copy.deepcopy(getattr(previous, name)))
                rebuilt.counters.update(previous.counters)
                rebuilt.counters['configuration_rebuilt_observations'] = len(rebuilt.observations)
                rebuilt.book = copy.deepcopy(previous.book)
                rebuilt.book.config = config
            self.streams[key] = rebuilt
            self.cache.pop(key, None)
            return config.model_dump()

    def _stream(self, account, symbol):
        key = (account, symbol)
        if key not in self.streams and key in self.specs:
            defaults = AnalyticsConfig(price_source='TRADE', volume_source='REAL_TRADES',
                ticks_per_level=100, imbalance_min_volume=.01, large_trade_volume=1,
                large_order_volume=5, max_spread_points=1000) if account == 'exchange:binance:spot' or self.specs[key].get('market_type') == 'EXCHANGE' else AnalyticsConfig()
            self.streams[key] = StreamAnalytics(self.configs.get(key, defaults), self.specs[key], self.sessions.get(account))
        return self.streams.get(key)

    def process(self, event):
        account, payload, kind = event['account_id'], event['payload'], event['kind']
        session = event.get('session_id')
        now_ms = int(time.time() * 1000)
        if kind == 'symbols':
            for spec in payload['specs']:
                self.specs[(account, spec['name'])] = spec
                self.history.submit(account, spec['name'], 'spec', now_ms, spec)
            return
        if kind == 'state':
            self.connected[account] = payload['status'] in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED')
            if session and self.sessions.get(account) != session:
                self.overloaded_accounts.discard(account)
                self.sessions[account] = session
                for key in [k for k in self.streams if k[0] == account]:
                    old = self.streams[key]
                    self.history.submit(*key, 'profile', now_ms, self.profile_record(old))
                    self.streams[key] = StreamAnalytics(old.config, old.spec, session)
                    self.cache.pop(key, None)
            return
        if kind == 'feed_overflow':
            self.overloaded_accounts.add(account)
            self.counters['worker_dropped_events'] += payload['dropped']
            return
        if kind == 'bridge':
            if payload.get('dropped', 0) or payload.get('overflowed'):
                self.overloaded_accounts.add(account)
                self.counters['native_feed_gap_observations'] += 1
            return
        stream = self._stream(account, payload.get('symbol'))
        if stream is None:
            self.counters['unconfigured_symbol'] += 1
            return
        if session and stream.session and stream.session != session:
            self.counters['wrong_session'] += 1
            return
        if kind == 'tick':
            started = time.perf_counter_ns()
            if stream.tick(payload, session, now_ms):
                self.metrics['feed_ms'].append(max(0, now_ms - payload['time_msc']))
                if now_ms < payload['time_msc']:
                    self.counters['broker_clock_lead_observations'] += 1
                self.history.submit(account, payload['symbol'], 'tick', payload['time_msc'], payload)
            self.metrics['tick_ms'].append((time.perf_counter_ns() - started) / 1e6)
        elif kind == 'book':
            if payload.get('truncated'):
                self.overloaded_accounts.add(account)
            started = time.perf_counter_ns()
            stream.dirty = True
            if stream.book.add(payload, session):
                stream.dirty = True
                self.history.submit(account, payload['symbol'], 'book', payload['time_msc'], payload)
            self.metrics['dom_ms'].append((time.perf_counter_ns() - started) / 1e6)
        elif kind == 'trade':
            started = time.perf_counter_ns()
            source_now = now_ms + stream.spec.get('clock_offset_ms', 0)
            if stream.trade(payload, source_now):
                self.metrics['feed_ms'].append(max(0, source_now - payload['time_msc']))
                self.history.submit(account, payload['symbol'], 'trade', payload['time_msc'], payload)
            self.metrics['tick_ms'].append((time.perf_counter_ns() - started) / 1e6)
        elif kind == 'trade_gap':
            stream.trade_complete = False
            stream.dirty = True
        elif kind == 'bars':
            stream.bars(payload)
        self.counters['processed'] += 1

    @staticmethod
    def profile_record(stream):
        return {'configuration': stream.config.model_dump(), 'session_id': stream.session,
                'status': 'ESTIMATED' if stream.config.volume_source == 'QUOTE_COUNT' else 'HISTORICAL',
                'windows': stream.profile.snapshot(), 'coverage': 'OBSERVED_SINCE_CONNECTION'}

    def _publish(self):
        now_ms = int(time.time() * 1000)
        started = time.perf_counter_ns()
        for key, stream in self.streams.items():
            if stream.dirty or key not in self.cache:
                self.cache[key] = {**stream.snapshot(now_ms, self.connected.get(key[0], False), key[0] not in self.overloaded_accounts),
                                   'account_id': key[0], 'symbol': key[1]}
                stream.dirty = False
            if stream.config.execution_veto:
                decision = stream.snapshot(now_ms, self.connected.get(key[0], False), key[0] not in self.overloaded_accounts)['micro_filter']
                quote = stream.last_tick
                fresh = bool(quote and now_ms - quote['time_msc'] <= stream.config.max_age_ms)
                if not fresh or not self.connected.get(key[0]) or key[0] in self.overloaded_accounts:
                    decision = {'decision': 'DATA UNAVAILABLE'}
                write_gate(self.gate_directory, key[0], key[1], stream.config, decision, now_ms,
                           quote['time_msc'] if quote else 0)
            while stream.profile.completed:
                self.history.submit(*key, 'profile', now_ms, stream.profile.completed.popleft())
        self.metrics['analytics_ms'].append((time.perf_counter_ns() - started) / 1e6)
        if time.monotonic() - self.last_history > 60:
            for key, stream in self.streams.items():
                self.history.submit(*key, 'profile', now_ms, self.profile_record(stream))
            self.last_history = time.monotonic()

    def _run(self):
        last_publish = 0.
        while not self.stop.is_set() or not self.queue.empty():
            try:
                queued, event = self.queue.get(timeout=.1)
                with self.lock:
                    self.metrics['queue_ms'].append((time.perf_counter_ns() - queued) / 1e6)
                    self.process(event)
                    self.queue.task_done()
            except queue.Empty:
                pass
            except Exception as error:
                self.last_error = type(error).__name__
                self.counters['processing_errors'] += 1
                self.overloaded_accounts.add(event['account_id'])
                self.queue.task_done()
            if time.monotonic() - last_publish >= .25:
                try:
                    with self.lock:
                        self._publish()
                except Exception as error:
                    self.last_error = type(error).__name__
                    self.counters['snapshot_errors'] += 1
                    self.overloaded_accounts.update(k[0] for k in self.streams)
                last_publish = time.monotonic()

    def snapshot(self, account, symbol):
        with self.lock:
            cached = self.cache.get((account, symbol))
            if cached and 'profiles' in cached:
                # Full aggregated profiles remain in memory/history. Stream only a
                # bounded view around POC to limit serialization and browser work.
                windows = {}
                for name, profile in cached['profiles']['windows'].items():
                    levels = profile.get('levels', [])
                    poc = profile.get('volume', {}).get('poc')
                    center = next((i for i, level in enumerate(levels) if level['price'] == poc), 0)
                    start = max(0, min(center - 64, len(levels) - 128))
                    windows[name] = {**profile, 'levels': levels[start:start + 128],
                                     'total_levels': len(levels), 'display_scope': 'UP_TO_128_LEVELS_AROUND_POC'}
                cached = {**cached, 'profiles': {**cached['profiles'], 'windows': windows}}
            cached = cached or {
                'status': 'NOT CONFIGURED', 'account_id': account, 'symbol': symbol,
                'configuration': self.configs.get((account, symbol), AnalyticsConfig()).model_dump(),
                'reason': 'Connect the account and subscribe to this instrument; waiting for broker observations'}
            result = copy.deepcopy(cached)
            now_ms = int(time.time() * 1000)
            if not self.connected.get(account, False):
                result['status'] = 'DISCONNECTED'
            elif result.get('last_ms') and now_ms - result['last_ms'] > result['configuration']['max_age_ms']:
                result['status'] = 'STALE'
            for panel in ('book', 'footprint'):
                value = result.get(panel, {})
                source_now = now_ms + self.specs.get((account, symbol), {}).get('clock_offset_ms', 0)
                if value.get('last_ms') and source_now - value['last_ms'] > result['configuration']['max_age_ms']:
                    if value.get('status') in ('LIVE', 'ESTIMATED'):
                        value['status'] = 'STALE'
                    if panel == 'footprint' and value.get('tape_status') in ('LIVE', 'ESTIMATED'):
                        value['tape_status'] = 'STALE'
            if result['status'] in ('STALE', 'DISCONNECTED'):
                for panel in ('vwap', 'profiles', 'book', 'footprint'):
                    if panel in result and result[panel]['status'] != 'UNAVAILABLE':
                        result[panel]['status'] = result['status']
                        if panel == 'footprint':
                            result[panel]['tape_status'] = result['status']
                if 'micro_filter' in result:
                    result['micro_filter'] = {'decision': 'DATA UNAVAILABLE', 'confidence': 0, 'reasons': [result['status']], 'advisory_only': True}
            if account in self.overloaded_accounts:
                result['status'] = 'UNAVAILABLE'
                result['micro_filter'] = {'decision': 'DATA UNAVAILABLE', 'confidence': 0,
                    'reasons': ['OBSERVED_EVENT_GAP'], 'advisory_only': True}
                for panel in ('vwap', 'profiles', 'book', 'footprint'):
                    if panel in result:
                        result[panel]['status'] = 'UNAVAILABLE'
                        if panel == 'footprint':
                            result[panel]['tape_status'] = 'UNAVAILABLE'
            # Re-evaluate only the small score: optional book/trade freshness can
            # expire while quote updates remain fresh.
            confirmation = result.get('micro_filter', {})
            if result.get('book', {}).get('status') != 'LIVE' and 'book' in result:
                result['book']['imbalance'] = None
            if confirmation.get('factors') and result['status'] in ('LIVE', 'ESTIMATED'):
                factors = confirmation['factors']
                if result.get('book', {}).get('status') != 'LIVE':
                    factors['book'] = None
                if result.get('footprint', {}).get('status') not in ('LIVE', 'ESTIMATED'):
                    factors['delta'] = factors['absorption'] = None
                config = AnalyticsConfig.model_validate(result['configuration'])
                result['micro_filter'] = micro_confirmation(factors, config, fresh=True,
                    spread_ok=result.get('spread_points', float('inf')) <= config.max_spread_points)
            result['served_at_ms'] = now_ms
            result['health'] = self.health()
            limits = result['configuration']
            thresholds = {'feed_ms': limits['feed_latency_ms'], 'queue_ms': limits['processing_latency_ms'],
                          'tick_ms': limits['processing_latency_ms'], 'dom_ms': limits['processing_latency_ms'],
                          'analytics_ms': limits['analytics_latency_ms'], 'dashboard_ms': limits['dashboard_latency_ms']}
            result['health']['alerts'] = [{'metric': name, 'p95_ms': values['p95'], 'threshold_ms': thresholds[name]}
                for name, values in result['health']['latency_ms'].items()
                if values['p95'] is not None and values['p95'] > thresholds[name]]
            return result

    def range_profile(self, account, symbol, start, end):
        with self.lock:
            stream = self.streams.get((account, symbol))
            if stream is None:
                raise ValueError('No retained observations')
            result = stream.profile.fixed_range(list(stream.observations), start, end)
            result['status'] = 'ESTIMATED' if stream.config.volume_source == 'QUOTE_COUNT' else 'STALE'
            result['temporal_scope'] = 'HISTORICAL_FIXED_RANGE'
            if not result.get('available'):
                result['status'] = 'UNAVAILABLE'
            result['range_complete'] = bool(stream.observations and stream.observations[0][2] <= start and stream.observations[-1][2] >= end)
            return result

    def health(self):
        if time.monotonic() - self.last_cpu >= 1:
            self.cpu_percent = psutil.cpu_percent()
            self.last_cpu = time.monotonic()
        return {'queue_depth': self.queue.qsize(), 'queue_capacity': self.queue.maxsize,
                'history_queue_depth': self.history.queue.qsize(), 'history_dropped': self.history.dropped,
                'history_persisted': self.history.persisted, 'history_retention_evicted': self.history.retention_evicted,
                'history_retention_limit': self.history.retention,
                'last_error': self.last_error or self.history.last_error,
                'counters': dict(self.counters),
                'latency_ms': {name: percentiles(list(values)) for name, values in self.metrics.items()},
                'processor_alive': self.thread.is_alive(), 'cpu_percent': self.cpu_percent,
                'memory_mb': psutil.Process().memory_info().rss / 1024**2}

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)
        with self.lock:
            for key, stream in self.streams.items():
                self.history.submit(*key, 'profile', int(time.time() * 1000), self.profile_record(stream))
        self.history.close()
