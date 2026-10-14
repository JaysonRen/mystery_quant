"""Opening-only fills, historical cash fees and mutually exclusive event outcomes."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from test_surge_v2_computation import CODE, DAYS, session

from mystery_quant.backtest.adaptive_short_events import replay_event
from mystery_quant.strategies.adaptive_short import (
    AdaptiveIntent,
    cash_flow,
    effective_price,
    historical_fees,
    quantity_at_close,
)


def order(**changes):
    return replace(
        AdaptiveIntent(
            "test", DAYS[0], CODE, "strategy", 10, 1, 1010, 1000, Decimal("0.04"), Decimal(1)
        ),
        **changes,
    )


def annotated(day, **kwargs):
    value = session(day, **kwargs)
    return replace(
        value,
        bars={
            CODE: replace(
                value.bars[CODE],
                corporate_action_status="clear",
                reference_price_status="unchanged",
            )
        },
    )


def replay(sessions=None, signals=None, intent=None, calendar=DAYS):
    sessions = sessions or {day: annotated(day) for day in calendar[1:]}
    signals = signals or {day: (-0.01, "neutral") for day in calendar}
    return replay_event(intent or order(), calendar, sessions.__getitem__, signals)


def test_d5_time_exit_cash_and_no_intraday_high_profit():
    sessions = {day: annotated(day, high=1190, low=950) for day in DAYS[1:]}
    row, records = replay(sessions)
    assert row["status"] == "resolved"
    assert row["entry_date"] == DAYS[1] and row["exit_date"] == DAYS[5]
    assert row["holding_sessions"] == 5 and row["trigger_date"] == DAYS[4]
    assert row["exit_reason"] == "time_d5_open" and row["net_cents"] < 0
    assert row["gross_cents"] - row["impact_cents"] - row["cash_fees_cents"] == row["net_cents"]
    assert [record["opening_action"] for record in records] == [
        "buy",
        "none",
        "none",
        "none",
        "sell",
    ]
    assert records[0]["close_cents"] == 1000 and records[0]["close_e3"] == -0.01
    assert records[0]["close_market_state"] == "neutral"
    assert records[0]["bar_evidence_as_of"].endswith("T15:00:00+08:00")


@pytest.mark.parametrize("trigger", ["stop", "repair", "weak"])
def test_d1_close_exit_waits_for_d2_open(trigger):
    sessions = {
        day: annotated(day, close=950 if trigger == "stop" else 1000, low=940) for day in DAYS[1:]
    }
    signals = {
        day: (0 if trigger == "repair" else -0.01, "weak" if trigger == "weak" else "neutral")
        for day in DAYS
    }
    row, records = replay(sessions, signals)
    assert row["exit_date"] == DAYS[2]
    assert row["holding_sessions"] == 2 and records[0]["opening_action"] == "buy"


def test_frozen_limit_and_quantity_survive_next_open_gaps():
    sessions = {day: annotated(day, open_price=1020) for day in DAYS[1:]}
    row, _ = replay(sessions)
    assert row["status"] == "not_bought" and row["net_cents"] is None
    sessions[DAYS[1]] = annotated(DAYS[1], open_price=950)
    row, records = replay(sessions)
    assert row["quantity"] == 1000 and records[0]["quantity"] == 1000
    assert records[0]["price_cents"] == 951


@pytest.mark.parametrize("blocked", ["limit", "suspension"])
def test_blocked_d5_sell_is_retried_without_cancelling_exit(blocked):
    sessions = {day: annotated(day) for day in DAYS[1:]}
    sessions[DAYS[5]] = annotated(
        DAYS[5],
        open_price=900 if blocked == "limit" else 1000,
        opening="blocked" if blocked == "suspension" else "clear",
    )
    row, _ = replay(sessions)
    assert row["status"] == "resolved" and row["exit_date"] == DAYS[6]
    assert row["holding_sessions"] == 6 and row["blocked_days"] == 1


def test_exit_gap_is_realised_at_open_instead_of_stop_threshold():
    sessions = {day: annotated(day, close=950, low=900) for day in DAYS[1:]}
    sessions[DAYS[2]] = annotated(DAYS[2], open_price=920)
    row, records = replay(sessions)
    assert row["status"] == "resolved" and records[-1]["price_cents"] == 919
    assert row["gross_cents"] == -80_000


@pytest.mark.parametrize("corporate", ["unknown", "present"])
def test_equal_factor_does_not_clear_missing_or_real_equity_obligation(corporate):
    sessions = {day: annotated(day) for day in DAYS[1:]}
    first = sessions[DAYS[1]]
    sessions[DAYS[1]] = replace(
        first, bars={CODE: replace(first.bars[CODE], corporate_action_status=corporate)}
    )
    row, records = replay(sessions)
    assert row["status"] == "equity_unknown" and row["net_cents"] is None
    assert row["exit_date"] is None
    assert any(record.get("opening_reason") == "unresolved_share_obligation" for record in records)


def test_sell_date_close_missing_evidence_preserves_fill_but_not_settled_profit():
    sessions = {day: annotated(day) for day in DAYS[1:]}
    sessions[DAYS[5]] = replace(sessions[DAYS[5]], bars={})
    row, _ = replay(sessions)
    assert row["status"] == "equity_unknown" and row["exit_cash_cents"] > 0
    assert row["cash_net_cents"] < 0 and row["net_cents"] is None


def test_missing_exit_quote_is_sticky_unknown_even_after_later_fill():
    sessions = {day: annotated(day) for day in DAYS[1:]}
    sessions[DAYS[5]] = replace(sessions[DAYS[5]], opens={})
    row, _ = replay(sessions)
    assert row["status"] == "execution_unknown" and row["exit_date"] == DAYS[6]
    assert row["net_cents"] is None


def test_right_censor_and_known_block_are_distinct_terminal_states():
    row, _ = replay(calendar=DAYS[:4])
    assert row["status"] == "right_censored"
    sessions = {
        day: annotated(day, opening="blocked" if day == DAYS[5] else "clear") for day in DAYS[1:6]
    }
    row, _ = replay(sessions, calendar=DAYS[:6])
    assert row["status"] == "blocked_exit"


def test_ungated_disables_weak_exit_but_retains_time_and_stop():
    signals = {day: (-0.01, "weak") for day in DAYS}
    row, _ = replay(signals=signals, intent=order(variant="ungated"))
    assert row["exit_date"] == DAYS[5]


@pytest.mark.parametrize(
    "day,transfer,stamp",
    [
        (date(2022, 4, 28), 20, 1000),
        (date(2022, 4, 29), 10, 1000),
        (date(2023, 8, 27), 10, 1000),
        (date(2023, 8, 28), 10, 500),
    ],
)
def test_historical_fees_and_minimum_commission(day, transfer, stamp):
    fees = historical_fees(day)
    assert (fees.transfer_ppm, fees.sell_stamp_ppm, fees.impact_ppm) == (transfer, stamp, 0)
    spent, buy = cash_flow(1000, 100, "buy", day)
    received, sell = cash_flow(1000, 100, "sell", day)
    assert buy["commission"] == sell["commission"] == 500
    assert spent - received == sum(buy.values()) + sum(sell.values())


def test_historical_fee_boundary_uses_sell_date():
    buy_day, sell_day = date(2023, 8, 25), date(2023, 8, 28)
    days = (date(2023, 8, 24), buy_day, sell_day)
    signals = {day: (0.0, "neutral") for day in days}
    _, records = replay(
        {day: annotated(day) for day in days[1:]}, signals, order(signal_date=days[0]), days
    )
    assert records[-1]["stamp"] == 500


def test_quantity_respects_full_fee_stop_risk_and_lot_granularity():
    quantity = quantity_at_close(1010, Decimal("0.04"), 25, DAYS[0], 10_000_000, 2_000_000, 50_000)
    spent, _ = cash_flow(1010, quantity, "buy", DAYS[0])
    stop = effective_price(969, 25, "sell")
    received, _ = cash_flow(stop, quantity, "sell", DAYS[0])
    assert quantity % 100 == 0 and spent - received <= 50_000 and 1010 * quantity <= 2_000_000
    extra_buy, _ = cash_flow(1010, quantity + 100, "buy", DAYS[0])
    extra_sell, _ = cash_flow(stop, quantity + 100, "sell", DAYS[0])
    assert extra_buy - extra_sell > 50_000


def test_exit_policy_missing_close_is_never_a_known_time_return():
    sessions = {day: annotated(day) for day in DAYS[1:]}
    value = sessions[DAYS[2]]
    sessions[DAYS[2]] = replace(value, bars={CODE: replace(value.bars[CODE], close_cents=None)})
    row, _ = replay(sessions)
    assert row["status"] == "execution_unknown"


def test_current_register_absence_is_not_clear():
    from mystery_quant.selection.adaptive_short_contract import EquityEvidence

    evidence = EquityEvidence(
        present=frozenset({(DAYS[1], CODE)}), clear=frozenset({(DAYS[1], CODE), (DAYS[2], CODE)})
    )
    assert evidence.status(DAYS[1], CODE) == "present"
    assert evidence.status(DAYS[2], CODE) == "clear"
    assert evidence.status(DAYS[3], CODE) == "unknown"
