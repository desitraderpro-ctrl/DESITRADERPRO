from datetime import datetime
from decimal import Decimal
from math import isfinite
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)


def _default_tiers() -> list[Literal['A', 'B', 'C']]:
    return ['A', 'B', 'C']


class SignalConfig(StrictModel):
    primary_instrument: Literal['XAUUSD', 'BTCUSDT'] = 'XAUUSD'
    primary_timeframe: Literal['M1'] = 'M1'
    require_verified_data: Literal[True] = True
    enabled_tiers: list[Literal['A', 'B', 'C']] = Field(default_factory=_default_tiers, min_length=1, max_length=3)
    tier_a_require_dom: bool = False
    tradingagents_review_required: bool = False
    duplicate_window_ms: int = Field(2000, ge=100, le=120000)
    imbalance_ratio: float = Field(3, ge=3, le=10)
    stacked_levels: int = Field(3, ge=3, le=10)
    minimum_level_volume: float = Field(1, gt=0)
    minimum_executions: int = Field(20, ge=2, le=100000)
    baseline_bars: int = Field(20, ge=20, le=100)
    rolling_bars: int = Field(5, ge=5, le=10)
    divergence_min_bars: int = Field(3, ge=3, le=10)
    divergence_max_bars: int = Field(10, ge=3, le=30)
    activity_bucket_minutes: int = Field(60, ge=30, le=240)
    session_timezone: str = 'UTC'
    session_reset_hour: int = Field(0, ge=0, le=23)
    max_age_ms: int = Field(2000, ge=100, le=10000)
    max_skew_ms: int = Field(500, ge=0, le=2000)
    max_source_deviation_ticks: float = Field(25, gt=0)
    min_confidence: float = Field(60, ge=0, le=100)
    minimum_groups: int = Field(3, ge=2, le=5)
    tier_score_thresholds: dict[str, float] = Field(default_factory=lambda: {
        'A': 60., 'B': 50., 'C': 35.})
    tier_minimum_groups: dict[str, int] = Field(default_factory=lambda: {
        'A': 4, 'B': 3, 'C': 2})
    absorption_confirm_score: int = Field(9, ge=9, le=14)
    displacement_ticks: float = Field(2, gt=0)
    expiry_ms: int = Field(120000, ge=1000, le=3600000)
    depth_levels: int = Field(10, ge=5, le=20)
    max_profile_levels: int = Field(4096, ge=16, le=20000)
    max_bar_levels: int = Field(512, ge=4, le=4096)
    max_retained_cells: int = Field(65536, ge=64, le=200000)
    group_weights: dict[str, float] = Field(default_factory=lambda: {
        'footprint': 20., 'delta': 20., 'absorption': 20., 'dom': 20., 'structure': 20.})
    simulated_commission_per_unit: float = Field(0, ge=0)
    simulated_slippage_ticks: float = Field(0, ge=0)

    @model_validator(mode='after')
    def valid_configuration(self):
        if len(set(self.enabled_tiers)) != len(self.enabled_tiers):
            raise ValueError('Enabled signal tiers must be unique')
        try:
            ZoneInfo(self.session_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Unknown session timezone') from None
        if self.divergence_max_bars < self.divergence_min_bars:
            raise ValueError('Invalid divergence window')
        if (set(self.tier_score_thresholds) != {'A', 'B', 'C'}
                or any(not 0 <= value <= 100 for value in self.tier_score_thresholds.values())):
            raise ValueError('Exactly three tier evidence thresholds between 0 and 100 are required')
        if (set(self.tier_minimum_groups) != {'A', 'B', 'C'}
                or any(not 2 <= value <= 5 for value in self.tier_minimum_groups.values())):
            raise ValueError('Exactly three tier minimum evidence counts between 2 and 5 are required')
        if set(self.group_weights) != {'footprint', 'delta', 'absorption', 'dom', 'structure'}:
            raise ValueError('Exactly five independent group weights required')
        if any(not 0 <= w <= 100 for w in self.group_weights.values()) or sum(self.group_weights.values()) <= 0:
            raise ValueError('Invalid group weights')
        return self


class Instrument(StrictModel):
    symbol: str = Field(min_length=1, max_length=40)
    canonical_symbol: Literal['XAUUSD', 'BTCUSDT']
    provider: str = Field(min_length=1, max_length=120)
    instrument_type: Literal['SPOT_GOLD', 'GOLD_CFD', 'CRYPTO_SPOT', 'CRYPTO_PERPETUAL']
    tick_size: float = Field(gt=0)
    precision: int = Field(ge=0, le=10)
    quantity_unit: str = Field(min_length=1, max_length=40)

    @model_validator(mode='after')
    def validate_precision(self):
        if Decimal(str(self.tick_size)) * (10 ** self.precision) % 1:
            raise ValueError('Tick size exceeds declared price precision')
        symbol = self.symbol.upper().replace('/', '')
        if self.canonical_symbol == 'BTCUSDT':
            if symbol != 'BTCUSDT' or self.instrument_type not in {'CRYPTO_SPOT', 'CRYPTO_PERPETUAL'}:
                raise ValueError('BTCUSDT requires exact BTC/USDT instrument and crypto market type')
        elif self.instrument_type not in {'SPOT_GOLD', 'GOLD_CFD'}:
            raise ValueError('XAUUSD requires spot gold or gold CFD instrument type')
        elif symbol in {'BTCUSDT', 'XAUTUSDT', 'PAXGUSDT', 'GC', 'MGC'}:
            raise ValueError('Gold tokens, futures and BTC cannot be mapped to XAUUSD')
        return self


class SourceApproval(StrictModel):
    source: Literal['heatcharting', 'tradfye']
    approved: Literal[True]
    documentation_url: str = Field(pattern=r'^https://[^\s]+$', max_length=1000)
    approved_interface: str = Field(min_length=3, max_length=200)
    instrument: Instrument
    fields: list[Literal['quote', 'trade', 'book', 'reference']] = Field(min_length=1, max_length=4)
    aggressor_method: Literal['VENDOR_EXECUTION_SIDE']
    contiguous_sequence: Literal[True]
    clock_offset_ms: int = Field(0, ge=-10000, le=10000)


class DepthLevel(StrictModel):
    side: Literal['BID', 'ASK']
    price: float = Field(gt=0)
    quantity: float = Field(ge=0)


class MarketEvent(StrictModel):
    source: Literal['heatcharting', 'tradfye']
    session_id: str = Field(min_length=1, max_length=80)
    event_id: str = Field(min_length=1, max_length=120)
    sequence: int = Field(ge=1)
    instrument: Instrument
    timestamp: datetime
    kind: Literal['quote', 'trade', 'book', 'reference']
    quality: Literal['VERIFIED_EXECUTION', 'VERIFIED_QUOTE', 'VERIFIED_BOOK', 'VERIFIED_REFERENCE']
    price: float | None = Field(None, gt=0)
    quantity: float | None = Field(None, gt=0)
    side: Literal['BUY', 'SELL'] | None = None
    execution_count: int = Field(1, ge=1, le=100000)
    bid: float | None = Field(None, gt=0)
    ask: float | None = Field(None, gt=0)
    levels: list[DepthLevel] = Field(default_factory=list, max_length=100)
    references: dict[str, float] = Field(default_factory=dict, max_length=30)

    @model_validator(mode='after')
    def validate_payload(self):
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            raise ValueError('Source timezone is required')
        expected = {'quote': 'VERIFIED_QUOTE', 'trade': 'VERIFIED_EXECUTION',
                    'book': 'VERIFIED_BOOK', 'reference': 'VERIFIED_REFERENCE'}
        if self.quality != expected[self.kind]:
            raise ValueError('Event quality does not match data type')
        if self.kind == 'trade' and (self.price is None or self.quantity is None or self.side is None):
            raise ValueError('Executed quantity and authoritative aggressor side required')
        if self.kind == 'quote' and (self.bid is None or self.ask is None or self.ask < self.bid):
            raise ValueError('Valid bid/ask quote required')
        if self.kind != 'trade' and any(value is not None for value in (self.price, self.quantity, self.side)):
            raise ValueError('Execution fields require a trade event')
        if self.kind != 'quote' and (self.bid is not None or self.ask is not None):
            raise ValueError('Bid/ask fields require a quote event')
        if self.kind != 'book' and self.levels:
            raise ValueError('Depth fields require a book event')
        if self.kind != 'reference' and self.references:
            raise ValueError('Reference fields require a reference event')
        if self.kind == 'book':
            keys = [(r.side, r.price) for r in self.levels]
            bids = [r.price for r in self.levels if r.side == 'BID' and r.quantity]
            asks = [r.price for r in self.levels if r.side == 'ASK' and r.quantity]
            if len(keys) != len(set(keys)) or not bids or not asks or max(bids) >= min(asks):
                raise ValueError('Non-crossed, unique two-sided depth required')
        allowed = {'previous_session_high', 'previous_session_low', 'previous_day_high',
                   'previous_day_low', 'support', 'resistance', 'poc', 'vah', 'val', 'hvn', 'lvn', 'vwap'}
        if set(self.references) - allowed or any(not isfinite(v) or v <= 0 for v in self.references.values()):
            raise ValueError('Invalid verified reference levels')
        if self.kind == 'reference' and not self.references:
            raise ValueError('At least one verified reference required')
        # Executable prices must align to the source's exact tick grid. Derived
        # VWAP/reference averages may legitimately lie between grid prices.
        prices = [value for value in (self.price, self.bid, self.ask) if value is not None]
        prices += [row.price for row in self.levels]
        step = Decimal(str(self.instrument.tick_size))
        for value in prices:
            ratio = Decimal(str(value)) / step
            if abs(ratio - ratio.to_integral_value()) > Decimal('0.000001'):
                raise ValueError('Price is not aligned to the approved source tick size')
        for name in ('price', 'bid', 'ask'):
            value = getattr(self, name)
            if value is not None:
                setattr(self, name, float((Decimal(str(value)) / step).to_integral_value() * step))
        for row in self.levels:
            row.price = float((Decimal(str(row.price)) / step).to_integral_value() * step)
        return self
