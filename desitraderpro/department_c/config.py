from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

LevelPolicy = Literal["DEPARTMENT_A_PRIORITY", "DEPARTMENT_B_PRIORITY", "REQUIRE_COMPATIBLE_LEVELS"]

AGENTS = (
    ("synchronization", "Data synchronization intelligence"),
    ("regime", "Market regime intelligence"),
    ("volatility", "Volatility intelligence"),
    ("structure", "Market structure intelligence"),
    ("momentum", "Momentum intelligence"),
    ("liquidity", "Liquidity intelligence"),
    ("breakout", "Breakout intelligence"),
    ("reversal", "Reversal intelligence"),
    ("candle", "Candle and price action intelligence"),
    ("fusion", "Department A + B signal context intelligence"),
    ("prediction", "Predictive movement intelligence"),
    ("validation", "Final signal validation intelligence"),
)
SUBAGENTS = (
    ("timestamps", "synchronization", "Binance–MT5 timestamp synchronizer"),
    ("relative_returns", "synchronization", "XAUUSDT–XAUUSD relative movement analyzer"),
    ("feed_health", "synchronization", "Data quality and feed health monitor"),
    ("trend", "regime", "Trend classification"),
    ("range", "regime", "Range and consolidation detection"),
    ("transition", "regime", "Market transition detection"),
    ("atr", "volatility", "ATR and volatility analyzer"),
    ("acceleration", "volatility", "Momentum acceleration analyzer"),
    ("abnormal", "volatility", "Abnormal movement detector"),
    ("swing_structure", "structure", "Swing structure and BOS / CHoCH"),
    ("momentum_composite", "momentum", "EMA, RSI and tick-volume VWAP composite"),
    ("sweep_reclaim", "liquidity", "Liquidity sweep and reclaim"),
    ("breakout_retest", "breakout", "Breakout strength and retest"),
    ("exhaustion_reversal", "reversal", "Exhaustion and reversal validation"),
    ("candle_acceptance", "candle", "Live body, wick and price acceptance"),
    ("evidence_fusion", "fusion", "Read-only A/B signal context and duplicate evidence"),
    ("forward_outcomes", "prediction", "Actual MT5 forward-outcome estimator"),
    ("cost_validity", "validation", "Spread, costs, stop and target validation"),
)
WEIGHTS: dict[str, float] = {"department_a": 5, "department_b": 5, "technical": 30,
           "price_action": 30, "prediction": 20, "quality_regime": 10}


class DepartmentCSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    enabled: bool = True
    ab_pairing_enabled: bool = True
    align_mt5_order_prices_to_tick: bool = False
    ab_sync_window_seconds: int = Field(default=60, ge=1, le=600)
    final_signal_lifetime_seconds: int = Field(default=15, ge=1, le=600)
    entry_source_policy: LevelPolicy = "REQUIRE_COMPATIBLE_LEVELS"
    sl_source_policy: LevelPolicy = "REQUIRE_COMPATIBLE_LEVELS"
    tp_source_policy: LevelPolicy = "REQUIRE_COMPATIBLE_LEVELS"
    additional_targets_source_policy: LevelPolicy = "REQUIRE_COMPATIBLE_LEVELS"
    compatible_level_authority: Literal["A", "B"] = "A"
    broker_aligned_source: Literal["OFF", "A", "B"] = "OFF"
    level_compatibility_tolerance: float = Field(default=.5, ge=0, le=100)
    min_plan_net_rr: float = Field(default=.75, gt=0, le=10)
    min_plan_flow_trades: int = Field(default=5, ge=1, le=1000)
    min_plan_flow_imbalance: float = Field(default=.02, ge=0, le=1)
    min_plan_momentum: float = Field(default=.08, ge=0, le=1)
    account_id: str = Field(default="", max_length=80)
    analysis_interval_ms: int = Field(default=250, ge=100, le=2000)
    diagnostic_interval_ms: int = Field(default=1000,ge=250,le=10000)
    processing_deadline_ms: int = Field(default=250, ge=20, le=2000)
    max_entry_deviation_price: float = Field(default=1.5, gt=0, le=100)
    max_tick_jump_price: float = Field(default=5.,gt=0,le=1000)
    max_feed_age_ms: int = Field(default=3000, ge=250, le=15000)
    max_clock_lead_ms: int = Field(default=1000, ge=0, le=1000)
    max_alignment_ms: int = Field(default=1500, ge=100, le=10000)
    rolling_seconds: int = Field(default=180, ge=30, le=3600)
    min_sync_pairs: int = Field(default=30, ge=10, le=600)
    min_sync_span_seconds: int = Field(default=30, ge=10, le=600)
    min_correlation: float = Field(default=.35, ge=0, le=.95)
    max_basis_z: float = Field(default=3.5, ge=1, le=10)
    max_basis_change_atr: float = Field(default=.75, gt=0, le=10)
    max_spread_price: float = Field(default=.6, gt=0, le=100)
    commission_price: float | None = Field(default=None, ge=0, le=100)
    slippage_price: float | None = Field(default=None, ge=0, le=100)
    min_movement_price: float = Field(default=.3, gt=0, le=100)
    min_movement_cost_ratio: float = Field(default=1.5, ge=1, le=10)
    max_stop_atr: float = Field(default=2.5, ge=.5, le=10)
    max_adverse_stop_ratio: float = Field(default=1., gt=0, le=2)
    signal_ttl_seconds: int = Field(default=15, ge=3, le=60)
    confirmation_ms: int = Field(default=250, ge=0, le=5000)
    cooldown_ms: int = Field(default=3000, ge=500, le=60000)
    watch_threshold: float = Field(default=70, ge=50, le=90)
    valid_threshold: float = Field(default=80, ge=60, le=95)
    premium_threshold: float = Field(default=90, ge=70, le=100)
    outcome_tolerance_ms: int = Field(default=2500, ge=250, le=10000)
    min_training_samples: int = Field(default=1000, ge=300, le=1000000)
    min_class_samples: int = Field(default=40, ge=10, le=1000)
    drift_min_samples: int = Field(default=200, ge=50, le=10000)
    drift_accuracy_drop: float = Field(default=.15, ge=.05, le=.5)
    weights: dict[str, float] = Field(default_factory=lambda: dict(WEIGHTS))
    subagent_enabled: dict[str, bool] = Field(default_factory=lambda: {
        key: True for key, _, _ in SUBAGENTS
    })

    @model_validator(mode="after")
    def coherent(self):
        if set(self.weights) != set(WEIGHTS) or abs(sum(self.weights.values())-100) > 1e-8:
            raise ValueError("The six evidence weights must sum to 100")
        if any(not 0 <= weight <= 100 for weight in self.weights.values()):
            raise ValueError("Invalid evidence weight")
        if sum(self.weights[k] for k in ("technical", "price_action", "prediction", "quality_regime")) <= 0:
            raise ValueError("Independent Department C decisions require positive MT5 evidence weights")
        if set(self.subagent_enabled) != {key for key, _, _ in SUBAGENTS}:
            raise ValueError("Configure exactly the 18 registered sub-agents")
        if not self.watch_threshold < self.valid_threshold < self.premium_threshold:
            raise ValueError("Watch, valid and premium thresholds must increase")
        if self.min_sync_span_seconds > self.rolling_seconds:
            raise ValueError("Synchronization warmup exceeds the observation window")
        return self
