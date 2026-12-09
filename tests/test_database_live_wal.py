"""Isolated WAL fixtures; no user database or broker is opened."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor

from desitraderpro.db import Database


def test_current_schema_open_does_not_wait_for_another_writer(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    original = Database(path)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            with original.connection() as writer:
                writer.execute("INSERT INTO settings VALUES('uncommitted','true')")
                opened = pool.submit(Database, path)
                other = opened.result(timeout=1)
            try:
                assert other.setting("uncommitted") is True
            finally:
                other.close()
    finally:
        original.close()


def test_wal_stays_open_between_transactions_and_worker_writes_remain_visible(tmp_path):
    path = tmp_path / "fixture.sqlite3"
    host, worker = Database(path), Database(path)
    try:
        host.set_setting("host_feed", 1)
        assert path.with_name(path.name + "-wal").stat().st_size > 0
        worker.set_setting("verification_epoch", 2)
        assert host.setting("verification_epoch") == 2
        with host.read_connection() as reader:
            assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        worker.close()
        host.close()
    with sqlite3.connect(path) as reader:
        assert reader.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
