"""Durable A+B directional consensus followed by independent MT5 pricing."""
import copy
import hashlib
import json
import sqlite3
import time
from queue import Empty, SimpleQueue

from .scalp_plans import broker_conditions, broker_plan, check_broker_plan, passive_limit_price
from .streams import IndependentSignalStreams


def identity(*parts):
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def publication_fields(source):
    return tuple(source.get(key) for key in ("instrument", "source_symbol", "timeframe", "issued_at_ms", "action"))


def latest_sources(eligible):
    latest = {}
    for key, row in eligible.items():
        department = row["department"]
        if department not in latest or row["issued_at_ms"] > eligible[latest[department]]["issued_at_ms"]:
            latest[department] = key
    return latest


WAITING = "WAITING_FOR_A_B"
MISMATCH = "INVALID_DIRECTION_MISMATCH"
AWAITING_BROKER = {"FEED_STALE", "BROKER_SPECIFICATION_PENDING", "WAITING_FOR_MT5_M1_RISK_REFERENCE",
                   "BROKER_QUOTE_IDENTITY_UNAVAILABLE", "PLAN_INCOMPLETE"}


class UnifiedSignalStreams:
    def __init__(self, path, *, on_basket_candidate=None):
        self.on_basket_candidate = on_basket_candidate
        self.observed_agreements = SimpleQueue()
        self.pending_agreements = []
        self.connection = sqlite3.connect(path, check_same_thread=False, timeout=2)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS source_events (
                id TEXT PRIMARY KEY, department TEXT NOT NULL, instrument TEXT NOT NULL,
                side TEXT NOT NULL, arrival INTEGER NOT NULL, expiry INTEGER NOT NULL,
                payload TEXT NOT NULL, pair_id TEXT
            );
            CREATE INDEX IF NOT EXISTS waiting_source
                ON source_events(instrument,side,department,arrival,id) WHERE pair_id IS NULL;
            CREATE INDEX IF NOT EXISTS recent_source
                ON source_events(department,arrival DESC,id);
            CREATE TABLE IF NOT EXISTS pairs (
                id TEXT PRIMARY KEY, a TEXT NOT NULL UNIQUE, b TEXT NOT NULL UNIQUE,
                created INTEGER NOT NULL, expiry INTEGER NOT NULL, state TEXT NOT NULL,
                final TEXT
            );
            CREATE INDEX IF NOT EXISTS pair_expiry ON pairs(expiry);
            CREATE TABLE IF NOT EXISTS pair_assessments (
                pair_id TEXT PRIMARY KEY REFERENCES pairs(id), payload TEXT NOT NULL
            );
        """)
        self.rows = {}
        self.consensus = {"status": WAITING}
        self.source_previews = IndependentSignalStreams()
        self.source_rows: dict[str, list[dict]] = {"A": [], "B": []}
        self.diagnostics: dict[str, list[dict]] = {"pairs": [], "waiting": []}
        self.last_diagnostics_ms = 0
        self.last_pairing_inputs = None
        self.history = []
        self.revision = 0

    def close(self):
        self.connection.close()

    def reset(self):
        self.rows = {}
        self.consensus = {"status": WAITING}
        self.source_previews.reset()
        self.last_diagnostics_ms = 0
        self.last_pairing_inputs = None
        self.revision += 1

    def observe_publication(self, sources, settings):
        """Record live direction agreement at publication, without database or broker work."""
        if not settings.enabled or not settings.ab_pairing_enabled:
            return
        now = int(time.time() * 1000)
        eligible = self._publication_rows(sources, now, live=True)
        latest = latest_sources(eligible)
        a = eligible.get(latest.get("A"), {})
        b_key = latest.get("B")
        b = eligible.get(b_key, {})
        if self._directions_agree(a, b):
            self.observed_agreements.put((now, eligible, b_key, settings.final_signal_lifetime_seconds))

    @staticmethod
    def _directions_agree(a, b):
        return bool(a and b and a["source_symbol"] == b["source_symbol"] and a["action"] == b["action"])

    def update(self, sources, quote, settings, specification=None, now_ms=None, synchronization=None, market=None,
               *, publications=(), read_market=None):
        while True:
            try:
                self.pending_agreements.append(self.observed_agreements.get_nowait())
            except Empty:
                break
        agreements = sorted(self.pending_agreements, key=lambda entry: entry[0])
        source_reader = sources if callable(sources) else None
        sources = source_reader() if source_reader else sources
        now = int(time.time() * 1000) if now_ms is None else now_ms
        eligible = self._publication_rows(sources, now, live=True)
        captured = self._publication_rows(publications, now, live=False)
        latest = latest_sources(eligible)
        a_key, b_key = latest.get("A"), latest.get("B")
        a, b = eligible.get(a_key, {}), eligible.get(b_key, {})
        enabled = settings.enabled and settings.ab_pairing_enabled
        agreed = enabled and self._directions_agree(a, b)
        inputs = ((a_key, b_key), tuple(sorted((key, publication_fields(row)) for key, row in eligible.items()))) if enabled else None
        new_inputs = inputs != self.last_pairing_inputs
        db = self.connection
        wrote_sources = bool(captured or agreements or (new_inputs and eligible and enabled))
        if wrote_sources:
            # Commit the final direction before touching MT5 pricing.
            with db:
                db.execute("BEGIN IMMEDIATE")
                recorded = {key: (row, now) for key, row in captured.items()}
                if new_inputs and enabled:
                    for key, row in eligible.items():
                        recorded.setdefault(key, (row, now))
                for observed_at, rows, _, _ in agreements:
                    for key, row in rows.items():
                        original, first_seen = recorded.get(key, (row, observed_at))
                        recorded[key] = original, min(first_seen, observed_at)
                for key, (row, arrival) in recorded.items():
                    db.execute("INSERT OR IGNORE INTO source_events VALUES(?,?,?,?,?,?,?,NULL)",
                               (key, row["department"], row["instrument"], row["action"], arrival,
                                row["expires_at_ms"], json.dumps(row)))
                for observed_at, rows, observed_b, lifetime in agreements:
                    self._confirm_agreement(db, rows, observed_b, observed_at, lifetime)
                if new_inputs and agreed:
                    confirmed_at = int(time.time() * 1000) if now_ms is None else now
                    self._confirm_agreement(db, eligible, b_key, confirmed_at, settings.final_signal_lifetime_seconds)
            self.pending_agreements.clear()
        self.last_pairing_inputs = inputs
        if source_reader and wrote_sources:
            # Active publications can change while the audit transaction waits.
            active_sources = source_reader()
            now = int(time.time() * 1000) if now_ms is None else now_ms
            eligible = self._publication_rows(active_sources, now, live=True)
            latest = latest_sources(eligible)
            a, b_key = eligible.get(latest.get("A"), {}), latest.get("B")
            b = eligible.get(b_key, {})
            agreed = enabled and self._directions_agree(a, b)
        if read_market:
            quote, specification, market, synchronization = read_market()
        now = int(time.time() * 1000) if now_ms is None else now_ms
        consensus = {"status": WAITING, "department_a": a.get("action"), "department_b": b.get("action"),
                     "symbol": "XAUUSD", "timeframe": "M1"}
        if a and b and a["source_symbol"] == b["source_symbol"] and a["action"] != b["action"]:
            consensus["status"] = MISMATCH
        current = {}
        if agreed:
            with db:
                row = self._price_current_pair(db, b_key, eligible, b, now, quote, settings,
                                               specification or {}, market or {}, synchronization or {})
            if row:
                consensus.update(status=row["consensus_status"], signal_id=row["id"],
                                 expires_at_ms=row["expires_at_ms"])
                current[row["id"]] = row
        if not enabled:
            consensus["status"] = WAITING
        prior = self.rows
        self.rows, self.consensus = current, consensus
        if self.on_basket_candidate and any(
            row["status"] == "LIVE_SIGNALS_AVAILABLE"
            and prior.get(key, {}).get("status") != "LIVE_SIGNALS_AVAILABLE"
            for key, row in current.items()
        ):
            self.on_basket_candidate()

        self.source_previews.update(list(eligible.values()), quote, settings, specification, now_ms=now)
        if (now_ms is not None or now - self.last_diagnostics_ms >= 250 or new_inputs
                or captured or agreements or current.keys() != prior.keys()):
            self.diagnostics = self._monitor(db, eligible, now, latest, consensus["status"])
            self.source_rows = self._source_diagnostics(db, eligible, now)
            self.last_diagnostics_ms = now
            history = []
            for saved in db.execute("SELECT final,expiry,state FROM pairs WHERE final IS NOT NULL ORDER BY created DESC LIMIT 30"):
                row = json.loads(saved["final"])
                if row["id"] in current:
                    continue
                row["expires_at_ms"] = min(saved["expiry"], row["expires_at_ms"])
                expired = row["expires_at_ms"] <= now
                row.setdefault("consensus_status", "FINAL_" + row["action"])
                row.setdefault("confirmed_at_ms", row.get("validated_at_ms") or row["issued_at_ms"])
                row.setdefault("mt5_status", "VALIDATED" if row.get("validated_at_ms") else "NOT_VALIDATED")
                reason = saved["state"]
                if reason == "NOT_VALIDATED":
                    reason = ("SIGNAL_EXPIRED_BEFORE_MT5_VALIDATION" if expired
                              else "SOURCE_INACTIVE_BEFORE_MT5_VALIDATION")
                history.append({**row, "status": "SIGNAL_EXPIRED" if expired else "SOURCE_INACTIVE",
                                "mt5_validation_reason": reason})
            self.history = history
        self.revision += 1

    @staticmethod
    def _publication_rows(sources, now, *, live):
        publications = {}
        for source in sources:
            if not isinstance(source, dict):
                continue
            department, source_id = source.get("department"), source.get("source_id")
            issued, expires = source.get("issued_at_ms"), source.get("expires_at_ms")
            if (department not in ("A", "B") or not isinstance(source_id, str) or not source_id.strip()
                    or source.get("instrument") != "XAUUSD"
                    or source.get("source_symbol") not in ("XAUUSDT", "XAUUSD")
                    or source.get("timeframe") != "M1"
                    or source.get("action") not in ("BUY", "SELL") or type(issued) is not int
                    or type(expires) is not int or not 0 < issued <= now or expires <= issued):
                continue
            if live and (source.get("valid") is not True or expires <= now):
                continue
            key = identity(department, source_id, source.get("source_version") or 1)
            publications.setdefault(key, source)
        return publications

    def _confirm_agreement(self, db, eligible, b_key, now, lifetime):
        if db.execute("SELECT 1 FROM pairs WHERE b=?", (b_key,)).fetchone():
            return
        b = eligible[b_key]
        choices = sorted(
            ((key, row) for key, row in eligible.items() if row["department"] == "A"
             and row["source_symbol"] == b["source_symbol"] and row["action"] == b["action"]),
            key=lambda item: item[1]["issued_at_ms"], reverse=True,
        )
        for key, row in choices:
            if self._confirm(db, key, b_key, row, b, now, lifetime):
                break

    @staticmethod
    def _confirm(db, a_key, b_key, a, b, now, lifetime):
        saved_a = db.execute("SELECT * FROM source_events WHERE id=?", (a_key,)).fetchone()
        saved_b = db.execute("SELECT * FROM source_events WHERE id=?", (b_key,)).fetchone()
        if saved_a["pair_id"] or saved_b["pair_id"]:
            return False
        expiry = min(saved_a["expiry"], saved_b["expiry"], a["expires_at_ms"], b["expires_at_ms"],
                     now + lifetime * 1000)
        if expiry <= now:
            return False
        original_a, original_b = (json.loads(saved["payload"]) for saved in (saved_a, saved_b))
        if any(publication_fields(live) != publication_fields(saved)
               for live, saved in ((a, original_a), (b, original_b))):
            return False
        pair = identity("department-c-pair-v1", a_key, b_key)
        details = {label: {**source, "arrival_at_ms": saved["arrival"]}
                   for label, source, saved in (("A", original_a, saved_a), ("B", original_b, saved_b))}
        row = dict(id=identity("department-c-final-v1", pair), pair_id=pair, source_id=pair,
                   department="C", strategy="A+B_PAIRED", symbol=a["instrument"], action=a["action"],
                   timeframe="M1", valid=True, status="A_B_CONFIRMED", validation="CONFIRMED", reasons=[],
                   consensus_status="FINAL_" + a["action"], mt5_status="NOT_VALIDATED",
                   signal_version=2, source_lineage=details, source_symbol=a["source_symbol"],
                   source_time_difference_ms=abs(a["issued_at_ms"] - b["issued_at_ms"]),
                   issued_at_ms=now, confirmed_at_ms=now, received_at_ms=now, expires_at_ms=expiry,
                   score_gate_used=False, consensus_required=True, a_b_agreement=True)
        db.execute("INSERT INTO pairs VALUES(?,?,?,?,?,'NOT_VALIDATED',?)",
                   (pair, a_key, b_key, now, expiry, json.dumps(row)))
        db.executemany("UPDATE source_events SET pair_id=? WHERE id=?", [(pair, a_key), (pair, b_key)])
        return True

    def _price_current_pair(self, db, b_key, eligible, b, now, quote, settings, spec, market, sync):
        saved = db.execute("SELECT * FROM pairs WHERE b=? AND expiry>?", (b_key, now)).fetchone()
        if not saved or not saved["final"]:
            return None
        a = eligible.get(saved["a"])
        if not a or a["source_symbol"] != b["source_symbol"] or a["action"] != b["action"]:
            return None
        row = json.loads(saved["final"])
        if row.get("signal_version") != 2 or any(
                publication_fields(live) != publication_fields(row["source_lineage"][label])
                for label, live in (("A", a), ("B", b))):
            return None
        expires = min(saved["expiry"], a["expires_at_ms"], b["expires_at_ms"],
                      saved["created"] + settings.final_signal_lifetime_seconds * 1000)
        row["expires_at_ms"] = expires
        if expires <= now:
            db.execute("UPDATE pairs SET expiry=? WHERE id=?", (expires, row["pair_id"]))
            return None

        had_preview = "mt5_price_preview" in row
        try:
            issue, conditions, assessments = self._price(row, quote, spec, settings, market, sync, now)
        except (ArithmeticError, ValueError):
            issue, conditions, assessments = "BROKER_PRICE_CALCULATION_FAILED", {}, {}
        if issue:
            mt5_status = ("NOT_VALIDATED" if issue in AWAITING_BROKER else
                          "EXECUTION_FAILED" if issue == "BROKER_PRICE_CALCULATION_FAILED" else "EXECUTION_REJECTED")
            row.update(status="A_B_CONFIRMED", validation="CONFIRMED", reasons=[issue], mt5_status=mt5_status)
        else:
            row.update(status="LIVE_SIGNALS_AVAILABLE", validation="APPROVED", reasons=[], mt5_status="VALIDATED")
        state = issue or "VALIDATED"
        recorded_preview = not had_preview and "mt5_price_preview" in row
        if state != saved["state"] or expires != saved["expiry"] or recorded_preview:
            db.execute("UPDATE pairs SET expiry=?,state=?,final=? WHERE id=?",
                       (expires, state, json.dumps(row), row["pair_id"]))
            db.execute("INSERT OR REPLACE INTO pair_assessments VALUES(?,?)",
                       (row["pair_id"], json.dumps({"market_conditions": conditions, "plans": assessments,
                                                   "selected_source": row.get("risk_geometry_source")})))
        previous = self.rows.get(row["id"], {})
        for key in ("execution_command_id", "execution_status", "execution_result", "execution_error"):
            if key in previous:
                row[key] = previous[key]
        return row

    @staticmethod
    def synchronization_is_fresh(sync, settings, now):
        observed = sync.get("observed_at_ms")
        return sync.get("available") and isinstance(observed, int) and all(
            isinstance(sync.get(key), (float, int)) and
            -settings.max_clock_lead_ms <= sync[key] + now - observed <= settings.max_feed_age_ms
            for key in ("mt5_age_ms", "binance_age_ms")
        )

    @staticmethod
    def _price(row, quote, spec, settings, market, sync, now):
        issue, conditions = broker_conditions(row["action"], quote, spec, settings, market, now)
        if not conditions:
            return issue, conditions, {}
        if row.get("validated_at_ms"):
            if issue:
                return issue, conditions, {}
            if any(quote.get(key) != row.get(key) for key in ("account_id", "session_id", "broker_symbol")):
                return "BROKER_SESSION_CHANGED", conditions, {}
            conditions["entry_band"] = min(conditions["entry_band"], row["max_entry_deviation_price"])
            result = check_broker_plan(row["references"], conditions)
            return (None if result["reason"] == "VALID_COMPLETE_PLAN" else result["reason"]), conditions, {}

        lineage = row["source_lineage"]
        candidates = sorted(lineage, key=lambda label: lineage[label]["issued_at_ms"], reverse=True)
        assessments = {label: broker_plan(lineage[label], conditions, risk_blocker=issue) for label in candidates}
        selected = next((label for label in candidates if assessments[label]["reason"] == "VALID_COMPLETE_PLAN"), None)
        if selected is None:
            if "mt5_price_preview" not in row:
                # Keep the first broker-derived reference even when this plan never becomes executable.
                priced = [label for label in candidates if "entry" in assessments[label]]
                if priced:
                    label = max(priced, key=lambda candidate: len(assessments[candidate]["targets"]))
                    row["mt5_price_preview"] = {
                        **{key: assessments[label][key] for key in ("entry", "stop", "targets")},
                        "source": "MT5_BROKER_CONSENSUS", "source_department": label,
                        "quote_timestamp_ms": quote["timestamp_ms"], "broker_symbol": quote["broker_symbol"],
                    }
            return issue or assessments[candidates[0]]["reason"], conditions, assessments
        plan = assessments[selected]
        row.update(references={"entry": plan["entry"], "anchor": plan["entry"], "stop": plan["stop"],
                               "targets": plan["targets"], "limit_entry": passive_limit_price(conditions),
                               "source": "MT5_BROKER_CONSENSUS"},
                   risk_geometry_source=selected, validated_at_ms=now, mapped_at_ms=now,
                   account_id=quote["account_id"], session_id=quote["session_id"],
                   broker_symbol=quote["broker_symbol"], quote_timestamp_ms=quote["timestamp_ms"],
                   market_reference=conditions["execution_price"], max_entry_deviation_price=conditions["entry_band"],
                   risk_reward=plan["risk_reward"], validation_reason="BROKER_PLAN_VALIDATED",
                   market_conditions=conditions, synchronized_reference={key: sync.get(key) for key in (
                       "status", "available", "mt5_price", "binance_price", "synchronization_delay_ms")},
                   scalp_constraints={key: conditions[key] for key in (
                       "max_stop_distance", "min_net_rr", "non_spread_cost_price")})
        return None, conditions, assessments

    @staticmethod
    def _monitor(db, eligible, now, latest, consensus_status):
        pairs = [dict(r) for r in db.execute(
            "SELECT p.id,p.created,min(coalesce(json_extract(p.final,'$.expires_at_ms'),p.expiry),p.expiry) AS expiry,"
            "p.state,p.final IS NOT NULL AS confirmed,a.side AS direction,a.arrival AS arrival_a,b.arrival AS arrival_b,"
            "json_extract(a.payload,'$.original_entry') AS entry_a,"
            "json_extract(b.payload,'$.original_entry') AS entry_b,"
            "json_extract(a.payload,'$.original_stop') AS stop_a,"
            "json_extract(b.payload,'$.original_stop') AS stop_b,"
            "json_extract(a.payload,'$.original_targets[0]') AS target_a,"
            "json_extract(b.payload,'$.original_targets[0]') AS target_b,d.payload AS assessment "
            "FROM pairs p JOIN source_events a ON a.id=p.a JOIN source_events b ON b.id=p.b "
            "LEFT JOIN pair_assessments d ON d.pair_id=p.id "
            "ORDER BY p.created DESC,p.id LIMIT 30"
        )]
        waiting = [dict(r) for r in db.execute(
            "SELECT id,department,instrument,side,arrival,expiry FROM source_events "
            "WHERE pair_id IS NULL AND expiry>? ORDER BY arrival DESC LIMIT 30",
            (now,),
        ) if r["id"] in eligible]
        for pair in pairs:
            if pair["assessment"]:
                pair["assessment"] = json.loads(pair["assessment"])
            pair["arrival_difference_ms"] = abs(pair["arrival_a"] - pair["arrival_b"])
            pair["expired"] = pair["expiry"] <= now
        current = set(latest.values())
        for row in waiting:
            row["state"] = ("SUPERSEDED_SOURCE" if row["id"] not in current else
                            "OPPOSING_DIRECTIONS" if consensus_status == MISMATCH else "WAITING_FOR_COUNTERPART")
        return {"pairs": pairs, "waiting": waiting}

    def _source_diagnostics(self, db, eligible, now):
        previews = {(r["department"], r["source_id"], r.get("source_version", 1)): r
                    for r in self.source_previews.rows.values()}
        result = {}
        waiting_states = {row["id"]: row["state"] for row in self.diagnostics.get("waiting", [])}
        for department in ("A", "B"):
            rows = []
            for saved in db.execute(
                "SELECT s.id,s.arrival,s.expiry,s.payload,s.pair_id,p.state,p.expiry AS pair_expiry,"
                "p.final IS NOT NULL AS confirmed FROM source_events s "
                "LEFT JOIN pairs p ON p.id=s.pair_id WHERE s.department=? "
                "ORDER BY s.arrival DESC,json_extract(s.payload,'$.issued_at_ms') DESC,s.id LIMIT 12", (department,)
            ):
                raw = json.loads(saved["payload"])
                preview = previews.get((department, raw["source_id"], raw.get("source_version", 1)), {})
                current = saved["id"] in eligible and now < saved["expiry"]
                references = preview.get("references")
                reasons = preview.get("reasons", ())
                quote_valid = current and bool(references) and "FEED_STALE" not in reasons
                expired = now >= saved["expiry"]
                preview_status = ("SIGNAL_EXPIRED" if expired else
                                  "SOURCE_INACTIVE" if not current else
                                  "WAITING_FOR_MT5_CONNECTION" if not preview.get("account_id") else
                                  "WAITING_FOR_FRESH_MT5_QUOTE" if "FEED_STALE" in reasons else
                                  (reasons[0] if reasons else "PREVIEW_READY") if quote_valid else
                                  "SOURCE_LEVELS_UNAVAILABLE")
                rows.append({
                    "id": saved["id"], "department": department, "strategy": raw.get("strategy"),
                    "source_symbol": raw.get("source_symbol"), "action": raw.get("action"),
                    "issued_at_ms": raw.get("issued_at_ms"), "expires_at_ms": saved["expiry"],
                    "original_entry": raw.get("original_entry"), "original_stop": raw.get("original_stop"),
                    "original_targets": raw.get("original_targets"), "pair_id": saved["pair_id"],
                    "status": "SIGNAL_EXPIRED" if expired else
                    "A_B_CONFIRMED" if saved["confirmed"] and current and now < saved["pair_expiry"] else
                    saved["state"] if saved["pair_id"] else
                    waiting_states.get(saved["id"], "WAITING_FOR_COUNTERPART")
                    if current else "SOURCE_INACTIVE",
                    "mt5_preview": {key: references[key] for key in ("entry", "stop", "targets")} if quote_valid else None,
                    "mt5_preview_status": preview_status,
                })
            result[department] = rows
        return result

    def snapshot(self):
        rows = sorted(self.rows.values(), key=lambda r: r["issued_at_ms"], reverse=True)
        def public(row):
            return {**row, "source_lineage": {
                label: {key: value for key, value in source.items() if key != "original"}
                for label, source in row["source_lineage"].items()
            }}
        return copy.deepcopy({
            "department_a": self.source_rows["A"], "department_b": self.source_rows["B"],
            "confirmed_signals": [public(r) for r in rows],
            "signals": [public(r) for r in rows if r["status"] == "LIVE_SIGNALS_AVAILABLE"],
            "recent_validated": [public(r) for r in (rows + self.history) if r.get("validated_at_ms")][:20],
            "history": [public(r) for r in (rows + self.history)[:100]],
            "consensus": self.consensus, "synchronization_monitor": self.diagnostics, "revision": self.revision,
        })
