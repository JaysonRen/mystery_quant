"""Chunked CSV preparation and versioned LightGBM model-data caches."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final, Literal, cast

import pandas as pd

from mystery_quant.dataset.artifacts import DatasetArtifactPaths
from mystery_quant.model.contract import (
    INNER_FOLDS,
    INNER_VALIDATION_DAYS,
    feature_contract_fingerprint,
)
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, LABEL_COLUMNS
from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    iter_csv_chunks,
    read_csv_adaptive,
)

_CHUNK_SIZE: Final[int] = 100_000
CACHE_FORMAT_REVISION: Final[int] = 2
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
    cache_format_revision: int = 1

    def read_validation_rows(self) -> pd.DataFrame:
        """Read the bounded 60-day validation frame."""
        return read_csv_adaptive(
            self.validation_rows_path,
            config=_csv_chunk_config(),
        )


@dataclass(frozen=True)
class ModelDataSource:
    """Prepared text or binary data and the directory that owns its files."""

    prepared: PreparedModelData
    cache_dir: Path
    source_root: Path
    is_temporary: bool


@dataclass(frozen=True)
class ModelCacheResult:
    """Prepared model-cache evidence and optional native Dataset handles."""

    mode: Literal["built", "upgraded", "reused"]
    dataset_fingerprint: str
    cache_format_revision: int
    train_rows: int
    validation_rows: int
    train_path: Path
    validation_path: Path
    validation_rows_path: Path
    train_bytes: int
    validation_bytes: int
    validation_rows_bytes: int
    elapsed_seconds: float
    prepared: PreparedModelData | None = field(repr=False, compare=False, default=None)
    train_dataset: object | None = field(repr=False, compare=False, default=None)
    validation_dataset: object | None = field(repr=False, compare=False, default=None)

    @property
    def training_rows(self) -> int:
        """Return the training row count using the long-form name."""
        return self.train_rows

    def as_dict(self) -> dict[str, object]:
        """Return the JSON-compatible cache evidence without native handles."""
        return {
            "mode": self.mode,
            "dataset_fingerprint": self.dataset_fingerprint,
            "cache_format_revision": self.cache_format_revision,
            "train_rows": self.train_rows,
            "validation_rows": self.validation_rows,
            "train_path": str(self.train_path),
            "validation_path": str(self.validation_path),
            "validation_rows_path": str(self.validation_rows_path),
            "train_bytes": self.train_bytes,
            "validation_bytes": self.validation_bytes,
            "validation_rows_bytes": self.validation_rows_bytes,
            "elapsed_seconds": self.elapsed_seconds,
        }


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
    prepared: PreparedModelData | None = None


def prepare_model_data(
    dataset_paths: DatasetArtifactPaths,
    state: dict[str, object],
    cache_root: Path,
) -> PreparedModelData:
    """Prepare or reuse the legacy text cache for one dataset fingerprint.

    The public function remains the text-cache compatibility entry point. The
    LightGBM backend uses :func:`prepare_model_data_source` for v2 caches.
    """
    training_dates, validation_dates, dataset_fingerprint = _split_dates(state)
    cache_dir = cache_root / dataset_fingerprint
    cached_binary = _load_binary_cached(
        cache_dir / "metadata.json",
        training_dates,
        validation_dates,
        dataset_fingerprint,
    )
    if cached_binary is not None:
        return cached_binary
    cached = _load_cached(cache_dir / "metadata.json", training_dates, validation_dates)
    if cached is not None:
        return cached

    source = _build_text_source(
        dataset_paths.history,
        cache_dir,
        training_dates,
        validation_dates,
    )
    try:
        _replace_cache_directory(source.source_root, cache_dir)
    except Exception:
        shutil.rmtree(source.source_root, ignore_errors=True)
        raise
    return _prepared_from_metadata(
        cache_dir,
        _read_object(cache_dir / "metadata.json", "model cache metadata"),
    )


def prepare_model_data_source(
    dataset_paths: DatasetArtifactPaths,
    state: Mapping[str, object],
    cache_root: Path,
    *,
    backend_version: str,
    progress_callback: Callable[[int], None] | None = None,
    force_rebuild: bool = False,
) -> ModelDataSource:
    """Find a compatible cache or build a temporary v1 text source.

    No existing cache is modified by this function. A temporary source is
    installed only after the backend has converted and validated its binaries.
    """
    training_dates, validation_dates, dataset_fingerprint = _split_dates(state)
    schema_fingerprint = _state_fingerprint(state, "schema_fingerprint")
    feature_fingerprint = feature_contract_fingerprint()
    cache_dir = cache_root / dataset_fingerprint
    if not force_rebuild:
        cached = _load_v2_cached(
            cache_dir / "metadata.json",
            training_dates,
            validation_dates,
            dataset_fingerprint=dataset_fingerprint,
            schema_fingerprint=schema_fingerprint,
            feature_fingerprint=feature_fingerprint,
            backend_version=backend_version,
        )
        if cached is not None:
            return ModelDataSource(cached, cache_dir, cache_dir, False)
        legacy = _load_cached(cache_dir / "metadata.json", training_dates, validation_dates)
        if legacy is not None:
            return ModelDataSource(legacy, cache_dir, cache_dir, False)
        retained_text = _load_retained_text_cache(
            cache_dir / "metadata.json",
            training_dates,
            validation_dates,
        )
        if retained_text is not None:
            return ModelDataSource(retained_text, cache_dir, cache_dir, False)
    else:
        retained_text = _load_retained_text_cache(
            cache_dir / "metadata.json",
            training_dates,
            validation_dates,
        )
        if retained_text is not None:
            return ModelDataSource(retained_text, cache_dir, cache_dir, False)

    source = _build_text_source(
        dataset_paths.history,
        cache_dir,
        training_dates,
        validation_dates,
        progress_callback=progress_callback,
    )
    return source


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


def _split_dates(state: Mapping[str, object]) -> tuple[tuple[date, ...], tuple[date, ...], str]:
    usable_dates = _usable_dates(state)
    if len(usable_dates) < 61:
        raise ModelDataError("at least 61 usable labelled trading dates are required")
    dataset_fingerprint = state.get("dataset_fingerprint")
    if not isinstance(dataset_fingerprint, str) or not dataset_fingerprint:
        raise ModelDataError("dataset fingerprint is missing")
    return usable_dates[:-60], usable_dates[-60:], dataset_fingerprint


def _state_fingerprint(state: Mapping[str, object], name: str) -> str:
    value = state.get(name)
    if not isinstance(value, str) or not value:
        raise ModelDataError(f"{name} is missing")
    return value


def _build_text_source(
    history_path: Path,
    cache_dir: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
    *,
    progress_callback: Callable[[int], None] | None = None,
) -> ModelDataSource:
    cache_dir.parent.mkdir(parents=True, exist_ok=True)
    build_root = Path(tempfile.mkdtemp(prefix=".model-data-", dir=cache_dir.parent))
    try:
        prepared = _write_cache(
            history_path,
            build_root,
            training_dates,
            validation_dates,
            progress_callback=progress_callback,
        )
        _write_metadata(build_root / "metadata.json", prepared)
    except Exception:
        shutil.rmtree(build_root, ignore_errors=True)
        raise
    return ModelDataSource(prepared, cache_dir, build_root, True)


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
        for chunk in iter_csv_chunks(
            history_path,
            usecols=_VALIDATION_COLUMNS,
            config=_csv_chunk_config(),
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
        _replace_cache_directory(build_root, cache_root)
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
    except (OSError, ValueError, TypeError):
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
    for chunk in iter_csv_chunks(
        history_path,
        usecols=_VALIDATION_COLUMNS,
        config=_csv_chunk_config(chunk_size),
    ):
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


def _csv_chunk_config(max_rows: int = _CHUNK_SIZE) -> AdaptiveChunkConfig:
    """Build a CSV policy whose upper bound preserves the public API."""
    bounded_max = max(1, max_rows)
    return AdaptiveChunkConfig(
        min_units=min(2_048, bounded_max),
        max_units=bounded_max,
        initial_units=min(_CHUNK_SIZE, bounded_max),
    )


def _usable_dates(state: Mapping[str, object]) -> tuple[date, ...]:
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
        payload = _read_object(metadata_path, "model cache metadata")
        prepared = _prepared_from_metadata(metadata_path.parent, payload)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    required = (prepared.train_path, prepared.validation_path, prepared.validation_rows_path)
    if (
        prepared.cache_format_revision != 1
        or not all(path.is_file() for path in required)
        or prepared.training_dates != training_dates
        or prepared.validation_dates != validation_dates
    ):
        return None
    return prepared


def _load_binary_cached(
    metadata_path: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
    dataset_fingerprint: str,
) -> PreparedModelData | None:
    """Keep the legacy public preparation API from replacing a valid v2 cache."""
    try:
        payload = _read_object(metadata_path, "model cache metadata")
        if payload.get("cache_format_revision") != CACHE_FORMAT_REVISION:
            return None
        backend_version = payload.get("lightgbm_version")
        schema_value = payload.get("schema_fingerprint") or payload.get(
            "dataset_schema_fingerprint"
        )
        if not isinstance(backend_version, str) or not isinstance(schema_value, str):
            return None
        return _load_v2_cached(
            metadata_path,
            training_dates,
            validation_dates,
            dataset_fingerprint=dataset_fingerprint,
            schema_fingerprint=schema_value,
            feature_fingerprint=feature_contract_fingerprint(),
            backend_version=backend_version,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _load_retained_text_cache(
    metadata_path: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
) -> PreparedModelData | None:
    """Load text files retained beside an incompatible v2 binary cache."""
    if not metadata_path.is_file():
        return None
    try:
        payload = _read_object(metadata_path, "model cache metadata")
        if payload.get("cache_format_revision") != CACHE_FORMAT_REVISION:
            return None
        train_groups = _integer_tuple(payload, "train_groups")
        validation_groups = _integer_tuple(payload, "validation_groups")
        stored_training_dates = _date_tuple(payload, "training_dates")
        stored_validation_dates = _date_tuple(payload, "validation_dates")
        if (
            stored_training_dates != training_dates
            or stored_validation_dates != validation_dates
            or len(train_groups) != len(training_dates)
            or len(validation_groups) != len(validation_dates)
        ):
            return None
        prepared = PreparedModelData(
            metadata_path.parent / "train.csv",
            metadata_path.parent / "validation.csv",
            metadata_path.parent / "validation_rows.csv",
            train_groups,
            validation_groups,
            training_dates,
            validation_dates,
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(
        path.is_file()
        for path in (prepared.train_path, prepared.validation_path, prepared.validation_rows_path)
    ):
        return None
    return prepared


def _load_v2_cached(
    metadata_path: Path,
    training_dates: tuple[date, ...],
    validation_dates: tuple[date, ...],
    *,
    dataset_fingerprint: str,
    schema_fingerprint: str,
    feature_fingerprint: str,
    backend_version: str,
) -> PreparedModelData | None:
    if not metadata_path.is_file():
        return None
    try:
        payload = _read_object(metadata_path, "model cache metadata")
        prepared = _prepared_from_metadata(metadata_path.parent, payload)
        if payload.get("cache_format_revision") != CACHE_FORMAT_REVISION:
            return None
        if payload.get("lightgbm_version") != backend_version:
            return None
        if payload.get("dataset_fingerprint") != dataset_fingerprint:
            return None
        schema_values = (
            payload.get("schema_fingerprint"),
            payload.get("dataset_schema_fingerprint"),
        )
        if all(value is None for value in schema_values) or any(
            value is not None and value != schema_fingerprint for value in schema_values
        ):
            return None
        if payload.get("feature_contract_fingerprint") != feature_fingerprint:
            return None
        if payload.get("feature_count") != len(FEATURE_COLUMNS):
            return None
        if payload.get("features") != list(FEATURE_COLUMNS):
            return None
        if (
            prepared.training_dates != training_dates
            or prepared.validation_dates != validation_dates
        ):
            return None
        if len(prepared.train_groups) != len(prepared.training_dates) or len(
            prepared.validation_groups
        ) != len(prepared.validation_dates):
            return None
        files = payload.get("files")
        if not isinstance(files, dict):
            return None
        expected = {
            "train": (prepared.train_path, sum(prepared.train_groups)),
            "validation": (prepared.validation_path, sum(prepared.validation_groups)),
            "validation_rows": (prepared.validation_rows_path, sum(prepared.validation_groups)),
        }
        for name, (path, rows) in expected.items():
            info = files.get(name)
            if not isinstance(info, dict):
                return None
            stored_rows = info.get("rows")
            stored_bytes = info.get("bytes")
            if (
                info.get("path") != path.name
                or not isinstance(stored_rows, int)
                or isinstance(stored_rows, bool)
                or stored_rows != rows
                or not isinstance(stored_bytes, int)
                or isinstance(stored_bytes, bool)
                or stored_bytes < 0
            ):
                return None
            if stored_bytes != path.stat().st_size:
                return None
        if any(not path.is_file() for path, _ in expected.values()):
            return None
        return prepared
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _prepared_from_metadata(root: Path, payload: dict[str, object]) -> PreparedModelData:
    train_groups = _integer_tuple(payload, "train_groups")
    validation_groups = _integer_tuple(payload, "validation_groups")
    training_dates = _date_tuple(payload, "training_dates")
    validation_dates = _date_tuple(payload, "validation_dates")
    revision = payload.get("cache_format_revision", 1)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision not in (1, 2):
        raise ModelDataError("model cache format revision is invalid")
    suffix = ".bin" if revision == CACHE_FORMAT_REVISION else ".csv"
    return PreparedModelData(
        root / f"train{suffix}",
        root / f"validation{suffix}",
        root / "validation_rows.csv",
        train_groups,
        validation_groups,
        training_dates,
        validation_dates,
        revision,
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


def write_v2_metadata(
    path: Path,
    prepared: PreparedModelData,
    *,
    dataset_fingerprint: str,
    schema_fingerprint: str,
    feature_fingerprint: str,
    backend_version: str,
) -> None:
    """Write the structural metadata for an already validated binary pair."""
    root = path.parent
    files = {
        "train": {
            "path": prepared.train_path.relative_to(root).as_posix(),
            "rows": sum(prepared.train_groups),
            "bytes": prepared.train_path.stat().st_size,
        },
        "validation": {
            "path": prepared.validation_path.relative_to(root).as_posix(),
            "rows": sum(prepared.validation_groups),
            "bytes": prepared.validation_path.stat().st_size,
        },
        "validation_rows": {
            "path": prepared.validation_rows_path.relative_to(root).as_posix(),
            "rows": sum(prepared.validation_groups),
            "bytes": prepared.validation_rows_path.stat().st_size,
        },
    }
    payload = {
        "cache_format_revision": CACHE_FORMAT_REVISION,
        "lightgbm_version": backend_version,
        "dataset_fingerprint": dataset_fingerprint,
        "schema_fingerprint": schema_fingerprint,
        "dataset_schema_fingerprint": schema_fingerprint,
        "feature_contract_fingerprint": feature_fingerprint,
        "feature_count": len(FEATURE_COLUMNS),
        "features": list(FEATURE_COLUMNS),
        "training_dates": [value.isoformat() for value in prepared.training_dates],
        "validation_dates": [value.isoformat() for value in prepared.validation_dates],
        "train_groups": list(prepared.train_groups),
        "validation_groups": list(prepared.validation_groups),
        "files": files,
    }
    path.write_text(json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n", encoding="utf-8")


def install_binary_cache(cache_dir: Path, staging_dir: Path) -> None:
    """Install binary files and metadata while retaining rollback files on error."""
    names = ("train.bin", "validation.bin", "metadata.json")
    backup_dir = Path(tempfile.mkdtemp(prefix=".model-cache-backup-", dir=cache_dir.parent))
    moved: list[str] = []
    installed: list[str] = []
    backup_can_be_removed = False
    try:
        try:
            for name in names:
                target = cache_dir / name
                if target.exists():
                    os.replace(target, backup_dir / name)
                    moved.append(name)
            for name in names:
                os.replace(staging_dir / name, cache_dir / name)
                installed.append(name)
        except BaseException:
            for name in installed:
                target = cache_dir / name
                if target.exists():
                    target.unlink()
            for name in moved:
                old = backup_dir / name
                if old.exists():
                    os.replace(old, cache_dir / name)
            backup_can_be_removed = True
            raise
        else:
            backup_can_be_removed = True
    finally:
        if backup_can_be_removed:
            shutil.rmtree(backup_dir, ignore_errors=True)


def _replace_cache_directory(source: Path, target: Path) -> None:
    if not target.exists():
        os.replace(source, target)
        return
    backup_dir = Path(tempfile.mkdtemp(prefix=".model-cache-backup-", dir=target.parent))
    shutil.rmtree(backup_dir)
    os.replace(target, backup_dir)
    try:
        os.replace(source, target)
    except BaseException:
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)
        os.replace(backup_dir, target)
        raise
    shutil.rmtree(backup_dir, ignore_errors=True)


def install_cache_directory(source: Path, target: Path) -> None:
    """Atomically replace one exact cache directory with a prepared directory."""
    _replace_cache_directory(source, target)


def _read_object(path: Path, kind: str) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ModelDataError(f"{kind} must be an object")
    return value
