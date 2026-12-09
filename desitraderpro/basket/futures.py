"""Independent USDⓈ-M account configuration and durable basket preflight."""

import hashlib
import json
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Literal
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..binance_accounts import BinanceAccounts, fingerprint
from ..binance_client import (
    ORIGINS,
    Credentials,
    Environment,
    ExchangeError,
    Row,
    number,
    object_row,
    rows,
)
from ..db import utc_now
from .live import ms, put_setting, setting
from .futures_signals import FuturesSignalSettings, FuturesSignals
from .futures_order_agent import entry_allocations
from .pairs import normalize, source_rows

Symbol = Literal["BTCUSDT", "XAUUSDT"]
Department = Literal["A", "B", "AB"]
SYMBOLS: tuple[Symbol, ...] = ("BTCUSDT", "XAUUSDT")
ORIGIN = ORIGINS["LIVE", "USDM"]
MAX_BOOK_AGE_MS = 5_000
DEFAULT_MINIMUM_FREE_USDT = Decimal("20")


class FuturesSymbolRisk(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    max_leverage: int | None = Field(None, ge=1, le=20)
    max_notional_usdt: Decimal | None = Field(None, gt=0, le=10000000, decimal_places=8)
    max_quantity: Decimal | None = Field(None, gt=0, le=10000000, decimal_places=8)
    max_entry_deviation_bps: Decimal | None = Field(None, gt=0, le=1000, decimal_places=3)
    cooldown_seconds: int = Field(0, ge=0, le=3600)
    entry_style: Literal["LIMIT_IOC", "MARKET"] = "LIMIT_IOC"
    market_enabled: bool | None = None
    pending_limit_enabled: bool | None = None
    pending_limit_entries: int = Field(1, ge=1, le=4)
    pending_limit_offset_bps: Decimal = Field(Decimal("5"), gt=0, le=1000, decimal_places=3)
    pending_limit_ttl_seconds: int = Field(30, ge=5, le=300)
    agent_enabled: bool = False

    def order_kinds(self):
        if self.market_enabled is None and self.pending_limit_enabled is None:
            return (self.entry_style,)
        return tuple(
            kind
            for enabled, kind in (
                (self.market_enabled, "MARKET"),
                (self.pending_limit_enabled, "LIMIT_GTD"),
            )
            if enabled
        )

    entries: int | None = Field(None, ge=2, le=5)
    margin_type: Literal["ISOLATED", "CROSSED"] = "ISOLATED"


class FuturesRisk(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    selected: bool = False
    btc_enabled: bool = True
    gold_enabled: bool = True
    mode: Literal["MEDIUM", "HIGH"] = "MEDIUM"
    minimum_entries: int = Field(2, ge=2, le=5)
    maximum_entries: int = Field(5, ge=2, le=5)
    entries_override: int | None = Field(None, ge=2, le=5)
    risk_percent: Decimal = Field(Decimal("0.25"), gt=0, le=2, decimal_places=3)
    max_loss_usdt: Decimal = Field(Decimal("10"), gt=0, le=1000000, decimal_places=8)
    max_notional_usdt: Decimal = Field(Decimal("200"), gt=0, le=10000000, decimal_places=8)
    max_account_notional_usdt: Decimal | None = Field(None, gt=0, le=10000000, decimal_places=8)
    max_concurrent_baskets: int = Field(2, ge=1, le=2)
    max_daily_loss_usdt: Decimal | None = Field(None, gt=0, le=10000000, decimal_places=8)
    max_drawdown_percent: Decimal | None = Field(None, gt=0, le=100, decimal_places=3)
    max_margin_utilization_percent: Decimal | None = Field(None, gt=0, le=100, decimal_places=3)
    symbols: dict[Symbol, FuturesSymbolRisk] = Field(default_factory=dict)
    max_leverage: int = Field(3, ge=1, le=20)
    minimum_free_usdt: Decimal = Field(
        DEFAULT_MINIMUM_FREE_USDT, ge=0, le=10000000, decimal_places=8
    )
    max_spread_bps: Decimal = Field(Decimal("8"), gt=0, le=100, decimal_places=3)
    max_slippage_bps: Decimal = Field(Decimal("10"), gt=0, le=100, decimal_places=3)
    trailing_enabled: bool = False
    trailing_callback_percent: Decimal = Field(
        Decimal("0.5"), ge=Decimal("0.1"), le=10, decimal_places=1
    )

    @model_validator(mode="after")
    def check_limits(self):
        if (
            self.minimum_entries > self.maximum_entries
            or (
                self.entries_override is not None
                and not self.minimum_entries <= self.entries_override <= self.maximum_entries
            )
            or any(
                value.entries is not None
                and not self.minimum_entries <= value.entries <= self.maximum_entries
                for value in self.symbols.values()
            )
        ):
            raise ValueError("Use an entry count within the configured minimum and maximum.")
        return self


class PreflightError(ValueError):
    """A fixed, displayable reason for failing to prepare an order plan."""


class AccountVerificationError(PreflightError):
    """Account-wide execution or identity failure."""


@dataclass(frozen=True, repr=False)
class FuturesCredentials(Credentials):
    environment: Environment


def require_futures_permissions(environment: Environment, flags: Row):
    required = ("account_trade",)
    if environment == "LIVE":
        required += ("key_trade", "withdrawals_disabled", "ip_restricted")
    if any(flags.get(name) is not True for name in required):
        raise AccountVerificationError(
            "Verify USD-M Futures trading permissions for this account and API key."
        )


def daily_performance(ledger: Row, revision: int, now: int) -> Row | None:
    today = now - now % 86_400_000
    if (
        ledger.get("revision") != revision
        or not ledger.get("complete")
        or ledger.get("since", now) > today
        or not 0 <= now - ledger.get("until", 0) <= 600_000
        or ledger["until"] < today
    ):
        return None
    totals: dict[str, Decimal] = {}
    assets = set()
    for row in ledger.get("rows", []):
        if not today <= row["timestamp"] <= ledger["until"]:
            continue
        assets.add(row["asset"])
        if row["asset"] != "USDT":
            continue
        symbol = row["symbol"]
        totals[symbol] = totals.get(symbol, Decimal(0)) + decimal(row["value"])
    return {
        "net_usdt": format(sum(totals.values()), "f"),
        "symbol_net_usdt": {symbol: format(value, "f") for symbol, value in totals.items()},
        "has_other_assets": bool(assets - {"USDT"}),
        "as_of": ledger["until"],
    }


def independent_signals(observations, now: int) -> list[Row]:
    """Normalize active publications independently and preserve their source IDs."""
    signals: dict[str, Row] = {}
    for department, row in observations:
        symbol = row.get("source_symbol")
        issued, expires = row.get("issued_at_ms"), row.get("expires_at_ms")
        if symbol not in SYMBOLS or type(issued) is not int or type(expires) is not int:
            continue
        try:
            source = {key: value for key, value in row.items() if key != "confidence"}
            signal = normalize(department, source, now, expires - issued)
            signal.pop("confidence", None)
            targets = row.get("targets", row.get("take_profit_references")) or []
            sign = 1 if signal["side"] == "BUY" else -1
            levels = [decimal(value) for value in targets[:3] if value is not None]
            if any(
                level <= 0 or sign * (level - decimal(signal["anchor"])) <= 0 for level in levels
            ):
                continue
            signal["targets"] = [float(value) for value in levels]
        except (TypeError, ValueError, OverflowError):
            continue
        if signal["target"] is None:
            continue
        signal_id = hashlib.sha256(
            json.dumps(
                [department, symbol, signal["original_signal_id"]], separators=(",", ":")
            ).encode()
        ).hexdigest()
        signals[signal_id] = {**signal, "id": signal_id, "symbol": symbol}
    return sorted(signals.values(), key=lambda item: (item["issued_ms"], item["id"]), reverse=True)


def find_signal(
    signals: list[Row], symbol: Symbol, department: Department | None, signal_id: str | None
) -> Row:
    eligible = [
        row
        for row in signals
        if row["symbol"] == symbol
        and (department is None or row["source_department"] == department)
        and (signal_id is None or row["id"] == signal_id)
    ]
    if not eligible:
        raise PreflightError("This signal is no longer active. Choose a current signal.")
    if signal_id is None and len(eligible) != 1:
        raise PreflightError("Choose a finalized A+B signal for this contract.")
    return eligible[0]


def decimal(value) -> Decimal:
    try:
        result = Decimal(str(value))
        if result.is_finite():
            return result
    except (InvalidOperation, ValueError):
        pass
    raise PreflightError("The exchange returned an invalid numeric value.")


def margin_after_reserve(balance: Row, reserve: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    if any(balance.get(key) is None for key in ("equity", "wallet", "available")):
        raise PreflightError("Binance has not reported complete USDT margin data.")
    equity, wallet, free = (decimal(balance[key]) for key in ("equity", "wallet", "available"))
    if wallet == 0 and equity == 0 and free == 0:
        raise PreflightError(
            "The Binance USDⓈ-M Futures wallet has 0 USDT. Funds are required to start trading."
        )
    if min(equity, wallet) <= 0:
        raise PreflightError("The account lacks usable USDT equity or wallet balance.")
    if free <= reserve:
        raise PreflightError(
            f"Available margin must exceed the {reserve:f} USDT free-margin reserve."
        )
    return equity, wallet, free - reserve


def require_usdt_margin(balances: list[Row] | None, reserve: Decimal) -> Row:
    balance = next((row for row in balances or [] if row["asset"] == "USDT"), None)
    if balance is None:
        raise PreflightError(
            "Binance has not reported a USDT Futures balance. Refresh the account."
        )
    margin_after_reserve(balance, reserve)
    return balance


def floor(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_FLOOR) * step


def ceil(value: Decimal, step: Decimal) -> Decimal:
    return (value / step).to_integral_value(rounding=ROUND_CEILING) * step


def plan_orders(
    signal: Row,
    rules: Row,
    book: Row,
    balance: Row,
    config: Row,
    fee_rate: Decimal,
    leverage_bracket_cap: Decimal,
    risk: FuturesRisk,
    now: int,
) -> Row:
    if signal["expires_ms"] <= now:
        raise PreflightError("The selected signal expired before planning completed.")
    symbol_risk = risk.symbols.get(signal["symbol"], FuturesSymbolRisk())
    if (
        config.get("symbol") != signal["symbol"]
        or config.get("marginType") != symbol_risk.margin_type
    ):
        raise PreflightError(
            f"Set {symbol_risk.margin_type.lower()} margin for this contract in Binance."
        )
    leverage_cap = min(risk.max_leverage, symbol_risk.max_leverage or risk.max_leverage)
    leverage = config.get("leverage")
    if type(leverage) is not int or not 1 <= leverage <= leverage_cap:
        raise PreflightError("The Binance account's leverage exceeds the configured cap.")
    if not Decimal(0) <= fee_rate < Decimal("0.1") or leverage_bracket_cap <= 0:
        raise PreflightError("Current account fee or leverage limits are unavailable.")
    if type(book.get("T")) is not int or not -1000 <= now - book["T"] <= MAX_BOOK_AGE_MS:
        raise PreflightError("The Binance order book is stale.")
    if not book.get("asks") or not book.get("bids"):
        raise PreflightError("The Binance order book has no executable quotes.")
    bid, ask = (decimal(book[side][0][0]) for side in ("bids", "asks"))
    if not 0 < bid <= ask:
        raise PreflightError("The Binance order book has invalid quotes.")
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid * 10000
    if spread > risk.max_spread_bps:
        raise PreflightError("The current spread exceeds the account limit.")

    filters = {r["filterType"]: r for r in rows(rules.get("filters"))}
    kinds = symbol_risk.order_kinds()
    if not kinds:
        raise PreflightError("Enable Market or Pending Limit orders for this contract.")
    lot_types = {kind: "MARKET_LOT_SIZE" if kind == "MARKET" else "LOT_SIZE" for kind in kinds}
    if not {"PRICE_FILTER", "MIN_NOTIONAL", *lot_types.values()}.issubset(filters):
        raise PreflightError("Required Binance lot, price or notional filters are unavailable.")
    price_filter = filters["PRICE_FILTER"]
    tick = decimal(price_filter["tickSize"])
    notional_min = decimal(filters["MIN_NOTIONAL"].get("notional"))
    lots = {
        kind: tuple(decimal(filters[lot_type][field]) for field in ("minQty", "maxQty", "stepSize"))
        for kind, lot_type in lot_types.items()
    }
    if not (
        tick > 0
        and notional_min > 0
        and all(0 < minimum <= maximum and step > 0 for minimum, maximum, step in lots.values())
    ):
        raise PreflightError("The Binance contract has invalid quantity or price filters.")

    is_buy = signal["side"] == "BUY"
    reference, quoted = decimal(signal["anchor"]), ask if is_buy else bid
    if (
        symbol_risk.max_entry_deviation_bps is not None
        and abs(quoted - reference) / reference * 10000 > symbol_risk.max_entry_deviation_bps
    ):
        raise PreflightError("The executable quote exceeds this contract's entry deviation limit.")
    slip = risk.max_slippage_bps / 10000
    # Preserve both the reference-price and current-quote caps. Never round the
    # price outward beyond the configured worst executable price.
    worst = (
        floor(min(reference, quoted) * (1 + slip), tick)
        if is_buy
        else ceil(max(reference, quoted) * (1 - slip), tick)
    )
    stop = floor(decimal(signal["stop"]), tick) if is_buy else ceil(decimal(signal["stop"]), tick)
    target = (
        ceil(decimal(signal["target"]), tick) if is_buy else floor(decimal(signal["target"]), tick)
    )
    low, high = decimal(price_filter["minPrice"]), decimal(price_filter["maxPrice"])
    prices = {kind: worst for kind in kinds}
    if "LIMIT_GTD" in kinds:
        offset = symbol_risk.pending_limit_offset_bps / 10000
        prices["LIMIT_GTD"] = (
            floor(min(reference * (1 - offset), ask - tick), tick)
            if is_buy
            else ceil(max(reference * (1 + offset), bid + tick), tick)
        )
    current_protected = stop < bid <= ask < target if is_buy else target < bid <= ask < stop
    immediate = any(kind != "LIMIT_GTD" for kind in kinds)
    if (
        not current_protected
        or not all(
            value > 0 and (not low or value >= low) and (not high or value <= high)
            for value in (stop, target, *prices.values())
        )
        or not all(min(stop, target) < price < max(stop, target) for price in prices.values())
        or immediate
        and not (ask <= worst if is_buy else worst <= bid)
    ):
        raise PreflightError("Current price, protective levels or slippage cap prevent entry.")

    equity, wallet, free_after_reserve = margin_after_reserve(balance, risk.minimum_free_usdt)
    max_loss = min(risk.max_loss_usdt, min(equity, wallet) * risk.risk_percent / 100)
    # Sizing reserves entry and exit commissions and adverse exit slippage.
    adverse_exit = stop * (1 - slip if is_buy else 1 + slip)
    unit_risk = max(
        abs(price - adverse_exit) + fee_rate * (price + adverse_exit) for price in prices.values()
    )
    max_price = max(*prices.values(), quoted, adverse_exit)
    margin_per_unit = max_price * (Decimal(1) / leverage + 2 * fee_rate)
    trade_notional_cap = min(
        risk.max_notional_usdt,
        symbol_risk.max_notional_usdt or risk.max_notional_usdt,
        leverage_bracket_cap,
        decimal(config.get("maxNotionalValue")),
    )
    qty_budget = min(
        max_loss / unit_risk, free_after_reserve / margin_per_unit, trade_notional_cap / max_price
    )
    if symbol_risk.max_quantity is not None:
        qty_budget = min(qty_budget, symbol_risk.max_quantity)
    if risk.max_margin_utilization_percent is not None:
        margin_cap = equity * risk.max_margin_utilization_percent / 100
        current_margin = max(Decimal(0), equity - decimal(balance["available"]))
        free_after_reserve = min(free_after_reserve, margin_cap - current_margin)
        qty_budget = min(qty_budget, free_after_reserve / margin_per_unit)
    min_count = risk.minimum_entries
    preferred_count = symbol_risk.entries or risk.entries_override
    if preferred_count is None:
        ideal = 3 if risk.mode == "MEDIUM" else 5
        count = min(risk.maximum_entries, max(min_count, ideal))
    else:
        count = min_count = preferred_count
    levels = book["asks" if is_buy else "bids"]
    depth = sum(
        (
            size
            for level, size in ((decimal(p), decimal(q)) for p, q in levels)
            if size > 0 and (0 < level <= worst if is_buy else level >= worst)
        ),
        Decimal(0),
    )

    if len(kinds) == 2 and symbol_risk.pending_limit_entries >= count:
        raise PreflightError(
            "Allocate at least one entry to Market when both order types are enabled."
        )
    orders = []
    total = Decimal(0)
    size_valid = False
    for candidate_count in range(count, min_count - 1, -1):
        quantities = {
            kind: floor(min(qty_budget / candidate_count, maximum), step)
            for kind, (_, maximum, step) in lots.items()
        }
        if any(
            quantities[kind] < minimum or quantities[kind] * prices[kind] < notional_min
            for kind, (minimum, _, _) in lots.items()
        ):
            continue
        size_valid = True
        for allocation in entry_allocations(
            kinds, candidate_count, symbol_risk.pending_limit_entries, symbol_risk.agent_enabled
        ):
            if sum(quantities[kind] for kind in allocation if kind != "LIMIT_GTD") > depth:
                continue
            orders = [
                {
                    "kind": kind,
                    "quantity": format(quantities[kind], "f"),
                    "price": format(prices[kind], "f") if kind != "MARKET" else None,
                }
                for kind in allocation
            ]
            total = sum(quantities[kind] for kind in allocation)
            break
        if orders:
            break
    if not orders:
        if size_valid:
            raise PreflightError(
                "Executable order-book depth cannot support the requested order mix."
            )
        raise PreflightError(
            "Risk or margin cannot support the minimum entries at exchange limits."
        )
    pending_count = sum(order["kind"] == "LIMIT_GTD" for order in orders)
    quantities_used = {order["quantity"] for order in orders}
    return {
        "symbol": signal["symbol"],
        "side": signal["side"],
        "entry_count": len(orders),
        "quantity_per_entry": orders[0]["quantity"] if len(quantities_used) == 1 else None,
        "entry_orders": orders,
        "pending_limit_ttl_seconds": symbol_risk.pending_limit_ttl_seconds,
        "orchestration": {
            "enabled": symbol_risk.agent_enabled,
            "policy": "DEPTH_AWARE_RULES" if symbol_risk.agent_enabled else "FIXED_ALLOCATION",
            "market_entries": sum(order["kind"] == "MARKET" for order in orders),
            "pending_limit_entries": pending_count,
            "executable_depth": format(depth, "f"),
        },
        "limit": format(worst, "f"),
        "stop": format(stop, "f"),
        "target": format(target, "f"),
        "notional_usdt": format(total * max_price, "f"),
        "estimated_risk_usdt": format(total * unit_risk, "f"),
        "margin_reservation_usdt": format(total * margin_per_unit, "f"),
        "free_margin_budget_usdt": format(free_after_reserve, "f"),
        "account_equity_usdt": format(equity, "f"),
        "spread_bps": format(spread.quantize(Decimal("0.001")), "f"),
        "leverage": leverage,
        "margin_type": symbol_risk.margin_type,
        "strategy": "MARKET_AND_LIMIT" if len(kinds) == 2 else kinds[0],
        "trailing_enabled": risk.trailing_enabled,
        "trailing_callback_percent": (
            format(risk.trailing_callback_percent, "f") if risk.trailing_enabled else None
        ),
    }


class FuturesBaskets:
    def __init__(self, accounts: BinanceAccounts, terminal):
        self.accounts = accounts
        self.db = accounts.db
        self.client = accounts.client
        self.terminal = terminal
        self.signals = FuturesSignals(self.db)
        self.market_locks = {environment: threading.Lock() for environment in ("DEMO", "LIVE")}
        self.market: dict[Environment, tuple[float, dict[str, Row]]] = {}

    @staticmethod
    def key(account_id: str) -> str:
        return f"binance_usdm_basket:{account_id}"

    def contracts(self, environment: Environment = "LIVE"):
        with self.market_locks[environment]:
            cached = self.market.get(environment)
            if cached and time.monotonic() - cached[0] < 90:
                return cached[1]
            info = object_row(
                self.client._http(ORIGINS[environment, "USDM"], "/fapi/v1/exchangeInfo", 1)
            )
            contracts = {
                item["symbol"]: item
                for item in rows(info.get("symbols"))
                if item.get("symbol") in SYMBOLS
                and item.get("marginAsset") == "USDT"
                and item.get("quoteAsset") == "USDT"
            }
            self.market[environment] = (time.monotonic(), contracts)
            return contracts

    def _account(self, account_id: str):
        account = self.accounts._account(account_id)
        if account["product"] != "USDM":
            raise HTTPException(409, "This basket engine requires a USD-M Futures account.")
        return account

    def save(self, account_id: str, risk: FuturesRisk):
        with self.accounts.exclusive(account_id), self.db.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._account(account_id)
            previous = setting(db, self.key(account_id), {})
            value = {**risk.model_dump(mode="json"), "revision": previous.get("revision", 0) + 1}
            put_setting(db, self.key(account_id), value)
            self.accounts._audit(db, "USD_M_BASKET_SETTINGS", account_id)
        return value

    def source_signals(self, now):
        return independent_signals(source_rows(self.terminal, now), now)

    def active_signals(self):
        now = ms()
        return self.signals.update(self.source_signals(now), now)

    @staticmethod
    def signal_status(signals):
        return {
            symbol: {
                department: [
                    row
                    for row in signals
                    if row["symbol"] == symbol and row["source_department"] == department
                ]
                for department in ("A", "B")
            }
            for symbol in SYMBOLS
        }

    def recent_signals(self):
        recent: dict[str, dict[str, Row]] = {symbol: {} for symbol in SYMBOLS}
        scalping = self.terminal.scalping
        for department, service, lock in (
            ("A", scalping, scalping.condition),
            ("B", self.terminal, self.terminal._condition),
        ):
            with lock:
                for row in service.history:
                    symbol, issued = row.get("source_symbol"), row.get("issued_at_ms")
                    if symbol not in SYMBOLS or type(issued) is not int:
                        continue
                    if row.get("action") not in ("BUY", "SELL"):
                        continue
                    previous = recent[symbol].get(department)
                    if previous is None or previous["issued_ms"] < issued:
                        recent[symbol][department] = {"side": row["action"], "issued_ms": issued}
        return recent

    def account_status(self, accounts: list[Row]) -> list[Row]:
        defaults = FuturesRisk.model_validate({}).model_dump(mode="json")
        result = []
        with self.db.read_connection() as db:
            for account in accounts:
                if account["product"] != "USDM" or account["environment"] != "LIVE":
                    continue
                risk = {**defaults, **setting(db, self.key(account["id"]), {})}
                funding_issue = None
                if not account["stale"]:
                    try:
                        require_usdt_margin(account["balances"], decimal(risk["minimum_free_usdt"]))
                    except PreflightError as exc:
                        funding_issue = str(exc)
                ledger = setting(db, "performance_binance:" + account["id"], {})
                revision = db.execute(
                    "SELECT revision FROM binance_accounts WHERE id=?", (account["id"],)
                ).fetchone()
                daily = daily_performance(ledger, revision[0], ms()) if revision else None
                result.append(
                    {**account, "risk": risk, "funding_issue": funding_issue, "daily_pnl": daily}
                )
        return result

    @staticmethod
    def confirmation_status(sources, recent, finals, window, enabled):
        if not enabled:
            return "Binance final signals are disabled."
        if finals:
            return "Department A and B confirmed the same direction."
        a, b = sources["A"], sources["B"]
        if not a or not b:
            if not a and not b and recent.get("A") and recent.get("B"):
                return "Neither department has a current eligible signal. The last publications are historical."
            missing = " and ".join(name for name, rows in (("A", a), ("B", b)) if not rows)
            return f"Waiting for a current eligible signal from Department {missing}."
        if not any(left["side"] == right["side"] for left in a for right in b):
            return "The current Department A and B signals point in opposite directions."
        if not any(
            left["side"] == right["side"]
            and abs(left["issued_ms"] - right["issued_ms"]) <= window * 1000
            for left in a
            for right in b
        ):
            return f"Matching directions were issued more than {window} seconds apart."
        return "Waiting for a fresh, unused pair from Department A and B."

    def status(self):
        account_status = self.account_status(self.accounts.list()["accounts"])
        with self.db.read_connection() as db:
            plans = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM binance_usdm_basket_preflights ORDER BY created DESC,id DESC LIMIT 30"
                )
            ]
        now = ms()
        sources = self.source_signals(now)
        status_by_symbol = self.signal_status(sources)
        recent = self.recent_signals()
        settings = self.signals.settings()
        panels = self.signals.panels(self.signals.update(sources, now), now)
        for symbol in SYMBOLS:
            panel = panels[symbol]
            panel["confirmation_message"] = self.confirmation_status(
                status_by_symbol[symbol],
                recent[symbol],
                panel["active"],
                settings.window_seconds,
                settings.enabled,
            )
        return {
            "entry_state": "PREFLIGHT_ONLY",
            "accounts": account_status,
            "signals": status_by_symbol,
            "recent_signals": recent,
            "final_signals": panels,
            "signal_settings": settings.model_dump(),
            "preflights": plans,
        }

    def markets(self, environment: Environment = "LIVE"):
        contracts = self.contracts(environment)
        return {
            symbol: {
                "status": contracts.get(symbol, {}).get("status"),
                "contract_type": contracts.get(symbol, {}).get("contractType"),
            }
            for symbol in SYMBOLS
        }

    def credentials(self, account: Row) -> FuturesCredentials:
        account_id = account["id"]
        with self.db.read_connection() as db:
            row = db.execute(
                "SELECT ciphertext FROM binance_credentials WHERE account_id=?", (account_id,)
            ).fetchone()
        if row is None:
            raise PreflightError("The Binance account needs valid saved credentials.")
        try:
            creds = self.accounts.vault.decrypt(row["ciphertext"])
        except (RuntimeError, OSError, ValueError, TypeError):
            raise PreflightError("The Windows credential vault could not open this key.") from None
        return FuturesCredentials(creds.key, creds.secret, account["environment"])

    def verify_market_quote(self, credential: FuturesCredentials, plan: Row):
        origin = ORIGINS[credential.environment, "USDM"]
        quote = object_row(
            self.client._http(
                origin, "/fapi/v1/ticker/bookTicker", 2, urlencode({"symbol": plan["symbol"]})
            )
        )
        if (
            quote.get("symbol") != plan["symbol"]
            or type(quote.get("time")) is not int
            or not -1000 <= ms() - quote["time"] <= MAX_BOOK_AGE_MS
        ):
            raise PreflightError("No fresh Binance quote for this market entry.")
        bid, ask = decimal(quote.get("bidPrice")), decimal(quote.get("askPrice"))
        stop, target, cap = (decimal(plan[field]) for field in ("stop", "target", "limit"))
        buy = plan["side"] == "BUY"
        protected = 0 < stop < bid <= ask < target if buy else 0 < target < bid <= ask < stop
        has_market = plan.get("strategy") in ("MARKET", "MARKET_AND_LIMIT")
        if not protected or has_market and not (ask <= cap if buy else cap <= bid):
            raise PreflightError("The Binance quote moved outside the planned entry range.")
        for order in plan.get("entry_orders", ()):
            if order["kind"] == "LIMIT_GTD":
                price = decimal(order["price"])
                if not (price < ask if buy else price > bid):
                    raise PreflightError(
                        "The pending limit price would cross the current order book."
                    )

    def prepare(
        self,
        account_id: str,
        symbol: Symbol,
        department: Department | None,
        signal_id: str | None,
        *,
        locked: bool = False,
        reuse: bool = True,
    ):
        with nullcontext() if locked else self.accounts.exclusive(account_id):
            account = self._account(account_id)
            saved = self.db.setting(self.key(account_id), {})
            risk = FuturesRisk.model_validate(
                {key: value for key, value in saved.items() if key != "revision"}
            )
            if not risk.selected or not (
                risk.btc_enabled if symbol == "BTCUSDT" else risk.gold_enabled
            ):
                raise PreflightError("Select this account and contract for basket planning first.")
            if department not in (None, "AB"):
                raise PreflightError("Only finalized A+B signals are eligible for Binance Futures.")
            signal = find_signal(self.active_signals(), symbol, "AB", signal_id)
            public = self.accounts._public(account)
            if public["stale"] or not public["enabled"]:
                raise PreflightError("Connect and refresh this Binance account first.")
            creds = self.credentials(account)
            environment = creds.environment
            origin = ORIGINS[environment, "USDM"]
            identity, snapshot = self.client.snapshot(environment, "USDM", creds)
            if not identity or fingerprint(identity) != account["identity_hash"]:
                raise AccountVerificationError("Binance returned a different account identity.")
            require_futures_permissions(environment, snapshot["permissions"])
            if any(row["symbol"] == symbol for row in snapshot["positions"] + snapshot["orders"]):
                raise PreflightError(
                    "This account already has a position or an order on the contract."
                )
            balance = require_usdt_margin(snapshot["balances"], risk.minimum_free_usdt)
            rules = self.contracts(environment).get(symbol)
            kinds = risk.symbols.get(symbol, FuturesSymbolRisk()).order_kinds()
            if not kinds:
                raise PreflightError("Enable Market or Pending Limit orders for this contract.")
            required_types = {"MARKET" if kind == "MARKET" else "LIMIT" for kind in kinds}
            required_tif = {
                kind.removeprefix("LIMIT_") for kind in kinds if kind.startswith("LIMIT_")
            }
            if (
                not rules
                or rules.get("status") != "TRADING"
                or not required_types.issubset(rules.get("orderTypes", []))
                or not required_tif.issubset(rules.get("timeInForce", []))
            ):
                raise PreflightError(f"{symbol} does not support the configured entry orders.")
            configs = rows(
                self.client._signed(
                    origin, "USDM", "/fapi/v1/symbolConfig", 5, creds, symbol=symbol
                )
            )
            config = next((item for item in configs if item.get("symbol") == symbol), None)
            if config is None:
                raise PreflightError("The Futures contract is unavailable on this account.")
            brackets = object_row(
                self.client._signed(
                    origin, "USDM", "/fapi/v1/leverageBracket", 1, creds, symbol=symbol
                )
            )
            bracket_cap = max(
                (
                    decimal(item.get("notionalCap"))
                    for item in rows(brackets.get("brackets"))
                    if type(item.get("initialLeverage")) is int
                    and type(config.get("leverage")) is int
                    and item["initialLeverage"] >= config["leverage"]
                ),
                default=Decimal(0),
            )
            commission = object_row(
                self.client._signed(
                    origin, "USDM", "/fapi/v1/commissionRate", 20, creds, symbol=symbol
                )
            )
            book = object_row(
                self.client._http(
                    origin, "/fapi/v1/depth", 2, urlencode({"symbol": symbol, "limit": 20})
                )
            )
            current_signal = find_signal(
                self.active_signals(), symbol, signal["source_department"], signal["id"]
            )
            if any(
                current_signal[key] != signal[key] for key in ("side", "anchor", "stop", "target")
            ):
                raise PreflightError("The selected signal changed during account validation.")
            signal = current_signal
            plan = plan_orders(
                signal,
                rules,
                book,
                balance,
                config,
                decimal(number(commission, "takerCommissionRate")),
                bracket_cap,
                risk,
                ms(),
            )
            now = utc_now()
            report = {
                "id": str(uuid4()),
                "account_id": account_id,
                "signal": signal,
                "plan": plan,
                "created": now,
                "state": "PREPARED",
                "config_revision": saved["revision"],
            }
            with self.db.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                prior = db.execute(
                    """SELECT payload FROM binance_usdm_basket_preflights
                       WHERE account_id=? AND signal_id=? AND config_revision=?""",
                    (account_id, signal["id"], saved["revision"]),
                ).fetchone()
                if prior:
                    return json.loads(prior[0]) if reuse else report
                db.execute(
                    "INSERT INTO binance_usdm_basket_preflights VALUES(?,?,?,?,?,?,?)",
                    (
                        report["id"],
                        account_id,
                        signal["id"],
                        symbol,
                        saved["revision"],
                        json.dumps(report),
                        now,
                    ),
                )
                self.accounts._audit(
                    db, "USD_M_BASKET_PREPARED", account_id, symbol=symbol, basket_id=report["id"]
                )
            return report


def register_futures(app: FastAPI, engine: FuturesBaskets, execution, operator: Callable):
    from .futures_execution import LiveStart

    router = APIRouter(prefix="/api/v1/basket-engine/futures", dependencies=[Depends(operator)])

    @router.get("")
    def status():
        result = engine.status()
        live = execution.read()
        if live["available"]:
            result["entry_state"] = "ENTRIES_ENABLED" if live["enabled_accounts"] else "ENTRIES_OFF"
        return {**result, "execution": live}

    @router.get("/accounts/{account_id}/execution/verify")
    def verify(account_id: str):
        try:
            return execution.verify_account(account_id)
        except PreflightError as exc:
            raise HTTPException(409, str(exc)) from None
        except ExchangeError as exc:
            raise HTTPException(503, str(exc)) from None

    @router.post("/accounts/{account_id}/execution/start")
    def start(account_id: str, body: LiveStart):
        try:
            return execution.start_account(account_id, body.confirmation)
        except PreflightError as exc:
            raise HTTPException(409, str(exc)) from None
        except ExchangeError as exc:
            raise HTTPException(503, str(exc)) from None

    @router.post("/accounts/{account_id}/execution/stop")
    def stop(account_id: str):
        engine._account(account_id)
        execution.stop_account(account_id)
        return execution.read()

    @router.post("/accounts/{account_id}/baskets/{basket_id}/close", status_code=202)
    def close_basket(account_id: str, basket_id: str):
        engine._account(account_id)
        return execution.request_close(account_id, basket_id)

    @router.post("/accounts/{account_id}/baskets/{basket_id}/cancel-pending", status_code=202)
    def cancel_pending(account_id: str, basket_id: str):
        engine._account(account_id)
        return execution.request_cancel_pending(account_id, basket_id)

    @router.put("/settings")
    def configure_signals(body: FuturesSignalSettings):
        saved = engine.signals.save(body)
        execution.stop_all(
            "Futures signal settings changed. Review and explicitly start the account again."
        )
        return saved

    @router.get("/markets")
    def markets(environment: Literal["LIVE"] = "LIVE"):
        try:
            return engine.markets(environment)
        except ExchangeError as exc:
            raise HTTPException(503, str(exc)) from None

    @router.put("/accounts/{account_id}")
    def configure(account_id: str, body: FuturesRisk):
        return engine.save(account_id, body)

    @router.post("/accounts/{account_id}/preflight/{symbol}")
    def prepare(
        account_id: str,
        symbol: Symbol,
        department: Department | None = None,
        signal_id: str | None = None,
    ):
        try:
            return engine.prepare(account_id, symbol, department, signal_id)
        except PreflightError as exc:
            raise HTTPException(409, str(exc)) from None
        except ExchangeError as exc:
            raise HTTPException(503, str(exc)) from None
        except (TypeError, KeyError, IndexError, InvalidOperation):
            raise HTTPException(
                503, "Exchange data needed for this preflight is incomplete."
            ) from None

    app.include_router(router)
