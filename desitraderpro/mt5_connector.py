"""Official MetaTrader5 data adapter. No strategy or order execution lives here.

Each instance belongs to one existing account worker process because the MT5
Python extension has process-global terminal state.
"""
import math
import multiprocessing as mp
import queue
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

INSTRUMENTS = ("XAUUSD", "EURUSD", "GBPUSD", "BTCUSD")
ALIASES = {"XAUUSD": ("XAUUSD", "GOLD"), "BTCUSD": ("BTCUSD", "BITCOIN")}
TIMEFRAMES = {"M1": 60, "M3": 180, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600,
              "H4": 14400, "D1": 86400}


def utc_iso(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).isoformat()


def symbol_mapping(specs):
    """Rank exact and suffixed broker names; publish alternatives for user choice."""
    result = {}
    for instrument in INSTRUMENTS:
        aliases = ALIASES.get(instrument, (instrument,))
        matches = []
        for spec in specs:
            name = spec.get("name", "")
            upper = name.upper()
            if spec.get("trade_mode", 1) == 0:
                continue
            for rank, alias in enumerate(aliases):
                # Also support broker prefixes (e.g. m.EURUSD) without matching
                # arbitrary descriptions or unrelated instruments.
                index = upper.find(alias)
                if index >= 0 and (index == 0 or not upper[index - 1].isalnum()):
                    suffix = upper[index+len(alias):]
                    if alias in ("GOLD", "BITCOIN") and suffix:
                        known = {"M", "MICRO", "MINI", "PRO", "RAW", "ECN", "CASH", "SPOT"}
                        if suffix[0].isspace() or (suffix[0].isalpha() and suffix not in known and len(suffix)>3):
                            continue  # Exclude Gold Fields / Goldman Sachs equities.
                    matches.append(((upper != alias, rank, len(name), name), name))
                    break
        names = list(dict.fromkeys(name for _, name in sorted(matches)))
        result[instrument] = {"symbol": names[0] if names else None,
                              "alternatives": names, "available": bool(names)}
    return result


class ConnectorFailure(Exception):
    def __init__(self, code, retcode=None, retryable=False):
        super().__init__(code)
        self.code, self.retcode, self.retryable = code, retcode, retryable


class BrokerClock:
    """Calibrate only from observed advancing quotes, never from an old snapshot.

    Official MT5 APIs have no server-clock function. Some brokers report server
    wall time instead of UTC. Require two advancing observations and a plausible
    quarter-hour offset; retain the raw timestamp and calibration provenance.
    Native TimeTradeServer/TimeGMT samples take precedence when available.
    """
    def __init__(self):
        self.offset: int | None = None
        self.method = "PENDING"
        self.samples = {}

    def observe(self, symbol, broker_ms, now_ms):
        candidate = round((broker_ms - now_ms) / 900000) * 900
        age = now_ms - (broker_ms - candidate * 1000)
        previous = self.samples.get(symbol)
        self.samples[symbol] = (broker_ms, candidate, now_ms)
        if (abs(candidate) <= 14 * 3600 and -1000 <= age <= 5000 and previous
                and previous[0] < broker_ms and previous[1] == candidate
                and now_ms - previous[2] >= 100):
            self.offset, self.method = candidate, "ADVANCING_BROKER_TICKS"

    def native(self, offset):
        if offset is not None:
            self.offset, self.method = offset, "MQL5_SERVER_GMT_CLOCK"

    def fields(self, broker_ms):
        if self.offset is None:
            return None
        return {"time_msc": broker_ms - self.offset * 1000,
                "broker_time_msc": broker_ms, "broker_utc_offset_seconds": self.offset}


