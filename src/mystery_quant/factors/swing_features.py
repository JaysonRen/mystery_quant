"""Exact, calendar-aligned features for the ``short_swing_v1`` contract."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from typing import Final, cast

import numpy as np
import pandas as pd

from mystery_quant.selection.dataset_contract import prices_to_cents
from mystery_quant.selection.swing_contract import (
    SWING_BASE_FEATURE_COLUMNS,
    SWING_MISSINGNESS_COLUMNS,
    SWING_MODEL_FEATURE_COLUMNS,
)
from mystery_quant.selection.swing_universe import (
    SWING_UNIVERSE_COLUMNS,
    build_swing_universe,
)

SWING_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    *SWING_MODEL_FEATURE_COLUMNS,
    *tuple(column for column in SWING_UNIVERSE_COLUMNS if column not in ("signal_date", "ts_code")),
    "local_eligibility_status",
    "local_eligibility_reason",
    "market_price_coverage",
)

_ROLLING_RETURN_WINDOWS: Final[tuple[int, ...]] = (1, 3, 5, 10, 20)


def build_swing_features(
    daily: pd.DataFrame,
    daily_basic: pd.DataFrame | None,
    adj_factor: pd.DataFrame,
    stock_limit: pd.DataFrame,
    calendar: Sequence[date],
    *,
    stock_st: pd.DataFrame | None = None,
    stock_st_observations: pd.DataFrame | None = None,
    universe: pd.DataFrame | None = None,
    output_dates: Sequence[date] | None = None,
    minimum_price_cents: int = 300,
    minimum_observed_bars: int = 120,
    median_amount_20_yuan: int = 50_000_000,
    signal_amount_yuan: int = 20_000_000,
    distance_to_upper_min: float = 0.02,
    market_return_coverage_min: float = 0.95,
    history_prefix: Mapping[str, int] | None = None,
    market_context_prefix: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build one calendar-aligned frame containing the fixed 30 model inputs.

    The function only consumes raw frames and an explicit market calendar.  It
    never fills missing sessions with the next available stock row.  The
    optional ``universe`` argument is useful when a workflow has already
    computed and audited local eligibility; otherwise the function computes it
    from the supplied raw frames.

    Args:
        daily: Unadjusted OHLC and amount rows.
        daily_basic: Optional turnover and free-float market-value rows.
        adj_factor: Daily adjustment factors.
        stock_limit: Actual daily limit-price rows.
        calendar: Strictly increasing market sessions.
        stock_st: Historical ST rows used when ``universe`` is not supplied.
        stock_st_observations: Latest partition observations for ``stock_st``.
        universe: Precomputed output of :func:`build_swing_universe`.
        output_dates: Optional signal dates to retain after calculating the
            rolling context.  The surrounding context is still calculated so
            rolling and market features keep their point-in-time meaning.

    Returns:
        Signal rows sorted by ``signal_date`` and ``ts_code``.  The first 30
        non-key columns are exactly ``SWING_MODEL_FEATURE_COLUMNS``; reference
        and eligibility columns follow them.
    """
    sessions = _validate_calendar(calendar)
    if not 0 <= market_return_coverage_min <= 1 or not np.isfinite(market_return_coverage_min):
        raise ValueError("market_return_coverage_min must be in [0, 1]")

    base = _prepare_daily(daily, sessions)
    if base.empty:
        return _empty_features()
    if universe is None:
        local_universe = build_swing_universe(
            daily,
            adj_factor,
            stock_limit,
            stock_st if stock_st is not None else pd.DataFrame(),
            sessions,
            daily_basic=daily_basic,
            stock_st_observations=stock_st_observations,
            minimum_price_cents=minimum_price_cents,
            minimum_observed_bars=minimum_observed_bars,
            median_amount_20_yuan=median_amount_20_yuan,
            signal_amount_yuan=signal_amount_yuan,
            distance_to_upper_min=distance_to_upper_min,
            history_prefix=history_prefix,
        )
    else:
        local_universe = _prepare_universe(universe)

    basic = daily_basic if daily_basic is not None else pd.DataFrame()
    grid = _build_grid(base, sessions, adj_factor, basic, stock_limit)
    _calculate_price_features(grid)
    market = _calculate_market_features(
        grid,
        local_universe,
        sessions,
        market_return_coverage_min,
        market_context_prefix=market_context_prefix,
    )
    grid = grid.merge(market, on="signal_date", how="left", validate="many_to_one")
    grid["relative_return_5d"] = grid["return_5d"] - grid["_market_return_5d"]
    grid["relative_return_20d"] = grid["return_20d"] - grid["_market_return_20d"]
    grid["market_return_1d"] = grid["_market_return_1d"]
    grid["market_return_5d"] = grid["_market_return_5d"]
    grid["market_breadth_ma20"] = grid["_market_breadth_ma20"]
    grid["market_limit_down_ratio"] = grid["_market_limit_down_ratio"]
    grid["market_price_coverage"] = grid["_market_coverage"]

    if output_dates is not None:
        output_set = set(output_dates)
        grid = grid.loc[grid["signal_date"].isin(output_set)].copy()

    signal_rows = grid.merge(
        local_universe,
        on=["signal_date", "ts_code"],
        how="left",
        validate="one_to_one",
    )
    signal_rows = signal_rows.loc[signal_rows.pop("_base_present").fillna(False)].copy()
    signal_rows["eligibility_status"] = signal_rows["eligibility_status"].fillna("ineligible")
    signal_rows["eligibility_reason"] = signal_rows["eligibility_reason"].fillna(
        "invalid_required_price"
    )
    signal_rows["local_eligibility_status"] = signal_rows["eligibility_status"]
    signal_rows["local_eligibility_reason"] = signal_rows["eligibility_reason"]
    signal_rows["observed_history_count"] = signal_rows["observed_history_count"].fillna(0)
    signal_rows["source_quality_flags"] = _merge_quality_flags(
        signal_rows["source_quality_flags"], signal_rows["_market_context_unknown"]
    )
    market_unknown = signal_rows["_market_context_unknown"].fillna(True)
    local_eligible = signal_rows["eligibility_status"].eq("eligible")
    signal_rows.loc[local_eligible & market_unknown, "eligibility_status"] = "unknown"
    signal_rows.loc[local_eligible & market_unknown, "eligibility_reason"] = (
        "market_context_unknown"
    )
    return (
        signal_rows.reindex(columns=list(SWING_FEATURE_COLUMNS))
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


calculate_swing_features = build_swing_features


def _build_grid(
    base: pd.DataFrame,
    sessions: tuple[date, ...],
    adj_factor: pd.DataFrame,
    daily_basic: pd.DataFrame,
    stock_limit: pd.DataFrame,
) -> pd.DataFrame:
    codes = base["ts_code"].drop_duplicates().tolist()
    base = base.copy()
    base["_base_present"] = True
    grid = pd.MultiIndex.from_product([codes, sessions], names=["ts_code", "signal_date"]).to_frame(
        index=False
    )
    grid = grid.merge(base, on=["ts_code", "signal_date"], how="left", validate="one_to_one")
    grid = grid.merge(_prepare_factor(adj_factor), on=["ts_code", "signal_date"], how="left")
    grid = grid.merge(_prepare_basic(daily_basic), on=["ts_code", "signal_date"], how="left")
    grid = grid.merge(_prepare_limits(stock_limit), on=["ts_code", "signal_date"], how="left")
    grid["pre_close"] = grid["limit_pre_close"].combine_first(grid["pre_close"])
    grid = grid.drop(columns=["limit_pre_close"])
    for column in (
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "amount",
        "adj_factor",
        "turnover_rate",
        "circ_mv",
        "up_limit",
        "down_limit",
    ):
        if column not in grid.columns:
            grid[column] = np.nan
        grid[column] = pd.to_numeric(grid[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return grid.sort_values(["ts_code", "signal_date"], kind="mergesort").reset_index(drop=True)


def _calculate_price_features(frame: pd.DataFrame) -> None:
    valid = _valid_ohlc(frame)
    factor_valid = _positive(frame["adj_factor"])
    for name in ("open", "high", "low", "close"):
        frame[f"adj_{name}"] = _positive_product(frame[name], frame["adj_factor"])
    frame["_valid_adjusted_close"] = valid & factor_valid & _positive(frame["adj_close"])
    group = frame.groupby("ts_code", sort=False)
    for window in _ROLLING_RETURN_WINDOWS:
        previous = group["adj_close"].shift(window)
        frame[f"return_{window}d"] = _ratio_minus_one(frame["adj_close"], previous)
    frame["_previous_adj_close"] = group["adj_close"].shift(1)
    frame["_true_range"] = _true_range(frame)

    frame["ma5"] = _rolling(frame, "adj_close", 5, "mean")
    frame["ma20"] = _rolling(frame, "adj_close", 20, "mean")
    frame["distance_ma5"] = _ratio_minus_one(frame["adj_close"], frame["ma5"])
    frame["distance_ma20"] = _ratio_minus_one(frame["adj_close"], frame["ma20"])
    frame["ma5_to_ma20"] = _ratio_minus_one(frame["ma5"], frame["ma20"])
    frame["ma20_slope_5d"] = _ratio_minus_one(
        frame["ma20"], frame.groupby("ts_code")["ma20"].shift(5)
    )
    frame["volatility_20d"] = _rolling(frame, "return_1d", 20, "std")
    frame["atr14_pct"] = _safe_ratio(_rolling(frame, "_true_range", 14, "mean"), frame["adj_close"])
    frame["range_5d_pct"] = _safe_ratio(
        _rolling(frame, "adj_high", 5, "max") - _rolling(frame, "adj_low", 5, "min"),
        frame["adj_close"],
    )
    frame["distance_high20"] = _ratio_minus_one(
        frame["adj_close"], _rolling(frame, "adj_high", 20, "max")
    )

    frame["open_gap_1d"] = _ratio_minus_one(frame["open"], frame["pre_close"])
    frame["intraday_return_1d"] = _ratio_minus_one(frame["close"], frame["open"])
    frame["close_location"], frame["upper_shadow_ratio"], frame["lower_shadow_ratio"] = (
        _candle_shape(frame)
    )

    amount_yuan = _positive_numeric(frame["amount"]) * 1000.0
    frame["_amount_yuan"] = amount_yuan
    mean5 = _rolling(frame, "_amount_yuan", 5, "mean")
    mean20 = _rolling(frame, "_amount_yuan", 20, "mean")
    frame["amount_ratio_5_20"] = _safe_ratio(mean5, mean20)
    median20 = _rolling(frame, "_amount_yuan", 20, "median")
    frame["log_median_amount20"] = _safe_log(median20)
    frame["turnover_rate"] = _safe_divide(frame["turnover_rate"], 100.0)
    frame["log_circ_mv"] = _safe_log(_positive_numeric(frame["circ_mv"]) * 10000.0)
    frame["missing_turnover_rate"] = (~frame["turnover_rate"].notna()).astype(float)
    frame["missing_log_circ_mv"] = (~frame["log_circ_mv"].notna()).astype(float)


def _calculate_market_features(
    frame: pd.DataFrame,
    universe: pd.DataFrame,
    sessions: tuple[date, ...],
    coverage_min: float,
    *,
    market_context_prefix: pd.DataFrame | None = None,
) -> pd.DataFrame:
    keys = universe.loc[
        universe["eligibility_status"].eq("eligible"), ["signal_date", "ts_code"]
    ].drop_duplicates()
    eligible = frame.merge(keys.assign(_is_member=True), on=["signal_date", "ts_code"], how="left")
    eligible["_is_member"] = eligible["_is_member"].fillna(False)
    eligible = eligible.loc[eligible["_is_member"]].copy()
    eligible["_above_ma20"] = eligible["adj_close"].gt(eligible["ma20"]).fillna(False)
    close_cents = prices_to_cents(eligible["close"])
    down_cents = prices_to_cents(eligible["down_limit"])
    eligible["_is_limit_down"] = close_cents.eq(down_cents).fillna(False)
    breadth = eligible.groupby("signal_date", sort=False).agg(
        _market_breadth_ma20=("_above_ma20", "mean"),
        _market_limit_down_ratio=("_is_limit_down", "mean"),
    )

    session_next = {left: right for left, right in pairwise(sessions)}
    previous = eligible.loc[:, ["signal_date", "ts_code", "adj_close"]].copy()
    previous["return_date"] = previous["signal_date"].map(session_next)
    next_close = frame.loc[:, ["signal_date", "ts_code", "adj_close"]].rename(
        columns={"signal_date": "return_date", "adj_close": "next_adj_close"}
    )
    returns = previous.merge(
        next_close,
        on=["return_date", "ts_code"],
        how="left",
        validate="one_to_one",
    )
    returns["_valid_return"] = _positive(returns["adj_close"]) & _positive(
        returns["next_adj_close"]
    )
    returns["_one_day_return"] = _safe_ratio(
        returns["next_adj_close"] - returns["adj_close"], returns["adj_close"]
    )
    returns["_one_day_return"] = returns["_one_day_return"].fillna(0.0)
    returns["return_date"] = returns["return_date"].where(returns["return_date"].notna())
    daily_market = returns.groupby("return_date", sort=False).agg(
        _market_sum_return=("_one_day_return", "sum"),
        _market_member_count=("_one_day_return", "size"),
        _market_valid_count=("_valid_return", "sum"),
    )
    daily_market["_market_coverage"] = _safe_divide(
        daily_market["_market_valid_count"], daily_market["_market_member_count"]
    )
    daily_market["_market_return_1d"] = daily_market["_market_sum_return"] / daily_market[
        "_market_member_count"
    ].replace(0, np.nan)
    daily_market.loc[
        daily_market["_market_coverage"].lt(coverage_min).fillna(True), "_market_return_1d"
    ] = np.nan
    daily_market = daily_market.reindex(sessions)
    daily_market = _prepend_market_context(daily_market, market_context_prefix)
    full_sessions = tuple(daily_market.index)
    market_1d = daily_market["_market_return_1d"]
    market_5d = _compound_rolling(market_1d, 5)
    market_20d = _compound_rolling(market_1d, 20)
    result = pd.DataFrame(index=pd.Index(full_sessions, name="signal_date"))
    result["_market_return_1d"] = market_1d
    result["_market_return_5d"] = market_5d
    result["_market_return_20d"] = market_20d
    result["_market_coverage"] = daily_market["_market_coverage"]
    result = result.join(breadth, how="left")
    result["_market_context_unknown"] = (
        result["_market_return_1d"].isna()
        | result["_market_return_5d"].isna()
        | result["_market_return_20d"].isna()
        | result["_market_coverage"].lt(coverage_min)
        | result["_market_breadth_ma20"].isna()
        | result["_market_limit_down_ratio"].isna()
    )
    result["_market_context_unknown"] = result["_market_context_unknown"].fillna(True)
    return result.loc[list(sessions)].reset_index()


def _prepend_market_context(
    current: pd.DataFrame,
    prefix: pd.DataFrame | None,
) -> pd.DataFrame:
    """Prepend completed market sessions before rolling current batch values."""
    if prefix is None or prefix.empty:
        return current
    required = {"signal_date", "market_return_1d"}
    if not required.issubset(prefix.columns):
        return current
    previous = prefix.loc[
        :,
        [
            "signal_date",
            "market_return_1d",
            "market_breadth_ma20",
            "market_limit_down_ratio",
            "market_price_coverage",
        ],
    ].copy()
    previous["signal_date"] = pd.to_datetime(previous["signal_date"], errors="coerce").dt.date
    previous = previous.dropna(subset=["signal_date"])
    previous = previous.rename(
        columns={
            "market_return_1d": "_market_return_1d",
            "market_breadth_ma20": "_market_breadth_ma20",
            "market_limit_down_ratio": "_market_limit_down_ratio",
            "market_price_coverage": "_market_coverage",
        }
    )
    previous = previous.set_index("signal_date")
    previous = previous.loc[~previous.index.duplicated(keep="last")]
    combined = pd.concat([previous, current], axis=0)
    combined = combined[~combined.index.duplicated(keep="last")]
    return combined.sort_index()


def _compound_rolling(values: pd.Series, window: int) -> pd.Series:
    return values.rolling(window, min_periods=window).apply(
        lambda sample: float(np.prod(1.0 + sample) - 1.0), raw=True
    )


def _prepare_daily(frame: pd.DataFrame, calendar: tuple[date, ...]) -> pd.DataFrame:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date"])
    columns = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "amount"]
    result = frame.reindex(columns=columns).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    result = result.loc[result["signal_date"].isin(calendar) & result["ts_code"].notna()].copy()
    for column in columns[2:]:
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return result.drop_duplicates(["signal_date", "ts_code"]).reset_index(drop=True)


def _prepare_factor(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"ts_code", "trade_date", "adj_factor"}.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date", "adj_factor"])
    result = frame.loc[:, ["ts_code", "trade_date", "adj_factor"]].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    result["adj_factor"] = pd.to_numeric(result["adj_factor"], errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    )
    return result.drop_duplicates(["signal_date", "ts_code"])


def _prepare_basic(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date", "turnover_rate", "circ_mv"])
    result = frame.reindex(
        columns=[
            column
            for column in (
                "ts_code",
                "trade_date",
                "turnover_rate",
                "turnover_rate_f",
                "circ_mv",
            )
            if column in frame.columns
        ]
    ).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    for column in ("turnover_rate", "turnover_rate_f", "circ_mv"):
        if column not in result.columns:
            result[column] = np.nan
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    result["turnover_rate"] = result["turnover_rate"].combine_first(result["turnover_rate_f"])
    return result.loc[:, ["ts_code", "signal_date", "turnover_rate", "circ_mv"]].drop_duplicates(
        ["signal_date", "ts_code"]
    )


def _prepare_limits(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return pd.DataFrame(
            columns=["ts_code", "signal_date", "limit_pre_close", "up_limit", "down_limit"]
        )
    result = frame.reindex(
        columns=[
            column
            for column in ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit")
            if column in frame.columns
        ]
    ).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    result = result.rename(columns={"pre_close": "limit_pre_close"})
    for column in ("limit_pre_close", "up_limit", "down_limit"):
        if column not in result.columns:
            result[column] = np.nan
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return result.loc[
        :, ["ts_code", "signal_date", "limit_pre_close", "up_limit", "down_limit"]
    ].drop_duplicates(["signal_date", "ts_code"])


def _prepare_universe(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.reindex(columns=list(SWING_UNIVERSE_COLUMNS)).copy()
    if "signal_date" in result.columns:
        result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce").dt.date
    if "ts_code" in result.columns:
        result["ts_code"] = result["ts_code"].astype("string").str.strip()
    return result.drop_duplicates(["signal_date", "ts_code"])


def _candle_shape(frame: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series]:
    high = frame["high"]
    low = frame["low"]
    open_price = frame["open"]
    close = frame["close"]
    span = high - low
    valid = _valid_ohlc(frame)
    flat = valid & span.eq(0) & open_price.eq(high) & close.eq(high)
    location = _safe_ratio(close - low, span)
    upper = _safe_ratio(high - frame[["open", "close"]].max(axis=1), span)
    lower = _safe_ratio(frame[["open", "close"]].min(axis=1) - low, span)
    for values in (location, upper, lower):
        values.loc[flat] = 0.0 if values is not location else 0.5
    return location, upper, lower


def _true_range(frame: pd.DataFrame) -> pd.Series:
    high = frame["adj_high"]
    low = frame["adj_low"]
    previous = frame["_previous_adj_close"]
    result = pd.concat([high - low, (high - previous).abs(), (low - previous).abs()], axis=1).max(
        axis=1, skipna=False
    )
    valid = _positive(high) & _positive(low) & _positive(previous)
    return result.where(valid)


def _rolling(frame: pd.DataFrame, column: str, window: int, reducer: str) -> pd.Series:
    return frame.groupby("ts_code", sort=False)[column].transform(
        lambda values: values.rolling(window, min_periods=window).aggregate(reducer)
    )


def _ratio_minus_one(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return _safe_ratio(numerator, denominator) - 1.0


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    numerator = pd.to_numeric(numerator, errors="coerce")
    denominator = pd.to_numeric(denominator, errors="coerce")
    valid = (
        numerator.notna() & denominator.gt(0) & np.isfinite(numerator) & np.isfinite(denominator)
    )
    result = pd.Series(np.nan, index=numerator.index, dtype="float64")
    result.loc[valid] = numerator.loc[valid] / denominator.loc[valid]
    return result


def _safe_divide(series: pd.Series, denominator: float | pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    result = values / denominator
    return result.replace([np.inf, -np.inf], np.nan)


def _positive(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    return cast(pd.Series, values.gt(0) & np.isfinite(values))


def _positive_numeric(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    return values.where(values.gt(0))


def _positive_product(left: pd.Series, right: pd.Series) -> pd.Series:
    valid = _positive(left) & _positive(right)
    result = pd.Series(np.nan, index=left.index, dtype="float64")
    result.loc[valid] = left.loc[valid] * right.loc[valid]
    return result


def _safe_log(series: pd.Series) -> pd.Series:
    values = _positive_numeric(series)
    result = pd.Series(np.nan, index=values.index, dtype="float64")
    valid = values.notna()
    result.loc[valid] = np.log(values.loc[valid])
    return result


def _valid_ohlc(frame: pd.DataFrame) -> pd.Series:
    values = frame.loc[:, ["open", "high", "low", "close"]]
    finite = np.isfinite(values.to_numpy(dtype="float64", na_value=np.nan)).all(axis=1)
    positive = values.gt(0).all(axis=1)
    shape = values["low"].le(values[["open", "close"]].min(axis=1)) & values["high"].ge(
        values[["open", "close"]].max(axis=1)
    )
    return pd.Series(finite, index=frame.index) & positive & shape


def _merge_quality_flags(flags: pd.Series, unknown: pd.Series) -> pd.Series:
    result = flags.fillna("").astype("string")
    unknown = unknown.fillna(True)
    result.loc[unknown & result.eq("")] = "market_context_unknown"
    result.loc[unknown & result.ne("")] = (
        result.loc[unknown & result.ne("")] + ";market_context_unknown"
    )
    return result


def _validate_calendar(calendar: Sequence[date]) -> tuple[date, ...]:
    sessions = tuple(calendar)
    if any(not isinstance(value, date) for value in sessions):
        raise ValueError("calendar must contain dates")
    if any(left >= right for left, right in pairwise(sessions)):
        raise ValueError("calendar must be strictly increasing")
    return sessions


def _empty_features() -> pd.DataFrame:
    return pd.DataFrame(columns=list(SWING_FEATURE_COLUMNS))


__all__ = [
    "SWING_BASE_FEATURE_COLUMNS",
    "SWING_FEATURE_COLUMNS",
    "SWING_MISSINGNESS_COLUMNS",
    "SWING_MODEL_FEATURE_COLUMNS",
    "build_swing_features",
    "calculate_swing_features",
]
