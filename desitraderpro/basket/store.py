import builtins
import hashlib
import json
import time
from typing import Any
from uuid import uuid4

from ..db import utc_now
from ..execution_store import ExecutionBlocked, ExecutionStore
from ..models import RiskProfile
from .config import BasketSettings

STATES = {
    "CREATED",
    "ANALYZING",
    "ENTRY_PENDING",
    "ACTIVE",
    "LAYER_PENDING",
    "MANAGING",
    "EXIT_PENDING",
    "PARTIALLY_CLOSED",
    "CLOSED",
    "ERROR",
    "RECOVERY_REQUIRED",
}
CLOSING = {"EXIT_PENDING", "PARTIALLY_CLOSED", "CLOSED", "RECOVERY_REQUIRED", "ERROR"}


class BasketManager:
    def __init__(self, db: Any):
        self.db = db
        self.execution = ExecutionStore(db)

    def settings(self, aid: str) -> BasketSettings:
        return BasketSettings.model_validate(self.db.setting(f"basket_settings:{aid}", {}))

    @staticmethod
    def preflight_key(settings: BasketSettings, profile: RiskProfile) -> str:
        value = {"settings": settings.model_dump(mode="json"),
                 "account_risk": profile.model_dump(mode="json")}
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    def control(self, aid: str) -> dict[str, Any]:
        return {
            "enabled": False,
            "layering_paused": False,
            "generation": -1,
            **self.db.setting(f"basket_control:{aid}", {}),
        }

    def enabled(self, aid: str) -> bool:
        c = self.control(aid)
        return c["enabled"] and c["generation"] == self.execution.control(aid)["generation"]

    def configure(self, aid: str, settings: BasketSettings) -> None:
        account = self.execution.account(aid)
        if not set(settings.symbols) <= set(account["symbols"]):
            raise ExecutionBlocked("SUBSCRIBE_TO_BROKER_SYMBOLS_FIRST")
        self.db.set_setting(f"basket_settings:{aid}", settings.model_dump())
        self.execution.event(aid, "BASKET_CONFIGURATION_UPDATED", settings.model_dump())

    def switch(self, aid: str, enabled: bool) -> None:
        self.execution.account(aid)
        if enabled:
            self.execution.gate(aid, automatic=True)
            if not self.acceptance(aid).get("passed"):
                raise ExecutionBlocked("BASKET_DEMO_ACCEPTANCE_REQUIRED")
        c = self.control(aid)
        c.update(enabled=enabled, generation=self.execution.control(aid)["generation"])
        self.db.set_setting(f"basket_control:{aid}", c)
        self.execution.event(aid, "BASKET_ENGINE_ON" if enabled else "BASKET_ENGINE_OFF")

    def list(self, aid: str) -> list[dict[str, Any]]:
        with self.db.connection() as c:
            rows = c.execute(
                "SELECT * FROM baskets WHERE account_id=? ORDER BY created DESC", (aid,)
            ).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def get(self, aid: str, bid: str) -> dict[str, Any]:
        with self.db.connection() as c:
            row = c.execute(
                "SELECT * FROM baskets WHERE id=? AND account_id=?", (bid, aid)
            ).fetchone()
        if row is None:
            raise ExecutionBlocked("BASKET_NOT_FOUND")
        return {**dict(row), "payload": json.loads(row["payload"])}

    def list_active(self, aid: str, *, paced_only=False, profit_only=False) -> builtins.list[dict[str, Any]]:
        with self.db.read_connection() as c:
            query = "SELECT * FROM baskets WHERE account_id=? AND state!='CLOSED'"
            if paced_only:
                query += (" AND strategy='DEPARTMENT_C' AND state='ENTRY_PENDING'"
                          " AND json_extract(payload,'$.entry_complete')=0 ORDER BY created,id")
            if profit_only:
                query += (" AND strategy='DEPARTMENT_C' AND state IN ('ENTRY_PENDING','ACTIVE','MANAGING')"
                          " AND json_array_length(payload,'$.position_ids')>0")
            return [{**dict(row), "payload": json.loads(row["payload"])}
                    for row in c.execute(query, (aid,))]

    def create(
        self, aid: str, symbol: str, strategy: str, key: str, acceptance: bool = False
    ) -> dict[str, Any]:
        self.execution.account(aid)
        cfg = next((s for s in self.settings(aid).strategies if s.strategy == strategy), None)
        if cfg is None or symbol not in self.settings(aid).symbols:
            raise ExecutionBlocked("BASKET_STRATEGY_OR_SYMBOL_NOT_CONFIGURED")
        if acceptance and self.execution.account(aid)["mode"] != "DEMO":
            raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
        bid = str(uuid4())
        with self.db.connection() as c:
            c.execute("BEGIN IMMEDIATE")
            old = c.execute(
                "SELECT * FROM baskets WHERE account_id=? AND request_key=?", (aid, key)
            ).fetchone()
            if old:
                if old["symbol"] != symbol or old["strategy"] != strategy:
                    raise ExecutionBlocked("IDEMPOTENCY_CONFLICT")
                bid = old["id"]
            else:
                active = c.execute(
                    "SELECT count(*) FROM baskets WHERE account_id=? AND state!='CLOSED'", (aid,)
                ).fetchone()[0]
                if active >= self.settings(aid).max_open_baskets:
                    raise ExecutionBlocked("OPEN_BASKET_LIMIT")
                payload: dict[str, Any] = {
                    "config": cfg.model_dump(),
                    "side": None,
                    "layers": 0,
                    "position_ids": [],
                    "order_tickets": [],
                    "deal_tickets": [],
                    "mfe": 0.0,
                    "mae": 0.0,
                    "last_bar": 0,
                    "last_layer_price": None,
                    "created_epoch": time.time(),
                    "acceptance": acceptance,
                    "metrics": {},
                    "last_decision": {},
                    "exit_reason": None,
                }
                c.execute(
                    "INSERT INTO baskets VALUES(?,?,?,?,?,?,?,?)",
                    (bid, aid, symbol, strategy, "CREATED", json.dumps(payload), utc_now(), key),
                )
        self.execution.event(aid, "BASKET_CREATED", {"basket_id": bid, "symbol": symbol})
        return self.get(aid, bid)

    def save(self, basket: dict[str, Any], state: str | None = None) -> None:
        state = state or basket["state"]
        if state not in STATES:
            raise ValueError("Unknown basket state")
        with self.db.connection() as c:
            # Exit intent set by the API wins over a stale worker entry decision.
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT state,payload FROM baskets WHERE id=?", (basket["id"],)
            ).fetchone()
            old = row["state"]
            if old == "CLOSED":
                basket["state"] = old
                return
            if old in ("EXIT_PENDING", "PARTIALLY_CLOSED") and state not in CLOSING:
                state = old
                basket["payload"]["exit_reason"] = json.loads(row["payload"])["exit_reason"]
            c.execute(
                "UPDATE baskets SET payload=?,state=? WHERE id=? AND account_id=?",
                (json.dumps(basket["payload"]), state, basket["id"], basket["account_id"]),
            )
        if state != basket["state"]:
            self.execution.event(
                basket["account_id"], "BASKET_STATE", {"basket_id": basket["id"], "state": state}
            )
        basket["state"] = state

    def commands(self, bid: str) -> builtins.list[dict[str, Any]]:
        with self.db.read_connection() as c:
            return [{**dict(row), "payload": json.loads(row["payload"]), "result": json.loads(row["result"])}
                    for row in c.execute(
                        "SELECT e.* FROM basket_commands b JOIN execution_commands e ON e.id=b.command_id "
                        "WHERE b.basket_id=? ORDER BY b.rowid", (bid,)
                    )]

    def request_close(self, aid: str, bid: str, reason: str = "OPERATOR_CLOSE") -> None:
        b = self.get(aid, bid)
        if b["state"] == "CLOSED":
            return
        b["payload"]["exit_reason"] = reason
        self.save(b, "EXIT_PENDING")

    def summary(self, aid: str) -> dict[str, Any]:
        baskets = self.list(aid)
        closed = [b for b in baskets if b["state"] == "CLOSED"]
        pnls = [b["payload"].get("realized_pnl", 0) for b in closed]
        wins, losses = sum(p > 0 for p in pnls), sum(p < 0 for p in pnls)
        c = self.control(aid)
        return {
            "baskets": baskets,
            "settings": self.settings(aid).model_dump(),
            "control": {
                **c,
                "operational": self.enabled(aid) and self.execution.status(aid)["auto_operational"],
            },
            "acceptance": self.acceptance(aid),
            "readiness": self.readiness(aid),
            "analysis": self.db.setting(f"basket_analysis:{aid}", {}),
            "overview": {
                "active": len(baskets) - len(closed),
                "closed": len(closed),
                "winning": wins,
                "losing": losses,
                "win_rate": wins / len(closed) * 100 if closed else None,
                "realized": sum(pnls),
                "floating": sum(
                    b["payload"].get("metrics", {}).get("net_pnl", 0)
                    for b in baskets
                    if b["state"] != "CLOSED"
                ),
            },
        }

    def readiness(self, aid: str, symbol: str | None = None, strategy: str | None = None) -> dict[str, Any]:
        account = self.execution.account(aid)
        execution = self.execution.status(aid)
        profile = RiskProfile.model_validate(account["risk"])
        settings = self.settings(aid)
        preflight = self.db.setting(f"basket_preflight:{aid}", {})
        fresh = (time.time() - preflight.get("checked_epoch", 0) <= 10
                 and preflight.get("configuration_key") == self.preflight_key(settings, profile))
        checks: builtins.list[dict[str, Any]] = [
            {"id": "demo", "label": "Demo account selected", "passed": account["mode"] == "DEMO"},
            {"id": "bridge", "label": "Fresh broker identity and trading permissions", "passed": bool(execution["verification"].get("operational")) and time.time() - execution["verification"].get("checked_epoch", 0) <= 10},
            {"id": "authorization", "label": "Account execution authorized", "passed": bool(execution["authorized"])},
            {"id": "ordinary_acceptance", "label": "Ordinary broker demo test passed", "passed": bool(execution["broker_acceptance"])},
            {"id": "kill", "label": "Emergency stop inactive", "passed": not self.db.setting("kill_switch", False)},
            {"id": "hedging", "label": "Broker hedging mode confirmed", "passed": fresh and bool(preflight.get("hedging_account"))},
            {"id": "positions", "label": "Account permits two positions per symbol", "passed": profile.max_positions >= 2 and profile.max_per_symbol >= 2},
        ]
        setups: builtins.list[dict[str, Any]] = []
        for name in settings.symbols:
            for cfg in settings.strategies:
                quote = dict(preflight.get("symbols", {}).get(name, {})) if fresh else {}
                reasons = list(quote.get("reasons", []))
                if quote.get("spread_points", float("inf")) > cfg.max_spread_points + 1e-6:
                    reasons.append("BASKET_SPREAD_LIMIT")
                quote.update(strategy_spread_cap_points=cfg.max_spread_points,
                             effective_spread_cap_points=min(profile.max_spread_points, cfg.max_spread_points),
                             reasons=reasons,
                             eligible=fresh and bool(quote.get("eligible")) and not reasons)
                selected_checks = checks + [
                    {"id": "configuration", "label": "Selected symbol and two-layer strategy configured", "passed": cfg.max_layers >= 2 and (cfg.sizing != "FIXED" or cfg.max_lots + 1e-8 >= cfg.lot * 2)},
                    {"id": "quotes", "label": "Fresh quote within account and strategy spread limits", "passed": quote["eligible"]},
                ]
                details = preflight.get("test_setups", {}).get(name, {}).get(cfg.strategy, {}) if fresh else {}
                selected_checks += [
                    {"id": "market_history", "label": "Fresh closed M5 history available", "passed": bool(details.get("history_ready"))},
                    {"id": "strategy_signal", "label": "Valid initial strategy signal confirmed", "passed": bool(details.get("signal_ready"))},
                    {"id": "test_volume", "label": "Two broker-sized layers fit the lot caps", "passed": bool(details.get("volume_ready"))},
                    {"id": "test_risk", "label": "Two-layer protective stop risk fits the budget", "passed": bool(details.get("risk_ready"))},
                    {"id": "test_margin", "label": "Margin available for both demo layers", "passed": bool(details.get("margin_ready"))},
                    {"id": "test_capacity", "label": "Two free broker position slots available", "passed": bool(details.get("position_capacity_ready"))},
                ]
                setups.append({"symbol": name, "strategy": cfg.strategy, "quote": quote,
                               "checks": selected_checks, "entry_plan": details,
                               "can_test": all(c["passed"] for c in selected_checks)})
        selected = next((s for s in setups if (symbol is None or s["symbol"] == symbol)
                         and (strategy is None or s["strategy"] == strategy)), None)
        if selected:
            checks = selected["checks"]
        else:
            checks += [{"id": "configuration", "label": "Selected symbol and two-layer strategy configured", "passed": False},
                       {"id": "quotes", "label": "Fresh quote within account and strategy spread limits", "passed": False}]
        engine_checks = [dict(c) for c in checks if c["id"] in {"bridge", "authorization", "ordinary_acceptance", "kill"}]
        engine_checks += [
            {"id": "basket_acceptance", "label": "Two broker-confirmed layers and liquidation verified", "passed": bool(self.acceptance(aid).get("passed"))},
            {"id": "auto", "label": "Account Auto Bot ON", "passed": bool(execution["auto_enabled"])},
            {"id": "pause", "label": "Global trading resumed", "passed": not self.db.setting("paused", True)},
        ]
        try:
            self.execution.gate(aid, automatic=True)
            can_start = bool(self.acceptance(aid).get("passed"))
        except ExecutionBlocked:
            can_start = False
        tests = [b for b in self.list(aid) if b["payload"].get("acceptance")]
        latest = tests[0] if tests else None
        return {"can_test": all(c["passed"] for c in checks), "checks": checks, "setups": setups,
                "selected_symbol": selected["symbol"] if selected else symbol,
                "selected_strategy": selected["strategy"] if selected else strategy,
                "broker_preflight": preflight if fresh else {}, "preflight_fresh": fresh,
                "can_start": can_start, "engine_checks": engine_checks,
                "test": {"basket_id": latest["id"], "state": latest["state"], "layers": latest["payload"]["layers"],
                         "reasons": latest["payload"].get("last_decision", {}).get("reasons", []),
                         "last_error": latest["payload"].get("last_error")} if latest else None,
                "last_block": self.db.setting(f"basket_last_block:{aid}", {})}

    def acceptance(self, aid: str) -> dict[str, Any]:
        broker = self.execution.control(aid)["verification"].get("identity", {}).get("broker", "")
        return self.db.setting(f"basket_acceptance_v1:{broker}", {})
