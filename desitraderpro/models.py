from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Login(StrictModel):
    password: SecretStr


class AccountCreate(StrictModel):
    broker: str = Field(min_length=1, max_length=80)
    nickname: str = Field(min_length=1, max_length=80)
    server: str = Field(min_length=1, max_length=100, pattern=r"^[^\r\n|]+$")
    login: int = Field(gt=0)
    password: SecretStr
    mode: Literal["DEMO", "LIVE"] = "DEMO"
    terminal_path: str = Field(min_length=1, max_length=500)
    symbols: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("symbols")
    @classmethod
    def safe_symbols(cls, values):
        if any(not s or len(s) > 40 or any(c in s for c in "\r\n|/\\") for s in values):
            raise ValueError("Invalid symbol name")
        return list(dict.fromkeys(values))


class RiskProfile(StrictModel):
    risk_percent: Decimal = Field(default=Decimal("0.25"), gt=0, le=2)
    daily_loss_percent: Decimal = Field(default=Decimal("1"), gt=0, le=20)
    drawdown_percent: Decimal = Field(default=Decimal("5"), gt=0, le=50)
    max_positions: int = Field(default=2, ge=1, le=25)
    max_per_symbol: int = Field(default=1, ge=1, le=10)
    consecutive_losses: int = Field(default=3, ge=1, le=20)
    lot_cap: Decimal = Field(default=Decimal("0.10"), gt=0, le=100)
    max_spread_points: int = Field(default=30, ge=1, le=10000)
    max_quote_age_ms: int = Field(default=500, ge=50, le=5000)
    max_slippage_points: int = Field(default=10, ge=0, le=1000)
    min_free_margin_percent: Decimal = Field(default=Decimal("20"), ge=0, le=95)
    symbol_lot_cap: Decimal = Field(default=Decimal("0.10"), gt=0, le=100)
    account_lot_cap: Decimal = Field(default=Decimal("0.20"), gt=0, le=1000)
    cost_buffer_per_lot: Decimal = Field(default=Decimal("10"), ge=0, le=10000)


class SizeRequest(StrictModel):
    equity: Decimal = Field(gt=0)
    confirmed_balance: Decimal = Field(gt=0)
    stop_distance: Decimal = Field(gt=0)
    tick_size: Decimal = Field(gt=0)
    tick_value: Decimal = Field(gt=0)
    commission_per_lot: Decimal = Field(ge=0)
    slippage_per_lot: Decimal = Field(ge=0)
    volume_min: Decimal = Field(gt=0)
    volume_max: Decimal = Field(gt=0)
    volume_step: Decimal = Field(gt=0)
    margin_per_lot: Decimal = Field(gt=0)
    free_margin: Decimal = Field(ge=0)
    symbol_remaining_cap: Decimal = Field(gt=0)
    account_remaining_cap: Decimal = Field(gt=0)
    portfolio_remaining_cap: Decimal = Field(gt=0)
    profile: RiskProfile = Field(default_factory=RiskProfile)


class Tick(StrictModel):
    account_id: str
    session_id: str
    symbol: str = Field(min_length=1, max_length=40)
    bid: Decimal = Field(gt=0)
    ask: Decimal = Field(gt=0)
    last: Decimal | None = None
    volume: Decimal | None = None
    volume_real: Decimal | None = None
    flags: int | None = Field(default=None, ge=0, le=4294967295)
    time_msc: int = Field(gt=0)
    broker_time_msc: int | None = Field(default=None, gt=0)
    broker_utc_offset_seconds: int | None = None
    sequence: int = Field(gt=0)
    tick_ordinal: int | None = Field(default=None, ge=1)
    source: Literal[
        "MT5_MQL5_ON_TICK",
        "MT5_MQL5_TIMER",
        "MT5_MQL5_COPY_TICKS",
        "MT5_PYTHON_COPY_TICKS",
        "MT5_POLL_SNAPSHOT",
        "HISTORICAL_REPLAY",
    ]


class Bar(StrictModel):
    time: int = Field(gt=0)
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)
    tick_volume: int = Field(default=0, ge=0)
    real_volume: Decimal | None = None

    @field_validator("close")
    @classmethod
    def valid_ohlc(cls, v, info):
        d = info.data
        if "high" in d and "low" in d and "open" in d:
            if d["low"] > min(v, d["open"]) or d["high"] < max(v, d["open"]):
                raise ValueError("Inconsistent OHLC bar")
        return v


class ReplayRequest(StrictModel):
    symbol: str = Field(min_length=1, max_length=40)
    bars: list[Bar] = Field(min_length=30, max_length=20000)
    spread: Decimal = Field(ge=0)
    commission: Decimal = Field(ge=0)
    slippage: Decimal = Field(ge=0)
    label: str = Field(min_length=1, max_length=100)


class ExecutionAuthorization(StrictModel):
    confirmed: bool = False
    identity_hash: str | None = None
    live_disclosure: bool = False


class AutoTrading(StrictModel):
    enabled: bool


class OrderRequest(StrictModel):
    idempotency_key: str = Field(min_length=8, max_length=128)
    symbol: str = Field(min_length=1, max_length=40, pattern=r"^[^|\r\n]+$")
    side: Literal["BUY", "SELL"]
    order_type: Literal["MARKET", "LIMIT", "STOP"] = "MARKET"
    volume: Decimal | None = Field(default=None, gt=0)
    price: Decimal | None = Field(default=None, gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)


class PositionModification(StrictModel):
    idempotency_key: str = Field(min_length=8, max_length=128)
    ticket: int = Field(gt=0)
    stop_loss: Decimal = Field(gt=0)
    take_profit: Decimal = Field(gt=0)


class PendingOrderModification(PositionModification):
    price: Decimal = Field(gt=0)


class TicketAction(StrictModel):
    idempotency_key: str = Field(min_length=8, max_length=128)
    ticket: int = Field(gt=0)
    confirmed: bool = False
