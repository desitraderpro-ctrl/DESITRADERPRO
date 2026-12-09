"""SIMULATED database concurrency tests; no live account or terminal access."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from desitraderpro.db import Database


def test_dashboard_reads_committed_state_while_writer_transaction_is_open(tmp_path):
    db = Database(tmp_path / 'isolated.sqlite3')
    db.set_setting('SIMULATED', 'committed')
    with ThreadPoolExecutor(max_workers=1) as reader:
        with db.connection() as writer:
            writer.execute('UPDATE settings SET value=? WHERE key=?', ('"pending"', 'SIMULATED'))
            future = reader.submit(lambda: (db.setting('SIMULATED'), db.accounts(), db.records('market_bars')))
            assert future.result(timeout=3) == ('committed', [], [])
    assert db.setting('SIMULATED') == 'pending'


def test_readonly_connection_cannot_mutate_and_write_failure_still_rolls_back(tmp_path):
    db = Database(tmp_path / 'isolated.sqlite3')
    db.set_setting('SIMULATED', 'original')
    with db.read_connection() as reader, pytest.raises(sqlite3.OperationalError):
        reader.execute('DELETE FROM settings')
    with pytest.raises(ValueError), db.connection() as writer:
        writer.execute('DELETE FROM settings')
        raise ValueError('SIMULATED rollback')
    assert db.setting('SIMULATED') == 'original'
