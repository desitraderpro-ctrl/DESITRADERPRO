import logging
import math
import time
from typing import Any

from ..execution_store import ExecutionBlocked
from ..models import Bar, RiskProfile
from .analysis import AIDecisionEngine, MarketConditionAnalyzer
from .capture import enabled as capture_enabled
from .config import BasketConfig
from .exit import DynamicBasketExitEngine, PositionLayeringEngine
from .live import STRATEGY, LiveBasketWorker
from .planning import entry_parameters
from .recovery import BasketRecoveryEngine
from .risk import BasketRiskManager
from .store import CLOSING, BasketManager

log = logging.getLogger(__name__)


class MT5BasketExecutionAdapter:
    """Uses the existing adapter, authorization barrier and idempotent command journal."""

    def __init__(self, manager: BasketManager, adapter: Any):
        self.manager, self.adapter = manager, adapter

    def send(
        self, basket: dict[str, Any], action: str, payload: dict[str, Any], key: str
    ) -> dict[str, Any]:
        rid, _ = self.adapter.store.submit(
            self.adapter.aid, action, {**payload, "basket_id": basket["id"],
                                       **({"basket_live": True} if basket["strategy"] in (STRATEGY, "DEPARTMENT_AB") else {})}, key
        )
        return self.adapter.execute(rid)

    def validate_ownership(self, payload: dict[str, Any], action: str) -> None:
        from ..mt5_execution import MAGIC

        b = self.manager.get(self.adapter.aid, payload["basket_id"])
        if b["strategy"] == STRATEGY and b["payload"].get("account_mode", "LIVE") != self.adapter.config["mode"]:
            raise ExecutionBlocked("BASKET_ACCOUNT_MODE_MISMATCH")
        if action == "ENTRY":
            return
        source = self.adapter.orders if action == "CANCEL" else self.adapter.positions
        target = next((v for v in source if v.ticket == payload["ticket"]), None)
        if target is None:
            raise ExecutionBlocked("BROKER_TICKET_NOT_FOUND")
        owns = (
            target.ticket in b["payload"]["order_tickets"]
            if action == "CANCEL"
            else target.identifier in b["payload"]["position_ids"]
        )
        if not owns or target.magic != b["payload"].get("magic", MAGIC) or target.symbol != b["symbol"]:
            raise ExecutionBlocked("BASKET_POSITION_OWNERSHIP_MISMATCH")
        if action != "CANCEL" and capture_enabled(b):
            live = self.adapter.baskets.live
            account = self.adapter.require_identity(persist=False)
            if live.broker_margin_mode(account) == "NETTING":
                _, _, positions, _ = live.capture_data(b, self.manager.commands(b["id"]), netting=True)
                if not any(p["ticket"] == target.ticket and p["volume"] == target.volume for p in positions):
                    raise ExecutionBlocked("BROKER_POSITION_CHANGED")


