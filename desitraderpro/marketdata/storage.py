import json
import os
import queue
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

TABLES = ('market_ticks', 'market_depth_snapshots', 'footprint_bars', 'volume_profiles',
          'cumulative_delta', 'market_signals', 'provider_status', 'data_quality_events',
          'feed_configuration', 'historical_replay_sessions')


def sqlite_path(path):
    # SQLite also opens journal/WAL sidecars, which can exceed MAX_PATH even
    # when the database filename itself fits. Use Windows extended paths.
    resolved = str(Path(path).resolve())
    if os.name != 'nt' or resolved.startswith('\\\\?\\') or len(resolved) + 12 < 260:
        return resolved
    if resolved.startswith('\\\\'):
        return '\\\\?\\UNC\\' + resolved[2:]
    return '\\\\?\\' + resolved


class MarketStore:
    """Dedicated bounded WAL writer; raw rows are immutable and deduplicated."""
    def __init__(self, path, retention=200000):
        self.path = Path(path)
        self._sqlite_path = sqlite_path(self.path)
        self._volume = Path(self._sqlite_path).anchor if os.name == 'nt' else self.path.parent
        Path(self._sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        self.retention = retention
        self._connection_lock = threading.RLock()
        self.queue: queue.Queue[tuple] = queue.Queue(maxsize=8192)
        self.stop = threading.Event()
        self.error = None
        self.persisted = self.dropped = self.evicted = 0
        self.write_retries = 0
        self.archive_paused = False
        self.archive_skipped = 0
        self._archive_probe_at = 0.0
        with self.connection() as db:
            db.execute('PRAGMA journal_mode=WAL')
            for table in TABLES:
                db.execute(f'CREATE TABLE IF NOT EXISTS {table}(id INTEGER PRIMARY KEY, source TEXT NOT NULL, symbol TEXT NOT NULL, stamp INTEGER NOT NULL, event_key TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(source,symbol,event_key))')
                db.execute(f'CREATE INDEX IF NOT EXISTS {table}_source_time ON {table}(source,symbol,stamp)')
                # Retention must walk compact IDs, not pages containing large
                # historical JSON revisions. The rowid table scan starved the
                # writer even when fewer than retention rows existed.
                db.execute(f'CREATE INDEX IF NOT EXISTS {table}_retention_id ON {table}(id)')
        # Keep the WAL open between short transactions. Closing its last
        # connection otherwise checkpoints/deletes it for every small batch
        # and paper-mark query, making disk synchronization block ingestion.
        self._wal_guard = sqlite3.connect(self._sqlite_path, timeout=5, check_same_thread=False)
        self._wal_guard.execute('SELECT name FROM sqlite_master LIMIT 1').fetchall()
        self.thread = threading.Thread(target=self._write, name='market-data-writer', daemon=True)
        self.thread.start()

    @contextmanager
    def connection(self):
        # Keep short-lived Windows WAL handles from racing with each other.
        # Journal mode is persistent and is selected only at initialization.
        with self._connection_lock:
            db = sqlite3.connect(self._sqlite_path, timeout=5)
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise
            finally:
                db.close()

    def submit(self, table, source, symbol, stamp, key, payload):
        if table not in TABLES:
            raise ValueError('INVALID_MARKET_TABLE')
        try:
            encoded = json.dumps(payload, separators=(',', ':'), allow_nan=False)
            self.queue.put_nowait((table, source, symbol, stamp, key, encoded))
            return True
        except (queue.Full, ValueError, TypeError):
            self.dropped += 1
            self.error = 'STORAGE_QUEUE_OR_ENCODING_FAILURE'
            return False

    def _write(self):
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
                now = time.monotonic()
                if now >= self._archive_probe_at:
                    free = shutil.disk_usage(self._volume).free
                    self.archive_paused = free < (1024 if self.archive_paused else 768) * 1024**2
                    self._archive_probe_at = now + 2
                writable = batch
                if self.archive_paused:
                    writable = [row for row in batch if row[0] in ('feed_configuration', 'market_signals')]
                    self.archive_skipped += len(batch) - len(writable)
                    if not writable:
                        continue
                for attempt in range(3):
                    try:
                        evicted = 0
                        with self.connection() as db:
                            for table, source, symbol, stamp, key, payload in writable:
                                db.execute(f'INSERT OR IGNORE INTO {table}(source,symbol,stamp,event_key,payload) VALUES(?,?,?,?,?)', (source, symbol, stamp, key, payload))
                            if self.persisted // 1000 != (self.persisted + len(writable)) // 1000:
                                for table in TABLES:
                                    if table in ('feed_configuration', 'market_signals'):
                                        continue
                                    changed = db.execute(f'DELETE FROM {table} WHERE id < (SELECT id FROM {table} INDEXED BY {table}_retention_id ORDER BY id DESC LIMIT 1 OFFSET ?)', (self.retention-1,))
                                    evicted += max(0, changed.rowcount)
                        self.evicted += evicted
                        break
                    except sqlite3.OperationalError as exc:
                        code = getattr(exc, 'sqlite_errorcode', 0) & 255
                        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_PROTOCOL) or attempt == 2:
                            raise
                        # Rollback already occurred. Retain this same batch;
                        # immutable unique event keys make replay idempotent.
                        self.write_retries += 1
                        time.sleep(.05 * (attempt + 1))
                self.persisted += len(writable)
            except (sqlite3.Error, OSError) as exc:
                self.error = getattr(exc, 'sqlite_errorname', type(exc).__name__)
                self.dropped += len(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()
        self._wal_guard.close()

    def read(self, table, source, symbol, start=0, end=4102444800000, limit=1000):
        if table not in TABLES or not 1 <= limit <= 20000:
            raise ValueError('INVALID_MARKET_QUERY')
        with self.connection() as db:
            rows = db.execute(f'SELECT payload FROM {table} WHERE source=? AND symbol=? AND stamp BETWEEN ? AND ? ORDER BY stamp,id LIMIT ?', (source, symbol, start, end, limit)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def backup(self, directory):
        destination = Path(directory) / ('market-data-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8] + '.sqlite3')
        Path(sqlite_path(destination)).parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as source, sqlite3.connect(sqlite_path(destination)) as target:
            source.backup(target)
        return destination

    def health(self):
        return {'status': 'DEGRADED' if self.error or self.dropped or self.archive_paused else 'OK',
                'last_error': 'MARKET_ARCHIVE_PAUSED_LOW_DISK' if self.archive_paused else self.error,
                'queued': self.queue.qsize(), 'persisted': self.persisted, 'dropped': self.dropped,
                'archive_skipped_low_disk': self.archive_skipped,
                'write_retries': self.write_retries,
                'retention_per_table': self.retention, 'retention_evicted': self.evicted}

    def close(self):
        self.stop.set()
        self.thread.join(timeout=10)
        if self.thread.is_alive():
            self.error = 'STORAGE_SHUTDOWN_PENDING'
