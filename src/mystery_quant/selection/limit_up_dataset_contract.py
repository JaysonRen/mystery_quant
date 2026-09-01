"""Stable v1 dataset columns, version, and in-memory validation."""

from __future__ import annotations

from typing import Final

import numpy as np
import pandas as pd

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
)
from mystery_quant.factors.limit_up_base_features import BASE_FEATURE_COLUMNS
from mystery_quant.factors.limit_up_context_features import CONTEXT_FEATURE_COLUMNS
from mystery_quant.selection.limit_up_labels import (
    ENTRY_DATE_COLUMN,
    ENTRY_OPEN_COLUMN,
    EXIT_DATE_COLUMN,
    EXIT_OPEN_COLUMN,
    NET_RETURN_COLUMN,
    PROFIT_TARGET_COLUMN,
    TARGET_COLUMN,
)

DATASET_VERSION: Final[str] = "limit_up_v1"
DATASET_CONTRACT_REVISION: Final[int] = 6
REFERENCE_PRICE_COLUMN: Final[str] = "signal_close"
FEATURE_COLUMNS: Final[tuple[str, ...]] = (*BASE_FEATURE_COLUMNS, *CONTEXT_FEATURE_COLUMNS)
DATASET_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    REFERENCE_PRICE_COLUMN,
    TARGET_COLUMN,
    ENTRY_OPEN_COLUMN,
    ENTRY_DATE_COLUMN,
    EXIT_OPEN_COLUMN,
    EXIT_DATE_COLUMN,
    NET_RETURN_COLUMN,
    PROFIT_TARGET_COLUMN,
    *FEATURE_COLUMNS,
)
FEATURE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_FACTOR_PRO_DATASET,
)

__all__ = (
    "DATASET_COLUMNS",
    "DATASET_CONTRACT_REVISION",
    "DATASET_VERSION",
    "FEATURE_COLUMNS",
    "FEATURE_DATASETS",
    "REFERENCE_PRICE_COLUMN",
    "empty_dataset",
    "validate_dataset_frame",
)


def validate_dataset_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Validate, normalize, and stably sort one dataset frame."""
    if tuple(frame.columns) != DATASET_COLUMNS:
        raise ValueError("dataset columns do not match the feature registry")
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"])
    result = result.sort_values(["signal_date", "ts_code"]).reset_index(drop=True)
    if result.duplicated(subset=["signal_date", "ts_code"]).any():
        raise ValueError("dataset contains duplicate signal keys")
    known_targets = set(result[TARGET_COLUMN].dropna().astype("int8").unique())
    if not known_targets.issubset({0, 1}):
        raise ValueError("dataset target must contain only zero, one, or missing")
    known_profit_targets = set(result[PROFIT_TARGET_COLUMN].dropna().astype("int8").unique())
    if not known_profit_targets.issubset({0, 1}):
        raise ValueError("dataset profit target must contain only zero, one, or missing")
    prices = result.loc[:, [ENTRY_OPEN_COLUMN, EXIT_OPEN_COLUMN]].apply(
        pd.to_numeric, errors="coerce"
    )
    if (prices.notna() & prices.le(0)).any().any():
        raise ValueError("dataset executable prices must be positive when present")
    result.loc[:, [ENTRY_OPEN_COLUMN, EXIT_OPEN_COLUMN]] = prices
    result[EXIT_DATE_COLUMN] = pd.to_datetime(result[EXIT_DATE_COLUMN], errors="coerce")
    result[ENTRY_DATE_COLUMN] = pd.to_datetime(result[ENTRY_DATE_COLUMN], errors="coerce")
    numeric = result.loc[:, list(FEATURE_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    if np.isinf(numeric.to_numpy(dtype="float64", na_value=np.nan)).any():
        raise ValueError("dataset contains infinite feature values")
    result.loc[:, list(FEATURE_COLUMNS)] = numeric
    return result


def empty_dataset() -> pd.DataFrame:
    """Return an empty frame carrying the complete dataset registry."""
    frame = pd.DataFrame(columns=list(DATASET_COLUMNS))
    frame[TARGET_COLUMN] = pd.Series(dtype="Int8")
    return frame