class BasketService:
    def __init__(self, adapter: Any):
        self.adapter = adapter
        self.manager = BasketManager(adapter.db)
        self.execution = MT5BasketExecutionAdapter(self.manager, adapter)
        self.recovery = BasketRecoveryEngine(self.manager, adapter)
        self.live = LiveBasketWorker(adapter, self.manager)
        self.risk = BasketRiskManager(self.manager, adapter)
        self.analyzer = MarketConditionAnalyzer()
        self.decisions = AIDecisionEngine()
        self.layering = PositionLayeringEngine()
        self.exits = DynamicBasketExitEngine()
        self.markets: dict[str, dict[str, Any]] = {}
        self.next_paced_poll = 0.0

    def on_profit_tick(self):
        baskets = self.manager.list_active(self.adapter.aid, profit_only=True)
        if baskets:
            self.live.monitor_micro_profit(baskets, self)

    def preflight(self) -> dict[str, Any]:
        """Read-only broker checks. Never creates a basket or submits an order."""
        a = self.adapter
        verification = a.verify(persist=False)
        account = a.mt5.account_info()
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        settings = self.manager.settings(a.aid)
        symbols = settings.symbols or a.store.account(a.aid)["symbols"]
        checks: dict[str, Any] = {}
        setups: dict[str, Any] = {}
        for symbol in symbols:
            spec, tick = a.mt5.symbol_info(symbol), a.mt5.symbol_info_tick(symbol)
            item: dict[str, Any] = {"eligible": False, "reasons": []}
            if (
                spec is None
                or tick is None
                or any(not math.isfinite(float(v)) for v in (spec.point, tick.bid, tick.ask))
                or spec.point <= 0
                or tick.bid <= 0
                or tick.ask < tick.bid
            ):
                item["reasons"].append("BROKER_QUOTE_UNAVAILABLE")
            elif a.clock.offset is None:
                item["reasons"].append("UTC_CLOCK_CALIBRATION_REQUIRED")
            else:
                age = time.time() * 1000 - (tick.time_msc - a.clock.offset * 1000)
                spread = (tick.ask - tick.bid) / spec.point
                item.update(
                    quote_age_ms=round(age, 1),
                    spread_points=round(spread, 2),
                    spread_cap_points=profile.max_spread_points,
                    max_quote_age_ms=profile.max_quote_age_ms,
                )
                if age < -1000 or age > profile.max_quote_age_ms:
                    item["reasons"].append("STALE_QUOTE")
                if spread > profile.max_spread_points + 1e-6:
                    item["reasons"].append("SPREAD_LIMIT")
                item["eligible"] = not item["reasons"]
            checks[symbol] = item
            cached = self.markets.get(symbol)
            rates_reader = getattr(a.mt5, "copy_rates_from_pos", None)
            if (item.get("quote_age_ms") is not None and spec is not None
                    and tick is not None and a.clock.offset is not None
                    and (not cached or time.time() - (cached.get("as_of", 0) + 300) > 600)
                    and callable(rates_reader)):
                raw = rates_reader(symbol, a.mt5.TIMEFRAME_M5, 1, 300)
                bars = [Bar.model_validate({"time": int(b["time"]) - a.clock.offset,
                            "open": float(b["open"]), "high": float(b["high"]),
                            "low": float(b["low"]), "close": float(b["close"]),
                            "tick_volume": int(b["tick_volume"])}) for b in raw
                        if int(b["time"]) - a.clock.offset + 300 <= time.time()] if raw is not None else []
                if len(bars) >= 220:
                    self.markets[symbol] = self.analyzer.analyze(
                        bars, (tick.ask - tick.bid) / spec.point, profile.max_spread_points)
            setups[symbol] = {
                cfg.strategy: self.test_setup(symbol, cfg, account, profile, spec, tick)
                for cfg in settings.strategies
            }
        result = {
            "source": "MT5_BROKER",
            "checked_epoch": time.time(),
            "verification_operational": verification["operational"],
            "verification_errors": verification["errors"],
            "hedging_account": bool(account and getattr(account, "margin_mode", None) == 2),
            "symbols": checks,
            "test_setups": setups,
            "configuration_key": self.manager.preflight_key(settings, profile),
        }
        a.db.set_setting(f"basket_preflight:{a.aid}", result)
        return result

    def test_setup(self, symbol: str, cfg: BasketConfig, account: Any,
                   profile: RiskProfile, spec: Any, tick: Any) -> dict[str, Any]:
        """Reject an impossible initial setup without creating a cycle or an order."""
        market = self.markets.get(symbol)
        history = bool(market and market.get("atr", 0) > 0
                       and 0 <= time.time() - (market["as_of"] + 300) <= 600)
        result: dict[str, Any] = {
            "history_ready": history, "signal_ready": False, "volume_ready": False,
            "risk_ready": False, "margin_ready": False, "position_capacity_ready": False,
            "reasons": [],
        }
        if not history or account is None or spec is None or tick is None:
            result["reasons"] = ["BASKET_DEMO_MARKET_HISTORY_REQUIRED"]
            return result
        assert market is not None
        decision = self.decisions.decide(market, cfg.strategy)
        result.update(signal_ready=bool(decision["allowed"]), regime=market["regime"],
                      signal_reasons=decision["reasons"])
        side = decision.get("side", "BUY")
        price = tick.ask if side == "BUY" else tick.bid
        try:
            planned = entry_parameters(self.adapter.mt5, spec, tick, account, cfg, market,
                                       side, price, cfg.max_lots,
                                       float(profile.cost_buffer_per_lot))
            entry, sl, _ = self.adapter.levels(spec, tick, 0 if side == "BUY" else 1,
                                             price, planned["stop_loss"], planned["take_profit"])
            volume = planned["volume"]
            loss = self.adapter.mt5.order_calc_profit(0 if side == "BUY" else 1, symbol,
                                                      volume, entry, sl)
            slip = self.adapter.mt5.order_calc_profit(0 if side == "BUY" else 1, symbol,
                                                      volume, entry, entry - spec.point
                                                      * profile.max_slippage_points)
            margin = self.adapter.mt5.order_calc_margin(0 if side == "BUY" else 1,
                                                       symbol, volume, entry)
            if any(v is None or not math.isfinite(float(v)) for v in (loss, slip, margin)):
                raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
            if float(loss) >= 0 or float(margin) <= 0:
                raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
            positions, orders = self.adapter.mt5.positions_get(), self.adapter.mt5.orders_get()
            if positions is None or orders is None:
                raise ExecutionBlocked("BROKER_EXPOSURE_UNAVAILABLE")
            exposure = list(positions) + list(orders)
            def lots(p):
                return float(p.volume if hasattr(p, "volume") else p.volume_current)
            total_lots = sum(lots(p) for p in exposure)
            symbol_lots = sum(lots(p) for p in exposure if p.symbol == symbol)
            capital = min(account.equity, account.balance)
            budget = min(cfg.max_loss_cash, capital
                         * min(cfg.risk_percent, float(profile.risk_percent)) / 100)
            stop_risk = 2 * (max(0, -float(loss)) + abs(float(slip))
                             + volume * float(profile.cost_buffer_per_lot))
            result.update(
                planned_volume=volume, two_layer_stop_risk=round(stop_risk, 6),
                basket_risk_budget=round(budget, 6), two_layer_margin=round(2 * float(margin), 6),
                volume_ready=(spec.volume_min <= volume <= min(spec.volume_max, float(profile.lot_cap))
                              and 2 * volume <= cfg.max_lots + 1e-8
                              and total_lots + 2 * volume <= float(profile.account_lot_cap) + 1e-8
                              and symbol_lots + 2 * volume <= float(profile.symbol_lot_cap) + 1e-8),
                risk_ready=stop_risk <= budget + 1e-7,
                margin_ready=(float(margin) > 0 and account.margin_free - 2 * float(margin)
                              >= account.equity * float(profile.min_free_margin_percent) / 100),
                position_capacity_ready=(len(exposure) + 2 <= profile.max_positions
                                         and sum(p.symbol == symbol for p in exposure) + 2
                                         <= profile.max_per_symbol),
            )
        except (ExecutionBlocked, ValueError, ZeroDivisionError) as exc:
            result["reasons"].append(str(exc))
        return result

    def validate_entry(self, payload: dict[str, Any], request: dict[str, Any]) -> None:
        if payload.get("basket_live"):
            self.live.validate_entry(payload, request)
            return
        if self.adapter.config["mode"] == "LIVE":
            raise ExecutionBlocked("MT5_BASKET_DEPARTMENT_C_XAUUSD_ONLY")
        b = self.manager.get(self.adapter.aid, payload["basket_id"])
        self.risk.validate(b, request)

    def validate_modification(self, payload: dict[str, Any], request: dict[str, Any]) -> None:
        a = self.adapter
        if payload.get("basket_live"):
            target = next((v for v in a.positions if v.ticket == payload["ticket"]), None)
            if payload.get("pair_position_modify"):
                if target is None or not target.sl or (
                    request["sl"] < target.sl if target.type == 0 else request["sl"] > target.sl
                ):
                    raise ExecutionBlocked("PAIR_STOP_MUST_NOT_WEAKEN")
                return
            if target is None or not target.sl or not (
                request["sl"] > target.sl if target.type == 0 else request["sl"] < target.sl
            ) or request["tp"] != target.tp:
                raise ExecutionBlocked("TRAILING_STOP_MUST_TIGHTEN")
            return
        b = self.manager.get(a.aid, payload["basket_id"])
        cfg = BasketConfig.model_validate(b["payload"]["config"])
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        account = a.mt5.account_info()
        risk = 0.0
        for position in a.positions:
            if position.identifier not in b["payload"]["position_ids"]:
                continue
            stop = request["sl"] if position.ticket == payload["ticket"] else position.sl
            loss = a.mt5.order_calc_profit(
                position.type, position.symbol, position.volume, position.price_open, stop
            )
            if loss is None:
                raise ExecutionBlocked("BASKET_RISK_CALCULATION_UNAVAILABLE")
            risk += max(0, -loss) + position.volume * float(profile.cost_buffer_per_lot)
        limit = min(
            cfg.max_loss_cash,
            min(account.equity, account.balance)
            * min(cfg.risk_percent, float(profile.risk_percent))
            / 100,
        )
        if risk + max(0, -b["payload"].get("metrics", {}).get("realized_pnl", 0)) > limit + 1e-7:
            raise ExecutionBlocked("BASKET_STOP_MODIFICATION_BUDGET")

    def entry(
        self,
        basket: dict[str, Any],
        market: dict[str, Any],
        decision: dict[str, Any],
        order_type: str = "MARKET",
        pending_price: float | None = None,
    ) -> dict[str, Any]:
        a, p = self.adapter, basket["payload"]
        if not decision["allowed"] or basket["state"] in CLOSING:
            raise ExecutionBlocked("BASKET_DECISION_BLOCKED")
        a.require_identity()
        a.reconcile()
        profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
        spec, tick = a.quote(basket["symbol"], profile)
        cfg = BasketConfig.model_validate(p["config"])
        if (tick.ask - tick.bid) / spec.point > cfg.max_spread_points + 1e-6:
            raise ExecutionBlocked("BASKET_SPREAD_LIMIT")
        direction = p["side"] or decision["side"]
        a.require_micro_confirmation(basket["symbol"], direction)
        price = (
            pending_price
            if order_type != "MARKET"
            else tick.ask
            if direction == "BUY"
            else tick.bid
        )
        if price is None:
            raise ExecutionBlocked("PENDING_PRICE_REQUIRED")
        planned = entry_parameters(a.mt5, spec, tick, a.mt5.account_info(), cfg, market,
                                   direction, price,
                                   cfg.max_lots - p["metrics"].get("total_lots", 0),
                                   float(profile.cost_buffer_per_lot))
        p.update(side=direction, last_decision=decision)
        self.manager.save(basket, "LAYER_PENDING" if p["layers"] else "ENTRY_PENDING")
        payload = {
            "symbol": basket["symbol"],
            "side": direction,
            "order_type": order_type,
            **planned,
            "automatic": not p.get("acceptance", False),
        }
        if pending_price is not None:
            payload["price"] = pending_price
        key = f"basket:{basket['id']}:bar:{market['as_of']}:entry"
        result = self.execution.send(basket, "ENTRY", payload, key)
        if result["result"].get("broker_confirmed"):
            p["last_layer_price"] = result["result"].get("price", price)
        elif result["state"] == "REJECTED":
            p["last_error"] = result["result"].get("reason")
            self.manager.save(basket, "ERROR" if not p["layers"] else "ACTIVE")
        self.manager.save(basket)
        return result

    def on_bars(self, payload: dict[str, Any]) -> None:
        a = self.adapter
        if payload.get("timeframe") != "M5" or payload.get("time_basis") != "UTC":
            return
        bars = [
            Bar.model_validate({k: v for k, v in b.items() if k in Bar.model_fields})
            for b in payload["bars"]
            if b.get("closed", True) and b["time"] + 300 <= time.time()
        ]
        if not bars or time.time() - (bars[-1].time + 300) > 600:
            return
        symbol = payload["symbol"]
        settings = self.manager.settings(a.aid)
        if symbol not in settings.symbols:
            return
        try:
            profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
            spec, tick = a.quote(symbol, profile)
            market = self.analyzer.analyze(
                bars, (tick.ask - tick.bid) / spec.point, profile.max_spread_points
            )
            self.markets[symbol] = market
            analyses = a.db.setting(f"basket_analysis:{a.aid}", {})
            analyses[symbol] = {**market, "checked_epoch": time.time()}
            a.db.set_setting(f"basket_analysis:{a.aid}", analyses)
            current = [
                b
                for b in self.manager.list(a.aid)
                if b["symbol"] == symbol and b["state"] != "CLOSED" and b["strategy"] != STRATEGY
            ]
            if self.manager.enabled(a.aid):
                for cfg in settings.strategies:
                    if not any(b["strategy"] == cfg.strategy for b in current):
                        decision = self.decisions.decide(market, cfg.strategy)
                        if decision["allowed"]:
                            a.require_micro_confirmation(symbol, decision["side"])
                            b = self.manager.create(
                                a.aid,
                                symbol,
                                cfg.strategy,
                                f"auto:{symbol}:{cfg.strategy}:{bars[-1].time}",
                            )
                            current.append(b)
            for b in current:
                if b["state"] in CLOSING or b["payload"]["last_bar"] == bars[-1].time:
                    continue
                if not self.manager.enabled(a.aid) and not b["payload"].get("acceptance"):
                    continue
                p = b["payload"]
                p["last_bar"] = bars[-1].time
                decision = self.decisions.decide(
                    market, b["strategy"], p["side"], bool(p["layers"])
                )
                p["last_decision"] = decision
                if not p["layers"]:
                    self.manager.save(b, "ANALYZING")
                else:
                    price = tick.ask if p["side"] == "BUY" else tick.bid
                    allowed, reason = self.layering.allowed(
                        b, market, price, self.manager.control(a.aid)["layering_paused"]
                    )
                    decision["allowed"] &= allowed
                    if not allowed:
                        decision["reasons"].append(reason)
                self.manager.save(b)
                if decision["allowed"] and not p.get("pending_orders"):
                    self.entry(b, market, decision)
        except (ExecutionBlocked, ValueError) as exc:
            log.info(
                "basket_analysis_blocked",
                extra={"account_id": a.aid, "symbol": symbol, "reason": str(exc)},
            )
            a.db.set_setting(f"basket_last_block:{a.aid}", {"symbol": symbol, "reason": str(exc)})

    def close(self, basket: dict[str, Any], cancel_only: bool = False) -> None:
        # Broker snapshots are refreshed by the worker before this turn.
        commands = self.manager.commands(basket["id"])
        if any(c["state"] in ("UNKNOWN", "SUBMITTING", "VALIDATING") for c in commands):
            self.manager.save(basket, "RECOVERY_REQUIRED")
            return
        exhausted = False
        for kind, positions in (
            ("CANCEL", basket["payload"].get("pending_orders", [])),
            ("CLOSE", [] if cancel_only else basket["payload"].get("positions", [])),
        ):
            for position in positions:
                ticket = position["ticket"]
                prior = [
                    c
                    for c in commands
                    if c["action"] == kind and c["payload"].get("ticket") == ticket
                ]
                if len(prior) >= 3 and all(c["state"] == "REJECTED" for c in prior[-3:]):
                    basket["payload"].update(
                        recovery_hold=True, last_error="BASKET_CLOSE_REJECTED_THREE_TIMES"
                    )
                    if basket["strategy"] == STRATEGY:
                        exhausted = True
                        continue
                    self.manager.save(basket, "RECOVERY_REQUIRED")
                    return
                # Rejected or partial closes may be retried on a later worker turn. UNKNOWN never is.
                if prior and prior[-1]["state"] in (
                    "QUEUED",
                    "SUBMITTING",
                    "UNKNOWN",
                    "VALIDATING",
                    "PENDING",
                ):
                    continue
                if kind == "CLOSE" and prior and prior[-1]["state"] in ("PARTIALLY_FILLED", "RECONCILED"):
                    last = prior[-1]["result"]
                    if last.get("order"):
                        active = self.adapter.mt5.orders_get(ticket=last["order"])
                        if active is None or active:
                            continue
                    previous_volume = last.get("request", {}).get("volume")
                    if not prior[-1]["payload"].get("capture_entry") and (
                        previous_volume is None or position["volume"] >= float(previous_volume) - 1e-7
                    ):
                        continue
                key = f"basket:{basket['id']}:{kind}:{ticket}:{len(prior)}"
                payload = {"ticket": ticket}
                if kind == "CLOSE" and basket["payload"].get("exit_reason") == "BASKET_NET_PROFIT_TARGET":
                    payload.update(capture_whole=position["identifier"],
                                   micro_profit_detected_ns=basket["payload"].get("capture_detected_ns"),
                                   capture_evaluation_ms=basket["payload"].get("capture_evaluation_ms"))
                result = self.execution.send(basket, kind, payload, key)
                if result["state"] == "UNKNOWN":
                    self.manager.save(basket, "RECOVERY_REQUIRED")
                    return
                self.adapter.reconcile()
        if exhausted:
            self.manager.save(basket, "RECOVERY_REQUIRED")
        elif not cancel_only and basket["payload"].get("positions"):
            self.manager.save(basket, "PARTIALLY_CLOSED")

    def tick(self, *, paced_only=False) -> None:
        a = self.adapter
        if paced_only and time.monotonic() < self.next_paced_poll:
            return
        active = self.manager.list_active(a.aid, paced_only=paced_only)
        if paced_only and not active:
            self.next_paced_poll = time.monotonic() + 0.20
        for b in active:
            if b["state"] == "CLOSED":
                continue
            try:
                if b["strategy"] in (STRATEGY, "DEPARTMENT_AB"):
                    self.live.manage(b, self, paced_only=paced_only)
                    continue
                self.recovery.reconcile(b)
                if b["state"] == "CLOSED" and b["payload"].get("acceptance"):
                    self.record_acceptance(b)
                if b["state"] in ("CLOSED", "RECOVERY_REQUIRED"):
                    continue
                kill = a.db.setting("kill_switch", False)
                if kill:
                    liquidation = self.manager.settings(a.aid).emergency_policy == "LIQUIDATE"
                    if liquidation:
                        self.manager.request_close(a.aid, b["id"], "EMERGENCY_LIQUIDATION")
                        b = self.manager.get(a.aid, b["id"])
                    self.close(b, cancel_only=not liquidation)
                elif b["state"] in ("EXIT_PENDING", "PARTIALLY_CLOSED"):
                    self.close(b)
                elif b["payload"].get("positions"):
                    profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
                    try:
                        a.limits(a.mt5.account_info(), b["symbol"], profile)
                    except ExecutionBlocked:
                        pass  # Limits persist the measured loss state before rejecting entries.
                    market = self.markets.get(b["symbol"])
                    if market and time.time() - (market["as_of"] + 300) > 600:
                        market = None
                    reason = self.exits.reason(b, market)
                    risk_state = a.db.setting(f"execution_risk:{a.aid}", {})
                    profile = RiskProfile.model_validate(a.store.account(a.aid)["risk"])
                    if risk_state.get("drawdown_percent", 0) >= float(profile.drawdown_percent):
                        reason = "ACCOUNT_DRAWDOWN_EXIT"
                    if risk_state.get("daily_loss_percent", 0) >= float(profile.daily_loss_percent):
                        reason = "ACCOUNT_DAILY_LOSS_EXIT"
                    if b["payload"].get("acceptance") and b["payload"]["layers"] >= 2:
                        reason = "DEMO_BASKET_TEST_LIQUIDATION"
                    if reason:
                        self.manager.request_close(a.aid, b["id"], reason)
                        self.close(self.manager.get(a.aid, b["id"]))
                final = self.recovery.reconcile(self.manager.get(a.aid, b["id"]))
                if final["state"] == "CLOSED" and final["payload"].get("acceptance"):
                    self.record_acceptance(final)
            except (ExecutionBlocked, ValueError) as exc:
                b["payload"]["last_error"] = str(exc)
                self.manager.save(b, "RECOVERY_REQUIRED")
                log.warning(
                    "basket_recovery_required",
                    extra={"account_id": a.aid, "basket_id": b["id"], "reason": str(exc)},
                )

    def record_acceptance(self, basket: dict[str, Any]) -> None:
        a, p = self.adapter, basket["payload"]
        if (
            p["layers"] < 2
            or basket["state"] != "CLOSED"
            or p.get("positions")
            or p.get("pending_orders")
        ):
            return
        a.require_identity()
        identity = a.store.control(a.aid)["verification"]["identity"]
        if identity["mode"] != "DEMO":
            raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
        report = {
            "passed": True,
            "source": "MT5_BROKER",
            "version": "basket_v1",
            "demo_account_id": a.aid,
            "broker": identity["broker"],
            "server": identity["server"],
            "basket_id": basket["id"],
            "layers": p["layers"],
            "position_ids": p["position_ids"],
            "deal_tickets": p["deal_tickets"],
            "deals": p["broker_confirmed_deals"],
            "realized_pnl": p["realized_pnl"],
            "verified_epoch": time.time(),
        }
        if not self.manager.acceptance(a.aid).get("passed"):
            a.db.set_setting(f"basket_acceptance_v1:{identity['broker']}", report)
            a.store.event(a.aid, "BASKET_BROKER_DEMO_ACCEPTANCE", report)
