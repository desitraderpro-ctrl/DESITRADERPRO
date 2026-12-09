"""Isolated read-only attachment to an existing logged-in MT5 terminal.

No login, terminal launch, position interface, execution journal or order methods.
"""
import multiprocessing as mp
import os
import queue
import threading
import time
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Any
from uuid import uuid4

import psutil

from ..event_transport import EventSender, event_channel
from ..models import Tick
from ..mt5_connector import ConnectorFailure, MT5Connector

WORKER_MARKET_INTERFACE = "VERIFIED_MT5_ACCOUNT_WORKER"
WORKER_QUOTE_MAX_AGE_MS = 15_000


@dataclass
class NativeFrameCursor:
    file: tuple[Path, int, int] | None = None
    offset: int = 0


def native_market_source_ready(health):
    """Choose the authenticated collector independently of quote validation.

    Missing or stale quotes still force WAIT in the controller. They must not
    repeatedly replace a healthy collector with another MT5 API attachment.
    """
    return health.get('status') == 'CONNECTED' and not health.get('overflowed') and not health.get('last_error')


def capture_native_frames(connection, previous, now_ms=None, *, cursor=None):
    """Read recent actual collector frames, independently of historical replay.

    Authentication, account/session identity, broker clock and quote age are
    mandatory. This is collected frame sampling, not a complete tick-history feed.
    """
    now = int(time.time()*1000) if now_ms is None else now_ms
    root = Path(connection['data_path'])
    preset = root/'MQL5/Presets/DESITRADERPROEA/collector.set'
    values = dict(line.split('=',1) for line in preset.read_text(encoding='utf-16').splitlines() if '=' in line)
    aid, sid, token = values['AccountId'], values['SessionId'], values['BridgeToken']
    if (aid != connection['account_id'] or sid != connection.get('native_session_id')
            or int(values['ExpectedLogin']) != connection['login'] or values['ExpectedServer'] != connection['server']):
        raise ValueError('NATIVE_CAPTURE_IDENTITY_MISMATCH')
    directory = root/'MQL5/Files/DESITRADERPROEA'/sid
    ack = (directory/'acknowledgement.txt').read_text(encoding='utf-8').strip().split('|')
    if ack != ['ACK',token,aid,sid,'1']:
        raise ValueError('NATIVE_CAPTURE_ACK_UNVERIFIED')
    paths = sorted(directory.glob('events-*.bin'))
    if not paths:
        return [], previous
    path = paths[-1]
    with path.open('rb') as stream:
        stat = os.fstat(stream.fileno())
        file = (path, stat.st_dev, stat.st_ino)
        size = stat.st_size
        recent = max(0, size - 262144)
        resume = cursor is not None and cursor.file == file and recent <= cursor.offset <= size
        start = cursor.offset if resume else recent
        stream.seek(start)
        if start and not resume:
            stream.readline(262144)
        start = stream.tell()
        raw = stream.read(max(0, size - start))
    # A writer's incomplete final frame is never interpreted as a quote.
    last_line = raw.rfind(b'\n')
    if last_line < 0:
        return [], previous
    lines = raw.split(b'\n')[:-1]
    frames = [line.decode('utf-8').split('|') for line in lines]
    identity = [token,aid,sid]
    clock_offset = None
    verified_clock_time = None
    cached_offset = previous.get(('__clock','offset'))
    cached_at = previous.get(('__clock','at'),0)
    for fields in reversed(frames):
        if len(fields) != 6 or fields[0] != 'CLOCK' or fields[1:4] != identity:
            continue
        try:
            broker_s, utc_s = map(int, fields[4:6])
        except ValueError:
            continue
        proposed = round((broker_s-utc_s)/900)*900
        if (utc_s*1000 >= cached_at and abs(now-utc_s*1000)<=5000
                and abs(broker_s-utc_s-proposed)<=5 and abs(proposed)<=50400):
            clock_offset = proposed
            verified_clock_time = utc_s * 1000
            break
    if clock_offset is None and cached_offset is not None and 0<=now-cached_at<=60000:
        clock_offset = cached_offset
    known_offset = connection.get('broker_utc_offset_seconds')
    if clock_offset is None and connection.get('broker_clock_verified') and isinstance(known_offset,int) and known_offset%900==0 and abs(known_offset)<=50400:
        clock_offset = known_offset
    allowed = set(values['SymbolsCsv'].split(','))
    ticks, newest = [], dict(previous)
    if verified_clock_time is not None:
        newest[('__clock','offset')] = clock_offset
        newest[('__clock','at')] = verified_clock_time
    for fields in frames:
        if len(fields)!=16 or fields[0] not in ('TICK2','COPYTICK3') or fields[1:4]!=identity or fields[4] not in allowed:
            continue
        sequence, broker_ms = int(fields[5]), int(fields[6])
        offset = clock_offset
        if offset is None:
            continue  # Never infer an offset from a possibly historical tick.
        stamp = broker_ms-offset*1000
        if (not -1000 <= now-stamp <= 5000 or sequence<=newest.get(fields[4],0)
                or stamp<newest.get((fields[4],'stamp'),0)):
            continue
        tick = Tick.model_validate({'account_id':aid, 'session_id':sid, 'symbol':fields[4], 'sequence':sequence,
            'time_msc':stamp, 'broker_time_msc':broker_ms, 'broker_utc_offset_seconds':offset,
            'bid':fields[7], 'ask':fields[8], 'last':fields[9] if float(fields[9])>0 else None,
            'volume_real':fields[10] if float(fields[10])>0 else None, 'flags':int(fields[11]),
            'volume':fields[12], 'tick_ordinal':int(fields[15]) or None,
            'source':'MT5_MQL5_ON_TICK' if fields[0]=='TICK2' else 'MT5_MQL5_COPY_TICKS'})
        if tick.ask<tick.bid:
            raise ValueError('NATIVE_CAPTURE_CROSSED_QUOTE')
        ticks.append(tick.model_dump(mode='json'))
        newest[tick.symbol] = max(newest.get(tick.symbol,0),sequence)
        newest[(tick.symbol,'stamp')] = stamp
    if cursor is not None and clock_offset is not None:
        cursor.file = file
        cursor.offset = start + last_line + 1
    return ticks, newest