class MT5Connector:
    def __init__(self, vendor=None):
        if vendor is None:
            import MetaTrader5
            vendor = MetaTrader5
        self.mt5 = vendor
        self.clock = BrokerClock()
        self.cursors = {}
        self.snapshot_seen = {}
        self.received_ticks = 0
        self.history_reads = 0
        self.last_tick_utc = None
        self.book_subscriptions: dict[str, bool] = {}
        self.book_attempted = {}
        self.book_sequence = 0
        self.last_book_poll = 0.
        self.history_thread = None
        self.history_stop = threading.Event()
        self.market_emit = None
        self.market_batch_emit = None

    def last_error(self):
        try:
            return int(self.mt5.last_error()[0])
        except (AttributeError, TypeError, ValueError, IndexError):
            return None

    def attach(self, terminal_path, expected_login=None, expected_server=None):
        if not self.mt5.initialize(path=str(terminal_path), timeout=15000):
            raise ConnectorFailure("MT5_ATTACH_FAILED", self.last_error(), True)
        return self.account(expected_login, expected_server)

    def account(self, expected_login=None, expected_server=None):
        info, terminal = self.mt5.account_info(), self.mt5.terminal_info()
        if info is None or terminal is None or not terminal.connected:
            raise ConnectorFailure("BROKER_DISCONNECTED", self.last_error(), True)
        if expected_login is not None and (info.login != expected_login or info.server != expected_server):
            raise ConnectorFailure("ACCOUNT_IDENTITY_MISMATCH")
        if not info.login or not info.server:
            raise ConnectorFailure("NO_LOGGED_IN_ACCOUNT")
        return {
            "login": int(info.login), "server": info.server,
            "broker": getattr(info, "company", None) or getattr(terminal, "company", "MT5 Broker"),
            "currency": getattr(info, "currency", ""),
            "mode": "DEMO" if info.trade_mode == self.mt5.ACCOUNT_TRADE_MODE_DEMO else "LIVE",
            "terminal_path": str(terminal_path(terminal)), "data_path": terminal.data_path,
            "connected": True, "detected_at_utc": utc_iso(int(time.time()*1000)),
        }

    def catalog(self):
        rows = self.mt5.symbols_get()
        if not rows:
            raise ConnectorFailure("SYMBOL_DISCOVERY_FAILED", self.last_error(), True)
        return [dict(s._asdict()) for s in rows]

    def ticks(self, symbols, account_id, session_id, native_offset=None):
        now_ms = int(time.time()*1000)
        self.clock.native(native_offset)
        snapshots = []
        for symbol in symbols:
            tick = self.mt5.symbol_info_tick(symbol)
            if tick and tick.time_msc > 0 and tick.bid > 0 and tick.ask >= tick.bid:
                if native_offset is None:
                    self.clock.observe(symbol, tick.time_msc, now_ms)
                snapshots.append((symbol, tick))
        if self.clock.offset is None:
            return []
        result = []
        for symbol, snapshot in snapshots:
            market_batch = []
            # Inclusive cursor plus an ordinal preserves multiple ticks with the
            # same millisecond. Request at most 512 rows per symbol and turn.
            cursor, ordinal = self.cursors.get(symbol, (max(1, snapshot.time_msc-1000), 0))
            from_utc = datetime.fromtimestamp(cursor/1000, timezone.utc)
            rows = self.mt5.copy_ticks_from(symbol, from_utc, min(4096, ordinal+512), self.mt5.COPY_TICKS_ALL)
            candidates = []
            skipped = 0
            if rows is not None:
                for row in rows:
                    raw = {key: row[key].item() for key in rows.dtype.names}
                    stamp = int(raw["time_msc"])
                    if stamp < cursor:
                        continue
                    if stamp == cursor and skipped < ordinal:
                        skipped += 1
                        continue
                    candidates.append((raw, "MT5_PYTHON_COPY_TICKS"))
            # History catch-up must not suppress a genuinely fresh current quote.
            # Keep the inclusive history cursor and every raw historical event;
            # only the separate live-quote result gets this snapshot fallback.
            fresh_candidates = any(
                fields is not None and -1000 <= now_ms-fields['time_msc'] <= 5000
                for raw, _ in candidates
                for fields in (self.clock.fields(int(raw['time_msc'])),))
            if not fresh_candidates:
                key = (snapshot.time_msc, snapshot.bid, snapshot.ask, snapshot.last, snapshot.volume)
                if self.snapshot_seen.get(symbol) != key:
                    candidates.append((snapshot._asdict(), "MT5_POLL_SNAPSHOT"))
                    self.snapshot_seen[symbol] = key
            for raw, source in candidates:
                stamp = int(raw["time_msc"])
                if source == "MT5_PYTHON_COPY_TICKS":
                    if stamp == cursor:
                        ordinal += 1
                    else:
                        cursor, ordinal = stamp, 1
                fields = self.clock.fields(stamp)
                if fields is not None and (self.market_emit or self.market_batch_emit):
                    observation = {**raw, **fields, 'symbol': symbol,
                        'tick_ordinal': ordinal if source == 'MT5_PYTHON_COPY_TICKS' else None,
                        'source': source, 'timestamp_basis': self.clock.method}
                    if self.market_batch_emit:
                        market_batch.append(observation)
                    elif self.market_emit:
                        self.market_emit('market_tick', observation)
                if fields is None or not -1000 <= now_ms-fields["time_msc"] <= 5000:
                    continue
                bid, ask = Decimal(str(raw["bid"])), Decimal(str(raw["ask"]))
                if bid <= 0 or ask < bid:
                    continue
                result.append({"account_id": account_id, "session_id": session_id,
                               "symbol": symbol, "bid": str(bid), "ask": str(ask),
                               "last": str(raw.get("last", 0)) if raw.get("last") else None,
                               "volume": str(raw.get("volume", 0)),
                               "volume_real": str(raw["volume_real"]) if raw.get("volume_real") else None,
                               "flags": int(raw["flags"]) if raw.get("flags") is not None else None,
                               "tick_ordinal": ordinal if source == "MT5_PYTHON_COPY_TICKS" else None,
                               "sequence": 1, "source": source, **fields})
                self.last_tick_utc = utc_iso(fields["time_msc"])
                self.received_ticks += 1
            if ordinal >= 4096:
                cursor, ordinal = cursor+1, 0
            self.cursors[symbol] = cursor, ordinal
            if self.market_batch_emit:
                for start in range(0, len(market_batch), 256):
                    self.market_batch_emit('market_tick_batch', {'ticks': market_batch[start:start+256]})
        return result

    def historical_ticks(self, symbol, start_ms, end_ms, count=10000):
        """Bounded read on this existing connection. Never publishes execution ticks."""
        if self.clock.offset is None:
            raise ConnectorFailure('UTC_CLOCK_CALIBRATION_REQUIRED')
        if not 0 < start_ms < end_ms or end_ms-start_ms > 3600000 or not 1 <= count <= 20000:
            raise ConnectorFailure('INVALID_TICK_HISTORY_REQUEST')
        result: list[dict] = []
        cursor = start_ms
        offset = self.clock.offset
        while cursor <= end_ms and len(result) < count and not self.history_stop.is_set():
            boundary = min(cursor+999, end_ms)
            rows = self.mt5.copy_ticks_range(symbol,
                datetime.fromtimestamp((cursor+offset*1000)/1000, timezone.utc),
                datetime.fromtimestamp((boundary+offset*1000)/1000, timezone.utc), self.mt5.COPY_TICKS_ALL)
            if rows is None:
                raise ConnectorFailure('TICK_HISTORY_FAILED', self.last_error())
            last_stamp, ordinal = None, 0
            for row in rows:
                raw = {key: row[key].item() for key in rows.dtype.names}
                stamp = int(raw['time_msc'])
                ordinal = ordinal+1 if stamp == last_stamp else 1
                last_stamp = stamp
                normalized = stamp-offset*1000
                if cursor <= normalized <= boundary:
                    result.append({**raw, 'symbol': symbol, 'time_msc': normalized, 'broker_time_msc': stamp,
                        'broker_utc_offset_seconds': offset, 'tick_ordinal': ordinal,
                        'timestamp_basis': 'EXISTING_CONNECTION_CLOCK_OFFSET', 'source': 'MT5_COPY_TICKS_RANGE'})
                    if len(result) == count:
                        break
            cursor = boundary+1
        return {'ticks': result, 'state': 'CANCELLED' if self.history_stop.is_set() else 'COMPLETED',
                'record_limit_reached': len(result) == count, 'records': len(result),
                'coverage': 'BROKER_RETURNED_RECORDS_ONLY', 'clock_offset_seconds': offset}

    def start_tick_history(self, command, emit):
        if self.history_thread and self.history_thread.is_alive():
            emit('historical_ticks', {**command, 'ticks': [], 'state': 'BUSY'})
            return
        self.history_stop.clear()
        def collect():
            try:
                result = self.historical_ticks(command['symbol'], command['start_ms'], command['end_ms'], command['count'])
                emit('historical_ticks', {**command, **result})
            except Exception as exc:
                emit('historical_ticks', {**command, 'ticks': [], 'state': 'FAILED',
                    'error': exc.code if isinstance(exc, ConnectorFailure) else type(exc).__name__})
        self.history_thread = threading.Thread(target=collect, name='mt5-tick-history', daemon=True)
        self.history_thread.start()

    def stop_history(self):
        self.history_stop.set()
        if self.history_thread:
            self.history_thread.join(timeout=10)

    def candles(self, symbol, timeframe, count=300):
        if timeframe not in TIMEFRAMES or not 1 <= count <= 20000:
            raise ConnectorFailure("INVALID_HISTORY_REQUEST")
        if self.clock.offset is None:
            return None  # UTC must be established before publishing any candles.
        rows = self.mt5.copy_rates_from_pos(symbol, getattr(self.mt5, "TIMEFRAME_"+timeframe), 0, count)
        self.history_reads += 1
        if rows is None or not len(rows):
            return None
        now = int(time.time())
        bars = []
        for row in rows:
            raw = {key: row[key].item() for key in rows.dtype.names}
            broker_time = int(raw["time"])
            stamp = broker_time-self.clock.offset
            bars.append({**{k: str(raw[k]) for k in ("open", "high", "low", "close")},
                         "time": stamp, "broker_time": broker_time,
                         "tick_volume": int(raw.get("tick_volume", 0)),
                         "real_volume": int(raw["real_volume"]) if raw.get("real_volume") else None,
                         "spread": int(raw.get("spread", 0)),
                         "closed": stamp+TIMEFRAMES[timeframe] <= now})
        return {"symbol": symbol, "timeframe": timeframe, "bars": bars,
                "source": "MT5_BROKER_OHLC", "provenance": "ACTUAL", "time_basis": "UTC",
                "broker_utc_offset_seconds": self.clock.offset,
                "includes_forming_candle": True, "updated_at_utc": utc_iso(int(time.time()*1000))}

    def health(self):
        return {"provider": "MetaTrader5", "status": "STREAMING" if self.last_tick_utc else "WAITING_FOR_TICKS",
                "last_tick_utc": self.last_tick_utc, "received_ticks": self.received_ticks,
                "history_reads": self.history_reads, "clock_method": self.clock.method,
                "broker_utc_offset_seconds": self.clock.offset, "execution_enabled": False}

    def books(self, symbols):
        now = time.monotonic()
        if now - self.last_book_poll < .25:
            return []
        self.last_book_poll = now
        for symbol in set(self.book_subscriptions) - set(symbols):
            if self.book_subscriptions.pop(symbol):
                self.mt5.market_book_release(symbol)
        result = []
        for symbol in symbols:
            if symbol not in self.book_subscriptions or (not self.book_subscriptions[symbol] and now-self.book_attempted.get(symbol, 0) >= 30):
                self.book_subscriptions[symbol] = bool(getattr(self.mt5, 'market_book_add', lambda s: False)(symbol))
                self.book_attempted[symbol] = now
            rows = self.mt5.market_book_get(symbol) if self.book_subscriptions[symbol] else None
            levels = []
            raw_levels = []
            for row in list(rows or [])[:64]:
                side = 'BID' if row.type == 2 else 'ASK' if row.type == 1 else None
                volume = float(getattr(row, 'volume_dbl', 0) or row.volume)
                if side and math.isfinite(row.price) and math.isfinite(volume) and row.price > 0 and volume >= 0:
                    levels.append({'side': side, 'price': row.price, 'volume': volume})
                    raw_levels.append({'side': side, 'price': row.price, 'volume': volume,
                                       'book_type': int(row.type), 'raw_volume': row.volume,
                                       'volume_real': getattr(row, 'volume_dbl', None)})
            self.book_sequence += 1
            result.append({'symbol': symbol, 'sequence': self.book_sequence, 'time_msc': int(time.time() * 1000),
                           'status': 'AVAILABLE' if levels else 'EMPTY' if rows is not None else 'UNAVAILABLE', 'levels': levels,
                           'source': 'MT5_PYTHON_MARKET_BOOK', 'timestamp_method': 'LOCAL_RECEIPT_POLL',
                           'reason': None if levels else 'Broker DOM subscription unavailable or empty',
                           'subscription_active': self.book_subscriptions[symbol],
                           'raw_levels': raw_levels,
                           'subscription_error': None if self.book_subscriptions[symbol] else self.last_error(),
                           'level_count': len(levels),
                           'both_sides': {level['side'] for level in levels if level['volume'] > 0} == {'BID', 'ASK'},
                           'truncated': bool(rows and len(rows) > 64)})
        return result

    def release_books(self):
        for symbol, subscribed in self.book_subscriptions.items():
            if subscribed:
                self.mt5.market_book_release(symbol)
        self.book_subscriptions.clear()
        self.book_attempted.clear()

    def close(self):
        self.stop_history()
        self.release_books()
        self.mt5.shutdown()


def terminal_path(terminal):
    return Path(terminal.path) / "terminal64.exe"


def detect_terminal(terminal, destination):
    """Spawn target; connection never supplies credentials or changes the login."""
    connector = None
    try:
        connector = MT5Connector()
        destination.put({"ok": True, "account": connector.attach(terminal)})
    except ConnectorFailure as exc:
        destination.put({"ok": False, "code": exc.code, "retcode": exc.retcode})
    except Exception as exc:
        destination.put({"ok": False, "code": "MT5_DETECTION_FAILED", "error_type": type(exc).__name__})
    finally:
        if connector:
            connector.close()


def probe_terminal(terminal, timeout=20):
    context = mp.get_context("spawn")
    destination = context.Queue(maxsize=1)
    process = context.Process(target=detect_terminal, args=(str(terminal), destination), daemon=True)
    process.start()
    try:
        try:
            return destination.get(timeout=timeout)
        except queue.Empty:
            return {"ok": False, "code": "MT5_DETECTION_TIMEOUT"}
    finally:
        process.join(timeout=2)
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
        destination.close()
