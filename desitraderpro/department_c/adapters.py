"""Read-only copies of the two existing departments; source algorithms are untouched."""
import copy
import math
import time
from queue import Empty

MT5_SOURCES = {"MT5_MQL5_ON_TICK", "MT5_MQL5_TIMER", "MT5_MQL5_COPY_TICKS",
               "MT5_PYTHON_COPY_TICKS", "MT5_POLL_SNAPSHOT"}
FEATURES = ("footprint", "bid_ask_imbalance", "bar_delta", "rolling_cvd", "session_cvd",
            "absorption", "exhaustion", "dom", "iceberg_replenishment", "volume_profile",
            "profile_levels", "market_structure", "multi_factor_signal")
ACTIVE_SCALP_STATES = ("ACTIVE", "TP1_REFERENCE_REACHED", "TP2_REFERENCE_REACHED")


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


class DepartmentAdapters:
    def __init__(self, department_b):
        self.b = department_b
        self.a = department_b.scalping
        self.seen_signals = set()
        self.publication_queue = getattr(department_b, "gold_publications", None)
        # The producers load their durable journals before the adapter is created.
        # These copies recover an interrupted handoff without making old signals live.
        self.pending_publications = [
            (label, row) for label, service in (("A", self.a), ("B", self.b))
            for row in getattr(service, "history", ()) if row.get("symbol") == "XAUUSD"
        ] if self.publication_queue is not None else []

    def published_signals(self):
        if self.publication_queue is not None:
            while True:
                try:
                    self.pending_publications.append(self.publication_queue.get_nowait())
                except Empty:
                    break
        return [self._signal(department, row, True) for department, row in self.pending_publications]

    def acknowledge_publications(self):
        self.pending_publications.clear()

    def _signal(self, department, row, valid, *, include_original=True):
        action = row.get('action')
        targets = row.get('targets', row.get('take_profit_references', []))
        targets = targets if isinstance(targets, (list, tuple)) else []
        quality = row.get('quality')
        timeframe = row.get('timeframe', quality.get('timeframe', 'M1') if isinstance(quality, dict) else 'M1')
        provenance = row.get('provenance')
        source_symbol = row.get('source_symbol', provenance.get('source_symbol') if isinstance(provenance, dict) else None)
        source_id = row.get('id', row.get('signal_id'))
        entry, stop = row.get('entry', row.get('entry_reference')), row.get('stop', row.get('stop_loss_reference'))
        normalized = {'department': department, 'source_id': source_id, 'instrument': row.get('symbol', 'XAUUSD'),
                      'source_version': row.get('signal_version', 1), 'confidence': row.get('confidence'),
                      'strategy': row.get('strategy_agent', 'department_b_order_flow'), 'source_symbol': source_symbol,
                      'action': action, 'timeframe': 'M1' if timeframe == '1m' else timeframe,
                      'valid': bool(valid and action in ('BUY', 'SELL')), 'issued_at_ms': row.get('issued_at_ms'),
                      'expires_at_ms': row.get('expires_at_ms'), 'original_entry': entry, 'original_stop': stop,
                      'original_targets': list(targets), 'original_status': row.get('status')}
        if include_original:
            normalized['original'] = copy.deepcopy(row)
        return normalized

    def signal_events(self):
        """Current prices and validity only; full evidence comes from the publication journal."""
        # The producer hands observations from B to A in this same lock order.
        with self.b._condition:
            with self.a.condition:
                a_rows = [dict(s) for s in self.a.history if s.get('symbol')=='XAUUSD'
                          and s.get('status') in ACTIVE_SCALP_STATES]
                a_latest = self.a.latest.get('XAUUSD', {})
                a_running = self.a.state == 'running' and a_latest.get('ready') is True
                current = dict(self.b.latest.get('symbols', {}).get('XAUUSD', {}))
                b_running = self.b.state == 'running'
        result = [self._signal('A', row, a_running, include_original=False) for row in a_rows]
        if current.get('signal_id'):
            result.append(self._signal('B', current, b_running and current.get('ready') is True,
                                       include_original=False))
        return result

    def _new_signals(self, department, rows):
        values = []
        for row in rows:
            identity = (department, row.get("id") or row.get("signal_id"),
                        row.get("updated_at_ms") or row.get("generated_at_ms"), row.get("status"))
            if identity not in self.seen_signals:
                values.append(dict(row))
                self.seen_signals.add(identity)
        if len(self.seen_signals) > 20000:
            self.seen_signals.clear()
        return values

    def binance_reference(self):
        reference = self.b.gold_market_reference
        if reference is not None:
            return {**reference.model_dump(), "transport": "TERMINAL_EXCHANGE_TRADE"}
        # This object is replaced on arrival and remains unchanged by analysis.
        observation = self.b.gold_market_observation
        if observation is None:
            return {}
        return {"price": observation.last_price, "timestamp_ms": observation.trade_updated_ms,
                "market_source": observation.market_source, "source_symbol": observation.source_symbol,
                "session_id": observation.session_id, "connected": observation.connected,
                "transport": "TERMINAL_ANALYSIS_OBSERVATION"}

    @staticmethod
    def _binance_reference(latest, source):
        provenance = latest.get("provenance", {})
        raw = source.get("observation", source)
        raw = raw if isinstance(raw, dict) else {}
        return {"price": number(raw.get("last_price", latest.get("price"))),
                "timestamp_ms": raw.get("trade_updated_ms") or raw.get("candle_updated_ms")
                                or provenance.get("market_timestamp_ms"),
                "source_symbol": raw.get("source_symbol", provenance.get("source_symbol")),
                "market_source": raw.get("market_source", provenance.get("market_source")),
                "session_id": raw.get("session_id", provenance.get("session_id")),
                "revision": raw.get("revision", provenance.get("revision")),
                "connected": raw.get("connected", latest.get("quality", {}).get("terminal_connected"))}

    def read(self):
        with self.a.condition:
            a = self.a.latest.get("XAUUSD", {})
            a_signals = self._new_signals("A", [s for s in self.a.history if s.get("symbol") == "XAUUSD"])
            a_status = self.a.state
            active = [dict(s) for s in self.a.history if s.get("symbol") == "XAUUSD"
                and s.get("status") in ("ACTIVE", "TP1_REFERENCE_REACHED", "TP2_REFERENCE_REACHED")
                and s.get("expires_at_ms", 0) > int(time.time()*1000)]
        with self.b._condition:
            b = self.b.latest.get("symbols", {}).get("XAUUSD", {})
            b_input = self.b.inputs.get("XAUUSD", {})
            b_status = self.b.state
            b_signals = self._new_signals("B", [s for s in getattr(self.b, "history", [])
                                                if s.get("symbol") == "XAUUSD"])
        # Source workers replace these snapshots. Deep copies for diagnostics
        # stay outside their shared observation and signal publication locks.
        a, b = copy.deepcopy(a), copy.deepcopy(b)
        # Preserve all original findings, prices and expired signals in the audit input.
        # Binance references are never returned as Department C entry/stop/target prices.
        agents = []
        for agent in a.get("agents", []):
            details = agent.get("details", {})
            signal = next((s for s in active if s.get("strategy_agent") == agent.get("key")), {})
            use_active = agent.get("action", "WAIT") == "WAIT" and a.get("ready") and a_status == "running"
            agents.append({"strategy": agent.get("key"), "name": agent.get("label"),
                "direction": signal.get("action", "WAIT") if use_active else agent.get("action", "WAIT"),
                "original_agent_direction": agent.get("action", "WAIT"),
                "direction_origin": "ACTIVE_ORIGINAL_SIGNAL" if use_active and signal else "CURRENT_AGENT_FINDING",
                "evidence_score": signal.get("confidence") if use_active and signal else details.get("confidence"),
                "strength": details.get("strength"),
                "timestamp_ms": a.get("analyzed_at_ms"),
                "entry_reference": signal.get("entry", details.get("entry")), "stop_reference": signal.get("stop", details.get("stop")),
                "target_references": signal.get("targets", [details.get(k) for k in ("tp1", "tp2", "tp3")]),
                "expires_at_ms": signal.get("expires_at_ms", details.get("expires_at_ms")), "market_context": details,
                "active_original_signal": copy.deepcopy(signal),
                "original": agent})

        return {"department_a": {"status": a_status, "normalized_agents": agents,
                    "original": a, "original_signals": copy.deepcopy(a_signals)},
                "department_b": {"status": b_status, "original": b,
                    "original_signals": copy.deepcopy(b_signals),
                    "features": {k: b.get("features", {}).get(k) for k in FEATURES},
                    "additional_features": {k: v for k, v in b.get("features", {}).items()
                                            if k not in FEATURES}},
                "binance": self._binance_reference(b, b_input)}


