"""Vectorized signal-day features for the platform dataset."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mystery_quant.selection.dataset_contract import (
    DATASET_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    SIGNAL_KEY_COLUMNS,
    DatasetSourceFrames,
    prices_to_cents,
)

_DAILY_COLUMNS = (
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "vol",
    "amount",
)
_DAILY_BASIC_COLUMNS = (
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "total_mv",
    "circ_mv",
)
_FACTOR_COLUMNS = (
    "close_hfq",
    "ma_hfq_5",
    "ma_hfq_10",
    "ma_hfq_20",
    "rsi_hfq_6",
    "rsi_hfq_12",
    "macd_dif_hfq",
    "macd_dea_hfq",
    "macd_hfq",
)


def build_signal_features(
    source_frames: DatasetSourceFrames,
    eligible_signals: pd.DataFrame,
) -> pd.DataFrame:
    """Build the fixed 64-feature frame for eligible signal rows.

    Args:
        source_frames: Raw frames covering the signal dates and historical windows.
        eligible_signals: Signal keys returned by the stock-pool selector.

    Returns:
        A stable ``(signal_date, ts_code)`` frame followed by ``FEATURE_COLUMNS``.

    """
    eligible = _prepare_signal_keys(eligible_signals)
    daily = _prepare_daily(source_frames.daily)
    if eligible.empty or daily.empty:
        return _empty_features()

    work = _merge_source_frame(daily, _prepare_daily_basic(source_frames.daily_basic))
    work = _merge_source_frame(work, _prepare_adjustment(source_frames.adj_factor))
    work = _merge_source_frame(work, _prepare_limit(source_frames.stock_limit))
    # stock_limit 的昨收价是 daily 的重复字段，缺失时沿用同日 raw daily 值。
    work["limit_pre_close"] = work["limit_pre_close"].combine_first(work["pre_close"])
    work = _merge_source_frame(work, _prepare_factor(source_frames.factor_pro))
    work = work.merge(
        eligible.assign(_is_eligible=True),
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )
    work = work.sort_values(["ts_code", "signal_date"], kind="mergesort").reset_index(drop=True)
    _add_point_in_time_features(work)
    _add_rolling_features(work)
    result = work.loc[work["_is_eligible"].fillna(False)].copy()
    if result.empty:
        return _empty_features()
    _add_cross_section_features(result)
    _remove_non_contract_values(result)
    return (
        result.loc[:, list(DATASET_FEATURE_COLUMNS)]
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def _prepare_signal_keys(frame: pd.DataFrame) -> pd.DataFrame:
    if not set(SIGNAL_KEY_COLUMNS).issubset(frame.columns):
        return pd.DataFrame(columns=list(SIGNAL_KEY_COLUMNS))
    result = frame.loc[:, list(SIGNAL_KEY_COLUMNS)].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce").dt.date
    return result.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates()


def _prepare_daily(frame: pd.DataFrame) -> pd.DataFrame:
    if "ts_code" not in frame.columns or "trade_date" not in frame.columns:
        return pd.DataFrame(columns=[*SIGNAL_KEY_COLUMNS, *_DAILY_COLUMNS])
    result = frame.reindex(columns=["ts_code", "trade_date", *_DAILY_COLUMNS]).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    for column in _DAILY_COLUMNS:
        result[column] = _numeric(result[column])
    return result.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates(list(SIGNAL_KEY_COLUMNS))


def _prepare_daily_basic(frame: pd.DataFrame) -> pd.DataFrame:
    return _prepare_optional(frame, _DAILY_BASIC_COLUMNS, "trade_date")


def _prepare_adjustment(frame: pd.DataFrame) -> pd.DataFrame:
    return _prepare_optional(frame, ("adj_factor",), "trade_date")


def _prepare_limit(frame: pd.DataFrame) -> pd.DataFrame:
    result = _prepare_optional(frame, ("pre_close", "up_limit", "down_limit"), "trade_date")
    return result.rename(columns={"pre_close": "limit_pre_close"})


def _prepare_factor(frame: pd.DataFrame) -> pd.DataFrame:
    return _prepare_optional(frame, _FACTOR_COLUMNS, "trade_date")


def _prepare_optional(
    frame: pd.DataFrame,
    value_columns: tuple[str, ...],
    date_column: str,
) -> pd.DataFrame:
    required = {"ts_code", date_column}
    if not required.issubset(frame.columns):
        return pd.DataFrame(columns=[*SIGNAL_KEY_COLUMNS, *value_columns, "_source_row"])
    selected = ["ts_code", date_column, *value_columns]
    result = frame.reindex(columns=selected).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop(date_column), errors="coerce").dt.date
    for column in value_columns:
        result[column] = _numeric(result[column])
    result = result.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates(
        list(SIGNAL_KEY_COLUMNS)
    )
    result["_source_row"] = True
    return result


def _merge_source_frame(left: pd.DataFrame, right: pd.DataFrame) -> pd.DataFrame:
    value_columns = [
        column
        for column in right.columns
        if column not in SIGNAL_KEY_COLUMNS and column != "_source_row"
    ]
    marker_name = _source_marker(value_columns)
    if right.empty:
        left[marker_name] = False
        for column in value_columns:
            if column not in left.columns:
                left[column] = np.nan
        return left
    renamed = right.rename(columns={"_source_row": marker_name})
    return left.merge(
        renamed,
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )


def _source_marker(value_columns: list[str]) -> str:
    if value_columns == list(_DAILY_BASIC_COLUMNS):
        return "_daily_basic_row"
    if value_columns == ["adj_factor"]:
        return "_adjustment_row"
    if value_columns == ["limit_pre_close", "up_limit", "down_limit"]:
        return "_limit_row"
    return "_factor_row"


def _add_point_in_time_features(frame: pd.DataFrame) -> None:
    open_price = frame["open"]
    high_price = frame["high"]
    low_price = frame["low"]
    close_price = frame["close"]
    pre_close = frame["pre_close"]
    price_valid = (
        open_price.gt(0) & high_price.gt(0) & low_price.gt(0) & close_price.gt(0) & pre_close.gt(0)
    )
    price_range = high_price - low_price
    range_valid = price_valid & price_range.gt(0)

    frame["is_main_board"] = _board_flag(frame["ts_code"], ("00", "60"))
    frame["is_chinext"] = _board_flag(frame["ts_code"], ("30",))
    frame["is_star_market"] = _board_flag(frame["ts_code"], ("68",))
    frame["return_1d"] = _price_ratio(close_price, pre_close) - 1
    frame["open_gap_1d"] = _price_ratio(open_price, pre_close) - 1
    frame["intraday_return_1d"] = _price_ratio(close_price, open_price) - 1
    frame["amplitude_1d"] = _safe_ratio(price_range, pre_close, range_valid)
    frame["close_location_1d"] = _safe_ratio(close_price - low_price, price_range, range_valid)
    frame["candle_body_ratio_1d"] = _safe_ratio(
        (close_price - open_price).abs(), price_range, range_valid
    )
    frame["upper_shadow_ratio_1d"] = _safe_ratio(
        high_price - pd.concat([open_price, close_price], axis=1).max(axis=1),
        price_range,
        range_valid,
    )
    frame["lower_shadow_ratio_1d"] = _safe_ratio(
        pd.concat([open_price, close_price], axis=1).min(axis=1) - low_price,
        price_range,
        range_valid,
    )

    limit_up = frame["up_limit"]
    limit_down = frame["down_limit"]
    limit_valid = price_valid & limit_up.gt(0) & limit_down.gt(0)
    frame["distance_to_up_limit_1d"] = _safe_ratio(limit_up - close_price, pre_close, limit_valid)
    frame["distance_to_down_limit_1d"] = _safe_ratio(
        close_price - limit_down, pre_close, limit_valid
    )
    frame["turnover_rate_free"] = frame["turnover_rate_f"]
    frame["log_amount"] = _safe_log(frame["amount"])
    frame["log_total_mv"] = _safe_log(frame["total_mv"])
    frame["log_circ_mv"] = _safe_log(frame["circ_mv"])
    frame["turnover_rate_rank"] = np.nan

    daily_limit_up = _price_cents(limit_up)
    daily_close = _price_cents(close_price)
    daily_high = _price_cents(high_price)
    daily_open = _price_cents(open_price)
    daily_low = _price_cents(low_price)
    valid_limit_comparison = (
        daily_close.notna() & daily_limit_up.notna() & limit_up.gt(0) & close_price.gt(0)
    )
    frame["is_close_sealed_1d"] = _binary_feature(
        daily_close.eq(daily_limit_up), valid_limit_comparison
    )
    frame["is_touched_up_limit_1d"] = _binary_feature(
        daily_high.eq(daily_limit_up), limit_up.notna() & high_price.gt(0) & limit_up.gt(0)
    )
    one_price_valid = (
        daily_open.notna()
        & daily_high.notna()
        & daily_low.notna()
        & daily_close.notna()
        & daily_limit_up.notna()
        & open_price.gt(0)
        & high_price.gt(0)
        & low_price.gt(0)
        & close_price.gt(0)
        & limit_up.gt(0)
    )
    frame["is_one_price_limit_up_1d"] = _binary_feature(
        daily_open.eq(daily_limit_up)
        & daily_high.eq(daily_limit_up)
        & daily_low.eq(daily_limit_up)
        & daily_close.eq(daily_limit_up),
        one_price_valid,
    )
    frame["has_factor_snapshot"] = _binary_feature(
        frame["_factor_row"].fillna(False), pd.Series(True, index=frame.index)
    )
    valid_limit_source = (
        frame["_limit_row"].fillna(False)
        & _price_cents(frame["limit_pre_close"]).gt(0)
        & _price_cents(limit_up).gt(0)
        & _price_cents(limit_down).gt(0)
    )
    frame["has_limit_price"] = _binary_feature(
        valid_limit_source, pd.Series(True, index=frame.index)
    )

    frame["rsi_6"] = frame["rsi_hfq_6"]
    frame["rsi_12"] = frame["rsi_hfq_12"]
    frame["bias_5"] = _price_ratio(frame["close_hfq"], frame["ma_hfq_5"]) - 1
    frame["bias_10"] = _price_ratio(frame["close_hfq"], frame["ma_hfq_10"]) - 1
    frame["bias_20"] = _price_ratio(frame["close_hfq"], frame["ma_hfq_20"]) - 1
    frame["macd_dif_ratio"] = _safe_ratio(
        frame["macd_dif_hfq"], frame["close_hfq"], frame["close_hfq"].gt(0)
    )
    frame["macd_dea_ratio"] = _safe_ratio(
        frame["macd_dea_hfq"], frame["close_hfq"], frame["close_hfq"].gt(0)
    )
    frame["macd_hist_ratio"] = _safe_ratio(
        frame["macd_hfq"], frame["close_hfq"], frame["close_hfq"].gt(0)
    )

    adjusted_close = _safe_product(frame["close"], frame["adj_factor"])
    frame["_adjusted_close"] = adjusted_close
    adjusted_previous_close = adjusted_close.groupby(frame["ts_code"], sort=False).shift(1)
    frame["_adjusted_return_1d"] = _price_ratio(adjusted_close, adjusted_previous_close) - 1
    frame["_up_day"] = _binary_feature(
        frame["_adjusted_return_1d"].gt(0), frame["_adjusted_return_1d"].notna()
    )
    frame["_market_up_day"] = _binary_feature(frame["return_1d"].gt(0), frame["return_1d"].notna())


def _add_rolling_features(frame: pd.DataFrame) -> None:
    groups = frame.groupby("ts_code", sort=False)
    adjusted_close = frame["_adjusted_close"]
    sealed = frame["is_close_sealed_1d"]

    for window in (5, 10, 20, 60):
        frame[f"return_{window}d"] = (
            _price_ratio(
                adjusted_close,
                groups["_adjusted_close"].shift(window),
            )
            - 1
        )
        frame[f"volatility_{window}d"] = _rolling(frame, "_adjusted_return_1d", window, "std")
    frame["amplitude_mean_5d"] = _rolling(frame, "amplitude_1d", 5, "mean")
    frame["amplitude_mean_20d"] = _rolling(frame, "amplitude_1d", 20, "mean")
    frame["max_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "max")
    frame["min_return_10d"] = _rolling(frame, "_adjusted_return_1d", 10, "min")
    rolling_high = _rolling(frame, "_adjusted_close", 20, "max")
    frame["drawdown_20d"] = _price_ratio(adjusted_close, rolling_high) - 1
    frame["up_day_ratio_10d"] = _rolling(frame, "_up_day", 10, "mean")
    for window in (5, 10, 20, 60):
        frame[f"limit_up_count_{window}d"] = _rolling(frame, "is_close_sealed_1d", window, "sum")

    row_position = groups.cumcount()
    last_limit_position = row_position.where(sealed.eq(1))
    last_limit_position = last_limit_position.groupby(frame["ts_code"], sort=False).ffill()
    frame["days_since_limit_up"] = row_position - last_limit_position


def _add_cross_section_features(frame: pd.DataFrame) -> None:
    date_groups = frame.groupby("signal_date", sort=False)
    frame["turnover_rate_rank"] = date_groups["turnover_rate"].rank(method="average", pct=True)
    frame["_board"] = _board_name(frame["ts_code"])
    board_groups = frame.groupby(["signal_date", "_board"], sort=False)

    for source, target in (
        ("return_1d", "market_return_1d"),
        ("return_5d", "market_return_5d"),
        ("return_20d", "market_return_20d"),
        ("_market_up_day", "market_up_ratio"),
        ("is_close_sealed_1d", "market_limit_up_ratio"),
    ):
        frame[target] = date_groups[source].transform("mean")
    frame["market_median_turnover"] = date_groups["turnover_rate"].transform("median")

    for source, target in (
        ("return_1d", "board_return_1d"),
        ("return_5d", "board_return_5d"),
        ("return_20d", "board_return_20d"),
        ("_up_day", "board_up_ratio"),
        ("is_close_sealed_1d", "board_limit_up_ratio"),
    ):
        frame[target] = board_groups[source].transform("mean")
    frame["board_median_turnover"] = board_groups["turnover_rate"].transform("median")


def _remove_non_contract_values(frame: pd.DataFrame) -> None:
    for column in FEATURE_COLUMNS:
        frame[column] = _numeric(frame[column]).replace([np.inf, -np.inf], np.nan)


def _numeric(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)


def calculate_close_sealed(close: pd.Series, up_limit: pd.Series) -> pd.Series:
    """Compare valid closing and upper-limit quotes using the shared cents rule.

    Args:
        close: Closing prices aligned to up_limit.
        up_limit: Upper-limit prices; missing quotes stay unknown.

    Returns:
        Float indicators 1/0/NaN aligned to the input index.
    """
    close, up_limit = _numeric(close), _numeric(up_limit)
    valid = close.gt(0) & up_limit.gt(0)
    return _binary_feature(_price_cents(close).eq(_price_cents(up_limit)), valid)


def calculate_limit_up_count(frame: pd.DataFrame, window: int = 10) -> pd.Series:
    """Sum the last complete window of close-sealed observations per security.

    Args:
        frame: Chronologically sorted rows with ts_code and is_close_sealed_1d.
        window: Positive observation-window length; includes the current row.

    Returns:
        Rolling counts; insufficient or unknown observations remain NaN.
    """
    return _rolling(frame, "is_close_sealed_1d", window, "sum")


def _price_cents(series: pd.Series) -> pd.Series:
    return prices_to_cents(series)


def _price_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    numerator = _numeric(numerator)
    denominator = _numeric(denominator)
    valid = numerator.gt(0) & denominator.gt(0)
    return _safe_ratio(numerator, denominator, valid)


def _safe_ratio(
    numerator: pd.Series,
    denominator: pd.Series,
    valid: pd.Series | None = None,
) -> pd.Series:
    numerator = _numeric(numerator)
    denominator = _numeric(denominator)
    if valid is None:
        valid = denominator.gt(0)
    valid = valid.fillna(False) & numerator.notna() & denominator.notna()
    result = pd.Series(np.nan, index=numerator.index, dtype="float64")
    result.loc[valid] = numerator.loc[valid] / denominator.loc[valid]
    return result


def _safe_log(series: pd.Series) -> pd.Series:
    values = _numeric(series)
    valid = values.gt(0)
    result = pd.Series(np.nan, index=values.index, dtype="float64")
    result.loc[valid] = np.log(values.loc[valid])
    return result


def _safe_product(left: pd.Series, right: pd.Series) -> pd.Series:
    left = _numeric(left)
    right = _numeric(right)
    valid = left.gt(0) & right.gt(0)
    result = pd.Series(np.nan, index=left.index, dtype="float64")
    result.loc[valid] = left.loc[valid] * right.loc[valid]
    return result


def _binary_feature(condition: pd.Series, valid: pd.Series) -> pd.Series:
    result = pd.Series(np.nan, index=condition.index, dtype="float64")
    valid = valid.fillna(False) & condition.notna()
    result.loc[valid] = condition.loc[valid].astype(float)
    return result


def _board_flag(codes: pd.Series, prefixes: tuple[str, ...]) -> pd.Series:
    return codes.astype("string").str.startswith(prefixes, na=False).astype(float)


def _board_name(codes: pd.Series) -> pd.Series:
    values = codes.astype("string")
    return pd.Series(
        np.select(
            [values.str.startswith("30", na=False), values.str.startswith("68", na=False)],
            ["chinext", "star"],
            default="main",
        ),
        index=codes.index,
        dtype="string",
    )


def _rolling(
    frame: pd.DataFrame,
    column: str,
    window: int,
    reducer: str,
) -> pd.Series:
    return frame.groupby("ts_code", sort=False)[column].transform(
        lambda values: values.rolling(window, min_periods=window).aggregate(reducer)
    )


def _empty_features() -> pd.DataFrame:
    return pd.DataFrame(columns=list(DATASET_FEATURE_COLUMNS))
