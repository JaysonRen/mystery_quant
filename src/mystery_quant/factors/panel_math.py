"""Shared vectorized primitives for point-in-time feature panels."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

import numpy as np
import pandas as pd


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
