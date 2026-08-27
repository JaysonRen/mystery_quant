"""Point-in-time price, fundamental, rolling, and limit-history features."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Literal, cast

import numpy as np
import pandas as pd

RETURN_WINDOWS: Final[tuple[int, ...]] = (1, 2, 3, 5, 10, 20, 60, 120, 250)
MA_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60, 120, 250)
VOLATILITY_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
POSITION_WINDOWS: Final[tuple[int, ...]] = (20, 60, 120, 250)
POSITIVE_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20)
AMPLITUDE_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20)
GAP_WINDOWS: Final[tuple[int, ...]] = (5, 20)
LIQUIDITY_WINDOWS: Final[tuple[int, ...]] = (5, 10, 20, 60)
TURNOVER_WINDOWS: Final[tuple[int, ...]] = (5, 20, 60)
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
_LIMIT_COLUMNS = ("ts_code", "trade_date", "up_limit")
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
    _add_rolling_features(panel)
    panel = panel.copy()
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


def _add_rolling_features(panel: pd.DataFrame) -> None:
    codes = panel["ts_code"]
    adjusted_close = panel["close"] * panel["adj_factor"]
    panel["_adjusted_close"] = adjusted_close
    grouped_close = adjusted_close.groupby(codes, sort=False)
    for window in RETURN_WINDOWS:
        panel[f"adjusted_return_{window}d"] = (
            _ratio(adjusted_close, grouped_close.shift(window)) - 1.0
        )
    for window in MA_WINDOWS:
        mean = _rolling(adjusted_close, codes, window, "mean")
        panel[f"ma_distance_{window}d"] = _ratio(adjusted_close, mean) - 1.0
    daily_return = panel["adjusted_return_1d"]
    for window in VOLATILITY_WINDOWS:
        panel[f"volatility_{window}d"] = _rolling(daily_return, codes, window, "std")
    for window in POSITION_WINDOWS:
        low = _rolling(adjusted_close, codes, window, "min")
        high = _rolling(adjusted_close, codes, window, "max")
        panel[f"price_position_{window}d"] = _ratio(adjusted_close - low, high - low)
        panel[f"drawdown_{window}d"] = _ratio(adjusted_close, high) - 1.0
    positive = daily_return.gt(0).astype("float64").where(daily_return.notna())
    amplitude = _ratio(panel["high"] - panel["low"], panel["pre_close"])
    for window in POSITIVE_WINDOWS:
        panel[f"positive_ratio_{window}d"] = _rolling(positive, codes, window, "mean")
    for window in AMPLITUDE_WINDOWS:
        panel[f"amplitude_mean_{window}d"] = _rolling(amplitude, codes, window, "mean")
    for window in GAP_WINDOWS:
        panel[f"open_gap_mean_{window}d"] = _rolling(panel["open_gap_ratio"], codes, window, "mean")
        panel[f"open_gap_std_{window}d"] = _rolling(panel["open_gap_ratio"], codes, window, "std")
    for window in LIQUIDITY_WINDOWS:
        panel[f"volume_to_mean_{window}d"] = (
            _ratio(panel["vol"], _rolling(panel["vol"], codes, window, "mean")) - 1.0
        )
        panel[f"amount_to_mean_{window}d"] = (
            _ratio(panel["amount"], _rolling(panel["amount"], codes, window, "mean")) - 1.0
        )
    for window in TURNOVER_WINDOWS:
        panel[f"turnover_to_mean_{window}d"] = (
            _ratio(
                panel["turnover_rate"],
                _rolling(panel["turnover_rate"], codes, window, "mean"),
            )
            - 1.0
        )
    daily_illiquidity = _ratio(daily_return.abs(), panel["amount"])
    panel["amihud_20d"] = _rolling(daily_illiquidity, codes, 20, "mean")


def _add_limit_history_features(panel: pd.DataFrame) -> None:
    codes = panel["ts_code"]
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
        panel[f"prior_close_limit_count_{window}d"] = _rolling(prior_close, codes, window, "sum")
    for window in TOUCH_COUNT_WINDOWS:
        panel[f"prior_touch_limit_count_{window}d"] = _rolling(prior_touch, codes, window, "sum")
        panel[f"prior_failed_limit_count_{window}d"] = _rolling(prior_failed, codes, window, "sum")
    previous_limit = prior_close.fillna(0).astype("bool")
    blocks = (~previous_limit).groupby(codes, sort=False).cumsum()
    panel["prior_limit_streak"] = (
        previous_limit.astype("int64").groupby([codes, blocks], sort=False).cumsum()
    )
    positions = panel.groupby("ts_code", sort=False).cumcount().astype("float64")
    last_seen = positions.where(is_close_limit).groupby(codes, sort=False).ffill()
    last_prior = last_seen.groupby(codes, sort=False).shift(1)
    panel["trading_days_since_limit_up_capped_60"] = (
        (positions - last_prior).clip(upper=60).fillna(60)
    )
    panel["prior_one_price_count_20d"] = _rolling(prior_one_price, codes, 20, "sum")
    panel["history_observation_count_250"] = (positions + 1).clip(upper=250)


def _rolling(
    values: pd.Series,
    codes: pd.Series,
    window: int,
    operation: Literal["mean", "std", "min", "max", "sum"],
) -> pd.Series:
    rolling = values.groupby(codes, sort=False).rolling(window, min_periods=window)
    if operation == "mean":
        result = rolling.mean()
    elif operation == "std":
        result = rolling.std(ddof=0)
    elif operation == "min":
        result = rolling.min()
    elif operation == "max":
        result = rolling.max()
    else:
        result = rolling.sum()
    return result.reset_index(level=0, drop=True)


def _ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator.div(denominator.where(denominator.ne(0)))


def _log1p(values: pd.Series) -> pd.Series:
    return cast(pd.Series, np.log1p(values.where(values.ge(0))))


def _normalize_dates(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
