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
)
_CANDIDATE_RANK_SOURCES = (
    "open_gap_ratio",
    "low_return_ratio",
    "log_amount",
    "turnover_rate",
    "log_circ_mv",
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
    "market_positive_ratio",
    "market_close_limit_count",
    "market_candidate_count",
    "board_return_mean",
    "board_return_median",
    "board_positive_ratio",
    "board_close_limit_count",
    "board_candidate_count",
    *(f"market_percentile_{source}" for source in _MARKET_RANK_SOURCES),
)
CANDIDATE_RANK_FEATURE_COLUMNS: Final[tuple[str, ...]] = tuple(
    f"candidate_percentile_{source}" for source in _CANDIDATE_RANK_SOURCES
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
    *CANDIDATE_RANK_FEATURE_COLUMNS,
    *CALENDAR_FEATURE_COLUMNS,
)

_BASE_REQUIRED = (
    *_KEYS,
    "board_main",
    "board_chinext",
    "board_star",
    "daily_return_ratio",
    "open_gap_ratio",
    "low_return_ratio",
    "log_amount",
    "turnover_rate",
    "log_circ_mv",
    "adjusted_return_5d",
    "adjusted_return_20d",
    "volatility_20d",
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
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    daily_basic: pd.DataFrame,
    factor_pro: pd.DataFrame,
    candidate_keys: pd.DataFrame,
) -> pd.DataFrame:
    """Build context features for selected candidate keys.

    Args:
        base_features: Full-market base features including required history.
        daily: Raw daily rows matching the base feature panel.
        stock_limit: Raw limit prices matching the panel.
        daily_basic: Raw daily-basic rows used for availability flags.
        factor_pro: Raw professional factor rows including required history.
        candidate_keys: Selected ``ts_code`` and ``trade_date`` pairs.

    Returns:
        Candidate-keyed context features in stable registry order.

    Raises:
        ValueError: If an input is missing required columns.
    """
    _require_columns(base_features, _BASE_REQUIRED, "base_features")
    _require_columns(daily, (*_KEYS, "close"), "daily")
    _require_columns(stock_limit, (*_KEYS, "up_limit"), "stock_limit")
    _require_columns(daily_basic, _KEYS, "daily_basic")
    _require_columns(factor_pro, _FACTOR_REQUIRED, "factor_pro")
    _require_columns(candidate_keys, _KEYS, "candidate_keys")
    panel = _assemble_context_panel(base_features, daily, stock_limit, daily_basic, factor_pro)
    _add_technical_features(panel)
    panel = panel.copy()
    _add_market_features(panel, candidate_keys)
    candidates = _select_candidates(panel, candidate_keys).copy()
    _add_candidate_ranks(candidates)
    _add_calendar_features(candidates)
    result = candidates.loc[:, [*_KEYS, *CONTEXT_FEATURE_COLUMNS]]
    result = result.replace([np.inf, -np.inf], np.nan)
    return result.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)


def _assemble_context_panel(
    base_features: pd.DataFrame,
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    daily_basic: pd.DataFrame,
    factor_pro: pd.DataFrame,
) -> pd.DataFrame:
    keys = list(_KEYS)
    panel = _normalize_dates(base_features)
    raw_prices = _normalize_dates(daily.loc[:, [*_KEYS, "close"]]).merge(
        _normalize_dates(stock_limit.loc[:, [*_KEYS, "up_limit"]]),
        on=keys,
        how="left",
        validate="one_to_one",
    )
    panel = panel.merge(raw_prices, on=keys, how="left", validate="one_to_one")
    technical = _normalize_dates(factor_pro.loc[:, list(_FACTOR_REQUIRED)])
    panel = panel.merge(technical, on=keys, how="left", validate="one_to_one")
    basic_keys = _normalize_dates(daily_basic.loc[:, keys]).drop_duplicates()
    basic_keys["has_daily_basic"] = 1
    factor_keys = technical.loc[:, keys].drop_duplicates()
    factor_keys["has_factor_pro"] = 1
    panel = panel.merge(basic_keys, on=keys, how="left", validate="one_to_one")
    panel = panel.merge(factor_keys, on=keys, how="left", validate="one_to_one")
    panel[["has_daily_basic", "has_factor_pro"]] = panel[
        ["has_daily_basic", "has_factor_pro"]
    ].fillna(0)
    numeric = [column for column in panel.columns if column not in _KEYS]
    panel[numeric] = panel[numeric].apply(pd.to_numeric, errors="coerce")
    return panel.sort_values(["ts_code", "trade_date"]).reset_index(drop=True).copy()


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


def _add_market_features(panel: pd.DataFrame, candidate_keys: pd.DataFrame) -> None:
    panel["_board"] = np.select(
        [panel["board_chinext"].eq(1), panel["board_star"].eq(1)],
        ["chinext", "star"],
        default="main",
    )
    panel["_is_positive"] = (
        panel["daily_return_ratio"].gt(0).where(panel["daily_return_ratio"].notna())
    )
    panel["_is_close_limit"] = panel["close"].eq(panel["up_limit"]) & panel["up_limit"].notna()
    marked_keys = _normalize_dates(candidate_keys.loc[:, list(_KEYS)]).drop_duplicates()
    marked_keys["_is_candidate"] = 1
    panel_with_candidates = panel.merge(
        marked_keys, on=list(_KEYS), how="left", validate="one_to_one"
    )
    panel["_is_candidate"] = panel_with_candidates["_is_candidate"].fillna(0).to_numpy()
    market_group = panel.groupby("trade_date", sort=False)
    panel["market_return_mean"] = market_group["daily_return_ratio"].transform("mean")
    panel["market_return_median"] = market_group["daily_return_ratio"].transform("median")
    panel["market_positive_ratio"] = market_group["_is_positive"].transform("mean")
    panel["market_close_limit_count"] = market_group["_is_close_limit"].transform("sum")
    panel["market_candidate_count"] = market_group["_is_candidate"].transform("sum")
    board_group = panel.groupby(["trade_date", "_board"], sort=False)
    panel["board_return_mean"] = board_group["daily_return_ratio"].transform("mean")
    panel["board_return_median"] = board_group["daily_return_ratio"].transform("median")
    panel["board_positive_ratio"] = board_group["_is_positive"].transform("mean")
    panel["board_close_limit_count"] = board_group["_is_close_limit"].transform("sum")
    panel["board_candidate_count"] = board_group["_is_candidate"].transform("sum")
    for source in _MARKET_RANK_SOURCES:
        panel[f"market_percentile_{source}"] = _group_percentile_rank(
            panel[source], panel["trade_date"]
        )


def _select_candidates(panel: pd.DataFrame, candidate_keys: pd.DataFrame) -> pd.DataFrame:
    keys = _normalize_dates(candidate_keys.loc[:, list(_KEYS)]).drop_duplicates()
    return keys.merge(panel, on=list(_KEYS), how="left", validate="one_to_one")


def _add_candidate_ranks(candidates: pd.DataFrame) -> None:
    for source in _CANDIDATE_RANK_SOURCES:
        candidates[f"candidate_percentile_{source}"] = _group_percentile_rank(
            candidates[source], candidates["trade_date"]
        )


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
