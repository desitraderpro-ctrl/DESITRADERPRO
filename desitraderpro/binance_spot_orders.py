"""Live Spot limit orders, with local intent and exchange-backed reconciliation."""

import json
import sqlite3
import time
from collections.abc import Callable
from decimal import Decimal, localcontext
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .binance_accounts import BinanceAccounts, fingerprint
from .binance_client import (
    SPOT_LIVE,
    Credentials,
    ExchangeError,
    Row,
    identifier,
    number,
    object_row,
    rows,
)
from .db import utc_now

EXCHANGE_STATES = {
    "NEW",
    "PARTIALLY_FILLED",
    "FILLED",
    "CANCELED",
    "PENDING_CANCEL",
    "REJECTED",
    "EXPIRED",
    "EXPIRED_IN_MATCH",
}
PENDING_SQL = "'SUBMITTING','UNKNOWN','NEW','PARTIALLY_FILLED','PENDING_CANCEL'"
DEFINITIVE_REJECTIONS = {"order_rejected", "access", "signature", "time"}
SYMBOL = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{2,30}$")]
AMOUNT = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,20}(\.[0-9]{1,18})?$")]
CONFIRMED = Literal[True]
NOT_CONFIRMED = (
    "Binance order status is uncertain. Reconcile this order before submitting another one."
)


class Activation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: SYMBOL
    max_order_value: AMOUNT
    max_open_orders: Annotated[int, Field(ge=1, le=100)]
    confirmed: CONFIRMED


class LimitOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: SYMBOL
    side: Literal["BUY", "SELL"]
    quantity: AMOUNT
    price: AMOUNT
    request_id: UUID
    confirmed: CONFIRMED