def read_native_market(connection, stopping, submit):
    previous: dict[Any, int] = {}
    cursor = NativeFrameCursor()
    last_health = last_price = 0.
    def emit(kind, payload):
        submit({'kind':kind,'account_id':connection['account_id'],
            'session_id':connection['native_session_id'],'payload':payload,
            'arrival_monotonic_ns':time.monotonic_ns(),
            'department_c_read_only':True,'department_c_native_direct':True})
    while not stopping.is_set():
        try:
            ticks, previous = capture_native_frames(connection, previous, cursor=cursor)
            for tick in ticks:
                emit('tick',tick)
            moment = time.monotonic()
            if ticks:
                last_price = moment
            if moment-last_health>=2:
                emit('state',{'status':'CONNECTED_READ_ONLY' if last_price and moment-last_price<=5 else 'READ_ONLY_QUOTES_STALE',
                    'execution_eligible':False})
                last_health = moment
        except (OSError,ValueError,KeyError) as error:
            if time.monotonic()-last_health>=2:
                emit('state',{'status':'READ_ONLY_NATIVE_CAPTURE_UNAVAILABLE','error':type(error).__name__,
                    'execution_eligible':False})
                last_health = time.monotonic()
        stopping.wait(.05)


def current_quote(connector, symbol, account_id, session_id, previous, *, account_verified_at_ms=None, repeat=False):
    """Read the current broker quote; do not let history catch-up delay scalping."""
    raw = connector.mt5.symbol_info_tick(symbol)
    stamp = getattr(raw, 'time_msc', None)
    bid, ask = getattr(raw, 'bid', None), getattr(raw, 'ask', None)
    if (not isinstance(stamp, int) or stamp <= 0
            or not isinstance(bid, (float, int)) or not isinstance(ask, (float, int))
            or not isfinite(bid) or not isfinite(ask) or not 0 < bid < ask):
        return [], previous
    now = int(time.time()*1000)
    connector.clock.observe(symbol, stamp, now)
    fields = connector.clock.fields(stamp)
    key = (stamp, bid, ask, getattr(raw, "last", 0), getattr(raw, "volume", 0))
    max_age = WORKER_QUOTE_MAX_AGE_MS if account_verified_at_ms is not None else 5000
    if fields is None or not -1000 <= now-fields["time_msc"] <= max_age or (key == previous and not repeat):
        return [], previous
    quote = {"account_id": account_id, "session_id": session_id, "symbol": symbol,
        "bid": str(bid), "ask": str(ask), "last": getattr(raw, "last", None) or None,
        "volume": getattr(raw, "volume", None), "volume_real": getattr(raw, "volume_real", None),
        "flags": getattr(raw, "flags", None), "tick_ordinal": None,
        "source": "MT5_POLL_SNAPSHOT", **fields}
    if account_verified_at_ms is not None:
        quote.update(quote_sample_at_ms=now, account_verified_at_ms=account_verified_at_ms)
    return [quote], key


