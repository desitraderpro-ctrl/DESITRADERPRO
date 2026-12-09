"""Authenticated, account-bound native market-data transport.

This transport never sends orders. Data connection and heartbeat freshness are
reported independently of broker identity and execution release gates.
"""

import csv
import hmac
import os
import shutil
import socket
import subprocess
import threading
import time
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Full, Queue
from typing import Any, Literal

from .market import TickPipeline
from .models import Tick

MAX_FRAME_BYTES = 16384
MAX_SYMBOLS = 30


def _atom(value, maximum=256):
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ValueError("INVALID_PROTOCOL_FIELD")
    if any(c in value for c in "|\r\n\x00"):
        raise ValueError("INVALID_PROTOCOL_FIELD")
    return value


def _symbols(values):
    values = list(dict.fromkeys(values))
    if len(values) > MAX_SYMBOLS:
        raise ValueError("TOO_MANY_SYMBOLS")
    for value in values:
        _atom(value, 40)
        if any(c in value for c in ",/\\="):
            raise ValueError("INVALID_SYMBOL")
    return values


def _nonnegative_integer(value):
    if not value.isascii() or not value.isdigit() or len(value) > 20:
        raise ValueError("INVALID_INTEGER")
    return int(value)


def _finite_decimal(value):
    try:
        number = Decimal(value)
    except (InvalidOperation, ValueError):
        raise ValueError("INVALID_NUMBER") from None
    if not number.is_finite():
        raise ValueError("INVALID_NUMBER")
    return number


