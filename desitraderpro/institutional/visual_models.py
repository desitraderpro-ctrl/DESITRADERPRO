"""Visible browser evidence is separate from authoritative market events."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SOURCES = ('heatcharting', 'tradfye')
TIMEFRAMES = ('M1', 'M3', 'M5', 'M15', 'M30', 'H1', 'H4')
WEIGHTS = {'structure': 15., 'liquidity': 15., 'orderflow': 20., 'momentum': 10.,
           'multitimeframe': 15., 'source_agreement': 15., 'risk': 10.}


class ImageCandle(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    x: float = Field(ge=0, le=1)
    open_y: float = Field(ge=0, le=1)
    close_y: float = Field(ge=0, le=1)
    high_y: float = Field(ge=0, le=1)
    low_y: float = Field(ge=0, le=1)
    side: Literal['BUY', 'SELL']
    open: float | None = Field(None, gt=0)
    high: float | None = Field(None, gt=0)
    low: float | None = Field(None, gt=0)
    close: float | None = Field(None, gt=0)

    @model_validator(mode='after')
    def candle_range_valid(self):
        if not self.high_y <= min(self.open_y, self.close_y) <= max(self.open_y, self.close_y) <= self.low_y:
            raise ValueError('Candle body must lie within its observed wick range')
        if self.open is not None and self.high is not None and self.low is not None and self.close is not None and not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValueError('Candle OHLC range is inconsistent')
        return self


class ChartImage(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    screenshot_hash: str = Field(min_length=64, max_length=64)
    captured_at_ms: int = Field(gt=0)
    pane_id: str = Field(max_length=80)
    timeframe: str = Field(max_length=10)
    candles: list[ImageCandle] = Field(default_factory=list, max_length=200)
    price_axis_verified: bool = False
    quality_flags: list[str] = Field(default_factory=list, max_length=20)
    content_hash: str = Field(min_length=16, max_length=64)


class BrowserObservation(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    source: Literal['heatcharting', 'tradfye']
    observation_id: str = Field(min_length=1, max_length=160)
    observed_at_ms: int = Field(gt=0)
    method: Literal['DOM_VISIBLE_TEXT', 'SCREENSHOT_OCR']
    state: Literal['READY', 'LOADING', 'HIDDEN', 'LOGIN_REQUIRED', 'DISCONNECTED',
                   'UNAVAILABLE', 'ERROR']
    text: str = Field('', max_length=16000)
    content_hash: str = Field('', max_length=128)
    screenshot_hash: str | None = Field(None, max_length=128)
    capture_ms: float = Field(0, ge=0)
    error_code: str | None = Field(None, max_length=160)
    instrument_labels: list[str] = Field(default_factory=list, max_length=40)
    selected_timeframes: list[str] = Field(default_factory=list, max_length=40)
    browser_visible: bool | None = None
    screenshot_available: bool | None = None
    browser_generation: int | None = Field(None, ge=0)
    source_context: dict[str, str] = Field(default_factory=dict, max_length=9)
    chart_image: ChartImage | None = None

    @model_validator(mode='after')
    def scoped_context_valid(self):
        if self.chart_image and (self.method != 'SCREENSHOT_OCR' or
                self.chart_image.screenshot_hash != self.screenshot_hash or
                self.chart_image.captured_at_ms != self.observed_at_ms):
            raise ValueError('Chart image must belong to this exact captured screenshot')
        allowed = {'scope_status', 'chart_header_text', 'quote_text', 'shared_timeframe_text',
                   'selected_market_text', 'route_kind', 'chart_panes', 'frame_status', 'displayed_quantity_unit'}
        if set(self.source_context) - allowed:
            raise ValueError('Unknown visible source-context key')
        if any(len(value) > 8192 for value in self.source_context.values()):
            raise ValueError('Visible source context exceeds observation bounds')
        return self


class BrokerVisualQuote(BaseModel):
    """Internal input from the already identity/freshness-checked MT5 tick path."""
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    instrument: Literal['XAUUSD']
    account_id: str = Field(min_length=1, max_length=160)
    session_id: str = Field(min_length=1, max_length=160)
    symbol: str = Field(min_length=1, max_length=40)
    broker: str = Field(min_length=1, max_length=80)
    bid: float = Field(gt=0)
    ask: float = Field(gt=0)
    timestamp_ms: int = Field(gt=0)
    sequence: int = Field(gt=0)
    symbol_spec: dict[str, float | int | None] = Field(default_factory=dict, max_length=20)

    @model_validator(mode='after')
    def quote_valid(self):
        if self.ask < self.bid:
            raise ValueError('Crossed broker quote')
        return self


class VisualConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    enabled: bool = True
    strategy_agents_enabled: bool = True
    session_timezone: str = 'Europe/London'
    asian_start_hour: int = Field(0, ge=0, le=23)
    asian_end_hour: int = Field(8, ge=1, le=24)
    london_start_hour: int = Field(8, ge=0, le=23)
    london_end_hour: int = Field(12, ge=1, le=24)
    new_york_timezone: str = 'America/New_York'
    new_york_start_hour: int = Field(8, ge=0, le=23)
    new_york_end_hour: int = Field(11, ge=1, le=24)
    atr_stop_buffer: float = Field(.2, ge=0, le=5)
    assumed_slippage_ticks: float = Field(2, ge=0, le=100)
    assumed_latency_ms: int = Field(250, ge=0, le=10000)
    early_confidence: float = Field(45, ge=20, le=100)
    confirmed_confidence: float = Field(70, ge=40, le=100)
    screenshot_interval_ms: int = Field(2000, ge=1000, le=30000)
    observation_interval_ms: int = Field(1000, ge=500, le=10000)
    analysis_interval_ms: int = Field(1500, ge=1000, le=10000)
    max_age_ms: int = Field(5000, ge=1000, le=30000)
    unchanged_stale_ms: int = Field(10000, ge=1000, le=120000)
    min_confidence: float = Field(60, ge=0, le=100)
    minimum_evidence_groups: int = Field(3, ge=2, le=7)
    minimum_samples: int = Field(4, ge=3, le=30)
    minimum_price_move: float = Field(.05, gt=0, le=100)
    max_source_deviation: float = Field(1.5, gt=0, le=100)
    max_spread: float = Field(2, gt=0, le=100)
    stop_buffer: float = Field(.1, gt=0, le=100)
    expiry_ms: int = Field(60000, ge=1000, le=3600000)
    weights: dict[str, float] = Field(default_factory=lambda: dict(WEIGHTS))

    @model_validator(mode='after')
    def weights_valid(self):
        from zoneinfo import ZoneInfo
        try:
            ZoneInfo(self.session_timezone)
            ZoneInfo(self.new_york_timezone)
        except (KeyError, ValueError):
            raise ValueError('Unknown IANA session timezone') from None
        if (self.asian_start_hour >= self.asian_end_hour or self.london_start_hour >= self.london_end_hour
                or self.new_york_start_hour >= self.new_york_end_hour):
            raise ValueError('Session start must precede session end')
        if self.early_confidence > self.confirmed_confidence:
            raise ValueError('Early signal threshold cannot exceed confirmed signal threshold')
        if set(self.weights) != set(WEIGHTS):
            raise ValueError('Exactly seven visual evidence groups are required')
        if any(value < 0 or value > 100 for value in self.weights.values()) or not sum(self.weights.values()):
            raise ValueError('Visual evidence weights must be finite, nonnegative and nonzero')
        return self