def terminal_running(path):
    expected = str(Path(path).absolute()).casefold()
    for process in psutil.process_iter(["exe"]):
        try:
            if process.info["exe"] and str(Path(process.info["exe"]).absolute()).casefold() == expected:
                return True
        except (psutil.Error, OSError):
            continue
    return False


def read_market(connection, stopping, output, dropped, connector_factory=MT5Connector, running=terminal_running):
    """Child process entry point; only already-running, expected accounts qualify."""
    connector = None
    account_id = connection["account_id"]
    session_id = str(uuid4())
    sequence = 0
    def emit(kind, payload):
        nonlocal sequence
        if kind == "tick":
            sequence += 1
            payload = {**payload, "session_id": session_id, "sequence": sequence}
        try:
            output.put_nowait({"kind": kind, "account_id": account_id, "session_id": session_id,
                "payload": payload, "department_c_read_only": True})
        except queue.Full:
            with dropped.get_lock():
                dropped.value += 1
    try:
        while not stopping.is_set():
            try:
                if not running(connection["terminal_path"]):
                    emit("state", {"status": "EXISTING_TERMINAL_NOT_RUNNING"})
                    stopping.wait(1)
                    continue
                connector = connector_factory()
                expected_data = Path(connection.get("data_path") or Path(connection["terminal_path"]).parent).absolute()
                portable = expected_data == Path(connection["terminal_path"]).absolute().parent
                if not connector.mt5.initialize(path=connection["terminal_path"], timeout=3000, portable=portable):
                    raise ConnectorFailure("EXISTING_MT5_READ_ONLY_ATTACH_FAILED", connector.last_error(), True)
                account = connector.account(connection["login"], connection["server"])
                if Path(account["data_path"]).absolute() != expected_data:
                    raise ConnectorFailure("EXISTING_MT5_DATA_DIRECTORY_MISMATCH")
                if account["mode"] != connection["mode"]:
                    raise ConnectorFailure("ACCOUNT_MODE_MISMATCH")
                if not connector.mt5.symbol_select(connection["symbol"], True):
                    raise ConnectorFailure("READ_ONLY_XAUUSD_SUBSCRIPTION_UNAVAILABLE")
                session_id, sequence = str(uuid4()), 0
                emit("state", {"status": "CONNECTED_READ_ONLY", "broker": account["broker"],
                    "broker_symbol": connection["symbol"], "execution_eligible": False})
                last_health = last_bars = 0.
                last_tick_at = time.monotonic()
                quote_key = None
                initial_bars = False
                while not stopping.is_set():
                    moment = time.monotonic()
                    if moment-last_health >= 2:
                        if not running(connection["terminal_path"]):
                            emit("state", {"status": "EXISTING_TERMINAL_NOT_RUNNING"})
                            break
                        connector.account(connection["login"], connection["server"])
                        emit("state", {"status": "CONNECTED_READ_ONLY", "execution_eligible": False})
                        last_health = moment
                    ticks, quote_key = current_quote(connector, connection["symbol"], account_id, session_id, quote_key)
                    for tick in ticks:
                        emit("tick", tick)
                    if ticks:
                        last_tick_at = time.monotonic()
                    elif time.monotonic()-last_tick_at > 10:
                        raise ConnectorFailure("READ_ONLY_QUOTES_STALE_REATTACH")
                    if connector.clock.offset is not None and moment-last_bars >= 5:
                        for timeframe in ("M1", "M5", "M15"):
                            count = (1000 if timeframe == "M1" else 300) if not initial_bars else 50
                            history = connector.candles(connection["symbol"], timeframe, count)
                            if history:
                                emit("bars", history)
                        initial_bars, last_bars = True, moment
                    stopping.wait(.1)
            except (ConnectorFailure, ImportError, OSError, RuntimeError, ValueError) as error:
                emit("state", {"status": "READ_ONLY_FEED_UNAVAILABLE", "error": getattr(error, "code", type(error).__name__)})
                stopping.wait(1)
            finally:
                if connector is not None:
                    connector.mt5.shutdown()  # Release this process's API attachment only.
                    connector = None
    finally:
        emit("state", {"status": "STOPPED", "execution_eligible": False})
        if isinstance(output, EventSender):
            output.finish()


