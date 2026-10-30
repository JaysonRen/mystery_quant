"""Independent research labels, costs, denominator integrity and bounded recovery."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import pytest
from test_adaptive_short_events import order
from test_adaptive_short_probe import inputs as inputs
from test_surge_v2_computation import DAYS, session

from mystery_quant.backtest.adaptive_short_mechanism import diagnostic_event
from mystery_quant.research.adaptive_short_mechanism_statistics import mechanism_summary
from mystery_quant.strategies.adaptive_short import cash_flow


def event(sessions=None, intent=None, calendar=DAYS):
    return diagnostic_event(
        intent or order(),
        calendar,
        sessions if sessions is not None else {d: session(d) for d in calendar[1:]},
    )


def test_adjusted_label_estimated_costs_and_no_settlement_claim():
    sessions = {d: session(d) for d in DAYS[1:]}
    sessions[DAYS[5]] = session(DAYS[5], open_price=1100, factor=Decimal("1.3"))
    row = event(sessions)
    assert row["entry_date"] == DAYS[1] and row["exit_date"] == DAYS[5]
    assert row["price_repair_label"] == pytest.approx(0.43)
    assert row["factor_changed"]
    assert row["status"] == "proxy_computable"
    _, buy = cash_flow(1001, 1000, "buy", DAYS[1])
    _, sell = cash_flow(1098, 1000, "sell", DAYS[5])
    assert row["impact_estimate_cents"] == 3000
    assert row["cash_fee_estimate_cents"] == sum(buy.values()) + sum(sell.values())
    expected = 0.43 - (3000 + row["cash_fee_estimate_cents"]) / 1_000_000
    assert row["cost_adjusted_proxy"] == pytest.approx(expected)
    assert row["batch_proxy_contribution"] == pytest.approx(expected * 0.1)
    assert not {"net_cents", "net_return", "nav", "annualized"} & row.keys()


@pytest.mark.parametrize("endpoint", [1, 5])
@pytest.mark.parametrize("factor", [None, Decimal(0), Decimal("NaN"), Decimal("Infinity")])
def test_invalid_endpoint_factor_is_not_a_zero_return(endpoint, factor):
    sessions = {d: session(d) for d in DAYS[1:]}
    sessions[DAYS[endpoint]] = session(DAYS[endpoint], factor=factor)
    row = event(sessions)
    assert row["price_label_status"] == "unknown" and row["price_repair_label"] is None
    assert row["status"] == "label_unknown" and row["cost_adjusted_proxy"] is None


def test_interior_missing_factor_is_disclosed_without_fabricating_equity_clear():
    sessions = {d: session(d) for d in DAYS[1:]}
    sessions[DAYS[3]] = session(DAYS[3], factor=None)
    row = event(sessions)
    assert row["factor_window_missing"] and row["factor_changed"] is None
    assert row["price_label_status"] == "known"


@pytest.mark.parametrize(
    "at,change,status",
    [
        (1, {"open_price": 1020}, "not_bought"),
        (1, {"open_price": 1200}, "not_bought"),
        (1, {"opening": "blocked"}, "not_bought"),
        (1, {"opening": "unknown"}, "entry_unknown"),
        (1, {"st": "st"}, "not_bought"),
        (5, {"open_price": 900}, "exit_blocked"),
        (5, {"opening": "blocked"}, "exit_blocked"),
        (5, {"opening": "unknown"}, "exit_unknown"),
    ],
)
def test_opening_constraints_never_substitute_a_later_exit(at, change, status):
    sessions = {d: session(d) for d in DAYS[1:]}
    sessions[DAYS[at]] = session(DAYS[at], **change)
    row = event(sessions)
    assert row["status"] == status and row["cost_adjusted_proxy"] is None
    assert row["exit_date"] == DAYS[5] and row["quantity"] == 1000


def test_missing_d5_and_short_calendar_stay_unknown():
    sessions = {d: session(d) for d in DAYS[1:] if d != DAYS[5]}
    assert event(sessions)["status"] == "exit_unknown"
    assert event(calendar=DAYS[:5])["status"] == "right_censored"


def test_cross_year_d5_uses_market_dates_not_calendar_days():
    days = tuple(pd.bdate_range("2020-12-30", periods=7).date)
    row = event(calendar=days, intent=order(signal_date=days[0]))
    assert row["entry_date"] == date(2020, 12, 31)
    assert row["exit_date"] == date(2021, 1, 6)


@pytest.mark.parametrize("bp", [10, 25])
def test_impact_once_and_minimum_commission(bp):
    row = event(intent=order(cost_bp=bp, limit_cents=1050, quantity=100))
    assert row["buy_fee_components"]["commission"] == 500
    expected = -row["impact_ratio"] - row["cash_fee_ratio"]
    assert row["price_repair_label"] == 0
    assert row["cost_adjusted_proxy"] == pytest.approx(expected)


def test_cost_proxy_uses_exit_date_tax_after_historical_change():
    days = tuple(pd.bdate_range("2023-08-24", periods=7).date)
    row = event(calendar=days, intent=order(signal_date=days[0]))
    assert row["entry_date"] == date(2023, 8, 25)
    assert row["exit_date"] == date(2023, 8, 31)
    _, expected = cash_flow(row["exit_effective_cents"], 1000, "sell", days[5])
    assert row["sell_fee_components"] == expected
    assert expected["stamp"] == 500


def synthetic_events(strategy=0.01):
    dates = tuple(pd.bdate_range("2018-01-02", periods=60).date)
    rows = []
    for bp in (10, 25):
        for variant in ("strategy", "liquidity", "ungated"):
            for index, day in enumerate(dates):
                for code in ("000001.SZ", "000002.SZ"):
                    value = strategy if variant != "liquidity" else 0.001
                    rows.append(
                        {
                            "event_id": f"{day}-{code}-{variant}-{bp}",
                            "signal_date": day,
                            "entry_date": day,
                            "exit_date": day,
                            "ts_code": code,
                            "variant": variant,
                            "cost_bp": bp,
                            "quantity": 1000,
                            "status": "proxy_computable",
                            "cost_adjusted_proxy": value,
                            "batch_proxy_contribution": value * 0.1,
                            "price_label_status": "known",
                            "price_repair_label": value + 0.003,
                            "factor_changed": index % 2 == 0,
                            "signal_state": "neutral",
                            "known_action_count": 0,
                            "equity_unknown_count": 5,
                        }
                    )
    return pd.DataFrame(rows), dates


@pytest.mark.parametrize(
    "value,decision", [(0.01, "promising_in_proxy_scope"), (0, "not_supported")]
)
def test_paired_statistics_and_decision(value, decision):
    events, dates = synthetic_events(value)
    result = mechanism_summary(events, dates, set())
    assert result["research_conclusion"] == decision
    assert result["coverage_complete"]
    base = result["cost_scenarios"]["10"]
    assert base["strategy"]["computable"] == 120
    assert base["strategy"]["factor_changed_subset"]["events"] == 60
    assert base["matched"]["date_excess_mean"] == pytest.approx((value - 0.001) * 0.2)
    assert base["strategy"]["event_proxy_interval"] == pytest.approx([value, value])


def test_unknown_is_not_cash_zero_or_positive_overall_evidence():
    events, dates = synthetic_events()
    events.loc[0, ["status", "cost_adjusted_proxy", "batch_proxy_contribution"]] = [
        "exit_unknown",
        None,
        None,
    ]
    result = mechanism_summary(events, dates, set())
    assert result["research_conclusion"] == "promising_in_proxy_scope"
    base = result["cost_scenarios"]["10"]
    assert base["strategy"]["known_subset_direction"] == "positive"
    assert base["strategy"]["unknown_batch_dates"] == 1
    assert base["matched"]["known_dates"] == 59
    assert result["date_batches"][0]["independent_batch_proxy"] is None


def test_legal_no_entry_is_zero_and_cost_population_changes_are_explicit():
    events, dates = synthetic_events()
    events.loc[0, ["status", "cost_adjusted_proxy", "batch_proxy_contribution"]] = [
        "not_bought",
        None,
        None,
    ]
    result = mechanism_summary(events, dates, set())
    assert result["coverage_complete"]
    assert result["date_batches"][0]["independent_batch_proxy"] == pytest.approx(0.001)
    assert not result["cost_comparison"]["identical_quantities_and_statuses"]
    assert result["cost_comparison"]["difference_is_not_pure_fee_attribution"]


def test_missing_selection_day_and_small_sample_are_insufficient():
    events, dates = synthetic_events()
    result = mechanism_summary(events, dates, {dates[-1]})
    assert result["research_conclusion"] == "promising_in_proxy_scope"
    result = mechanism_summary(events.iloc[:10], dates, set())
    assert result["research_conclusion"] == "promising_in_proxy_scope"
