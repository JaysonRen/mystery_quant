"""Offline research-plan price and cash-reservation checks."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mystery_quant.reso_strategies.research_plan import build_research_plan


def test_plan_reserves_worst_allowed_buy_price_and_fees() -> None:
    as_of = date(2026, 5, 5)
    candidates = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "trend_breakout",
                "matched": ["trend_breakout"],
                "signal_close": 20.0,
            },
            {
                "trade_date": as_of,
                "ts_code": "000002.SZ",
                "strategy": "S2_strong_pullback",
                "matched": ["S2_strong_pullback"],
                "signal_close": 20.0,
            },
        ]
    )
    plan = build_research_plan(candidates)
    assert plan["quantity_cap"].tolist() == [200, 200]
    assert plan["entry_low"].tolist() == [19.6, 19.6]
    assert plan["entry_high"].tolist() == [20.4, 20.4]
    assert plan["invalid_price"].tolist() == [19.6, 19.6]
    assert plan["stop_price"].tolist() == [19.0, 19.0]
    assert all(plan["reserved_cash"] > plan["quantity_cap"] * plan["entry_high"])
    assert plan["reserved_cash"].sum() <= 45_000


def test_plan_does_not_invent_fill_or_expand_remaining_budget() -> None:
    as_of = date(2026, 5, 5)
    expensive = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "trend_breakout",
                "matched": ["trend_breakout"],
                "signal_close": 80,
            }
        ]
    )
    assert build_research_plan(expensive).empty
    assert build_research_plan(expensive.assign(signal_close=pd.NA)).empty
    assert build_research_plan(pd.DataFrame()).empty
