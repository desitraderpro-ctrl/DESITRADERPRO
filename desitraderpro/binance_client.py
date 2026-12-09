"""Signed Binance requests on product-specific exchange origins."""

import hashlib
import hmac
import json
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from http.client import HTTPException as HTTPTransportError
from typing import Any, Literal, NoReturn
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

Environment = Literal["DEMO", "LIVE"]
Product = Literal["SPOT", "USDM", "COINM"]
Row = dict[str, Any]

SPOT_LIVE = "https://api.binance.com"
ORIGINS: dict[tuple[Environment, Product], str] = {
    ("DEMO", "SPOT"): "https://testnet.binance.vision",
    ("LIVE", "SPOT"): SPOT_LIVE,
    ("DEMO", "USDM"): "https://demo-fapi.binance.com",
    ("LIVE", "USDM"): "https://fapi.binance.com",
    ("DEMO", "COINM"): "https://demo-dapi.binance.com",
    ("LIVE", "COINM"): "https://dapi.binance.com",
}
TIME = {"SPOT": ("/api/v3/time", 1), "USDM": ("/fapi/v1/time", 1), "COINM": ("/dapi/v1/time", 1)}
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MESSAGES = {
    "access": "Binance rejected private access. Check the key, its permissions, and the IP allowlist.",
    "signature": "Binance rejected the signature. Check the HMAC Secret Key.",
    "time": "Binance rejected the request timestamp. Retry synchronization.",
    "network": "The Windows host could not reach Binance or the exchange did not respond in time.",
    "limited": "Binance request capacity is temporarily limited. Synchronization will retry.",
    "service": "Binance is temporarily unavailable. Synchronization will retry.",
    "region": "The configured Binance endpoint is unavailable from this network or region.",
    "response": "Binance returned an unexpected account response.",
    "rejected": "Binance rejected the account request.",
    "identity_unavailable": "Binance did not return a consistent USD-M Futures account identity.",
    "not_found": "Binance has no matching order for this identifier yet.",
    "order_rejected": "Binance rejected the order. Check balances, order parameters, and symbol filters.",
    "withdrawals": "Use an API key with withdrawals disabled and permission to read account data.",
}


class ExchangeError(Exception):
    def __init__(self, code: str, retry_after: float = 0, *, exchange_code: int | None = None):
        self.code = code
        self.exchange_code = exchange_code
        self.retry_after = retry_after
        super().__init__(MESSAGES[code])


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True, repr=False)
class Credentials:
    key: str
    secret: str


class RequestBudget:
    """Track a rolling IP-weight budget with spare capacity for other clients."""

    def __init__(self, capacity: int):
        self.capacity = capacity
        self.requests: deque[tuple[float, int]] = deque()
        self.weight = 0
        self.blocked = 0.0
        self.lock = threading.Lock()

    def reserve(self, weight: int):
        with self.lock:
            now = time.monotonic()
            if self.blocked > now:
                raise ExchangeError("limited", self.blocked - now)
            while self.requests and self.requests[0][0] <= now - 60:
                self.weight -= self.requests.popleft()[1]
            if self.requests and self.weight + weight > self.capacity:
                raise ExchangeError("limited", self.requests[0][0] + 60 - now)
            self.requests.append((now, weight))
            self.weight += weight

    def defer(self, seconds: float):
        with self.lock:
            self.blocked = max(self.blocked, time.monotonic() + seconds)