class Confirm(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: CONFIRMED


class BinanceSpotOrders:
    def __init__(self, accounts: BinanceAccounts):
        self.accounts = accounts
        self.db = accounts.db
        self.client = accounts.client
        self.sessions: dict[str, Row] = {}

    def _context(self, account_id: str) -> tuple[sqlite3.Row, Credentials]:
        with self.db.read_connection() as conn:
            row = conn.execute(
                """SELECT a.*, c.ciphertext FROM binance_accounts a
                   LEFT JOIN binance_credentials c ON c.account_id=a.id WHERE a.id=?""",
                (account_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "Binance account not found")
        if row["environment"] != "LIVE" or row["product"] != "SPOT":
            raise HTTPException(409, "This order route requires a Binance production Spot account.")
        if not row["enabled"]:
            raise HTTPException(409, "Connect this Binance account before managing orders.")
        try:
            creds = self.accounts.vault.decrypt(row["ciphertext"])
        except (RuntimeError, OSError, ValueError, TypeError):
            raise HTTPException(409, "Update the saved Binance credentials.") from None
        return row, creds

    def _permissions(self, row: sqlite3.Row, creds: Credentials) -> Row:
        identity, snapshot = self.client.snapshot("LIVE", "SPOT", creds)
        if not identity or (row["identity_hash"] and fingerprint(identity) != row["identity_hash"]):
            raise HTTPException(422, "The Binance Spot account identity could not be verified.")
        permissions = snapshot["permissions"]
        if permissions["key_trade"] is not True or permissions["account_trade"] is not True:
            raise HTTPException(409, "Enable Spot trading for this Binance API key and account.")
        return snapshot

    def _market(self, symbol: str) -> Row:
        response = object_row(
            self.client._http(
                SPOT_LIVE,
                "/api/v3/exchangeInfo",
                20,
                "symbol=" + symbol,
            )
        )
        definitions = rows(response.get("symbols"))
        market = next((item for item in definitions if item.get("symbol") == symbol), None)
        if (
            market is None
            or market.get("status") != "TRADING"
            or market.get("isSpotTradingAllowed") is not True
            or "LIMIT" not in market.get("orderTypes", [])
        ):
            raise HTTPException(422, "This symbol is unavailable for Binance Spot limit orders.")
        return market

    def _records(self, account_id: str) -> list[Row]:
        with self.db.read_connection() as conn:
            records = conn.execute(
                f"""SELECT * FROM binance_spot_orders WHERE account_id=?
                    ORDER BY CASE WHEN state IN ({PENDING_SQL}) THEN 0 ELSE 1 END, created DESC
                    LIMIT 100""",
                (account_id,),
            ).fetchall()
        return [self._public(row) for row in records]

    @staticmethod
    def _public(row: sqlite3.Row) -> Row:
        result = dict(row)
        result["fills"] = json.loads(result.pop("fills_json"))
        return result

    def _record(self, account_id: str, client_id: str) -> Row | None:
        with self.db.read_connection() as conn:
            row = conn.execute(
                "SELECT * FROM binance_spot_orders WHERE account_id=? AND client_id=?",
                (account_id, client_id),
            ).fetchone()
        return self._public(row) if row else None

    def view(self, account_id: str) -> Row:
        row = self.accounts._account(account_id)
        session = self.sessions.get(account_id)
        active = bool(session and session["revision"] == row["revision"] and row["enabled"])
        session_view = (
            {key: value for key, value in session.items() if key != "revision"}
            if active and session
            else None
        )
        return {"activation": session_view, "orders": self._records(account_id)}

    def activate(self, account_id: str, request: Activation) -> Row:
        if Decimal(request.max_order_value) <= 0:
            raise HTTPException(422, "Enter a positive maximum order value.")
        with self.accounts.exclusive(account_id):
            row, creds = self._context(account_id)
            try:
                market = self._market(request.symbol)
                self._permissions(row, creds)
                quote = identifier(market, "quoteAsset")
            except ExchangeError as exc:
                raise HTTPException(422, str(exc)) from None
            with self.db.connection() as conn:
                self.accounts._audit(
                    conn, "SPOT_TRADING_ENABLED", account_id, symbol=request.symbol
                )
            self.sessions[account_id] = {
                "revision": row["revision"],
                "symbol": request.symbol,
                "quote_asset": quote,
                "max_order_value": request.max_order_value,
                "max_open_orders": request.max_open_orders,
            }
            return self.view(account_id)

    def deactivate(self, account_id: str) -> Row:
        with self.accounts.exclusive(account_id):
            self.accounts._account(account_id)
            self.sessions.pop(account_id, None)
            with self.db.connection() as conn:
                self.accounts._audit(conn, "SPOT_TRADING_DISABLED", account_id)
            return self.view(account_id)

    def submit(self, account_id: str, request: LimitOrder) -> Row:
        client_id = "dtp_" + request.request_id.hex
        with self.accounts.exclusive(account_id):
            previous = self._record(account_id, client_id)
            if previous:
                if (
                    previous["symbol"],
                    previous["side"],
                    Decimal(previous["quantity"]),
                    Decimal(previous["price"]),
                ) != (
                    request.symbol,
                    request.side,
                    Decimal(request.quantity),
                    Decimal(request.price),
                ):
                    raise HTTPException(
                        409, "This order request ID was already used with different parameters."
                    )
                return previous
            row, creds = self._context(account_id)
            session = self.sessions.get(account_id)
            if (
                not session
                or session["revision"] != row["revision"]
                or request.symbol != session["symbol"]
            ):
                raise HTTPException(
                    409, "Enable trading for this Binance account and symbol first."
                )
            try:
                market = self._market(request.symbol)
                base, quote = identifier(market, "baseAsset"), identifier(market, "quoteAsset")
                if quote != session["quote_asset"]:
                    raise HTTPException(
                        409, "The symbol quote asset changed. Enable trading again."
                    )
                snapshot = self._permissions(row, creds)
                self._check_order(request, market, base, quote, snapshot, session)
            except ExchangeError as exc:
                raise HTTPException(422, str(exc)) from None

            # Reserve the client ID before the exchange call. If this process dies
            # here, startup reconciliation looks it up and never resends it.
            try:
                with self.db.connection() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute(
                        """SELECT 1 FROM binance_spot_orders
                           WHERE account_id=? AND state IN ('SUBMITTING','UNKNOWN') LIMIT 1""",
                        (account_id,),
                    ).fetchone():
                        raise HTTPException(409, NOT_CONFIRMED)
                    now = utc_now()
                    conn.execute(
                        """INSERT INTO binance_spot_orders
                           (client_id,account_id,symbol,side,quantity,price,state,created,updated)
                           VALUES(?,?,?,?,?,?,'SUBMITTING',?,?)""",
                        (
                            client_id,
                            account_id,
                            request.symbol,
                            request.side,
                            request.quantity,
                            request.price,
                            now,
                            now,
                        ),
                    )
                    self.accounts._audit(conn, "SPOT_ORDER_INTENT", account_id, client_id=client_id)
            except sqlite3.IntegrityError:
                raise HTTPException(409, "This order request ID is already in use.") from None

            record = self._required_record(account_id, client_id)
            try:
                result = self.client._signed(
                    SPOT_LIVE,
                    "SPOT",
                    "/api/v3/order",
                    1,
                    creds,
                    method="POST",
                    symbol=request.symbol,
                    side=request.side,
                    type="LIMIT",
                    timeInForce="GTC",
                    quantity=request.quantity,
                    price=request.price,
                    newClientOrderId=client_id,
                    newOrderRespType="RESULT",
                )
                self._save_response(record, result)
            except ExchangeError as exc:
                state = "REJECTED" if exc.code in DEFINITIVE_REJECTIONS else "UNKNOWN"
                self._save_error(record, state, str(exc) if state == "REJECTED" else NOT_CONFIRMED)
            return self._required_record(account_id, client_id)

    @staticmethod
    def _check_order(
        request: LimitOrder, market: Row, base: str, quote: str, snapshot: Row, session: Row
    ):
        price, quantity = Decimal(request.price), Decimal(request.quantity)
        with localcontext() as ctx:
            ctx.prec = 80
            value = price * quantity
            if price <= 0 or quantity <= 0 or value > Decimal(session["max_order_value"]):
                raise HTTPException(
                    422, f"Use a positive price and quantity within the {quote} order cap."
                )
            filters = {item.get("filterType"): item for item in rows(market.get("filters"))}
            if not {"PRICE_FILTER", "LOT_SIZE"}.issubset(filters):
                raise ExchangeError("response")
            limit(price, filters["PRICE_FILTER"], "minPrice", "maxPrice", "tickSize")
            limit(quantity, filters["LOT_SIZE"], "minQty", "maxQty", "stepSize")
            for name in ("MIN_NOTIONAL", "NOTIONAL"):
                if name in filters:
                    if value < Decimal(number(filters[name], "minNotional")):
                        raise HTTPException(422, "Order value is below Binance's minimum notional.")
            if "NOTIONAL" in filters and value > Decimal(
                number(filters["NOTIONAL"], "maxNotional")
            ):
                raise HTTPException(422, "Order value exceeds Binance's maximum notional.")

            currency, required = (quote, value) if request.side == "BUY" else (base, quantity)
            free = next(
                (
                    Decimal(row["available"])
                    for row in snapshot["balances"]
                    if row["asset"] == currency
                ),
                Decimal(0),
            )
            if free < required:
                raise HTTPException(422, f"Insufficient available {currency} for this limit order.")
            if len(snapshot["orders"]) >= session["max_open_orders"]:
                raise HTTPException(409, "This order would exceed the account's open order limit.")

    def _save_response(self, record: Row, payload, *, cancellation: bool = False):
        response = object_row(payload)
        exchange_id = identifier(response, "orderId")
        received_client = identifier(
            response, "origClientOrderId" if cancellation else "clientOrderId"
        )
        state = identifier(response, "status")
        previous_id = record["exchange_order_id"]
        # Spot cancels can replace the original client ID on Binance. Once an order
        # ID is known, match that immutable exchange ID on future reconciliations.
        if (
            identifier(response, "symbol") != record["symbol"]
            or identifier(response, "side") != record["side"]
            or identifier(response, "type") != "LIMIT"
            or Decimal(number(response, "origQty")) != Decimal(record["quantity"])
            or Decimal(number(response, "price")) != Decimal(record["price"])
            or (previous_id and exchange_id != previous_id)
            or (not previous_id and received_client != record["client_id"])
            or state not in EXCHANGE_STATES
            or (cancellation and state != "CANCELED")
        ):
            raise ExchangeError("response")
        filled = number(response, "executedQty")
        quote = number(response, "cummulativeQuoteQty")
        with localcontext() as ctx:
            ctx.prec = 60
            executed, proceeds = Decimal(filled), Decimal(quote)
            if (
                not 0 <= executed <= Decimal(record["quantity"])
                or proceeds < 0
                or (state == "FILLED" and executed != Decimal(record["quantity"]))
                or (state == "PARTIALLY_FILLED" and not 0 < executed < Decimal(record["quantity"]))
                or (not executed and proceeds)
            ):
                raise ExchangeError("response")
            average = format(proceeds / executed, "f") if executed and proceeds else None
        with self.db.connection() as conn:
            conn.execute(
                """UPDATE binance_spot_orders SET exchange_order_id=?,state=?,filled_qty=?,
                   filled_quote=?,average_fill_price=?,error=NULL,updated=?
                   WHERE account_id=? AND client_id=?""",
                (
                    exchange_id,
                    state,
                    filled,
                    quote,
                    average,
                    utc_now(),
                    record["account_id"],
                    record["client_id"],
                ),
            )
            if record["state"] != state or record["filled_qty"] != filled:
                self.accounts._audit(
                    conn,
                    "SPOT_ORDER_UPDATED",
                    record["account_id"],
                    client_id=record["client_id"],
                    state=state,
                )

    def _save_error(self, record: Row, state: str, message: str):
        with self.db.connection() as conn:
            conn.execute(
                """UPDATE binance_spot_orders SET state=?,error=?,updated=?
                   WHERE account_id=? AND client_id=?""",
                (state, message, utc_now(), record["account_id"], record["client_id"]),
            )
            if record["state"] != state:
                self.accounts._audit(
                    conn,
                    "SPOT_ORDER_UPDATED",
                    record["account_id"],
                    client_id=record["client_id"],
                    state=state,
                )

    def _required_record(self, account_id: str, client_id: str) -> Row:
        result = self._record(account_id, client_id)
        if result is None:
            raise HTTPException(404, "Binance order not found")
        return result

    def _lookup(self, record: Row, creds: Credentials):
        lookup = (
            {"orderId": record["exchange_order_id"]}
            if record["exchange_order_id"]
            else {"origClientOrderId": record["client_id"]}
        )
        try:
            response = self.client._signed(
                SPOT_LIVE,
                "SPOT",
                "/api/v3/order",
                4,
                creds,
                symbol=record["symbol"],
                **lookup,
            )
            self._save_response(record, response)
        except ExchangeError as exc:
            if record["state"] in {"SUBMITTING", "UNKNOWN"}:
                self._save_error(record, "UNKNOWN", NOT_CONFIRMED)
            else:
                self._save_error(record, record["state"], str(exc))
            return
        current = self._required_record(record["account_id"], record["client_id"])
        if Decimal(current["filled_qty"] or "0"):
            self._sync_fills(current, creds)

    def _sync_fills(self, record: Row, creds: Credentials):
        try:
            fills = rows(
                self.client._signed(
                    SPOT_LIVE,
                    "SPOT",
                    "/api/v3/myTrades",
                    5,
                    creds,
                    symbol=record["symbol"],
                    orderId=record["exchange_order_id"],
                    limit="1000",
                )
            )
            actual: dict[str, Row] = {}
            for fill in fills:
                if identifier(fill, "orderId") != record["exchange_order_id"]:
                    raise ExchangeError("response")
                trade_id = identifier(fill, "id")
                actual[trade_id] = {
                    "id": trade_id,
                    "price": number(fill, "price"),
                    "quantity": number(fill, "qty"),
                    "commission": number(fill, "commission"),
                    "commission_asset": identifier(fill, "commissionAsset"),
                }
            with self.db.connection() as conn:
                conn.execute(
                    """UPDATE binance_spot_orders SET fills_json=? WHERE account_id=? AND client_id=?""",
                    (json.dumps(list(actual.values())), record["account_id"], record["client_id"]),
                )
        except ExchangeError:
            # Confirmed lifecycle and cumulative fills stay visible if the fee query fails.
            pass

    def reconcile(self, account_id: str, client_id: str) -> Row:
        with self.accounts.exclusive(account_id):
            _, creds = self._context(account_id)
            self._lookup(self._required_record(account_id, client_id), creds)
            return self._required_record(account_id, client_id)

    def cancel(self, account_id: str, client_id: str) -> Row:
        with self.accounts.exclusive(account_id):
            _, creds = self._context(account_id)
            record = self._required_record(account_id, client_id)
            exchange_id = record["exchange_order_id"]
            if not exchange_id or record["state"] not in {"NEW", "PARTIALLY_FILLED"}:
                raise HTTPException(
                    409, "Reconcile the order to confirm it is open before cancelling."
                )
            # Record cancellation uncertainty before sending any network request.
            self._save_error(
                record, "UNKNOWN", "Cancellation requested. Verify the exchange status."
            )
            try:
                response = self.client._signed(
                    SPOT_LIVE,
                    "SPOT",
                    "/api/v3/order",
                    1,
                    creds,
                    method="DELETE",
                    symbol=record["symbol"],
                    orderId=exchange_id,
                )
                self._save_response(record, response, cancellation=True)
            except ExchangeError:
                self._lookup(self._required_record(account_id, client_id), creds)
            return self._required_record(account_id, client_id)

    def reconcile_after_sync(self, account_id: str):
        with self.db.read_connection() as conn:
            pending = conn.execute(
                f"""SELECT client_id FROM binance_spot_orders WHERE account_id=?
                    AND state IN ({PENDING_SQL}) AND updated<?
                    ORDER BY updated LIMIT 3""",
                (account_id, time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 10))),
            ).fetchall()
        if not pending:
            return
        try:
            with self.accounts.exclusive(account_id):
                _, creds = self._context(account_id)
                for row in pending:
                    record = self._record(account_id, row["client_id"])
                    if record and record["state"] not in EXCHANGE_STATES - {
                        "NEW",
                        "PARTIALLY_FILLED",
                        "PENDING_CANCEL",
                    }:
                        self._lookup(record, creds)
        except HTTPException:
            # An operator action owns this account or paused its private connection.
            return


