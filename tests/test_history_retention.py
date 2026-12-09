"""SIMULATED storage regressions; no broker connections or orders."""
from types import SimpleNamespace

from desitraderpro.microstructure import storage


def test_history_retention_keeps_newest_sparse_ids_with_covering_index(tmp_path, monkeypatch):
    clock = iter((0, 20))
    monkeypatch.setattr(storage, 'time', SimpleNamespace(monotonic=lambda: next(clock, 20)))
    history = storage.AnalyticsHistory(tmp_path / 'SIMULATED-history.sqlite3', retention=3)
    try:
        with history.connection() as db:
            for row_id in (10, 100, 1000, 10000):
                db.execute('INSERT INTO events(id,account,symbol,kind,stamp,payload) VALUES(?,?,?,?,?,?)',
                           (row_id, 'SIMULATED', 'GOLD', 'profile', row_id, '"' + 'x' * 20000 + '"'))
            plan = db.execute('EXPLAIN QUERY PLAN SELECT id FROM events INDEXED BY events_retention_id ORDER BY id DESC LIMIT 1 OFFSET 2').fetchall()
            assert any('COVERING INDEX' in row[3] for row in plan)
        history.submit('SIMULATED', 'GOLD', 'tick', 20000, {'bid': 4000})
        history.queue.join()
        with history.connection() as db:
            assert [r[0] for r in db.execute('SELECT id FROM events ORDER BY id')] == [1000, 10000, 10001]
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        assert history.retention_evicted == 2
        assert history.dropped == 0
    finally:
        history.close()
