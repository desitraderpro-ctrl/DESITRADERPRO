"""Passive preservation of earlier institutional history; no strategy registration."""
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .models import SignalConfig


class StrategyArchive:
    def __init__(self, config, database: Path):
        self.config = config
        self.lock = threading.RLock()
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS signals (id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS rejected_candidates (id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS signal_audit (id INTEGER PRIMARY KEY,signal_id TEXT,source TEXT,event_id TEXT,timestamp_ms INTEGER,stage TEXT,reason TEXT)')
        self.db.execute('CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY,payload TEXT NOT NULL)')
        saved = self.db.execute('SELECT payload FROM settings WHERE id=1').fetchone()
        self.config = SignalConfig.model_validate_json(saved[0]) if saved else config
        if not saved:
            self.db.execute('INSERT INTO settings VALUES (1,?)', (self.config.model_dump_json(),))
        self.db.commit()
        self.signals: dict[str, Any] = {}
        self.sources: dict[str, Any] = {}
        self.approvals: dict[str, Any] = {}
        self.review_required = False
        self.revision = 0

    def process(self, event, **kwargs):
        self.record_capture_rejection(event, 'RETIRED_INSTITUTIONAL_STRATEGY_GENERATORS')
        return {'accepted': False, 'reason': 'RETIRED_INSTITUTIONAL_STRATEGY_GENERATORS', 'revision': self.revision}

    def configure(self, config):
        with self.lock:
            self.config = config if isinstance(config, SignalConfig) else SignalConfig.model_validate(config)
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (1,?)', (self.config.model_dump_json(),))
            self.db.commit()
            self.revision += 1
        return {'config': self.config.model_dump(), 'status': 'ARCHIVE_ONLY'}

    def record_latency(self, *args):
        pass

    def record_capture_rejection(self, event, reason):
        # Retiring strategy generation does not retire capture rejection auditing.
        identity = hashlib.sha256(repr((event.source, event.session_id, event.event_id, reason)).encode()).hexdigest()
        row = {'id': identity, 'source': event.source, 'event_id': event.event_id,
               'instrument': event.instrument.canonical_symbol, 'status': 'REJECTED',
               'timestamp_ms': int(time.time()*1000), 'reason': reason,
               'analysis_only': True, 'execution_eligible': False}
        with self.lock:
            cursor = self.db.execute('INSERT OR IGNORE INTO rejected_candidates VALUES (?,?)',
                                     (identity, json.dumps(row)))
            if cursor.rowcount:
                self.db.execute('INSERT INTO signal_audit(signal_id,source,event_id,timestamp_ms,stage,reason) VALUES (?,?,?,?,?,?)',
                                (None, event.source, event.event_id, row['timestamp_ms'], 'REJECTED', reason))
            self.db.commit()
            self.revision += bool(cursor.rowcount)

    def maintain(self):
        pass

    def snapshot(self):
        return {'config': self.config.model_dump(), 'revision': self.revision, 'agents': [], 'agent_results': {},
                'sources': [], 'signals': [], 'rejected_signals': [], 'audit': [], 'performance': {},
                'pipeline': {'status': 'NINE_STRATEGY_RUNTIME', 'confirmed': 0, 'strategy_generation': 'ARCHIVED'}}

    def history(self, kind='signals', offset=0, limit=100, signal_id=None):
        if not 0 <= offset <= 1000000 or not 1 <= limit <= 500:
            raise ValueError('Invalid archive history bounds')
        with self.lock:
            if kind == 'audit':
                return [{'id': r[0], 'signal_id': r[1], 'source': r[2], 'timestamp_ms': r[4], 'stage': r[5], 'reason': r[6]}
                    for r in self.db.execute('SELECT * FROM signal_audit ORDER BY id DESC LIMIT ? OFFSET ?', (limit, offset))]
            table = {'signals': 'signals', 'rejected': 'rejected_candidates'}.get(kind)
            if table is None:
                raise ValueError('Invalid archive history kind')
            clause, args = (' WHERE id=?', [signal_id]) if signal_id else ('', [])
            return [json.loads(r[0]) for r in self.db.execute(f'SELECT payload FROM {table}{clause} ORDER BY rowid DESC LIMIT ? OFFSET ?', [*args, limit, offset])]

    def close(self):
        self.db.close()
