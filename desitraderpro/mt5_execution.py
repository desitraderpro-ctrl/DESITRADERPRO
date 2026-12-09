"""Official MT5 execution, owned by one account worker and its terminal.

No result is called a fill until history_deals_get confirms a deal. Uncertain
submissions are never retried. Authorization and the final send share an OFF barrier.
"""

import json
import math
import sqlite3
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from decimal import ROUND_FLOOR, Decimal
from pathlib import Path

from .db import DatabaseWriteBusy, utc_now
from .execution_store import ADAPTER_VERSION, ExecutionBlocked, ExecutionStore, digest
from .models import RiskProfile
from .strategy import VERSION, evaluate

MAGIC = 231813


def plain(value):
    if hasattr(value, "_asdict"):
        return {k: plain(v) for k, v in value._asdict().items()}
    if isinstance(value, (tuple, list)):
        return [plain(v) for v in value]
    return value


def number(value):
    result = float(value)
    if not math.isfinite(result):
        raise ExecutionBlocked("NON_FINITE_BROKER_INPUT")
    return result


class MT5ExecutionAdapter:
    def __init__(self, vendor, config, db, clock, terminal_data_path, emit=None):
        self.mt5, self.config, self.db, self.clock = vendor, config, db, clock
        self.aid = config["id"]
        self.path = Path(terminal_data_path).resolve()
        self.store = ExecutionStore(db)
        self.emit = emit or (lambda *args: None)
        self.positions, self.orders, self.deals = [], [], []
        self.execution_journal_unavailable = False
        self.last_strategy_bar = {}
        from .basket.service import BasketService

        self.baskets = BasketService(self)

    def current_terminal_binding(self, terminal, identity):
        """Existing-terminal execution is bound to the explicitly detected registry entry.

        A reconnect cannot silently adopt another executable/data directory. Re-read
        the saved binding at every verification, including immediately before send.
        """
        attachments = self.db.setting("mt5_terminal_connections", {})
        saved = attachments.get(self.aid, {})
        if not all(saved.get(k) and self.config.get(k) for k in ("terminal_path", "data_path")):
            return ["CURRENT_TERMINAL_BINDING_REQUIRED"]
        if not getattr(terminal, "path", None):
            return ["TERMINAL_EXECUTABLE_UNAVAILABLE"]
        try:
            expected_exe = Path(self.config["terminal_path"]).resolve()
            expected_data = Path(self.config["data_path"]).resolve()
            actual_path = Path(terminal.path)
            actual_exe = (actual_path if actual_path.suffix.lower() == ".exe"
                          else actual_path / "terminal64.exe").resolve()
            identity.update(terminal_path=str(actual_exe), connection_mode="CURRENT_TERMINAL")
            errors = []
            if (Path(saved["terminal_path"]).resolve() != expected_exe
                    or Path(saved["data_path"]).resolve() != expected_data
                    or expected_data != self.path):
                errors.append("CURRENT_TERMINAL_BINDING_CHANGED")
            if expected_exe.name.lower() != "terminal64.exe" or actual_exe != expected_exe:
                errors.append("TERMINAL_EXECUTABLE_MISMATCH")
            for aid, binding in attachments.items():
                if aid == self.aid:
                    continue
                if any(binding.get(k) and Path(binding[k]).resolve() == expected
                       for k, expected in (("terminal_path", expected_exe), ("data_path", expected_data))):
                    errors.append("TERMINAL_BINDING_NOT_UNIQUE")
                    break
            return errors
        except (OSError, TypeError, ValueError):
            return ["INVALID_TERMINAL_BINDING"]

    def verify(self, persist=True, *, force=False):
        m = self.mt5
        account, terminal = m.account_info(), m.terminal_info()
        errors = []
        identity = {
            "login": self.config["login"],
            "server": self.config["server"],
            "mode": self.config["mode"],
            "broker": "",
            "terminal_data_path": str(self.path),
        }
        if account is None or terminal is None:
            errors.append("BROKER_DISCONNECTED")
        else:
            modes = {m.ACCOUNT_TRADE_MODE_DEMO: "DEMO", m.ACCOUNT_TRADE_MODE_REAL: "LIVE"}
            identity.update(
                login=account.login,
                server=account.server,
                mode=modes.get(account.trade_mode, "UNSUPPORTED"),
                broker=account.company,
                terminal_data_path=str(Path(terminal.data_path).resolve()),
            )
            if account.login != self.config["login"] or account.server != self.config["server"]:
                errors.append("ACCOUNT_IDENTITY_MISMATCH")
            if identity["mode"] != self.config["mode"]:
                errors.append("ACCOUNT_MODE_MISMATCH")
            if Path(terminal.data_path).resolve() != self.path:
                errors.append("TERMINAL_ISOLATION_MISMATCH")
            if self.config.get("connection_mode") == "CURRENT_TERMINAL":
                errors.extend(self.current_terminal_binding(terminal, identity))
            for permitted, reason in (
                (terminal.connected, "BROKER_DISCONNECTED"),
                (terminal.trade_allowed, "MT5_ALGO_TRADING_DISABLED"),
                (not terminal.tradeapi_disabled, "MT5_EXTERNAL_PYTHON_TRADING_DISABLED"),
                (account.trade_allowed, "BROKER_ACCOUNT_TRADING_DISABLED"),
                (account.trade_expert, "BROKER_EXPERT_TRADING_DISABLED"),
                (bool(account.company), "BROKER_IDENTITY_UNAVAILABLE"),
            ):
                if not permitted:
                    errors.append(reason)
        verification = {
            "identity": identity,
            "operational": not errors,
            "errors": errors,
            "checked_epoch": time.time(),
            "checked_at_utc": utc_now(),
            "adapter": "OFFICIAL_METATRADER5",
            "adapter_version": ADAPTER_VERSION,
            "terminal_permission": bool(
                terminal and terminal.trade_allowed and not terminal.tradeapi_disabled
            ),
            "broker_permission": bool(account and account.trade_allowed and account.trade_expert),
        }
        if persist:
            try:
                self.store.verified(self.aid, verification, force=force)
            except DatabaseWriteBusy:
                self.execution_journal_unavailable = True
                raise ExecutionBlocked("EXECUTION_JOURNAL_BUSY") from None
            except sqlite3.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", 0)
                if code & 0xff not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                self.execution_journal_unavailable = True
                raise ExecutionBlocked("EXECUTION_JOURNAL_BUSY") from None
            self.execution_journal_unavailable = False
        return verification

    def require_identity(self, persist=True):
        if self.execution_journal_unavailable:
            raise ExecutionBlocked("EXECUTION_JOURNAL_BUSY")
        verification = self.verify(persist)
        if not verification["operational"]:
            raise ExecutionBlocked(verification["errors"][0], verification["errors"])
        if (
            not persist
            and digest(verification["identity"]) != self.store.control(self.aid)["identity_hash"]
        ):
            raise ExecutionBlocked("ACCOUNT_IDENTITY_CHANGED")
        return self.mt5.account_info()

    def reconcile(self):
        m = self.mt5
        positions, orders = m.positions_get(), m.orders_get()
        # Ask for broker wall-time range; normalize only for risk accounting below.
        end = datetime.now(timezone.utc) + timedelta(hours=14)
        deals = m.history_deals_get(end - timedelta(days=8), end)
        if positions is None or orders is None or deals is None:
            raise ExecutionBlocked("RECONCILIATION_REQUIRED")
        self.positions, self.orders, self.deals = list(positions), list(orders), list(deals)
        self.emit(
            "snapshot",
            {
                "account": plain(m.account_info()),
                "source": "MT5_BROKER",
                "as_of": utc_now(),
                "positions": plain(positions),
                "orders": plain(orders),
                "reconciled": True,
            },
        )
        self.emit("deals", {"deals": plain(deals)})
        return {"positions": plain(positions), "orders": plain(orders)}

    def quote(self, symbol, profile, *, spread_independent=False):
        spec, tick = self.mt5.symbol_info(symbol), self.mt5.symbol_info_tick(symbol)
        if spec is None or tick is None or not self.mt5.symbol_select(symbol, True):
            raise ExecutionBlocked("SYMBOL_UNAVAILABLE")
        if self.clock.offset is None:
            raise ExecutionBlocked("UTC_CLOCK_CALIBRATION_REQUIRED")
        age = time.time() * 1000 - (number(tick.time_msc) - number(self.clock.offset) * 1000)
        point, bid, ask = number(spec.point), number(tick.bid), number(tick.ask)
        if point <= 0 or bid <= 0 or ask < bid:
            raise ExecutionBlocked("INVALID_BROKER_QUOTE")
        if age < -1000 or age > profile.max_quote_age_ms:
            raise ExecutionBlocked("STALE_QUOTE")
        if not spread_independent and (ask - bid) / point > profile.max_spread_points + 1e-6:
            raise ExecutionBlocked("SPREAD_LIMIT")
        return spec, tick

    def limits(self, account, symbol, profile):
        equity, balance = number(account.equity), number(account.balance)
        if min(equity, balance) <= 0:
            raise ExecutionBlocked("NO_RISK_CAPITAL")
        offset = self.clock.offset
        if offset is None:
            raise ExecutionBlocked("UTC_CLOCK_CALIBRATION_REQUIRED")
        today = (
            datetime.now(timezone.utc)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        trading = [d for d in self.deals if d.type in (0, 1)]
        daily = [d for d in trading if d.time - offset >= today]

        def cash(d):
            return (
                number(d.profit)
                + number(d.commission)
                + number(d.swap)
                + number(getattr(d, "fee", 0))
            )

        realized = sum(cash(d) for d in daily)
        flows = sum(
            cash(d) for d in self.deals if d.type not in (0, 1) and d.time - offset >= today
        )
        start_balance = balance - realized - flows
        daily_loss = max(0, start_balance - equity) / max(start_balance, 1) * 100
        key = f"execution_risk_basis:{self.aid}"
        basis = self.db.setting(key, {"peak": balance, "last_flows": []})
        known = set(basis.get("last_flows", []))
        unseen = [d for d in self.deals if d.type not in (0, 1) and d.ticket not in known]
        # First sample uses current confirmed balance. Later external flows adjust the baseline.
        if basis.get("initialized"):
            basis["peak"] += sum(cash(d) for d in unseen)
        basis.update(
            peak=max(number(basis["peak"]), balance),
            initialized=True,
            last_flows=list(known | {d.ticket for d in unseen}),
        )
        self.db.set_setting(key, basis)
        drawdown = max(0, basis["peak"] - equity) / max(basis["peak"], 1) * 100
        # Group partial closes by position, so a split loss does not inflate the streak.
        outcomes: dict[int, float] = {}
        for d in sorted(trading, key=lambda d: (d.time_msc, d.ticket)):
            if d.entry in (1, 2, 3):
                outcomes[d.position_id] = outcomes.get(d.position_id, 0) + cash(d)
        streak = 0
        for pnl in reversed(list(outcomes.values())):
            if pnl >= 0:
                break
            streak += 1
        active = self.positions + self.orders
        exposure = sum(
            number(p.volume if hasattr(p, "volume") else p.volume_current) for p in active
        )
        symbol_exposure = sum(
            number(p.volume if hasattr(p, "volume") else p.volume_current)
            for p in active
            if p.symbol == symbol
        )
        reasons = []
        for condition, code in (
            (daily_loss >= float(profile.daily_loss_percent), "DAILY_LOSS_LOCK"),
            (drawdown >= float(profile.drawdown_percent), "DRAWDOWN_LOCK"),
            (streak >= profile.consecutive_losses, "LOSS_STREAK_LOCK"),
            (len(active) >= profile.max_positions, "POSITION_LIMIT"),
            (sum(p.symbol == symbol for p in active) >= profile.max_per_symbol, "SYMBOL_LIMIT"),
        ):
            if condition:
                reasons.append(code)
        snapshot = {
            "daily_loss_percent": daily_loss,
            "drawdown_percent": drawdown,
            "consecutive_losses": streak,
            "position_count": len(active),
            "symbol_exposure": symbol_exposure,
            "account_exposure": exposure,
            "checked_at_utc": utc_now(),
            "reasons": reasons,
        }
        self.db.set_setting(f"execution_risk:{self.aid}", snapshot)
        if reasons:
            raise ExecutionBlocked(reasons[0], reasons)
        return exposure, symbol_exposure

    def volume(
        self, requested, spec, side, entry, stop, account, profile, exposure, symbol_exposure
    ):
        m = self.mt5
        loss = m.order_calc_profit(side, spec.name, 1.0, entry, stop)
        margin = m.order_calc_margin(side, spec.name, 1.0, entry)
        if loss is None or margin is None or number(loss) >= 0 or number(margin) <= 0:
            raise ExecutionBlocked("BROKER_RISK_CALCULATION_UNAVAILABLE")
        slip = m.order_calc_profit(
            side,
            spec.name,
            1.0,
            entry,
            entry
            + (-1 if side == m.ORDER_TYPE_BUY else 1) * profile.max_slippage_points * spec.point,
        )
        if slip is None:
            raise ExecutionBlocked("SLIPPAGE_COST_UNAVAILABLE")
        budget = (
            min(number(account.balance), number(account.equity)) * float(profile.risk_percent) / 100
        )
        per_lot = abs(number(loss)) + abs(number(slip)) + float(profile.cost_buffer_per_lot)
        caps = [
            budget / per_lot,
            float(profile.lot_cap),
            number(spec.volume_max),
            float(profile.symbol_lot_cap) - symbol_exposure,
            float(profile.account_lot_cap) - exposure,
            max(
                0,
                number(account.margin_free)
                - number(account.equity) * float(profile.min_free_margin_percent) / 100,
            )
            / number(margin),
        ]
        step = Decimal(str(spec.volume_step))
        if step <= 0 or spec.volume_min <= 0:
            raise ExecutionBlocked("INVALID_VOLUME_SPECIFICATION")
        allowed = (Decimal(str(min(caps))) / step).to_integral_value(rounding=ROUND_FLOOR) * step
        value = Decimal(str(requested)) if requested is not None else allowed
        if (
            value < Decimal(str(spec.volume_min))
            or value > Decimal(str(spec.volume_max))
            or value % step
        ):
            raise ExecutionBlocked("INVALID_BROKER_VOLUME")
        if value > allowed:
            raise ExecutionBlocked("RISK_OR_EXPOSURE_LIMIT")
        return float(value)

    def levels(self, spec, tick, side, entry, sl, tp, pending=False, optional_tp=False):
        digits, point = spec.digits, number(spec.point)
        sl, entry = (round(number(v), digits) for v in (sl, entry))
        tp = 0.0 if optional_tp and not tp else round(number(tp), digits)
        no_target = optional_tp and not tp
        distance = max(spec.trade_stops_level, spec.trade_freeze_level) * point
        reference = (
            entry if pending else (tick.bid if side == self.mt5.ORDER_TYPE_BUY else tick.ask)
        )
        if side == self.mt5.ORDER_TYPE_BUY:
            valid = (
                0 < sl < min(entry, reference) - distance
                and (no_target or tp > max(entry, reference) + distance)
            )
        else:
            valid = (
                sl > max(entry, reference) + distance
                and (no_target or 0 < tp < min(entry, reference) - distance)
            )
        if not valid:
            raise ExecutionBlocked("INVALID_PROTECTIVE_LEVELS")
        tick_size = number(spec.trade_tick_size)
        if tick_size <= 0 or any(
            abs(v / tick_size - round(v / tick_size)) > 1e-5 for v in (sl, tp, entry)
        ):
            raise ExecutionBlocked("PRICE_TICK_SIZE_MISMATCH")
        return entry, sl, tp

    def filling(self, spec, pending=False):
        m = self.mt5
        if pending:
            return m.ORDER_FILLING_RETURN
        if spec.filling_mode & 1:
            return m.ORDER_FILLING_FOK
        if spec.filling_mode & 2:
            return m.ORDER_FILLING_IOC
        if spec.trade_exemode != m.SYMBOL_TRADE_EXECUTION_MARKET:
            return m.ORDER_FILLING_RETURN
        raise ExecutionBlocked("BROKER_FILLING_MODE_UNSUPPORTED")

    def wait_entry_quote(self, symbol, profile, expires_ms):
        deadline = time.monotonic() + 3
        while True:
            if expires_ms is not None and time.time() * 1000 > expires_ms:
                raise ExecutionBlocked("COMMAND_EXPIRED")
            try:
                return self.quote(symbol, profile)
            except ExecutionBlocked as exc:
                if exc.code != "STALE_QUOTE" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

    def build_entry(self, p, expires_ms=None, paced_basket=None):
        m = self.mt5
        account = self.require_identity()
        self.store.gate(
            self.aid,
            automatic=p.get("automatic", False),
            acceptance=p.get("acceptance", False),
            generation=p.get("generation"),
            paced=paced_basket is not None,
        )
        # An unknown submission blocks all new entries, including an acceptance retry.
        if any(c["state"] == "UNKNOWN" for c in self.store.unresolved_commands(self.aid)):
            raise ExecutionBlocked("UNCERTAIN_ORDER_RECONCILIATION_REQUIRED")
        profile = RiskProfile.model_validate(self.store.account(self.aid)["risk"])
        if paced_basket:
            spec, tick = self.quote(p["symbol"], profile, spread_independent=True)
        else:
            self.reconcile()
            spec, tick = self.wait_entry_quote(p["symbol"], profile, expires_ms)
        side = m.ORDER_TYPE_BUY if p["side"] == "BUY" else m.ORDER_TYPE_SELL
        if spec.trade_mode != m.SYMBOL_TRADE_MODE_FULL and not (
            spec.trade_mode == m.SYMBOL_TRADE_MODE_LONGONLY
            and side == m.ORDER_TYPE_BUY
            or spec.trade_mode == m.SYMBOL_TRADE_MODE_SHORTONLY
            and side == m.ORDER_TYPE_SELL
        ):
            raise ExecutionBlocked("SYMBOL_DIRECTION_NOT_ALLOWED")
        kind = p.get("order_type", "MARKET")
        flag = {"MARKET": 1, "LIMIT": 2, "STOP": 4}[kind]
        requires_target = paced_basket or not p.get("basket_live") or p.get("take_profit")
        if (not spec.order_mode & flag or not spec.order_mode & 16
                or (requires_target and not spec.order_mode & 32)):
            raise ExecutionBlocked("BROKER_ORDER_TYPE_UNSUPPORTED")
        entry = tick.ask if side == m.ORDER_TYPE_BUY else tick.bid
        if p.get('department_c_signal_id'):
            if p.get('automatic') and self.db.setting('department_c_auto_account','')!=self.aid:
                raise ExecutionBlocked('DEPARTMENT_C_AUTO_OFF')
            if not isinstance(p.get('signal_expires_at_ms'),int) or time.time()*1000>=p['signal_expires_at_ms']:
                raise ExecutionBlocked('DEPARTMENT_C_SIGNAL_EXPIRED')
            anchor, permitted_deviation = number(p['signal_reference_price']), number(p['max_signal_deviation_price'])
            if permitted_deviation<=0 or abs(entry-anchor)>permitted_deviation:
                raise ExecutionBlocked('DEPARTMENT_C_PRICE_DEVIATION')
        if kind != "MARKET":
            if p.get("price") is None:
                raise ExecutionBlocked("PENDING_PRICE_REQUIRED")
            entry = number(p["price"])
            distance = (max(spec.trade_stops_level, spec.trade_freeze_level) if paced_basket
                        else spec.trade_stops_level) * spec.point
            valid = (
                (
                    entry < tick.ask - distance
                    if side == m.ORDER_TYPE_BUY
                    else entry > tick.bid + distance
                )
                if kind == "LIMIT"
                else (
                    entry > tick.ask + distance
                    if side == m.ORDER_TYPE_BUY
                    else entry < tick.bid - distance
                )
            )
            if not valid:
                raise ExecutionBlocked("INVALID_PENDING_PRICE")
        if paced_basket:
            paired_signal = paced_basket["payload"]["signal"]
            deviation = paired_signal.get("max_entry_deviation_price")
            if kind == "MARKET" and deviation and abs(entry - paired_signal["anchor"]) > deviation:
                raise ExecutionBlocked("DEPARTMENT_C_PRICE_DEVIATION")
            sl, tp = self.baskets.live.paced_levels(paced_basket, spec, entry, tick)
            if kind == "LIMIT" and self.baskets.live.broker_margin_mode(account) != "HEDGING":
                raise ExecutionBlocked("BASKET_LIMIT_HEDGING_REQUIRED")
            aggregate = self.baskets.live.netting_entry_guard(paced_basket, account)
            if aggregate:
                if paired_signal.get("inherited_levels") and (
                    tp != aggregate["tp"] or (sl < aggregate["sl"] if side == 0 else sl > aggregate["sl"])
                ):
                    raise ExecutionBlocked("INHERITED_LEVELS_CONFLICT_WITH_NETTING_POSITION")
                sl = max(sl, aggregate["sl"]) if side == 0 else min(sl, aggregate["sl"])
                tp = aggregate["tp"]
        else:
            sl, tp = p["stop_loss"], p["take_profit"]
        entry, sl, tp = self.levels(
            spec, tick, side, entry, sl, tp, kind != "MARKET",
            optional_tp=bool(p.get("basket_live") and not paced_basket),
        )
        if paced_basket:
            volume = self.baskets.live.paced_volume(paced_basket, spec, side, entry, account, kind)
        else:
            exposure, symbol_exposure = self.limits(account, spec.name, profile)
            volume = self.volume(
                p.get("volume"), spec, side, entry, sl, account, profile, exposure, symbol_exposure
            )
        order_type = (
            side
            if kind == "MARKET"
            else {
                ("LIMIT", "BUY"): m.ORDER_TYPE_BUY_LIMIT,
                ("LIMIT", "SELL"): m.ORDER_TYPE_SELL_LIMIT,
                ("STOP", "BUY"): m.ORDER_TYPE_BUY_STOP,
                ("STOP", "SELL"): m.ORDER_TYPE_SELL_STOP,
            }[kind, p["side"]]
        )
        timing = {"type_time": m.ORDER_TIME_GTC}
        if paced_basket and kind == "LIMIT":
            if not getattr(spec, "expiration_mode", 0) & 4 or not hasattr(m, "ORDER_TIME_SPECIFIED"):
                raise ExecutionBlocked("BROKER_PENDING_EXPIRY_UNSUPPORTED")
            now = int(time.time())
            expiration = now + p["limit_expiry_seconds"]
            if paired_signal.get("scalp_constraints"):
                expiration = min(expiration, paired_signal["expires_ms"] // 1000)
                if expires_ms is not None:
                    expiration = min(expiration, expires_ms // 1000)
                if expiration <= now:
                    raise ExecutionBlocked("DEPARTMENT_C_SIGNAL_EXPIRED")
            timing = {"type_time": m.ORDER_TIME_SPECIFIED, "expiration": expiration}
        return {
            "action": m.TRADE_ACTION_DEAL if kind == "MARKET" else m.TRADE_ACTION_PENDING,
            "symbol": spec.name,
            "volume": volume,
            "type": order_type,
            "price": entry,
            "sl": sl,
            "tp": tp,
            "deviation": profile.max_slippage_points,
            "magic": paced_basket["payload"]["magic"] if paced_basket else MAGIC,
            **timing,
            "type_filling": self.filling(spec, kind != "MARKET"),
        }

    def reduction_quote(self, symbol, profile, expires_ms=None, wait=False):
        # Wait only before submission. Never retry an order that has been sent.
        deadline = time.monotonic() + (3 if wait else 0)
        while True:
            if expires_ms is not None and time.time() * 1000 > expires_ms:
                raise ExecutionBlocked("COMMAND_EXPIRED")
            spec, tick = self.mt5.symbol_info(symbol), self.mt5.symbol_info_tick(symbol)
            if spec is None or tick is None or self.clock.offset is None:
                raise ExecutionBlocked("REDUCTION_QUOTE_UNAVAILABLE")
            if number(spec.point) <= 0 or number(tick.bid) <= 0 or number(tick.ask) < number(tick.bid):
                raise ExecutionBlocked("INVALID_BROKER_QUOTE")
            age = time.time() * 1000 - (number(tick.time_msc) - number(self.clock.offset) * 1000)
            if -1000 <= age <= profile.max_quote_age_ms:
                return spec, tick
            if not wait or time.monotonic() >= deadline:
                raise ExecutionBlocked("STALE_QUOTE")
            time.sleep(0.1)

    def build_reduction(self, action, p, expires_ms=None):
        m = self.mt5
        self.require_identity()
        self.reconcile()
        profile = RiskProfile.model_validate(self.store.account(self.aid)["risk"])
        source = self.orders if action in ('CANCEL','MODIFY_ORDER') else self.positions
        target = next((v for v in source if v.ticket == p["ticket"]), None)
        if target is None:
            raise ExecutionBlocked("BROKER_TICKET_NOT_FOUND")
        if action == "CANCEL":
            return {"action": m.TRADE_ACTION_REMOVE, "order": target.ticket,
                    "symbol": target.symbol, "magic": target.magic}
        # Risk reductions can proceed through kill/pause; they still require a current quote.
        spec, tick = self.reduction_quote(target.symbol, profile, expires_ms, wait=True)
        if action=='MODIFY_ORDER':
            self.store.gate(self.aid,generation=p.get('generation'))
            if not hasattr(m,'TRADE_ACTION_MODIFY') or target.type not in (
                    m.ORDER_TYPE_BUY_LIMIT,m.ORDER_TYPE_SELL_LIMIT,m.ORDER_TYPE_BUY_STOP,m.ORDER_TYPE_SELL_STOP):
                raise ExecutionBlocked('BROKER_PENDING_MODIFICATION_UNSUPPORTED')
            side = m.ORDER_TYPE_BUY if target.type in (m.ORDER_TYPE_BUY_LIMIT,m.ORDER_TYPE_BUY_STOP) else m.ORDER_TYPE_SELL
            price,sl,tp = self.levels(spec,tick,side,p['price'],p['stop_loss'],p['take_profit'],pending=True)
            distance = spec.trade_stops_level*spec.point
            valid = (price<tick.ask-distance if target.type==m.ORDER_TYPE_BUY_LIMIT else
                     price>tick.bid+distance if target.type==m.ORDER_TYPE_SELL_LIMIT else
                     price>tick.ask+distance if target.type==m.ORDER_TYPE_BUY_STOP else price<tick.bid-distance)
            if not valid:
                raise ExecutionBlocked('INVALID_PENDING_PRICE')
            account = m.account_info()
            loss = m.order_calc_profit(side,target.symbol,target.volume_current,price,sl)
            margin = m.order_calc_margin(side,target.symbol,target.volume_current,price)
            if loss is None or abs(number(loss))+target.volume_current*float(profile.cost_buffer_per_lot) > min(account.equity,account.balance)*float(profile.risk_percent)/100:
                raise ExecutionBlocked('PENDING_MODIFICATION_RISK_LIMIT')
            if margin is None or number(margin)>max(0,account.margin_free-account.equity*float(profile.min_free_margin_percent)/100):
                raise ExecutionBlocked('PENDING_MODIFICATION_MARGIN_LIMIT')
            return {'action':m.TRADE_ACTION_MODIFY,'order':target.ticket,'symbol':target.symbol,
                    'price':price,'sl':sl,'tp':tp,'type_time':getattr(target,'type_time',m.ORDER_TIME_GTC),
                    'expiration':getattr(target,'time_expiration',0)}
        if action == "MODIFY":
            # Reassess account loss budget for a widened stop. Tightening always allowed.
            side = m.ORDER_TYPE_BUY if target.type == 0 else m.ORDER_TYPE_SELL
            _, sl, tp = self.levels(
                spec,
                tick,
                side,
                tick.ask if side == 0 else tick.bid,
                p["stop_loss"],
                p["take_profit"],
                optional_tp=bool(p.get("basket_live")),
            )
            tightened = target.sl and (sl >= target.sl if side == 0 else sl <= target.sl)
            if not tightened:
                self.store.gate(self.aid, generation=p.get("generation"))
                loss = m.order_calc_profit(
                    side, target.symbol, target.volume, target.price_open, sl
                )
                account = m.account_info()
                if (
                    loss is None
                    or abs(number(loss)) + target.volume * float(profile.cost_buffer_per_lot)
                    > min(account.equity, account.balance) * float(profile.risk_percent) / 100
                ):
                    raise ExecutionBlocked("STOP_MODIFICATION_RISK_LIMIT")
            return {
                "action": m.TRADE_ACTION_SLTP,
                "symbol": target.symbol,
                "position": target.ticket,
                "sl": sl,
                "tp": tp,
            }
        side = m.ORDER_TYPE_SELL if target.type == 0 else m.ORDER_TYPE_BUY
        volume = number(target.volume)
        if p.get("capture_entry"):
            from .basket.capture import partial_volume

            volume = partial_volume(spec, p["capture_volume"], volume)
        return {
            "action": m.TRADE_ACTION_DEAL,
            "position": target.ticket,
            "symbol": target.symbol,
            "volume": volume,
            "type": side,
            "price": number(tick.bid if side == m.ORDER_TYPE_SELL else tick.ask),
            "deviation": profile.max_slippage_points,
            "magic": getattr(target, "magic", MAGIC) if p.get("basket_live") else MAGIC,
            "type_filling": self.filling(spec),
            "type_time": m.ORDER_TIME_GTC,
        }

    def pending_limit_history(self, ticket, request):
        """Resolve a Limit that already left the active order book."""
        m = self.mt5
        if (not ticket or request.get("action") != m.TRADE_ACTION_PENDING
                or request.get("type") not in (m.ORDER_TYPE_BUY_LIMIT, m.ORDER_TYPE_SELL_LIMIT)):
            return None
        history = m.history_orders_get(ticket=ticket) or ()
        order = next((row for row in history if row.ticket == ticket
                      and row.magic == request["magic"] and row.symbol == request["symbol"]
                      and row.type == request["type"]), None)
        if order is None:
            return None
        position = getattr(order, "position_id", 0)
        final_state = {
            m.ORDER_STATE_CANCELED: "CANCELLED",
            getattr(m, "ORDER_STATE_EXPIRED", 6): "EXPIRED",
            getattr(m, "ORDER_STATE_REJECTED", 5): "REJECTED",
        }.get(order.state)
        evidence = {"broker_confirmed": True, "broker_order_history": plain(order)}
        if position:
            deals = m.history_deals_get(position=position) or ()
            side = m.ORDER_TYPE_BUY if request["type"] == m.ORDER_TYPE_BUY_LIMIT else m.ORDER_TYPE_SELL
            matches = [deal for deal in deals if (deal.order, deal.position_id, deal.symbol, deal.magic, deal.entry, deal.type)
                       == (ticket, position, request["symbol"], request["magic"], 0, side)]
            if not matches:
                return None  # An order history record can precede the opening deals.
            volume = sum(number(deal.volume) for deal in matches)
            last = max(matches, key=lambda deal: (deal.time_msc, deal.ticket))
            evidence.update(deal=last.ticket, deal_evidence=plain(matches), position_id=position,
                            filled_volume=volume, price=sum(number(d.price)*number(d.volume) for d in matches)/volume)
            if volume >= request["volume"] - 1e-8:
                return "FILLED", evidence
            if final_state:
                evidence["pending_remainder_state"] = final_state
                return "PARTIALLY_FILLED", evidence
        elif final_state:
            return final_state, evidence
        return None

    def confirmed_result(self, rid, request, response, action):
        m = self.mt5
        raw = plain(response)
        result = {
            "source": "MT5_BROKER",
            "retcode": response.retcode,
            "broker_comment": getattr(response, "comment", None),
            "order": response.order,
            "deal": response.deal,
            "volume": response.volume,
            "price": response.price,
            "request_id": response.request_id,
            "broker_confirmed": False,
        }
        self.db.add(
            "broker_responses",
            {"command_id": rid, "response": raw},
            account_id=self.aid,
            state="BROKER_RESPONSE",
        )
        accepted = (m.TRADE_RETCODE_DONE, m.TRADE_RETCODE_DONE_PARTIAL, m.TRADE_RETCODE_PLACED)
        if response.retcode not in accepted:
            state = (
                "UNKNOWN"
                if response.retcode in (m.TRADE_RETCODE_TIMEOUT, m.TRADE_RETCODE_CONNECTION)
                else "REJECTED"
            )
            result["reason"] = f"BROKER_RETCODE_{response.retcode}"
            return state, result
        for _ in range(20):
            if response.deal:
                deals = m.history_deals_get(ticket=response.deal)
                if deals:
                    deal = next(
                        (
                            d
                            for d in deals
                            if d.ticket == response.deal
                            and d.symbol == request.get("symbol")
                            and d.order == response.order
                            and (action != "ENTRY" or (d.magic == request["magic"] and d.entry == 0))
                            and (action != "CLOSE" or (d.entry in (1, 3) and d.type == request["type"]))
                        ),
                        None,
                    )
                    if deal:
                        result.update(
                            broker_confirmed=True,
                            deal_evidence=plain(deal),
                            position_id=deal.position_id,
                            filled_volume=deal.volume,
                        )
                        return (
                            "PARTIALLY_FILLED"
                            if response.retcode == m.TRADE_RETCODE_DONE_PARTIAL
                            else "FILLED"
                        ), result
            elif action == "ENTRY" and response.order:
                orders = m.orders_get(ticket=response.order) or ()
                order = next((row for row in orders if row.ticket == response.order
                              and row.symbol == request["symbol"] and row.magic == request["magic"]
                              and row.type == request["type"]), None)
                if order is not None:
                    result.update(broker_confirmed=True, pending_order=plain(order))
                    return "PENDING", result
                resolved = self.pending_limit_history(response.order, request)
                if resolved:
                    state, evidence = resolved
                    return state, {**result, **evidence}
            elif action == "MODIFY":
                positions = m.positions_get(ticket=request["position"])
                if (
                    positions
                    and abs(positions[0].sl - request["sl"]) < 1e-8
                    and abs(positions[0].tp - request["tp"]) < 1e-8
                ):
                    result["broker_confirmed"] = True
                    return "MODIFIED", result
            elif action=='MODIFY_ORDER':
                orders = m.orders_get(ticket=request['order'])
                if orders and all(abs(number(getattr(orders[0],field))-request[key])<1e-8 for field,key in (
                        ('price_open','price'),('sl','sl'),('tp','tp'))):
                    result.update(broker_confirmed=True,pending_order=plain(orders[0]))
                    return 'MODIFIED',result
            elif action == "CANCEL":
                history = m.history_orders_get(ticket=request["order"])
                if history and history[0].state == m.ORDER_STATE_CANCELED:
                    result["broker_confirmed"] = True
                    return "CANCELLED", result
            time.sleep(0.1)
        result["reason"] = "BROKER_CONFIRMATION_PENDING"
        return "UNKNOWN", result

    def require_micro_confirmation(self, symbol, side=None):
        from .microstructure.gate import require_confirmation
        require_confirmation(self.db, self.aid, symbol, side)

    def execute(self, rid):
        command = self.store.claim(rid, self.aid)
        if command is None:
            return self.store.command(rid)
        p, action = command["payload"], command["action"]
        sent = False
        request = {}
        live_basket = bool(p.get("basket_live"))
        started = time.perf_counter()
        try:
            if time.time() * 1000 > command["expires_ms"]:
                raise ExecutionBlocked("COMMAND_EXPIRED")
            if action == "ENTRY" and not live_basket:
                self.require_micro_confirmation(p["symbol"], p["side"])
            paced_basket = self.baskets.live.paced_basket(p) if action == "ENTRY" else None
            if paced_basket:
                request = self.build_entry(p, command["expires_ms"], paced_basket)
            elif action == "ENTRY":
                request = self.build_entry(p, command["expires_ms"])
            else:
                request = self.build_reduction(action, p, command["expires_ms"])
            if p.get("basket_id"):
                self.baskets.execution.validate_ownership(p, action)
                if action == "ENTRY":
                    if not paced_basket:
                        self.baskets.validate_entry(p, request)
                elif action == "MODIFY":
                    self.baskets.validate_modification(p, request)
            request["comment"] = "DTP-" + rid.replace("-", "")[:20]
            with self.db.connection() as c:
                c.execute(
                    "UPDATE execution_commands SET result=? WHERE id=?",
                    (json.dumps({"request": request}), rid),
                )
            self.store.event(self.aid, "PRE_TRADE_VALIDATED", {"request": request}, rid)
            check = self.mt5.order_check(request)
            if check is None or check.retcode != 0:
                code = (
                    "ORDER_CHECK_UNAVAILABLE" if check is None else f"ORDER_CHECK_{check.retcode}"
                )
                raise ExecutionBlocked(code)
            # Broker checks can take longer than a tick's freshness window.
            # Wait outside the send barrier, then recheck again inside it.
            profile = RiskProfile.model_validate(self.store.account(self.aid)["risk"])
            if paced_basket:
                self.quote(request["symbol"], profile, spread_independent=True)
            elif action == "ENTRY":
                self.wait_entry_quote(request["symbol"], profile, command["expires_ms"])
            elif action in ("CLOSE", "MODIFY",'MODIFY_ORDER'):
                self.reduction_quote(request["symbol"], profile, command["expires_ms"], wait=True)
            if not live_basket:
                self.store.checkpoint(rid)
            reduction = action in ("CLOSE", "CANCEL")
            if action == "MODIFY":
                target = next(v for v in self.positions if v.ticket == p["ticket"])
                reduction = bool(
                    target.sl
                    and (
                        request["sl"] >= target.sl
                        if target.type == 0
                        else request["sl"] <= target.sl
                    )
                )
            guard = nullcontext() if live_basket else self.store.submission_guard(
                self.aid, rid, p, reduction=reduction)
            with guard:
                if p.get('department_c_signal_id') and p.get('automatic') and self.db.setting('department_c_auto_account','')!=self.aid:
                    raise ExecutionBlocked('DEPARTMENT_C_AUTO_OFF')
                account = self.require_identity(persist=False)
                if paced_basket:
                    aggregate = self.baskets.live.netting_entry_guard(paced_basket, account)
                    if aggregate:
                        buy = request["type"] == self.mt5.ORDER_TYPE_BUY
                        if (not aggregate["sl"] or (request["sl"] < aggregate["sl"] if buy
                                else request["sl"] > aggregate["sl"]) or request["tp"] != aggregate["tp"]):
                            raise ExecutionBlocked("BASKET_NETTING_PROTECTIVE_LEVELS_CHANGED")
                    if self.baskets.live.broker_margin_mode(account) == "NETTING":
                        spec, tick = self.quote(request["symbol"], profile, spread_independent=True)
                        actual = tick.ask if request["type"] == self.mt5.ORDER_TYPE_BUY else tick.bid
                        self.levels(spec, tick, request["type"], actual, request["sl"], request["tp"])
                if p.get("basket_id"):
                    self.baskets.execution.validate_ownership(p, action)
                    if action == "ENTRY" and not paced_basket:
                        self.baskets.validate_entry(p, request)
                    elif action == "MODIFY":
                        self.baskets.validate_modification(p, request)
                # Revalidate price immediately after margin and authorization checks.
                if action == "ENTRY" and not paced_basket:
                    if not live_basket:
                        self.require_micro_confirmation(p["symbol"], p["side"])
                    spec, tick = self.quote(
                        request["symbol"],
                        RiskProfile.model_validate(self.store.account(self.aid)["risk"]),
                    )
                    if p.get("order_type", "MARKET") == "MARKET":
                        actual = tick.ask if p["side"] == "BUY" else tick.bid
                        if (
                            abs(actual - request["price"]) / spec.point
                            > request["deviation"] + 1e-6
                        ):
                            raise ExecutionBlocked("SLIPPAGE_LIMIT")
                elif action in ("CLOSE", "MODIFY",'MODIFY_ORDER'):
                    spec, tick = self.reduction_quote(
                        request["symbol"],
                        RiskProfile.model_validate(self.store.account(self.aid)["risk"]),
                        command["expires_ms"],
                    )
                    if action == "CLOSE":
                        actual = tick.bid if request["type"] == self.mt5.ORDER_TYPE_SELL else tick.ask
                        if abs(actual - request["price"]) / spec.point > request["deviation"] + 1e-6:
                            raise ExecutionBlocked("SLIPPAGE_LIMIT")
                        if p.get("micro_profit_position"):
                            target = self.mt5.positions_get(ticket=request["position"])
                            if not target or target[0].identifier != p["micro_profit_position"]:
                                raise ExecutionBlocked("BROKER_POSITION_CHANGED")
                            basket = self.baskets.manager.get(self.aid, p["basket_id"])
                            if p.get("capture_entry"):
                                self.baskets.live.validate_capture_close(basket, p, request, profile, spec, tick, rid)
                            elif (target[0].volume != request["volume"]
                                  or self.baskets.live.micro_profit_quote(basket, target[0], actual, profile) is None):
                                raise ExecutionBlocked("MICRO_PROFIT_THRESHOLD_NO_LONGER_MET")
                        elif p.get("capture_whole"):
                            target = self.mt5.positions_get(ticket=request["position"])
                            if (not target or target[0].identifier != p["capture_whole"]
                                    or target[0].volume != request["volume"]):
                                raise ExecutionBlocked("BROKER_POSITION_CHANGED")
                    elif action == "MODIFY" and live_basket:
                        current = self.mt5.positions_get(ticket=request["position"])
                        if not current or current[0].symbol != request["symbol"]:
                            raise ExecutionBlocked("BROKER_TICKET_NOT_FOUND")
                        target = current[0]
                        buy = target.type == self.mt5.ORDER_TYPE_BUY
                        old = number(target.sl)
                        gap = max(spec.trade_stops_level, spec.trade_freeze_level) * spec.point
                        mark = tick.bid if buy else tick.ask
                        if not old or (request["sl"] < old if buy else request["sl"] > old):
                            raise ExecutionBlocked("TRAILING_STOP_MUST_TIGHTEN")
                        if request["tp"] != target.tp:
                            raise ExecutionBlocked("BROKER_POSITION_CHANGED")
                        if gap and abs(mark - old) <= gap:
                            raise ExecutionBlocked("BROKER_STOP_FROZEN")
                        self.levels(spec, tick, target.type, tick.ask if buy else tick.bid,
                                    request["sl"], request["tp"], optional_tp=True)
                if live_basket:
                    self.store.admit_live_basket(self.aid, rid, p, reduction)
                sent = True
                broker_started = time.perf_counter()
                submitted_ns = time.perf_counter_ns()
                response = self.mt5.order_send(request)
                broker_response_ms = (time.perf_counter() - broker_started) * 1000
            if response is None:
                state, result = (
                    "UNKNOWN",
                    {
                        "reason": "NO_BROKER_RESPONSE",
                        "source": "MT5_BROKER",
                        "broker_confirmed": False,
                    },
                )
            else:
                state, result = self.confirmed_result(rid, request, response, action)
            result["request"] = request
            if live_basket:
                result.update(broker_response_ms=broker_response_ms,
                              latency_ms=(time.perf_counter() - started) * 1000)
                if p.get("capture_evaluation_ms") is not None:
                    result["capture_evaluation_ms"] = p["capture_evaluation_ms"]
                detected_ns = p.get("micro_profit_detected_ns")
                if detected_ns and detected_ns <= submitted_ns:
                    result["detection_to_send_ms"] = (submitted_ns - detected_ns) / 1_000_000
                    if result.get("broker_confirmed"):
                        result["detection_to_confirmation_ms"] = (time.perf_counter_ns() - detected_ns) / 1_000_000
                profit_position = p.get("micro_profit_position") or p.get("capture_whole")
                if (profit_position and result.get("broker_confirmed")
                        and result.get("position_id") != profit_position):
                    state = "UNKNOWN"
                    result.update(broker_confirmed=False, reason="CLOSE_DEAL_POSITION_MISMATCH")
            if not paced_basket and result.get("broker_confirmed") and result.get("deal"):
                spec = self.mt5.symbol_info(request["symbol"])
                slip = abs(number(result["price"]) - number(request["price"])) / spec.point
                result["slippage_points"] = slip
                if slip > request.get("deviation", 0) + 1e-6:
                    result["risk_violation"] = "BROKER_FILL_SLIPPAGE_LIMIT"
            self.store.finish(rid, state, result)
            if result.get("risk_violation"):
                self.store.disarm(self.aid, result["risk_violation"], revoke=True)
            if state == "UNKNOWN":
                self.store.disarm(self.aid, "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED", revoke=True)
        except ExecutionBlocked as exc:
            self.store.finish(
                rid,
                "UNKNOWN" if sent else "REJECTED",
                {
                    "reason": exc.code,
                    "reasons": exc.reasons,
                    "broker_confirmed": False,
                    "request": request,
                },
            )
            if sent:
                self.store.disarm(self.aid, "UNCERTAIN_ORDER_RECONCILIATION_REQUIRED", revoke=True)
        except Exception as exc:
            self.store.finish(
                rid,
                "UNKNOWN" if sent else "REJECTED",
                {
                    "reason": "EXECUTION_EXCEPTION",
                    "error_type": type(exc).__name__,
                    "broker_confirmed": False,
                    "request": request,
                },
            )
            self.store.disarm(self.aid, "EXECUTION_EXCEPTION", revoke=True)
        if sent:
            try:
                self.reconcile()
            except ExecutionBlocked as exc:
                self.store.event(self.aid, "POST_TRADE_RECONCILIATION_PENDING", {"reason": exc.code}, rid)
        self.emit("execution", {"command_id": rid, "state": self.store.command(rid)["state"]})
        return self.store.command(rid)

    def recover(self, *, if_needed=False):
        if if_needed and not self.store.has_commands_to_recover(self.aid):
            return
        self.require_identity()
        self.reconcile()
        # This is called serially by the account's sole MT5 worker, including after worker death.
        with self.db.connection() as c:
            c.execute(
                "UPDATE execution_commands SET state=CASE state WHEN 'SUBMITTING' THEN 'UNKNOWN' ELSE 'CANCELLED' END "
                "WHERE account_id=? AND state IN ('SUBMITTING','VALIDATING') AND json_extract(payload,'$.basket_live')=1",
                (self.aid,),
            )
        for command in self.store.unresolved_commands(self.aid):
            if command["state"] in ("PENDING", "PARTIALLY_FILLED"):
                order = command["result"].get("order")
                matches = [d for d in self.deals if d.order == order and d.type in (0, 1)]
                history = (self.mt5.history_orders_get(ticket=order)
                           if order and not any(o.ticket == order for o in self.orders) else None)
                final_order_state = None
                if history:
                    final_order_state = {
                        self.mt5.ORDER_STATE_CANCELED: "CANCELLED",
                        getattr(self.mt5, "ORDER_STATE_EXPIRED", 6): "EXPIRED",
                        getattr(self.mt5, "ORDER_STATE_REJECTED", 5): "REJECTED",
                    }.get(history[0].state)
                if matches:
                    filled = sum(number(d.volume) for d in matches)
                    requested = number(command["result"]["request"]["volume"])
                    fill_state = "FILLED" if filled >= requested - 1e-8 else "PARTIALLY_FILLED"
                    previous = command["result"]
                    if (command["state"] == fill_state and previous.get("filled_volume") == filled
                            and previous.get("deal") == matches[-1].ticket
                            and previous.get("pending_remainder_state") == final_order_state):
                        continue
                    self.store.finish(
                        command["id"],
                        fill_state,
                        {
                            **command["result"],
                            "deal": matches[-1].ticket,
                            "deal_evidence": plain(matches),
                            "position_id": matches[-1].position_id,
                            "filled_volume": filled,
                            "broker_confirmed": True,
                            **({"pending_remainder_state": final_order_state,
                                "broker_order_history": plain(history)} if final_order_state else {}),
                        },
                    )
                elif final_order_state:
                    self.store.finish(command["id"], final_order_state,
                                      {**command["result"], "broker_order_history": plain(history)})
            if command["state"] != "UNKNOWN":
                continue
            request = command["result"].get("request", {})
            if command["action"] == "ENTRY" and self.recover_invalid_stops(command, request):
                continue
            if command["action"] == "MODIFY":
                self.recover_position_modification(command, request)
                continue
            if command["action"] == "CANCEL" and request.get("order"):
                self.recover_cancellation(command, request)
                continue
            comment = "DTP-" + command["id"].replace("-", "")[:20]
            intent = command["payload"]
            position_id = intent.get("micro_profit_position") or intent.get("capture_whole")
            matches = [
                d for d in self.deals
                if d.comment == comment and d.magic == request.get("magic", MAGIC)
                and d.symbol == request.get("symbol")
                and (not position_id or (d.position_id == position_id and d.entry in (1, 3)
                                         and d.type == request.get("type")))
            ]
            if matches:
                self.store.finish(
                    command["id"],
                    "RECONCILED",
                    {
                        "source": "MT5_BROKER",
                        "broker_confirmed": True,
                        "deal": matches[-1].ticket,
                        "deal_evidence": plain(matches),
                        "order": matches[-1].order,
                        "position_id": matches[-1].position_id,
                        "filled_volume": sum(number(d.volume) for d in matches),
                        "request": request,
                    },
                )
            else:
                pending = [o for o in self.orders if o.comment == comment and o.magic == request.get("magic", MAGIC)
                           and o.symbol == request.get("symbol")]
                if pending:
                    self.store.finish(
                        command["id"],
                        "PENDING",
                        {
                            "source": "MT5_BROKER",
                            "broker_confirmed": True,
                            "order": pending[0].ticket,
                            "pending_order": plain(pending[0]),
                            "request": request,
                        },
                    )
        # No match is not evidence of non-execution. Leave UNKNOWN and require review.

    def recover_cancellation(self, command, request):
        m = self.mt5
        ticket = request["order"]
        if not request.get("symbol") or "magic" not in request or any(o.ticket == ticket for o in self.orders):
            return
        terminal_states = {m.ORDER_STATE_CANCELED: "CANCELLED", getattr(m, "ORDER_STATE_EXPIRED", 6): "EXPIRED",
                           getattr(m, "ORDER_STATE_FILLED", 4): "FILLED"}
        for order in m.history_orders_get(ticket=ticket) or ():
            if (order.ticket, order.symbol, order.magic) != (ticket, request["symbol"], request["magic"]):
                continue
            outcome = terminal_states.get(order.state)
            if outcome:
                state = "CANCELLED" if outcome == "CANCELLED" else "REJECTED"
                self.store.finish(command["id"], state, {
                    **command["result"], "source": "MT5_BROKER", "broker_confirmed": outcome == "CANCELLED",
                    "reason": "BROKER_ORDER_" + outcome, "broker_order_history": plain(order),
                }, expected_state="UNKNOWN")
            return

    def recover_invalid_stops(self, command, request):
        if not request or request.get("comment") != "DTP-" + command["id"].replace("-", "")[:20]:
            return False
        with self.db.read_connection() as c:
            records = c.execute(
                "SELECT id, payload FROM broker_responses WHERE account_id=? AND created>=? "
                "AND state='BROKER_RESPONSE' AND json_extract(payload,'$.command_id')=?",
                (self.aid, command["created"], command["id"]),
            ).fetchall()
        if not records:
            return False
        invalid_stops = getattr(self.mt5, "TRADE_RETCODE_INVALID_STOPS", 10016)
        for record in records:
            reply = json.loads(record["payload"]).get("response") or {}
            echo = reply.get("request") or {}
            if (reply.get("retcode") != invalid_stops or reply.get("order") != 0 or reply.get("deal") != 0
                    or any(echo.get(key) != value for key, value in request.items())):
                return False
        return self.store.finish(command["id"], "REJECTED", {
            **command["result"], "source": "MT5_BROKER", "broker_confirmed": False,
            "reason": f"BROKER_RETCODE_{invalid_stops}", "retcode": invalid_stops,
            "broker_comment": reply.get("comment"), "broker_response_evidence": records[-1]["id"],
        }, expected_state="UNKNOWN")

    def recover_position_modification(self, command, request):
        ticket, symbol = request.get("position"), request.get("symbol")
        if (request.get("action") != self.mt5.TRADE_ACTION_SLTP
                or not ticket or ticket != command["payload"].get("ticket") or not symbol):
            return
        result = {**command["result"], "source": "MT5_BROKER"}
        position = next((p for p in self.positions if ticket in (p.ticket, p.identifier)), None)
        if position is not None:
            if (position.symbol == symbol
                    and all(key in request and abs(getattr(position, key) - request[key]) < 1e-8
                            for key in ("sl", "tp"))):
                self.store.finish(command["id"], "MODIFIED", {
                    **result, "reason": "POSITION_LEVELS_RECONCILED",
                    "broker_confirmed": True, "position_evidence": plain(position),
                })
            return

        history = self.mt5.history_deals_get(position=ticket)
        if history is None:
            history = self.deals
        trades = {d.ticket: d for d in history if d.position_id == ticket and d.type in (0, 1)}
        if any(d.symbol != symbol or d.entry not in (0, 1, 3) for d in trades.values()):
            return
        opening = [d for d in trades.values() if d.entry == 0]
        closing = [d for d in trades.values() if d.entry in (1, 3)]
        # A confirmed full exit supersedes an unresolved SL/TP request. It
        # provides no evidence that the modification itself executed.
        if (any(d.order == ticket for d in opening) and closing
                and abs(sum(d.volume for d in opening) - sum(d.volume for d in closing)) < 1e-8):
            self.store.finish(command["id"], "CANCELLED", {
                **result, "reason": "POSITION_CLOSED_BEFORE_MODIFICATION_RECONCILIATION",
                "broker_confirmed": False, "position_close_evidence": plain(closing),
            })

    def strategy(self, payload, bars_model):
        self.baskets.on_bars(payload)
        if self.baskets.manager.enabled(self.aid):
            return
        if (
            not self.store.control(self.aid)["auto_enabled"]
            or payload.get("timeframe") != "M5"
            or payload.get("time_basis") != "UTC"
        ):
            return
        now = int(time.time())
        # Broker records also contain clock, spread and forming-candle metadata.
        # Keep the strict OHLC model while selecting only its declared fields.
        bars = [
            bars_model.model_validate({k: v for k, v in b.items() if k in bars_model.model_fields})
            for b in payload["bars"] if b.get("closed", True) and b["time"] + 300 <= now
        ]
        if not bars or self.last_strategy_bar.get(payload["symbol"]) == bars[-1].time:
            return
        self.last_strategy_bar[payload["symbol"]] = bars[-1].time
        from .strategy import aggregate_bars

        signal = evaluate(bars, aggregate_bars(bars, 3600, bars[-1].time + 300))
        evaluation_key = f"strategy_evaluations:{self.aid}"
        evaluations = self.db.setting(evaluation_key, {})
        evaluations[payload["symbol"]] = {
            "symbol": payload["symbol"], "timeframe": "M5", "source": payload.get("source"),
            "checked_at_utc": utc_now(), "closed_bar_time": bars[-1].time,
            "closed_bars": len(bars), "strategy_version": VERSION,
            "result": "NO_SETUP" if not signal else "EXPIRED_SETUP" if signal["expires_at"] <= now else "SETUP_FOUND",
        }
        self.db.set_setting(evaluation_key, evaluations)
        if not signal or signal["expires_at"] <= now:
            return
        try:
            self.require_micro_confirmation(payload['symbol'], signal['side'])
        except ExecutionBlocked as error:
            self.db.add('account_signal_decisions', {'reason': str(error)}, account_id=self.aid, state='REJECTED')
            return
        key = f"{self.aid}:{payload['symbol']}:{VERSION}:{signal['created_at']}"
        try:
            self.db.add(
                "signals",
                signal,
                account_id=self.aid,
                symbol=payload["symbol"],
                state="CANDIDATE",
                key=key,
            )
        except sqlite3.IntegrityError:
            return
        quote = self.mt5.symbol_info_tick(payload["symbol"])
        price = quote.ask if quote and signal["side"] == "BUY" else quote.bid if quote else 0
        if not float(signal["entry_low"]) <= price <= float(signal["entry_high"]):
            self.db.add(
                "account_signal_decisions",
                {"reason": "PRICE_OUTSIDE_ENTRY_ZONE", "signal": key},
                account_id=self.aid,
                state="REJECTED",
            )
            return
        rid, _ = self.store.submit(
            self.aid,
            "ENTRY",
            {
                "symbol": payload["symbol"],
                "side": signal["side"],
                "order_type": "MARKET",
                "stop_loss": signal["stop"],
                "take_profit": signal["target"],
                "automatic": True,
            },
            key,
        )
        self.execute(rid)

    def demo_acceptance(self, rid):
        command = self.store.claim(rid, self.aid)
        if not command:
            return
        report = {
            "source": "MT5_BROKER",
            "adapter_version": ADAPTER_VERSION,
            "started_at_utc": utc_now(),
            "passed": False,
            "steps": [],
        }
        ticket = None
        try:
            self.require_identity()
            self.store.gate(self.aid, acceptance=True, generation=command["payload"]["generation"])
            if self.config["mode"] != "DEMO":
                raise ExecutionBlocked("DEMO_ACCOUNT_REQUIRED")
            self.reconcile()
            if self.positions or self.orders:
                raise ExecutionBlocked("EMPTY_DEMO_ACCOUNT_REQUIRED_FOR_ACCEPTANCE")
            symbol = command["payload"]["symbol"]
            profile = RiskProfile.model_validate(self.store.account(self.aid)["risk"])
            deadline = time.monotonic() + 25
            while True:
                try:
                    spec, tick = self.quote(symbol, profile)
                    break
                except ExecutionBlocked as exc:
                    if exc.code != "STALE_QUOTE" or time.monotonic() > deadline:
                        raise
                    time.sleep(0.1)
            distance = max(
                spec.trade_stops_level * spec.point * 3,
                spec.trade_tick_size * 50,
                (tick.ask - tick.bid) * 3,
            )
            grid = spec.trade_tick_size

            def rounded(price):
                return round(round(price / grid) * grid, spec.digits)

            sl, tp = rounded(tick.bid - distance), rounded(tick.ask + distance * 2)
            p = {
                "symbol": symbol,
                "side": "BUY",
                "order_type": "MARKET",
                "volume": spec.volume_min,
                "stop_loss": sl,
                "take_profit": tp,
                "acceptance": True,
            }
            entry_id, _ = self.store.submit(self.aid, "ENTRY", p, rid + ":entry")
            entry = self.execute(entry_id)
            report["steps"].append(
                {"name": "entry", "command_id": entry_id, "state": entry["state"]}
            )
            if entry["state"] not in ("FILLED", "PARTIALLY_FILLED") or not entry["result"].get(
                "broker_confirmed"
            ):
                raise ExecutionBlocked(
                    "DEMO_ENTRY_NOT_CONFIRMED", [entry["result"].get("reason", entry["state"])]
                )
            report["entry_deal"] = entry["result"]["deal"]
            position_id = entry["result"]["position_id"]
            self.reconcile()
            position = next(
                (p for p in self.positions if p.identifier == position_id and p.magic == MAGIC),
                None,
            )
            if position is None:
                raise ExecutionBlocked("DEMO_POSITION_RECONCILIATION_FAILED")
            ticket = position.ticket
            modify_id, _ = self.store.submit(
                self.aid,
                "MODIFY",
                {"ticket": ticket, "stop_loss": rounded(sl + distance * .1), "take_profit": rounded(tp + distance)},
                rid + ":modify",
            )
            modified = self.execute(modify_id)
            report["steps"].append(
                {"name": "modify_sl_tp", "command_id": modify_id, "state": modified["state"]}
            )
            if modified["state"] != "MODIFIED":
                raise ExecutionBlocked("DEMO_MODIFICATION_NOT_CONFIRMED")
            close_id, _ = self.store.submit(self.aid, "CLOSE", {"ticket": ticket}, rid + ":close")
            closed = self.execute(close_id)
            report["steps"].append(
                {"name": "close", "command_id": close_id, "state": closed["state"]}
            )
            if closed["state"] != "FILLED" or not closed["result"].get("broker_confirmed"):
                raise ExecutionBlocked("DEMO_CLOSE_NOT_CONFIRMED")
            report["close_deal"] = closed["result"]["deal"]
            self.reconcile()
            if any(p.identifier == position_id for p in self.positions):
                raise ExecutionBlocked("DEMO_CLOSE_RECONCILIATION_FAILED")
            ticket = None
            # A deliberately invalid volume is checked by the broker without sending an order.
            bad = {**entry["result"]["request"], "volume": spec.volume_max + spec.volume_step}
            negative = self.mt5.order_check(bad)
            if negative is None or negative.retcode == 0:
                raise ExecutionBlocked("BROKER_REJECTION_TEST_NOT_CONFIRMED")
            report.update(
                passed=True,
                symbol=symbol,
                volume=entry["result"]["volume"],
                rejected_check_retcode=negative.retcode,
                position_id=position_id,
                finished_at_utc=utc_now(),
                identity=self.store.control(self.aid)["verification"]["identity"],
            )
            self.store.record_acceptance(self.aid, report)
            self.store.finish(rid, "ACCEPTANCE_PASSED", report)
        except ExecutionBlocked as exc:
            report.update(reason=exc.code, reasons=exc.reasons, finished_at_utc=utc_now())
            self.store.finish(rid, "ACCEPTANCE_FAILED", report)
        except Exception as exc:
            report.update(
                reason="ACCEPTANCE_EXCEPTION",
                error_type=type(exc).__name__,
                finished_at_utc=utc_now(),
            )
            self.store.finish(rid, "ACCEPTANCE_FAILED", report)
        finally:
            if ticket is not None:
                cleanup, _ = self.store.submit(
                    self.aid, "CLOSE", {"ticket": ticket}, rid + ":cleanup"
                )
                self.execute(cleanup)
            self.store.disarm(self.aid, "ACCEPTANCE_COMPLETE_REAUTHORIZE", revoke=True)
            self.emit("execution", {"command_id": rid, "state": self.store.command(rid)["state"]})
