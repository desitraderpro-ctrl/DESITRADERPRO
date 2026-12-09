from decimal import ROUND_FLOOR, Decimal

from .models import RiskProfile, SizeRequest


def size_position(request: SizeRequest):
    r = request
    if r.volume_min > r.volume_max:
        raise ValueError("Broker volume minimum exceeds maximum")
    # Never increase risk using floating profits. Floating losses do reduce the base.
    basis = min(r.equity, r.confirmed_balance)
    budget = basis * r.profile.risk_percent / Decimal(100)
    per_lot = (
        r.stop_distance / r.tick_size * r.tick_value + r.commission_per_lot + r.slippage_per_lot
    )
    raw = budget / per_lot
    caps = {
        "risk_budget": raw,
        "trade_cap": r.profile.lot_cap,
        "broker_max": r.volume_max,
        "symbol_cap": r.symbol_remaining_cap,
        "account_cap": r.account_remaining_cap,
        "portfolio_cap": r.portfolio_remaining_cap,
        "margin": r.free_margin / r.margin_per_lot,
    }
    capped = min(caps.values())
    volume = (capped / r.volume_step).to_integral_value(rounding=ROUND_FLOOR) * r.volume_step
    approved = volume >= r.volume_min
    return {
        "approved": approved,
        "volume": str(volume if approved else Decimal(0)),
        "basis": str(basis),
        "risk_budget": str(budget),
        "loss_per_lot": str(per_lot),
        "raw_volume": str(raw),
        "cap_reason": min(caps, key=lambda k: caps[k]),
        "reason": "WITHIN_CAPS" if approved else "BELOW_BROKER_MINIMUM",
        "inputs": r.model_dump(mode="json"),
        "execution_authorized": False,
    }


def risk_rejections(profile: RiskProfile, state: dict):
    reasons = []
    required = (
        "quote_age_ms",
        "spread_points",
        "daily_loss_percent",
        "drawdown_percent",
        "position_count",
        "symbol_position_count",
        "consecutive_losses",
        "session_open",
        "specs_verified",
        "reconciled",
        "news_clear",
        "portfolio_clear",
        "margin_clear",
    )
    if any(state.get(k) is None for k in required):
        return ["MISSING_RISK_INPUT"]
    for condition, reason in (
        (state.get("kill_switch", True), "KILL_SWITCH"),
        (not state.get("armed", False), "NOT_ARMED"),
        (
            state["quote_age_ms"] > profile.max_quote_age_ms or state["quote_age_ms"] < -1000,
            "STALE_QUOTE",
        ),
        (state["spread_points"] > profile.max_spread_points, "SPREAD_LIMIT"),
        (
            Decimal(str(state["daily_loss_percent"])) >= profile.daily_loss_percent,
            "DAILY_LOSS_LOCK",
        ),
        (Decimal(str(state["drawdown_percent"])) >= profile.drawdown_percent, "DRAWDOWN_LOCK"),
        (state["position_count"] >= profile.max_positions, "POSITION_LIMIT"),
        (state["symbol_position_count"] >= profile.max_per_symbol, "SYMBOL_LIMIT"),
        (state["consecutive_losses"] >= profile.consecutive_losses, "LOSS_STREAK_LOCK"),
        (not state["session_open"], "SESSION_CLOSED"),
        (not state["specs_verified"], "UNVERIFIED_CONTRACT"),
        (not state["reconciled"], "RECONCILIATION_REQUIRED"),
        (not state["news_clear"], "NEWS_LOCK"),
        (not state["portfolio_clear"], "PORTFOLIO_LIMIT"),
        (not state["margin_clear"], "MARGIN_LIMIT"),
    ):
        if condition:
            reasons.append(reason)
    return reasons
