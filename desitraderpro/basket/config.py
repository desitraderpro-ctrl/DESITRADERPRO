from typing import Literal

from pydantic import Field, model_validator

from ..models import Bar, StrictModel

Strategy = Literal["TREND", "PULLBACK", "BREAKOUT", "MEAN_REVERSION", "HEDGE"]


class BasketConfig(StrictModel):
    model_config = {"allow_inf_nan": False}
    strategy: Strategy = "TREND"
    sizing: Literal["FIXED", "RISK", "EQUITY"] = "FIXED"
    lot: float = Field(default=0.01, gt=0, le=100)
    equity_lots_per_1000: float = Field(default=0.001, gt=0, le=1)
    max_layers: int = Field(default=2, ge=1, le=10)
    max_lots: float = Field(default=0.03, gt=0, le=100)
    risk_percent: float = Field(default=0.25, gt=0, le=2)
    min_distance_atr: float = Field(default=0.5, gt=0, le=10)
    max_distance_atr: float = Field(default=3, gt=0, le=20)
    stop_atr: float = Field(default=2, gt=0, le=10)
    target_cash: float = Field(default=5, gt=0, le=1000000)
    max_loss_cash: float = Field(default=10, gt=0, le=1000000)
    trailing_activation: float = Field(default=3, gt=0)
    trailing_distance: float = Field(default=1, gt=0)
    break_even_activation: float = Field(default=2, gt=0)
    max_duration_seconds: int = Field(default=14400, ge=60, le=604800)
    reversal_exit: bool = True
    volatility_exit: bool = True
    max_spread_points: int = Field(default=30, ge=1, le=10000)

    @model_validator(mode="after")
    def coherent(self):
        if self.max_distance_atr < self.min_distance_atr:
            raise ValueError("Maximum layer distance must exceed minimum distance")
        if self.trailing_distance >= self.trailing_activation:
            raise ValueError("Trailing distance must be below its activation")
        if self.lot > self.max_lots:
            raise ValueError("Initial lot exceeds basket volume cap")
        return self


class BasketSettings(StrictModel):
    symbols: list[str] = Field(default_factory=list, max_length=30)
    strategies: list[BasketConfig] = Field(default_factory=lambda: [BasketConfig()], max_length=5)
    max_open_baskets: int = Field(default=2, ge=1, le=25)
    max_correlated_risk_percent: float = Field(default=0.5, gt=0, le=5)
    correlation_groups: list[list[str]] = Field(default_factory=list, max_length=30)
    emergency_policy: Literal["CANCEL_PENDING", "LIQUIDATE"] = "CANCEL_PENDING"

    @model_validator(mode="after")
    def unique(self):
        if len({s.strategy for s in self.strategies}) != len(self.strategies):
            raise ValueError("Each strategy must have one independent configuration")
        if len(set(self.symbols)) != len(self.symbols) or any(
            not s or len(s) > 40 or any(c in s for c in "\r\n|/\\") for s in self.symbols
        ):
            raise ValueError("Use unique broker symbol names")
        return self


class BasketSwitch(StrictModel):
    enabled: bool


class BasketConfirmation(StrictModel):
    confirmed: bool = False


class BasketCreate(StrictModel):
    symbol: str = Field(min_length=1, max_length=40)
    strategy: Strategy = "TREND"
    idempotency_key: str = Field(min_length=8, max_length=128)


class BasketDemoTest(BasketCreate):
    confirmed: bool = False


class BasketReplayRequest(StrictModel):
    model_config = {"allow_inf_nan": False}
    bars: list[Bar] = Field(min_length=221, max_length=20000)
    config: BasketConfig = Field(default_factory=BasketConfig)
    initial_equity: float = Field(default=10000, gt=0)
    tick_size: float = Field(gt=0)
    tick_value: float = Field(gt=0)
    spread: float = Field(ge=0)
    slippage: float = Field(default=0, ge=0)
    commission_per_lot_side: float = Field(default=3, ge=0)
    swap_per_lot_day: float = 0
    fault_events: dict[int, Literal["REJECT", "PARTIAL", "DISCONNECT", "SPREAD_EXPANSION"]] = Field(
        default_factory=dict
    )
