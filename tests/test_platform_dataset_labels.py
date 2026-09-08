"""Offline tests for the platform dataset's next-session labels."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mystery_quant.selection.labels import attach_next_day_labels


def test_next_day_labels_use_integer_boundaries_and_fixed_relevance_order() -> None:
    signal_date = date(2024, 1, 2)
    next_date = date(2024, 1, 3)
    codes = [
        "600001.SH",
        "600002.SH",
        "600003.SH",
        "600004.SH",
        "600005.SH",
        "600006.SH",
        "600007.SH",
        "600008.SH",
    ]
    opens = [10.30, 11.0, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0]
    closes = [11.0, 11.0, 10.8, 10.5, 9.0, 10.0, 11.0, 11.0]
    daily = pd.DataFrame(
        {
            "ts_code": codes[:5] + codes[6:],
            "trade_date": [next_date] * 7,
            "open": opens[:5] + opens[6:],
            "high": [11.0, 11.0, 10.8, 10.5, 10.0, 11.0, 11.0],
            "low": [10.0, 11.0, 9.8, 9.5, 8.9, 10.0, 10.0],
            "close": closes[:5] + closes[6:],
            "pre_close": [10.0] * 7,
            "vol": [100.0, 100.0, 100.0, 100.0, 100.0, 100.0, 0.0],
        }
    )
    stock_limit = pd.DataFrame(
        {
            "ts_code": codes[:5] + codes[6:],
            "trade_date": [next_date] * 7,
            "pre_close": [10.0] * 7,
            "up_limit": [11.0] * 7,
            "down_limit": [9.0] * 7,
        }
    )
    stock_suspend = pd.DataFrame({"ts_code": ["600007.SH"], "trade_date": [next_date]})
    signals = pd.DataFrame({"signal_date": [signal_date] * len(codes), "ts_code": codes})

    result = attach_next_day_labels(
        signals,
        daily,
        stock_limit,
        stock_suspend,
        [signal_date, next_date],
    ).set_index("ts_code")

    assert bool(result.loc["600001.SH", "target_open_eligible"])
    assert bool(result.loc["600001.SH", "target_close_sealed"])
    assert bool(result.loc["600001.SH", "target_effective_limit_up"])
    assert not bool(result.loc["600001.SH", "target_one_price_limit_up"])
    assert result.loc["600001.SH", "target_relevance"] == 3
    assert result.loc["600001.SH", "target_normalized_close_gain"] == 1.0

    assert not bool(result.loc["600002.SH", "target_open_eligible"])
    assert bool(result.loc["600002.SH", "target_close_sealed"])
    assert bool(result.loc["600002.SH", "target_one_price_limit_up"])
    assert result.loc["600002.SH", "target_relevance"] == 0
    assert result.loc["600003.SH", "target_relevance"] == 2
    assert result.loc["600004.SH", "target_relevance"] == 1
    assert result.loc["600005.SH", "target_relevance"] == 0
    assert not bool(result.loc["600007.SH", "target_open_eligible"])
    assert result.loc["600007.SH", "target_relevance"] == 0
    assert not bool(result.loc["600008.SH", "target_open_eligible"])
    assert result.loc["600008.SH", "target_relevance"] == 0


def test_missing_next_session_inputs_remain_unknown() -> None:
    signal_date = date(2024, 1, 2)
    signals = pd.DataFrame(
        {
            "signal_date": [signal_date, date(2024, 1, 3)],
            "ts_code": ["600001.SH", "600002.SH"],
        }
    )

    result = attach_next_day_labels(
        signals,
        pd.DataFrame(),
        pd.DataFrame(),
        pd.DataFrame(),
        [signal_date, date(2024, 1, 3)],
    )

    for column in (
        "target_normalized_close_gain",
        "target_open_eligible",
        "target_close_sealed",
        "target_effective_limit_up",
        "target_one_price_limit_up",
        "target_relevance",
    ):
        assert result[column].isna().all()