class NativeProtocol:
    def __init__(self, account_id, session_id, login, server, token, symbols, capacity=256):
        if not isinstance(token, str) or not 32 <= len(token) <= 256 or not token.isascii():
            raise ValueError("Per-account token must have 32-256 ASCII characters")
        self.identity = (_atom(account_id), _atom(session_id), str(int(login)), _atom(server))
        if int(login) <= 0:
            raise ValueError("INVALID_LOGIN")
        self.token = _atom(token)
        self.symbols = set(_symbols(symbols))
        self.authenticated = False
        self.pipeline = TickPipeline(capacity)
        self.events: Queue[dict] = Queue(maxsize=capacity)
        self.overflowed = False
        self.last_seen = None
        self.last_heartbeat = None
        self.last_error = None
        self.dropped = 0
        self.broker_utc_offset_seconds: int | None = None
        self.last_clock: float | None = None
        self.capabilities = {}
        self.symbol_health = {}
        self.sequence_counters: Counter[str] = Counter()
        self.last_tick_sequence = 0
        self.last_book_sequence = 0

    def _event(self, kind, payload):
        event = {
            "kind": kind,
            "account_id": self.identity[0],
            "session_id": self.identity[1],
            "payload": payload,
        }
        try:
            self.events.put_nowait(event)
        except Full:
            self.overflowed = True
            self.last_error = "BRIDGE_BACKPRESSURE"
            raise ValueError("BRIDGE_BACKPRESSURE") from None
        return event

    def disconnected(self, reason="CLIENT_DISCONNECTED"):
        was_connected = self.authenticated
        self.authenticated = False
        self.last_error = reason
        if was_connected:
            try:
                self._event("disconnected", {"connected": False, "reason": reason})
            except ValueError:
                pass  # Overflow remains explicit in health even when its queue is full.

    def health(self):
        age = None if self.last_heartbeat is None else time.monotonic() - self.last_heartbeat
        status = "NOT_CONNECTED"
        if self.authenticated:
            status = "CONNECTED" if age is not None and age <= 5 else "STALE"
        now_ms = int(time.time() * 1000)
        symbols = {}
        for symbol in self.symbols:
            evidence = dict(self.symbol_health.get(symbol, {}))
            stamp = evidence.get("last_tick_time_msc")
            evidence["tick_age_ms"] = None if stamp is None else now_ms - stamp
            evidence["tick_stream_active"] = bool(status == "CONNECTED" and stamp is not None
                and -1000 <= now_ms - stamp <= 5000)
            book_stamp = evidence.get("last_book_time_msc")
            evidence["dom_data_received"] = bool(status == "CONNECTED" and book_stamp is not None
                and -1000 <= now_ms-book_stamp <= 5000 and evidence.get("both_book_sides"))
            symbols[symbol] = evidence
        states = ["PROCESS_STARTED"]
        for field, label in (("terminal_connected", "TERMINAL_CONNECTED"),
                             ("ea_initialized", "EA_INITIALIZED")):
            if status == "CONNECTED" and self.capabilities.get(field):
                states.append(label)
        if any(s.get("subscribed") for s in symbols.values()):
            states.append("SYMBOL_SUBSCRIBED")
        if any(s.get("tick_stream_active") for s in symbols.values()):
            states.append("TICK_STREAM_ACTIVE")
        if status == "CONNECTED" and any(s.get("dom_subscribed") for s in symbols.values()):
            states.append("DOM_SUBSCRIPTION_ACTIVE")
        if any(s.get("dom_data_received") for s in symbols.values()):
            states.append("DOM_DATA_RECEIVED")
        if all(s in states for s in ("TERMINAL_CONNECTED", "EA_INITIALIZED", "SYMBOL_SUBSCRIBED", "TICK_STREAM_ACTIVE")) and not self.overflowed:
            states.append("BRIDGE_HEALTHY")
        if self.last_error or self.overflowed:
            states.append("BRIDGE_ERROR")
        return {
            "status": status,
            "heartbeat_age_seconds": round(age, 2) if age is not None else None,
            "last_error": self.last_error,
            "received_ticks": self.pipeline.counters["accepted"],
            "tick_counters": dict(self.pipeline.counters),
            "broker_utc_offset_seconds": self.broker_utc_offset_seconds,
            "broker_clock_age_seconds":round(time.monotonic()-self.last_clock,2) if self.last_clock is not None else None,
            "dropped": self.dropped,
            "overflowed": self.overflowed,
            "evidence_states": states,
            "symbols": symbols,
            "symbol_sessions": {symbol: {key: value for key, value in evidence.items()
                                         if key.startswith("market_session_")}
                                for symbol, evidence in symbols.items()},
            "sequence_counters": dict(self.sequence_counters),
            "queue_depth": self.events.qsize(),
            "queue_capacity": self.events.maxsize,
            "capabilities": dict(self.capabilities),
        }

    def timestamp_fields(self, broker_time_msc):
        if (self.broker_utc_offset_seconds is None or self.last_clock is None
                or time.monotonic() - self.last_clock > 60):
            return {"time_msc": broker_time_msc}
        return {
            "time_msc": broker_time_msc - self.broker_utc_offset_seconds * 1000,
            "broker_time_msc": broker_time_msc,
            "broker_utc_offset_seconds": self.broker_utc_offset_seconds,
        }

    def receive(self, raw: bytes, now_ms=None):
        if len(raw) > MAX_FRAME_BYTES:
            raise ValueError("MESSAGE_TOO_LARGE")
        try:
            fields = raw.decode("utf8").rstrip("\r\n").split("|")
        except UnicodeDecodeError:
            raise ValueError("INVALID_ENCODING") from None
        if len(fields) < 4 or not hmac.compare_digest(
            fields[1].encode("utf8"), self.token.encode("ascii")
        ):
            raise ValueError("AUTHENTICATION_FAILED")
        aid, sid, login, server = self.identity
        if fields[2:4] != [aid, sid]:
            raise ValueError("ACCOUNT_OR_SESSION_MISMATCH")
        kind = fields[0]
        if kind == "HELLO":
            if len(fields) != 6 or fields[4:] != [login, server]:
                raise ValueError("TERMINAL_IDENTITY_MISMATCH")
            if self.authenticated:
                raise ValueError("DUPLICATE_HANDSHAKE")
            self.pipeline.last.clear()  # A new socket may be a restarted EA.
            self.authenticated = True
            self.last_seen = time.monotonic()
            self.last_heartbeat = None
            self.last_error = None
            self.last_clock = None
            self.broker_utc_offset_seconds = None
            self.capabilities.clear()
            self.symbol_health.clear()
            self.last_tick_sequence = self.last_book_sequence = 0
            return self._event("registered", {"connected": True})
        if not self.authenticated:
            raise ValueError("HANDSHAKE_REQUIRED")
        if kind in ("TICK", "TICK2", "QUOTE", "COPYTICK", "COPYTICK2", "COPYTICK3"):
            extended = kind in ("TICK2", "COPYTICK3")
            if len(fields) != (16 if extended else 13 if kind == "COPYTICK2" else 11):
                raise ValueError("INVALID_TICK")
            numbers = [_finite_decimal(value) for value in fields[7:11]]
            source: Literal["MT5_MQL5_ON_TICK", "MT5_MQL5_TIMER", "MT5_MQL5_COPY_TICKS"] = (
                "MT5_MQL5_ON_TICK"
                if kind in ("TICK", "TICK2")
                else "MT5_MQL5_TIMER"
                if kind == "QUOTE"
                else "MT5_MQL5_COPY_TICKS"
            )
            tick = Tick(
                account_id=aid,
                session_id=sid,
                symbol=fields[4],
                sequence=_nonnegative_integer(fields[5]),
                **self.timestamp_fields(_nonnegative_integer(fields[6])),
                bid=numbers[0],
                ask=numbers[1],
                last=numbers[2] if numbers[2] > 0 else None,
                volume_real=numbers[3] if numbers[3] > 0 else None,
                flags=_nonnegative_integer(fields[11]) if kind == "COPYTICK2" or extended else None,
                volume=_finite_decimal(fields[12]) if kind == "COPYTICK2" or extended else None,
                tick_ordinal=(_nonnegative_integer(fields[15]) or None) if extended else None,
                source=source,
            )
            local_ms = int(time.time() * 1000) if now_ms is None else now_ms
            if tick.symbol not in self.symbols or tick.ask < tick.bid:
                raise ValueError("INVALID_TICK_SYMBOL_OR_SPREAD")
            if tick.sequence <= self.last_tick_sequence:
                self.sequence_counters["duplicate_or_out_of_order"] += 1
                return None
            if self.last_tick_sequence and tick.sequence > self.last_tick_sequence + 1:
                self.sequence_counters["gaps"] += tick.sequence-self.last_tick_sequence-1
            self.last_tick_sequence = tick.sequence
            raw_payload = tick.model_dump(mode="json")
            raw_payload.update(last=str(numbers[2]), volume_real=str(numbers[3]))
            raw_payload.update(raw_time_msc=_nonnegative_integer(fields[6]), received_at_ms=local_ms,
                               timestamp_basis="MQL5_SERVER_GMT_CLOCK" if self.last_clock else "UNVERIFIED_BROKER_CLOCK")
            if extended:
                raw_payload.update(raw_time=_nonnegative_integer(fields[13]),
                                   terminal_received_at_ms=_nonnegative_integer(fields[14]),
                                   tick_ordinal=(_nonnegative_integer(fields[15]) or None))
            evidence = self.symbol_health.setdefault(tick.symbol, {})
            if evidence.get("market_session_checked_at_ms", 0) >= local_ms-60000:
                raw_payload.update({key: evidence[key] for key in ("market_session_open", "market_session_evidence", "market_session_checked_at_ms") if key in evidence})
            # Preserve the actual observation before the stricter execution gate.
            # A replayed/stale quote must remain stale in downstream analytics.
            self._event("market_tick", raw_payload)
            evidence["observed_ticks"] = evidence.get("observed_ticks", 0)+1
            evidence["last_observed_time_msc"] = tick.time_msc
            if not self.pipeline.ingest(
                tick,
                aid,
                sid,
                self.symbols,
                int(time.time() * 1000) if now_ms is None else now_ms,
            ):
                return None
            evidence["last_tick_time_msc"] = tick.time_msc
            evidence["received_ticks"] = evidence.get("received_ticks", 0)+1
            payload = tick.model_dump(mode="json")
            event_kind = "tick"
        elif kind in ("BOOK", "BOOK2"):
            if len(fields) != (13 if kind == "BOOK2" else 10) or fields[4] not in self.symbols:
                raise ValueError("INVALID_BOOK")
            if fields[7] not in ("AVAILABLE", "UNAVAILABLE", "EMPTY") or fields[8] not in ("EVENT", "SNAPSHOT", "COALESCED_ACTUAL_SNAPSHOT"):
                raise ValueError("INVALID_BOOK_STATUS")
            levels: list[dict[str, Any]] = []
            for raw_level in fields[9].split(';') if fields[9] else []:
                parts = raw_level.split(',')
                if len(parts) != (6 if kind == "BOOK2" else 3) or parts[0] not in ('BID', 'ASK') or len(levels) >= 64:
                    raise ValueError("INVALID_BOOK_LEVEL")
                price, volume = map(_finite_decimal, parts[1:3])
                if price <= 0 or volume < 0:
                    raise ValueError("INVALID_BOOK_LEVEL")
                levels.append({'side': parts[0], 'price': str(price), 'volume': str(volume)})
                if kind == "BOOK2":
                    book_type = _nonnegative_integer(parts[3])
                    raw_volume, real_volume = map(_finite_decimal, parts[4:6])
                    if book_type != (2 if parts[0] == 'BID' else 1) or raw_volume < 0 or real_volume < 0:
                        raise ValueError("INVALID_BOOK_LEVEL")
                    levels[-1].update(book_type=book_type, raw_volume=str(raw_volume), volume_real=str(real_volume))
            stamp = _nonnegative_integer(fields[6])
            local_ms = int(time.time() * 1000) if now_ms is None else now_ms
            if not local_ms - 5000 <= stamp <= local_ms + 1000:
                raise ValueError("STALE_BOOK")
            book_sequence = _nonnegative_integer(fields[5])
            if book_sequence <= self.last_book_sequence:
                self.sequence_counters["book_duplicate_or_out_of_order"] += 1
                return None
            if self.last_book_sequence and book_sequence > self.last_book_sequence+1:
                self.sequence_counters["book_gaps"] += book_sequence-self.last_book_sequence-1
            self.last_book_sequence = book_sequence
            both_sides = {level['side'] for level in levels if Decimal(level['volume']) > 0} == {'BID', 'ASK'}
            evidence = self.symbol_health.setdefault(fields[4], {})
            evidence.update(last_book_time_msc=stamp, both_book_sides=both_sides,
                            book_events=evidence.get("book_events", 0)+1)
            payload = {'symbol': fields[4], 'sequence': book_sequence,
                       'time_msc': stamp, 'status': fields[7], 'trigger': fields[8],
                       'levels': levels, 'source': 'MT5_MQL5_MARKET_BOOK',
                       'received_at_ms': local_ms, 'level_count': len(levels), 'both_sides': both_sides,
                       'timestamp_method': 'MQL5_LOCAL_RECEIPT'}
            if kind == "BOOK2":
                subscribed = _nonnegative_integer(fields[10])
                if subscribed not in (0, 1):
                    raise ValueError("INVALID_BOOK_SUBSCRIPTION")
                evidence["dom_subscribed"] = bool(subscribed)
                payload.update(subscription_active=bool(subscribed),
                               subscription_error=_nonnegative_integer(fields[11]),
                               truncated=_nonnegative_integer(fields[12]) > 64)
            event_kind = 'book'
        elif kind == "STATE":
            if len(fields) != 10 or fields[4] not in self.symbols:
                raise ValueError("INVALID_STATE")
            connected, initialized, subscribed, dom = map(_nonnegative_integer, fields[5:9])
            if any(v not in (0, 1) for v in (connected, initialized, subscribed, dom)) or fields[9] not in ("OPEN", "CLOSED", "UNKNOWN"):
                raise ValueError("INVALID_STATE")
            self.capabilities.update(terminal_connected=bool(connected), ea_initialized=bool(initialized))
            evidence = self.symbol_health.setdefault(fields[4], {})
            evidence.update(subscribed=bool(subscribed), dom_subscribed=bool(dom))
            evidence.update(market_session_open={"OPEN": True, "CLOSED": False, "UNKNOWN": None}[fields[9]],
                            market_session_evidence="MT5_SYMBOL_SESSION_QUOTE",
                            market_session_checked_at_ms=int(time.time()*1000) if now_ms is None else now_ms)
            payload = {"symbol": fields[4], **evidence, **self.capabilities}
            event_kind = "native_state"
        elif kind == "CLOCK":
            if len(fields) != 6:
                raise ValueError("INVALID_CLOCK")
            server_seconds, utc_seconds = map(_nonnegative_integer, fields[4:6])
            local_ms = int(time.time() * 1000) if now_ms is None else now_ms
            if abs(utc_seconds * 1000 - local_ms) > 5000:
                raise ValueError("CLOCK_NOT_CURRENT")
            # Broker offsets use whole minutes. Rounding removes the terminal's
            # estimated server-clock subsecond/second jitter without relaxing age checks.
            offset = round((server_seconds - utc_seconds) / 60) * 60
            if abs(offset) > 14 * 3600:
                raise ValueError("INVALID_BROKER_OFFSET")
            self.broker_utc_offset_seconds = offset
            self.last_clock = time.monotonic()
            payload = {"broker_utc_offset_seconds": offset}
            event_kind = "clock"
        elif kind == "HEARTBEAT":
            if len(fields) != 6:
                raise ValueError("INVALID_HEARTBEAT")
            sequence, self.dropped = map(_nonnegative_integer, fields[4:6])
            self.last_heartbeat = time.monotonic()
            payload = {
                "sequence": sequence,
                "dropped": self.dropped,
                "received_at_ms": int(time.time() * 1000),
            }
            event_kind = "heartbeat"
        elif kind == "RESULT":
            if len(fields) not in (7, 10):
                raise ValueError("INVALID_RESULT")
            _atom(fields[4], 64)
            if fields[5] not in ("REJECTED", "UNKNOWN", "BROKER_ACKNOWLEDGED"):
                raise ValueError("INVALID_RESULT")
            _atom(fields[6], 128)
            if len(fields) == 10:
                _nonnegative_integer(fields[6])
                _nonnegative_integer(fields[7])
                _nonnegative_integer(fields[8])
                _finite_decimal(fields[9])
            payload = {"fields": fields[4:], "received_at_ms": int(time.time() * 1000)}
            event_kind = "result"
        elif kind == "TRANSACTION":
            if len(fields) != 10:
                raise ValueError("INVALID_TRANSACTION")
            for value in fields[4:8]:
                _nonnegative_integer(value)
            for value in fields[8:10]:
                _finite_decimal(value)
            payload = {"fields": fields[4:], "received_at_ms": int(time.time() * 1000),
                       "transaction_type": int(fields[4]), "order_ticket": int(fields[5]),
                       "deal_ticket": int(fields[6]), "position_ticket": int(fields[7]),
                       "volume": fields[8], "price": fields[9], "source": "MT5_MQL5_TRADE_TRANSACTION"}
            event_kind = "transaction"
        else:
            raise ValueError("UNKNOWN_EVENT")
        self.last_seen = time.monotonic()
        return self._event(event_kind, payload)


