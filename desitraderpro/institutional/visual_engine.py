"""Continuous visible-evidence analysis with a separate durable audit store.

No fixture data, website fetching, LLM overrides or broker execution lives here.
Visual signals remain distinct from verified exchange-data signals. Outcomes can
only be evaluated by the explicitly verified quote input.
"""
import copy
import json
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path
from statistics import mean
from typing import Any

from ..models import Bar
from .strategy_calibration import load_models
from .strategy_visual import NineStrategyEngine
from .visual_agents import create_agents, identity, parse_visible
from .visual_models import SOURCES, BrokerVisualQuote, BrowserObservation, VisualConfig

ACTIVE = {'CONFIRMED', 'DEVELOPING'}


class VisualSignalEngine:
    def __init__(self, database: Path, config: dict | VisualConfig | None = None, *,
                 sources=SOURCES, instrument='XAUUSD', preliminary=False, master_contract=False):
        self.source_names = tuple(sources)
        self.instrument = instrument
        self.preliminary = preliminary
        self.master_contract = master_contract
        if not self.source_names or set(self.source_names) - set(SOURCES):
            raise ValueError('Unsupported visual source scope')
        self.lock = threading.RLock()
        database.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS visual_settings (id INTEGER PRIMARY KEY,payload TEXT NOT NULL)')
        for table in ('signals', 'decisions', 'observations', 'notifications', 'rejected', 'structures'):
            self.db.execute(f'CREATE TABLE IF NOT EXISTS visual_{table} (id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS visual_audit (id INTEGER PRIMARY KEY,signal_id TEXT,timestamp_ms INTEGER,stage TEXT,reason TEXT)')
        saved = self.db.execute('SELECT payload FROM visual_settings WHERE id=1').fetchone()
        self.config = VisualConfig.model_validate_json(saved[0]) if saved else config if isinstance(config, VisualConfig) else VisualConfig.model_validate(config or {})
        self.db.execute('INSERT OR REPLACE INTO visual_settings VALUES (1,?)', (self.config.model_dump_json(),))
        self.sources = {source: self._source(source) for source in self.source_names}
        self.samples: dict[str, deque[dict[str, Any]]] = {source: deque(maxlen=120) for source in self.source_names}
        self.agents = [] if master_contract else create_agents(self.source_names)
        self.records = {name: OrderedDict((key, json.loads(payload)) for key, payload in self.db.execute(
            f'SELECT id,payload FROM visual_{name} ORDER BY rowid DESC LIMIT 500').fetchall()[::-1])
            for name in ('signals', 'decisions', 'observations', 'notifications', 'rejected', 'structures')}
        self.history_counts_cache: dict[str, int] | None = None
        self.latest: dict[str, dict[str, Any]] = {}
        self.method_rows: dict[str, dict[str, dict[str, Any]]] = {source: {} for source in self.source_names}
        self.seen: OrderedDict[tuple[str, str], bool] = OrderedDict()
        self.verified_seen: OrderedDict[tuple[str, str, str], bool] = OrderedDict()
        self.setup_ids: OrderedDict[str, bool] = OrderedDict()
        self.episode_setups: OrderedDict[str, bool] = OrderedDict()
        self.revision = 0
        self.closed = False
        self.previous_bias = None
        self.episode = 0
        self.last_decision_key = None
        self.last_analysis_ms = None
        self.pending_analysis = False
        self.performance_cache: dict[str, Any] | None = None
        self.analysis_ms: float | None = None
        self.last_now = int(time.time() * 1000)
        self.broker_quotes: dict[str, dict] = {}
        self.broker_bar_sets: dict[str, dict] = {}
        self.chart_images: dict[str, dict] = {}
        self.image_change_ms: dict[str, int] = {}
        self.strategy_engine = NineStrategyEngine(enabled=instrument == 'XAUUSD')
        self.calibration_models, self.calibration_status = load_models(database.with_name('score-calibration.json'))
        for signal in self.records['signals'].values():
            if signal['status'] in ACTIVE:
                self._transition(signal, 'INVALIDATED', 'APPLICATION_RESTART_OBSERVATION_GAP', self.last_now)
        self.db.commit()

    @staticmethod
    def _source(source):
        return {'source': source, 'state': 'UNAVAILABLE', 'status': 'UNAVAILABLE', 'connected': False,
                'last_observation_ms': None, 'last_market_change_ms': None, 'last_price_change_ms': None,
                'observed_price': None, 'instrument': None, 'timeframe': None, 'capture_ms': None,
                'original_symbol': None, 'instrument_description': None, 'mapping_basis': None,
                'timeframe_context': {},
                'vendor_feed': {'status': 'UNKNOWN'},
                'observations_received': 0, 'observations_processed': 0, 'errors': 0,
                'error_code': 'NO_BROWSER_OBSERVATION', 'quality_flags': ['NO_BROWSER_OBSERVATION'],
                'field_state': {}, 'browser_visible': None, 'screenshot_available': False,
                'method': None, 'generation': 0, 'dom_available': False,
                'ocr_status': None, 'ocr_error_code': None, 'method_times': {},
                'browser_generation': None, 'context_started_ms': None}

    def _merge_visible(self, source, observation, now):
        parsed = parse_visible(observation)
        for value in parsed['fields'].values():
            value['observed_at_ms'] = observation.observed_at_ms
            value['method'] = observation.method
        parsed['observed_at_ms'] = observation.observed_at_ms
        parsed['vendor_feed']['observed_at_ms'] = observation.observed_at_ms
        self.method_rows[source][observation.method] = parsed
        current = sorted((row for row in self.method_rows[source].values()
                          if 0 <= now - row['observed_at_ms'] <= self.config.max_age_ms),
                         key=lambda row: row['observed_at_ms'], reverse=True)
        merged = copy.deepcopy(parsed)
        merged['observed_at_ms'] = current[0]['observed_at_ms'] if current else observation.observed_at_ms
        merged['fields'] = {}
        declared = [row for row in current if row.get('vendor_feed', {}).get('status') in {'PAUSED', 'LIVE'}]
        latest_feed = max(declared, key=lambda row: (row['observed_at_ms'], row['vendor_feed']['status'] == 'PAUSED')) if declared else None
        prior_feed = self.sources[source].get('vendor_feed', {'status': 'UNKNOWN'})
        newest_feed = latest_feed['vendor_feed'] if latest_feed else prior_feed
        if prior_feed.get('observed_at_ms', 0) > newest_feed.get('observed_at_ms', 0):
            newest_feed = prior_feed
        merged['vendor_feed'] = copy.deepcopy(newest_feed)
        flags_to_remove = {'VENDOR_FEED_PAUSED_OR_RESYNCING'} if merged['vendor_feed']['status'] != 'PAUSED' else set()
        instruments = {row['instrument'] for row in current if row['instrument'] is not None}
        frames = {row['timeframe'] for row in current if row['timeframe'] is not None}
        merged['instrument'] = next(iter(instruments)) if len(instruments) == 1 else None
        merged['timeframe'] = next(iter(frames)) if len(frames) == 1 else None
        merged['timeframes'] = sorted({frame for row in current for frame in row['timeframes']})
        for name in ('original_symbol', 'instrument_description', 'mapping_basis'):
            merged[name] = next((row.get(name) for row in current if row.get(name) is not None), None)
        if merged['instrument'] is None:
            merged['mapping_basis'] = None
        merged['timeframe_context'] = next((row.get('timeframe_context') for row in current if row.get('timeframe_context')), {})
        for row in current:
            for name, value in row['fields'].items():
                merged['fields'].setdefault(name, value)
        reference = merged['fields'].get('price') or merged['fields'].get('ask') or merged['fields'].get('bid')
        merged['observed_price'] = reference['value'] if reference else None
        merged['observed_price_kind'] = 'LAST' if 'price' in merged['fields'] else 'ASK' if 'ask' in merged['fields'] else 'BID' if 'bid' in merged['fields'] else None
        flags = [flag for row in current for flag in row['quality_flags']
                 if flag not in {'INSTRUMENT_UNOBSERVED', 'TIMEFRAME_UNOBSERVED', 'CURRENT_PRICE_UNOBSERVED'} | flags_to_remove]
        if merged['vendor_feed']['status'] == 'PAUSED':
            flags.append('VENDOR_FEED_PAUSED_OR_RESYNCING')
        if not merged['instrument']:
            flags.append('INSTRUMENT_UNOBSERVED' if not instruments else 'INSTRUMENT_CONTEXT_UNSUPPORTED_OR_AMBIGUOUS')
        if not merged['timeframe']:
            flags.append('TIMEFRAME_UNOBSERVED' if not frames else 'TIMEFRAME_CONTEXT_AMBIGUOUS')
        if not reference:
            flags.append('CURRENT_PRICE_UNOBSERVED')
        merged['quality_flags'] = list(dict.fromkeys(flags))
        merged['source_timestamp_ms'] = next((row['source_timestamp_ms'] for row in current if row['source_timestamp_ms'] is not None), None)
        return merged

    def _persist(self, kind, row):
        if kind in {'signals', 'rejected'}:
            self.history_counts_cache = None
        self.records[kind][row['id']] = row
        self.db.execute(f'INSERT OR REPLACE INTO visual_{kind} VALUES (?,?)',
                        (row['id'], json.dumps(row, allow_nan=False)))
        while len(self.records[kind]) > 500:
            self.records[kind].popitem(last=False)

    def _notify(self, kind, now, message, source=None, signal_id=None):
        token = identity((kind, source, signal_id, now))
        row = {'id': token, 'type': kind, 'message': message, 'source': source,
               'signal_id': signal_id, 'timestamp_ms': now, 'origin': 'VISUAL_CONSENSUS'}
        self._persist('notifications', row)

    def _transition(self, signal, status, reason, now):
        if signal['status'] not in ACTIVE:
            return
        signal['status'] = status
        if signal.get('strategy_agent'):
            signal['signal_state'] = status
        signal['lifecycle'].append({'stage': status, 'timestamp_ms': now, 'reason': reason})
        self.db.execute('INSERT INTO visual_audit(signal_id,timestamp_ms,stage,reason) VALUES (?,?,?,?)',
                        (signal['id'], now, status, reason))
        self._persist('signals', signal)
        self._notify('SIGNAL_' + status, now, status.replace('_', ' ') + ': ' + signal['category'], signal_id=signal['id'])
        self.revision += 1

    def configure(self, config):
        with self.lock:
            updated = VisualConfig.model_validate({**self.config.model_dump(), **config})
            self.config = updated
            self.db.execute('INSERT OR REPLACE INTO visual_settings VALUES (1,?)', (updated.model_dump_json(),))
            for signal in self.records['signals'].values():
                self._transition(signal, 'INVALIDATED', 'VISUAL_CONFIGURATION_CHANGED', self.last_now)
            self.samples = {source: deque(maxlen=120) for source in self.source_names}
            self.last_decision_key = None
            self.last_analysis_ms = None
            self.pending_analysis = True
            self.revision += 1
            self.db.commit()
            return updated.model_dump()

    def _fresh(self, source, now):
        if self.master_contract and source == 'heatcharting':
            return self._strategy_image_fresh(now)
        state = self.sources[source]
        observed, changed = state['last_observation_ms'], state['last_price_change_ms']
        return bool(self.config.enabled and state['state'] in {'READY', 'HIDDEN'} and
                    state.get('vendor_feed', {}).get('status') != 'PAUSED' and
                    state['observed_price'] is not None and state['instrument'] == self.instrument and state['timeframe'] == 'M1' and
                    observed is not None and changed is not None and
                    0 <= now - observed <= self.config.max_age_ms and
                    0 <= now - changed <= self.config.unchanged_stale_ms)

    def _market_context(self, state):
        if self.master_contract:
            return state.get('instrument') == self.instrument and state.get('timeframe') in ('M1', 'M3', 'M5', 'M15', 'M30', 'H1')
        return (state.get('instrument') == self.instrument and state.get('timeframe') == 'M1'
                and state.get('observed_price') is not None)

    def _context(self, now):
        observations = copy.deepcopy(self.latest)
        for source, row in observations.items():
            for name in list(row['fields']):
                current = self.sources[source]['field_state'].get(name)
                # A recent capture cannot refresh stale orderflow/indicator facts.
                # Stable level labels remain structural context while fresh price
                # changes prove that the source document is updating.
                is_flow = name in {'delta', 'cvd', 'buy_volume', 'sell_volume', 'volume',
                                   'bid_liquidity', 'ask_liquidity', 'vendor_signal'} or name.startswith('trend_')
                if current is None or (is_flow and now - current['changed_at_ms'] > self.config.unchanged_stale_ms):
                    row['fields'].pop(name)
        image = self.chart_images.get('heatcharting', {})
        bars = [row for account, row in self.broker_bar_sets.items()
                # M1 history polls rotate across symbols/timeframes and need not
                # arrive at quote frequency. Both the received history and its
                # latest minute stay bounded; quotes retain their strict TTL.
                if 0 <= now-row['received_at_ms'] <= 90000 and
                0 <= now-row['bars'][-1]['time']*1000 <= 90000 and
                (quote := self.broker_quotes.get(account)) and quote['session_id'] == row['session_id'] and
                quote['symbol'] == row['symbol'] and 0 <= now-quote['timestamp_ms'] <= self.config.max_age_ms]
        selected = max(bars, key=lambda row: row['received_at_ms']) if bars else None
        if selected:
            selected = selected | {'quote': self.broker_quotes.get(selected['account_id'])}
        return {'now': now, 'config': self.config, 'observations': observations,
                'master_contract': self.master_contract,
                'calibration_models': self.calibration_models,
                'chart_image': image, 'strategy_image_fresh': self._strategy_image_fresh(now),
                'broker_bars': selected,
                'instrument': self.instrument, 'required_sources': self.source_names,
                'broker_validation': self._broker_validation(now),
                'samples': {source: [row for row in series if 0 <= now - row['timestamp_ms'] <= 60000]
                            for source, series in self.samples.items()},
                'fresh': {source: self._fresh(source, now) for source in self.source_names}}

    def _strategy_image_fresh(self, now):
        state = self.sources.get('heatcharting', {})
        image = self.chart_images.get('heatcharting', {})
        return bool('heatcharting' in self.sources and self.config.strategy_agents_enabled and
                    (self.config.enabled and state.get('instrument') == 'XAUUSD' and state.get('timeframe') in ('M1', 'M3', 'M5', 'M15', 'M30', 'H1')
                     and state.get('vendor_feed', {}).get('status') != 'PAUSED' if self.master_contract else self._fresh('heatcharting', now))) and bool(
                    state.get('state') == 'READY' and state.get('browser_visible') is True and
                    image and image['timeframe'] == state.get('timeframe') and
                    0 <= now-image['captured_at_ms'] <= self.config.max_age_ms and
                    0 <= now-self.image_change_ms.get('heatcharting', 0) <= self.config.unchanged_stale_ms)

    def observe_broker_bars(self, payload, now_ms=None):
        now = int(time.time()*1000) if now_ms is None else now_ms
        with self.lock:
            account = payload.get('account_id')
            quote = self.broker_quotes.get(account)
            if (not quote or self.instrument != 'XAUUSD' or payload.get('timeframe') != 'M1' or
                    payload.get('time_basis') != 'UTC' or payload.get('symbol') != quote['symbol'] or
                    payload.get('session_id') != quote['session_id'] or not 0 <= now-quote['timestamp_ms'] <= self.config.max_age_ms):
                return {'accepted': False, 'reason': 'BROKER_BARS_IDENTITY_OR_SESSION_UNVERIFIED'}
            raw = payload.get('bars', [])
            if not isinstance(raw, list) or not 6 <= len(raw) <= 4320:
                return {'accepted': False, 'reason': 'BROKER_BAR_COUNT_INVALID'}
            bars = []
            for value in raw:
                bar = Bar.model_validate({key: value[key] for key in ('time', 'open', 'high', 'low', 'close',
                                                                    'tick_volume', 'real_volume') if key in value})
                bars.append({key: float(getattr(bar, key)) for key in ('open', 'high', 'low', 'close')} |
                            {'time': bar.time, 'real_volume': float(bar.real_volume or 0), 'tick_volume': bar.tick_volume})
            if (any(b['time'] <= a['time'] or (b['time']-a['time']) % 60 for a, b in zip(bars, bars[1:])) or
                    not 0 <= now-bars[-1]['time']*1000 <= 90000):
                return {'accepted': False, 'reason': 'BROKER_BARS_STALE_FUTURE_OR_NONCONTIGUOUS'}
            self.broker_bar_sets[account] = {'bars': bars, 'received_at_ms': now, 'account_id': account,
                                           'session_id': quote['session_id'], 'symbol': quote['symbol']}
            self.pending_analysis = True
            self.revision += 1
            return {'accepted': True, 'revision': self.revision}

    def observe_broker_quote(self, payload, now_ms=None):
        quote = BrokerVisualQuote.model_validate(payload)
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if self.instrument != quote.instrument or not 0 <= now - quote.timestamp_ms <= self.config.max_age_ms:
            return {'accepted': False, 'reason': 'BROKER_QUOTE_IDENTITY_OR_FRESHNESS_FAILED'}
        with self.lock:
            prior = self.broker_quotes.get(quote.account_id)
            if prior and prior['session_id'] == quote.session_id and (
                    prior['sequence'] >= quote.sequence or prior['timestamp_ms'] > quote.timestamp_ms):
                return {'accepted': False, 'reason': 'BROKER_QUOTE_OUT_OF_ORDER'}
            self.broker_quotes[quote.account_id] = quote.model_dump()
            if len(self.broker_quotes) > 32:
                oldest = min(self.broker_quotes, key=lambda key: self.broker_quotes[key]['timestamp_ms'])
                del self.broker_quotes[oldest]
            self.pending_analysis = True
            self.revision += 1
            self._observe_strategy_outcomes(quote.model_dump(), now)
            self._maintain(now)
            if self._broker_validation(now)['status'] == 'DEVIATION':
                self._analyze(now)
                self.pending_analysis = False
            self.db.commit()
            return {'accepted': True, 'revision': self.revision}

    def _broker_validation(self, now):
        rows = [row for row in self.broker_quotes.values()
                if 0 <= now - row['timestamp_ms'] <= self.config.max_age_ms]
        if not rows:
            return {'status': 'STALE' if self.broker_quotes else 'UNAVAILABLE',
                    'reason': 'NO_FRESH_CONNECTED_MT5_GOLD_QUOTE', 'quotes': [],
                    'execution_eligible': False}
        prices = [row['observed_price'] for source, row in self.latest.items()
                  if self._fresh(source, now) and row['observed_price'] is not None]
        comparisons = [dict(row, deviation=min(abs((row['bid'] + row['ask']) / 2 - price)
                                               for price in prices) if prices else None)
                       for row in rows]
        conflict = any(row['deviation'] is not None and row['deviation'] > self.config.max_source_deviation
                       for row in comparisons)
        return {'status': 'DEVIATION' if conflict else 'MATCH' if prices else 'WAITING_FOR_BROWSER_PRICE',
                'quotes': comparisons, 'maximum_deviation': self.config.max_source_deviation,
                'execution_eligible': False, 'quality': 'VALIDATED_MT5_QUOTES_NOT_EXECUTIONS'}

    def process(self, payload, now_ms=None):
        observation = BrowserObservation.model_validate(payload)
        now = int(time.time() * 1000) if now_ms is None else now_ms
        with self.lock:
            if self.closed:
                raise RuntimeError('Visual analysis engine is closed')
            self.last_now = now
            source = observation.source
            if source not in self.sources:
                return {'accepted': False, 'reason': 'SOURCE_ROUTING_REJECTED', 'revision': self.revision}
            state = self.sources[source]
            state['observations_received'] += 1
            token = (source, observation.observation_id)
            if token in self.seen:
                return {'accepted': True, 'duplicate': True, 'revision': self.revision}
            self.seen[token] = True
            while len(self.seen) > 20000:
                self.seen.popitem(last=False)
            if observation.observed_at_ms > now + 500 or now - observation.observed_at_ms > self.config.max_age_ms:
                state['errors'] += 1
                state['error_code'] = 'STALE_OR_FUTURE_BROWSER_OBSERVATION'
                self.revision += 1
                return {'accepted': False, 'duplicate': False, 'revision': self.revision,
                        'reason': state['error_code']}
            method_time = state['method_times'].get(observation.method)
            if method_time is not None and observation.observed_at_ms < method_time:
                return {'accepted': False, 'duplicate': False, 'revision': self.revision,
                        'reason': 'OUT_OF_ORDER_BROWSER_OBSERVATION'}
            if observation.browser_generation is not None and state['browser_generation'] is not None and observation.browser_generation < state['browser_generation']:
                return {'accepted': False, 'revision': self.revision, 'reason': 'RETIRED_BROWSER_GENERATION'}
            if state['context_started_ms'] is not None and observation.observed_at_ms < state['context_started_ms']:
                return {'accepted': False, 'revision': self.revision, 'reason': 'RETIRED_BROWSER_CONTEXT'}
            if observation.method == 'SCREENSHOT_OCR' and not observation.text and observation.state in {'ERROR', 'UNAVAILABLE'} and state['method'] == 'DOM_VISIBLE_TEXT' and state['dom_available']:
                state.update(ocr_status=observation.state, ocr_error_code=observation.error_code,
                             screenshot_available=bool(observation.screenshot_available))
                self.revision += 1
                self._maintain(now)
                self.db.commit()
                return {'accepted': True, 'duplicate': False, 'revision': self.revision, 'reason': 'DOM_EVIDENCE_PRESERVED_OCR_UNAVAILABLE'}
            old_state = state['state']
            newer = state['last_observation_ms'] is None or observation.observed_at_ms >= state['last_observation_ms']
            generation_changed = observation.browser_generation is not None and observation.browser_generation != state['browser_generation']
            state['method_times'][observation.method] = observation.observed_at_ms
            if generation_changed:
                state['browser_generation'] = observation.browser_generation
                self.method_rows[source].clear()
                self.samples[source].clear()
                self.chart_images.pop(source, None)
                self.image_change_ms.pop(source, None)
                state['field_state'].clear()
                state['generation'] += 1
            state.update(state=observation.state if newer else old_state,
                         last_observation_ms=max(observation.observed_at_ms, state['last_observation_ms'] or 0),
                         capture_ms=observation.capture_ms, error_code=observation.error_code,
                         method=observation.method if newer else state['method'], browser_visible=observation.browser_visible if newer else state['browser_visible'],
                         screenshot_available=bool(observation.screenshot_available))
            if observation.method == 'DOM_VISIBLE_TEXT':
                state['dom_available'] = bool(observation.text and observation.state in {'READY', 'HIDDEN'})
            else:
                state['ocr_status'] = observation.state
                state['ocr_error_code'] = observation.error_code
            if old_state in {'DISCONNECTED', 'ERROR', 'LOGIN_REQUIRED', 'UNAVAILABLE'} and observation.state in {'READY', 'HIDDEN'}:
                state['generation'] += 1
                state['field_state'].clear()
                self.samples[source].clear()
            if observation.state == 'ERROR':
                state['errors'] += 1
            if observation.state not in {'READY', 'HIDDEN'}:
                self.method_rows[source].clear()
                state['context_started_ms'] = observation.observed_at_ms
            parsed = self._merge_visible(source, observation, now) if observation.state in {'READY', 'HIDDEN'} else parse_visible(observation)
            if observation.state not in {'READY', 'HIDDEN'}:
                parsed['fields'] = {}
                parsed['observed_price'] = None
                parsed['quality_flags'].append('BROWSER_' + observation.state)
            context_changed = (state['instrument'] != parsed['instrument'] or state['timeframe'] != parsed['timeframe']
                               or state.get('vendor_feed', {}).get('status') != parsed.get('vendor_feed', {}).get('status'))
            if context_changed:
                self.samples[source].clear()
                state['generation'] += 1
                state['field_state'].clear()
            changed = context_changed
            if context_changed or observation.state not in {'READY', 'HIDDEN'}:
                self.chart_images.pop(source, None)
                self.image_change_ms.pop(source, None)
            if observation.chart_image is not None and observation.state == 'READY' and observation.browser_visible:
                image = observation.chart_image.model_dump()
                previous_image = self.chart_images.get(source)
                if previous_image is None or previous_image['content_hash'] != image['content_hash']:
                    self.image_change_ms[source] = observation.observed_at_ms
                    changed = True
                self.chart_images[source] = image
            new_field_state = {}
            for name, value in parsed['fields'].items():
                previous = state['field_state'].get(name)
                different = (previous is None or previous['value'] != value['value']
                             or previous.get('quantity_unit') != value.get('quantity_unit'))
                changed = changed or different
                observed_stamp = value.get('observed_at_ms', observation.observed_at_ms)
                stamp = observed_stamp if different else previous['changed_at_ms']
                evidence_key = source + ':' + name + ':' + identity((value['value'], value.get('quantity_unit'), stamp, state['generation']))
                value.update(evidence_key=evidence_key, changed_at_ms=stamp,
                             observed_at_ms=observed_stamp)
                new_field_state[name] = {'value': value['value'], 'changed_at_ms': stamp,
                                         'quantity_unit': value.get('quantity_unit'),
                                         'evidence_key': evidence_key, 'observed_at_ms': observed_stamp}
            state['field_state'] = new_field_state
            price = parsed['observed_price']
            price_changed = price is not None and (state['observed_price'] is None or state['observed_price'] != price)
            if price_changed:
                reference_name = 'price' if 'price' in parsed['fields'] else 'ask' if 'ask' in parsed['fields'] else 'bid'
                price_stamp = parsed['fields'][reference_name]['observed_at_ms']
                state['last_price_change_ms'] = price_stamp
                if not self.samples[source] or price_stamp > self.samples[source][-1]['timestamp_ms']:
                    self.samples[source].append({'price': price, 'timestamp_ms': price_stamp,
                                                 'evidence_key': parsed['fields'][reference_name]['evidence_key']})
            if changed:
                state['last_market_change_ms'] = observation.observed_at_ms
            row = {'id': observation.observation_id, 'source': source, 'observed_at_ms': observation.observed_at_ms,
                   'method': observation.method, 'data_quality': 'VISUAL_OBSERVATION',
                   'evidence_id': identity((source, {name: (value['value'], value.get('quantity_unit')) for name, value in parsed['fields'].items()},
                                            parsed['instrument'], parsed['timeframe'], state['generation'])), **parsed,
                   'browser_connection_status': observation.state, 'browser_visible': observation.browser_visible,
                   'chart_capture_timestamp_ms': observation.chart_image.captured_at_ms if observation.chart_image else None,
                   'capture_context': dict(observation.source_context),
                   'recognized_candle_count': len(observation.chart_image.candles) if observation.chart_image else 0,
                   'observation_timestamp_ms': observation.observed_at_ms,
                   'screenshot_age_ms': now-observation.observed_at_ms if observation.method == 'SCREENSHOT_OCR' else None,
                   'verification_status': 'UNVERIFIED', 'screenshot_available': observation.screenshot_available}
            state.update(instrument=parsed['instrument'], timeframe=parsed['timeframe'], observed_price=price,
                         vendor_feed=parsed.get('vendor_feed', {'status': 'UNKNOWN'}),
                         original_symbol=parsed.get('original_symbol'), instrument_description=parsed.get('instrument_description'),
                         mapping_basis=parsed.get('mapping_basis'),
                         timeframe_context=parsed.get('timeframe_context', {}),
                         quality_flags=parsed['quality_flags'], observations_processed=state['observations_processed'] + 1)
            self.latest[source] = row
            if changed or old_state != observation.state:
                self._persist('observations', row)
            if observation.method == 'SCREENSHOT_OCR':
                self._persist('observations', row | {'chart_image': observation.chart_image.model_dump() if observation.chart_image else None,
                                                     'capture_context': observation.source_context})
            self.revision += 1
            self._maintain(now)
            decision = None
            self.pending_analysis = self.pending_analysis or changed
            if old_state != observation.state or self.last_analysis_ms is None or (self.pending_analysis and now - self.last_analysis_ms >= self.config.analysis_interval_ms):
                decision = self._analyze(now)
                self.pending_analysis = False
            self.db.commit()
            return {'accepted': True, 'duplicate': not changed, 'revision': self.revision, 'decision': decision}

    def _analyze(self, now):
        started = time.perf_counter()
        ctx = self._context(now)
        if self.instrument == 'XAUUSD':
            strategy_rows = self.strategy_engine.analyze(ctx)
            self._publish_strategies(strategy_rows, ctx)
        if self.master_contract:
            decision = self.strategy_engine.decision
            persisted = {'id': identity(decision), 'created_at_ms': now, **decision}
            self._persist('decisions', persisted)
            self.analysis_ms = (time.perf_counter()-started)*1000
            self.last_analysis_ms = now
            return persisted
        rows: dict[str, dict[str, Any]] = {}
        for agent in self.agents:
            if agent.key == 'visual_risk':
                row = agent.run(ctx, structure=rows['visual_structure'])
            elif agent.key == 'visual_consensus':
                row = agent.run(ctx, agents=rows)
            else:
                row = agent.run(ctx)
            rows[agent.key] = row
        consensus = rows['visual_consensus']
        details = consensus['details']
        direction = details.get('direction', 'WAIT')
        candidate = details.get('candidate_direction')
        if candidate != self.previous_bias:
            self.episode += 1
            self.previous_bias = candidate
        token = identity((direction, details.get('category'), details.get('confidence'), consensus['reasons'],
                          [value['evidence_id'] for value in self.latest.values()]))
        decision = {'id': token, 'direction': direction, 'action': direction if consensus['approved'] else 'HOLD',
                    'status': 'CONFIRMED' if consensus['approved'] else 'WAIT',
                    'category': details.get('category', 'WAIT / NO TRADE'), 'reasons': consensus['reasons'],
                    'confidence': details.get('confidence', 0), 'available_evidence': details.get('available_evidence', []),
                    'missing_evidence': details.get('missing_evidence', []),
                    'conflicting_evidence': details.get('conflicting_evidence', []),
                    'correlated_evidence_not_counted': details.get('correlated_evidence_not_counted', []),
                    'created_at_ms': now, 'agent_results': list(rows.values()),
                    'broker_validation': ctx['broker_validation'], 'data_quality': 'VISUAL_OBSERVATION'}
        if token != self.last_decision_key:
            self._persist('decisions', decision)
            self.last_decision_key = token
        if consensus['approved']:
            structure = rows['visual_structure']['details']
            event = structure.get('event')
            anchor = structure.get('resistance') if direction == 'BUY' and event == 'BREAKOUT' else structure.get('support') if direction == 'SELL' and event == 'BREAKDOWN' else None
            setup = identity((direction, event, anchor, self.episode,
                              tuple(self.sources[source]['generation'] for source in self.source_names)))
            episode_key = identity((direction, self.episode, tuple(self.sources[source]['generation'] for source in self.source_names)))
            claimed = episode_key in self.episode_setups
            if setup not in self.setup_ids and not (claimed and anchor is None):
                self.setup_ids[setup] = True
                self.episode_setups[episode_key] = True
                while len(self.setup_ids) > 20000:
                    self.setup_ids.popitem(last=False)
                while len(self.episode_setups) > 20000:
                    self.episode_setups.popitem(last=False)
                self._signal(decision, rows, setup, ctx)
        self.analysis_ms = (time.perf_counter() - started) * 1000
        self.last_analysis_ms = now
        return decision

    def _publish_strategies(self, rows, ctx):
        now = ctx['now']
        for event in self.strategy_engine.structure_events:
            if event['timestamp_ms'] == now:
                self._persist('structures', event | {'id': identity(event)})
        for row in rows:
            active = [signal for signal in self.records['signals'].values()
                      if signal.get('strategy_agent') == row['key'] and signal['status'] in ACTIVE]
            qualified = row.get('approved') and self._strategy_image_fresh(now)
            if not qualified:
                rejection = {'id': identity((row['key'], row.get('reasons'), row['bias'], ctx.get('chart_image', {}).get('content_hash'))),
                    'strategy_agent': row['key'], 'agent_name': row['label'], 'status': 'REJECTED',
                    'timestamp_ms': now, 'instrument': self.instrument, 'timeframe': 'M1',
                    'reasons': row.get('reasons', []), 'specialists': row['details'].get('specialists', [])}
                if rejection['id'] not in self.records['rejected']:
                    self._persist('rejected', rejection)
            for signal in active:
                if not qualified or signal['direction'] != row['bias']:
                    self._transition(signal, 'INVALIDATED', 'STRATEGY_SETUP_NO_LONGER_VALID', now)
            if not qualified:
                continue
            current = next((signal for signal in active if signal['status'] in ACTIVE and signal['direction'] == row['bias']), None)
            details = copy.deepcopy(row['details'])
            # Once confirmed, retain the quoted analytical entry and protective
            # references. Later observations update evidence, not outcome goalposts.
            if current and current['status'] == 'CONFIRMED':
                for key in ('entry', 'entry_zone', 'stop', 'tp1', 'tp2', 'tp3', 'risk_reward'):
                    details[key] = current.get(key)
            signature = identity((row['bias'], details, row['reasons']))
            if current and current.get('strategy_signature') == signature:
                continue
            if current is None:
                prior = [signal for signal in self.records['signals'].values() if signal.get('strategy_agent') == row['key']]
                if prior and prior[-1].get('setup_image_hash') == ctx['chart_image']['content_hash'] and prior[-1]['direction'] == row['bias']:
                    continue
                token = 'strategy:' + identity((row['key'], self.sources['heatcharting']['generation'], row['bias'], now))
                current = {'id': token, 'instrument': self.instrument, 'timeframe': 'M1',
                           'strategy_agent': row['key'], 'agent_name': row['label'], 'direction': row['bias'],
                           'created_at_ms': now, 'expires_at_ms': now+self.config.expiry_ms,
                           'status': 'DEVELOPING', 'lifecycle': [{'stage': 'OBSERVED', 'timestamp_ms': now,
                                                                'reason': 'INDEPENDENT_STRATEGY_OBSERVATION'}],
                           'source_websites': ['heatcharting'], 'origin': 'VISUAL_STRATEGY',
                           'execution_eligible': False, 'analysis_only': True, 'data_quality': details.get('data_quality', 'VISUAL_OBSERVATION'),
                           'publication_scope': 'VISUAL_DECISION_SUPPORT', 'outcome': None,
                           'outcome_quality': 'UNAVAILABLE_WITHOUT_VERIFIED_SUBSEQUENT_QUOTES',
                           'mfe': None, 'mae': None,
                           'invalidation_conditions': ['Chart hidden, stale or disconnected', 'Structural stop crossed',
                                                       'Strategy evidence contradicts the setup']}
            # Confirmation is sticky until invalidation; small score fluctuations
            # do not demote a confirmed observation into a new early record.
            stage = 'CONFIRMED' if current['status'] == 'CONFIRMED' else details['stage']
            if not current.get('strategy_signature') or current['status'] != stage:
                current['lifecycle'].append({'stage': stage, 'timestamp_ms': now, 'reason': 'STRATEGY_EVIDENCE_UPDATED'})
                self.db.execute('INSERT INTO visual_audit(signal_id,timestamp_ms,stage,reason) VALUES (?,?,?,?)',
                                (current['id'], now, stage, 'INDEPENDENT_STRATEGY_EVIDENCE'))
                self._notify('STRATEGY_'+stage+'_'+row['bias'], now, row['label']+' · '+stage+' '+row['bias'], signal_id=current['id'])
            kind = 'MOMENTUM' if row['key'] in {'strategy_ema_momentum', 'strategy_vwap_ema', 'strategy_breakout_momentum'} else 'OPPORTUNISTIC'
            category = ('HIGH-CONVICTION' if stage == 'CONFIRMED' and details['confidence'] >= 80 else kind)+' '+row['bias']
            if current['status'] != 'CONFIRMED':
                current['broker_identity'] = {key: (ctx.get('broker_bars') or {}).get('quote', {}).get(key)
                    for key in ('account_id', 'session_id', 'symbol')}
            supporting = details.get('selected_strategies', [row['key']])
            current.update(status=stage, signal_state=('CONFIRMED ' if stage == 'CONFIRMED' else 'EARLY ')+row['bias'],
                           analysis_state='ACTIVE' if stage == 'CONFIRMED' else 'WAITING_FOR_CONFIRMATION',
                           primary_strategy=details.get('primary_strategy', row['key']),
                           final_adaptive_decision=row['key'] == 'strategy_ai_adaptive',
                           market_structure=[v['kind'] for v in self.strategy_engine.structures],
                           chart_patterns=copy.deepcopy(self.strategy_engine.patterns),
                           entry_confirmation=details.get('confirmation_basis', 'WAITING_FOR_CLOSED_CANDLE_CONFIRMATION'),
                           signal_strength=details.get('setup_quality'),
                           data_quality=details.get('data_quality', 'VISUAL_OBSERVATION'),
                           source_timestamp_ms=(ctx.get('broker_bars') or {}).get('quote', {}).get('timestamp_ms'),
                           observation_timestamp_ms=now,
                           setup_quality=details.get('setup_quality'), mtf_agreement=details.get('mtf_agreement', []),
                           mtf_conflicts=details.get('mtf_conflicts', []), specialists=details.get('specialists', []),
                           specialist_subagents=details.get('contributing_specialists', []),
                           verification_status=details.get('verification_status'), confidence_status=details.get('confidence_status'),
                           calibrated_confidence=details.get('calibrated_confidence'), evidence_strength=details.get('evidence_strength', details['confidence']),
                           broker_trade_references={key: value for key, value in details.items() if key in ('entry_method', 'levels_status', 'spread', 'tick_size', 'tick_value', 'minimum_lot', 'lot_step', 'latency_assumption_ms', 'slippage_assumption_price', 'broker_minimum_stop_distance')},
                           setup_image_hash=ctx['chart_image']['content_hash'],
                           category=category, confidence=details['confidence'], strategy_signature=signature,
                           chart_timestamp_ms=details['chart_timestamp_ms'], last_observation_ms=details['chart_timestamp_ms'],
                           entry_zone=details['entry_zone'], entry=details['entry'], stop=details['stop'], tp1=details['tp1'],
                           tp2=details['tp2'], tp3=details.get('tp3'), risk_reward=details['risk_reward'], market_condition=details['market_condition'],
                           supporting_agents=supporting,
                           supporting_evidence=[copy.deepcopy(v) for v in rows if v['key'] in supporting],
                           conflicting_evidence=details.get('conflicting_strategies', []),
                           ai_interpretation=copy.deepcopy(details),
                           observed_data={'chart_image': {key: value for key, value in ctx['chart_image'].items() if key != 'candles'},
                                          'recent_candles': copy.deepcopy(ctx['chart_image']['candles'][-8:])},
                           suggested_trade_levels=copy.deepcopy(details), broker_validation=ctx['broker_validation'])
            self._persist('signals', current)
            self.revision += 1

    def _signal(self, decision, rows, setup, ctx):
        now = ctx['now']
        levels = copy.deepcopy(rows['visual_risk']['details'])
        signal_id = 'visual-' + identity((setup, now))
        observed = {source: {'instrument': row['instrument'], 'timeframe': row['timeframe'],
                            'original_symbol': row.get('original_symbol'), 'instrument_description': row.get('instrument_description'),
                            'mapping_basis': row.get('mapping_basis'),
                            'timeframe_context': row.get('timeframe_context', {}),
                            'observed_price': row['observed_price'], 'observed_at_ms': row['observed_at_ms'],
                            'source_timestamp_ms': row['source_timestamp_ms'], 'fields': row['fields']}
                    for source, row in ctx['observations'].items()}
        entry = levels['entry']
        signal = {'id': signal_id, 'instrument': self.instrument, 'direction': decision['direction'], 'bias': decision['direction'],
                  'category': decision['category'], 'timeframe': 'M1', 'status': 'DEVELOPING' if self.preliminary else 'CONFIRMED',
                  'actionable': not self.preliminary, 'execution_eligible': False,
                  'publication_scope': 'VISUAL_DECISION_SUPPORT',
                  'broker_validation': ctx['broker_validation'],
                  'review_status': 'VISUAL_ONLY_UNVERIFIED_EXECUTIONS' if self.preliminary else None,
                  'origin': 'VISUAL_CONSENSUS', 'data_quality': 'VISUAL_OBSERVATION',
                  'entry_zone': [entry, entry], 'entry': entry, 'suggested_entry': entry, 'stop': levels['stop'],
                  'tp1': levels['tp1'], 'tp2': levels['tp2'], 'targets': [levels['tp1'], levels['tp2']],
                  'risk_reward': levels['risk_reward'], 'confidence': decision['confidence'],
                  'confidence_is_probability': False, 'source_websites': list(ctx['observations']),
                  'supporting_agents': [key for key, row in rows.items() if row['approved']],
                  'supporting_evidence': list(rows.values()), 'conflicting_evidence': decision['conflicting_evidence'],
                  'created_at_ms': now, 'last_observation_ms': max(row['observed_at_ms'] for row in ctx['observations'].values()),
                  'expires_at_ms': now + self.config.expiry_ms,
                  'invalidation_conditions': ['Verified quote crosses structural stop', 'Source context becomes missing or stale',
                                              'Independent subsequent observations contradict setup'],
                  'observed_data': observed, 'ai_interpretation': {key: row['details'] for key, row in rows.items()
                                                                if key not in {'heatcharting_visual', 'tradfye_visual', 'visual_risk'}},
                  'suggested_trade_levels': levels, 'outcome': None, 'mfe': None, 'mae': None,
                  'outcome_quality': 'UNAVAILABLE_WITHOUT_VERIFIED_SUBSEQUENT_QUOTES',
                  'lifecycle': [{'stage': stage, 'timestamp_ms': now, 'reason': 'VISUAL_CONSENSUS_EVIDENCE'}
                                for stage in (('OBSERVED', 'ANALYZING', 'DEVELOPING') if self.preliminary else ('OBSERVED', 'ANALYZING', 'VALIDATED', 'CONFIRMED', 'PUBLISHED', 'ACTIVE'))]}
        self._persist('signals', signal)
        for stage in signal['lifecycle']:
            self.db.execute('INSERT INTO visual_audit(signal_id,timestamp_ms,stage,reason) VALUES (?,?,?,?)',
                            (signal_id, now, stage['stage'], stage['reason']))
        self._notify(('DEVELOPING_' if self.preliminary else 'CONFIRMED_') + decision['direction'], now, decision['category'] + ' · visual consensus', signal_id=signal_id)
        self.revision += 1

    def _maintain(self, now):
        for source, state in self.sources.items():
            old_status = state['status']
            fresh = self._fresh(source, now)
            status = state['state']
            if state['state'] in {'READY', 'HIDDEN'}:
                status = ('PAUSED' if state.get('vendor_feed', {}).get('status') == 'PAUSED'
                          else 'WAITING_FOR_MARKET_CONTEXT' if not self._market_context(state)
                          else 'OBSERVING' if fresh else 'STALE')
            if not self.config.enabled:
                status = 'DISABLED'
            state['connected'] = status == 'OBSERVING'
            state['status'] = status
            if status != old_status:
                self.revision += 1
                if status in {'PAUSED', 'STALE', 'DISCONNECTED', 'ERROR', 'LOGIN_REQUIRED'}:
                    self._notify('SOURCE_' + status, now, source + ' visual observation: ' + status.lower(), source=source)
                elif status == 'OBSERVING' and old_status in {'PAUSED', 'STALE', 'DISCONNECTED', 'ERROR', 'LOGIN_REQUIRED'}:
                    self._notify('SOURCE_RECOVERED', now, source + ' visible market observations resumed', source=source)
        for signal in self.records['signals'].values():
            if signal['status'] not in ACTIVE:
                continue
            if now >= signal['expires_at_ms']:
                self._transition(signal, 'EXPIRED', 'SIGNAL_EXPIRY', now)
            elif signal.get('strategy_agent') and not self._strategy_image_fresh(now):
                self._transition(signal, 'INVALIDATED', 'CHART_IMAGE_HIDDEN_STALE_OR_FROZEN', now)
            elif signal.get('strategy_agent') and signal.get('stop') is not None and (price := self._strategy_price(now, signal['direction'])) is not None and (
                    price <= signal['stop'] if signal['direction'] == 'BUY' else price >= signal['stop']):
                self._transition(signal, 'INVALIDATED', 'OBSERVED_STRUCTURAL_STOP_CROSSED', now)
            elif not signal.get('strategy_agent') and not all(self._fresh(source, now) for source in signal['source_websites']):
                self._transition(signal, 'INVALIDATED', 'SOURCE_OBSERVATION_STALE_OR_MISSING', now)
            elif self._broker_validation(now)['status'] == 'DEVIATION':
                self._transition(signal, 'INVALIDATED', 'BROKER_PRICE_DEVIATION', now)
            elif any(self.latest.get(source, {}).get('instrument') != signal['instrument'] or
                     (self.latest.get(source, {}).get('timeframe') not in ('M1', 'M3', 'M5', 'M15', 'M30', 'H1') if self.master_contract
                      else self.latest.get(source, {}).get('timeframe') != signal['timeframe']) for source in signal['source_websites']):
                self._transition(signal, 'INVALIDATED', 'VISIBLE_INSTRUMENT_OR_TIMEFRAME_CHANGED', now)

    def maintain(self, now_ms=None):
        now = int(time.time() * 1000) if now_ms is None else now_ms
        with self.lock:
            self.last_now = now
            old = self.revision
            self._maintain(now)
            if self.strategy_engine.decision.get('direction') in {'BUY', 'SELL'} and not self._strategy_image_fresh(now):
                self.strategy_engine.analyze(self._context(now))
                self.revision += 1
            if self.revision != old or (self.pending_analysis and (self.last_analysis_ms is None or now - self.last_analysis_ms >= self.config.analysis_interval_ms)):
                self._analyze(now)
                self.pending_analysis = False
            self.db.commit()
            return {'revision': self.revision}

    def _strategy_price(self, now, direction):
        quotes = [q for q in self.broker_quotes.values() if 0 <= now-q['timestamp_ms'] <= self.config.max_age_ms]
        if self.master_contract and quotes:
            quote = max(quotes, key=lambda q: q['timestamp_ms'])
            return quote['bid'] if direction == 'BUY' else quote['ask']
        return self.sources.get('heatcharting', {}).get('observed_price')

    def _observe_strategy_outcomes(self, quote, now):
        """Only later quotes from the signal's original account/session can resolve it."""
        timestamp = quote['timestamp_ms']
        for signal in self.records['signals'].values():
            if (not signal.get('strategy_agent') or signal['status'] != 'CONFIRMED'
                    or timestamp <= max(signal['created_at_ms'], signal.get('last_verified_price_ms', 0))
                    or any(signal.get('broker_identity', {}).get(k) != quote[k] for k in ('account_id', 'session_id', 'symbol'))
                    or any(signal.get(k) is None for k in ('entry', 'stop', 'tp1', 'tp2'))):
                continue
            sign = 1 if signal['direction'] == 'BUY' else -1
            price = quote['bid'] if sign == 1 else quote['ask']
            risk = abs(signal['entry']-signal['stop'])
            if risk <= 0:
                continue
            excursion = (price-signal['entry'])*sign
            signal.update(mfe=max(signal.get('mfe') or 0, excursion, 0),
                          mae=max(signal.get('mae') or 0, -excursion, 0),
                          last_verified_price_ms=timestamp, outcome_quality='VERIFIED_SUBSEQUENT_QUOTES')
            if (price-signal['stop'])*sign <= 0:
                signal['outcome'] = {'result': 'STOP_HIT', 'realized_r': -1., 'timestamp_ms': timestamp,
                    'quality': 'VERIFIED_QUOTE_OBSERVATION_NOT_EXECUTION'}
                self._transition(signal, 'STOP_LOSS_HIT', 'VERIFIED_ACCOUNT_QUOTE_STOP_HIT', now)
            else:
                final = 3 if signal.get('tp3') is not None else 2
                for target in range(1, final+1):
                    key = 'target_'+str(target)+'_hit_ms'
                    if (price-signal['tp'+str(target)])*sign >= 0 and not signal.get(key):
                        signal[key] = timestamp
                        signal['target_progress'] = target
                        signal['lifecycle'].append({'stage': 'TARGET_'+str(target)+'_HIT',
                            'timestamp_ms': timestamp, 'reason': 'VERIFIED_ACCOUNT_QUOTE'})
                        self._notify('TARGET_'+str(target)+'_HIT', now, signal['category']+' target '+str(target)+' observed', signal_id=signal['id'])
                if signal.get('target_progress') == final:
                    signal['outcome'] = {'result': 'TARGET_HIT',
                        'realized_r': abs(signal['tp'+str(final)]-signal['entry'])/risk,
                        'timestamp_ms': timestamp, 'time_to_target_ms': timestamp-signal['created_at_ms'],
                        'quality': 'VERIFIED_QUOTE_OBSERVATION_NOT_EXECUTION'}
                    self._transition(signal, 'TARGET_HIT', 'VERIFIED_ACCOUNT_QUOTE_FINAL_TARGET_HIT', now)
            self._persist('signals', signal)
            self.performance_cache = None
            self.revision += 1

    def observe_verified_price(self, event, now_ms=None):
        """Called only after existing source approval/normalization checks succeed."""
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if getattr(event, 'kind', None) != 'quote' or getattr(event, 'quality', None) != 'VERIFIED_QUOTE':
            return {'accepted': False, 'reason': 'VERIFIED_QUOTE_REQUIRED', 'revision': self.revision}
        timestamp = int(event.timestamp.timestamp() * 1000)
        if event.instrument.canonical_symbol != self.instrument or event.source not in self.source_names or timestamp > now + 500 or now - timestamp > self.config.max_age_ms:
            return {'accepted': False, 'reason': 'VERIFIED_QUOTE_FRESHNESS_OR_IDENTITY_FAILED', 'revision': self.revision}
        with self.lock:
            key = (event.source, event.session_id, event.event_id)
            if key in self.verified_seen:
                return {'accepted': True, 'duplicate': True, 'revision': self.revision}
            self.verified_seen[key] = True
            while len(self.verified_seen) > 20000:
                self.verified_seen.popitem(last=False)
            for signal in self.records['signals'].values():
                if signal['status'] != 'CONFIRMED' or event.source not in signal['source_websites'] or timestamp <= signal['created_at_ms'] or timestamp <= signal.get('last_verified_price_ms', 0):
                    continue
                price = event.bid if signal['direction'] == 'BUY' else event.ask
                if price is None or price <= 0:
                    continue
                sign = 1 if signal['direction'] == 'BUY' else -1
                excursion = (price - signal['entry']) * sign
                signal['mfe'] = max(signal['mfe'] or 0, excursion, 0)
                signal['mae'] = max(signal['mae'] or 0, -excursion, 0)
                signal['last_verified_price_ms'] = timestamp
                signal['outcome_quality'] = 'VERIFIED_SUBSEQUENT_QUOTES'
                risk = abs(signal['entry'] - signal['stop'])
                if sign * (price - signal['stop']) <= 0:
                    signal['outcome'] = {'result': 'STOP_HIT', 'realized_r': -1., 'timestamp_ms': timestamp,
                                         'time_to_invalidation_ms': timestamp - signal['created_at_ms'],
                                         'quality': 'VERIFIED_QUOTE_OBSERVATION_NOT_EXECUTION'}
                    self._transition(signal, 'INVALIDATED', 'VERIFIED_QUOTE_STOP_HIT', now)
                elif sign * (price - signal['tp2']) >= 0:
                    signal['outcome'] = {'result': 'TARGET_HIT', 'realized_r': abs(signal['tp2'] - signal['entry']) / risk,
                                         'timestamp_ms': timestamp, 'time_to_target_ms': timestamp - signal['created_at_ms'],
                                         'quality': 'VERIFIED_QUOTE_OBSERVATION_NOT_EXECUTION'}
                    self._transition(signal, 'TARGET_HIT', 'VERIFIED_QUOTE_TARGET_2_HIT', now)
                elif sign * (price - signal['tp1']) >= 0 and not signal.get('target_1_hit_ms'):
                    signal['target_1_hit_ms'] = timestamp
                    self._notify('TARGET_1_HIT', now, signal['category'] + ' first suggested target observed', signal_id=signal['id'])
                self._persist('signals', signal)
                self.performance_cache = None
                self.revision += 1
            self.db.commit()
            return {'accepted': True, 'revision': self.revision}

    def history(self, kind='signals', offset=0, limit=100):
        if kind not in {'signals', 'decisions', 'observations', 'notifications', 'rejected', 'audit', 'structures'}:
            raise ValueError('Unknown visual history kind')
        if not 0 <= offset <= 1000000 or not 1 <= limit <= 500:
            raise ValueError('Invalid visual history bounds')
        with self.lock:
            if kind == 'audit':
                return [{'id': row[0], 'signal_id': row[1], 'timestamp_ms': row[2], 'stage': row[3], 'reason': row[4]}
                        for row in self.db.execute('SELECT id,signal_id,timestamp_ms,stage,reason FROM visual_audit ORDER BY id DESC LIMIT ? OFFSET ?', (limit, offset))]
            return [json.loads(row[0]) for row in self.db.execute(f'SELECT payload FROM visual_{kind} ORDER BY rowid DESC LIMIT ? OFFSET ?', (limit, offset))]

    def _performance(self):
        # Query durable outcomes rather than only the bounded recent view.
        if self.performance_cache is not None:
            return copy.deepcopy(self.performance_cache)
        signals = [json.loads(row[0]) for row in self.db.execute('SELECT payload FROM visual_signals')]
        evaluated = [row for row in signals if row.get('outcome') and row.get('outcome_quality') == 'VERIFIED_SUBSEQUENT_QUOTES']
        outcomes = [row['outcome']['realized_r'] for row in evaluated]
        gains, losses = sum(value for value in outcomes if value > 0), -sum(value for value in outcomes if value < 0)
        self.performance_cache = {'samples': len(evaluated), 'accuracy': sum(value > 0 for value in outcomes) / len(outcomes) * 100 if outcomes else None,
                'win_rate': sum(value > 0 for value in outcomes) / len(outcomes) * 100 if outcomes else None,
                'average_mfe': mean(row['mfe'] for row in evaluated) if evaluated else None,
                'average_mae': mean(row['mae'] for row in evaluated) if evaluated else None,
                'average_reward_risk': mean(row['risk_reward'][-1] if isinstance(row['risk_reward'], list) else row['risk_reward'] for row in evaluated) if evaluated else None,
                'expectancy': mean(outcomes) if outcomes else None, 'profit_factor': gains / losses if losses else None,
                'average_time_to_target_ms': mean(row['outcome']['time_to_target_ms'] for row in evaluated if 'time_to_target_ms' in row['outcome']) if any('time_to_target_ms' in row['outcome'] for row in evaluated) else None,
                'outcome_source': 'VERIFIED_SUBSEQUENT_QUOTES_ONLY',
                'result_type': 'SIMULATED_PRICE_REFERENCE_OUTCOMES_NOT_BROKER_EXECUTIONS',
                'commission_and_slippage': 'NOT_INCLUDED', 'historical_win_probability': None,
                'unavailable_reason': None if evaluated else 'NO_VERIFIED_SUBSEQUENT_PRICE_OUTCOMES'}
        return copy.deepcopy(self.performance_cache)

    def snapshot(self, now_ms=None):
        now = int(time.time() * 1000) if now_ms is None else now_ms
        with self.lock:
            if self.history_counts_cache is None:
                statuses = dict(self.db.execute("SELECT json_extract(payload,'$.status'), COUNT(*) FROM visual_signals GROUP BY 1"))
                self.history_counts_cache = {'signals': sum(statuses.values()),
                    'rejected': self.db.execute('SELECT COUNT(*) FROM visual_rejected').fetchone()[0],
                    'invalidated': statuses.get('INVALIDATED', 0), 'expired': statuses.get('EXPIRED', 0)}
            recent_signals = list(self.records['signals'].values())[::-1]
            # Send every active setup, plus a small completed window. Detailed
            # historical evidence is read through the paginated history API.
            live_signals = [row for row in recent_signals if row['status'] in ACTIVE]
            live_signals += [row for row in recent_signals if row['status'] not in ACTIVE][:20]
            sources = copy.deepcopy(self.sources)
            for source, row in sources.items():
                row.pop('field_state', None)
                row.pop('method_times', None)
                if row['state'] in {'READY', 'HIDDEN'} and not self._fresh(source, now):
                    row['status'] = ('PAUSED' if row.get('vendor_feed', {}).get('status') == 'PAUSED'
                                     else 'STALE' if self._market_context(row) else 'WAITING_FOR_MARKET_CONTEXT')
                    row['connected'] = False
                if not self.config.enabled:
                    row['status'], row['connected'] = 'DISABLED', False
                dom = row['dom_available']
                row['capabilities'] = {
                    'visual_observation': {'available': bool(row['screenshot_available']), 'status': 'AVAILABLE' if row['screenshot_available'] else 'UNAVAILABLE'},
                    'dom_observation': {'available': dom, 'status': 'AVAILABLE' if dom else 'UNAVAILABLE'},
                    'numerical_feed': {'available': False, 'status': 'SEPARATE_APPROVED_INTERFACE_REQUIRED'},
                    'verified_trades': {'available': False, 'status': 'NOT_PROVIDED_BY_VISUAL_ANALYSIS'},
                    'verified_book': {'available': False, 'status': 'NOT_PROVIDED_BY_VISUAL_ANALYSIS'},
                    'verified_source_timestamp': {'available': False, 'status': 'UNVERIFIED'},
                }
                row['freshness_ms'] = now - row['last_observation_ms'] if row['last_observation_ms'] else None
                row['market_age_ms'] = now - row['last_price_change_ms'] if row['last_price_change_ms'] else None
                if self.latest.get(source):
                    row['source_timestamp_ms'] = self.latest[source]['source_timestamp_ms']
            agents = []
            for agent in self.agents:
                row = copy.deepcopy(agent.latest) if agent.latest else {
                    'key': agent.key, 'agent': agent.key, 'label': agent.label, 'status': 'WAITING',
                    'available': False, 'approved': False, 'bias': None, 'reasons': ['NO_OBSERVATION_ANALYZED'],
                    'details': {}, 'duration_ms': None, 'processed': 0, 'errors': 0,
                    'last_success_ms': None, 'observation_ids': []}
                if agent.key.endswith('_visual') and agent.key.removesuffix('_visual') in self.source_names:
                    state = sources[agent.key.removesuffix('_visual')]['status']
                    if state in {'PAUSED', 'DISCONNECTED', 'ERROR', 'LOGIN_REQUIRED', 'STALE', 'UNAVAILABLE', 'DISABLED'}:
                        row.update(status=state, available=False, approved=False)
                elif not any(self._fresh(source, now) for source in self.source_names) and row['status'] == 'RUNNING':
                    row.update(status='WAITING', available=False, approved=False)
                agents.append(row)
            return {'sources': sources, 'agents': agents, 'observations': sorted(copy.deepcopy(list(self.latest.values())), key=lambda row: row['observed_at_ms'], reverse=True),
                    'strategy_agents': self.strategy_engine.snapshot() if self.instrument == 'XAUUSD' else [],
                    'ai_market_decision': copy.deepcopy(self.strategy_engine.decision),
                    'chart_image': copy.deepcopy(self.chart_images.get('heatcharting')),
                    'activity': {'observation_status': 'OBSERVING' if self._strategy_image_fresh(now) else 'UNAVAILABLE_OR_STALE',
                        'last_frame_ms': self.chart_images.get('heatcharting', {}).get('captured_at_ms'),
                        'last_analysis_ms': self.last_analysis_ms,
                        'patterns': copy.deepcopy(self.strategy_engine.patterns) if self._strategy_image_fresh(now) else [],
                        'structures': copy.deepcopy(self.strategy_engine.structures) if self._strategy_image_fresh(now) else [],
                        'structure_events': copy.deepcopy(list(self.records['structures'].values())[-20:][::-1]),
                        'drawing_status': 'SUPPORTED_VENDOR_INTERFACE_UNAVAILABLE', 'drawings_applied': 0,
                        'candle_recognition_status': 'CANDLES_RECOGNIZED' if self.chart_images.get('heatcharting', {}).get('candles') else 'UNSUPPORTED_OR_UNAVAILABLE_CANDLE_MORPHOLOGY',
                        'signal_state': 'ACTIVE' if any(row['status'] == 'CONFIRMED' for row in live_signals) else 'WAITING_FOR_CONFIRMATION' if live_signals and live_signals[0]['status'] == 'DEVELOPING' else 'SCANNING'},
                    'signals': [self._live_signal(row) for row in live_signals],
                    'rejected_signals': copy.deepcopy(list(self.records['rejected'].values())[-20:][::-1]),
                    'history_counts': dict(self.history_counts_cache),
                    'main_agent_count': 9 if self.instrument == 'XAUUSD' else 0,
                    'specialist_subagent_count': 89 if self.instrument == 'XAUUSD' else 0,
                    'calibration_status': self.calibration_status,
                    'architecture': 'NINE_MAIN_STRATEGY_AGENTS' if self.master_contract else 'LEGACY_WITH_STRATEGY_OBSERVERS',
                    # Live delivery needs recent decisions; full history remains
                    # available through the paginated durable history endpoint.
                    'decisions': copy.deepcopy(list(self.records['decisions'].values())[-20:][::-1]),
                    'notifications': copy.deepcopy(list(self.records['notifications'].values())[-20:][::-1]),
                    'performance': self._performance(), 'config': self.config.model_dump(), 'revision': self.revision,
                    'processing_ms': self.analysis_ms, 'last_analysis_ms': self.last_analysis_ms,
                    'origin': 'LIVE_BROWSER_VISIBLE_EVIDENCE', 'confidence_is_probability': False,
                    'broker_validation': self._broker_validation(now),
                    'publication_scope': 'VISUAL_DECISION_SUPPORT'}

    @staticmethod
    def _live_signal(signal):
        """Keep one specialist copy in live packets; full evidence is durable history."""
        row = copy.deepcopy(signal)
        for key in ('ai_interpretation', 'suggested_trade_levels'):
            details = row.get(key)
            if isinstance(details, dict):
                details.pop('specialists', None)
        for evidence in row.get('supporting_evidence', []):
            if isinstance(evidence.get('details'), dict):
                evidence['details'].pop('specialists', None)
        return row

    def close(self):
        with self.lock:
            if not self.closed:
                self.closed = True
                self.db.commit()
                self.db.close()
