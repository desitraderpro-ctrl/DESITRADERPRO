"""Department C's own forward observations and shadow outcomes, stored separately."""
import hashlib
import itertools
import json
import os
import queue
import sqlite3
import threading
import zlib
from contextlib import contextmanager
from typing import Any


def packed(value):
    return zlib.compress(json.dumps(value, allow_nan=False, separators=(",", ":")).encode(), 3)


def unpacked(value):
    return json.loads(zlib.decompress(value))


class DepartmentCStore:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.writer = sqlite3.connect(str(path), check_same_thread=False, timeout=2)
        self.writer.execute("PRAGMA journal_mode=WAL")
        self.writer.execute('PRAGMA cache_size=-65536')
        self.writer.executescript("""
            CREATE TABLE IF NOT EXISTS independent_signals(id TEXT PRIMARY KEY, timestamp INTEGER, payload BLOB);
            CREATE TABLE IF NOT EXISTS independent_signal_events(sha TEXT PRIMARY KEY, signal_id TEXT, timestamp INTEGER, payload BLOB);
            CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY, account TEXT,
                session TEXT, timestamp INTEGER, price REAL, payload BLOB);
            CREATE INDEX IF NOT EXISTS observation_time ON observations(account,timestamp);
            CREATE TABLE IF NOT EXISTS upstream_inputs(sha TEXT PRIMARY KEY, timestamp INTEGER, payload BLOB);
            CREATE TABLE IF NOT EXISTS original_signals(id TEXT PRIMARY KEY, department TEXT, payload BLOB);
            CREATE TABLE IF NOT EXISTS bars(sha TEXT PRIMARY KEY, account TEXT, timeframe TEXT, payload BLOB);
            CREATE TABLE IF NOT EXISTS decisions(id TEXT PRIMARY KEY, account TEXT, session TEXT,
                timestamp INTEGER, decision TEXT, regime TEXT, score REAL, input_sha TEXT, payload BLOB);
            CREATE INDEX IF NOT EXISTS decision_time ON decisions(timestamp);
            CREATE TABLE IF NOT EXISTS outcomes(decision_id TEXT, horizon INTEGER, account TEXT,
                timestamp INTEGER, state TEXT, direction INTEGER, move REAL, favorable REAL,
                adverse REAL, features BLOB, payload BLOB, PRIMARY KEY(decision_id,horizon));
            CREATE INDEX IF NOT EXISTS completed_outcomes ON outcomes(account,horizon,state,timestamp);
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, payload BLOB);
        """)
        self.writer.commit()
        if "published" not in {row[1] for row in self.writer.execute("PRAGMA table_info(decisions)")}:
            self.writer.execute("ALTER TABLE decisions ADD COLUMN published INTEGER NOT NULL DEFAULT 0")
            self.writer.commit()
        self.original_versions = set()
        self.observation_rows: list[dict[str, Any]] = []
        self.observation_error = ''
        self.observation_batches = 0

    @contextmanager
    def reader(self):
        connection = sqlite3.connect(self.path.resolve().as_uri()+"?mode=ro", uri=True, timeout=2)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    def observation(self, tick):
        # Receiving a price never waits for compression or an SQLite statement.
        # The existing decision transaction persists every accepted observation.
        if len(self.observation_rows) >= 50000:
            self.observation_error = 'OBSERVATION_PERSISTENCE_CAPACITY_EXCEEDED'
            raise OSError(self.observation_error)
        self.observation_rows.append(dict(tick))

    def imported_bars(self, account, payload):
        blob = packed(payload)
        sha = hashlib.sha256(blob).hexdigest()
        self.writer.execute("INSERT OR IGNORE INTO bars VALUES(?,?,?,?)",
                            (sha, account, payload["timeframe"], blob))

    def decision(self, result, inputs):
        blob = packed(inputs)
        sha = hashlib.sha256(blob).hexdigest()
        self.writer.execute("INSERT OR IGNORE INTO upstream_inputs VALUES(?,?,?)",
                            (sha, result["timestamp_ms"], blob))
        for signal in inputs.get("department_a", {}).get("original_signals", []):
            identity = signal.get("id")
            marker = (identity, signal.get("updated_at_ms"), signal.get("status"))
            if identity and marker not in self.original_versions:
                version = hashlib.sha256(packed(signal)).hexdigest()
                self.writer.execute("INSERT OR IGNORE INTO original_signals VALUES(?,?,?)",
                                    (identity+":"+version, "A", packed(signal)))
                self.original_versions.add(marker)
        for signal in inputs.get("department_b", {}).get("original_signals", []):
            identity = signal.get("signal_id")
            if identity:
                version = hashlib.sha256(packed(signal)).hexdigest()
                self.writer.execute("INSERT OR IGNORE INTO original_signals VALUES(?,?,?)",
                                    (identity+":"+version, "B", packed(signal)))
        if len(self.original_versions) > 10000:
            self.original_versions.clear()
        b = inputs.get("department_b", {}).get("original", {})
        if b.get("signal_id"):
            version = hashlib.sha256(packed(b)).hexdigest()
            self.writer.execute("INSERT OR IGNORE INTO original_signals VALUES(?,?,?)",
                                (b["signal_id"]+":"+version, "B", packed(b)))
        result["input_sha256"] = sha
        tick = result.get("mt5", {})
        self.writer.execute("INSERT OR IGNORE INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
            (result["id"], tick.get("account_id"), tick.get("session_id"), result["timestamp_ms"],
             result["decision"], result.get("regime"), result.get("score", 0), sha, packed(result), int(result.get("published", False))))

    def outcome(self, decision, horizon, outcome):
        self.writer.execute("INSERT OR REPLACE INTO outcomes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (decision["id"], horizon, decision["mt5"]["account_id"], decision["timestamp_ms"],
             outcome["state"], outcome.get("label"), outcome.get("movement"),
             outcome.get("favorable"), outcome.get("adverse"), packed(decision["model_features"]),
             packed(outcome)))

    def signal(self, row):
        blob = packed(row)
        timestamp = row["mapped_at_ms"] if "mapped_at_ms" in row else row["confirmed_at_ms"]
        self.writer.execute('INSERT OR REPLACE INTO independent_signals VALUES(?,?,?)',
                            (row['id'],timestamp,blob))
        self.writer.execute('INSERT OR IGNORE INTO independent_signal_events VALUES(?,?,?,?)',
                            (hashlib.sha256(blob).hexdigest(),row['id'],timestamp,blob))

    def signal_history(self, limit=100, offset=0):
        with self.reader() as connection:
            rows = connection.execute('SELECT payload FROM independent_signals ORDER BY timestamp DESC LIMIT ? OFFSET ?',
                                      (min(limit,500),offset)).fetchall()
        return [{key:value for key,value in unpacked(row[0]).items() if key!='original'} for row in rows]

    def commit(self):
        rows = []
        for tick in self.observation_rows:
            identity = hashlib.sha256(packed({k: tick[k] for k in (
                "account_id", "session_id", "timestamp_ms", "sequence", "tick_ordinal", "bid", "ask"
            )})).hexdigest()
            rows.append((identity, tick["account_id"], tick["session_id"], tick["timestamp_ms"], tick["price"], packed(tick)))
        if rows:
            self.writer.executemany("INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?,?)", rows)
        self.writer.commit()
        if rows:
            self.observation_batches += 1
            self.observation_rows.clear()

    def update_decision(self, result):
        self.writer.execute("UPDATE decisions SET decision=?,payload=?,published=? WHERE id=?",
                            (result["decision"], packed(result), int(result.get("published", False)), result["id"]))

    def history(self, limit=100, offset=0, summary=False):
        with self.reader() as c:
            rows = c.execute("SELECT payload FROM decisions ORDER BY timestamp DESC LIMIT ? OFFSET ?",
                             (min(limit, 500), offset)).fetchall()
        values = [unpacked(r[0]) for r in rows]
        if summary:
            return [{k: value.get(k) for k in ("id", "timestamp_ms", "decision", "early_signal",
                "score", "direction", "regime", "reason", "references", "expires_at_ms", "department_a", "department_b", "published")}
                for value in values]
        return values

    def trace(self, identity):
        with self.reader() as c:
            row = c.execute("SELECT payload,input_sha FROM decisions WHERE id=?", (identity,)).fetchone()
            if row is None:
                return None
            source = c.execute("SELECT payload FROM upstream_inputs WHERE sha=?", (row[1],)).fetchone()
            outcomes = c.execute("SELECT horizon,payload FROM outcomes WHERE decision_id=?", (identity,)).fetchall()
        return {"decision": unpacked(row[0]), "original_department_inputs": unpacked(source[0]),
                "outcomes": {str(r[0]): unpacked(r[1]) for r in outcomes}, "execution_eligible": False}

    def training_rows(self, account, horizon):
        with self.reader() as c:
            return [dict(row) | {"features": unpacked(row["features"])} for row in c.execute(
                "SELECT timestamp,direction,features,payload FROM (SELECT timestamp,direction,features,payload "
                "FROM outcomes WHERE account=? AND horizon=? "
                "AND state IN ('COMPLETE','OBSERVED_UNLABELLED_COSTS') ORDER BY timestamp DESC LIMIT 100000) "
                "ORDER BY timestamp", (account, horizon))]

    def performance(self):
        with self.reader() as c:
            decisions = dict(c.execute("SELECT decision,COUNT(*) FROM decisions GROUP BY decision"))
            publications = dict(c.execute("SELECT decision,COUNT(*) FROM decisions WHERE published=1 GROUP BY decision"))
            total = c.execute("SELECT COUNT(*),AVG(favorable),AVG(adverse) FROM outcomes WHERE state='COMPLETE'").fetchone()
            breakdown = [dict(row) for row in c.execute(
                "SELECT d.regime,d.decision,COUNT(*) observations,AVG(o.move) average_movement "
                "FROM decisions d JOIN outcomes o ON d.id=o.decision_id "
                "WHERE o.state='COMPLETE' AND o.horizon=60 GROUP BY d.regime,d.decision")]
            outcome_rows = [unpacked(row[0]) for row in c.execute(
                "SELECT payload FROM outcomes WHERE state='COMPLETE' ORDER BY timestamp DESC LIMIT 10000")]
            count = c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
            sessions = [dict(row) for row in c.execute(
                "SELECT CAST(timestamp/3600000%24 AS INTEGER) utc_hour,COUNT(*) observations "
                "FROM decisions GROUP BY utc_hour")]
        judged = [o for o in outcome_rows if o.get("forecast_direction") in (-1, 1)]
        confirmed = [o for o in judged if o.get("confirmed")]
        reliability: dict[str, dict[str, Any]] = {"department_a": {}, "department_c": {}}
        calibration: dict[str, dict[str, Any]] = {}
        for outcome in outcome_rows:
            for department, field in (("department_a", "upstream_a_directions"), ("department_c", "agent_directions")):
                if outcome.get("horizon_seconds") != 30:
                    continue
                for key, direction in outcome.get(field, {}).items():
                    if not direction:
                        continue
                    identity = outcome.get("account_id", "")+":"+key
                    values = reliability[department].setdefault(identity, {"samples": 0, "correct": 0})
                    values["samples"] += 1
                    values["correct"] += int(direction == outcome.get("label"))
            calibrated = outcome.get("calibrated_prediction")
            if calibrated:
                key = outcome.get("account_id", "")+":"+str(outcome["horizon_seconds"])
                values = calibration.setdefault(key, {"samples": 0, "correct": 0, "test_accuracy": calibrated["test_accuracy"]})
                values["samples"] += 1
                values["correct"] += int(outcome.get("correct", False))
        for department_counts in reliability.values():
            for values in department_counts.values():
                values["directional_accuracy"] = values["correct"]/values["samples"]
        return {"scope": "SHADOW_PREDICTIONS_ONLY", "actual_trades": 0,
            "decision_counts": decisions, "signal_publication_counts": publications,
            "total_signals": sum(publications.values()),
            "observations_collected": count, "completed_outcomes": total[0],
            "average_favorable_movement": total[1], "average_adverse_movement": total[2],
            "directional_accuracy": mean_bool(judged, "correct"),
            "false_signal_percentage": 100*(1-mean_bool(confirmed, "correct")) if confirmed else None,
            "evaluated_predictions": len(judged), "accuracy_sample_limit": 10000,
            "by_regime_and_category": breakdown, "by_utc_session_hour": sessions,
            "agent_reliability": reliability, "calibration_monitor": calibration}

    def close(self):
        self.commit()
        self.writer.close()


