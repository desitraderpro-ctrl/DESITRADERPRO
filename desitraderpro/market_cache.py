"""Bounded latest-value persistence for market caches; never an execution journal."""
import sqlite3
import threading
import time

from .db import DatabaseWriteBusy


class MarketCacheWriter:
    def __init__(self, db):
        self.db = db
        self.condition = threading.Condition()
        self.pending = {}
        self.active = False
        self.closing = False
        self.error = None
        self.writes = 0
        self.thread = threading.Thread(target=self._run, name='market-cache-writer', daemon=True)
        self.thread.start()

    def submit(self, key, statements):
        with self.condition:
            if self.closing:
                raise RuntimeError('MARKET_CACHE_CLOSED')
            if key not in self.pending and len(self.pending) >= 4096:
                raise RuntimeError('MARKET_CACHE_CAPACITY_EXCEEDED')
            self.pending[key] = statements
            self.condition.notify_all()

    def _run(self):
        while True:
            with self.condition:
                while not self.pending and not self.closing:
                    self.condition.wait()
                if not self.pending:
                    return
                key = next(iter(self.pending))
                statements = self.pending.pop(key)
                self.active = True
            failed = False
            try:
                with self.db.cache_connection() as connection:
                    connection.execute('BEGIN IMMEDIATE')
                    for sql, args, many in statements:
                        (connection.executemany if many else connection.execute)(sql, args)
                self.writes += 1
                self.error = None
            except (DatabaseWriteBusy, sqlite3.Error, OSError):
                failed = True
                self.error = 'MARKET_CACHE_WRITE_RETRYING'
                with self.condition:
                    self.pending.setdefault(key, statements)
            finally:
                with self.condition:
                    self.active = False
                    self.condition.notify_all()
            if failed:
                with self.condition:
                    if self.closing:
                        self.error = 'MARKET_CACHE_SHUTDOWN_PENDING'
                        return
                    self.condition.wait_for(lambda: self.closing, timeout=.5)
            elif not self.closing:
                # Leave time for another process to acquire the SQLite writer
                # when a burst of chart and catalog jobs is queued.
                time.sleep(.025)

    def health(self):
        with self.condition:
            return {'pending': len(self.pending), 'writing': self.active,
                    'error': self.error, 'completed_writes': self.writes}

    def flush(self, timeout=10):
        deadline = time.monotonic()+timeout
        with self.condition:
            while self.pending or self.active:
                remaining = deadline-time.monotonic()
                if remaining <= 0:
                    return False
                self.condition.wait(remaining)
        return True

    def close(self):
        with self.condition:
            self.closing = True
            self.condition.notify_all()
        self.thread.join(15)