class BinanceClient:
    def __init__(self):
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.budgets = {
            origin: RequestBudget(1700 if product != "SPOT" else 3000)
            for (_, product), origin in ORIGINS.items()
        }
        self.clocks: dict[str, tuple[float, int]] = {}
        self.clock_lock = threading.Lock()

    def _http(
        self,
        origin: str,
        path: str,
        weight: int,
        query: str = "",
        key: str | None = None,
        *,
        method: str = "GET",
    ) -> Any:
        budget = self.budgets[origin]
        budget.reserve(weight)
        headers = {"Accept": "application/json"}
        if key:
            headers["X-MBX-APIKEY"] = key
        body = query.encode("ascii") if method == "POST" else None
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        url = origin + path + ("?" + query if query and method != "POST" else "")
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=3) as response:
                raw_weight = response.headers.get("X-MBX-USED-WEIGHT-1M", "")
                if raw_weight.isascii() and raw_weight.isdecimal() and len(raw_weight) <= 10:
                    if int(raw_weight) >= budget.capacity:
                        # At most one exchange minute before the fixed window resets.
                        budget.defer(60)
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            try:
                if exc.code in (418, 429):
                    value = exc.headers.get("Retry-After", "") if exc.headers else ""
                    fallback = 120 if exc.code == 418 else 60
                    delay = max(1, int(value)) if re.fullmatch(r"[0-9]{1,10}", value) else fallback
                    budget.defer(delay)
                    raise ExchangeError("limited", delay) from None
                if exc.code in (403, 451):
                    raise ExchangeError("region" if exc.code == 451 else "access") from None
                if exc.code >= 500:
                    raise ExchangeError("service") from None
                if 300 <= exc.code < 400:
                    raise ExchangeError("response") from None
                try:
                    body = json.loads(exc.read(4096))
                except (ValueError, OSError, HTTPTransportError, RecursionError):
                    body = None
                code = body.get("code") if isinstance(body, dict) else None
                mapping = {
                    -2014: "access",
                    -2015: "access",
                    -1022: "signature",
                    -1021: "time",
                    -2013: "not_found",
                    -1013: "order_rejected",
                    -2010: "order_rejected",
                }
                category = mapping.get(code, "rejected") if type(code) is int else "rejected"
                raise ExchangeError(
                    category, exchange_code=code if type(code) is int else None
                ) from None
            finally:
                exc.close()
        except (URLError, OSError, HTTPTransportError):
            raise ExchangeError("network") from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ExchangeError("response")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise ExchangeError("response") from None

    def _timestamp(self, origin: str, product: Product) -> int:
        with self.clock_lock:
            clock = self.clocks.get(origin)
        if clock and time.monotonic() - clock[0] < 60:
            return clock[1] + int((time.monotonic() - clock[0]) * 1000)
        start = time.monotonic()
        result = object_row(self._http(origin, *TIME[product]))
        finish = time.monotonic()
        epoch = result.get("serverTime")
        if type(epoch) is not int or epoch < 1_000_000_000_000 or finish - start > 1.8:
            raise ExchangeError("time")
        midpoint = (start + finish) / 2
        with self.clock_lock:
            self.clocks[origin] = (midpoint, epoch)
        return epoch + int((finish - midpoint) * 1000)

    def _signed(
        self,
        origin: str,
        product: Product,
        path: str,
        weight: int,
        credential: Credentials,
        *,
        method: str = "GET",
        **params: str,
    ) -> Any:
        for attempt in range(2 if method == "GET" else 1):
            timestamp = self._timestamp(origin, product)
            query = urlencode({**params, "recvWindow": 3000, "timestamp": timestamp})
            signature = hmac.new(credential.secret.encode(), query.encode(), hashlib.sha256)
            try:
                return self._http(
                    origin,
                    path,
                    weight,
                    query + "&signature=" + signature.hexdigest(),
                    credential.key,
                    method=method,
                )
            except ExchangeError as exc:
                if exc.code != "time" or attempt or method != "GET":
                    raise
                with self.clock_lock:
                    self.clocks.pop(origin, None)
        raise AssertionError("unreachable")

    def usdm_identity(
        self, environment: Environment, credential: Credentials, config: Row | None = None
    ) -> str:
        origin = ORIGINS[environment, "USDM"]
        if config is None:
            config = object_row(
                self._signed(origin, "USDM", "/fapi/v1/accountConfig", 5, credential)
            )
        identity = normalize_identity(config.get("accountAlias"))
        if identity is not None:
            return identity
        # The signed Balance V3 response supplies the account alias when accountConfig omits it.
        balances = rows(self._signed(origin, "USDM", "/fapi/v3/balance", 5, credential))
        aliases = {normalize_identity(row.get("accountAlias")) for row in balances}
        if len(aliases) == 1:
            identity = aliases.pop()
            if identity is not None:
                return identity
        raise ExchangeError("identity_unavailable")

    def usdm_performance_income(self, environment, credential, since, until, page):
        """Get exchange-posted trading income without submitting any order."""
        result = self._signed(ORIGINS[environment, "USDM"], "USDM", "/fapi/v1/income", 30, credential,
                              startTime=str(since), endTime=str(until), limit="1000", page=str(page))
        return rows(result)

    def snapshot(
        self, environment: Environment, product: Product, credential: Credentials
    ) -> tuple[str | None, Row]:
        origin = ORIGINS[environment, product]

        def get(path: str, weight: int, **params: str):
            return self._signed(origin, product, path, weight, credential, **params)

        permissions: Row = {"key_trade": None, "ip_restricted": None, "withdrawals_disabled": None}
        if environment == "LIVE":
            restrictions = object_row(
                self._signed(SPOT_LIVE, "SPOT", "/sapi/v1/account/apiRestrictions", 10, credential)
            )
            if restrictions.get("enableWithdrawals") is not False:
                raise ExchangeError("withdrawals")
            if restrictions.get("enableReading") is not True:
                raise ExchangeError("access")
            trade_key = "enableSpotAndMarginTrading" if product == "SPOT" else "enableFutures"
            permissions.update(
                key_trade=optional_bool(restrictions, trade_key),
                ip_restricted=optional_bool(restrictions, "ipRestrict"),
                withdrawals_disabled=True,
            )

        if product == "SPOT":
            account = object_row(get("/api/v3/account", 20, omitZeroBalances="true"))
            identity = account.get("uid")
            balances = [spot_balance(row) for row in rows(account.get("balances"))]
            positions = None
            order_rows = rows(get("/api/v3/openOrders", 80))
            algo_rows: list[Row] = []
            permissions["account_trade"] = optional_bool(account, "canTrade")
        else:
            prefix = "fapi" if product == "USDM" else "dapi"
            account_path = "/fapi/v3/account" if product == "USDM" else "/dapi/v1/account"
            account = object_row(get(account_path, 5))
            config = object_row(get("/fapi/v1/accountConfig", 5)) if product == "USDM" else account
            identity = (
                self.usdm_identity(environment, credential, config)
                if product == "USDM"
                else config.get("accountAlias")
            )
            permissions["account_trade"] = optional_bool(config, "canTrade")
            balances = [futures_balance(row) for row in rows(account.get("assets"))]
            positions = [
                position(row)
                for row in rows(account.get("positions"))
                if Decimal(number(row, "positionAmt"))
            ]
            order_rows = rows(get(f"/{prefix}/v1/openOrders", 40))
            algo_rows = rows(get("/fapi/v1/openAlgoOrders", 40)) if product == "USDM" else []
        active_balances = [
            balance
            for balance in balances
            if (product == "USDM" and balance["asset"] == "USDT")
            or any(
                Decimal(value)
                for key, value in balance.items()
                if key != "asset" and value is not None
            )
        ]
        return normalize_identity(identity), {
            "balances": active_balances,
            "positions": positions,
            "orders": [order(row, False) for row in order_rows]
            + [order(row, True) for row in algo_rows],
            "permissions": permissions,
        }


