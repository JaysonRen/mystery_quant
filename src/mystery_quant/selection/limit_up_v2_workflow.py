"""Build the isolated memmap-backed limit_up_v2 dataset contract."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
from typing import Final
from uuid import uuid4

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.constants import STOCK_DAILY_DATASET, STOCK_LIMIT_DATASET
from mystery_quant.data.repository import DataRepository
from mystery_quant.selection.limit_up_dataset import LimitUpDatasetBuilder
from mystery_quant.selection.limit_up_v2_analysis import analyze_store
from mystery_quant.selection.limit_up_v2_contract import (
    BASE_FEATURE_COLUMNS,
    DATASET_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_VERSION,
    EXTRA_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    LABEL_COLUMN,
    LABEL_STATUS_CODES,
    REPORT_FILENAME,
    write_dataset_csv,
)
from mystery_quant.selection.limit_up_v2_features import write_extension_features
from mystery_quant.selection.limit_up_v2_labels import attach_t1_effective_target
from mystery_quant.selection.limit_up_v2_store import (
    EXTRA_FEATURES_FILENAME,
    LABEL_STATUS_FILENAME,
    LABELS_FILENAME,
    MANIFEST_FILENAME,
    TAIL_CODES_FILENAME,
    TAIL_DATES_FILENAME,
    TAIL_FEATURES_FILENAME,
    CompositeFeatureSource,
    SharedFeatureCache,
    build_manifest,
    dataset_fingerprint,
    save_array,
    write_manifest,
)

STATE_FILENAME: Final[str] = "history_dataset.state.json"
FEATURE_REGISTRY_FILENAME: Final[str] = "feature_registry.json"
LABEL_BATCH_DATES: Final[int] = 40
REPORT_CHUNK_ROWS: Final[int] = 250_000


def build_dataset(
    repository: DataRepository,
    output_dir: Path,
    *,
    batch_size: int,
    shared_cache_dir: Path,
) -> dict[str, object]:
    """Build v2 labels and extensions while reusing the v1 base cache read-only."""
    trading_dates = repository.get_trading_dates()
    if len(trading_dates) < 2:
        raise ValueError("at least two trading dates are required for v2")
    latest_labeled_date = trading_dates[-2]
    shared = SharedFeatureCache.load(
        shared_cache_dir,
        max_date=np.datetime64(latest_labeled_date, "D"),
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    staging_dir = output_dir / f".limit-up-v2-build-{uuid4().hex}"
    staging_dir.mkdir()
    try:
        state = _build_staged_dataset(
            repository,
            staging_dir,
            trading_dates,
            shared,
            batch_size=batch_size,
        )
        _install_staged_dataset(staging_dir, output_dir)
        return state
    except (OSError, ValueError, MemoryError):
        _remove_flat_directory(staging_dir)
        raise


def _build_staged_dataset(
    repository: DataRepository,
    staging_dir: Path,
    trading_dates: tuple[date, ...],
    shared: SharedFeatureCache,
    *,
    batch_size: int,
) -> dict[str, object]:
    latest_date = trading_dates[-1]
    latest_labeled_date = trading_dates[-2]
    builder = LimitUpDatasetBuilder(repository, batch_size=batch_size)
    tail_frame, daily_frame = _build_tail_and_daily(
        builder, trading_dates, shared, batch_size=batch_size
    )
    tail_dates, tail_codes, tail_features = _base_arrays(tail_frame)
    daily_dates, daily_codes, daily_features = _base_arrays(daily_frame)
    save_array(staging_dir / TAIL_DATES_FILENAME, tail_dates)
    save_array(staging_dir / TAIL_CODES_FILENAME, tail_codes)
    save_array(staging_dir / TAIL_FEATURES_FILENAME, tail_features)
    source = CompositeFeatureSource(
        shared,
        tail_dates,
        tail_codes,
        tail_features,
        daily_dates,
        daily_codes,
        daily_features,
    )
    missing_counts = write_extension_features(source, staging_dir / EXTRA_FEATURES_FILENAME)
    labels, label_status = _build_labels(repository, source, trading_dates)
    save_array(staging_dir / LABELS_FILENAME, labels)
    save_array(staging_dir / LABEL_STATUS_FILENAME, label_status)
    extra = np.load(staging_dir / EXTRA_FEATURES_FILENAME, mmap_mode="r", allow_pickle=False)
    daily_extra = np.asarray(extra[source.history_rows : source.rows], dtype=np.float32)
    _write_daily(daily_frame, daily_extra, staging_dir / "daily.csv")
    fingerprint = dataset_fingerprint(shared, tail_dates, tail_codes, labels)
    manifest = build_manifest(
        shared,
        tail_rows=len(tail_dates),
        history_rows=source.history_rows,
        daily_rows=source.daily_rows,
        labels=labels,
        fingerprint=fingerprint,
        latest_date=latest_date.isoformat(),
        latest_labeled_date=latest_labeled_date.isoformat(),
    )
    write_manifest(staging_dir / MANIFEST_FILENAME, manifest)
    report = _build_report(
        source,
        labels,
        label_status,
        missing_counts,
        latest_date=latest_date,
        latest_labeled_date=latest_labeled_date,
    )
    write_manifest(staging_dir / REPORT_FILENAME, report)
    write_manifest(staging_dir / FEATURE_REGISTRY_FILENAME, _feature_registry())
    analysis = analyze_store(staging_dir)
    state = {
        **manifest,
        "total_rows": source.history_rows,
        "positives": int((labels == 1).sum()),
        "label_coverage": float(np.isin(labels, (0, 1)).mean()),
        "analysis_status": "complete",
        "selected_features": len(analysis.selected_features),
    }
    write_manifest(staging_dir / STATE_FILENAME, state)
    return state


def _build_tail_and_daily(
    builder: LimitUpDatasetBuilder,
    trading_dates: tuple[date, ...],
    shared: SharedFeatureCache,
    *,
    batch_size: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    shared_last = pd.Timestamp(shared.signal_dates[-1]).date()
    history_dates = tuple(
        value for value in trading_dates[:-1] if shared_last < value <= trading_dates[-2]
    )
    frames: list[pd.DataFrame] = []
    history_tail: dict[str, pd.DataFrame] | None = None
    for start in range(0, len(history_dates), batch_size):
        batch_dates = history_dates[start : start + batch_size]
        built = builder.build_batch(
            batch_dates,
            trading_dates,
            include_labels=False,
            history_tail=history_tail,
        )
        history_tail = built.history_tail
        if not built.frame.empty:
            frames.append(_base_frame(built.frame))
    tail = pd.concat(frames, ignore_index=True) if frames else _empty_base_frame()
    daily_built = builder.build_batch(
        (trading_dates[-1],),
        trading_dates,
        include_labels=False,
        history_tail=history_tail,
    )
    daily = _base_frame(daily_built.frame)
    return tail, daily


def _base_frame(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ["signal_date", "ts_code", "signal_close", *BASE_FEATURE_COLUMNS]
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"point-in-time base frame missing columns: {missing}")
    result = frame.loc[:, columns].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce")
    result = result.dropna(subset=["signal_date", "ts_code"])
    result = result.sort_values(["signal_date", "ts_code"], kind="mergesort").reset_index(drop=True)
    if result.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("point-in-time base frame contains duplicate keys")
    return result


def _empty_base_frame() -> pd.DataFrame:
    return pd.DataFrame(columns=["signal_date", "ts_code", "signal_close", *BASE_FEATURE_COLUMNS])


def _base_arrays(
    frame: pd.DataFrame,
) -> tuple[NDArray[np.datetime64], NDArray[np.bytes_], NDArray[np.float32]]:
    if frame.empty:
        return (
            np.empty(0, dtype="datetime64[D]"),
            np.empty(0, dtype="S12"),
            np.empty((0, len(BASE_FEATURE_COLUMNS)), dtype=np.float32),
        )
    dates = pd.to_datetime(frame["signal_date"]).to_numpy(dtype="datetime64[D]")
    codes = np.asarray(frame["ts_code"].astype(str), dtype="S12")
    features = frame.loc[:, list(BASE_FEATURE_COLUMNS)].to_numpy(dtype=np.float32)
    return dates, codes, features


def _build_labels(
    repository: DataRepository,
    source: CompositeFeatureSource,
    trading_dates: tuple[date, ...],
) -> tuple[NDArray[np.int8], NDArray[np.uint8]]:
    labels = np.full(source.history_rows, -1, dtype=np.int8)
    statuses = np.full(
        source.history_rows,
        LABEL_STATUS_CODES["missing_next_session"],
        dtype=np.uint8,
    )
    history_dates = source.dates(0, source.history_rows).astype("datetime64[D]", copy=False)
    unique_dates = np.unique(history_dates)
    calendar_lookup = {
        np.datetime64(value, "D"): index for index, value in enumerate(trading_dates)
    }
    for offset in range(0, len(unique_dates), LABEL_BATCH_DATES):
        signal_batch = unique_dates[offset : offset + LABEL_BATCH_DATES]
        start = int(np.searchsorted(history_dates, signal_batch[0], side="left"))
        stop = int(np.searchsorted(history_dates, signal_batch[-1], side="right"))
        last_index = calendar_lookup.get(signal_batch[-1])
        if last_index is None or last_index + 1 >= len(trading_dates):
            continue
        query_start = pd.Timestamp(signal_batch[0]).date()
        query_end = trading_dates[last_index + 1]
        candidates = pd.DataFrame(
            {
                "trade_date": pd.to_datetime(history_dates[start:stop]),
                "ts_code": np.char.decode(source.codes(start, stop).astype("S12"), "ascii"),
            }
        )
        daily = repository.get_raw(STOCK_DAILY_DATASET, query_start, query_end)
        limits = repository.get_raw(STOCK_LIMIT_DATASET, query_start, query_end)
        attached = attach_t1_effective_target(candidates, daily, limits, trading_dates)
        attached_dates = pd.to_datetime(attached["trade_date"]).to_numpy(dtype="datetime64[D]")
        attached_codes = np.asarray(attached["ts_code"].astype(str), dtype="S12")
        if not np.array_equal(attached_dates, history_dates[start:stop]) or not np.array_equal(
            attached_codes, source.codes(start, stop)
        ):
            raise ValueError("v2 label rows do not align with ordered feature keys")
        labels[start:stop] = (
            pd.to_numeric(attached[LABEL_COLUMN], errors="coerce")
            .fillna(-1)
            .to_numpy(dtype=np.int8)
        )
        encoded = attached["_label_status"].map(LABEL_STATUS_CODES)
        if encoded.isna().any():
            raise ValueError("v2 label builder returned an unknown status")
        statuses[start:stop] = encoded.to_numpy(dtype=np.uint8)
    return labels, statuses


def _write_daily(
    daily_frame: pd.DataFrame,
    extra: NDArray[np.float32],
    output_path: Path,
) -> None:
    if len(daily_frame) != len(extra):
        raise ValueError("daily extension rows do not align with base rows")
    result = daily_frame.copy()
    result[LABEL_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
    for index, column in enumerate(EXTRA_FEATURE_COLUMNS):
        result[column] = extra[:, index]
    write_dataset_csv(result.loc[:, list(DATASET_COLUMNS)], output_path)


def _build_report(
    source: CompositeFeatureSource,
    labels: NDArray[np.int8],
    statuses: NDArray[np.uint8],
    missing_counts: dict[str, int],
    *,
    latest_date: date,
    latest_labeled_date: date,
) -> dict[str, object]:
    known = np.isin(labels, (0, 1))
    by_year: defaultdict[str, Counter[str]] = defaultdict(Counter)
    by_board: defaultdict[str, Counter[str]] = defaultdict(Counter)
    for start in range(0, source.history_rows, REPORT_CHUNK_ROWS):
        stop = min(start + REPORT_CHUNK_ROWS, source.history_rows)
        dates = source.dates(start, stop).astype("datetime64[Y]").astype(np.int64) + 1970
        codes = np.char.decode(source.codes(start, stop).astype("S12"), "ascii")
        chunk_labels = labels[start:stop]
        chunk_known = np.isin(chunk_labels, (0, 1))
        for year in np.unique(dates):
            mask = dates == year
            by_year[str(int(year))].update(
                rows=int(mask.sum()),
                labeled=int((mask & chunk_known).sum()),
                positives=int((mask & (chunk_labels == 1)).sum()),
            )
        boards = np.where(
            np.char.startswith(codes, "30"),
            "chinext",
            np.where(np.char.startswith(codes, "68"), "star", "main"),
        )
        for board in ("main", "chinext", "star"):
            mask = boards == board
            by_board[board].update(
                rows=int(mask.sum()),
                labeled=int((mask & chunk_known).sum()),
                positives=int((mask & (chunk_labels == 1)).sum()),
            )
    reverse_status = {value: key for key, value in LABEL_STATUS_CODES.items()}
    status_counts = np.bincount(statuses, minlength=len(LABEL_STATUS_CODES))
    total_feature_rows = max(source.rows, 1)
    return {
        "dataset_version": DATASET_VERSION,
        "contract_revision": DATASET_CONTRACT_REVISION,
        "history_rows": source.history_rows,
        "daily_rows": source.daily_rows,
        "labeled_rows": int(known.sum()),
        "unknown_rows": int((~known).sum()),
        "label_coverage": float(known.mean()),
        "positives": int((labels == 1).sum()),
        "positive_rate": float(labels[known].mean()) if bool(known.any()) else 0.0,
        "latest_date": latest_date.isoformat(),
        "latest_labeled_date": latest_labeled_date.isoformat(),
        "unknown_reasons": {
            reverse_status[index]: int(count)
            for index, count in enumerate(status_counts)
            if count and reverse_status[index] != "known"
        },
        "by_year": _rates(by_year),
        "by_board": _rates(by_board),
        "feature_missing_rates": {
            column: count / total_feature_rows for column, count in missing_counts.items()
        },
        "constant_features": [],
        "duplicate_features": [],
        "correlation_clusters": [],
        "selected_features": list(FEATURE_COLUMNS),
        "static_analysis_status": "pending model analyze-v2",
    }


def _rates(groups: defaultdict[str, Counter[str]]) -> dict[str, dict[str, float | int]]:
    result: dict[str, dict[str, float | int]] = {}
    for name, counts in groups.items():
        labeled = int(counts["labeled"])
        positives = int(counts["positives"])
        result[name] = {
            "rows": int(counts["rows"]),
            "labeled_rows": labeled,
            "positives": positives,
            "positive_rate": positives / labeled if labeled else 0.0,
        }
    return result


def _feature_registry() -> dict[str, object]:
    extension = set(EXTRA_FEATURE_COLUMNS)
    return {
        "dataset_version": DATASET_VERSION,
        "contract_revision": DATASET_CONTRACT_REVISION,
        "columns": [
            {
                "name": column,
                "role": "feature",
                "source": "v2_extension" if column in extension else "shared_point_in_time",
            }
            for column in FEATURE_COLUMNS
        ],
        "label": {"name": LABEL_COLUMN, "role": "label", "source": "raw_t_plus_1"},
        "keys": ["signal_date", "ts_code"],
    }


def _install_staged_dataset(staging_dir: Path, output_dir: Path) -> None:
    backup_dir = output_dir / f".limit-up-v2-previous-{uuid4().hex}"
    backup_dir.mkdir()
    sources = sorted(
        (path for path in staging_dir.iterdir() if path.is_file()),
        key=lambda path: (path.name == MANIFEST_FILENAME, path.name),
    )
    installed: list[Path] = []
    backed_up: list[Path] = []
    try:
        for source in sources:
            destination = output_dir / source.name
            if destination.exists():
                backup = backup_dir / source.name
                destination.replace(backup)
                backed_up.append(backup)
            source.replace(destination)
            installed.append(destination)
    except OSError:
        for destination in reversed(installed):
            if destination.exists():
                destination.replace(staging_dir / destination.name)
        for backup in backed_up:
            if backup.exists():
                backup.replace(output_dir / backup.name)
        _remove_flat_directory(backup_dir)
        raise
    _remove_flat_directory(backup_dir)
    staging_dir.rmdir()


def _remove_flat_directory(path: Path) -> None:
    if not path.exists():
        return
    for child in path.iterdir():
        if child.is_file():
            child.unlink(missing_ok=True)
    path.rmdir()
