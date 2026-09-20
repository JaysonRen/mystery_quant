from datetime import date

import pytest

from mystery_quant.strategies.swing_policy import (
    FeeSchedule,
    OpenEvent,
    affordable_quantity,
    close_exit_reason,
    fee_breakdown,
    next_session_date,
    opening_eligibility,
)

DAY = date(2026, 9, 17)


def make_open(**updates: object) -> OpenEvent:
    values: dict[str, object] = {
        "session_date": DAY,
        "ts_code": "000001.SZ",
        "open_cents": 1_000,
        "pre_close_cents": 1_000,
        "up_limit_cents": 1_100,
        "down_limit_cents": 900,
    }
    values.update(updates)
    return OpenEvent(**values)


def test_reference_fee_arithmetic_is_in_cents() -> None:
    fees = FeeSchedule()

    assert fees.impact_bps == 10
    assert affordable_quantity(1_000, 1_000_000, fees) == 900
    assert fee_breakdown(900_000, "buy", fees) == {
        "commission": 500,
        "transfer": 9,
        "stamp": 0,
        "impact": 900,
    }
    assert fee_breakdown(918_000, "sell", fees) == {
        "commission": 500,
        "transfer": 9,
        "stamp": 459,
        "impact": 918,
    }


def test_buy_uses_strict_limits_and_closed_two_percent_gap() -> None:
    assert opening_eligibility(make_open(open_cents=980), "buy").allowed
    assert opening_eligibility(make_open(open_cents=1_020), "buy").allowed
    assert opening_eligibility(make_open(open_cents=979), "buy").reason_code == (
        "opening_gap_below_minus_2pct"
    )
    assert opening_eligibility(make_open(open_cents=1_021), "buy").reason_code == (
        "opening_gap_above_plus_2pct"
    )
    assert opening_eligibility(make_open(open_cents=900), "buy").reason_code == (
        "opening_price_at_limit"
    )
    assert opening_eligibility(make_open(open_cents=1_100), "buy").reason_code == (
        "opening_price_at_limit"
    )


def test_sell_does_not_use_buy_gap_and_handles_limits_conservatively() -> None:
    sell_at_upper = opening_eligibility(make_open(open_cents=1_100), "sell")
    sell_at_lower = opening_eligibility(make_open(open_cents=900), "sell")

    assert sell_at_upper.allowed
    assert sell_at_lower.status == "blocked"
    assert sell_at_lower.reason_code == "sell_at_or_below_down_limit"
    assert opening_eligibility(make_open(open_cents=1_500), "sell").allowed


def test_suspension_risk_and_evidence_states_are_explicit() -> None:
    assert opening_eligibility(make_open(suspend_type="R"), "buy").allowed
    assert opening_eligibility(make_open(suspend_type="S"), "buy").reason_code == (
        "opening_suspension"
    )
    assert opening_eligibility(
        make_open(suspend_type="S", suspend_timing="13:00-15:00"), "buy"
    ).allowed
    assert (
        opening_eligibility(
            make_open(suspend_type="S", suspend_timing="09:30-10:00"), "buy"
        ).reason_code
        == "opening_suspension"
    )
    assert opening_eligibility(make_open(suspend_type="X"), "buy").status == "unknown"
    assert opening_eligibility(make_open(suspend_type=False), "buy").status == "unknown"
    assert (
        opening_eligibility(make_open(suspend_type="S", suspend_timing=False), "buy").status
        == "unknown"
    )
    assert (
        opening_eligibility(make_open(suspend_type="S", suspend_timing="25:00-26:00"), "buy").status
        == "unknown"
    )
    assert opening_eligibility(make_open(risk_status="ST"), "buy").status == "blocked"
    assert opening_eligibility(make_open(risk_status="unknown"), "buy").status == "unknown"
    assert opening_eligibility(make_open(risk_status=None), "buy").status == "unknown"
    assert opening_eligibility(make_open(risk_status=""), "buy").status == "unknown"
    assert opening_eligibility(make_open(risk_status="N"), "buy").allowed
    assert opening_eligibility(make_open(risk_status=False), "buy").allowed
    assert opening_eligibility(make_open(risk_status="unclassified"), "buy").status == "unknown"
    assert opening_eligibility(make_open(evidence_status="missing"), "buy").status == "unknown"
    assert opening_eligibility(make_open(evidence_status="unclassified"), "buy").status == "unknown"
    assert opening_eligibility(make_open(evidence_status="empty_confirmed"), "buy").allowed


def test_exit_policy_and_next_session_follow_the_calendar() -> None:
    assert close_exit_reason(0, -0.025) == "close_stop"
    assert close_exit_reason(0, 0.04) == "close_take"
    assert close_exit_reason(0, 0.01) is None
    assert close_exit_reason(1, 0.0) == "no_progress"
    assert close_exit_reason(1, 0.01) is None
    assert close_exit_reason(2, 0.99) == "time_exit"
    assert close_exit_reason(0, None) == "information_risk"

    calendar = (date(2026, 9, 17), date(2026, 9, 18), date(2026, 9, 21))
    assert next_session_date(calendar[0], calendar) == calendar[1]
    assert next_session_date(calendar[-1], calendar) is None
    with pytest.raises(ValueError):
        next_session_date(date(2026, 9, 19), calendar)
