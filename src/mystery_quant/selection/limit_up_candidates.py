"""Prediction-universe selection and next-session valid-limit target construction."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import cast

import numpy as np
import pandas as pd

TARGET_COLUMN = "target_next_close_limit_up"
NET_RETURN_COLUMN = "target_t4_open_net_return"
PROFIT_TARGET_COLUMN = "target_t4_open_profit_5pct"
ENTRY_OPEN_COLUMN = "target_t1_open_entry_price"
ENTRY_DATE_COLUMN = "target_t1_open_entry_date"
EXIT_OPEN_COLUMN = "target_t4_open_exit_price"
EXIT_DATE_COLUMN = "target_t4_open_exit_date"
_KEY_COLUMNS = ("ts_code", "trade_date")
_REQUIRED_DAILY_COLUMNS = (*_KEY_COLUMNS, "open", "high", "low", "close", "pre_close")
_REQUIRED_LIMIT_COLUMNS = (*_KEY_COLUMNS, "up_limit", "down_limit")


def attach_three_day_open_targets(
    candidates: pd.DataFrame,
    future_daily: pd.DataFrame,
    future_limit: pd.DataFrame,
    stock_suspend: pd.DataFrame,
    trading_dates: Sequence[date],
    *,
    holding_trading_days: int = 3,
    target_net_return: float,
    buy_commission_rate: float,
    sell_commission_rate: float,
    sell_stamp_tax_rate: float,
    transfer_fee_rate: float,
) -> pd.DataFrame:
    """Attach nullable strict-execution three-session open-to-open labels."""
    if holding_trading_days != 3:
        raise ValueError("limit_up_v1 currently requires holding_trading_days=3")
    if target_net_return <= -1.0:
        raise ValueError("target_net_return must be greater than -1")
    _require_columns(candidates, _KEY_COLUMNS, "candidates")
    _require_columns(future_daily, (*_KEY_COLUMNS, "open"), "future_daily")
    _require_columns(future_limit, _REQUIRED_LIMIT_COLUMNS, "future_limit")
    _require_columns(stock_suspend, _KEY_COLUMNS, "stock_suspend")
    result = _with_normalized_date(candidates)
    if result.empty:
        result[ENTRY_OPEN_COLUMN] = pd.Series(dtype="Float64")
        result[ENTRY_DATE_COLUMN] = pd.Series(dtype="datetime64[ns]")
        result[EXIT_OPEN_COLUMN] = pd.Series(dtype="Float64")
        result[EXIT_DATE_COLUMN] = pd.Series(dtype="datetime64[ns]")
        result[NET_RETURN_COLUMN] = pd.Series(dtype="Float64")
        result[PROFIT_TARGET_COLUMN] = pd.Series(dtype="Int8")
        return result
    dates = pd.Series(pd.to_datetime(sorted(set(trading_dates))), dtype="datetime64[ns]")
    calendar = pd.DataFrame({"trade_date": dates, "_buy_date": dates.shift(-1)})
    calendar["_sell_date"] = dates.shift(-4)
    result = result.merge(calendar, on="trade_date", how="left", validate="many_to_one")
    daily = _with_normalized_date(future_daily).loc[:, [*_KEY_COLUMNS, "open"]]
    limits = _with_normalized_date(future_limit).loc[:, [*_KEY_COLUMNS, "up_limit", "down_limit"]]
    for prefix, target_date in (("_buy", "_buy_date"), ("_sell", "_sell_date")):
        result = result.merge(
            daily.rename(columns={"trade_date": target_date, "open": f"{prefix}_open"}),
            on=["ts_code", target_date],
            how="left",
            validate="many_to_one",
        )
        result = result.merge(
            limits.rename(
                columns={
                    "trade_date": target_date,
                    "up_limit": f"{prefix}_up_limit",
                    "down_limit": f"{prefix}_down_limit",
                }
            ),
            on=["ts_code", target_date],
            how="left",
            validate="many_to_one",
        )
    suspended = _with_normalized_date(stock_suspend).loc[:, list(_KEY_COLUMNS)].drop_duplicates()
    suspended["_suspended"] = True
    for prefix, target_date in (("_buy", "_buy_date"), ("_sell", "_sell_date")):
        result = result.merge(
            suspended.rename(
                columns={"trade_date": target_date, "_suspended": f"{prefix}_suspended"}
            ),
            on=["ts_code", target_date],
            how="left",
            validate="many_to_one",
        )
    columns = [
        "_buy_open",
        "_buy_up_limit",
        "_buy_down_limit",
        "_sell_open",
        "_sell_up_limit",
        "_sell_down_limit",
    ]
    numeric = result.loc[:, columns].apply(pd.to_numeric, errors="coerce")
    values = numeric.to_numpy(dtype="float64", na_value=np.nan)
    known = (
        numeric.notna().all(axis=1) & np.isfinite(values).all(axis=1) & numeric.gt(0).all(axis=1)
    )
    known &= result["_buy_suspended"].isna() & result["_sell_suspended"].isna()
    known &= numeric["_buy_open"].lt(numeric["_buy_up_limit"])
    known &= numeric["_sell_open"].gt(numeric["_sell_down_limit"])
    net = (
        numeric["_sell_open"]
        * (1.0 - sell_commission_rate - sell_stamp_tax_rate - transfer_fee_rate)
    ).div(numeric["_buy_open"] * (1.0 + buy_commission_rate + transfer_fee_rate)) - 1.0
    result[NET_RETURN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
    result[ENTRY_OPEN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
    result[ENTRY_DATE_COLUMN] = pd.Series(pd.NaT, index=result.index, dtype="datetime64[ns]")
    result[EXIT_OPEN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
    result[EXIT_DATE_COLUMN] = pd.Series(pd.NaT, index=result.index, dtype="datetime64[ns]")
    result.loc[known, ENTRY_OPEN_COLUMN] = numeric.loc[known, "_buy_open"]
    result.loc[known, ENTRY_DATE_COLUMN] = result.loc[known, "_buy_date"]
    result.loc[known, EXIT_OPEN_COLUMN] = numeric.loc[known, "_sell_open"]
    result.loc[known, EXIT_DATE_COLUMN] = result.loc[known, "_sell_date"]
    result.loc[known, NET_RETURN_COLUMN] = net.loc[known]
    result[PROFIT_TARGET_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
    result.loc[known, PROFIT_TARGET_COLUMN] = net.loc[known].ge(target_net_return).astype("int8")
    return result.drop(
        columns=[
            "_buy_date",
            "_sell_date",
            *columns,
            "_buy_suspended",
            "_sell_suspended",
        ]
    )


def select_prediction_universe(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_st: pd.DataFrame,
    *,
    st_coverage_start: date | None,
) -> pd.DataFrame:
    """Select signal-day non-ST stocks with an observed daily bar.

    Args:
        daily: Raw daily bars for the evaluated dates.
        stock_limit: Raw daily limit prices for the same dates.
        stock_st: Raw ST observations that overlap the evaluated dates.
        st_coverage_start: First date with authoritative ST observations. Dates
            before it use the five-percent price-limit proxy.

    Returns:
        Eligible rows sorted by trade date and stock code. The result contains
        daily columns plus nullable ``up_limit`` and ``down_limit``.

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
        how="left",
        validate="one_to_one",
    )
    if joined.empty:
        return joined.sort_values(list(_KEY_COLUMNS)).reset_index(drop=True)

    numeric = joined.loc[:, ["pre_close", "up_limit"]].apply(pd.to_numeric, errors="coerce")
    limit_rate = _safe_ratio(numeric["up_limit"], numeric["pre_close"]) - 1.0
    selected = joined.loc[_non_st_mask(joined, stock_st, st_coverage_start, limit_rate)]
    return selected.sort_values(list(_KEY_COLUMNS)).reset_index(drop=True)


