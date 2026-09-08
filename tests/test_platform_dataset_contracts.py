"""Offline contracts for the platform dataset's keys, features, and stock pool."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mystery_quant.selection.dataset_contract import (
    DATASET_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
    LABEL_GAIN,
    SIGNAL_KEY_COLUMNS,
    price_to_cents,
)
from mystery_quant.selection.universe import select_eligible_signals

EXPECTED_FEATURE_COLUMNS = (
    "is_main_board",
    "is_chinext",
    "is_star_market",
    "return_1d",
    "open_gap_1d",
    "intraday_return_1d",
    "amplitude_1d",
    "close_location_1d",
    "candle_body_ratio_1d",
    "upper_shadow_ratio_1d",
    "lower_shadow_ratio_1d",
    "distance_to_up_limit_1d",
    "distance_to_down_limit_1d",
    "turnover_rate",
    "turnover_rate_free",
    "volume_ratio",
    "log_amount",
    "log_total_mv",
    "log_circ_mv",
    "turnover_rate_rank",
    "return_5d",
    "return_10d",
    "return_20d",
    "return_60d",
    "volatility_5d",
    "volatility_10d",
    "volatility_20d",
    "volatility_60d",
    "amplitude_mean_5d",
    "amplitude_mean_20d",
    "max_return_10d",
    "min_return_10d",
    "drawdown_20d",
    "up_day_ratio_10d",
    "is_close_sealed_1d",
    "is_touched_up_limit_1d",
    "is_one_price_limit_up_1d",
    "limit_up_count_5d",
    "limit_up_count_10d",
    "limit_up_count_20d",
    "limit_up_count_60d",
    "days_since_limit_up",
    "rsi_6",
    "rsi_12",
    "bias_5",
    "bias_10",
    "bias_20",
    "macd_dif_ratio",
    "macd_dea_ratio",
    "macd_hist_ratio",
    "market_return_1d",
    "market_return_5d",
    "market_return_20d",
    "market_up_ratio",
    "market_limit_up_ratio",
    "market_median_turnover",
    "board_return_1d",
    "board_return_5d",
    "board_return_20d",
    "board_up_ratio",
    "board_limit_up_ratio",
    "board_median_turnover",
    "has_factor_snapshot",
    "has_limit_price",
)


def test_platform_dataset_columns_are_fixed_and_ordered() -> None:
    assert FEATURE_COLUMNS == EXPECTED_FEATURE_COLUMNS
    assert len(FEATURE_COLUMNS) == 64
    assert (*SIGNAL_KEY_COLUMNS, *EXPECTED_FEATURE_COLUMNS) == DATASET_FEATURE_COLUMNS
    assert (*DATASET_FEATURE_COLUMNS, *LABEL_COLUMNS) == HISTORY_COLUMNS
    assert LABEL_GAIN == (0, 1, 3, 15)


def test_price_to_cents_uses_decimal_half_up_and_rejects_non_finite_values() -> None:
    assert price_to_cents("1.005") == 101
    assert price_to_cents(10.5) == 1050
    assert price_to_cents("nan") is None
    assert price_to_cents("not-a-price") is None


def test_stock_pool_applies_code_st_limit_and_listing_rules() -> None:
    signal_date = date(2024, 1, 10)
    codes = [
        "600001.SH",
        "000001.SZ",
        "300001.SZ",
        "688001.SH",
        "600002.SH",
        "600003.SH",
        "600004.SH",
        "300002.SZ",
        "600005.SH",
        "430001.BJ",
    ]
    daily = pd.DataFrame({"ts_code": codes, "trade_date": [signal_date] * len(codes)})
    limits = pd.DataFrame(
        {
            "ts_code": codes[:-1],
            "trade_date": [signal_date] * (len(codes) - 1),
            "pre_close": [10.0] * (len(codes) - 1),
            "up_limit": [11.0, 11.0, 12.0, 12.0, 11.0, 10.5, 11.0, 12.0, 11.0],
            "down_limit": [9.0, 9.0, 8.0, 8.0, 9.0, 9.5, 9.0, 8.0, 9.0],
        }
    )
    stock_st = pd.DataFrame({"ts_code": ["600002.SH"], "trade_date": [signal_date]})
    stock_basic = pd.DataFrame(
        {
            "ts_code": codes[:-1],
            "list_date": [
                date(2020, 1, 1),
                date(2020, 1, 1),
                date(2020, 1, 1),
                date(2020, 1, 1),
                date(2020, 1, 1),
                date(2020, 1, 1),
                signal_date,
                date(2024, 1, 9),
                date(2020, 1, 1),
            ],
            "list_status": ["L", "L", "L", "L", "L", "L", "L", "L", "D"],
        }
    )

    result = select_eligible_signals(
        daily,
        limits,
        stock_st,
        stock_basic,
        [date(2024, 1, day) for day in range(1, 11)],
    )

    assert tuple(result.itertuples(index=False, name=None)) == tuple(
        (signal_date, code)
        for code in ("000001.SZ", "300001.SZ", "600001.SH", "600005.SH", "688001.SH")
    )


def test_stock_pool_does_not_treat_calendar_start_as_an_old_listing_ipo() -> None:
    signal_date = date(2024, 1, 1)
    daily = pd.DataFrame({"ts_code": ["600001.SH"], "trade_date": [signal_date]})
    stock_limit = pd.DataFrame(
        {
            "ts_code": ["600001.SH"],
            "trade_date": [signal_date],
            "pre_close": [10.0],
            "up_limit": [11.0],
            "down_limit": [9.0],
        }
    )
    stock_basic = pd.DataFrame({"ts_code": ["600001.SH"], "list_date": [date(2020, 1, 1)]})

    result = select_eligible_signals(
        daily,
        stock_limit,
        pd.DataFrame(),
        stock_basic,
        [signal_date, date(2024, 1, 2)],
    )

    assert tuple(result.itertuples(index=False, name=None)) == ((signal_date, "600001.SH"),)


def test_stock_pool_falls_back_to_daily_pre_close_when_limit_snapshot_omits_it() -> None:
    signal_date = date(2024, 1, 10)
    daily = pd.DataFrame(
        {
            "ts_code": ["600001.SH"],
            "trade_date": [signal_date],
            "pre_close": [10.0],
        }
    )
    stock_limit = pd.DataFrame(
        {
            "ts_code": ["600001.SH"],
            "trade_date": [signal_date],
            "pre_close": [None],
            "up_limit": [11.0],
            "down_limit": [9.0],
        }
    )

    result = select_eligible_signals(
        daily,
        stock_limit,
        pd.DataFrame(),
        pd.DataFrame({"ts_code": ["600001.SH"], "list_date": [date(2020, 1, 1)]}),
        [date(2024, 1, day) for day in range(1, 11)],
    )

    assert tuple(result.itertuples(index=False, name=None)) == ((signal_date, "600001.SH"),)