class LoopbackBridge:
    def __init__(self, protocol: NativeProtocol):
        self.protocol = protocol
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(4)
        self.socket.settimeout(0.25)
        self.port = self.socket.getsockname()[1]
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.client: socket.socket | None = None
        self.client_lock = threading.RLock()
        self.subscriptions = sorted(protocol.symbols)

    def start(self):
        self.thread.start()

    def health(self):
        return self.protocol.health()

    def _send_subscription(self, acknowledgement=False):
        if self.client is None or not self.protocol.authenticated:
            return
        aid, sid, _, _ = self.protocol.identity
        line = f"SUBSCRIBE|{self.protocol.token}|{aid}|{sid}|{','.join(self.subscriptions)}\n"
        if acknowledgement:
            line = f"ACK|{self.protocol.token}|{aid}|{sid}|1\n" + line
        self.client.sendall(line.encode("utf8"))

    def subscribe(self, symbols):
        values = _symbols(symbols)
        with self.client_lock:
            self.subscriptions = values
            self.protocol.symbols = set(values)
            self._send_subscription()

    def _listen(self):
        while not self.stop.is_set():
            try:
                client, address = self.socket.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with client:
                if address[0] != "127.0.0.1":
                    continue
                client.settimeout(0.5)
                with self.client_lock:
                    self.client = client
                    self.protocol.authenticated = False
                    self.protocol.last_seen = None
                buffer = b""
                reason = "CLIENT_DISCONNECTED"
                connected_at = time.monotonic()
                try:
                    while not self.stop.is_set():
                        try:
                            chunk = client.recv(8192)
                            if not chunk:
                                break
                            buffer += chunk
                            while b"\n" in buffer:
                                line, buffer = buffer.split(b"\n", 1)
                                event = self.protocol.receive(line)
                                if event and event["kind"] == "registered":
                                    with self.client_lock:
                                        self._send_subscription(acknowledgement=True)
                            if len(buffer) > MAX_FRAME_BYTES:
                                raise ValueError("MESSAGE_TOO_LARGE")
                        except TimeoutError:
                            last = self.protocol.last_seen or connected_at
                            if time.monotonic() - last > 10:
                                reason = "BRIDGE_HEARTBEAT_TIMEOUT"
                                break
                            continue
                except ValueError as error:
                    reason = str(error) if type(error) is ValueError else "INVALID_MESSAGE"
                except OSError:
                    reason = "BRIDGE_SOCKET_ERROR"
                finally:
                    with self.client_lock:
                        self.client = None
                        self.protocol.disconnected(reason)

    def close(self):
        self.stop.set()
        self.socket.close()
        with self.client_lock:
            if self.client is not None:
                try:
                    self.client.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            self.protocol.disconnected("BRIDGE_CLOSED")
        if self.thread.is_alive():
            self.thread.join(timeout=2)


