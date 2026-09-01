"""Point-in-time price, fundamental, rolling, and limit-history features."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray

RETURN_WINDOWS: Final[tuple[int, ...]] = (1, 2, 3, 5, 10, 20, 60, 120, 250)
MA_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60, 120, 250)
VOLATILITY_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
POSITION_WINDOWS: Final[tuple[int, ...]] = (20, 60, 120, 250)
POSITIVE_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20)
AMPLITUDE_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20)
GAP_WINDOWS: Final[tuple[int, ...]] = (5, 20)
LIQUIDITY_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
TURNOVER_WINDOWS: Final[tuple[int, ...]] = (5, 20, 60)
RETURN_STAT_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
RETURN_EXTREME_WINDOWS: Final[tuple[int, ...]] = (10, 20, 60)
SECONDARY_LIQUIDITY_WINDOWS: Final[tuple[int, ...]] = (5, 20, 60)
LIMIT_COUNT_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
TOUCH_COUNT_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20)

_DAY_FEATURES = (
    "board_main",
    "board_chinext",
    "board_star",
    "open_gap_ratio",
    "daily_return_ratio",
    "high_return_ratio",
    "low_return_ratio",
    "intraday_range_ratio",
    "body_return_ratio",
    "open_to_up_limit_ratio",
    "low_to_up_limit_ratio",
    "close_position_in_range",
    "upper_shadow_ratio",
    "lower_shadow_ratio",
    "absolute_body_ratio",
    "close_to_up_limit_ratio",
    "close_to_down_limit_ratio",
    "is_close_limit",
    "is_touch_limit",
    "is_failed_limit",
    "is_close_down_limit",
    "up_limit_rate",
    "vwap_to_close_ratio",
    "log_volume",
    "log_amount",
)
_BASIC_FEATURES = (
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "log_total_share",
    "log_float_share",
    "log_free_share",
    "log_total_mv",
    "log_circ_mv",
    "free_share_ratio",
    "float_share_ratio",
    "circ_mv_ratio",
)
_ROLLING_FEATURES = (
    *(f"adjusted_return_{window}d" for window in RETURN_WINDOWS),
    *(f"ma_distance_{window}d" for window in MA_WINDOWS),
    *(f"volatility_{window}d" for window in VOLATILITY_WINDOWS),
    *(f"price_position_{window}d" for window in POSITION_WINDOWS),
    *(f"drawdown_{window}d" for window in POSITION_WINDOWS),
    *(f"positive_ratio_{window}d" for window in POSITIVE_WINDOWS),
    *(f"amplitude_mean_{window}d" for window in AMPLITUDE_WINDOWS),
    *(f"open_gap_mean_{window}d" for window in GAP_WINDOWS),
    *(f"open_gap_std_{window}d" for window in GAP_WINDOWS),
    *(f"volume_to_mean_{window}d" for window in LIQUIDITY_WINDOWS),
    *(f"amount_to_mean_{window}d" for window in LIQUIDITY_WINDOWS),
    *(f"turnover_to_mean_{window}d" for window in TURNOVER_WINDOWS),
    *(f"return_mean_{window}d" for window in RETURN_STAT_WINDOWS),
    *(f"downside_volatility_{window}d" for window in RETURN_STAT_WINDOWS),
    *(f"return_max_{window}d" for window in RETURN_EXTREME_WINDOWS),
    *(f"return_min_{window}d" for window in RETURN_EXTREME_WINDOWS),
    *(f"volume_cv_{window}d" for window in SECONDARY_LIQUIDITY_WINDOWS),
    *(f"turnover_zscore_{window}d" for window in SECONDARY_LIQUIDITY_WINDOWS),
    *(f"price_volume_corr_{window}d" for window in SECONDARY_LIQUIDITY_WINDOWS),
    "consecutive_up_days_capped_20",
    "consecutive_down_days_capped_20",
    "amihud_20d",
)
_LIMIT_FEATURES = (
    *(f"prior_close_limit_count_{window}d" for window in LIMIT_COUNT_WINDOWS),
    *(f"prior_touch_limit_count_{window}d" for window in TOUCH_COUNT_WINDOWS),
    *(f"prior_failed_limit_count_{window}d" for window in TOUCH_COUNT_WINDOWS),
    "prior_limit_streak",
    "trading_days_since_limit_up_capped_60",
    "prior_one_price_count_20d",
    "history_observation_count_250",
)
BASE_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *_DAY_FEATURES,
    *_BASIC_FEATURES,
    *_ROLLING_FEATURES,
    *_LIMIT_FEATURES,
)
DAY_FEATURE_COLUMNS: Final[tuple[str, ...]] = _DAY_FEATURES
BASIC_FEATURE_COLUMNS: Final[tuple[str, ...]] = _BASIC_FEATURES
ROLLING_FEATURE_COLUMNS: Final[tuple[str, ...]] = _ROLLING_FEATURES
LIMIT_HISTORY_FEATURE_COLUMNS: Final[tuple[str, ...]] = _LIMIT_FEATURES

_DAILY_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "vol",
    "amount",
)
_LIMIT_COLUMNS = ("ts_code", "trade_date", "up_limit", "down_limit")
_ADJ_COLUMNS = ("ts_code", "trade_date", "adj_factor")
_BASIC_SOURCE_COLUMNS = (
    "ts_code",
    "trade_date",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)


@dataclass(frozen=True)
class _GroupIndex:
    codes: pd.Series
    code_values: NDArray[np.int64]
    group_ids: NDArray[np.int64]
    start_positions: NDArray[np.int64]
    positions: NDArray[np.int64]


def build_base_features(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    adj_factor: pd.DataFrame,
    daily_basic: pd.DataFrame,
) -> pd.DataFrame:
    """Build point-in-time base features for every supplied daily row.

    Args:
        daily: Raw daily bars, including any history tail required by windows.
        stock_limit: Raw price limits overlapping the daily rows.
        adj_factor: Raw adjustment factors overlapping the daily rows.
        daily_basic: Raw daily-basic values overlapping the daily rows.

    Returns:
        A frame keyed by ``ts_code`` and ``trade_date`` with the stable base
        feature registry. Rows are sorted by trade date and stock code.

    Raises:
        ValueError: If a required raw column is absent.
    """
    _require_columns(daily, _DAILY_COLUMNS, "daily")
    _require_columns(stock_limit, _LIMIT_COLUMNS, "stock_limit")
    _require_columns(adj_factor, _ADJ_COLUMNS, "adj_factor")
    _require_columns(daily_basic, _BASIC_SOURCE_COLUMNS, "daily_basic")
    panel = _assemble_panel(daily, stock_limit, adj_factor, daily_basic)
    if panel.empty:
        return pd.DataFrame(columns=["ts_code", "trade_date", *BASE_FEATURE_COLUMNS])
    _add_day_features(panel)
    _add_basic_features(panel)
    panel = _add_rolling_features(panel)
    _add_limit_history_features(panel)
    result = panel.loc[:, ["ts_code", "trade_date", *BASE_FEATURE_COLUMNS]]
    result = result.replace([np.inf, -np.inf], np.nan)
    return result.sort_values(["trade_date", "ts_code"]).reset_index(drop=True)


def _assemble_panel(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    adj_factor: pd.DataFrame,
    daily_basic: pd.DataFrame,
) -> pd.DataFrame:
    keys = ["ts_code", "trade_date"]
    panel = _normalize_dates(daily.loc[:, list(_DAILY_COLUMNS)])
    panel = panel.merge(
        _normalize_dates(stock_limit.loc[:, list(_LIMIT_COLUMNS)]),
        on=keys,
        how="left",
        validate="one_to_one",
    )
    panel = panel.merge(
        _normalize_dates(adj_factor.loc[:, list(_ADJ_COLUMNS)]),
        on=keys,
        how="left",
        validate="one_to_one",
    )
    panel = panel.merge(
        _normalize_dates(daily_basic.loc[:, list(_BASIC_SOURCE_COLUMNS)]),
        on=keys,
        how="left",
        validate="one_to_one",
    )
    numeric_columns = [column for column in panel.columns if column not in keys]
    panel[numeric_columns] = panel[numeric_columns].apply(pd.to_numeric, errors="coerce")
    return panel.sort_values(["ts_code", "trade_date"]).reset_index(drop=True)


def _add_day_features(panel: pd.DataFrame) -> None:
    code = panel["ts_code"].astype("string")
    panel["board_chinext"] = code.str.startswith("30").astype("int8")
    panel["board_star"] = code.str.startswith("68").astype("int8")
    panel["board_main"] = (~code.str.startswith(("30", "68"))).astype("int8")
    panel["open_gap_ratio"] = _ratio(panel["open"], panel["pre_close"]) - 1.0
    panel["daily_return_ratio"] = _ratio(panel["close"], panel["pre_close"]) - 1.0
    panel["high_return_ratio"] = _ratio(panel["high"], panel["pre_close"]) - 1.0
    panel["low_return_ratio"] = _ratio(panel["low"], panel["pre_close"]) - 1.0
    panel["intraday_range_ratio"] = _ratio(panel["high"] - panel["low"], panel["pre_close"])
    panel["body_return_ratio"] = _ratio(panel["close"], panel["open"]) - 1.0
    panel["open_to_up_limit_ratio"] = _ratio(panel["up_limit"], panel["open"]) - 1.0
    panel["low_to_up_limit_ratio"] = _ratio(panel["low"], panel["up_limit"]) - 1.0
    day_range = panel["high"] - panel["low"]
    panel["close_position_in_range"] = _ratio(panel["close"] - panel["low"], day_range)
    panel["upper_shadow_ratio"] = _ratio(
        panel["high"] - panel[["open", "close"]].max(axis=1), panel["pre_close"]
    )
    panel["lower_shadow_ratio"] = _ratio(
        panel[["open", "close"]].min(axis=1) - panel["low"], panel["pre_close"]
    )
    panel["absolute_body_ratio"] = _ratio(
        (panel["close"] - panel["open"]).abs(), panel["pre_close"]
    )
    panel["close_to_up_limit_ratio"] = _ratio(
        panel["up_limit"] - panel["close"], panel["pre_close"]
    )
    panel["close_to_down_limit_ratio"] = _ratio(
        panel["close"] - panel["down_limit"], panel["pre_close"]
    )
    has_up_limit = panel[["close", "high", "up_limit"]].notna().all(axis=1)
    is_close_limit = panel["close"].eq(panel["up_limit"])
    is_touch_limit = panel["high"].eq(panel["up_limit"])
    panel["is_close_limit"] = _nullable_indicator(is_close_limit, has_up_limit)
    panel["is_touch_limit"] = _nullable_indicator(is_touch_limit, has_up_limit)
    panel["is_failed_limit"] = _nullable_indicator(is_touch_limit & ~is_close_limit, has_up_limit)
    has_down_limit = panel[["close", "down_limit"]].notna().all(axis=1)
    panel["is_close_down_limit"] = _nullable_indicator(
        panel["close"].eq(panel["down_limit"]), has_down_limit
    )
    panel["up_limit_rate"] = _ratio(panel["up_limit"], panel["pre_close"]) - 1.0
    vwap = _ratio(panel["amount"] * 10.0, panel["vol"])
    panel["vwap_to_close_ratio"] = _ratio(vwap, panel["close"]) - 1.0
    panel["log_volume"] = _log1p(panel["vol"])
    panel["log_amount"] = _log1p(panel["amount"])


def _add_basic_features(panel: pd.DataFrame) -> None:
    for column in ("turnover_rate", "turnover_rate_f", "dv_ratio", "dv_ttm"):
        panel[column] = panel[column] / 100.0
    for column in ("volume_ratio", "pe", "pe_ttm", "pb", "ps", "ps_ttm"):
        panel[column] = panel[column]
    for source in ("total_share", "float_share", "free_share", "total_mv", "circ_mv"):
        panel[f"log_{source}"] = _log1p(panel[source])
    panel["free_share_ratio"] = _ratio(panel["free_share"], panel["total_share"])
    panel["float_share_ratio"] = _ratio(panel["float_share"], panel["total_share"])
    panel["circ_mv_ratio"] = _ratio(panel["circ_mv"], panel["total_mv"])


def _add_rolling_features(panel: pd.DataFrame) -> pd.DataFrame:
    groups = _group_index(panel["ts_code"])
    adjusted_close = panel["close"] * panel["adj_factor"]
    panel["_adjusted_close"] = adjusted_close
    grouped_close = adjusted_close.groupby(groups.codes, sort=False)
    for window in RETURN_WINDOWS:
        panel[f"adjusted_return_{window}d"] = (
            _ratio(adjusted_close, grouped_close.shift(window)) - 1.0
        )
    for window in MA_WINDOWS:
        mean = _rolling(adjusted_close, groups, window, "mean")
        panel[f"ma_distance_{window}d"] = _ratio(adjusted_close, mean) - 1.0
    daily_return = panel["adjusted_return_1d"]
    for window in VOLATILITY_WINDOWS:
        panel[f"volatility_{window}d"] = _rolling(daily_return, groups, window, "std")
    for window in POSITION_WINDOWS:
        low = _rolling(adjusted_close, groups, window, "min")
        high = _rolling(adjusted_close, groups, window, "max")
        panel[f"price_position_{window}d"] = _ratio(adjusted_close - low, high - low)
        panel[f"drawdown_{window}d"] = _ratio(adjusted_close, high) - 1.0
    positive = daily_return.gt(0).astype("float64").where(daily_return.notna())
    amplitude = _ratio(panel["high"] - panel["low"], panel["pre_close"])
    for window in POSITIVE_WINDOWS:
        panel[f"positive_ratio_{window}d"] = _rolling(positive, groups, window, "mean")
    for window in AMPLITUDE_WINDOWS:
        panel[f"amplitude_mean_{window}d"] = _rolling(amplitude, groups, window, "mean")
    for window in GAP_WINDOWS:
        panel[f"open_gap_mean_{window}d"] = _rolling(
            panel["open_gap_ratio"], groups, window, "mean"
        )
        panel[f"open_gap_std_{window}d"] = _rolling(panel["open_gap_ratio"], groups, window, "std")
    panel = panel.copy()
    groups = _group_index(panel["ts_code"])
    daily_return = panel["adjusted_return_1d"]
    for window in LIQUIDITY_WINDOWS:
        panel[f"volume_to_mean_{window}d"] = (
            _ratio(panel["vol"], _rolling(panel["vol"], groups, window, "mean")) - 1.0
        )
        panel[f"amount_to_mean_{window}d"] = (
            _ratio(panel["amount"], _rolling(panel["amount"], groups, window, "mean")) - 1.0
        )
    for window in TURNOVER_WINDOWS:
        panel[f"turnover_to_mean_{window}d"] = (
            _ratio(
                panel["turnover_rate"],
                _rolling(panel["turnover_rate"], groups, window, "mean"),
            )
            - 1.0
        )
    panel = panel.copy()
    groups = _group_index(panel["ts_code"])
    daily_return = panel["adjusted_return_1d"]
    downside_return = daily_return.clip(upper=0)
    for window in RETURN_STAT_WINDOWS:
        panel[f"return_mean_{window}d"] = _rolling(daily_return, groups, window, "mean")
        panel[f"downside_volatility_{window}d"] = _rolling(downside_return, groups, window, "std")
    for window in RETURN_EXTREME_WINDOWS:
        panel[f"return_max_{window}d"] = _rolling(daily_return, groups, window, "max")
        panel[f"return_min_{window}d"] = _rolling(daily_return, groups, window, "min")
    for window in SECONDARY_LIQUIDITY_WINDOWS:
        volume_mean = _rolling(panel["vol"], groups, window, "mean")
        volume_std = _rolling(panel["vol"], groups, window, "std")
        turnover_mean = _rolling(panel["turnover_rate"], groups, window, "mean")
        turnover_std = _rolling(panel["turnover_rate"], groups, window, "std")
        panel[f"volume_cv_{window}d"] = _ratio(volume_std, volume_mean)
        panel[f"turnover_zscore_{window}d"] = _ratio(
            panel["turnover_rate"] - turnover_mean, turnover_std
        )
        panel[f"price_volume_corr_{window}d"] = _rolling_correlation(
            daily_return, panel["log_volume"], groups, window
        )
    panel["consecutive_up_days_capped_20"] = _consecutive_days(
        daily_return.gt(0), daily_return.notna(), groups
    )
    panel["consecutive_down_days_capped_20"] = _consecutive_days(
        daily_return.lt(0), daily_return.notna(), groups
    )
    daily_illiquidity = _ratio(daily_return.abs(), panel["amount"])
    panel["amihud_20d"] = _rolling(daily_illiquidity, groups, 20, "mean")
    return panel


def _add_limit_history_features(panel: pd.DataFrame) -> None:
    groups = _group_index(panel["ts_code"])
    codes = groups.codes
    is_close_limit = panel["close"].eq(panel["up_limit"]) & panel["up_limit"].notna()
    is_touch_limit = panel["high"].eq(panel["up_limit"]) & panel["up_limit"].notna()
    is_failed_limit = is_touch_limit & ~is_close_limit
    is_one_price = (
        panel[["open", "high", "low", "close"]].eq(panel["up_limit"], axis="index").all(axis=1)
        & panel["up_limit"].notna()
    )
    prior_close = is_close_limit.groupby(codes, sort=False).shift(1).astype("float64")
    prior_touch = is_touch_limit.groupby(codes, sort=False).shift(1).astype("float64")
    prior_failed = is_failed_limit.groupby(codes, sort=False).shift(1).astype("float64")
    prior_one_price = is_one_price.groupby(codes, sort=False).shift(1).astype("float64")
    for window in LIMIT_COUNT_WINDOWS:
        panel[f"prior_close_limit_count_{window}d"] = _rolling(prior_close, groups, window, "sum")
    for window in TOUCH_COUNT_WINDOWS:
        panel[f"prior_touch_limit_count_{window}d"] = _rolling(prior_touch, groups, window, "sum")
        panel[f"prior_failed_limit_count_{window}d"] = _rolling(prior_failed, groups, window, "sum")
    previous_limit = prior_close.fillna(0).astype("bool")
    blocks = (~previous_limit).groupby(codes, sort=False).cumsum()
    panel["prior_limit_streak"] = (
        previous_limit.astype("int64").groupby([codes, blocks], sort=False).cumsum()
    )
    positions = codes.groupby(codes, sort=False).cumcount().astype("float64")
    last_seen = positions.where(is_close_limit).groupby(codes, sort=False).ffill()
    last_prior = last_seen.groupby(codes, sort=False).shift(1)
    panel["trading_days_since_limit_up_capped_60"] = (
        (positions - last_prior).clip(upper=60).fillna(60)
    )
    panel["prior_one_price_count_20d"] = _rolling(prior_one_price, groups, 20, "sum")
    panel["history_observation_count_250"] = (positions + 1).clip(upper=250)


def _rolling(
    values: pd.Series,
    groups: _GroupIndex,
    window: int,
    operation: Literal["mean", "std", "min", "max", "sum"],
) -> pd.Series:
    if operation in ("mean", "std", "sum"):
        return _rolling_moment(values, groups, window, operation)
    rolling = values.groupby(groups.codes, sort=False).rolling(window, min_periods=window)
    result = rolling.min() if operation == "min" else rolling.max()
    return result.reset_index(level=0, drop=True)


def _rolling_moment(
    values: pd.Series,
    groups: _GroupIndex,
    window: int,
    operation: Literal["mean", "std", "sum"],
) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    value_array = numeric.to_numpy(dtype="float64", na_value=np.nan)
    known = np.isfinite(value_array)
    rolling_sum = _rolling_group_sum(np.where(known, value_array, 0.0), groups, window)
    rolling_count = _rolling_group_sum(known.astype("float64"), groups, window)
    is_complete = rolling_count == window
    if operation == "sum":
        return pd.Series(np.where(is_complete, rolling_sum, np.nan), index=values.index)
    mean = np.where(is_complete, rolling_sum / window, np.nan)
    if operation == "mean":
        return pd.Series(mean, index=values.index)
    rolling_squared = _rolling_group_sum(
        np.where(known, value_array * value_array, 0.0), groups, window
    )
    variance = np.maximum(rolling_squared / window - mean * mean, 0.0)
    return pd.Series(np.where(is_complete, np.sqrt(variance), np.nan), index=values.index)


def _rolling_group_sum(
    values: NDArray[np.float64],
    groups: _GroupIndex,
    window: int,
) -> NDArray[np.float64]:
    if len(values) == 0:
        return values.copy()
    prefix = np.cumsum(values)
    offsets = np.r_[0.0, prefix[groups.start_positions[1:] - 1]]
    grouped_prefix = prefix - offsets[groups.group_ids]
    prior = np.zeros(len(values), dtype="float64")
    has_prior = groups.positions >= window
    prior[has_prior] = grouped_prefix[np.flatnonzero(has_prior) - window]
    return cast(NDArray[np.float64], grouped_prefix - prior)


def _group_index(codes: pd.Series) -> _GroupIndex:
    values, _ = pd.factorize(codes, sort=False)
    code_values = values.astype("int64", copy=False)
    starts = np.r_[True, code_values[1:] != code_values[:-1]]
    start_positions = np.flatnonzero(starts).astype("int64", copy=False)
    group_ids = (np.cumsum(starts) - 1).astype("int64", copy=False)
    positions = np.arange(len(values), dtype="int64") - start_positions[group_ids]
    return _GroupIndex(
        codes=pd.Series(values, index=codes.index, dtype="int32"),
        code_values=code_values,
        group_ids=group_ids,
        start_positions=start_positions,
        positions=positions,
    )


def _rolling_correlation(
    left: pd.Series,
    right: pd.Series,
    groups: _GroupIndex,
    window: int,
) -> pd.Series:
    paired_left = left.where(right.notna())
    paired_right = right.where(left.notna())
    left_mean = _rolling(paired_left, groups, window, "mean")
    right_mean = _rolling(paired_right, groups, window, "mean")
    covariance = _rolling(paired_left * paired_right, groups, window, "mean")
    covariance -= left_mean * right_mean
    left_std = _rolling(paired_left, groups, window, "std")
    right_std = _rolling(paired_right, groups, window, "std")
    return _ratio(covariance, left_std * right_std)


def _consecutive_days(
    condition: pd.Series,
    is_known: pd.Series,
    groups: _GroupIndex,
) -> pd.Series:
    blocks = (~condition).groupby(groups.codes, sort=False).cumsum()
    counts = condition.astype("int64").groupby([groups.codes, blocks], sort=False).cumsum()
    return counts.clip(upper=20).where(is_known)


def _ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator.div(denominator.where(denominator.ne(0)))


def _log1p(values: pd.Series) -> pd.Series:
    return cast(pd.Series, np.log1p(values.where(values.ge(0))))


def _nullable_indicator(condition: pd.Series, is_known: pd.Series) -> pd.Series:
    return condition.astype("Int8").where(is_known)


def _normalize_dates(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