def mean_bool(rows, key):
    return sum(bool(row.get(key)) for row in rows)/len(rows) if rows else None


class BufferedDepartmentCStore:
    """Preserve every accepted audit operation on one separate durable writer.

    Prices and signal mapping never wait for SQLite commits. A capacity or write
    failure is explicit and blocks optional execution rather than dropping data.
    """
    def __init__(self, path):
        self.base = DepartmentCStore(path)
        self.jobs: queue.PriorityQueue[Any] = queue.PriorityQueue(maxsize=8192)
        self.job_sequence = itertools.count()
        self.error = 'DEPARTMENT_C_AUDIT_BACKLOG_PRESENT' if path.with_suffix('.pending-audit.ndjson').exists() else ''
        self.closed = False
        self.persisted = 0
        self.spool_error = ''
        self.thread = threading.Thread(target=self._run,name='department-c-audit-writer',daemon=True)
        self.thread.start()

    def __getattr__(self, name):
        return getattr(self.base,name)

    @property
    def observation_error(self):
        return self.error or self.base.observation_error

    def _put(self, method, *args):
        if self.closed:
            raise OSError('DEPARTMENT_C_AUDIT_CLOSED')
        try:
            priority = {'signal':0,'observation':1,'imported_bars':2,'outcome':2,'decision':3}[method]
            self.jobs.put_nowait((priority,next(self.job_sequence),method,args))
        except queue.Full:
            self.error = 'DEPARTMENT_C_AUDIT_CAPACITY_EXCEEDED'
            raise OSError(self.error) from None

    def observation(self, tick):
        self._put('observation',dict(tick))

    def imported_bars(self, account, payload):
        self._put('imported_bars',account,payload)

    def outcome(self, decision, horizon, outcome):
        self._put('outcome',decision,horizon,outcome)

    def signal(self, row):
        self._put('signal',row)

    def analysis(self, result, inputs):
        self._put('decision',dict(result),inputs)

    def commit(self):
        return  # The independent writer batches and commits without blocking prices.

    def _run(self):
        batch: list[Any] = []
        stopping = False
        while not stopping or batch:
            if not batch:
                job = self.jobs.get()
                if job[2] is None:
                    self.jobs.task_done()
                    break
                batch.append((job[2],job[3]))
                for _ in range(31):
                    try:
                        job = self.jobs.get_nowait()
                    except queue.Empty:
                        break
                    if job[2] is None:
                        self.jobs.task_done()
                        stopping = True
                        break
                    batch.append((job[2],job[3]))
            try:
                observation_count = len(self.base.observation_rows)
                original_versions = set(self.base.original_versions)
                for method,args in batch:
                    getattr(self.base,method)(*args)
                self.base.commit()
            except (sqlite3.Error,OSError,ValueError,TypeError) as error:
                self.base.writer.rollback()
                del self.base.observation_rows[observation_count:]
                self.base.original_versions = original_versions
                self.error = type(error).__name__+': DEPARTMENT_C_AUDIT_WRITE_RETRYING'
                # Retain the batch and retry; never label it durably recorded.
                if self.closed:
                    self._spool(batch)
                    return
                threading.Event().wait(.1)
                continue
            self.persisted += len(batch)
            for _ in batch:
                self.jobs.task_done()
            batch.clear()
            if self.error.endswith('DEPARTMENT_C_AUDIT_WRITE_RETRYING'):
                self.error = ''

    def _spool(self, batch):
        # Preserve accepted operations if the database remains unavailable during
        # shutdown. This file is an audit backlog, never an execution source.
        with self.base.path.with_suffix('.pending-audit.ndjson').open('a',encoding='utf-8') as stream:
            while True:
                for method,args in batch:
                    stream.write(json.dumps({'method':method,'args':args},allow_nan=False)+'\n')
                    self.jobs.task_done()
                batch = []
                try:
                    job = self.jobs.get_nowait()
                except queue.Empty:
                    break
                if job[2] is None:
                    self.jobs.task_done()
                    continue
                batch.append((job[2],job[3]))
            stream.flush()
            os.fsync(stream.fileno())
        self.error = 'DEPARTMENT_C_AUDIT_BACKLOG_SPOOLED'

    def close(self):
        self.closed = True
        self.jobs.put((99,next(self.job_sequence),None,()))
        self.thread.join()
        self.base.close()
