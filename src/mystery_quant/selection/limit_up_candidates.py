"""Limit-up candidate selection and next-session target construction."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import cast

import numpy as np
import pandas as pd

TARGET_COLUMN = "target_next_close_limit_up"
_KEY_COLUMNS = ("ts_code", "trade_date")
_REQUIRED_DAILY_COLUMNS = (*_KEY_COLUMNS, "open", "high", "low", "close", "pre_close")
_REQUIRED_LIMIT_COLUMNS = (*_KEY_COLUMNS, "up_limit", "down_limit")


def select_limit_up_candidates(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_st: pd.DataFrame,
    *,
    st_coverage_start: date | None,
) -> pd.DataFrame:
    """Select tradable close-limit candidates using signal-day information.

    Args:
        daily: Raw daily bars for the evaluated dates.
        stock_limit: Raw daily limit prices for the same dates.
        stock_st: Raw ST observations that overlap the evaluated dates.
        st_coverage_start: First date with authoritative ST observations. Dates
            before it use the five-percent price-limit proxy.

    Returns:
        Candidate rows sorted by trade date and stock code. The result contains
        daily columns plus ``up_limit`` and ``down_limit``.

    Raises:
        ValueError: If a required input column is absent.
    """
    _require_columns(daily, _REQUIRED_DAILY_COLUMNS, "daily")
    _require_columns(stock_limit, _REQUIRED_LIMIT_COLUMNS, "stock_limit")
    _require_columns(stock_st, _KEY_COLUMNS, "stock_st")
    prepared_daily = _with_normalized_date(daily)
    prepared_limit = _with_normalized_date(stock_limit)
    joined = prepared_daily.merge(
        prepared_limit.loc[:, [*_KEY_COLUMNS, "up_limit", "down_limit"]],
        on=list(_KEY_COLUMNS),
        how="inner",
        validate="one_to_one",
    )
    if joined.empty:
        return joined.sort_values(list(_KEY_COLUMNS)).reset_index(drop=True)

    numeric = joined.loc[:, ["open", "high", "low", "close", "pre_close", "up_limit"]]
    numeric = numeric.apply(pd.to_numeric, errors="coerce")
    is_valid_price = numeric.notna().all(axis=1) & np.isfinite(numeric).all(axis=1)
    is_valid_price &= numeric.gt(0).all(axis=1)
    limit_rate = _safe_ratio(numeric["up_limit"], numeric["pre_close"]) - 1.0
    is_open_at_or_below_three_percent = numeric["open"].le(numeric["pre_close"] * 1.03)
    is_close_limit = numeric["close"].eq(numeric["up_limit"])
    is_one_price = (
        numeric[["open", "high", "low", "close"]].eq(numeric["up_limit"], axis="index").all(axis=1)
    )
    is_st = _st_mask(joined, stock_st, st_coverage_start, limit_rate)
    selected = joined.loc[
        is_valid_price & is_open_at_or_below_three_percent & is_close_limit & ~is_one_price & ~is_st
    ]
    return cast(pd.DataFrame, selected.sort_values(list(_KEY_COLUMNS)).reset_index(drop=True))


def attach_next_limit_up_target(
    candidates: pd.DataFrame,
    future_daily: pd.DataFrame,
    future_limit: pd.DataFrame,
    trading_dates: Sequence[date],
) -> pd.DataFrame:
    """Attach a nullable next-market-session close-limit target.

    Args:
        candidates: Candidate rows containing ``ts_code`` and ``trade_date``.
        future_daily: Daily bars containing potential next-session rows.
        future_limit: Limit prices containing potential next-session rows.
        trading_dates: Ordered global market dates spanning signals and labels.

    Returns:
        A copy of candidates with nullable integer target values. Missing label
        sources remain ``NA`` rather than becoming negative observations.

    Raises:
        ValueError: If a required input column is absent.
    """
    _require_columns(candidates, _KEY_COLUMNS, "candidates")
    _require_columns(future_daily, (*_KEY_COLUMNS, "close"), "future_daily")
    _require_columns(future_limit, (*_KEY_COLUMNS, "up_limit"), "future_limit")
    result = _with_normalized_date(candidates)
    if result.empty:
        result[TARGET_COLUMN] = pd.Series(dtype="Int8")
        return result

    calendar = _next_date_frame(trading_dates)
    result = result.merge(calendar, on="trade_date", how="left", validate="many_to_one")
    next_daily = _with_normalized_date(future_daily).loc[:, [*_KEY_COLUMNS, "close"]]
    next_daily = next_daily.rename(
        columns={"trade_date": "_next_trade_date", "close": "_next_close"}
    )
    next_limit = _with_normalized_date(future_limit).loc[:, [*_KEY_COLUMNS, "up_limit"]]
    next_limit = next_limit.rename(
        columns={"trade_date": "_next_trade_date", "up_limit": "_next_up_limit"}
    )
    result = result.merge(
        next_daily,
        on=["ts_code", "_next_trade_date"],
        how="left",
        validate="many_to_one",
    )
    result = result.merge(
        next_limit,
        on=["ts_code", "_next_trade_date"],
        how="left",
        validate="many_to_one",
    )
    is_known = result["_next_close"].notna() & result["_next_up_limit"].notna()
    target = pd.Series(pd.NA, index=result.index, dtype="Int8")
    target.loc[is_known] = (
        result.loc[is_known, "_next_close"]
        .eq(result.loc[is_known, "_next_up_limit"])
        .astype("int8")
    )
    result[TARGET_COLUMN] = target
    return result.drop(columns=["_next_trade_date", "_next_close", "_next_up_limit"])


def _st_mask(
    joined: pd.DataFrame,
    stock_st: pd.DataFrame,
    st_coverage_start: date | None,
    limit_rate: pd.Series,
) -> pd.Series:
    st_keys = _with_normalized_date(stock_st).loc[:, list(_KEY_COLUMNS)].drop_duplicates()
    st_keys["_has_st"] = True
    marked = joined.loc[:, list(_KEY_COLUMNS)].merge(
        st_keys,
        on=list(_KEY_COLUMNS),
        how="left",
        validate="many_to_one",
    )
    has_st = marked["_has_st"].fillna(False).astype("bool")
    if st_coverage_start is None:
        is_before_coverage = pd.Series(True, index=joined.index)
    else:
        is_before_coverage = joined["trade_date"].lt(pd.Timestamp(st_coverage_start))
    return has_st | (is_before_coverage & limit_rate.lt(0.06))


def _next_date_frame(trading_dates: Sequence[date]) -> pd.DataFrame:
    dates = pd.Series(pd.to_datetime(sorted(set(trading_dates))), dtype="datetime64[ns]")
    return pd.DataFrame({"trade_date": dates, "_next_trade_date": dates.shift(-1)})


def _with_normalized_date(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator.div(denominator.where(denominator.ne(0)))


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
