import json
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path


class AnalyticsHistory:
    """One bounded asynchronous writer; no SQLite calls in the analytics hot path."""
    def __init__(self, path, capacity=8192, retention=200000):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.queue: queue.Queue[tuple[str, str, str, int, str]] = queue.Queue(maxsize=capacity)
        self.retention = retention
        self.dropped = self.persisted = self.retention_evicted = 0
        self.last_error = None
        self.stop = threading.Event()
        with self.connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, account TEXT, symbol TEXT, kind TEXT, stamp INTEGER, payload TEXT)')
            db.execute('CREATE INDEX IF NOT EXISTS event_source_time ON events(account,symbol,stamp)')
            db.execute('CREATE INDEX IF NOT EXISTS events_retention_id ON events(id)')
            db.execute('CREATE TABLE IF NOT EXISTS configs(account TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(account,symbol))')
            db.execute('CREATE TABLE IF NOT EXISTS symbol_specs(account TEXT,symbol TEXT,payload TEXT,PRIMARY KEY(account,symbol))')
        self.thread = threading.Thread(target=self._write, name='analytics-history', daemon=True)
        self.thread.start()

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            yield db
            db.commit()
        finally:
            db.close()

    def configurations(self):
        with self.connection() as db:
            return {(a, s): json.loads(p) for a, s, p in db.execute('SELECT account,symbol,payload FROM configs')}

    def specifications(self):
        with self.connection() as db:
            return {(a, s): json.loads(p) for a, s, p in db.execute('SELECT account,symbol,payload FROM symbol_specs')}

    def submit(self, account, symbol, kind, stamp, payload):
        try:
            self.queue.put_nowait((account, symbol, kind, stamp, json.dumps(payload, separators=(',', ':'), allow_nan=False)))
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def _write(self):
        with self.connection() as db:
            last_prune = time.monotonic()
            while not self.stop.is_set() or not self.queue.empty():
                batch = []
                try:
                    batch.append(self.queue.get(timeout=.2))
                except queue.Empty:
                    continue
                while len(batch) < 256:
                    try:
                        batch.append(self.queue.get_nowait())
                    except queue.Empty:
                        break
                try:
                    for a, s, kind, stamp, payload in batch:
                        if kind == 'config':
                            db.execute('INSERT INTO configs VALUES(?,?,?) ON CONFLICT(account,symbol) DO UPDATE SET payload=excluded.payload', (a, s, payload))
                        elif kind == 'spec':
                            db.execute('INSERT INTO symbol_specs VALUES(?,?,?) ON CONFLICT(account,symbol) DO UPDATE SET payload=excluded.payload', (a, s, payload))
                        else:
                            db.execute('INSERT INTO events(account,symbol,kind,stamp,payload) VALUES(?,?,?,?,?)', (a, s, kind, stamp, payload))
                    if time.monotonic() - last_prune > 10:
                        cursor = db.execute('DELETE FROM events WHERE id < (SELECT id FROM events INDEXED BY events_retention_id ORDER BY id DESC LIMIT 1 OFFSET ?)', (self.retention - 1,))
                        self.retention_evicted += max(0, cursor.rowcount)
                        last_prune = time.monotonic()
                    db.commit()
                    self.persisted += len(batch)
                except sqlite3.Error as error:
                    db.rollback()
                    self.dropped += len(batch)
                    self.last_error = type(error).__name__
                finally:
                    for _ in batch:
                        self.queue.task_done()

    def read(self, account, symbol, kind='profile', limit=100):
        with self.connection() as db:
            rows = db.execute('SELECT kind,stamp,payload FROM events WHERE account=? AND symbol=? AND kind=? ORDER BY id DESC LIMIT ?',
                              (account, symbol, kind, min(1000, max(1, limit)))).fetchall()
        return [{'kind': k, 'time_msc': t, 'payload': json.loads(p)} for k, t, p in reversed(rows)]

    def close(self):
        self.stop.set()
        self.thread.join(timeout=5)
        if self.thread.is_alive():
            self.last_error = 'WRITER_SHUTDOWN_PENDING'
