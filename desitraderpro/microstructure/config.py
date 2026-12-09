from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AnalyticsConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    price_source: Literal['BID', 'ASK', 'MID', 'TRADE'] = 'MID'
    volume_source: Literal['QUOTE_COUNT', 'REAL_TRADES'] = 'QUOTE_COUNT'
    timezone: str = 'UTC'
    session_start: str = '00:00'
    anchors: list[int] = Field(default_factory=list, max_length=4)
    ticks_per_level: int = Field(default=10, ge=1, le=100000)
    value_area: float = Field(default=.70, gt=0, le=1)
    tpo_minutes: int = Field(default=30, ge=1, le=240)
    initial_balance_minutes: int = Field(default=60, ge=1, le=240)
    footprint_seconds: list[int] = Field(default_factory=lambda: [60, 180, 300, 900, 1800, 3600, 14400], min_length=1, max_length=8)
    imbalance_ratio: float = Field(default=3, ge=1, le=100)
    imbalance_min_volume: float = Field(default=1, gt=0)
    stacked_levels: int = Field(default=3, ge=2, le=10)
    large_trade_volume: float = Field(default=100, gt=0)
    large_order_volume: float = Field(default=100, gt=0)
    infer_trade_side: bool = False
    max_age_ms: int = Field(default=2000, ge=100, le=30000)
    feed_latency_ms: float = Field(default=500, gt=0)
    processing_latency_ms: float = Field(default=20, gt=0)
    dashboard_latency_ms: float = Field(default=500, gt=0)
    analytics_latency_ms: float = Field(default=100, gt=0)
    max_spread_points: float = Field(default=30, gt=0)
    max_levels: int = Field(default=4096, ge=64, le=20000)
    minimum_confidence: float = Field(default=.70, ge=.5, le=1)
    filter_weights: dict[str, float] = Field(default_factory=lambda: {
        'trend': 2., 'vwap': 1., 'deviation': 1., 'volume_profile': 1.,
        'market_profile': 1., 'book': 1., 'delta': 1., 'absorption': 1.})
    filter_required: list[str] = Field(default_factory=lambda: ['trend', 'vwap'])
    allow_estimated_filter: bool = False
    execution_veto: bool = False

    @field_validator('timezone')
    @classmethod
    def valid_timezone(cls, v):
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError('Choose an installed IANA timezone') from None
        return v

    @field_validator('session_start')
    @classmethod
    def valid_start(cls, v):
        try:
            hour, minute = map(int, v.split(':'))
            assert len(v) == 5 and 0 <= hour < 24 and 0 <= minute < 60
        except (ValueError, AssertionError):
            raise ValueError('Use HH:MM session start') from None
        return v

    @field_validator('anchors')
    @classmethod
    def valid_anchors(cls, v):
        if any(x <= 0 or x > 4102444800 for x in v):
            raise ValueError('Anchors must be UTC epoch seconds through 2100')
        return sorted(set(v))

    @field_validator('footprint_seconds')
    @classmethod
    def valid_intervals(cls, v):
        if any(x < 1 or x > 86400 for x in v):
            raise ValueError('Footprint periods must be 1–86400 seconds')
        return sorted(set(v))

    @field_validator('filter_weights')
    @classmethod
    def valid_weights(cls, v):
        keys = {'trend', 'vwap', 'deviation', 'volume_profile', 'market_profile', 'book', 'delta', 'absorption'}
        if not v or set(v) - keys or any(not 0 < x <= 100 for x in v.values()):
            raise ValueError('Use positive weights for supported filter factors')
        return v

    @field_validator('filter_required')
    @classmethod
    def valid_required(cls, v):
        if set(v) - {'trend', 'vwap', 'deviation', 'volume_profile', 'market_profile', 'book', 'delta', 'absorption'}:
            raise ValueError('Unsupported required filter factor')
        return list(dict.fromkeys(v))
