"""Time-based history CSV splits and optional numpy cache."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from tqdm import tqdm  # type: ignore[import-untyped]  # tqdm 当前未提供内置类型存根。

from mystery_quant.selection.limit_up_candidates import (
    ENTRY_DATE_COLUMN,
    ENTRY_OPEN_COLUMN,
    EXIT_DATE_COLUMN,
    EXIT_OPEN_COLUMN,
    NET_RETURN_COLUMN,
    PROFIT_TARGET_COLUMN,
    TARGET_COLUMN,
)
from mystery_quant.selection.limit_up_dataset import DATASET_COLUMNS, FEATURE_COLUMNS

CSV_CHUNK_ROWS: Final[int] = 200_000
QUICK_LOOKBACK_DAYS: Final[int] = 252
CODE_DTYPE: Final[str] = "S12"
TrainMode = Literal["research", "weekly", "quick"]
ProgressCallback = Callable[[str], None]
DOWNSAMPLE_SEED: Final[int] = 42


@dataclass(frozen=True)
class PackedHistory:
    """Labeled history rows packed for slicing by signal date."""

    signal_dates: NDArray[np.datetime64]
    ts_codes: NDArray[np.bytes_]
    features: NDArray[np.float32]
    labels: NDArray[np.int8]
    net_returns: NDArray[np.float32]
    entry_prices: NDArray[np.float32]
    entry_dates: NDArray[np.datetime64]
    exit_prices: NDArray[np.float32]
    exit_dates: NDArray[np.datetime64]
    limit_up_targets: NDArray[np.int8]
    schema_fingerprint: str
    source_rows: int


@dataclass(frozen=True)
class ModelSplit:
    """One dated subset used for training, validation, or testing."""

    name: str
    signal_dates: NDArray[np.datetime64]
    ts_codes: NDArray[Any]
    features: NDArray[np.float32]
    labels: NDArray[np.int8]
    net_returns: NDArray[np.float32] | None = None
    entry_prices: NDArray[np.float32] | None = None
    entry_dates: NDArray[np.datetime64] | None = None
    exit_prices: NDArray[np.float32] | None = None
    exit_dates: NDArray[np.datetime64] | None = None
    limit_up_targets: NDArray[np.int8] | None = None

    @property
    def rows(self) -> int:
        """Number of packed rows."""
        return int(self.labels.shape[0])

    @property
    def positives(self) -> int:
        """Number of positive labels."""
        if self.labels.size == 0:
            return 0
        return int(np.sum(self.labels == 1))

    def labeled(self) -> ModelSplit:
        """Return rows whose profitability label is known for model fitting."""
        known = np.flatnonzero(np.isin(self.labels, (0, 1)))
        return ModelSplit(
            self.name,
            self.signal_dates[known],
            self.ts_codes[known],
            self.features[known],
            self.labels[known],
            None if self.net_returns is None else self.net_returns[known],
            None if self.entry_prices is None else self.entry_prices[known],
            None if self.entry_dates is None else self.entry_dates[known],
            None if self.exit_prices is None else self.exit_prices[known],
            None if self.exit_dates is None else self.exit_dates[known],
            None if self.limit_up_targets is None else self.limit_up_targets[known],
        )

    def date_bounds(self) -> tuple[date | None, date | None]:
        """Return the first and last signal dates, if any."""
        if self.signal_dates.size == 0:
            return None, None
        first = np.datetime64(self.signal_dates[0], "D")
        last = np.datetime64(self.signal_dates[-1], "D")
        return _numpy_date(first), _numpy_date(last)


@dataclass(frozen=True)
class PreparedSplits:
    """Chronological train, early-stop, calibration, and test slices."""

    mode: TrainMode
    train: ModelSplit
    valid: ModelSplit
    probability_calibration: ModelSplit
    calibration: ModelSplit
    test: ModelSplit | None
    schema_fingerprint: str
    history_rows: int


def history_state_path(history_path: Path) -> Path:
    """Return the sidecar state path next to a history CSV."""
    return history_path.with_name("history_dataset.state.json")


def read_history_state(history_path: Path) -> dict[str, object]:
    """Load history state when present; missing files return an empty mapping."""
    path = history_state_path(history_path)
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("history dataset state must be a JSON object")
    return cast(dict[str, object], payload)


def prepare_history_splits(
    history_path: Path,
    *,
    cache_dir: Path,
    mode: TrainMode,
    train_end: date,
    valid_end: date,
    weekly_valid_days: int,
    progress: ProgressCallback | None = None,
    show_progress: bool = True,
    chunk_rows: int = CSV_CHUNK_ROWS,
) -> PreparedSplits:
    """Load labeled history and slice it by signal date.

    Args:
        history_path: ``history_dataset.csv`` produced by ``dataset build``.
        cache_dir: Directory for numpy caches keyed by the dataset fingerprint.
        mode: Research, weekly, or quick split.
        train_end: Inclusive research training cutoff.
        valid_end: Inclusive research validation cutoff.
        weekly_valid_days: Trailing trading days used as validation.
        progress: Optional text logger.
        show_progress: Whether to display a CSV load bar.
        chunk_rows: pandas CSV chunk size, adapted to available RAM.

    Returns:
        Dated splits. Empty valid/test windows are allowed and returned empty.

    Raises:
        FileNotFoundError: If the history CSV is missing.
        ValueError: If the CSV header does not match the feature contract.
    """
    packed = load_packed_history(
        history_path,
        cache_dir=cache_dir,
        progress=progress,
        show_progress=show_progress,
        chunk_rows=chunk_rows,
    )
    if mode == "weekly":
        return _weekly_splits(packed, weekly_valid_days)
    if mode == "quick":
        return _quick_splits(packed, weekly_valid_days)
    return _research_splits(packed, train_end, valid_end)


def prepare_annual_walk_forward_splits(
    packed: PackedHistory,
    target_year: int,
    *,
    phase_days: int = 20,
) -> PreparedSplits:
    """Create one expanding-window annual validation split without future leakage.

    The first three ``phase_days`` blocks in the target year are respectively
    early stopping, probability calibration, and threshold calibration. The
    remaining target-year dates are the untouched acceptance window.
    """
    if phase_days <= 0:
        raise ValueError("phase_days must be positive")
    dates = packed.signal_dates.astype("datetime64[D]")
    unique_dates = np.unique(dates)
    year_dates = unique_dates[
        np.asarray([int(str(value)[:4]) == target_year for value in unique_dates], dtype=bool)
    ]
    if year_dates.size == 0:
        empty = _slice_packed(packed, 0, 0, "empty")
        return PreparedSplits(
            "research",
            empty,
            empty,
            empty,
            empty,
            empty,
            packed.schema_fingerprint,
            packed.source_rows,
        )
    boundaries = [
        int(np.searchsorted(dates, year_dates[min(index, year_dates.size - 1)], side="left"))
        for index in (0, phase_days, phase_days * 2, phase_days * 3)
    ]
    year_end = int(np.searchsorted(dates, year_dates[-1], side="right"))
    if year_dates.size <= phase_days * 3:
        boundaries[-1] = year_end
    train_end, probability_start, calibration_start, test_start = boundaries
    return PreparedSplits(
        "research",
        _slice_packed(packed, 0, train_end, "train"),
        _slice_packed(packed, train_end, probability_start, "valid"),
        _slice_packed(packed, probability_start, calibration_start, "probability_calibration"),
        _slice_packed(packed, calibration_start, test_start, "calibration"),
        _slice_packed(packed, test_start, year_end, "test"),
        packed.schema_fingerprint,
        packed.source_rows,
    )


def load_packed_history(
    history_path: Path,
    *,
    cache_dir: Path,
    progress: ProgressCallback | None = None,
    show_progress: bool = True,
    chunk_rows: int = CSV_CHUNK_ROWS,
) -> PackedHistory:
    """Return packed arrays, rebuilding the cache when the fingerprint changes."""
    if not history_path.is_file():
        raise FileNotFoundError(f"history dataset not found: {history_path}")
    state = read_history_state(history_path)
    packed = _load_cache(cache_dir, history_path, state)
    if packed is not None:
        _emit(progress, f"history cache hit rows={packed.labels.shape[0]}")
        return packed
    _emit(progress, f"loading history csv path={history_path}")
    try:
        packed = _pack_history_csv(
            history_path,
            state,
            cache_dir=cache_dir,
            show_progress=show_progress,
            chunk_rows=max(int(chunk_rows), 1),
        )
    except (OSError, ValueError, MemoryError):
        _clear_cache_files(cache_dir)
        raise
    _emit(progress, f"history packed rows={packed.labels.shape[0]}")
    return packed


def _research_splits(
    packed: PackedHistory,
    train_end: date,
    valid_end: date,
) -> PreparedSplits:
    dates = packed.signal_dates.astype("datetime64[D]")
    train_cut = np.datetime64(train_end, "D")
    valid_cut = np.datetime64(valid_end, "D")
    train_end_idx = int(np.searchsorted(dates, train_cut, side="right"))
    valid_end_idx = int(np.searchsorted(dates, valid_cut, side="right"))
    valid_start_idx = train_end_idx
    valid_dates = np.unique(dates[valid_start_idx:valid_end_idx])
    probability_start = (
        valid_end_idx
        if valid_dates.size == 0
        else int(np.searchsorted(dates, valid_dates[valid_dates.size // 2], side="left"))
    )
    calibration_dates = np.unique(dates[probability_start:valid_end_idx])
    calibration_start = (
        valid_end_idx
        if calibration_dates.size == 0
        else int(
            np.searchsorted(dates, calibration_dates[calibration_dates.size // 2], side="left")
        )
    )
    return PreparedSplits(
        "research",
        _slice_packed(packed, 0, train_end_idx, "train"),
        _slice_packed(packed, valid_start_idx, probability_start, "valid"),
        _slice_packed(packed, probability_start, calibration_start, "probability_calibration"),
        _slice_packed(packed, calibration_start, valid_end_idx, "calibration"),
        _slice_packed(packed, valid_end_idx, int(dates.shape[0]), "test"),
        packed.schema_fingerprint,
        packed.source_rows,
    )


def _weekly_splits(packed: PackedHistory, weekly_valid_days: int) -> PreparedSplits:
    test_idx = _trailing_date_start(packed.signal_dates, weekly_valid_days)
    calibration_idx = _trailing_date_start(packed.signal_dates, weekly_valid_days * 2)
    probability_idx = _trailing_date_start(packed.signal_dates, weekly_valid_days * 3)
    valid_idx = _trailing_date_start(packed.signal_dates, weekly_valid_days * 4)
    n_rows = int(packed.labels.shape[0])
    return PreparedSplits(
        "weekly",
        _slice_packed(packed, 0, valid_idx, "train"),
        _slice_packed(packed, valid_idx, probability_idx, "valid"),
        _slice_packed(packed, probability_idx, calibration_idx, "probability_calibration"),
        _slice_packed(packed, calibration_idx, test_idx, "calibration"),
        _slice_packed(packed, test_idx, n_rows, "test"),
        packed.schema_fingerprint,
        packed.source_rows,
    )


def _quick_splits(packed: PackedHistory, weekly_valid_days: int) -> PreparedSplits:
    start_idx = _trailing_date_start(packed.signal_dates, QUICK_LOOKBACK_DAYS)
    window = PackedHistory(
        packed.signal_dates[start_idx:],
        packed.ts_codes[start_idx:],
        packed.features[start_idx:],
        packed.labels[start_idx:],
        packed.net_returns[start_idx:],
        packed.entry_prices[start_idx:],
        packed.entry_dates[start_idx:],
        packed.exit_prices[start_idx:],
        packed.exit_dates[start_idx:],
        packed.limit_up_targets[start_idx:],
        packed.schema_fingerprint,
        packed.source_rows,
    )
    test_idx = _trailing_date_start(window.signal_dates, weekly_valid_days)
    calibration_idx = _trailing_date_start(window.signal_dates, weekly_valid_days * 2)
    probability_idx = _trailing_date_start(window.signal_dates, weekly_valid_days * 3)
    valid_idx = _trailing_date_start(window.signal_dates, weekly_valid_days * 4)
    n_rows = int(window.labels.shape[0])
    return PreparedSplits(
        "quick",
        _slice_packed(window, 0, valid_idx, "train"),
        _slice_packed(window, valid_idx, probability_idx, "valid"),
        _slice_packed(window, probability_idx, calibration_idx, "probability_calibration"),
        _slice_packed(window, calibration_idx, test_idx, "calibration"),
        _slice_packed(window, test_idx, n_rows, "test"),
        packed.schema_fingerprint,
        packed.source_rows,
    )


def _trailing_date_start(signal_dates: NDArray[np.datetime64], day_count: int) -> int:
    if signal_dates.size == 0 or day_count <= 0:
        return int(signal_dates.shape[0])
    unique = np.unique(signal_dates.astype("datetime64[D]"))
    take = min(int(day_count), int(unique.size) - 1) if unique.size > 1 else 0
    if take <= 0:
        return int(signal_dates.shape[0])
    start = unique[-take]
    return int(np.searchsorted(signal_dates.astype("datetime64[D]"), start, side="left"))


def downsample_train_split(
    split: ModelSplit,
    negative_per_positive: int,
    *,
    seed: int = DOWNSAMPLE_SEED,
) -> ModelSplit:
    """Keep every positive and a per-day sample of negatives.

    Dates must already be sorted. Empty splits and non-positive caps are returned
    unchanged. Valid/test callers must not use this function.
    """
    if split.rows == 0 or negative_per_positive <= 0:
        return split
    dates = split.signal_dates.astype("datetime64[D]")
    labels = split.labels
    selected = np.zeros(split.rows, dtype=np.bool_)
    rng = np.random.default_rng(seed)
    bounds = np.concatenate(([0], np.flatnonzero(dates[1:] != dates[:-1]) + 1, [split.rows]))
    for bound_index in range(int(bounds.shape[0]) - 1):
        start = int(bounds[bound_index])
        stop = int(bounds[bound_index + 1])
        day_labels = labels[start:stop]
        positives = np.flatnonzero(day_labels == 1) + start
        negatives = np.flatnonzero(day_labels == 0) + start
        selected[positives] = True
        cap = int(positives.shape[0] * negative_per_positive)
        if negatives.shape[0] <= cap:
            selected[negatives] = True
        elif cap > 0:
            chosen = rng.choice(negatives, size=cap, replace=False)
            selected[chosen] = True
    index = np.flatnonzero(selected)
    return ModelSplit(
        split.name,
        np.ascontiguousarray(split.signal_dates[index]),
        np.ascontiguousarray(split.ts_codes[index]),
        np.ascontiguousarray(split.features[index]),
        np.ascontiguousarray(split.labels[index]),
        None if split.net_returns is None else np.ascontiguousarray(split.net_returns[index]),
        None if split.entry_prices is None else np.ascontiguousarray(split.entry_prices[index]),
        None if split.entry_dates is None else np.ascontiguousarray(split.entry_dates[index]),
        None if split.exit_prices is None else np.ascontiguousarray(split.exit_prices[index]),
        None if split.exit_dates is None else np.ascontiguousarray(split.exit_dates[index]),
        None
        if split.limit_up_targets is None
        else np.ascontiguousarray(split.limit_up_targets[index]),
    )


def _slice_packed(packed: PackedHistory, start: int, end: int, name: str) -> ModelSplit:
    start_idx = max(start, 0)
    end_idx = max(end, start_idx)
    return ModelSplit(
        name,
        packed.signal_dates[start_idx:end_idx],
        packed.ts_codes[start_idx:end_idx],
        packed.features[start_idx:end_idx],
        packed.labels[start_idx:end_idx],
        packed.net_returns[start_idx:end_idx],
        packed.entry_prices[start_idx:end_idx],
        packed.entry_dates[start_idx:end_idx],
        packed.exit_prices[start_idx:end_idx],
        packed.exit_dates[start_idx:end_idx],
        packed.limit_up_targets[start_idx:end_idx],
    )


def _pack_history_csv(
    history_path: Path,
    state: dict[str, object],
    *,
    cache_dir: Path,
    show_progress: bool,
    chunk_rows: int,
) -> PackedHistory:
    _validate_csv_header(history_path)
    expected_rows = _positive_int(state.get("total_rows"))
    if expected_rows is None:
        expected_rows = _count_csv_data_rows(history_path)
    n_features = len(FEATURE_COLUMNS)
    cache_dir.mkdir(parents=True, exist_ok=True)
    paths = _cache_paths(cache_dir)
    capacity = max(expected_rows, 0)
    if capacity == 0:
        empty = PackedHistory(
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=CODE_DTYPE),
            np.empty((0, n_features), dtype=np.float32),
            np.empty(0, dtype=np.int8),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=np.int8),
            _fingerprint(state),
            _source_rows(state, 0),
        )
        np.save(paths["signal_dates"], empty.signal_dates)
        np.save(paths["ts_codes"], empty.ts_codes)
        np.save(paths["features"], empty.features)
        np.save(paths["labels"], empty.labels)
        np.save(paths["net_returns"], empty.net_returns)
        np.save(paths["entry_prices"], empty.entry_prices)
        np.save(paths["entry_dates"], empty.entry_dates)
        np.save(paths["exit_prices"], empty.exit_prices)
        np.save(paths["exit_dates"], empty.exit_dates)
        np.save(paths["limit_up_targets"], empty.limit_up_targets)
        _write_manifest(paths["manifest"], history_path, state, 0)
        return empty
    dates_mm = _open_memmap(paths["signal_dates"], "w+", "datetime64[D]", (capacity,))
    codes_mm = _open_memmap(paths["ts_codes"], "w+", CODE_DTYPE, (capacity,))
    features_mm = _open_memmap(paths["features"], "w+", np.float32, (capacity, n_features))
    labels_mm = _open_memmap(paths["labels"], "w+", np.int8, (capacity,))
    returns_mm = _open_memmap(paths["net_returns"], "w+", np.float32, (capacity,))
    entry_mm = _open_memmap(paths["entry_prices"], "w+", np.float32, (capacity,))
    entry_dates_mm = _open_memmap(paths["entry_dates"], "w+", "datetime64[D]", (capacity,))
    exit_mm = _open_memmap(paths["exit_prices"], "w+", np.float32, (capacity,))
    exit_dates_mm = _open_memmap(paths["exit_dates"], "w+", "datetime64[D]", (capacity,))
    limits_mm = _open_memmap(paths["limit_up_targets"], "w+", np.int8, (capacity,))
    offset = 0
    try:
        for chunk in _csv_chunks(history_path, expected_rows, show_progress, chunk_rows):
            (
                dates,
                codes,
                features,
                labels,
                returns,
                entries,
                entries_dates,
                exits,
                exit_dates,
                limits,
            ) = _labeled_chunk_arrays(chunk)
            n_rows = int(labels.shape[0])
            if n_rows == 0:
                continue
            end = offset + n_rows
            if end > capacity:
                raise ValueError("packed history exceeded allocated rows")
            dates_mm[offset:end] = dates
            codes_mm[offset:end] = codes
            features_mm[offset:end] = features
            labels_mm[offset:end] = labels
            returns_mm[offset:end] = returns
            entry_mm[offset:end] = entries
            entry_dates_mm[offset:end] = entries_dates
            exit_mm[offset:end] = exits
            exit_dates_mm[offset:end] = exit_dates
            limits_mm[offset:end] = limits
            offset = end
    finally:
        _flush_memmap(dates_mm)
        _flush_memmap(codes_mm)
        _flush_memmap(features_mm)
        _flush_memmap(labels_mm)
        _flush_memmap(returns_mm)
        _flush_memmap(entry_mm)
        _flush_memmap(entry_dates_mm)
        _flush_memmap(exit_mm)
        _flush_memmap(exit_dates_mm)
        _flush_memmap(limits_mm)
        _close_memmap(dates_mm)
        _close_memmap(codes_mm)
        _close_memmap(features_mm)
        _close_memmap(labels_mm)
        _close_memmap(returns_mm)
        _close_memmap(entry_mm)
        _close_memmap(entry_dates_mm)
        _close_memmap(exit_mm)
        _close_memmap(exit_dates_mm)
        _close_memmap(limits_mm)
    packed_rows = offset
    _sort_cache_if_needed(paths, packed_rows, n_features)
    _write_manifest(paths["manifest"], history_path, state, packed_rows)
    return _load_cache_arrays(
        paths,
        packed_rows,
        _fingerprint(state),
        _source_rows(state, packed_rows),
    )


def _labeled_chunk_arrays(
    chunk: pd.DataFrame,
) -> tuple[
    NDArray[np.datetime64],
    NDArray[np.bytes_],
    NDArray[np.float32],
    NDArray[np.datetime64],
    NDArray[np.float32],
    NDArray[np.float32],
    NDArray[np.datetime64],
    NDArray[np.int8],
    NDArray[np.float32],
    NDArray[np.int8],
]:
    dates = pd.to_datetime(chunk["signal_date"], errors="coerce").to_numpy(dtype="datetime64[D]")
    codes = chunk["ts_code"].astype("string").fillna("").to_numpy(dtype=CODE_DTYPE)
    values = chunk.loc[:, list(FEATURE_COLUMNS)].to_numpy(dtype=np.float32, copy=True)
    # LightGBM 把非有限值当缺失；训练侧不改原始 CSV，只避免 inf 把直方图打爆。
    features = np.ascontiguousarray(np.where(np.isfinite(values), values, np.nan), dtype=np.float32)
    profit_values = pd.to_numeric(chunk[PROFIT_TARGET_COLUMN], errors="coerce").to_numpy(
        dtype=np.float32
    )
    valid_rows = ~np.isnat(dates) & (codes != b"")
    if not np.any(valid_rows):
        return (
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=CODE_DTYPE),
            np.empty((0, len(FEATURE_COLUMNS)), dtype=np.float32),
            np.empty(0, dtype=np.int8),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype=np.float32),
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype=np.int8),
        )
    labels = np.full(profit_values.shape, -1, dtype=np.int8)
    known_profit = np.isfinite(profit_values) & np.isin(profit_values, (0.0, 1.0))
    labels[known_profit] = profit_values[known_profit].astype(np.int8)
    returns = pd.to_numeric(chunk[NET_RETURN_COLUMN], errors="coerce").to_numpy(dtype=np.float32)
    entries = pd.to_numeric(chunk[ENTRY_OPEN_COLUMN], errors="coerce").to_numpy(dtype=np.float32)
    entry_dates = pd.to_datetime(chunk[ENTRY_DATE_COLUMN], errors="coerce").to_numpy(
        dtype="datetime64[D]"
    )
    exits = pd.to_numeric(chunk[EXIT_OPEN_COLUMN], errors="coerce").to_numpy(dtype=np.float32)
    exit_dates = pd.to_datetime(chunk[EXIT_DATE_COLUMN], errors="coerce").to_numpy(
        dtype="datetime64[D]"
    )
    limit_values = pd.to_numeric(chunk[TARGET_COLUMN], errors="coerce").to_numpy(dtype=np.float32)
    limit_targets = np.full(limit_values.shape, -1, dtype=np.int8)
    known_limit = np.isfinite(limit_values) & np.isin(limit_values, (0.0, 1.0))
    limit_targets[known_limit] = limit_values[known_limit].astype(np.int8)
    return (
        dates[valid_rows],
        codes[valid_rows],
        features[valid_rows],
        labels[valid_rows],
        returns[valid_rows],
        entries[valid_rows],
        entry_dates[valid_rows],
        exits[valid_rows],
        exit_dates[valid_rows],
        limit_targets[valid_rows],
    )


def _csv_chunks(
    history_path: Path,
    expected_rows: int | None,
    show_progress: bool,
    chunk_rows: int,
) -> Iterator[pd.DataFrame]:
    reader = pd.read_csv(
        history_path,
        usecols=list(DATASET_COLUMNS),
        dtype=_csv_dtypes(),
        na_values=[""],
        keep_default_na=True,
        chunksize=chunk_rows,
        low_memory=False,
    )
    total = None if expected_rows is None else int(np.ceil(expected_rows / chunk_rows))
    if show_progress:
        yield from tqdm(reader, total=total, desc="Loading history dataset")
        return
    yield from reader


def _csv_dtypes() -> dict[str, str]:
    dtypes = dict.fromkeys(FEATURE_COLUMNS, "float32")
    dtypes["signal_date"] = "string"
    dtypes["ts_code"] = "string"
    dtypes[TARGET_COLUMN] = "float32"
    dtypes[NET_RETURN_COLUMN] = "float32"
    dtypes[ENTRY_OPEN_COLUMN] = "float32"
    dtypes[ENTRY_DATE_COLUMN] = "string"
    dtypes[EXIT_OPEN_COLUMN] = "float32"
    dtypes[EXIT_DATE_COLUMN] = "string"
    dtypes[PROFIT_TARGET_COLUMN] = "float32"
    return dtypes


def _validate_csv_header(path: Path) -> None:
    with path.open("r", encoding="utf-8", newline="") as stream:
        header = stream.readline().strip().split(",")
    if tuple(header) != DATASET_COLUMNS:
        raise ValueError("history dataset columns do not match the feature registry")


def _cache_paths(cache_dir: Path) -> dict[str, Path]:
    return {
        "manifest": cache_dir / "manifest.json",
        "signal_dates": cache_dir / "signal_dates.npy",
        "ts_codes": cache_dir / "ts_codes.npy",
        "features": cache_dir / "features.npy",
        "labels": cache_dir / "labels.npy",
        "net_returns": cache_dir / "net_returns.npy",
        "entry_prices": cache_dir / "entry_prices.npy",
        "entry_dates": cache_dir / "entry_dates.npy",
        "exit_prices": cache_dir / "exit_prices.npy",
        "exit_dates": cache_dir / "exit_dates.npy",
        "limit_up_targets": cache_dir / "limit_up_targets.npy",
    }


def _load_cache(
    cache_dir: Path,
    history_path: Path,
    state: dict[str, object],
) -> PackedHistory | None:
    paths = _cache_paths(cache_dir)
    if any(not path.is_file() for path in paths.values()):
        return None
    manifest = json.loads(paths["manifest"].read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        return None
    if not _cache_matches(manifest, history_path, state):
        return None
    packed_rows = _positive_int(manifest.get("packed_rows"))
    if packed_rows is None:
        return None
    return _load_cache_arrays(
        paths,
        packed_rows,
        _fingerprint(state),
        _source_rows(state, packed_rows),
    )


def _load_cache_arrays(
    paths: dict[str, Path],
    packed_rows: int,
    fingerprint: str,
    source_rows: int,
) -> PackedHistory:
    dates = np.load(paths["signal_dates"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    codes = np.load(paths["ts_codes"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    features = np.load(paths["features"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    labels = np.load(paths["labels"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    returns = np.load(paths["net_returns"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    entries = np.load(paths["entry_prices"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    entry_dates = np.load(paths["entry_dates"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    exits = np.load(paths["exit_prices"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    exit_dates = np.load(paths["exit_dates"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    limits = np.load(paths["limit_up_targets"], mmap_mode="r", allow_pickle=False)[:packed_rows]
    packed_codes = codes if codes.dtype.kind == "S" else codes.astype(CODE_DTYPE)
    return PackedHistory(
        dates.astype("datetime64[D]", copy=False),
        packed_codes.astype(CODE_DTYPE, copy=False),
        features.astype(np.float32, copy=False),
        labels.astype(np.int8, copy=False),
        returns.astype(np.float32, copy=False),
        entries.astype(np.float32, copy=False),
        entry_dates.astype("datetime64[D]", copy=False),
        exits.astype(np.float32, copy=False),
        exit_dates.astype("datetime64[D]", copy=False),
        limits.astype(np.int8, copy=False),
        fingerprint,
        source_rows,
    )


def _write_manifest(
    path: Path,
    history_path: Path,
    state: dict[str, object],
    packed_rows: int,
) -> None:
    manifest = {
        "schema_fingerprint": _fingerprint(state),
        "total_rows": _source_rows(state, packed_rows),
        "file_size": history_path.stat().st_size,
        "feature_columns": list(FEATURE_COLUMNS),
        "packed_rows": packed_rows,
    }
    path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def _sort_cache_if_needed(
    paths: dict[str, Path],
    packed_rows: int,
    n_features: int,
) -> None:
    if packed_rows <= 1:
        return
    dates = np.load(paths["signal_dates"], mmap_mode="r", allow_pickle=False)
    prefix = dates[:packed_rows]
    if not np.any(prefix[1:] < prefix[:-1]):
        _close_memmap(dates)
        return
    order = np.argsort(prefix, kind="mergesort")
    _close_memmap(dates)
    _reorder_memmap(paths["signal_dates"], order, "datetime64[D]", None, packed_rows)
    _reorder_memmap(paths["ts_codes"], order, CODE_DTYPE, None, packed_rows)
    _reorder_memmap(paths["features"], order, np.float32, (n_features,), packed_rows)
    _reorder_memmap(paths["labels"], order, np.int8, None, packed_rows)
    _reorder_memmap(paths["net_returns"], order, np.float32, None, packed_rows)
    _reorder_memmap(paths["entry_prices"], order, np.float32, None, packed_rows)
    _reorder_memmap(paths["entry_dates"], order, "datetime64[D]", None, packed_rows)
    _reorder_memmap(paths["exit_prices"], order, np.float32, None, packed_rows)
    _reorder_memmap(paths["exit_dates"], order, "datetime64[D]", None, packed_rows)
    _reorder_memmap(paths["limit_up_targets"], order, np.int8, None, packed_rows)


def _reorder_memmap(
    path: Path,
    order: NDArray[np.intp],
    dtype: object,
    extra_shape: tuple[int, ...] | None,
    packed_rows: int,
) -> None:
    source = np.load(path, mmap_mode="r", allow_pickle=False)
    temporary = path.with_name(f".{path.name}.sorted.npy")
    shape: tuple[int, ...] = (packed_rows,) if extra_shape is None else (packed_rows, *extra_shape)
    dest = _open_memmap(temporary, "w+", dtype, shape)
    step = 100_000
    try:
        for start in range(0, packed_rows, step):
            stop = min(start + step, packed_rows)
            dest[start:stop] = source[order[start:stop]]
        _flush_memmap(dest)
    finally:
        _close_memmap(source)
        _close_memmap(dest)
    os.replace(temporary, path)


def _clear_cache_files(cache_dir: Path) -> None:
    if not cache_dir.is_dir():
        return
    for path in _cache_paths(cache_dir).values():
        path.unlink(missing_ok=True)


def _count_csv_data_rows(path: Path) -> int:
    with path.open("rb") as stream:
        if not stream.readline():
            return 0
        return sum(1 for line in stream if line.strip())


def codes_as_text(codes: NDArray[Any]) -> NDArray[np.str_]:
    """Decode packed stock codes just before ranking or export."""
    return np.ascontiguousarray(codes.astype("U16"))


def _close_memmap(array: NDArray[Any]) -> None:
    mmap = getattr(array, "_mmap", None)
    if mmap is not None:
        mmap.close()


def _flush_memmap(array: NDArray[Any]) -> None:
    flush = getattr(array, "flush", None)
    if callable(flush):
        flush()


def _open_memmap(path: Path, mode: str, dtype: object, shape: tuple[int, ...]) -> NDArray[Any]:
    # numpy.lib.format.open_memmap 没有类型存根。
    opened = np.lib.format.open_memmap(  # type: ignore[no-untyped-call]
        path,
        mode=mode,
        dtype=dtype,
        shape=shape,
    )
    return cast(NDArray[Any], opened)


def _cache_matches(
    manifest: dict[str, object],
    history_path: Path,
    state: dict[str, object],
) -> bool:
    fingerprint = _fingerprint(state)
    if fingerprint and manifest.get("schema_fingerprint") != fingerprint:
        return False
    expected_rows = _positive_int(state.get("total_rows"))
    if expected_rows is not None and manifest.get("total_rows") != expected_rows:
        return False
    expected_size = _positive_int(state.get("file_size"))
    if expected_size is None:
        expected_size = history_path.stat().st_size
    if manifest.get("file_size") != expected_size:
        return False
    columns = manifest.get("feature_columns")
    return columns == list(FEATURE_COLUMNS)


def _fingerprint(state: dict[str, object]) -> str:
    value = state.get("schema_fingerprint")
    return value if isinstance(value, str) else ""


def _source_rows(state: dict[str, object], packed_rows: int) -> int:
    value = _positive_int(state.get("total_rows"))
    return packed_rows if value is None else value


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def _numpy_date(value: np.datetime64) -> date:
    return date.fromisoformat(str(value))


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)
