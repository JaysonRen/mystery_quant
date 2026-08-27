"""Repository-backed limit-up dataset assembly and atomic CSV export."""

from __future__ import annotations

import csv
import hashlib
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final
from uuid import uuid4

import numpy as np
import pandas as pd

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.factors.limit_up_base_features import (
    BASE_FEATURE_COLUMNS,
    build_base_features,
)
from mystery_quant.factors.limit_up_context_features import (
    CONTEXT_FEATURE_COLUMNS,
    build_context_features,
)
from mystery_quant.selection.limit_up_candidates import (
    TARGET_COLUMN,
    attach_next_limit_up_target,
    select_limit_up_candidates,
)

DATASET_VERSION: Final[str] = "limit_up_v1"
FEATURE_COLUMNS: Final[tuple[str, ...]] = (*BASE_FEATURE_COLUMNS, *CONTEXT_FEATURE_COLUMNS)
DATASET_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    TARGET_COLUMN,
    *FEATURE_COLUMNS,
)
_FEATURE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_FACTOR_PRO_DATASET,
)
_TAIL_ROWS: Final[dict[str, int]] = {
    STOCK_DAILY_DATASET: 250,
    STOCK_LIMIT_DATASET: 250,
    STOCK_ADJ_FACTOR_DATASET: 250,
    STOCK_DAILY_BASIC_DATASET: 60,
    STOCK_FACTOR_PRO_DATASET: 20,
}


@dataclass(frozen=True)
class DatasetBuildResult:
    """Summary of one installed dataset CSV."""

    version: str
    start_date: date
    end_date: date
    candidates: int
    rows: int
    positives: int
    columns: int
    output_path: Path
    sha256: str


