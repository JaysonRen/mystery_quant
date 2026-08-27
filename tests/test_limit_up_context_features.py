"""Technical and cross-sectional feature tests."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from mystery_quant.data.schemas import STOCK_FACTOR_PRO_SCHEMA
from mystery_quant.factors.limit_up_base_features import build_base_features
from mystery_quant.factors.limit_up_context_features import (
    CONTEXT_FEATURE_COLUMNS,
    build_context_features,
)


def _raw_inputs(days: int = 21) -> tuple[pd.DataFrame, ...]:
    daily_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    factor_rows: list[dict[str, object]] = []
    for code_index, code in enumerate(("600001.SH", "300001.SZ")):
        for offset in range(days):
            trade_date = date(2020, 1, 1) + timedelta(days=offset)
            close = 10.0 + code_index * 10.0 + offset
            pre_close = close - 1.0
            daily_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "open": pre_close,
                    "high": close,
                    "low": pre_close,
                    "close": close,
                    "pre_close": pre_close,
                    "vol": 100.0 + offset,
                    "amount": (1000.0 + offset) * (code_index + 1),
                }
            )
            limit_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "up_limit": close if offset == 20 else close + 1.0,
                }
            )
            adj_rows.append({"ts_code": code, "trade_date": trade_date, "adj_factor": 1.0})
            basic_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "turnover_rate": 10.0 * (code_index + 1),
                    "turnover_rate_f": 20.0,
                    "volume_ratio": 1.5,
                    "pe": 10.0,
                    "pe_ttm": 11.0,
                    "pb": 2.0,
                    "ps": 3.0,
                    "ps_ttm": 4.0,
                    "dv_ratio": 1.0,
                    "dv_ttm": 2.0,
                    "total_share": 100.0,
                    "float_share": 80.0,
                    "free_share": 60.0,
                    "total_mv": 1000.0 * (code_index + 1),
                    "circ_mv": 800.0 * (code_index + 1),
                }
            )
            factor = {column: None for column in STOCK_FACTOR_PRO_SCHEMA.column_names}
            factor.update(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close_hfq": close,
                    "boll_lower_hfq": close - 2.0,
                    "boll_mid_hfq": close,
                    "boll_upper_hfq": close + 2.0,
                    "atr_hfq": 1.0,
                    "obv_hfq": 100.0 + offset,
                    "macd_hfq": 0.5,
                    "macd_dea_hfq": 0.25,
                    "macd_dif_hfq": 0.75,
                    "kdj_hfq": 50.0,
                    "kdj_k_hfq": 55.0,
                    "kdj_d_hfq": 45.0,
                    "rsi_hfq_6": 60.0,
                    "rsi_hfq_12": 55.0,
                    "rsi_hfq_24": 50.0,
                    "cci_hfq": 100.0,
                    "roc_hfq": 5.0,
                    "trix_hfq": 1.0,
                    "wr_hfq": -20.0,
                }
            )
            for window in (5, 10, 20, 60, 90, 250):
                factor[f"ma_hfq_{window}"] = close - 1.0
            factor_rows.append(factor)
    return (
        pd.DataFrame(daily_rows),
        pd.DataFrame(limit_rows),
        pd.DataFrame(adj_rows),
        pd.DataFrame(basic_rows),
        pd.DataFrame(factor_rows),
    )


def test_context_features_include_technical_market_and_candidate_ranks() -> None:
    daily, limits, adj, basic, factor = _raw_inputs()
    base = build_base_features(daily, limits, adj, basic)
    signal_date = date(2020, 1, 21)
    candidates = pd.DataFrame(
        [("600001.SH", signal_date), ("300001.SZ", signal_date)],
        columns=["ts_code", "trade_date"],
    )

    result = build_context_features(base, daily, limits, basic, factor, candidates)
    main = result.loc[result["ts_code"] == "600001.SH"].iloc[0]
    chinext = result.loc[result["ts_code"] == "300001.SZ"].iloc[0]

    assert tuple(result.columns) == ("ts_code", "trade_date", *CONTEXT_FEATURE_COLUMNS)
    assert main["normalized_macd_hfq"] == 0.5 / 30.0
    assert main["boll_position_hfq"] == 0.5
    assert main["boll_width_hfq"] == 4.0 / 30.0
    assert main["market_close_limit_count"] == 2
    assert main["market_candidate_count"] == 2
    assert main["candidate_percentile_log_amount"] == 0.0
    assert chinext["candidate_percentile_log_amount"] == 1.0
    assert main["has_daily_basic"] == 1
    assert main["has_factor_pro"] == 1


def test_percentile_ranks_support_candidates_on_multiple_dates() -> None:
    daily, limits, adj, basic, factor = _raw_inputs()
    base = build_base_features(daily, limits, adj, basic)
    candidates = pd.DataFrame(
        [
            (ts_code, signal_date)
            for signal_date in (date(2020, 1, 20), date(2020, 1, 21))
            for ts_code in ("600001.SH", "300001.SZ")
        ],
        columns=["ts_code", "trade_date"],
    )

    result = build_context_features(base, daily, limits, basic, factor, candidates)

    assert len(result) == 4
    for _, group in result.groupby("trade_date"):
        assert sorted(group["candidate_percentile_log_amount"].tolist()) == [0.0, 1.0]


def test_context_feature_missing_factor_row_is_preserved() -> None:
    daily, limits, adj, basic, factor = _raw_inputs()
    signal_date = pd.Timestamp("2020-01-21")
    is_missing_row = (factor["ts_code"] == "600001.SH") & (
        pd.to_datetime(factor["trade_date"]) == signal_date
    )
    factor = factor.loc[~is_missing_row]
    base = build_base_features(daily, limits, adj, basic)
    candidates = pd.DataFrame([("600001.SH", signal_date)], columns=["ts_code", "trade_date"])

    result = build_context_features(base, daily, limits, basic, factor, candidates)

    assert len(result) == 1
    assert result.loc[0, "has_factor_pro"] == 0
    assert pd.isna(result.loc[0, "normalized_macd_hfq"])


def test_percentiles_are_bounded_and_future_data_does_not_change_signal() -> None:
    inputs = _raw_inputs()
    daily, limits, adj, basic, factor = inputs
    base = build_base_features(daily, limits, adj, basic)
    candidates = pd.DataFrame(
        [("600001.SH", date(2020, 1, 21)), ("300001.SZ", date(2020, 1, 21))],
        columns=["ts_code", "trade_date"],
    )
    before = build_context_features(base, daily, limits, basic, factor, candidates)

    future_inputs = _raw_inputs(22)
    future_daily, future_limits, future_adj, future_basic, future_factor = future_inputs
    future_daily.loc[future_daily["trade_date"] == date(2020, 1, 22), "close"] = 9999.0
    future_base = build_base_features(future_daily, future_limits, future_adj, future_basic)
    after = build_context_features(
        future_base, future_daily, future_limits, future_basic, future_factor, candidates
    )

    pd.testing.assert_frame_equal(before, after)
    percentile_columns = [column for column in before if "percentile" in column]
    values = before[percentile_columns].to_numpy(dtype="float64")
    assert np.nanmin(values) >= 0.0
    assert np.nanmax(values) <= 1.0
