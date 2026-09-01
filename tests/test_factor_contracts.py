"""Offline protection tests for point-in-time factor calculations."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
from pandas.testing import assert_frame_equal

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
)
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.factors.limit_up_base_features import BASE_FEATURE_COLUMNS, build_base_features


def _raw_frames(days: int = 80) -> tuple[pd.DataFrame, ...]:
    dates = [date(2023, 1, 1) + timedelta(days=index) for index in range(days)]
    daily_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    for index, trade_date in enumerate(dates):
        pre_close = 10.0 + index * 0.01
        close = pre_close + 0.05
        daily_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "open": pre_close,
                "high": close + 0.05,
                "low": pre_close - 0.05,
                "close": close,
                "pre_close": pre_close,
                "vol": 1_000.0 + index,
                "amount": 10_000.0 + index,
            }
        )
        limit_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "up_limit": pre_close * 1.1,
                "down_limit": pre_close * 0.9,
            }
        )
        adj_rows.append(
            {"ts_code": "600001.SH", "trade_date": trade_date, "adj_factor": 1.0}
        )
        basic_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": trade_date,
                "turnover_rate": 2.0,
                "turnover_rate_f": 2.0,
                "volume_ratio": 1.0,
                "pe": 10.0,
                "pe_ttm": 10.0,
                "pb": 1.0,
                "ps": 1.0,
                "ps_ttm": 1.0,
                "dv_ratio": 1.0,
                "dv_ttm": 1.0,
                "total_share": 1_000.0,
                "float_share": 900.0,
                "free_share": 800.0,
                "total_mv": 100_000.0,
                "circ_mv": 90_000.0,
            }
        )
    frames = []
    for dataset, rows in (
        (STOCK_DAILY_DATASET, daily_rows),
        (STOCK_LIMIT_DATASET, limit_rows),
        (STOCK_ADJ_FACTOR_DATASET, adj_rows),
        (STOCK_DAILY_BASIC_DATASET, basic_rows),
    ):
        schema = get_table_schema(dataset)
        frame = pd.DataFrame(rows)
        for column in schema.column_names:
            if column not in frame:
                frame[column] = pd.NA
        frames.append(frame.loc[:, list(schema.column_names)])
    return tuple(frames)


def test_base_features_are_point_in_time_and_preserve_missing_raw_values() -> None:
    daily, limits, adj_factor, daily_basic = _raw_frames()
    original = build_base_features(daily, limits, adj_factor, daily_basic)

    changed_daily = daily.copy()
    changed_daily.loc[changed_daily.index[-1], "close"] = 999.0
    changed_daily.loc[changed_daily.index[-1], "vol"] = 999_999.0
    changed = build_base_features(changed_daily, limits, adj_factor, daily_basic)

    assert tuple(original.columns) == ("ts_code", "trade_date", *BASE_FEATURE_COLUMNS)
    assert_frame_equal(original.iloc[:-1], changed.iloc[:-1], check_dtype=False)

    missing_basic = daily_basic.drop(index=daily_basic.index[10]).reset_index(drop=True)
    with_missing = build_base_features(daily, limits, adj_factor, missing_basic)
    missing_row = with_missing.loc[with_missing["trade_date"] == pd.Timestamp("2023-01-11")]
    assert pd.isna(missing_row.iloc[0]["turnover_rate"])


def test_base_features_are_invariant_to_input_order_and_unknown_limit_values() -> None:
    daily, limits, adj_factor, daily_basic = _raw_frames()
    expected = build_base_features(daily, limits, adj_factor, daily_basic)

    shuffled = daily.sample(frac=1.0, random_state=7).reset_index(drop=True)
    actual = build_base_features(shuffled, limits, adj_factor, daily_basic)

    assert_frame_equal(expected, actual, check_dtype=False)

    missing_limits = limits.copy()
    missing_limits.loc[10, "up_limit"] = pd.NA
    with_missing_limit = build_base_features(daily, missing_limits, adj_factor, daily_basic)
    row = with_missing_limit.loc[
        with_missing_limit["trade_date"] == pd.Timestamp("2023-01-11")
    ]
    assert pd.isna(row.iloc[0]["is_close_limit"])
