"""Contracts and frame-level helpers for pure T+1 effective-limit-up ranking."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final
from uuid import uuid4

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.factors.limit_up_base_features import (
    BASE_FEATURE_COLUMNS as V1_BASE_FEATURE_COLUMNS,
)
from mystery_quant.factors.limit_up_context_features import CONTEXT_FEATURE_COLUMNS
from mystery_quant.selection.limit_up_candidates import TARGET_COLUMN

DATASET_VERSION: Final[str] = "limit_up_v2"
DATASET_CONTRACT_REVISION: Final[int] = 2
REPORT_FILENAME: Final[str] = "dataset_report.json"
LABEL_COLUMN: Final[str] = "target_t1_effective_close_limit_up"
LABEL_UNKNOWN: Final[int] = -1
LABEL_STATUS_CODES: Final[dict[str, int]] = {
    "known": 0,
    "missing_next_session": 1,
    "missing_daily_price": 2,
    "missing_up_limit": 3,
    "non_finite_price": 4,
    "non_positive_price": 5,
}

LIMIT_STAGE_FEATURES: Final[tuple[str, ...]] = (
    "current_limit_streak",
    "is_one_price_limit",
    "current_days_since_limit_up_capped_60",
    "decayed_close_limit_10d",
    "decayed_failed_limit_10d",
)
FREE_TURNOVER_FEATURES: Final[tuple[str, ...]] = (
    "turnover_rate_f_to_mean_5d",
    "turnover_rate_f_to_mean_20d",
    "turnover_rate_f_zscore_20d",
)
LIMIT_ECOLOGY_FEATURES: Final[tuple[str, ...]] = (
    "market_touch_limit_ratio",
    "market_failed_limit_ratio",
    "market_limit_success_ratio",
    "market_one_price_limit_ratio",
    "board_touch_limit_ratio",
    "board_failed_limit_ratio",
    "board_limit_success_ratio",
    "board_one_price_limit_ratio",
    "market_close_limit_ratio_change_5d",
    "market_close_limit_ratio_zscore_20d",
    "board_close_limit_ratio_change_5d",
    "board_close_limit_ratio_zscore_20d",
)
_CROSS_SECTION_SOURCES: Final[tuple[str, ...]] = (
    "turnover_rate_f",
    "return_max_10d",
    "log_free_share",
    "current_limit_streak",
    "prior_close_limit_count_20d",
)
CROSS_SECTION_FEATURES: Final[tuple[str, ...]] = tuple(
    f"{scope}_percentile_{source}"
    for scope in ("market", "board")
    for source in _CROSS_SECTION_SOURCES
)
EXTRA_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *LIMIT_STAGE_FEATURES,
    *FREE_TURNOVER_FEATURES,
    *LIMIT_ECOLOGY_FEATURES,
    *CROSS_SECTION_FEATURES,
)
BASE_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *V1_BASE_FEATURE_COLUMNS,
    *CONTEXT_FEATURE_COLUMNS,
)
FEATURE_COLUMNS: Final[tuple[str, ...]] = (*BASE_FEATURE_COLUMNS, *EXTRA_FEATURE_COLUMNS)
DATASET_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    "signal_close",
    LABEL_COLUMN,
    *FEATURE_COLUMNS,
)
BACKTEST_ONLY_TOKENS: Final[tuple[str, ...]] = (
    "future",
    "entry_",
    "exit_",
    "net_return",
    "profit",
)


@dataclass(frozen=True)
class DatasetAnalysis:
    """Static quality findings for an in-memory v2 frame."""

    rows: int
    labeled_rows: int
    positives: int
    positive_rate: float
    board_positive_rates: dict[str, float]
    missing_rates: dict[str, float]
    constant_features: tuple[str, ...]
    duplicate_features: tuple[str, ...]
    selected_features: tuple[str, ...]

    def as_dict(self) -> dict[str, object]:
        """Return a JSON-compatible report."""
        return {
            "rows": self.rows,
            "labeled_rows": self.labeled_rows,
            "positives": self.positives,
            "positive_rate": self.positive_rate,
            "board_positive_rates": self.board_positive_rates,
            "missing_rates": self.missing_rates,
            "constant_features": list(self.constant_features),
            "duplicate_features": list(self.duplicate_features),
            "selected_features": list(self.selected_features),
        }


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


def project_v1_frame(frame: pd.DataFrame, *, include_labels: bool) -> pd.DataFrame:
    """Project compatible v1 rows into the independent v2 daily contract."""
    required = ("trade_date", "ts_code", "close", TARGET_COLUMN, *BASE_FEATURE_COLUMNS)
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"source frame is missing v2 fields: {missing}")
    result = frame.loc[:, list(required)].rename(
        columns={"trade_date": "signal_date", "close": "signal_close", TARGET_COLUMN: LABEL_COLUMN}
    )
    for column in EXTRA_FEATURE_COLUMNS:
        result[column] = np.nan
    if not include_labels:
        result[LABEL_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
    return validate_dataset_frame(result.loc[:, list(DATASET_COLUMNS)])


def validate_dataset_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize keys, labels, feature finiteness, and stable row ordering."""
    if tuple(frame.columns) != DATASET_COLUMNS:
        raise ValueError("v2 dataset columns do not match the feature registry")
    _validate_feature_registry()
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce")
    result["ts_code"] = result["ts_code"].astype("string")
    result = result.dropna(subset=["signal_date", "ts_code"])
    result = result.sort_values(["signal_date", "ts_code"], kind="mergesort").reset_index(drop=True)
    if result.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("v2 dataset contains duplicate signal keys")
    label = pd.to_numeric(result[LABEL_COLUMN], errors="coerce")
    if not set(label.dropna().unique()).issubset({0.0, 1.0}):
        raise ValueError("v2 label must contain only zero, one, or missing")
    result[LABEL_COLUMN] = label.astype("Int8")
    values = result.loc[:, list(FEATURE_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    result.loc[:, list(FEATURE_COLUMNS)] = values.mask(~np.isfinite(values))
    return result


def write_dataset_csv(frame: pd.DataFrame, path: Path) -> None:
    """Atomically write a validated v2 daily CSV."""
    prepared = validate_dataset_frame(frame)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        prepared.to_csv(
            temporary, index=False, na_rep="", date_format="%Y-%m-%d", lineterminator="\n"
        )
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def analyze_dataset(frame: pd.DataFrame) -> DatasetAnalysis:
    """Analyze an in-memory frame without outcome-driven feature filtering."""
    prepared = validate_dataset_frame(frame)
    labeled = prepared.loc[prepared[LABEL_COLUMN].notna()].copy()
    labels = labeled[LABEL_COLUMN].astype("int8")
    missing = prepared.loc[:, list(FEATURE_COLUMNS)].isna().mean().to_dict()
    constants = tuple(
        column for column in FEATURE_COLUMNS if prepared[column].dropna().nunique() <= 1
    )
    duplicate = _exact_duplicate_columns(prepared, constants)
    selected = tuple(
        column for column in FEATURE_COLUMNS if column not in constants and column not in duplicate
    )
    board_rates = _frame_board_rates(labeled, labels)
    return DatasetAnalysis(
        len(prepared),
        len(labeled),
        int(labels.sum()),
        float(labels.mean()) if len(labels) else 0.0,
        board_rates,
        {str(key): float(value) for key, value in missing.items()},
        constants,
        duplicate,
        selected,
    )


def feature_contract_fingerprint(features: tuple[str, ...] = FEATURE_COLUMNS) -> str:
    """Return the stable v2 feature-contract fingerprint."""
    payload = f"{DATASET_VERSION}:{DATASET_CONTRACT_REVISION}:" + ",".join(features)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _frame_board_rates(frame: pd.DataFrame, labels: pd.Series) -> dict[str, float]:
    codes = frame["ts_code"].astype("string")
    masks = {
        "main": ~codes.str.startswith(("30", "68")),
        "chinext": codes.str.startswith("30"),
        "star": codes.str.startswith("68"),
    }
    return {
        board: float(labels.loc[mask].mean()) for board, mask in masks.items() if bool(mask.any())
    }


def _exact_duplicate_columns(frame: pd.DataFrame, constants: tuple[str, ...]) -> tuple[str, ...]:
    duplicate: list[str] = []
    representatives: dict[bytes, list[str]] = {}
    for column in FEATURE_COLUMNS:
        if column in constants:
            continue
        hashed = pd.util.hash_pandas_object(frame[column], index=False).to_numpy(dtype=np.uint64)
        digest = hashlib.sha256(hashed.tobytes()).digest()
        matches = representatives.setdefault(digest, [])
        if any(frame[column].equals(frame[other]) for other in matches):
            duplicate.append(column)
        else:
            matches.append(column)
    return tuple(duplicate)


def _validate_feature_registry() -> None:
    if len(set(FEATURE_COLUMNS)) != len(FEATURE_COLUMNS):
        raise ValueError("v2 feature registry contains duplicates")
    forbidden = [
        column
        for column in FEATURE_COLUMNS
        if column.startswith("target_") or any(token in column for token in BACKTEST_ONLY_TOKENS)
    ]
    if forbidden:
        raise ValueError(f"v2 feature registry contains future or execution fields: {forbidden}")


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
