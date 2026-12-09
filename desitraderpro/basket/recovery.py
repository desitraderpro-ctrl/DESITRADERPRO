from typing import Any

from ..execution_store import ExecutionBlocked
from ..models import RiskProfile
from .capture import enabled as capture_enabled
from .capture import entry_ledger, mark_ledger
from .live import STRATEGY
from .profit import BasketProfitCalculator


class BasketRecoveryEngine:
    def __init__(self, manager: Any, adapter: Any):
        self.manager, self.adapter = manager, adapter

    def reconcile(self, basket: dict[str, Any]) -> dict[str, Any]:
        from ..mt5_execution import MAGIC, plain

        a, p = self.adapter, basket["payload"]
        magic = p.get("magic", MAGIC)
        commands = self.manager.commands(basket["id"])
        ids = set(p["position_ids"])
        entry_deals: dict[int, dict[str, Any]] = {}
        pending_tickets = set(p["order_tickets"])
        uncertain = False
        filled_layers = 0
        for command in commands:
            uncertain |= command["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING")
            if command["action"] == "ENTRY":
                result = command["result"]
                uncertain |= command["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING")
                if result.get("order"):
                    pending_tickets.add(result["order"])
                raw_evidence = result.get("deal_evidence", [])
                evidence = [raw_evidence] if isinstance(raw_evidence, dict) else list(raw_evidence)
                if result.get("deal"):
                    evidence += [
                        plain(d) for d in a.mt5.history_deals_get(ticket=result["deal"]) or []
                    ]
                if result.get("broker_confirmed") and evidence:
                    filled_layers += 1
                for d in evidence:
                    if d["magic"] != magic or d["symbol"] != basket["symbol"] or d["entry"] != 0:
                        raise ExecutionBlocked("BASKET_DEAL_OWNERSHIP_MISMATCH")
                    ids.add(d["position_id"])
                    entry_deals[d["ticket"]] = d
        all_deals: dict[int, dict[str, Any]] = dict(entry_deals)
        # Position-specific history is independent of the adapter's bounded eight-day window.
        for identifier in ids:
            history = a.mt5.history_deals_get(position=identifier)
            if history is None:
                raise ExecutionBlocked("BASKET_POSITION_HISTORY_UNAVAILABLE")
            for raw in history:
                d = plain(raw)
                if d["position_id"] == identifier and d["type"] in (0, 1):
                    if d["symbol"] != basket["symbol"]:
                        raise ExecutionBlocked("BASKET_POSITION_OWNERSHIP_MISMATCH")
                    all_deals[d["ticket"]] = d
                elif (basket["strategy"] == STRATEGY and d["position_id"] == identifier
                      and d.get("symbol") in (None, "", basket["symbol"])):
                    all_deals[d["ticket"]] = d
        positions = [plain(v) for v in a.positions if v.identifier in ids]
        if any(v["symbol"] != basket["symbol"] or v["magic"] != magic for v in positions):
            raise ExecutionBlocked("BASKET_POSITION_OWNERSHIP_MISMATCH")
        pending = [plain(v) for v in a.orders if v.ticket in pending_tickets]
        p.update(
            position_ids=sorted(ids),
            order_tickets=sorted(pending_tickets),
            deal_tickets=sorted(all_deals),
            positions=positions,
            pending_orders=pending,
            layers=filled_layers,
            broker_confirmed_deals=list(all_deals.values()),
        )
        metrics = BasketProfitCalculator().calculate(
            positions, list(all_deals.values()), p["created_epoch"]
        )
        if capture_enabled(basket) and not uncertain:
            worker = a.baskets.live
            try:
                mode = worker.broker_margin_mode(a.require_identity(persist=False))
                view = {**basket, "payload": {**p, "live_config": worker.capture_config(basket)}}
                deals = list(all_deals.values())
                entries, adjustments = entry_ledger(
                    view, commands, deals, positions, netting=mode == "NETTING",
                )
                profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
                try:
                    tick = a.reduction_quote(basket["symbol"], profile)[1] if positions else None
                    captured = mark_ledger(a.mt5, entries, adjustments, positions, deals, tick,
                                           profile.cost_buffer_per_lot)
                except ExecutionBlocked:
                    captured = None
                if captured is None:
                    captured = dict(entries=list(entries.values()),
                                    realized_net=adjustments + sum(e["realized_net"] for e in entries.values()),
                                    net_pnl=None, floating_net=None)
                captured["margin_mode"] = mode
                p["capture_profit"] = captured
                metrics["realized_pnl"] = captured["realized_net"]
                if captured["net_pnl"] is not None:
                    metrics["net_pnl"] = captured["net_pnl"]
                if p.get("last_error") == p.get("capture_error"):
                    p.pop("last_error", None)
                p.pop("capture_error", None)
            except ExecutionBlocked as exc:
                p.update(capture_error=exc.code, last_error=exc.code)
                p.pop("capture_profit", None)
                self.manager.save(basket, "RECOVERY_REQUIRED")
                return basket
        p["metrics"] = metrics
        p["mfe"], p["mae"] = max(p["mfe"], metrics["net_pnl"]), min(p["mae"], metrics["net_pnl"])
        if uncertain:
            self.manager.save(basket, "RECOVERY_REQUIRED")
            return basket
        if p.get("recovery_hold"):
            self.manager.save(basket, "RECOVERY_REQUIRED")
            return basket
        if basket["state"] == "ENTRY_PENDING" and p.get("entry_complete") is False:
            self.manager.save(basket)
            return basket
        if not positions and not pending:
            # A missing position needs volume-balanced closing deals, not just an empty snapshot.
            balanced = bool(ids) and all(
                sum(
                    float(d["volume"]) * (1 if d["entry"] == 0 else -1)
                    for d in all_deals.values()
                    if d["position_id"] == pid and d["type"] in (0, 1)
                )
                <= 1e-7
                for pid in ids
            )
            queued = any(
                c["state"] in ("QUEUED", "VALIDATING", "SUBMITTING", "PENDING") for c in commands
            )
            if balanced and not queued:
                p["realized_pnl"] = metrics["realized_pnl"]
                self.manager.save(basket, "CLOSED")
            elif ids:
                self.manager.save(basket, "RECOVERY_REQUIRED")
            elif not queued and basket["state"] in ("EXIT_PENDING", "ENTRY_PENDING", "ERROR"):
                p["realized_pnl"] = metrics["realized_pnl"]
                self.manager.save(basket, "CLOSED")
            else:
                self.manager.save(basket)
        elif positions and basket["state"] in (
            "ENTRY_PENDING",
            "LAYER_PENDING",
            "CREATED",
            "ANALYZING",
            "RECOVERY_REQUIRED",
        ):
            if p.get("exit_reason"):
                self.manager.save(basket, "EXIT_PENDING")
                return basket
            self.manager.save(basket, "ACTIVE")
        else:
            self.manager.save(basket)
        return basket
