"""Chunked CSV preparation for file-backed LightGBM datasets."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final, cast

import pandas as pd

from mystery_quant.dataset.artifacts import DatasetArtifactPaths
from mystery_quant.model.contract import INNER_FOLDS, INNER_VALIDATION_DAYS
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, LABEL_COLUMNS

_CHUNK_SIZE: Final[int] = 100_000
_MODEL_COLUMNS: Final[tuple[str, ...]] = ("target_relevance", *FEATURE_COLUMNS)
_VALIDATION_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    *FEATURE_COLUMNS,
    *LABEL_COLUMNS,
)


class ModelDataError(ValueError):
    """Raised when dataset artifacts cannot form the fixed temporal split."""


@dataclass(frozen=True)
class PreparedModelData:
    """File-backed train/validation data and their ranking groups."""

    train_path: Path
    validation_path: Path
    validation_rows_path: Path
    train_groups: tuple[int, ...]
    validation_groups: tuple[int, ...]
    training_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]

    def read_validation_rows(self) -> pd.DataFrame:
        """Read the bounded 60-day validation frame."""
        return pd.read_csv(self.validation_rows_path)


@dataclass(frozen=True)
class TemporalFold:
    """One expanding temporal fold over the pre-outer training dates."""

    fold_id: str
    train_group_start: int
    train_group_end: int
    validation_group_start: int
    validation_group_end: int
    training_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]
    train_groups: tuple[int, ...]
    validation_groups: tuple[int, ...]
    validation_rows_path: Path


def prepare_model_data(
    dataset_paths: DatasetArtifactPaths,
    state: dict[str, object],
    cache_root: Path,
) -> PreparedModelData:
    """Prepare or reuse deterministic file-backed data for one dataset fingerprint."""
    usable_dates = _usable_dates(state)
    if len(usable_dates) < 61:
        raise ModelDataError("at least 61 usable labelled trading dates are required")
    training_dates = usable_dates[:-60]
    validation_dates = usable_dates[-60:]
    dataset_fingerprint = state.get("dataset_fingerprint")
    if not isinstance(dataset_fingerprint, str) or not dataset_fingerprint:
        raise ModelDataError("dataset fingerprint is missing")

    cache_dir = cache_root / dataset_fingerprint
    metadata_path = cache_dir / "metadata.json"
    cached = _load_cached(metadata_path, training_dates, validation_dates)
    if cached is not None:
        return cached

    cache_root.mkdir(parents=True, exist_ok=True)
    build_dir = Path(tempfile.mkdtemp(prefix=".model-data-", dir=cache_root))
    try:
        prepared = _write_cache(
            dataset_paths.history,
            build_dir,
            training_dates,
            validation_dates,
        )
        _write_metadata(build_dir / "metadata.json", prepared)
        if cache_dir.exists():
            shutil.rmtree(cache_dir)
        os.replace(build_dir, cache_dir)
    except Exception:
        shutil.rmtree(build_dir, ignore_errors=True)
        raise
    return _prepared_from_metadata(cache_dir, json.loads(metadata_path.read_text(encoding="utf-8")))


def prepare_model_date_split(
    history_path: Path,
    root: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
    *,
    chunk_size: int = _CHUNK_SIZE,
    progress_callback: Callable[[int], None] | None = None,
) -> PreparedModelData:
    """Prepare one explicit temporal split from a history CSV.

    Args:
        history_path: Stable, date-sorted history CSV.
        root: Empty working directory for file-backed model inputs.
        training_dates: Dates strictly before the validation window.
        validation_dates: Contiguous validation dates following training.
        chunk_size: Maximum CSV rows parsed per chunk.
        progress_callback: Optional callback receiving cumulative scanned rows.

    Returns:
        File-backed inputs and variable daily ranking groups.

    Raises:
        ModelDataError: If dates, rows, or chunk settings are invalid.
    """
    if chunk_size <= 0:
        raise ModelDataError("model CSV chunk size must be positive")
    if not training_dates or not validation_dates:
        raise ModelDataError("model split dates must not be empty")
    combined = (*training_dates, *validation_dates)
    if combined != tuple(sorted(set(combined))):
        raise ModelDataError("model split dates must be unique and ordered")
    root.mkdir(parents=True, exist_ok=True)
    return _write_cache(
        history_path,
        root,
        training_dates,
        validation_dates,
        chunk_size=chunk_size,
        stop_after_date=validation_dates[-1],
        progress_callback=progress_callback,
    )


def prepare_temporal_folds(
    dataset_paths: DatasetArtifactPaths,
    prepared: PreparedModelData,
) -> tuple[TemporalFold, ...]:
    """Create three expanding inner folds and their bounded evaluation rows."""
    required_validation_dates = INNER_FOLDS * INNER_VALIDATION_DAYS
    if len(prepared.training_dates) <= required_validation_dates:
        raise ModelDataError(
            f"optimization requires more than {required_validation_dates} pre-outer dates"
        )

    first_validation = len(prepared.training_dates) - required_validation_dates
    specifications: list[tuple[str, int, int]] = []
    for index in range(INNER_FOLDS):
        validation_start = first_validation + index * INNER_VALIDATION_DAYS
        validation_end = validation_start + INNER_VALIDATION_DAYS
        specifications.append((f"fold_{index + 1}", validation_start, validation_end))

    cache_root = prepared.train_path.parent / "optimization"
    validation_paths = _prepare_fold_validation_rows(
        dataset_paths.history,
        cache_root,
        prepared,
        specifications,
    )
    folds: list[TemporalFold] = []
    for fold_id, validation_start, validation_end in specifications:
        folds.append(
            TemporalFold(
                fold_id=fold_id,
                train_group_start=0,
                train_group_end=validation_start,
                validation_group_start=validation_start,
                validation_group_end=validation_end,
                training_dates=prepared.training_dates[:validation_start],
                validation_dates=prepared.training_dates[validation_start:validation_end],
                train_groups=prepared.train_groups[:validation_start],
                validation_groups=prepared.train_groups[validation_start:validation_end],
                validation_rows_path=validation_paths[fold_id],
            )
        )
    return tuple(folds)


def _prepare_fold_validation_rows(
    history_path: Path,
    cache_root: Path,
    prepared: PreparedModelData,
    specifications: list[tuple[str, int, int]],
) -> dict[str, Path]:
    expected = {
        fold_id: {
            "dates": [
                value.isoformat()
                for value in prepared.training_dates[validation_start:validation_end]
            ],
            "rows": sum(prepared.train_groups[validation_start:validation_end]),
        }
        for fold_id, validation_start, validation_end in specifications
    }
    metadata_path = cache_root / "metadata.json"
    paths = {fold_id: cache_root / f"{fold_id}_validation_rows.csv" for fold_id in expected}
    if _optimization_cache_matches(metadata_path, paths, expected):
        return paths

    cache_root.parent.mkdir(parents=True, exist_ok=True)
    build_root = Path(tempfile.mkdtemp(prefix=".optimization-data-", dir=cache_root.parent))
    build_paths = {fold_id: build_root / f"{fold_id}_validation_rows.csv" for fold_id in expected}
    date_to_fold = {
        value: fold_id
        for fold_id, payload in expected.items()
        for value in cast(list[str], payload["dates"])
    }
    wrote_header = dict.fromkeys(expected, False)
    row_counts = dict.fromkeys(expected, 0)
    try:
        for chunk in pd.read_csv(
            history_path,
            usecols=list(_VALIDATION_COLUMNS),
            chunksize=_CHUNK_SIZE,
        ):
            date_text = chunk["signal_date"].astype("string")
            for fold_id in expected:
                selected = chunk.loc[date_text.map(date_to_fold).eq(fold_id)]
                if selected.empty:
                    continue
                selected.loc[:, list(_VALIDATION_COLUMNS)].to_csv(
                    build_paths[fold_id],
                    mode="a",
                    header=not wrote_header[fold_id],
                    index=False,
                    lineterminator="\n",
                )
                wrote_header[fold_id] = True
                row_counts[fold_id] += len(selected.index)
        for fold_id, payload in expected.items():
            if row_counts[fold_id] != payload["rows"] or not build_paths[fold_id].is_file():
                raise ModelDataError(f"optimization fold rows are invalid: {fold_id}")
        (build_root / "metadata.json").write_text(
            json.dumps(expected, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if cache_root.exists():
            shutil.rmtree(cache_root)
        os.replace(build_root, cache_root)
    except Exception:
        shutil.rmtree(build_root, ignore_errors=True)
        raise
    return paths


def _optimization_cache_matches(
    metadata_path: Path,
    paths: dict[str, Path],
    expected: dict[str, dict[str, object]],
) -> bool:
    if not metadata_path.is_file() or not all(path.is_file() for path in paths.values()):
        return False
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return bool(payload == expected)


def _write_cache(
    history_path: Path,
    root: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
    *,
    chunk_size: int = _CHUNK_SIZE,
    stop_after_date: date | None = None,
    progress_callback: Callable[[int], None] | None = None,
) -> PreparedModelData:
    train_path = root / "train.csv"
    validation_path = root / "validation.csv"
    validation_rows_path = root / "validation_rows.csv"
    training_text = {value.isoformat() for value in training_dates}
    validation_text = {value.isoformat() for value in validation_dates}
    train_counts = dict.fromkeys(training_dates, 0)
    validation_counts = dict.fromkeys(validation_dates, 0)
    wrote_validation_header = False

    scanned_rows = 0
    stop_text = stop_after_date.isoformat() if stop_after_date is not None else None
    for chunk in pd.read_csv(history_path, usecols=list(_VALIDATION_COLUMNS), chunksize=chunk_size):
        date_text = chunk["signal_date"].astype("string")
        if stop_text is not None and bool(date_text.gt(stop_text).all()):
            break
        train = chunk.loc[date_text.isin(training_text)]
        validation = chunk.loc[date_text.isin(validation_text)]
        if not train.empty:
            train.loc[:, list(_MODEL_COLUMNS)].to_csv(
                train_path,
                mode="a",
                header=False,
                index=False,
                lineterminator="\n",
            )
            _add_group_counts(train_counts, train)
        if not validation.empty:
            validation.loc[:, list(_MODEL_COLUMNS)].to_csv(
                validation_path,
                mode="a",
                header=False,
                index=False,
                lineterminator="\n",
            )
            validation.loc[:, list(_VALIDATION_COLUMNS)].to_csv(
                validation_rows_path,
                mode="a",
                header=not wrote_validation_header,
                index=False,
                lineterminator="\n",
            )
            wrote_validation_header = True
            _add_group_counts(validation_counts, validation)
        scanned_rows += len(chunk.index)
        if progress_callback is not None:
            progress_callback(scanned_rows)
        if stop_text is not None and bool(date_text.gt(stop_text).any()):
            break

    train_groups = tuple(train_counts[value] for value in training_dates)
    validation_groups = tuple(validation_counts[value] for value in validation_dates)
    if (
        not train_path.is_file()
        or not validation_path.is_file()
        or not validation_rows_path.is_file()
    ):
        raise ModelDataError("model split contains no rows")
    if any(value <= 0 for value in (*train_groups, *validation_groups)):
        raise ModelDataError("usable labelled dates must contain at least one row")
    return PreparedModelData(
        train_path,
        validation_path,
        validation_rows_path,
        train_groups,
        validation_groups,
        training_dates,
        validation_dates,
    )


def _add_group_counts(counts: dict[date, int], frame: pd.DataFrame) -> None:
    observed = pd.to_datetime(frame["signal_date"], errors="raise").dt.date.value_counts()
    for value, count in observed.items():
        counts[cast(date, value)] += int(count)


def _usable_dates(state: dict[str, object]) -> tuple[date, ...]:
    values = state.get("usable_label_dates")
    if not isinstance(values, list):
        raise ModelDataError("usable labelled dates are missing")
    try:
        result = tuple(date.fromisoformat(value) for value in values if isinstance(value, str))
    except ValueError as exc:
        raise ModelDataError("usable labelled dates are invalid") from exc
    if len(result) != len(values) or result != tuple(sorted(set(result))):
        raise ModelDataError("usable labelled dates are not stably sorted")
    return result


def _write_metadata(path: Path, prepared: PreparedModelData) -> None:
    payload = {
        "training_dates": [value.isoformat() for value in prepared.training_dates],
        "validation_dates": [value.isoformat() for value in prepared.validation_dates],
        "train_groups": list(prepared.train_groups),
        "validation_groups": list(prepared.validation_groups),
    }
    path.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n", encoding="utf-8")


def _load_cached(
    metadata_path: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
) -> PreparedModelData | None:
    if not metadata_path.is_file():
        return None
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
        prepared = _prepared_from_metadata(metadata_path.parent, payload)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    required = (prepared.train_path, prepared.validation_path, prepared.validation_rows_path)
    if not all(path.is_file() for path in required):
        return None
    if prepared.training_dates != training_dates or prepared.validation_dates != validation_dates:
        return None
    return prepared


def _prepared_from_metadata(root: Path, payload: dict[str, object]) -> PreparedModelData:
    train_groups = _integer_tuple(payload, "train_groups")
    validation_groups = _integer_tuple(payload, "validation_groups")
    training_dates = _date_tuple(payload, "training_dates")
    validation_dates = _date_tuple(payload, "validation_dates")
    return PreparedModelData(
        root / "train.csv",
        root / "validation.csv",
        root / "validation_rows.csv",
        train_groups,
        validation_groups,
        training_dates,
        validation_dates,
    )


def _integer_tuple(payload: dict[str, object], name: str) -> tuple[int, ...]:
    values = payload.get(name)
    if not isinstance(values, list) or any(
        not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in values
    ):
        raise ModelDataError(f"model cache field is invalid: {name}")
    return tuple(values)


def _date_tuple(payload: dict[str, object], name: str) -> tuple[date, ...]:
    values = payload.get(name)
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ModelDataError(f"model cache field is invalid: {name}")
    result = tuple(date.fromisoformat(value) for value in values)
    if result != tuple(sorted(set(result))):
        raise ModelDataError(f"model cache dates are invalid: {name}")
    return result
