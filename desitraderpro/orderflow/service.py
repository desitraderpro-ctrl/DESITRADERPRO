import copy
import time
from typing import Any

from ..execution_store import ExecutionStore
from ..microstructure.config import AnalyticsConfig
from ..microstructure.runtime import StreamAnalytics
from ..mt5_connector import symbol_mapping
from .binance import GOLD_SOURCE, SOURCE, BinanceFeed, rest_json
from .provenance import aligned, envelope, positive


class OrderFlowService:
    """Chart facade over the existing analytics engines; never an execution adapter."""
    def __init__(self, analytics, db):
        self.analytics, self.db = analytics, db
        self.binance = BinanceFeed(analytics)
        self.gold = BinanceFeed(analytics, GOLD_SOURCE)
        self.exchange_feeds = {SOURCE: self.binance, GOLD_SOURCE: self.gold}
        self.marketdata = None
        self.live_started = False
        self.update_identities()

    def update_identities(self):
        self.analytics.identities.update({a['id']: {'broker': a['broker']} for a in self.db.accounts()})

    def start(self):
        self.live_started = True
        self.binance.start()
        if self.db.setting('optional_paxg_reference', False):
            self.gold.start()

    def activate_source(self, source, symbol):
        """An explicit live subscription opts in to an optional public feed."""
        self.validate_source(source, symbol)
        if self.live_started and self.is_exchange(source):
            feed = self.exchange_feeds[source]
            if feed.task is None or feed.task.done():
                feed.start()

    async def close(self):
        self.live_started = False
        for feed in self.exchange_feeds.values():
            await feed.close()

    def is_exchange(self, source):
        return source in self.exchange_feeds

    def quantity_unit(self, source):
        return self.exchange_feeds[source].quantity_unit if self.is_exchange(source) else 'BROKER_SUPPLIED_UNITS'

    def source_label(self, source):
        if source == GOLD_SOURCE:
            return 'BINANCE PAXGUSDT - GOLD TOKEN EXCHANGE REFERENCE'
        if source == SOURCE:
            return 'BINANCE BTCUSDT - LIVE EXCHANGE DATA'
        account: dict[str, Any] = next((a for a in self.db.accounts() if a['id'] == source), {})
        return account.get('broker', 'MT5') + ' / ' + account.get('nickname', '')

    def sources(self):
        self.update_identities()
        rows = [{'id': source, 'label': self.source_label(source), 'broker': 'BINANCE_SPOT',
                 'kind': 'EXCHANGE', 'reference_market': 'XAUUSD' if source == GOLD_SOURCE else 'BTCUSD',
                 'instrument_note': 'PAXG is tokenized gold. This is a separate spot instrument, not XM/Vantage XAUUSD or COMEX futures.' if source == GOLD_SOURCE else 'Separate Binance Spot instrument from broker BTCUSD.',
                 'instruments': [{'symbol': feed.symbol, 'instrument': feed.symbol, 'available': True}],
                 'feed': feed.status(), 'execution_authority': False}
                for source, feed in self.exchange_feeds.items()]
        execution = ExecutionStore(self.db)
        with self.analytics.lock:
            for account in self.db.accounts():
                specs = [v for (a, _), v in self.analytics.specs.items() if a == account['id']]
                mapping = symbol_mapping(specs)
                instruments = [{'instrument': canonical, 'symbol': candidate,
                                'available': True, 'subscribed': candidate in account['symbols']}
                               for canonical in ('XAUUSD', 'BTCUSD')
                               for candidate in mapping[canonical]['alternatives']]
                control = execution.status(account['id'])
                ready = bool(control['verification'].get('operational') and time.time() - control['verification'].get('checked_epoch', 0) <= 10)
                connected = account['status'] in ('CONNECTED_READ_ONLY', 'LIVE_LOCKED')
                status = 'CONNECTED_EXECUTION_ENABLED' if connected and control['auto_operational'] else 'CONNECTED_EXECUTION_AUTHORIZED' if connected and control['authorized'] and ready else account['status']
                rows.append({'id': account['id'], 'label': self.source_label(account['id']),
                             'broker': account['broker'], 'kind': 'BROKER', 'instruments': instruments,
                             'subscribed_symbols': account['symbols'],
                             'status': status, 'monitoring_status': account['status'], 'mode': account['mode'],
                             'execution': {'state': control['state'], 'authorized': control['authorized'],
                                           'auto_enabled': control['auto_enabled'], 'operational': control['auto_operational'],
                                           'permissions_ready': ready, 'errors': control['verification'].get('errors', [])},
                             'execution_authority': 'EXISTING_AUTHORIZED_EA_ONLY'})
        return rows

    def validate_source(self, source, symbol):
        if self.is_exchange(source):
            if symbol != self.exchange_feeds[source].symbol:
                raise ValueError('Select the exact exchange instrument; it cannot be routed as a broker CFD')
        elif not any(a['id'] == source for a in self.db.accounts()):
            raise ValueError('Unknown broker source')
        elif (source, symbol) not in self.analytics.specs:
            raise ValueError('Select an actual discovered broker symbol')

    @staticmethod
    def patterns(stream, flow, book, now):
        recent = [t for t in stream.flow.tape if 0 <= now - t['time_msc'] <= 10000]
        if not recent or flow['status'] != 'LIVE' or not stream.trade_complete:
            return []
        recent = [t for t in recent if t['side'] in ('BUY', 'SELL') and t['quality'] != 'ESTIMATED']
        if len(recent) < 2:
            return []
        step = stream.tick_size * stream.config.ticks_per_level
        buying = sum(t['volume'] for t in recent if t['side'] == 'BUY')
        selling = sum(t['volume'] for t in recent if t['side'] == 'SELL')
        move = max(t['price'] for t in recent) - min(t['price'] for t in recent)
        base = {'timestamp_ms': recent[-1]['time_msc'], 'expires_ms': recent[-1]['time_msc'] + stream.config.max_age_ms,
                'source': recent[-1]['source'], 'status': 'POTENTIAL', 'window_ms': 10000,
                'evidence': {'aggressive_buy_volume': buying, 'aggressive_sell_volume': selling,
                             'price_range': move, 'observed_aggregate_events': len(recent),
                             'dom_available': book['status'] == 'LIVE',
                             'observed_replenishments': book['observed_replenishments'] if book['status'] == 'LIVE' else None},
                'calibration': 'No statistically calibrated confidence supplied'}
        output = []
        if move <= step * 2 and max(buying, selling) >= stream.config.large_trade_volume:
            output.append({**base, 'kind': 'ABSORPTION',
                           'label': 'Potential buying absorption' if buying > selling else 'Potential selling absorption'})
        previous = [t for t in recent if 5000 < now - t['time_msc'] <= 10000]
        current = [t for t in recent if now - t['time_msc'] <= 5000]
        if len(previous) >= 5 and current:
            old = sum(t['volume'] for t in previous)
            volume = sum(t['volume'] for t in current)
            old_delta = sum(t['volume'] * (1 if t['side'] == 'BUY' else -1) for t in previous)
            delta = sum(t['volume'] * (1 if t['side'] == 'BUY' else -1) for t in current)
            new_high = max(t['price'] for t in current) > max(t['price'] for t in previous)
            new_low = min(t['price'] for t in current) < min(t['price'] for t in previous)
            rejection = current[-1]['price'] < max(t['price'] for t in current) if new_high else current[-1]['price'] > min(t['price'] for t in current)
            if old >= stream.config.large_trade_volume and volume < old * .5 and abs(delta) < abs(old_delta) and (new_high or new_low) and rejection:
                output.append({**base, 'kind': 'EXHAUSTION',
                    'label': 'Potential buyer exhaustion' if new_high else 'Potential seller exhaustion',
                    'evidence': {**base['evidence'], 'previous_volume': old, 'current_volume': volume,
                                 'previous_delta': old_delta, 'current_delta': delta,
                                 'new_extreme': 'HIGH' if new_high else 'LOW', 'price_rejection': True}})
        return output

    def snapshot(self, source, symbol, seconds=60, depth=20, session='session'):
        result = self._snapshot(source, symbol, seconds, depth, session)
        genuine = result['footprint'].get('genuine_trade_side_volume', False)
        result['executed_cvd'] = ({**result['cvd'], 'genuine_executed_delta': True} if genuine else
            {'status': 'EXECUTED_DELTA_UNAVAILABLE', 'value': None, 'series': [], 'genuine_executed_delta': False,
             'reason': 'Classified executed trades are unavailable from this source.'})
        result['executed_footprint'] = (copy.deepcopy(result['footprint']) if genuine else
            {'status': 'EXECUTED_VOLUME_UNAVAILABLE', 'bars': [], 'genuine_trade_side_volume': False})
        result['executed_analytics'] = (copy.deepcopy(result['analytics']) if genuine else
            {'status': 'INSUFFICIENT_EXECUTED_VOLUME_DATA', 'events': [],
             'reason': 'Absorption and exhaustion require genuine executed-volume evidence.'})
        if self.marketdata and not self.is_exchange(source):
            estimate = self.marketdata.quote_snapshot(source, symbol, seconds, session)
            result['quote_activity_cvd'] = estimate.get('cvd', {'status': 'WAITING_FOR_TICKS', 'series': []})
            result['broker_volume_profile'] = estimate.get('broker_volume_profile', {})
            if not result['footprint'].get('genuine_trade_side_volume'):
                result.update(estimate)
                result['quantity_unit'] = 'QUOTE_OBSERVATIONS'
                result['data_quality'] = 'ESTIMATED'
            else:
                result['analytics_mode'] = 'VERIFIED'
            if not self.marketdata.config.dom_enabled:
                result['dom'] = {'status': 'DISABLED', 'bids': [], 'asks': [], 'reason': 'DOM collection disabled'}
            if not self.marketdata.config.liquidity_enabled or not self.marketdata.config.dom_enabled:
                result['heatmap'] = {'status': 'DISABLED', 'snapshots': []}
                result['imbalance'] = {'status': 'DISABLED', 'series': []}
            result['feed_controls'] = self.marketdata.config.model_dump()
            if 'quote_health' in estimate:
                for key in ('quote_health', 'quote_status', 'quote_age_ms', 'received_events', 'transport_source'):
                    result[key] = estimate.get(key)
        for name, kind in (('footprint', 'EXECUTED_TRADES' if genuine else 'QUOTE_ACTIVITY'), ('cvd', 'EXECUTED_DELTA' if genuine else 'QUOTE_DIRECTION'),
                           ('volume_profile', 'PROFILE'), ('dom', 'BROKER_DEPTH'), ('heatmap', 'DEPTH_HISTORY'), ('imbalance', 'DEPTH_IMBALANCE')):
            panel = result.get(name, {})
            panel['source_id'], panel['symbol'], panel['data_type'] = source, symbol, kind
            is_depth = name in ('dom', 'heatmap', 'imbalance')
            panel['last_update_ms'] = result.get('dom', {}).get('last_ms') if is_depth else panel.get('last_ms') or (result.get('quote') or {}).get('time_msc')
            panel['data_age_ms'] = int(time.time()*1000)-panel['last_update_ms'] if panel.get('last_update_ms') else None
            panel['connection_status'] = result.get('quote_health', {}).get('connection_status', result.get('status'))
            panel['received_events'] = (result.get('dom', {}).get('received_events', 0) if is_depth else
                                        panel.get('trade_count', result.get('received_events', 0)) if genuine else result.get('received_events', 0))
            panel['data_quality'] = 'BROKER_DOM' if is_depth else 'EXECUTED_VOLUME' if genuine else 'ESTIMATED_QUOTE_ACTIVITY'
            if name == 'volume_profile' and panel.get('method') in ('QUOTE_COUNT', 'OBSERVED_QUOTE_COUNT_ESTIMATE'):
                panel['data_quality'], panel['quantity_unit'] = 'ESTIMATED_QUOTE_ACTIVITY', 'QUOTE_OBSERVATIONS'
        if result.get('dom', {}).get('status') not in ('LIVE', 'LEVEL 1 ONLY'):
            result['imbalance']['value'] = None
            if not result.get('heatmap', {}).get('snapshots'):
                result['heatmap']['availability_status'] = 'WAITING_FOR_REAL_DEPTH_HISTORY'
        if result.get('dom', {}).get('status') in ('UNAVAILABLE', 'NOT CONFIGURED', 'DISCONNECTED'):
            result['dom']['availability_status'] = 'BROKER_DOM_UNAVAILABLE'
        return result

    def _snapshot(self, source, symbol, seconds=60, depth=20, session='session'):
        self.validate_source(source, symbol)
        if not 1 <= seconds <= 86400 or depth not in (5, 10, 20, 50, 0):
            raise ValueError('Unsupported timeframe or depth')
        with self.analytics.lock:
            result = self.analytics.snapshot(source, symbol)
            stream = self.analytics.streams.get((source, symbol))
            if stream:
                stream.flow.ensure_period(seconds)
            source_now = int(time.time() * 1000) + (stream.spec.get('clock_offset_ms', 0) if stream else 0)
            flow = stream.flow.snapshot(source_now, seconds, 120) if stream else {}
            if stream and not stream.trade_complete:
                flow['status'], flow['cvd'] = 'UNAVAILABLE', None
                flow['reason'] = 'Unobserved trade ID gap; reset the observed window to start new coverage'
            book = result.get('book', {})
            if result['status'] in ('STALE', 'DISCONNECTED', 'UNAVAILABLE'):
                if flow.get('status') in ('LIVE', 'ESTIMATED'):
                    flow['status'] = result['status']
            profile = result.get('profiles', {}).get('windows', {}).get(session, {})
            if stream:
                full_profile = stream.profile.snapshot().get(session, {})
                profile = {**full_profile, 'method': result.get('volume_method')}
            selected_book = copy.deepcopy(book)
            level1_only = bool(book.get('bids') and book.get('asks') and len(book['bids']) == len(book['asks']) == 1)
            if not self.is_exchange(source) and level1_only:
                selected_book['status'] = 'LEVEL 1 ONLY'
                selected_book['reason'] = 'Broker supplied only its best bid and ask level'
            if depth:
                for side in ('bids', 'asks'):
                    selected_book[side] = book.get(side, [])[:depth]
            feed = self.exchange_feeds.get(source)
            if feed and depth == 0 and feed.book and feed.status()['order_book_synchronized']:
                full = feed.book.levels(20000)
                selected_book['bids'] = [{'price': r['price'], 'volume': r['volume']} for r in full if r['side'] == 'BID']
                selected_book['asks'] = [{'price': r['price'], 'volume': r['volume']} for r in full if r['side'] == 'ASK']
            patterns = self.patterns(stream, flow, book, source_now) if stream else []
            if self.is_exchange(source) and not self.exchange_feeds[source].status()['order_book_synchronized']:
                selected_book['status'] = 'UNAVAILABLE'
                selected_book['reason'] = 'Exchange order book is unsynchronized or stale'
            bars = flow.get('periods', {}).get(str(seconds), {}).get('bars', [])
            quote_analysis = []
            if stream and not self.is_exchange(source) and stream.config.volume_source == 'QUOTE_COUNT':
                groups: dict[int, dict[str, Any]] = {}
                for price, count, stamp in stream.observations:
                    start = stamp // (seconds * 1000) * seconds
                    item = groups.setdefault(start, {'time': start, 'open': price, 'high': price, 'low': price, 'close': price, 'observed_quotes': 0})
                    item['high'], item['low'], item['close'] = max(item['high'], price), min(item['low'], price), price
                    item['observed_quotes'] += count
                quote_analysis = list(groups.values())[-120:]
            genuine = bool(flow.get('trade_count') and flow.get('aggressor_status') == 'LIVE' and not flow.get('inferred_volume')
                           and not flow.get('unknown_volume') and stream and stream.trade_complete)
            book_available = selected_book.get('status') == 'LIVE'
            source_label = self.source_label(source)
            return {'source_id': source, 'source_label': source_label, 'symbol': symbol,
                'source_kind': 'EXCHANGE' if self.is_exchange(source) else 'BROKER',
                'instrument_note': 'PAXGUSDT tokenized-gold exchange reference; separate from broker GOLD/XAUUSD.' if source == GOLD_SOURCE else None,
                'status': result['status'], 'quote': result.get('quote'), 'price': result.get('price'),
                'timeframe_seconds': seconds, 'configuration': result.get('configuration'),
                'data_quality': 'EXCHANGE_TRADE' if self.is_exchange(source) else 'BROKER_TICK',
                'quantity_unit': self.quantity_unit(source),
                'coverage': result.get('coverage'), 'history_complete': False,
                'generated_at_ms': result.get('generated_at_ms'), 'served_at_ms': int(time.time() * 1000),
                'health': result.get('health'), 'provenance': result.get('quote', {}).get('provenance') if result.get('quote') else None,
                'footprint': {**flow, 'bars': bars, 'genuine_trade_side_volume': bool(genuine)},
                'quote_analysis': quote_analysis, 'volume_profile': profile,
                'cvd': {'status': flow.get('status', 'UNAVAILABLE'), 'value': flow.get('cvd'),
                        'session_delta': flow.get('session_cvd'), 'buy': flow.get('buy_volume'), 'sell': flow.get('sell_volume'),
                        'series': [{k: b.get(k) for k in ('time', 'cvd', 'session_cvd', 'delta', 'buy', 'sell')} for b in bars],
                        'divergence': flow.get('periods', {}).get(str(seconds), {}).get('delta_divergence')},
                'dom': selected_book, 'heatmap': {'status': selected_book.get('status', 'UNAVAILABLE'), 'snapshots': book.get('heatmap', []),
                    'scope': 'Actual observed snapshots sampled at 250ms; up to 50 levels per side'},
                'imbalance': {'status': selected_book.get('status', 'UNAVAILABLE'), 'series': book.get('series', []),
                    'value': book.get('imbalance'), 'bid_liquidity': book.get('bid_liquidity'),
                    'ask_liquidity': book.get('ask_liquidity'), 'concentration': book.get('concentration'),
                    'changes': book.get('changes', []), 'scope': 'Up to 50 source-provided levels per side'},
                'analytics': {'status': flow.get('status', 'UNAVAILABLE'), 'events': patterns,
                              'method': 'Uncalibrated evidence-bearing hypotheses; no confirmed trading signal'},
                'capabilities': {'genuine_footprint': bool(genuine), 'dom': book_available,
                    'dom_message': 'LEVEL 1 ONLY' if level1_only and not self.is_exchange(source) else None if book_available else 'LEVEL 2 UNAVAILABLE FROM THIS BROKER' if not self.is_exchange(source) else 'BINANCE LEVEL 2 RECOVERING OR UNAVAILABLE',
                    'quote_message': 'LEVEL 1 ONLY' if not self.is_exchange(source) and result.get('quote') and not book_available else None},
                'confirmation': self.db.setting('micro_veto:' + source + ':' + symbol, {'enabled': False}),
                'automatic_execution': False}

    def configure(self, source, symbol, changes):
        self.validate_source(source, symbol)
        current = self.analytics.snapshot(source, symbol)['configuration']
        allowed = {'ticks_per_level', 'value_area', 'imbalance_ratio', 'imbalance_min_volume',
                   'footprint_seconds', 'session_start', 'timezone', 'large_trade_volume', 'large_order_volume'}
        if set(changes) - allowed:
            raise ValueError('Chart settings may only change chart calculations')
        result = self.analytics.configure(source, symbol, {**current, **changes})
        if self.marketdata and not self.is_exchange(source):
            self.marketdata.configure_chart(source, symbol, result)
        policy_key = 'micro_veto:' + source + ':' + symbol
        policy = self.db.setting(policy_key, {})
        if policy.get('enabled'):
            from ..microstructure.gate import config_hash
            self.db.set_setting(policy_key, {**policy, 'config_hash': config_hash(result)})
        self.db.audit('operator', 'ORDERFLOW_CHART_SETTINGS_CONFIGURED',
                      payload={'source_id': source, 'symbol': symbol, 'execution_authorization_changed': False})
        return result

    def records(self, source, symbol, start, end, count=5000):
        self.validate_source(source, symbol)
        if start < 0 or end < start or not 1 <= count <= 10000:
            raise ValueError('Invalid recorded range or count')
        with self.analytics.history.connection() as db:
            rows = db.execute("SELECT kind,stamp,payload FROM events WHERE account=? AND symbol=? AND stamp BETWEEN ? AND ? AND kind IN ('tick','trade','historical_trade','book') ORDER BY stamp,id LIMIT ?",
                              (source, symbol, start, end, count)).fetchall()
        import json
        return [{'kind': k, 'time_msc': t, 'payload': json.loads(p)} for k, t, p in rows]

    def replay(self, source, symbol, start, end, seconds=60, count=5000):
        if self.marketdata and not self.is_exchange(source):
            self.validate_source(source, symbol)
            return self.marketdata.replay(source, symbol, start, end, seconds, count)
        records = self.records(source, symbol, start, end, count)
        with self.analytics.lock:
            spec = self.analytics.specs.get((source, symbol))
            config = AnalyticsConfig.model_validate(self.analytics.snapshot(source, symbol)['configuration'])
        if not spec:
            raise ValueError('Recorded instrument specification is unavailable')
        if seconds not in config.footprint_seconds:
            config = config.model_copy(update={'footprint_seconds': sorted(set(config.footprint_seconds + [seconds]))[-8:]})
        recorded_step = records[0]['payload'].get('provenance', {}).get('tick_size') if records else None
        if recorded_step:
            spec = {**spec, 'trade_tick_size': float(recorded_step)}
        stream = StreamAnalytics(config, spec, 'RECORDED_REPLAY')
        connection = None
        applied = 0
        for record in records:
            payload, stamp = record['payload'], record['time_msc']
            identity = payload.get('provenance', {}).get('connection_id') or payload.get('provenance', {}).get('terminal_identity')
            if connection is not None and identity and identity != connection:
                stream = StreamAnalytics(config, spec, 'RECORDED_REPLAY')
                applied = 0
            connection = identity or connection
            applied += 1
            if record['kind'] in ('trade', 'historical_trade'):
                stream.trade(payload, stamp, historical=True)
            elif record['kind'] == 'tick':
                stream.tick(payload, 'RECORDED_REPLAY', stamp)
            elif record['kind'] == 'book':
                stream.book.add(payload, 'RECORDED_REPLAY')
        now = records[-1]['time_msc'] if records else end
        flow = stream.flow.snapshot(now, seconds, 120)
        book = stream.book.snapshot(now)
        return {'source_id': source, 'symbol': symbol, 'status': 'RECORDED_REPLAY',
                'automatic_execution': False, 'records': len(records), 'record_limit_reached': len(records) == count,
                'records_in_final_connection_window': applied,
                'first_ms': records[0]['time_msc'] if records else None, 'last_ms': now if records else None,
                'provenance': 'Original recorded timestamps and identities retained; never published into a live or execution stream',
                'footprint': {**flow, 'bars': flow.get('periods', {}).get(str(seconds), {}).get('bars', [])},
                'cvd': {'status': 'RECORDED_REPLAY', 'value': flow['cvd'], 'series': [
                    {k: b.get(k) for k in ('time', 'cvd', 'session_cvd', 'delta', 'buy', 'sell')}
                    for b in flow.get('periods', {}).get(str(seconds), {}).get('bars', [])]},
                'volume_profile': stream.profile.snapshot().get('session', {}), 'dom': book,
                'heatmap': {'status': 'RECORDED_REPLAY', 'snapshots': book['heatmap']},
                'imbalance': {'status': 'RECORDED_REPLAY', 'series': book['series'], 'value': book['imbalance']},
                'analytics': {'status': 'RECORDED_REPLAY', 'events': self.patterns(stream, flow, book, now)},
                'coverage': 'Bounded actual recorded observations; missing history remains absent',
                'data_quality': 'EXCHANGE_TRADE' if self.is_exchange(source) else 'BROKER_TICK',
                'quantity_unit': self.quantity_unit(source),
                'timeframe_seconds': seconds}

    def import_exchange_history(self, start, end, limit=10000, source=SOURCE):
        if not self.is_exchange(source):
            raise ValueError('Select a supported public exchange source')
        symbol = self.exchange_feeds[source].symbol
        unit = self.quantity_unit(source)
        if not 0 < start < end <= int(time.time()*1000) or end-start > 3600000 or not 1 <= limit <= 10000:
            raise ValueError('Choose a past interval of at most one hour and up to 10,000 actual aggregate events')
        spec = self.analytics.specs.get((source, symbol))
        if not spec:
            raise ValueError('Exchange symbol specification is unavailable; connect the public feed first')
        tick_size = spec['trade_tick_size']
        route = f'aggTrades?symbol={symbol}&startTime={start}&endTime={end}&limit=1000'
        stored = duplicates = 0
        last = -1
        exhausted = False
        import json
        with self.analytics.history.connection() as db:
            known = {json.loads(p).get('sequence') for (p,) in db.execute(
                "SELECT payload FROM events WHERE account=? AND symbol=? AND kind IN ('trade','historical_trade') AND stamp BETWEEN ? AND ?", (source, symbol, start, end))}
        while stored + duplicates < limit:
            received = int(time.time()*1000)
            rows = rest_json(route)
            if not rows:
                exhausted = True
                break
            for row in rows:
                identifier, stamp = int(row['a']), int(row['T'])
                if identifier <= last:
                    raise ValueError('Historical exchange identifiers are not increasing')
                last = identifier
                if stamp > end:
                    exhausted = True
                    break
                if stamp < start:
                    continue
                if identifier in known:
                    duplicates += 1
                    continue
                price, volume = positive(row['p']), positive(row['q'])
                if not aligned(row['p'], tick_size) or type(row.get('m')) is not bool or int(row['l']) < int(row['f']):
                    raise ValueError('Invalid historical trade price or aggressor fields')
                payload = {'symbol': symbol, 'time_msc': stamp, 'sequence': identifier, 'price': price,
                    'volume': volume, 'side': 'SELL' if row['m'] else 'BUY',
                    'side_method': 'BINANCE_BUYER_IS_MAKER', 'quality': 'EXCHANGE_TRADE',
                    'source': 'BINANCE_SPOT_AGGTRADE', 'trade_count': int(row['l'])-int(row['f'])+1,
                    'provenance': envelope(source, 'BINANCE_SPOT', symbol, 'HISTORICAL_EXECUTED_TRADE',
                        'EXCHANGE_TRADE', stamp, received, identifier, retrieval_method='BINANCE_PUBLIC_REST',
                        tick_size=tick_size, quantity_unit=unit)}
                if not self.analytics.history.submit(source, symbol, 'historical_trade', stamp, payload):
                    raise ValueError('History queue is full; import stopped')
                known.add(identifier)
                stored += 1
                if stored + duplicates >= limit:
                    break
            if exhausted or len(rows) < 1000 or stored + duplicates >= limit:
                exhausted = exhausted or len(rows) < 1000
                break
            route = f'aggTrades?symbol={symbol}&fromId={last+1}&limit=1000'
        return {'source_id': source, 'symbol': symbol, 'stored': stored, 'duplicates_skipped': duplicates,
                'coverage': 'Actual accessible public aggregate trades only; no historical depth invented',
                'interval_end_reached': exhausted and stored+duplicates < limit, 'limit_reached': stored+duplicates >= limit,
                'live_stream_changed': False, 'automatic_execution': False}
