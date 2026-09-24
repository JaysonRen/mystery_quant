"""Offline research-pool deduplication and watch-budget checks."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mystery_quant.reso_strategies.candidate_pool import consolidate_candidates


def test_pool_keeps_one_position_with_all_explanation_labels() -> None:
    as_of = date(2026, 5, 5)
    breakout = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "trend_breakout",
                "score": 80,
                "signal_close": 20,
            },
            {
                "trade_date": as_of,
                "ts_code": "000002.SZ",
                "strategy": "trend_breakout",
                "score": 65,
                "signal_close": 15,
            },
        ]
    )
    bottom = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "B1_BOTTOM_REVERSAL",
                "score": 55,
                "signal_close": 20,
                "state": "watch",
            }
        ]
    )
    pullback = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "strong_pullback_recovery",
                "score": 50,
                "signal_close": 20,
            }
        ]
    )
    review, plan = consolidate_candidates((breakout, pullback, bottom), as_of, "neutral")
    assert review["ts_code"].tolist() == ["000001.SZ", "000002.SZ"]
    assert review["matched"].iloc[0] == [
        "trend_breakout",
        "strong_pullback_recovery",
        "B1_BOTTOM_REVERSAL",
        "S6_bottom_reversal",
    ]
    assert plan["ts_code"].tolist() == ["000001.SZ", "000002.SZ"]
    assert consolidate_candidates((breakout, pullback, bottom), as_of, "panic")[1].empty


def test_pool_does_not_fill_missing_quota_with_watch_signals() -> None:
    as_of = date(2026, 5, 5)
    watch = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000001.SZ",
                "strategy": "pre_breakout_accumulation",
                "score": 90,
                "signal_close": 20,
            }
        ]
    )
    review, plan = consolidate_candidates((watch,), as_of, "risk_on")
    assert review["state"].tolist() == ["watch"]
    assert plan.empty
    empty, plan = consolidate_candidates((pd.DataFrame(),), as_of, "neutral")
    assert empty.empty and plan.empty


def test_pool_ranks_scores_within_price_limit_rule_groups() -> None:
    as_of = date(2026, 5, 5)
    frame = pd.DataFrame(
        {
            "trade_date": [as_of] * 3,
            "ts_code": ["000001.SZ", "000002.SZ", "300001.SZ"],
            "strategy": ["trend_breakout"] * 3,
            "score": [90, 70, 60],
            "signal_close": [10, 10, 10],
        }
    )
    groups = pd.Series(["10pct", "10pct", "20pct"], index=["000001.SZ", "000002.SZ", "300001.SZ"])
    review, _ = consolidate_candidates((frame,), as_of, "neutral", groups)
    ranks = review.set_index("ts_code")[["rule_group", "group_rank"]]
    assert ranks.loc["000001.SZ"].tolist() == ["10pct", 1.0]
    assert ranks.loc["000002.SZ"].tolist() == ["10pct", 0.0]
    assert ranks.loc["300001.SZ"].tolist() == ["20pct", 0.5]