def attach_next_limit_up_target(
    candidates: pd.DataFrame,
    future_daily: pd.DataFrame,
    future_limit: pd.DataFrame,
    trading_dates: Sequence[date],
) -> pd.DataFrame:
    """Attach a nullable next-market-session close-limit target.

    Args:
        candidates: Signal rows containing ``ts_code`` and ``trade_date``.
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
    _require_columns(
        future_daily,
        (*_KEY_COLUMNS, "open", "close", "pre_close"),
        "future_daily",
    )
    _require_columns(future_limit, (*_KEY_COLUMNS, "up_limit"), "future_limit")
    result = _with_normalized_date(candidates)
    if result.empty:
        result[TARGET_COLUMN] = pd.Series(dtype="Int8")
        return result

    calendar = _next_date_frame(trading_dates)
    result = result.merge(calendar, on="trade_date", how="left", validate="many_to_one")
    next_daily = _with_normalized_date(future_daily).loc[
        :, [*_KEY_COLUMNS, "open", "close", "pre_close"]
    ]
    next_daily = next_daily.rename(
        columns={
            "trade_date": "_next_trade_date",
            "open": "_next_open",
            "close": "_next_close",
            "pre_close": "_next_pre_close",
        }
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
    label_columns = ["_next_open", "_next_close", "_next_pre_close", "_next_up_limit"]
    numeric = result.loc[:, label_columns].apply(pd.to_numeric, errors="coerce")
    values = numeric.to_numpy(dtype="float64", na_value=np.nan)
    is_known = numeric.notna().all(axis=1) & np.isfinite(values).all(axis=1)
    is_known &= numeric.gt(0).all(axis=1)
    target = pd.Series(pd.NA, index=result.index, dtype="Int8")
    target.loc[is_known] = (
        numeric.loc[is_known, "_next_open"]
        .le(numeric.loc[is_known, "_next_pre_close"] * 1.03)
        .mul(numeric.loc[is_known, "_next_close"].eq(numeric.loc[is_known, "_next_up_limit"]))
        .astype("int8")
    )
    result[TARGET_COLUMN] = target
    return result.drop(columns=["_next_trade_date", *label_columns])


def _non_st_mask(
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
    has_valid_proxy = limit_rate.notna() & np.isfinite(limit_rate)
    is_early_non_st = has_valid_proxy & limit_rate.ge(0.06)
    return cast(pd.Series, ~has_st & (~is_before_coverage | is_early_non_st))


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
