"""Offline tests for the vectorized platform feature calculations."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from mystery_quant.factors.platform_features import build_signal_features
from mystery_quant.selection.dataset_contract import (
    DATASET_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    DatasetSourceFrames,
)


def _build_sources(
    last_index: int = 60,
    signal_index: int | None = None,
) -> tuple[DatasetSourceFrames, pd.DataFrame, date]:
    if signal_index is None:
        signal_index = last_index
    dates = [date(2024, 1, 1) + timedelta(days=index) for index in range(last_index + 1)]
    codes = ("600001.SH", "300001.SZ")
    daily_rows: list[list[object]] = []
    basic_rows: list[list[object]] = []
    adjustment_rows: list[list[object]] = []
    limit_rows: list[list[object]] = []
    factor_rows: list[list[object]] = []
    for code_index, code in enumerate(codes):
        offset = float(code_index * 10)
        for index, trade_date in enumerate(dates):
            previous_close = 10.0 + offset
            close = previous_close
            high = previous_close + 0.1
            low = previous_close - 0.1
            if index == signal_index and code_index == 0:
                close = previous_close + 0.5
                high = previous_close + 1.0
                low = previous_close - 1.0
            open_price = previous_close
            up_limit = previous_close + 1.0
            down_limit = previous_close - 1.0
            if index == signal_index - 1 and code_index == 0:
                up_limit = close
            daily_rows.append(
                [
                    code,
                    trade_date,
                    open_price,
                    high,
                    low,
                    close,
                    previous_close,
                    close - previous_close,
                    (close / previous_close - 1) * 100,
                    100.0 + code_index,
                    1_000.0 + code_index,
                ]
            )
            basic_rows.append(
                [
                    code,
                    trade_date,
                    close,
                    1.0 + code_index,
                    2.0 + code_index,
                    1.5,
                    1_000.0,
                    10_000.0 + code_index,
                    5_000.0 + code_index,
                ]
            )
            adjustment_rows.append([code, trade_date, 1.0])
            limit_rows.append([code, trade_date, previous_close, up_limit, down_limit])
            factor_rows.append(
                [
                    code,
                    trade_date,
                    close,
                    previous_close,
                    previous_close,
                    previous_close,
                    50.0,
                    50.0,
                    0.2,
                    0.1,
                    0.1,
                ]
            )

    daily = pd.DataFrame(
        daily_rows,
        columns=[
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "change",
            "pct_chg",
            "vol",
            "amount",
        ],
    )
    daily_basic = pd.DataFrame(
        basic_rows,
        columns=[
            "ts_code",
            "trade_date",
            "close",
            "turnover_rate",
            "turnover_rate_f",
            "volume_ratio",
            "pe",
            "pe_ttm",
            "pb",
        ],
    )
    adj_factor = pd.DataFrame(adjustment_rows, columns=["ts_code", "trade_date", "adj_factor"])
    stock_limit = pd.DataFrame(
        limit_rows,
        columns=["ts_code", "trade_date", "pre_close", "up_limit", "down_limit"],
    )
    factor_pro = pd.DataFrame(
        factor_rows,
        columns=[
            "ts_code",
            "trade_date",
            "close_hfq",
            "ma_hfq_5",
            "ma_hfq_10",
            "ma_hfq_20",
            "rsi_hfq_6",
            "rsi_hfq_12",
            "macd_dif_hfq",
            "macd_dea_hfq",
            "macd_hfq",
        ],
    )
    source = DatasetSourceFrames(
        daily=daily,
        daily_basic=daily_basic,
        adj_factor=adj_factor,
        stock_limit=stock_limit,
        stock_st=pd.DataFrame(columns=["ts_code", "trade_date"]),
        stock_basic=pd.DataFrame(columns=["ts_code", "list_date"]),
        factor_pro=factor_pro,
    )
    signal_date = dates[signal_index]
    eligible = pd.DataFrame({"signal_date": [signal_date] * len(codes), "ts_code": list(codes)})
    return source, eligible, signal_date


def test_features_have_fixed_schema_point_in_time_values_and_cross_section_stats() -> None:
    source, eligible, signal_date = _build_sources()

    result = build_signal_features(source, eligible)

    assert tuple(result.columns) == DATASET_FEATURE_COLUMNS
    assert len(result) == 2
    result = result.set_index("ts_code")
    row = result.loc["600001.SH"]
    assert row["signal_date"] == signal_date
    assert row["is_main_board"] == 1.0
    assert row["is_chinext"] == 0.0
    assert row["is_star_market"] == 0.0
    assert row["return_1d"] == pytest.approx(0.05)
    assert row["open_gap_1d"] == pytest.approx(0.0)
    assert row["intraday_return_1d"] == pytest.approx(0.05)
    assert row["amplitude_1d"] == pytest.approx(0.2)
    assert row["close_location_1d"] == pytest.approx(0.75)
    assert row["candle_body_ratio_1d"] == pytest.approx(0.25)
    assert row["upper_shadow_ratio_1d"] == pytest.approx(0.25)
    assert row["lower_shadow_ratio_1d"] == pytest.approx(0.5)
    assert row["distance_to_up_limit_1d"] == pytest.approx(0.05)
    assert row["distance_to_down_limit_1d"] == pytest.approx(0.15)
    assert row["return_5d"] == pytest.approx(0.05)
    assert row["is_close_sealed_1d"] == 0.0
    assert row["is_touched_up_limit_1d"] == 1.0
    assert row["is_one_price_limit_up_1d"] == 0.0
    assert row["days_since_limit_up"] == 1.0
    assert row["rsi_6"] == pytest.approx(50.0)
    assert row["bias_5"] == pytest.approx(0.05)
    assert row["macd_dif_ratio"] == pytest.approx(0.2 / 10.5)
    assert row["turnover_rate_rank"] == pytest.approx(0.5)
    assert row["market_return_1d"] == pytest.approx(0.025)
    assert row["board_return_1d"] == pytest.approx(0.05)
    assert row["has_factor_snapshot"] == 1.0
    assert row["has_limit_price"] == 1.0
    assert not np.isinf(result.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float)).any()


def test_feature_calculation_does_not_change_when_future_rows_are_added() -> None:
    short_source, eligible, _ = _build_sources(last_index=59)
    full_source, _, _ = _build_sources(last_index=60, signal_index=59)
    eligible = eligible.assign(signal_date=date(2024, 1, 1) + timedelta(days=59))

    short_result = build_signal_features(short_source, eligible)
    full_result = build_signal_features(full_source, eligible)

    pd.testing.assert_frame_equal(short_result, full_result)


def test_one_price_limit_up_feature_uses_signal_price_equality() -> None:
    source, eligible, signal_date = _build_sources()
    daily_mask = source.daily["ts_code"].eq("600001.SH") & source.daily["trade_date"].eq(
        signal_date
    )
    limit_mask = source.stock_limit["ts_code"].eq("600001.SH") & source.stock_limit[
        "trade_date"
    ].eq(signal_date)
    source.daily.loc[daily_mask, ["open", "high", "low", "close"]] = 11.0
    source.stock_limit.loc[limit_mask, "up_limit"] = 11.0

    result = build_signal_features(source, eligible).set_index("ts_code")

    assert result.loc["600001.SH", "is_one_price_limit_up_1d"] == 1.0
    assert pd.isna(result.loc["600001.SH", "amplitude_1d"])


def test_features_fall_back_to_daily_pre_close_for_limit_availability() -> None:
    source, eligible, _ = _build_sources()
    source.stock_limit.loc[:, "pre_close"] = np.nan

    result = build_signal_features(source, eligible)

    assert result["has_limit_price"].eq(1.0).all()


def test_rolling_return_and_volatility_use_adjusted_close() -> None:
    source, eligible, signal_date = _build_sources()
    source.adj_factor.loc[
        (source.adj_factor["ts_code"] == "600001.SH")
        & (source.adj_factor["trade_date"] == signal_date),
        "adj_factor",
    ] = 2.0

    result = build_signal_features(source, eligible)
    row = result.loc[result["ts_code"] == "600001.SH"].iloc[0]

    assert row["return_1d"] == pytest.approx(0.05)
    assert row["return_5d"] == pytest.approx(1.1)
    assert row["volatility_5d"] > 0


def test_missing_optional_factor_source_leaves_values_empty_without_infinity() -> None:
    source, eligible, _ = _build_sources()
    source = DatasetSourceFrames(
        daily=source.daily,
        daily_basic=source.daily_basic,
        adj_factor=source.adj_factor,
        stock_limit=source.stock_limit,
        stock_st=source.stock_st,
        stock_basic=source.stock_basic,
        factor_pro=pd.DataFrame(),
    )

    result = build_signal_features(source, eligible)

    assert result.loc[0, "has_factor_snapshot"] == 0.0
    assert pd.isna(result.loc[0, "rsi_6"])
    assert not np.isinf(result.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float)).any()


def test_invalid_price_denominators_produce_empty_features() -> None:
    source, eligible, signal_date = _build_sources()
    source.daily.loc[
        (source.daily["ts_code"] == "600001.SH") & (source.daily["trade_date"] == signal_date),
        ["pre_close", "high", "low", "amount"],
    ] = [0.0, 10.0, 10.0, 0.0]
    source.factor_pro.loc[
        (source.factor_pro["ts_code"] == "600001.SH")
        & (source.factor_pro["trade_date"] == signal_date),
        "close_hfq",
    ] = 0.0

    result = build_signal_features(source, eligible)
    row = result.loc[result["ts_code"] == "600001.SH"].iloc[0]

    assert pd.isna(row["return_1d"])
    assert pd.isna(row["amplitude_1d"])
    assert pd.isna(row["log_amount"])
    assert pd.isna(row["macd_dif_ratio"])
    assert not np.isinf(result.loc[:, FEATURE_COLUMNS].to_numpy(dtype=float)).any()
