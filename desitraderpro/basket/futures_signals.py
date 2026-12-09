"""Binance-only final signals with one-time consumption of both sources."""

import hashlib
import json
import threading

from pydantic import BaseModel, ConfigDict, Field

KEY = "binance_usdm_signal_settings"
SYMBOLS = ("BTCUSDT", "XAUUSDT")


class FuturesSignalSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_seconds: int = Field(60, ge=1, le=300)
    expiry_seconds: int = Field(60, ge=1, le=300)
    enabled: bool = True


def same_publication(current, recorded):
    if current is None:
        return False
    # Department B refreshes its snapshot validity while retaining the original
    # signal ID, prices and issuance time. Keep the first recorded expiry as a cap.
    return {**current, "expires_ms": recorded["expires_ms"]} == recorded


class FuturesSignals:
    def __init__(self, db):
        self.db = db
        self.lock = threading.Lock()
        self.signature = None

    def settings(self):
        return FuturesSignalSettings.model_validate(self.db.setting(KEY, {}))

    def save(self, settings):
        with self.lock:
            value = settings.model_dump()
            self.db.set_setting(KEY, value)
            self.signature = None
            return value

    def update(self, sources, now):
        with self.lock:
            settings = self.settings()
            if not settings.enabled:
                return []
            eligible = {
                row["id"]: row for row in sources if row["issued_ms"] <= now < row["expires_ms"]
            }
            if not eligible:
                return []
            signature = (
                settings.window_seconds,
                settings.expiry_seconds,
                tuple(
                    (key, json.dumps(row, sort_keys=True)) for key, row in sorted(eligible.items())
                ),
            )
            if signature != self.signature:
                self._pair(eligible, settings, now)
                self.signature = signature
            with self.db.read_connection() as c:
                rows = c.execute(
                    "SELECT f.payload,f.source_a,f.source_b,a.payload AS a_payload,b.payload AS b_payload "
                    "FROM binance_usdm_final_signals f "
                    "JOIN binance_usdm_signal_sources a ON a.id=f.source_a "
                    "JOIN binance_usdm_signal_sources b ON b.id=f.source_b "
                    "WHERE f.expires_ms>? ORDER BY f.confirmed_ms DESC,f.id",
                    (now,),
                ).fetchall()
            finals = []
            for row in rows:
                a, b = eligible.get(row["source_a"]), eligible.get(row["source_b"])
                if same_publication(a, json.loads(row["a_payload"])) and same_publication(
                    b, json.loads(row["b_payload"])
                ):
                    final = json.loads(row["payload"])
                    final["expires_ms"] = min(final["expires_ms"], a["expires_ms"], b["expires_ms"])
                    finals.append(final)
            return finals

    def _pair(self, sources, settings, now):
        with self.db.connection(timeout=1) as c:
            c.execute("BEGIN IMMEDIATE")
            for row in sources.values():
                c.execute(
                    "INSERT OR IGNORE INTO binance_usdm_signal_sources VALUES(?,?,?,?,?,?)",
                    (
                        row["id"],
                        row["symbol"],
                        row["source_department"],
                        row["issued_ms"],
                        row["expires_ms"],
                        json.dumps(row),
                    ),
                )
            waiting = c.execute(
                "SELECT id,payload FROM binance_usdm_signal_sources AS s WHERE s.expires_ms>? "
                "AND NOT EXISTS (SELECT 1 FROM binance_usdm_final_signals f WHERE f.source_a=s.id) "
                "AND NOT EXISTS (SELECT 1 FROM binance_usdm_final_signals f WHERE f.source_b=s.id) "
                "ORDER BY s.issued_ms,s.id",
                (now,),
            ).fetchall()
            unpaired = {}
            for row in waiting:
                saved = json.loads(row["payload"])
                current = sources.get(row["id"])
                if same_publication(current, saved):
                    saved["expires_ms"] = min(saved["expires_ms"], current["expires_ms"])
                    unpaired[row["id"]] = saved
            for first_id in tuple(unpaired):
                first = unpaired.get(first_id)
                if first is None:
                    continue
                second = next(
                    (
                        row
                        for row in unpaired.values()
                        if row["source_department"] != first["source_department"]
                        and row["symbol"] == first["symbol"]
                        and row["side"] == first["side"]
                        and abs(row["issued_ms"] - first["issued_ms"])
                        <= settings.window_seconds * 1000
                    ),
                    None,
                )
                if second is None:
                    continue
                a, b = (first, second) if first["source_department"] == "A" else (second, first)
                final = self.finalize(a, b, now, settings.expiry_seconds)
                c.execute(
                    "INSERT INTO binance_usdm_final_signals VALUES(?,?,?,?,?,?,?)",
                    (
                        final["id"],
                        final["symbol"],
                        a["id"],
                        b["id"],
                        now,
                        final["expires_ms"],
                        json.dumps(final),
                    ),
                )
                del unpaired[a["id"]]
                del unpaired[b["id"]]

    @staticmethod
    def finalize(a, b, now, ttl):
        # A deterministic recency rule selects the complete level set.
        levels = a if a["issued_ms"] >= b["issued_ms"] else b
        identity = hashlib.sha256(f"{a['id']}:{b['id']}".encode()).hexdigest()
        return {
            "id": identity,
            "symbol": a["symbol"],
            "side": a["side"],
            "source_department": "AB",
            "source_a": a["original_signal_id"],
            "source_b": b["original_signal_id"],
            "a_issued_ms": a["issued_ms"],
            "b_issued_ms": b["issued_ms"],
            "sync_ms": abs(a["issued_ms"] - b["issued_ms"]),
            "confirmed_ms": now,
            "issued_ms": max(a["issued_ms"], b["issued_ms"]),
            "expires_ms": min(a["expires_ms"], b["expires_ms"], now + ttl * 1000),
            "level_source": levels["source_department"],
            **{key: levels[key] for key in ("anchor", "stop", "target", "targets")},
        }

    def panels(self, signals, now):
        active_by_id = {row["id"]: row for row in signals}
        with self.db.read_connection() as c:
            result = {}
            for symbol in SYMBOLS:
                history = []
                for (saved,) in c.execute(
                    "SELECT payload FROM binance_usdm_final_signals WHERE symbol=? "
                    "ORDER BY confirmed_ms DESC,id LIMIT 30",
                    (symbol,),
                ):
                    row = json.loads(saved)
                    row = dict(active_by_id.get(row["id"], row))
                    row["signal_state"] = (
                        "READY"
                        if row["id"] in active_by_id
                        else "EXPIRED"
                        if row["expires_ms"] <= now
                        else "UNAVAILABLE"
                    )
                    history.append(row)
                result[symbol] = {
                    "active": [row for row in signals if row["symbol"] == symbol],
                    "history": history,
                }
            return result
