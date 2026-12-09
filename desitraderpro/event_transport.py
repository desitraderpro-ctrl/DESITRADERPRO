"""Nonblocking local event frames. An incomplete frame never blocks a receiver."""
import json
import queue
import select
import socket
import struct
import threading
import time
from collections import deque

MAX_EVENT_BYTES = 32 * 1024 * 1024
PARTIAL_FRAME_IDLE_SECONDS = 3.
LARGE_FRAME_IDLE_SECONDS = 30.
LARGE_FRAME_BYTES = 256 * 1024


class EventSender:
    def __init__(self, connection, slots):
        self.connection, self.slots = connection, slots
        self.queue = self.thread = None
        self.failed = False

    def put_nowait(self, event):
        if self.failed:
            raise OSError('WORKER_EVENT_TRANSPORT_FAILED')
        if not self.slots.acquire(False):
            raise queue.Full
        try:
            body = json.dumps(event, separators=(',', ':'), allow_nan=False, default=str).encode()
            if not 0 < len(body) <= MAX_EVENT_BYTES:
                raise ValueError('WORKER_EVENT_FRAME_TOO_LARGE')
            frame = struct.pack('!I', len(body)) + body
            if self.queue is None:
                self.queue = queue.Queue()
                self.thread = threading.Thread(target=self._send, name='broker-event-sender', daemon=True)
                self.thread.start()
            self.queue.put_nowait(frame)
        except Exception:
            self.slots.release()
            raise

    def _send(self):
        try:
            assert self.queue is not None
            self.connection.setblocking(False)
            while True:
                frame = self.queue.get()
                if frame is None:
                    return
                remaining = memoryview(frame)
                while remaining:
                    if not select.select([], [self.connection], [], .1)[1]:
                        continue
                    try:
                        sent = self.connection.send(remaining[:65536])
                    except BlockingIOError:
                        continue
                    if sent == 0:
                        raise OSError('WORKER_EVENT_TRANSPORT_CLOSED')
                    remaining = remaining[sent:]
        except (OSError, ValueError):
            self.failed = True
        finally:
            self.connection.close()

    def finish(self):
        if self.queue is not None and self.thread is not None:
            self.queue.put(None)
            self.thread.join(2)
        self.connection.close()

    def close_parent_endpoint(self):
        # Called only in the parent, after spawn transfers its connected socket.
        self.connection.close()


class EventReceiver:
    def __init__(self, connection, slots):
        self.connection, self.slots = connection, slots
        self.buffer = bytearray()
        self.ready: deque[dict] = deque()
        self.last_progress = None
        self.last_poll = None
        self.closed = False

    def get_nowait(self):
        now = time.monotonic()
        idle_deadline = self._idle_deadline()
        if self.last_poll is not None and now-self.last_poll > idle_deadline:
            # A receiver paused by a slow consumer or scheduler cannot establish
            # that the sender stalled during that unobserved interval. Resume
            # the bounded watchdog; continuous polling still detects dead frames.
            if self.buffer:
                self.last_progress = now
        self.last_poll = now
        if self.ready:
            return self._take()
        if self.closed:
            raise EOFError('WORKER_EVENT_TRANSPORT_CLOSED')
        received = 0
        while received < 512 * 1024:
            try:
                data = self.connection.recv(65536)
            except BlockingIOError:
                break
            if not data:
                self.closed = True
                break
            received += len(data)
            self.buffer.extend(data)
            self.last_progress = time.monotonic()
            self._parse()
            if self.ready:
                break
        if self.ready:
            return self._take()
        if self.closed:
            raise EOFError('WORKER_EVENT_TRANSPORT_CLOSED')
        if self.buffer and self.last_progress is not None and time.monotonic()-self.last_progress > self._idle_deadline():
            raise TimeoutError('WORKER_EVENT_FRAME_STALLED')
        raise queue.Empty

    def _idle_deadline(self):
        if len(self.buffer)>=4 and struct.unpack('!I',self.buffer[:4])[0]>=LARGE_FRAME_BYTES:
            return LARGE_FRAME_IDLE_SECONDS
        return PARTIAL_FRAME_IDLE_SECONDS

    def _parse(self):
        while len(self.buffer) >= 4:
            size = struct.unpack('!I', self.buffer[:4])[0]
            if not 0 < size <= MAX_EVENT_BYTES:
                raise ValueError('WORKER_EVENT_FRAME_INVALID')
            if len(self.buffer) < size+4:
                return
            event = json.loads(self.buffer[4:size+4])
            if not isinstance(event, dict) or not isinstance(event.get('kind'), str):
                raise ValueError('WORKER_EVENT_FRAME_INVALID')
            self.ready.append(event)
            del self.buffer[:size+4]

    def _take(self):
        event = self.ready.popleft()
        self.slots.release()
        return event

    def qsize(self):
        return len(self.ready)

    def close(self):
        self.closed = True
        self.connection.close()


def event_channel(context, capacity=4096):
    receiver, sender = socket.socketpair()
    receiver.setblocking(False)
    sender.setblocking(False)
    slots = context.BoundedSemaphore(capacity)
    return EventSender(sender, slots), EventReceiver(receiver, slots)