def mt5_tick(event, mapping, received_ms):
    raw = event.get("payload", {})
    if event.get("kind") != "tick" or raw.get("source") not in MT5_SOURCES:
        return None
    if raw.get("symbol") != mapping.get("symbol") or not mapping.get("available"):
        return None
    bid, ask, last = (number(raw.get(k)) for k in ("bid", "ask", "last"))
    stamp = raw.get("time_msc")
    if not isinstance(stamp, int) or stamp <= 0:
        return None
    valid_quote = bid is not None and ask is not None and 0 < bid < ask
    price = bid if bid and bid > 0 else last if last and last > 0 else ask if ask and ask > 0 else None
    if price is None:
        return None
    return {"account_id": event["account_id"], "session_id": event.get("session_id"),
        "symbol": "XAUUSD", "broker_symbol": raw["symbol"], "source": raw["source"],
        "timestamp_ms": stamp, "received_at_ms": received_ms,
        "broker_time_msc":raw.get('broker_time_msc'),
        "broker_utc_offset_seconds":raw.get('broker_utc_offset_seconds'),
        "arrival_monotonic_ns": event.get('arrival_monotonic_ns'),
        "sequence": raw.get("sequence"), "tick_ordinal": raw.get("tick_ordinal"),
        "price": price, "bid": bid if bid and bid > 0 else None,
        "ask": ask if ask and ask > 0 else None,
        "spread": ask-bid if valid_quote else None, "last": last,
        "midpoint": (bid+ask)/2 if valid_quote else None,
        "price_classification": "ACTUAL_BROKER_BID_CHART_REFERENCE" if bid and bid > 0 else "INDICATIVE_OBSERVED_PRICE",
        "tick_volume": number(raw.get("volume")), "real_volume": number(raw.get("volume_real")),
        "indicative": not valid_quote, "quote_valid": valid_quote,
        "timestamp_basis": "BROKER_NORMALIZED_UTC"}
