"""Shared vectorized primitives for point-in-time feature panels."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray


@dataclass(frozen=True)
class GroupIndex:
    """Contiguous integer index metadata for one symbol-sorted panel."""

    codes: pd.Series
    code_values: NDArray[np.int64]
    group_ids: NDArray[np.int64]
    start_positions: NDArray[np.int64]
    positions: NDArray[np.int64]


def normalize_trade_dates(frame: pd.DataFrame) -> pd.DataFrame:
    """Copy a frame and normalize its raw trade-date column."""
    result = frame.copy()
    result["trade_date"] = pd.to_datetime(result["trade_date"])
    return result


def ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Divide while representing zero denominators as missing values."""
    return numerator.div(denominator.where(denominator.ne(0)))


def log1p(values: pd.Series) -> pd.Series:
    """Calculate a non-negative log transform and preserve invalid values as NA."""
    return cast(pd.Series, np.log1p(values.where(values.ge(0))))


def nullable_indicator(condition: pd.Series, is_known: pd.Series) -> pd.Series:
    """Return a nullable integer indicator for rows with known inputs."""
    return condition.astype("Int8").where(is_known)


def require_columns(frame: pd.DataFrame, columns: Sequence[str], name: str) -> None:
    """Raise a concise contract error when required columns are absent."""
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{name} missing required columns: {','.join(missing)}")


def rolling(
    values: pd.Series,
    groups: GroupIndex,
    window: int,
    operation: Literal["mean", "std", "min", "max", "sum"],
) -> pd.Series:
    """Calculate complete-window statistics without crossing symbol groups."""
    if operation in ("mean", "std", "sum"):
        return _rolling_moment(values, groups, window, operation)
    rolling_values = values.groupby(groups.codes, sort=False).rolling(window, min_periods=window)
    result = rolling_values.min() if operation == "min" else rolling_values.max()
    return result.reset_index(level=0, drop=True)


def group_index(codes: pd.Series) -> GroupIndex:
    """Build O(n) group metadata for a panel sorted by symbol."""
    values, _ = pd.factorize(codes, sort=False)
    code_values = values.astype("int64", copy=False)
    starts = np.r_[True, code_values[1:] != code_values[:-1]]
    start_positions = np.flatnonzero(starts).astype("int64", copy=False)
    group_ids = (np.cumsum(starts) - 1).astype("int64", copy=False)
    positions = np.arange(len(values), dtype="int64") - start_positions[group_ids]
    return GroupIndex(
        codes=pd.Series(values, index=codes.index, dtype="int32"),
        code_values=code_values,
        group_ids=group_ids,
        start_positions=start_positions,
        positions=positions,
    )


def rolling_correlation(
    left: pd.Series,
    right: pd.Series,
    groups: GroupIndex,
    window: int,
) -> pd.Series:
    """Calculate complete-window correlation within each symbol group."""
    paired_left = left.where(right.notna())
    paired_right = right.where(left.notna())
    left_mean = rolling(paired_left, groups, window, "mean")
    right_mean = rolling(paired_right, groups, window, "mean")
    covariance = rolling(paired_left * paired_right, groups, window, "mean")
    covariance -= left_mean * right_mean
    left_std = rolling(paired_left, groups, window, "std")
    right_std = rolling(paired_right, groups, window, "std")
    return ratio(covariance, left_std * right_std)


def consecutive_days(
    condition: pd.Series,
    is_known: pd.Series,
    groups: GroupIndex,
) -> pd.Series:
    """Count consecutive true observations per symbol with a cap of 20."""
    blocks = (~condition).groupby(groups.codes, sort=False).cumsum()
    counts = condition.astype("int64").groupby([groups.codes, blocks], sort=False).cumsum()
    return counts.clip(upper=20).where(is_known)


def _rolling_moment(
    values: pd.Series,
    groups: GroupIndex,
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
    groups: GroupIndex,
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
