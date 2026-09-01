"""Point-in-time T+1 label construction for limit_up_v2."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_v2_contract import LABEL_COLUMN


def attach_t1_effective_target(
    candidates: pd.DataFrame,
    future_daily: pd.DataFrame,
    future_limit: pd.DataFrame,
    trading_dates: tuple[date, ...],
) -> pd.DataFrame:
    """Attach the nullable T+1 effective close-limit-up label.

    Prices are compared in integer fen. This preserves the strict three-percent
    opening rule without floating-point widening and treats source ``up_limit``
    as the authoritative historical price limit.
    """
    _require_columns(candidates, ("ts_code", "trade_date"), "candidates")
    _require_columns(
        future_daily,
        ("ts_code", "trade_date", "open", "close", "pre_close"),
        "future_daily",
    )
    _require_columns(future_limit, ("ts_code", "trade_date", "up_limit"), "future_limit")
    result = _normalize_trade_dates(candidates)
    if result.empty:
        result[LABEL_COLUMN] = pd.Series(dtype="Int8")
        result["_label_status"] = pd.Series(dtype="string")
        return result

    dates = pd.Series(pd.to_datetime(pd.Series(trading_dates)).sort_values().unique())
    calendar = pd.DataFrame({"trade_date": dates, "_next_trade_date": dates.shift(-1)})
    result = result.merge(calendar, on="trade_date", how="left", validate="many_to_one")
    next_daily = _normalize_trade_dates(future_daily).loc[
        :, ["ts_code", "trade_date", "open", "close", "pre_close"]
    ]
    next_daily = next_daily.rename(
        columns={
            "trade_date": "_next_trade_date",
            "open": "_next_open",
            "close": "_next_close",
            "pre_close": "_next_pre_close",
        }
    )
    next_limit = _normalize_trade_dates(future_limit).loc[:, ["ts_code", "trade_date", "up_limit"]]
    next_limit = next_limit.rename(
        columns={"trade_date": "_next_trade_date", "up_limit": "_next_up_limit"}
    )
    result = result.merge(
        next_daily, on=["ts_code", "_next_trade_date"], how="left", validate="many_to_one"
    )
    result = result.merge(
        next_limit, on=["ts_code", "_next_trade_date"], how="left", validate="many_to_one"
    )
    price_columns = ["_next_open", "_next_close", "_next_pre_close", "_next_up_limit"]
    numeric = result.loc[:, price_columns].apply(pd.to_numeric, errors="coerce")
    raw_values = numeric.to_numpy(dtype="float64", na_value=np.nan)
    has_daily = numeric.iloc[:, :3].notna().all(axis=1)
    has_limit = numeric.iloc[:, 3].notna()
    is_finite = np.isfinite(raw_values).all(axis=1)
    is_positive = numeric.gt(0).all(axis=1)
    is_known = has_daily & has_limit & is_finite & is_positive
    fen = _prices_to_fen(raw_values)
    target = pd.Series(pd.NA, index=result.index, dtype="Int8")
    effective = (fen[:, 0] * 100.0 <= fen[:, 2] * 103.0) & (fen[:, 1] == fen[:, 3])
    target.loc[is_known] = effective[is_known].astype("int8")
    status = pd.Series("non_positive_price", index=result.index, dtype="string")
    status.loc[result["_next_trade_date"].isna()] = "missing_next_session"
    status.loc[~has_daily & result["_next_trade_date"].notna()] = "missing_daily_price"
    status.loc[has_daily & ~has_limit] = "missing_up_limit"
    status.loc[has_daily & has_limit & ~is_finite] = "non_finite_price"
    status.loc[is_known] = "known"
    result[LABEL_COLUMN] = target
    result["_label_status"] = status
    return result.drop(columns=["_next_trade_date", *price_columns])


def _normalize_trade_dates(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce")
    return result


def _prices_to_fen(values: NDArray[np.float64]) -> NDArray[np.float64]:
    """Round source prices to integer fen without binary-float boundary drift."""
    return np.floor(values * 100.0 + 0.50000001)


def _require_columns(frame: pd.DataFrame, columns: tuple[str, ...], name: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")