class LimitUpDatasetBuilder:
    """Build point-in-time historical and daily limit-up datasets."""

    def __init__(self, repository: DataRepository, *, batch_size: int = 125) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self.repository = repository
        self.batch_size = batch_size

    def build_history(
        self,
        start_date: date,
        end_date: date,
        output_path: Path,
    ) -> DatasetBuildResult:
        """Build and atomically install a labeled historical CSV.

        Args:
            start_date: First signal date to consider.
            end_date: Last signal date to consider.
            output_path: CSV destination outside the database.

        Returns:
            Installed file summary and checksum.

        Raises:
            ValueError: If the range is invalid or the assembled frame violates
                the dataset contract.
            OSError: If the CSV cannot be written or installed.
        """
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        trading_dates = self.repository.get_trading_dates()
        signal_dates = tuple(value for value in trading_dates if start_date <= value <= end_date)
        frames: list[pd.DataFrame] = []
        candidate_count = 0
        history_tail: dict[str, pd.DataFrame] | None = None
        for batch_dates in _batches(signal_dates, self.batch_size):
            batch_frame, batch_candidates, history_tail = self._build_batch(
                batch_dates,
                trading_dates,
                include_labels=True,
                history_tail=history_tail,
            )
            candidate_count += batch_candidates
            frames.append(batch_frame)
        dataset = _combine_frames(frames)
        dataset = dataset.loc[dataset[TARGET_COLUMN].notna()].reset_index(drop=True)
        dataset[TARGET_COLUMN] = dataset[TARGET_COLUMN].astype("int8")
        return _install_dataset(dataset, start_date, end_date, candidate_count, output_path)

    def build_daily(self, as_of_date: date, output_path: Path) -> DatasetBuildResult:
        """Build and atomically install an unlabeled daily prediction CSV.

        Args:
            as_of_date: Signal date to process.
            output_path: CSV destination outside the database.

        Returns:
            Installed file summary and checksum.

        Raises:
            ValueError: If the assembled frame violates the dataset contract.
            OSError: If the CSV cannot be written or installed.
        """
        trading_dates = self.repository.get_trading_dates()
        dataset, candidate_count, _ = self._build_batch(
            (as_of_date,), trading_dates, include_labels=False
        )
        dataset[TARGET_COLUMN] = pd.Series(pd.NA, index=dataset.index, dtype="Int8")
        return _install_dataset(dataset, as_of_date, as_of_date, candidate_count, output_path)

    def _build_batch(
        self,
        signal_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
        *,
        include_labels: bool,
        history_tail: dict[str, pd.DataFrame] | None = None,
    ) -> tuple[pd.DataFrame, int, dict[str, pd.DataFrame]]:
        if not signal_dates:
            return _empty_dataset(), 0, history_tail or {}
        batch_start = signal_dates[0]
        batch_end = signal_dates[-1]
        raw = {
            dataset: self._load_with_tail(
                dataset,
                batch_start,
                batch_end,
                None if history_tail is None else history_tail[dataset],
            )
            for dataset in _FEATURE_DATASETS
        }
        next_tail = {
            dataset: _per_symbol_tail(frame, _TAIL_ROWS[dataset]) for dataset, frame in raw.items()
        }
        st_frame = self.repository.get_raw(STOCK_ST_DATASET, batch_start, batch_end)
        st_start, _ = self.repository.get_date_bounds(STOCK_ST_DATASET)
        current_daily = _date_slice(raw[STOCK_DAILY_DATASET], batch_start, batch_end)
        current_limit = _date_slice(raw[STOCK_LIMIT_DATASET], batch_start, batch_end)
        candidates = select_limit_up_candidates(
            current_daily,
            current_limit,
            st_frame,
            st_coverage_start=st_start,
        )
        candidate_keys = candidates.loc[:, ["ts_code", "trade_date"]]
        if candidates.empty:
            return _empty_dataset(), 0, next_tail
        base = build_base_features(
            raw[STOCK_DAILY_DATASET],
            raw[STOCK_LIMIT_DATASET],
            raw[STOCK_ADJ_FACTOR_DATASET],
            raw[STOCK_DAILY_BASIC_DATASET],
        )
        context = build_context_features(
            base,
            raw[STOCK_DAILY_DATASET],
            raw[STOCK_LIMIT_DATASET],
            raw[STOCK_DAILY_BASIC_DATASET],
            raw[STOCK_FACTOR_PRO_DATASET],
            candidate_keys,
        )
        selected_base = candidate_keys.merge(
            base.loc[:, ["ts_code", "trade_date", *BASE_FEATURE_COLUMNS]],
            on=["ts_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
        labeled = self._attach_labels(candidates, trading_dates, batch_end, include_labels)
        dataset = labeled.loc[:, ["ts_code", "trade_date", TARGET_COLUMN]]
        dataset = dataset.merge(
            selected_base, on=["ts_code", "trade_date"], how="left", validate="one_to_one"
        )
        dataset = dataset.merge(
            context, on=["ts_code", "trade_date"], how="left", validate="one_to_one"
        )
        dataset = dataset.rename(columns={"trade_date": "signal_date"})
        return dataset.loc[:, list(DATASET_COLUMNS)], len(candidates.index), next_tail

    def _load_with_tail(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        history_tail: pd.DataFrame | None,
    ) -> pd.DataFrame:
        tail = (
            self.repository.get_raw_tail(dataset, start_date, _TAIL_ROWS[dataset])
            if history_tail is None
            else history_tail
        )
        current = self.repository.get_raw(dataset, start_date, end_date)
        schema = get_table_schema(dataset)
        combined = pd.concat([tail, current], ignore_index=True)
        if combined.empty:
            return pd.DataFrame(columns=list(schema.column_names))
        combined["trade_date"] = pd.to_datetime(combined["trade_date"])
        return combined.drop_duplicates(subset=list(schema.key_columns), keep="last")

    def _attach_labels(
        self,
        candidates: pd.DataFrame,
        trading_dates: tuple[date, ...],
        batch_end: date,
        include_labels: bool,
    ) -> pd.DataFrame:
        if not include_labels:
            result = candidates.copy()
            result[TARGET_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
            return result
        next_date = _next_trading_date(trading_dates, batch_end)
        label_end = next_date or batch_end
        label_start = pd.to_datetime(candidates["trade_date"]).min().date()
        label_daily = self.repository.get_raw(STOCK_DAILY_DATASET, label_start, label_end)
        label_limit = self.repository.get_raw(STOCK_LIMIT_DATASET, label_start, label_end)
        return attach_next_limit_up_target(candidates, label_daily, label_limit, trading_dates)


def _date_slice(frame: pd.DataFrame, start_date: date, end_date: date) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    dates = pd.to_datetime(frame["trade_date"])
    return frame.loc[
        dates.between(pd.Timestamp(start_date), pd.Timestamp(end_date), inclusive="both")
    ].copy()


def _per_symbol_tail(frame: pd.DataFrame, rows_per_symbol: int) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    return (
        frame.sort_values(["ts_code", "trade_date"])
        .groupby("ts_code", sort=False)
        .tail(rows_per_symbol)
        .reset_index(drop=True)
    )


def _next_trading_date(trading_dates: tuple[date, ...], value: date) -> date | None:
    try:
        index = trading_dates.index(value)
    except ValueError:
        return None
    if index + 1 >= len(trading_dates):
        return None
    return trading_dates[index + 1]


def _batches(values: tuple[date, ...], size: int) -> tuple[tuple[date, ...], ...]:
    return tuple(values[index : index + size] for index in range(0, len(values), size))


def _combine_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
    if not frames:
        return _empty_dataset()
    return pd.concat(frames, ignore_index=True).loc[:, list(DATASET_COLUMNS)]


def _empty_dataset() -> pd.DataFrame:
    frame = pd.DataFrame(columns=list(DATASET_COLUMNS))
    frame[TARGET_COLUMN] = pd.Series(dtype="Int8")
    return frame


def _install_dataset(
    frame: pd.DataFrame,
    start_date: date,
    end_date: date,
    candidate_count: int,
    output_path: Path,
) -> DatasetBuildResult:
    prepared = _validate_dataset(frame)
    _write_atomic_csv(prepared, output_path)
    checksum = _sha256(output_path)
    positives = int(prepared[TARGET_COLUMN].fillna(0).sum())
    return DatasetBuildResult(
        DATASET_VERSION,
        start_date,
        end_date,
        candidate_count,
        len(prepared.index),
        positives,
        len(prepared.columns),
        output_path,
        checksum,
    )


def _validate_dataset(frame: pd.DataFrame) -> pd.DataFrame:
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
    numeric = result.loc[:, list(FEATURE_COLUMNS)].apply(pd.to_numeric, errors="coerce")
    if np.isinf(numeric.to_numpy(dtype="float64", na_value=np.nan)).any():
        raise ValueError("dataset contains infinite feature values")
    result.loc[:, list(FEATURE_COLUMNS)] = numeric
    return result


def _write_atomic_csv(frame: pd.DataFrame, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid4().hex}.tmp")
    try:
        frame.to_csv(
            temporary,
            index=False,
            encoding="utf-8",
            na_rep="",
            date_format="%Y-%m-%d",
            float_format="%.17g",
            lineterminator="\n",
        )
        _validate_csv_file(temporary, len(frame.index))
        os.replace(temporary, output_path)
    except (OSError, ValueError):
        temporary.unlink(missing_ok=True)
        raise


def _validate_csv_file(path: Path, expected_rows: int) -> None:
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        try:
            header = tuple(next(reader))
        except StopIteration as exc:
            raise ValueError("dataset CSV is empty") from exc
        rows = sum(1 for _ in reader)
    if header != DATASET_COLUMNS or rows != expected_rows:
        raise ValueError("dataset CSV validation failed")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()