def _restrict_directory(directory):
    """Apply a local ACL before any session token is written."""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW
        identity = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=flags,
        )
        sid = next(csv.reader(identity.stdout.strip().splitlines()))[1]
        if not sid.startswith("S-1-"):
            raise RuntimeError("LOCAL_IDENTITY_UNAVAILABLE")
        subprocess.run(
            [
                "icacls",
                str(directory),
                "/inheritance:r",
                "/grant:r",
                f"*{sid}:(OI)(CI)F",
                "*S-1-5-18:(OI)(CI)F",
            ],
            check=True,
            capture_output=True,
            creationflags=flags,
        )
    else:
        directory.chmod(0o700)


class SandboxBridge:
    """Bounded, authenticated segments inside this terminal's MQL5 file sandbox."""

    def __init__(self, protocol: NativeProtocol, directory):
        if 0 < protocol.events.maxsize < 2:
            raise ValueError("BRIDGE_EVENT_CAPACITY_TOO_SMALL")
        self.protocol = protocol
        self.directory = Path(directory)
        _restrict_directory(self.directory)
        self.port = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._listen, daemon=True)
        self.segment = 0
        self.position = 0
        self.buffer = b""
        self.command_lock = threading.Lock()
        self.reconnect_requested = False
        self.subscribe(sorted(protocol.symbols))

    def start(self):
        self.thread.start()

    def subscribe(self, symbols):
        values = _symbols(symbols)
        aid, sid, _, _ = self.protocol.identity
        raw = f"SUBSCRIBE|{self.protocol.token}|{aid}|{sid}|{','.join(values)}\n"
        with self.command_lock:
            self._publish("subscriptions", raw)
            self.protocol.symbols = set(values)

    @staticmethod
    def _retry_sharing(operation):
        # MetaTrader can briefly open the command file without delete sharing.
        deadline = time.monotonic() + 2
        while True:
            try:
                return operation()
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)

    def _publish(self, name, raw):
        temporary = self.directory / f"{name}.tmp"
        temporary.write_bytes(raw.encode("utf8"))
        self._retry_sharing(lambda: os.replace(temporary, self.directory / f"{name}.txt"))

    def _receive(self, line):
        kind = line.partition(b"|")[0]
        # The collector appends to a bounded spool. Pause the file reader while
        # the event pump catches up; a tick can publish two observations.
        required = 2 if kind in (b"TICK", b"TICK2", b"QUOTE", b"COPYTICK", b"COPYTICK2", b"COPYTICK3") else 1
        queue = self.protocol.events
        while queue.maxsize > 0 and queue.maxsize - queue.qsize() < required:
            if self.stop.wait(0.01):
                return None
        try:
            return self.protocol.receive(line)
        except ValueError as error:
            code = str(error)
            if code == "HANDSHAKE_REQUIRED" and self.reconnect_requested:
                return None
            if code in ("STALE_BOOK", "CLOCK_NOT_CURRENT"):
                # Identity and frame structure have already been validated.
                # Ignore the late observation without making it fresh.
                self.protocol.sequence_counters[code.lower()] += 1
                return None
            if code == "DUPLICATE_HANDSHAKE":
                # The file collector can append another authenticated HELLO
                # when it reopens its file after a write failure.
                self.protocol.authenticated = False
                self.protocol.sequence_counters["collector_restarts"] += 1
                return self.protocol.receive(line)
            raise

    def health(self):
        health = self.protocol.health()
        if not self.protocol.authenticated and self.protocol.last_error is None:
            health["status"] = "WAITING_FOR_EA"
        return {**health, "transport": "MQL5_FILE_SANDBOX"}

    def _listen(self):
        while not self.stop.is_set():
            path = self.directory / f"events-{self.segment:06d}.bin"
            try:
                if path.exists():
                    with self._retry_sharing(lambda: path.open("rb")) as stream:
                        stream.seek(self.position)
                        chunk = stream.read(65536)
                    if chunk:
                        self.position += len(chunk)
                        self.buffer += chunk
                        while b"\n" in self.buffer and not self.stop.is_set():
                            line, self.buffer = self.buffer.split(b"\n", 1)
                            event = self._receive(line)
                            if event and event["kind"] == "registered":
                                self.reconnect_requested = False
                                aid, sid, _, _ = self.protocol.identity
                                with self.command_lock:
                                    self._publish("acknowledgement", f"ACK|{self.protocol.token}|{aid}|{sid}|1\n")
                                self.subscribe(sorted(self.protocol.symbols))
                        if len(self.buffer) > MAX_FRAME_BYTES:
                            raise ValueError("MESSAGE_TOO_LARGE")
                        continue
                    following = self.directory / f"events-{self.segment + 1:06d}.bin"
                    if following.exists() and not self.buffer:
                        self._retry_sharing(lambda: path.unlink(missing_ok=True))
                        self.segment += 1
                        self.position = 0
                        continue
                if self.protocol.authenticated and self.protocol.last_seen and time.monotonic() - self.protocol.last_seen > 10:
                    self.protocol.disconnected("BRIDGE_HEARTBEAT_TIMEOUT")
                    aid, sid, _, _ = self.protocol.identity
                    with self.command_lock:
                        self._retry_sharing(lambda: (self.directory / "acknowledgement.txt").unlink(missing_ok=True))
                        self._publish("subscriptions", f"RECONNECT|{self.protocol.token}|{aid}|{sid}|1\n")
                    self.reconnect_requested = True
                self.stop.wait(0.02)
            except ValueError as error:
                self.protocol.disconnected(
                    str(error) if type(error) is ValueError else "INVALID_MESSAGE"
                )
                self.stop.set()
            except OSError as error:
                self.protocol.disconnected("BRIDGE_FILE_ERROR")
                if getattr(error, "winerror", None) is not None:
                    self.protocol.sequence_counters[f"windows_file_error_{error.winerror}"] += 1
                self.stop.set()

    def close(self, detach=False):
        if detach and self.protocol.authenticated:
            aid, sid, _, _ = self.protocol.identity
            with self.command_lock:
                temporary = self.directory / "subscriptions.tmp"
                temporary.write_text(f"DETACH|{self.protocol.token}|{aid}|{sid}|1\n", encoding="utf8")
                os.replace(temporary, self.directory / "subscriptions.txt")
            deadline = time.monotonic()+2
            while time.monotonic() < deadline and not (self.directory / "detached.txt").exists():
                time.sleep(.02)
        self.stop.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)
        self.protocol.disconnected("BRIDGE_CLOSED")
        # Only delete files from this generated session directory after the EA stops.
        for path in self.directory.glob("events-*.bin"):
            try:
                path.unlink(missing_ok=True)
            except PermissionError:
                # A user-owned terminal may still be closing the collector.
                # Leave its bounded session files, never terminate that terminal.
                pass
        for name in ("subscriptions.txt", "subscriptions.tmp", "acknowledgement.txt", "acknowledgement.tmp", "detached.txt"):
            try:
                (self.directory / name).unlink(missing_ok=True)
            except PermissionError:
                pass


