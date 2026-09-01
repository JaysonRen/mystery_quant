"""Technical, market-environment, candidate-rank, and calendar features."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import numpy as np
import pandas as pd

_KEYS: Final[tuple[str, str]] = ("ts_code", "trade_date")
_HFQ_MA_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60, 90, 250)
_NORMALIZED_TECHNICAL = ("macd_hfq", "macd_dea_hfq", "macd_dif_hfq")
_DIRECT_TECHNICAL = (
    "kdj_hfq",
    "kdj_k_hfq",
    "kdj_d_hfq",
    "rsi_hfq_6",
    "rsi_hfq_12",
    "rsi_hfq_24",
    "cci_hfq",
    "roc_hfq",
    "trix_hfq",
    "wr_hfq",
)
_MARKET_RANK_SOURCES = (
    "log_amount",
    "turnover_rate",
    "log_circ_mv",
    "adjusted_return_5d",
    "adjusted_return_20d",
    "volatility_20d",
    "open_gap_ratio",
    "daily_return_ratio",
    "intraday_range_ratio",
    "volume_ratio",
    "price_position_60d",
)
_BOARD_RANK_SOURCES = (
    "open_gap_ratio",
    "daily_return_ratio",
    "intraday_range_ratio",
    "volume_ratio",
    "price_position_60d",
)

TECHNICAL_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *(f"hfq_ma_distance_{window}d" for window in _HFQ_MA_WINDOWS),
    *(f"normalized_{column}" for column in _NORMALIZED_TECHNICAL),
    *_DIRECT_TECHNICAL,
    "boll_position_hfq",
    "boll_width_hfq",
    "atr_ratio_hfq",
    "obv_change_5d",
    "obv_change_20d",
)
MARKET_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "market_return_mean",
    "market_return_median",
    "market_return_std",
    "market_positive_ratio",
    "market_close_limit_count",
    "market_close_limit_ratio",
    "market_close_down_limit_count",
    "market_amplitude_mean",
    "market_above_ma_20_ratio",
    "market_above_ma_60_ratio",
    "market_stock_count",
    "board_return_mean",
    "board_return_median",
    "board_return_std",
    "board_positive_ratio",
    "board_close_limit_count",
    "board_close_limit_ratio",
    "board_close_down_limit_count",
    "board_amplitude_mean",
    "board_above_ma_20_ratio",
    "board_above_ma_60_ratio",
    "board_stock_count",
    *(f"market_percentile_{source}" for source in _MARKET_RANK_SOURCES),
    *(f"board_percentile_{source}" for source in _BOARD_RANK_SOURCES),
)
CALENDAR_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "weekday_0",
    "weekday_1",
    "weekday_2",
    "weekday_3",
    "weekday_4",
    "month_sin",
    "month_cos",
    "has_daily_basic",
    "has_factor_pro",
)
CONTEXT_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *TECHNICAL_FEATURE_COLUMNS,
    *MARKET_FEATURE_COLUMNS,
    *CALENDAR_FEATURE_COLUMNS,
)

_BASE_REQUIRED = (
    *_KEYS,
    "board_main",
    "board_chinext",
    "board_star",
    "daily_return_ratio",
    "open_gap_ratio",
    "intraday_range_ratio",
    "log_amount",
    "turnover_rate",
    "volume_ratio",
    "log_circ_mv",
    "adjusted_return_5d",
    "adjusted_return_20d",
    "volatility_20d",
    "price_position_60d",
    "ma_distance_20d",
    "ma_distance_60d",
    "is_close_limit",
    "is_close_down_limit",
)
_FACTOR_REQUIRED = (
    *_KEYS,
    "close_hfq",
    *(f"ma_hfq_{window}" for window in _HFQ_MA_WINDOWS),
    *_NORMALIZED_TECHNICAL,
    *_DIRECT_TECHNICAL,
    "boll_lower_hfq",
    "boll_mid_hfq",
    "boll_upper_hfq",
    "atr_hfq",
    "obv_hfq",
)


def build_context_features(
    base_features: pd.DataFrame,
    daily_basic: pd.DataFrame,
    factor_pro: pd.DataFrame,
    candidate_keys: pd.DataFrame,
) -> pd.DataFrame:
    """Build context features for selected candidate keys.

    Args:
        base_features: Full-market base features including required history.
        daily_basic: Raw daily-basic rows used for availability flags.
        factor_pro: Raw professional factor rows including required history.
        candidate_keys: Eligible ``ts_code`` and ``trade_date`` pairs.

    Returns:
        Candidate-keyed context features in stable registry order.

    Raises:
        ValueError: If an input is missing required columns.
    """
    _require_columns(base_features, _BASE_REQUIRED, "base_features")
    _require_columns(daily_basic, _KEYS, "daily_basic")
    _require_columns(factor_pro, _FACTOR_REQUIRED, "factor_pro")
    _require_columns(candidate_keys, _KEYS, "candidate_keys")
    candidates = _select_candidates(base_features, candidate_keys).copy()
    technical = _build_technical_features(factor_pro)
    candidates = candidates.merge(
        _select_candidates(technical, candidate_keys),
        on=list(_KEYS),
        how="left",
        validate="one_to_one",
    )
    _add_availability_flags(candidates, daily_basic, factor_pro)
    _add_market_features(candidates)
    _add_cross_section_ranks(candidates)
    _add_calendar_features(candidates)
    result = candidates.loc[:, [*_KEYS, *CONTEXT_FEATURE_COLUMNS]]
    result = result.replace([np.inf, -np.inf], np.nan)
    return result.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)


def _add_availability_flags(
    panel: pd.DataFrame,
    daily_basic: pd.DataFrame,
    factor_pro: pd.DataFrame,
) -> None:
    keys = list(_KEYS)
    basic_keys = _normalize_dates(daily_basic.loc[:, keys]).drop_duplicates()
    basic_keys["has_daily_basic"] = 1
    factor_keys = _normalize_dates(factor_pro.loc[:, keys]).drop_duplicates()
    factor_keys["has_factor_pro"] = 1
    basic_flags = panel.loc[:, keys].merge(basic_keys, on=keys, how="left", validate="one_to_one")
    factor_flags = panel.loc[:, keys].merge(factor_keys, on=keys, how="left", validate="one_to_one")
    panel["has_daily_basic"] = basic_flags["has_daily_basic"].fillna(0).to_numpy()
    panel["has_factor_pro"] = factor_flags["has_factor_pro"].fillna(0).to_numpy()
    panel[["has_daily_basic", "has_factor_pro"]] = panel[
        ["has_daily_basic", "has_factor_pro"]
    ].fillna(0)


def _build_technical_features(factor_pro: pd.DataFrame) -> pd.DataFrame:
    panel = _normalize_dates(factor_pro.loc[:, list(_FACTOR_REQUIRED)])
    numeric = [column for column in panel.columns if column not in _KEYS]
    panel[numeric] = panel[numeric].apply(pd.to_numeric, errors="coerce")
    panel = panel.sort_values(["ts_code", "trade_date"]).reset_index(drop=True).copy()
    _add_technical_features(panel)
    return panel.loc[:, [*_KEYS, *TECHNICAL_FEATURE_COLUMNS]]


def _add_technical_features(panel: pd.DataFrame) -> None:
    for window in _HFQ_MA_WINDOWS:
        panel[f"hfq_ma_distance_{window}d"] = (
            _ratio(panel["close_hfq"], panel[f"ma_hfq_{window}"]) - 1.0
        )
    for column in _NORMALIZED_TECHNICAL:
        panel[f"normalized_{column}"] = _ratio(panel[column], panel["close_hfq"])
    panel["boll_position_hfq"] = _ratio(
        panel["close_hfq"] - panel["boll_lower_hfq"],
        panel["boll_upper_hfq"] - panel["boll_lower_hfq"],
    )
    panel["boll_width_hfq"] = _ratio(
        panel["boll_upper_hfq"] - panel["boll_lower_hfq"], panel["boll_mid_hfq"]
    )
    panel["atr_ratio_hfq"] = _ratio(panel["atr_hfq"], panel["close_hfq"])
    grouped_obv = panel["obv_hfq"].groupby(panel["ts_code"], sort=False)
    for window in (5, 20):
        panel[f"obv_change_{window}d"] = _ratio(panel["obv_hfq"], grouped_obv.shift(window)) - 1.0


def _add_market_features(panel: pd.DataFrame) -> None:
    panel["_board"] = np.select(
        [panel["board_chinext"].eq(1), panel["board_star"].eq(1)],
        ["chinext", "star"],
        default="main",
    )
    panel["_is_positive"] = (
        panel["daily_return_ratio"].gt(0).where(panel["daily_return_ratio"].notna())
    )
    panel["_is_close_limit"] = panel["is_close_limit"].eq(1)
    panel["_is_close_down_limit"] = panel["is_close_down_limit"].eq(1)
    panel["_is_above_ma_20"] = (
        panel["ma_distance_20d"].gt(0).where(panel["ma_distance_20d"].notna())
    )
    panel["_is_above_ma_60"] = (
        panel["ma_distance_60d"].gt(0).where(panel["ma_distance_60d"].notna())
    )
    market_group = panel.groupby("trade_date", sort=False)
    panel["market_return_mean"] = market_group["daily_return_ratio"].transform("mean")
    panel["market_return_median"] = market_group["daily_return_ratio"].transform("median")
    panel["market_return_std"] = market_group["daily_return_ratio"].transform("std", ddof=0)
    panel["market_positive_ratio"] = market_group["_is_positive"].transform("mean")
    panel["market_close_limit_count"] = market_group["_is_close_limit"].transform("sum")
    panel["market_close_limit_ratio"] = market_group["_is_close_limit"].transform("mean")
    panel["market_close_down_limit_count"] = market_group["_is_close_down_limit"].transform("sum")
    panel["market_amplitude_mean"] = market_group["intraday_range_ratio"].transform("mean")
    panel["market_above_ma_20_ratio"] = market_group["_is_above_ma_20"].transform("mean")
    panel["market_above_ma_60_ratio"] = market_group["_is_above_ma_60"].transform("mean")
    panel["market_stock_count"] = market_group["ts_code"].transform("size")
    board_group = panel.groupby(["trade_date", "_board"], sort=False)
    panel["board_return_mean"] = board_group["daily_return_ratio"].transform("mean")
    panel["board_return_median"] = board_group["daily_return_ratio"].transform("median")
    panel["board_return_std"] = board_group["daily_return_ratio"].transform("std", ddof=0)
    panel["board_positive_ratio"] = board_group["_is_positive"].transform("mean")
    panel["board_close_limit_count"] = board_group["_is_close_limit"].transform("sum")
    panel["board_close_limit_ratio"] = board_group["_is_close_limit"].transform("mean")
    panel["board_close_down_limit_count"] = board_group["_is_close_down_limit"].transform("sum")
    panel["board_amplitude_mean"] = board_group["intraday_range_ratio"].transform("mean")
    panel["board_above_ma_20_ratio"] = board_group["_is_above_ma_20"].transform("mean")
    panel["board_above_ma_60_ratio"] = board_group["_is_above_ma_60"].transform("mean")
    panel["board_stock_count"] = board_group["ts_code"].transform("size")


def _add_cross_section_ranks(panel: pd.DataFrame) -> None:
    for source in _MARKET_RANK_SOURCES:
        panel[f"market_percentile_{source}"] = _group_percentile_rank(
            panel[source], panel["trade_date"]
        )
    board_groups = panel["trade_date"].astype("string") + ":" + panel["_board"]
    for source in _BOARD_RANK_SOURCES:
        panel[f"board_percentile_{source}"] = _group_percentile_rank(panel[source], board_groups)


def _select_candidates(panel: pd.DataFrame, candidate_keys: pd.DataFrame) -> pd.DataFrame:
    keys = _normalize_dates(candidate_keys.loc[:, list(_KEYS)]).drop_duplicates()
    return keys.merge(panel, on=list(_KEYS), how="left", validate="one_to_one")


def _add_calendar_features(candidates: pd.DataFrame) -> None:
    weekday = candidates["trade_date"].dt.weekday
    for value in range(5):
        candidates[f"weekday_{value}"] = weekday.eq(value).astype("int8")
    month_angle = 2.0 * np.pi * (candidates["trade_date"].dt.month - 1.0) / 12.0
    candidates["month_sin"] = np.sin(month_angle)
    candidates["month_cos"] = np.cos(month_angle)


def _group_percentile_rank(values: pd.Series, groups: pd.Series) -> pd.Series:
    grouped = values.groupby(groups, sort=False)
    ranks = grouped.rank(method="average")
    counts = grouped.transform("count")
    percentiles = (ranks - 1.0).div((counts - 1.0).where(counts.ne(1)))
    percentiles = percentiles.where(counts.ne(1), 0.5)
    return percentiles.where(values.notna())


def _normalize_dates(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def _ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator.div(denominator.where(denominator.ne(0)))


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