class ExistingMT5Reader:
    def __init__(self, submit):
        self.submit = submit
        self.context = mp.get_context("spawn")
        self.process: Any = None
        self.pump: Any = None
        self.stop: Any = None
        self.output: Any = None
        self.dropped: Any = None
        self.closed = threading.Event()
        self.binding: Any = None
        self.lifecycle = threading.RLock()
        self.finalized = False
        self.native_thread = None

    def select(self, binding):
        with self.lifecycle:
            if not self.finalized:
                self._select(binding)

    def _select(self, binding):
        if binding == self.binding and ((self.process is not None and self.process.is_alive()) or
                (self.native_thread is not None and self.native_thread.is_alive())):
            return
        self.close()
        self.closed.clear()
        self.binding = dict(binding) if binding else None
        if not binding:
            return
        if binding.get('market_interface') == 'NATIVE_MQL5_READ_ONLY':
            self.stop = threading.Event()
            self.native_thread = threading.Thread(target=read_native_market,
                args=(self.binding,self.stop,self.submit),name='department-c-native-capture',daemon=True)
            self.native_thread.start()
            return
        self.stop = self.context.Event()
        sender, self.output = event_channel(self.context, capacity=8192)
        self.dropped = self.context.Value("Q", 0)
        self.process = self.context.Process(target=read_market,
            args=(self.binding, self.stop, sender, self.dropped), daemon=True,
            name="department-c-read-only-mt5")
        self.process.start()
        sender.close_parent_endpoint()
        self.pump = threading.Thread(target=self._pump, name="department-c-reader-events", daemon=True)
        self.pump.start()

    def _pump(self):
        observed_drops = 0
        while not self.closed.is_set():
            dropped = self.dropped.value
            if dropped != observed_drops:
                self.submit({"kind": "feed_overflow", "account_id": self.binding["account_id"],
                    "payload": {"dropped": dropped-observed_drops}, "department_c_read_only": True})
                observed_drops = dropped
            try:
                self.submit(self.output.get_nowait())
            except queue.Empty:
                if self.process is not None and not self.process.is_alive():
                    self.submit({"kind": "state", "account_id": self.binding["account_id"],
                        "payload": {"status": "READ_ONLY_PROCESS_STOPPED"}, "department_c_read_only": True})
                    break
                self.closed.wait(.005)
            except (OSError, EOFError, ValueError):
                self.submit({"kind": "state", "account_id": self.binding["account_id"],
                    "payload": {"status": "READ_ONLY_EVENT_TRANSPORT_FAILED"}, "department_c_read_only": True})
                self.stop.set()
                break

    def close(self):
        with self.lifecycle:
            self._close()

    def shutdown(self):
        with self.lifecycle:
            self.finalized = True
            self._close()

    def _close(self):
        self.closed.set()
        if self.stop is not None:
            self.stop.set()
        if self.pump is not None:
            self.pump.join(timeout=2)
        if self.native_thread is not None:
            self.native_thread.join(timeout=2)
            self.native_thread = None
        if self.process is not None:
            self.process.join(timeout=2)
            if self.process.is_alive():
                self.process.terminate()  # Only our isolated reader, never a terminal.
                self.process.join(timeout=2)
        if self.output is not None:
            self.output.close()
        self.process = self.pump = self.stop = self.output = self.dropped = None


class NativeCaptureManager:
    """One read-only native reader per broker, shared by displays and C.

    Bindings must come from current in-memory supervisor state. Each reader has
    its own capture thread, so one broker's file access cannot block the other.
    """
    def __init__(self, bindings, submit, quote_observer, reader_factory=ExistingMT5Reader):
        self.bindings = bindings
        self.submit = submit
        self.quote_observer = quote_observer
        self.reader_factory = reader_factory
        self.readers: dict[str, Any] = {}
        self.stopping = threading.Event()
        self.thread = None
        self.error = ''

    def _event(self, event):
        if self.stopping.is_set():
            return
        self.submit(event)
        if event['kind'] == 'tick':
            self.quote_observer(event)

    def refresh(self):
        bindings = {aid: binding for aid, binding in self.bindings().items()
                    if binding and binding.get('market_interface') == 'NATIVE_MQL5_READ_ONLY'
                    and binding.get('account_id') == aid and binding.get('native_session_id')}
        for aid in list(self.readers):
            if aid not in bindings:
                self.readers.pop(aid).shutdown()
        for aid, binding in bindings.items():
            if self.stopping.is_set():
                break
            if aid not in self.readers:
                self.readers[aid] = self.reader_factory(self._event)
            self.readers[aid].select(binding)

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        if self.stopping.is_set():
            return
        self.thread = threading.Thread(target=self._run, name='broker-native-capture-manager', daemon=True)
        self.thread.start()

    def _run(self):
        try:
            while not self.stopping.is_set():
                try:
                    self.refresh()
                    self.error = ''
                except (OSError, ValueError, KeyError, RuntimeError) as error:
                    self.error = type(error).__name__+': native capture binding refresh failed'
                self.stopping.wait(.5)
        finally:
            for reader in self.readers.values():
                reader.shutdown()
            self.readers.clear()

    def close(self):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join()
        else:
            for reader in self.readers.values():
                reader.shutdown()
            self.readers.clear()