def provision_native_agent(
    terminal_dir,
    account_id,
    session_id,
    login,
    server,
    token,
    port,
    symbols,
    agent_source=None,
    transport="SOCKET",
):
    """Prepare one data-only EA for a terminal launched with /portable /config:.

    No terminal is started, no global permissions are changed, and no password is
    written. MT5 must already allow local socket access to 127.0.0.1. The returned
    preset contains a short-lived token and must be removed after terminal stop.
    """
    NativeProtocol(account_id, session_id, login, server, token, symbols)
    values = _symbols(symbols)
    if (
        transport not in ("SOCKET", "FILES")
        or not values
        or (transport == "SOCKET" and not 1024 <= int(port) <= 65535)
    ):
        raise ValueError("BRIDGE_CONFIGURATION_INCOMPLETE")
    if not session_id.isascii() or any(not (c.isalnum() or c in "-_") for c in session_id):
        raise ValueError("INVALID_SESSION_PATH")
    for value in (account_id, session_id, server, token, *values):
        if any(c in value for c in "=[]"):
            raise ValueError("INVALID_PRESET_FIELD")
    root = Path(terminal_dir).resolve()
    source = (
        Path(agent_source)
        if agent_source
        else Path(__file__).resolve().parent.parent / "native" / "DESITRADERPROEA.ex5"
    )
    if not source.is_file():
        raise ValueError("NATIVE_AGENT_NOT_COMPILED")
    expert = root / "MQL5" / "Experts" / "DESITRADERPROEA.ex5"
    from .mt5_connector import symbol_mapping
    chart_symbol = symbol_mapping([{"name": symbol} for symbol in values])["XAUUSD"]["symbol"] or values[0]
    # Confirmed by the installed terminal's startup log, including set-file resolution.
    preset_dir = root / "MQL5" / "Presets" / "DESITRADERPROEA"
    config_dir = root / "config" / "DESITRADERPROEA"
    _restrict_directory(preset_dir)
    _restrict_directory(config_dir)
    expert.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, expert)
    preset = preset_dir / "collector.set"
    preset.write_text(
        "\n".join(
            [
                f"ExpectedLogin={int(login)}",
                f"ExpectedServer={server}",
                f"AccountId={account_id}",
                f"SessionId={session_id}",
                f"BridgeToken={token}",
                f"BridgePort={int(port)}",
                f"UseFileSandbox={'true' if transport == 'FILES' else 'false'}",
                f"BridgeDirectory=DESITRADERPROEA\\{session_id}",
                f"SymbolsCsv={','.join(values)}",
                "PermitDemoExecution=false",
                "",
            ]
        ),
        encoding="utf-16",
    )
    config = config_dir / "collector.ini"
    config.write_text(
        "\n".join(
            [
                "[Common]",
                f"Login={int(login)}",
                f"Server={server}",
                "KeepPrivate=0",
                "",
                "[Experts]",
                "Enabled=1",
                "AllowLiveTrading=0",
                "AllowDllImport=0",
                "",
                "[StartUp]",
                "Expert=DESITRADERPROEA",
                r"ExpertParameters=DESITRADERPROEA\collector.set",
                f"Symbol={chart_symbol}",
                "Period=M1",
                "",
            ]
        ),
        encoding="utf-16",
    )
    return {
        "config_path": str(config),
        "preset_path": str(preset),
        "expert_path": str(expert),
        "chart_symbol": chart_symbol,
        "socket_allowlist_required": transport == "SOCKET",
        "transport": transport,
    }
