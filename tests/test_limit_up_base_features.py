"""Point-in-time base feature tests."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from mystery_quant.factors.limit_up_base_features import (
    BASE_FEATURE_COLUMNS,
    build_base_features,
)


def _inputs(days: int = 6) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    start = date(2020, 1, 1)
    daily_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    for offset in range(days):
        trade_date = start + timedelta(days=offset)
        close = 10.0 + offset
        pre_close = close - 1.0
        daily_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "open": pre_close,
                "high": close,
                "low": pre_close,
                "close": close,
                "pre_close": pre_close,
                "vol": 100.0 + offset,
                "amount": 1000.0 + offset * 10.0,
            }
        )
        limit_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "up_limit": close if offset in (0, 1, 5) else close + 1.0,
            }
        )
        adj_rows.append({"ts_code": "600001.SH", "trade_date": trade_date, "adj_factor": 2.0})
        basic_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "turnover_rate": 10.0 + offset,
                "turnover_rate_f": 20.0,
                "volume_ratio": 1.5,
                "pe": -5.0,
                "pe_ttm": 10.0,
                "pb": 2.0,
                "ps": 3.0,
                "ps_ttm": 4.0,
                "dv_ratio": 1.0,
                "dv_ttm": 2.0,
                "total_share": 100.0,
                "float_share": 80.0,
                "free_share": 60.0,
                "total_mv": 1000.0,
                "circ_mv": 800.0,
            }
        )
    return (
        pd.DataFrame(daily_rows),
        pd.DataFrame(limit_rows),
        pd.DataFrame(adj_rows),
        pd.DataFrame(basic_rows),
    )


def test_base_features_match_hand_calculated_values() -> None:
    result = build_base_features(*_inputs()).sort_values("trade_date").reset_index(drop=True)
    latest = result.iloc[-1]

    assert tuple(result.columns) == ("ts_code", "trade_date", *BASE_FEATURE_COLUMNS)
    assert latest["board_main"] == 1
    assert latest["adjusted_return_1d"] == 15.0 / 14.0 - 1.0
    assert latest["adjusted_return_5d"] == 15.0 / 10.0 - 1.0
    assert latest["ma_distance_5d"] == 15.0 / np.mean([11.0, 12.0, 13.0, 14.0, 15.0]) - 1.0
    assert latest["prior_close_limit_count_5d"] == 2.0
    assert latest["prior_limit_streak"] == 0
    assert latest["free_share_ratio"] == 0.6
    assert latest["circ_mv_ratio"] == 0.8
    assert latest["turnover_rate"] == 0.15


def test_future_rows_do_not_change_existing_base_features() -> None:
    daily, limits, adj, basic = _inputs(6)
    before = build_base_features(daily, limits, adj, basic)
    changed_daily, changed_limits, changed_adj, changed_basic = _inputs(7)
    changed_daily.loc[6, "close"] = 1000.0
    changed_limits.loc[6, "up_limit"] = 1000.0
    after = build_base_features(changed_daily, changed_limits, changed_adj, changed_basic)

    columns = ["ts_code", "trade_date", *BASE_FEATURE_COLUMNS]
    pd.testing.assert_frame_equal(
        before.loc[:, columns].reset_index(drop=True),
        after.loc[after["trade_date"] <= pd.Timestamp("2020-01-06"), columns].reset_index(
            drop=True
        ),
    )


def test_base_features_replace_invalid_ratios_with_missing() -> None:
    daily, limits, adj, basic = _inputs(6)
    daily.loc[5, ["pre_close", "vol", "amount"]] = 0.0
    basic.loc[5, ["total_share", "total_mv"]] = 0.0

    result = build_base_features(daily, limits, adj, basic)
    numeric = result.select_dtypes(include=["number"])

    assert not np.isinf(numeric.to_numpy()).any()
    assert pd.isna(result.iloc[-1]["open_gap_ratio"])
    assert pd.isna(result.iloc[-1]["vwap_to_close_ratio"])
    assert pd.isna(result.iloc[-1]["free_share_ratio"])
