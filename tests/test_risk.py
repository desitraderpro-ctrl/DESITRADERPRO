from decimal import Decimal

import pytest
from pydantic import ValidationError

from desitraderpro.models import RiskProfile, SizeRequest
from desitraderpro.risk import risk_rejections, size_position


def sizing(**updates):
    values = dict(
        equity="10000",
        confirmed_balance="10000",
        stop_distance="2.50",
        tick_size="0.01",
        tick_value="1",
        commission_per_lot="5",
        slippage_per_lot="5",
        volume_min="0.01",
        volume_max="100",
        volume_step="0.01",
        margin_per_lot="2000",
        free_margin="1000",
        symbol_remaining_cap="1",
        account_remaining_cap="1",
        portfolio_remaining_cap="1",
    )
    values.update(updates)
    return SizeRequest(**values)


def test_round_down_and_money_budget():
    result = size_position(sizing())
    assert result["volume"] == "0.09"
    assert Decimal(result["volume"]) * Decimal(result["loss_per_lot"]) <= Decimal(
        result["risk_budget"]
    )
    assert result["execution_authorized"] is False


def test_floating_profit_never_increases_risk():
    assert size_position(sizing(equity="50000"))["risk_budget"] == "25.00"
    assert Decimal(size_position(sizing(equity="9000"))["risk_budget"]) == Decimal("22.5")


@pytest.mark.parametrize(
    "field", ["symbol_remaining_cap", "account_remaining_cap", "portfolio_remaining_cap"]
)
def test_each_remaining_cap(field):
    assert size_position(sizing(**{field: "0.02"}))["volume"] == "0.02"


def test_margin_and_minimum_do_not_round_up():
    result = size_position(sizing(free_margin="1"))
    assert not result["approved"]
    assert result["volume"] == "0"
    assert result["reason"] == "BELOW_BROKER_MINIMUM"


@pytest.mark.parametrize(
    "field,value",
    [
        ("tick_value", "0"),
        ("tick_size", "0"),
        ("stop_distance", "-1"),
        ("equity", "NaN"),
        ("commission_per_lot", None),
    ],
)
def test_critical_unknown_or_invalid_inputs_rejected(field, value):
    with pytest.raises(ValidationError):
        sizing(**{field: value})


def test_risk_requires_all_state_and_checks_boundaries():
    profile = RiskProfile()
    assert risk_rejections(profile, {}) == ["MISSING_RISK_INPUT"]
    state = dict(
        quote_age_ms=100,
        spread_points=10,
        daily_loss_percent=0,
        drawdown_percent=0,
        position_count=0,
        symbol_position_count=0,
        consecutive_losses=0,
        session_open=True,
        specs_verified=True,
        reconciled=True,
        news_clear=True,
        portfolio_clear=True,
        margin_clear=True,
        kill_switch=False,
        armed=True,
    )
    assert not risk_rejections(profile, state)
    state.update(daily_loss_percent=1, quote_age_ms=501, position_count=2, reconciled=False)
    assert set(risk_rejections(profile, state)) == {
        "DAILY_LOSS_LOCK",
        "STALE_QUOTE",
        "POSITION_LIMIT",
        "RECONCILIATION_REQUIRED",
    }