def limit(value: Decimal, rule: Row, minimum: str, maximum: str, increment: str):
    low, high, step = (Decimal(number(rule, field)) for field in (minimum, maximum, increment))
    if (low and value < low) or (high and value > high) or (step and value % step):
        raise HTTPException(
            422, "Price or quantity does not match Binance's current limits and increments."
        )


def register_spot_orders(app: FastAPI, orders: BinanceSpotOrders, operator: Callable):
    router = APIRouter(
        prefix="/api/v1/binance/accounts/{account_id}/spot", dependencies=[Depends(operator)]
    )

    @router.get("")
    def list_orders(account_id: str):
        return orders.view(account_id)

    @router.post("/activate")
    def activate(account_id: str, body: Activation):
        return orders.activate(account_id, body)

    @router.post("/deactivate")
    def deactivate(account_id: str):
        return orders.deactivate(account_id)

    @router.post("/orders")
    def submit_order(account_id: str, body: LimitOrder):
        return orders.submit(account_id, body)

    @router.post("/orders/{client_id}/reconcile")
    def reconcile_order(account_id: str, client_id: str):
        return orders.reconcile(account_id, client_id)

    @router.post("/orders/{client_id}/cancel")
    def cancel_order(account_id: str, client_id: str, body: Confirm):
        return orders.cancel(account_id, client_id)

    app.include_router(router)
