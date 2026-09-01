"""Pure v1 signal-universe selection from raw daily observations."""

from __future__ import annotations

from datetime import date
from typing import cast

import numpy as np
import pandas as pd

_KEY_COLUMNS = ("ts_code", "trade_date")
_REQUIRED_DAILY_COLUMNS = (*_KEY_COLUMNS, "open", "high", "low", "close", "pre_close")
_REQUIRED_LIMIT_COLUMNS = (*_KEY_COLUMNS, "up_limit", "down_limit")


def select_prediction_universe(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_st: pd.DataFrame,
    *,
    st_coverage_start: date | None,
) -> pd.DataFrame:
    """Select signal-day non-ST stocks with an observed daily bar.

    Dates before authoritative ST coverage use the six-percent limit proxy,
    preserving the v1 historical-universe contract.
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


def _with_normalized_date(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def _safe_ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    return numerator.div(denominator.where(denominator.ne(0)))


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