def normalize_identity(value: Any) -> str | None:
    value = str(value) if type(value) is int else value
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value) else None


def invalid() -> NoReturn:
    raise ExchangeError("response")


def object_row(value: Any) -> Row:
    if not isinstance(value, dict):
        invalid()
    return value


def rows(value: Any) -> list[Row]:
    if not isinstance(value, list):
        invalid()
    return [object_row(item) for item in value]


def optional_bool(row: Row, key: str) -> bool | None:
    value = row.get(key)
    return value if type(value) is bool else None


def identifier(row: Row, key: str) -> str:
    value = row.get(key)
    if type(value) is int:
        value = str(value)
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,100}", value):
        invalid()
    return value


def number(row: Row, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,30}(\.[0-9]{1,30})?", value):
        invalid()
    return value


def optional_number(row: Row, key: str) -> str | None:
    return number(row, key) if row.get(key) not in (None, "") else None


def spot_balance(row: Row) -> Row:
    available = number(row, "free")
    locked = number(row, "locked")
    return {
        "asset": identifier(row, "asset"),
        "wallet": decimal_sum([available, locked]),
        "available": available,
        "locked": locked,
        "equity": None,
        "unrealized": None,
    }


def futures_balance(row: Row) -> Row:
    return {
        "asset": identifier(row, "asset"),
        "wallet": number(row, "walletBalance"),
        "available": optional_number(row, "availableBalance"),
        "equity": number(row, "marginBalance"),
        "unrealized": number(row, "unrealizedProfit"),
    }


def position(row: Row) -> Row:
    return {
        "symbol": identifier(row, "symbol"),
        "side": identifier(row, "positionSide"),
        "quantity": number(row, "positionAmt"),
        "entry_price": optional_number(row, "entryPrice"),
        "unrealized": number(row, "unrealizedProfit"),
    }


def order(row: Row, conditional: bool) -> Row:
    return {
        "id": identifier(row, "algoId" if conditional else "orderId"),
        "symbol": identifier(row, "symbol"),
        "side": identifier(row, "side"),
        "type": identifier(row, "orderType" if conditional else "type"),
        "status": identifier(row, "algoStatus" if conditional else "status"),
        "quantity": optional_number(row, "quantity" if conditional else "origQty"),
        "filled": optional_number(row, "executedQty"),
        "price": optional_number(row, "price"),
        "conditional": conditional,
    }


def decimal_sum(values: list[str]) -> str:
    try:
        # The wire representation caps each operand at 30 digits either side of the decimal.
        with localcontext() as ctx:
            ctx.prec = 66
            return format(sum(map(Decimal, values), Decimal(0)), "f")
    except InvalidOperation:
        raise ExchangeError("response") from None
