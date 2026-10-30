"""CSV and state-file contracts for the platform dataset."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.config import resolve_project_path
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
    SIGNAL_KEY_COLUMNS,
)
from mystery_quant.utils.adaptive_memory import AdaptiveChunkConfig, iter_csv_chunks

_CSV_CHUNK_SIZE: Final[int] = 100_000
_BOOLEAN_LABEL_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "target_open_eligible",
        "target_close_sealed",
        "target_effective_limit_up",
        "target_one_price_limit_up",
    }
)


class ArtifactValidationError(ValueError):
    """Raised when a dataset artifact does not satisfy its contract."""


@dataclass(frozen=True)
class DatasetArtifactPaths:
    """Fixed paths for one platform dataset output directory."""

    root: Path

    @property
    def history(self) -> Path:
        """Return the labelled history CSV path."""
        return self.root / "history.csv"

    @property
    def daily(self) -> Path:
        """Return the latest prediction-day CSV path."""
        return self.root / "daily.csv"

    @property
    def state(self) -> Path:
        """Return the dataset state JSON path."""
        return self.root / "state.json"

    @property
    def lock(self) -> Path:
        """Return the single-writer lock path."""
        return self.root / ".dataset.write.lock"

    @classmethod
    def from_root(cls, root: Path) -> DatasetArtifactPaths:
        """Build fixed artifact paths below ``root``."""
        return cls(root)


@dataclass(frozen=True)
class ArtifactSnapshot:
    """Validated row and date metadata for a pair of CSV artifacts."""

    history_rows: int
    daily_rows: int
    latest_history_date: date | None
    latest_daily_date: date | None
    state: Mapping[str, object]


class DatasetArtifactStore:
    """Validate and describe fixed CSV artifacts without touching raw data."""

    def __init__(self, paths: DatasetArtifactPaths | Path) -> None:
        """Initialize an artifact store from fixed paths or an output root.

        Args:
            paths: Existing artifact paths or the root directory containing them.

        """
        self.paths = (
            paths if isinstance(paths, DatasetArtifactPaths) else DatasetArtifactPaths(paths)
        )

    def validate(self, paths: DatasetArtifactPaths | None = None) -> ArtifactSnapshot:
        """Validate CSV columns, keys, state fields and file fingerprints.

        Args:
            paths: Optional candidate directory. The formal directory is used by
                default.

        Returns:
            Metadata extracted from the validated artifacts.

        Raises:
            ArtifactValidationError: If any artifact is missing or incompatible.

        """
        candidate = paths or self.paths
        return self.validate_files(candidate.history, candidate.daily, candidate.state)

    def validate_fast(self) -> ArtifactSnapshot:
        """Validate formal artifacts without rescanning the large history body."""
        return self.validate_fast_files(self.paths.history, self.paths.daily, self.paths.state)

    def validate_fast_files(
        self,
        history_path: Path,
        daily_path: Path,
        state_path: Path,
    ) -> ArtifactSnapshot:
        """Validate a mixed candidate set using persisted history summaries."""
        for path in (history_path, daily_path, state_path):
            if not path.is_file():
                raise ArtifactValidationError(f"dataset artifact is missing: {path.name}")
        _validate_csv_header(history_path, HISTORY_COLUMNS)
        daily_rows, latest_daily_date = _validate_csv(daily_path, DAILY_COLUMNS)
        state = _read_state(state_path)
        history_rows = _state_non_negative_int(state, "history_rows")
        latest_history_date = _state_date(state, "latest_history_date")
        if _last_csv_date(history_path, HISTORY_COLUMNS) != latest_history_date:
            raise ArtifactValidationError("dataset history tail date mismatch")
        _validate_state(
            state,
            history_rows=history_rows,
            daily_rows=daily_rows,
            latest_history_date=latest_history_date,
            latest_daily_date=latest_daily_date,
            history_path=history_path,
            daily_path=daily_path,
            verify_history_content=False,
        )
        return ArtifactSnapshot(
            history_rows,
            daily_rows,
            latest_history_date,
            latest_daily_date,
            state,
        )

    def validate_files(
        self,
        history_path: Path,
        daily_path: Path,
        state_path: Path,
    ) -> ArtifactSnapshot:
        """Validate files that may live in different directories.

        This is used during incremental installation while history remains at
        its formal path and the other two files are still candidates.
        """
        for path in (history_path, daily_path, state_path):
            if not path.is_file():
                raise ArtifactValidationError(f"dataset artifact is missing: {path.name}")

        history_rows, latest_history_date = _validate_csv(history_path, HISTORY_COLUMNS)
        daily_rows, latest_daily_date = _validate_csv(daily_path, DAILY_COLUMNS)
        state = _read_state(state_path)
        _validate_state(
            state,
            history_rows=history_rows,
            daily_rows=daily_rows,
            latest_history_date=latest_history_date,
            latest_daily_date=latest_daily_date,
            history_path=history_path,
            daily_path=daily_path,
            verify_history_content=True,
        )
        return ArtifactSnapshot(
            history_rows,
            daily_rows,
            latest_history_date,
            latest_daily_date,
            state,
        )

    def validate_csv(self, path: Path, columns: tuple[str, ...]) -> tuple[int, date | None]:
        """Validate one candidate CSV against an ordered column contract."""
        return _validate_csv(path, columns)

    @staticmethod
    def read_state(path: Path) -> Mapping[str, object]:
        """Read one state JSON object with contract-specific errors."""
        return _read_state(path)


def schema_fingerprint() -> str:
    """Return the stable fingerprint of the dataset revision and ordered schema."""
    payload = json.dumps(
        {
            "contract_revision": DATASET_CONTRACT_REVISION,
            "history_columns": HISTORY_COLUMNS,
            "daily_columns": DAILY_COLUMNS,
        },
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def file_fingerprint(path: Path) -> dict[str, object]:
    """Return a SHA-256 and byte-size fingerprint for a file."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    size = path.stat().st_size
    return {"sha256": digest.hexdigest(), "size": size, "bytes": size}


def frame_fingerprint(frame: pd.DataFrame, columns: Sequence[str]) -> str:
    """Return a deterministic digest for one ordered signal-date partition."""
    payload = frame.reindex(columns=list(columns)).to_csv(
        index=False,
        header=False,
        lineterminator="\n",
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def mapping_fingerprint(values: Mapping[str, object]) -> str:
    """Return a stable digest for a JSON-compatible mapping."""
    payload = json.dumps(values, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_dataset_state(
    history_path: Path,
    daily_path: Path,
    *,
    completed_signal_date: date | None,
    database_start_date: date | None,
    database_end_date: date | None,
    processed_signal_dates: tuple[date, ...],
    date_statistics: Mapping[str, Mapping[str, object]],
    source_partition_fingerprints: Mapping[str, str],
    history_rows: int,
    latest_history_date: date | None,
    mode: str,
) -> dict[str, object]:
    """Build the persisted state object for already-written CSV files."""
    daily_rows, latest_daily_date = _validate_csv(daily_path, DAILY_COLUMNS)
    daily_fingerprint = file_fingerprint(daily_path)
    ordered_statistics = {name: dict(date_statistics[name]) for name in sorted(date_statistics)}
    usable_label_dates = [
        name
        for name, statistics in ordered_statistics.items()
        if _mapping_non_negative_int(statistics, "history_rows") > 0
    ]
    dataset_fingerprint = mapping_fingerprint(
        {
            "schema": schema_fingerprint(),
            "dates": {
                name: statistics.get("content_fingerprint")
                for name, statistics in ordered_statistics.items()
                if _mapping_non_negative_int(statistics, "history_rows") > 0
            },
        }
    )
    history_size = history_path.stat().st_size
    state: dict[str, object] = {
        "contract_revision": DATASET_CONTRACT_REVISION,
        "mode": mode,
        "key_columns": list(SIGNAL_KEY_COLUMNS),
        "feature_columns": list(FEATURE_COLUMNS),
        "dataset_feature_columns": list(DATASET_FEATURE_COLUMNS),
        "label_columns": list(LABEL_COLUMNS),
        "history_columns": list(HISTORY_COLUMNS),
        "daily_columns": list(DAILY_COLUMNS),
        "completed_signal_date": _date_text(completed_signal_date),
        "processed_signal_dates": [value.isoformat() for value in processed_signal_dates],
        "usable_label_dates": usable_label_dates,
        "date_statistics": ordered_statistics,
        "source_partition_fingerprints": dict(sorted(source_partition_fingerprints.items())),
        "signal_start_date": _date_text(
            processed_signal_dates[0] if processed_signal_dates else None
        ),
        "latest_history_date": _date_text(latest_history_date),
        "latest_daily_date": _date_text(latest_daily_date),
        "database_start_date": _date_text(database_start_date),
        "database_end_date": _date_text(database_end_date),
        "history_rows": history_rows,
        "daily_rows": daily_rows,
        "schema_fingerprint": schema_fingerprint(),
        "dataset_fingerprint": dataset_fingerprint,
        "artifacts": {
            "history": {"size": history_size, "bytes": history_size},
            "daily": daily_fingerprint,
        },
        "history_size": history_size,
        "daily_sha256": daily_fingerprint["sha256"],
        "daily_size": daily_fingerprint["size"],
    }
    return state


def write_frame(path: Path, frame: pd.DataFrame, columns: tuple[str, ...]) -> None:
    """Write a fixed-column CSV and flush it durably before returning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    selected = frame.reindex(columns=list(columns))
    with path.open("w", encoding="utf-8", newline="") as stream:
        selected.to_csv(stream, index=False, lineterminator="\n")
        stream.flush()
        os.fsync(stream.fileno())


def write_json(path: Path, payload: Mapping[str, object]) -> None:
    """Write a UTF-8 JSON state file and flush it durably."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        json.dump(payload, stream, ensure_ascii=True, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _validate_csv(path: Path, columns: tuple[str, ...]) -> tuple[int, date | None]:
    _validate_csv_header(path, columns)

    row_count = 0
    latest_date: date | None = None
    previous_key: tuple[date, str] | None = None
    daily_date: date | None = None
    try:
        chunk_config = AdaptiveChunkConfig(
            min_units=min(2_048, _CSV_CHUNK_SIZE),
            max_units=_CSV_CHUNK_SIZE,
            initial_units=_CSV_CHUNK_SIZE,
        )
        for chunk in iter_csv_chunks(path, config=chunk_config):
            if chunk.empty:
                continue
            date_values = pd.to_datetime(chunk["signal_date"], errors="coerce")
            code_values = chunk["ts_code"].astype("string")
            if (
                date_values.isna().any()
                or code_values.isna().any()
                or code_values.str.strip().eq("").any()
            ):
                raise ArtifactValidationError(f"dataset CSV contains invalid keys: {path.name}")
            if (
                columns == HISTORY_COLUMNS
                and not chunk.loc[:, list(LABEL_COLUMNS)].notna().all(axis=1).all()
            ):
                raise ArtifactValidationError(
                    f"history CSV contains incomplete labels: {path.name}"
                )
            _validate_numeric_values(chunk, columns, path.name)
            keys = list(zip(date_values.dt.date, code_values.astype(str), strict=True))
            for key in keys:
                if previous_key == key:
                    raise ArtifactValidationError(
                        f"dataset CSV contains duplicate keys: {path.name}"
                    )
                if previous_key is not None and key < previous_key:
                    raise ArtifactValidationError(f"dataset CSV is not stably sorted: {path.name}")
                previous_key = key
                if columns == DAILY_COLUMNS:
                    if daily_date is None:
                        daily_date = key[0]
                    elif daily_date != key[0]:
                        raise ArtifactValidationError("daily CSV must contain one signal date")
            row_count += len(chunk.index)
            chunk_latest = date_values.max().date()
            if latest_date is None or chunk_latest > latest_date:
                latest_date = chunk_latest
    except ArtifactValidationError:
        raise
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise ArtifactValidationError(f"dataset CSV cannot be read: {path.name}") from exc

    return row_count, latest_date


def _validate_numeric_values(frame: pd.DataFrame, columns: tuple[str, ...], name: str) -> None:
    for column in columns:
        if column in SIGNAL_KEY_COLUMNS:
            continue
        values = frame[column]
        numeric = pd.to_numeric(values, errors="coerce")
        invalid = values.notna() & numeric.isna()
        if column in _BOOLEAN_LABEL_COLUMNS:
            text_values = values.astype("string").str.lower()
            invalid_boolean = (
                values.notna() & ~numeric.isin((0, 1)) & ~text_values.isin(("true", "false"))
            )
            if invalid_boolean.any():
                raise ArtifactValidationError(
                    f"dataset CSV contains invalid boolean labels: {name}"
                )
            invalid = invalid & ~text_values.isin(("true", "false"))
        if invalid.any():
            raise ArtifactValidationError(f"dataset CSV contains non-numeric values: {name}")
        numeric_array = numeric.to_numpy(dtype="float64", na_value=np.nan)
        if np.isinf(numeric_array).any():
            raise ArtifactValidationError(f"dataset CSV contains infinite values: {name}")
    if columns == HISTORY_COLUMNS:
        relevance = pd.to_numeric(frame["target_relevance"], errors="coerce")
        if not relevance.isin((0, 1, 2, 3)).all():
            raise ArtifactValidationError(f"dataset CSV contains invalid relevance: {name}")


def _validate_csv_header(path: Path, columns: tuple[str, ...]) -> None:
    try:
        header = tuple(pd.read_csv(path, nrows=0).columns.astype(str))
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise ArtifactValidationError(f"dataset CSV cannot be read: {path.name}") from exc
    if header != columns:
        raise ArtifactValidationError(f"dataset CSV columns mismatch: {path.name}")


def _last_csv_date(path: Path, columns: tuple[str, ...]) -> date | None:
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, os.SEEK_END)
            if size == 0:
                raise ArtifactValidationError(f"dataset CSV is empty: {path.name}")
            stream.seek(max(0, size - 65536))
            if stream.tell() > 0:
                stream.readline()
            lines = [line for line in stream.readlines() if line.strip()]
        if not lines:
            return None
        row = next(csv.reader([lines[-1].decode("utf-8")]))
        if tuple(row) == columns:
            return None
        if len(row) != len(columns):
            raise ArtifactValidationError(f"dataset CSV tail is invalid: {path.name}")
        return date.fromisoformat(row[columns.index("signal_date")])
    except ArtifactValidationError:
        raise
    except (OSError, UnicodeDecodeError, ValueError, csv.Error) as exc:
        raise ArtifactValidationError(f"dataset CSV tail cannot be read: {path.name}") from exc


def _read_state(path: Path) -> Mapping[str, object]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ArtifactValidationError("dataset state cannot be read") from exc
    if not isinstance(value, dict):
        raise ArtifactValidationError("dataset state must be an object")
    return value


def _validate_state(
    state: Mapping[str, object],
    *,
    history_rows: int,
    daily_rows: int,
    latest_history_date: date | None,
    latest_daily_date: date | None,
    history_path: Path,
    daily_path: Path,
    verify_history_content: bool,
) -> None:
    expected_lists = {
        "key_columns": SIGNAL_KEY_COLUMNS,
        "feature_columns": FEATURE_COLUMNS,
        "dataset_feature_columns": DATASET_FEATURE_COLUMNS,
        "label_columns": LABEL_COLUMNS,
        "history_columns": HISTORY_COLUMNS,
        "daily_columns": DAILY_COLUMNS,
    }
    if state.get("contract_revision") != DATASET_CONTRACT_REVISION:
        raise ArtifactValidationError("dataset contract revision mismatch")
    for name in (
        "completed_signal_date",
        "latest_history_date",
        "latest_daily_date",
        "database_start_date",
        "database_end_date",
        "signal_start_date",
    ):
        if name not in state:
            raise ArtifactValidationError(f"dataset state field is missing: {name}")
        _state_date(state, name)
    if "processed_signal_dates" not in state:
        raise ArtifactValidationError("dataset state field is missing: processed_signal_dates")
    usable_dates = _state_dates(state, "usable_label_dates")
    statistics = state.get("date_statistics")
    if not isinstance(statistics, dict):
        raise ArtifactValidationError("dataset state date statistics are missing")
    source_fingerprints = state.get("source_partition_fingerprints")
    if not isinstance(source_fingerprints, dict) or any(
        not isinstance(name, str) or not isinstance(value, str) or len(value) != 64
        for name, value in source_fingerprints.items()
    ):
        raise ArtifactValidationError("dataset state source fingerprints are missing")
    if state.get("mode") not in ("full", "incremental"):
        raise ArtifactValidationError("dataset state mode is invalid")
    for name, expected in expected_lists.items():
        value = state.get(name)
        if not isinstance(value, (list, tuple)) or tuple(value) != expected:
            raise ArtifactValidationError(f"dataset state columns mismatch: {name}")
    if state.get("schema_fingerprint") != schema_fingerprint():
        raise ArtifactValidationError("dataset schema fingerprint mismatch")
    expected_dataset_fingerprint = mapping_fingerprint(
        {
            "schema": schema_fingerprint(),
            "dates": {
                name: value.get("content_fingerprint")
                for name, value in sorted(statistics.items())
                if isinstance(value, dict) and value.get("history_rows", 0) > 0
            },
        }
    )
    if state.get("dataset_fingerprint") != expected_dataset_fingerprint:
        raise ArtifactValidationError("dataset content fingerprint mismatch")
    if state.get("history_rows") != history_rows or state.get("daily_rows") != daily_rows:
        raise ArtifactValidationError("dataset state row count mismatch")
    if _state_date(state, "latest_history_date") != latest_history_date:
        raise ArtifactValidationError("dataset state history date mismatch")
    if _state_date(state, "latest_daily_date") != latest_daily_date:
        raise ArtifactValidationError("dataset state daily date mismatch")

    processed = _state_dates(state, "processed_signal_dates")
    completed = _state_date(state, "completed_signal_date")
    if processed and processed[-1] != completed:
        raise ArtifactValidationError("dataset state completion date mismatch")
    if not processed and completed is not None:
        raise ArtifactValidationError("dataset state has no processed dates")
    if not set(usable_dates).issubset(processed):
        raise ArtifactValidationError("dataset usable dates are outside the processed range")
    _validate_date_statistics(statistics, processed, usable_dates, history_rows)
    if verify_history_content:
        _validate_history_fingerprints(history_path, statistics)

    artifacts = state.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ArtifactValidationError("dataset state artifact fingerprints are missing")
    for name, path in (("history", history_path), ("daily", daily_path)):
        metadata = artifacts.get(name)
        if not isinstance(metadata, dict):
            raise ArtifactValidationError(f"dataset state fingerprint is missing: {name}")
        current_size = path.stat().st_size
        if metadata.get("size") != current_size or metadata.get("bytes") != current_size:
            raise ArtifactValidationError(f"dataset state fingerprint mismatch: {name}")
        direct_size = state.get(f"{name}_size")
        if direct_size != current_size:
            raise ArtifactValidationError(f"dataset state direct fingerprint mismatch: {name}")
        if name == "daily":
            current = file_fingerprint(path)
            if metadata.get("sha256") != current["sha256"]:
                raise ArtifactValidationError("dataset state fingerprint mismatch: daily")
            if state.get("daily_sha256") != current["sha256"]:
                raise ArtifactValidationError("dataset state direct fingerprint mismatch: daily")
        elif verify_history_content and current_size <= 0:
            raise ArtifactValidationError("dataset history file is empty")


def _validate_history_fingerprints(path: Path, statistics: Mapping[str, object]) -> None:
    expected = {
        name: value.get("content_fingerprint")
        for name, value in statistics.items()
        if isinstance(value, dict) and value.get("history_rows", 0) > 0
    }
    digests = {name: hashlib.sha256() for name in expected}
    # 按序列化文本校验，避免浮点解析后的再次输出改变原有内容指纹。
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        next(reader)
        for row in reader:
            if not row:
                continue
            text = io.StringIO(newline="")
            csv.writer(text, lineterminator="\n").writerow(row)
            if row[0] not in digests:
                raise ArtifactValidationError("dataset history content fingerprint mismatch")
            digest = digests[row[0]]
            digest.update(text.getvalue().encode("utf-8"))
    actual = {name: digest.hexdigest() for name, digest in digests.items()}
    if actual != expected:
        raise ArtifactValidationError("dataset history content fingerprint mismatch")


def _validate_date_statistics(
    statistics: Mapping[str, object],
    processed: tuple[date, ...],
    usable_dates: tuple[date, ...],
    history_rows: int,
) -> None:
    if tuple(statistics) != tuple(value.isoformat() for value in processed):
        raise ArtifactValidationError("dataset date statistics do not match processed dates")
    usable_text = {value.isoformat() for value in usable_dates}
    total_history_rows = 0
    for name, value in statistics.items():
        if not isinstance(value, dict):
            raise ArtifactValidationError("dataset date statistics are invalid")
        eligible = _mapping_non_negative_int(value, "eligible_rows")
        complete = _mapping_non_negative_int(value, "complete_label_rows")
        rows = _mapping_non_negative_int(value, "history_rows")
        if complete > eligible or rows != complete or (rows > 0) != (name in usable_text):
            raise ArtifactValidationError("dataset date statistics counts are inconsistent")
        fingerprint = value.get("content_fingerprint")
        if rows > 0 and (not isinstance(fingerprint, str) or len(fingerprint) != 64):
            raise ArtifactValidationError("dataset date fingerprint is invalid")
        total_history_rows += rows
    if total_history_rows != history_rows:
        raise ArtifactValidationError("dataset date statistics row count mismatch")


def _state_non_negative_int(state: Mapping[str, object], name: str) -> int:
    return _mapping_non_negative_int(state, name)


def _mapping_non_negative_int(values: Mapping[str, object], name: str) -> int:
    value = values.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ArtifactValidationError(f"dataset state count is invalid: {name}")
    return value


def _state_date(state: Mapping[str, object], name: str) -> date | None:
    value = state.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ArtifactValidationError(f"dataset state date is invalid: {name}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ArtifactValidationError(f"dataset state date is invalid: {name}") from exc


def _state_dates(state: Mapping[str, object], name: str) -> tuple[date, ...]:
    values = state.get(name)
    if not isinstance(values, list):
        raise ArtifactValidationError(f"dataset state dates are missing: {name}")
    result: list[date] = []
    for value in values:
        if not isinstance(value, str):
            raise ArtifactValidationError(f"dataset state date is invalid: {name}")
        try:
            result.append(date.fromisoformat(value))
        except ValueError as exc:
            raise ArtifactValidationError(f"dataset state date is invalid: {name}") from exc
    if tuple(sorted(set(result))) != tuple(result):
        raise ArtifactValidationError(f"dataset state dates are not stably sorted: {name}")
    return tuple(result)


def _date_text(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def replace_with_sharing_retry(source: Path, destination: Path) -> None:
    """Atomically install artifacts with bounded Windows access-conflict retries."""
    delays = (0.1, 0.2, 0.4, 0.8, 1.0, 1.0, 1.0)
    operation = "directory_publish" if source.is_dir() else "file_replace"
    if not source.is_dir() and destination.suffix == ".json":
        operation = "json_checkpoint_replace"
    output_root = resolve_project_path(Path("outputs")).resolve()
    resolved_destination = destination.resolve()
    relative_path = (
        resolved_destination.relative_to(output_root).as_posix()
        if resolved_destination.is_relative_to(output_root)
        else "outside_outputs"
    )
    for attempt in range(len(delays) + 1):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            winerror = getattr(exc, "winerror", None)
            retry = winerror in (5, 32, 33) and attempt < len(delays)
            # 不输出异常原文、绝对路径或帧变量；持续拒绝访问仍保留两份原件。
            logger.warning(
                "artifact_replace_failed operation={} output_path={} attempt={} "
                "max_attempts={} errno={} winerror={} retry={}",
                operation,
                relative_path,
                attempt + 1,
                len(delays) + 1,
                exc.errno,
                winerror,
                retry,
            )
            if not retry:
                raise
            time.sleep(delays[attempt])


def _canonical_source_value(value: Any) -> Any:
    if value is None or bool(pd.isna(value)):
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def source_frame_hash(frame: pd.DataFrame, fields: tuple[str, ...], keys: tuple[str, ...]) -> str:
    """Hash consumed columns as canonical UTF-8 JSON lines in stable key order."""
    digest = hashlib.sha256()
    for row in (
        frame.sort_values(list(keys), kind="stable")
        .loc[:, list(fields)]
        .itertuples(index=False, name=None)
    ):
        digest.update(
            json.dumps(
                [_canonical_source_value(value) for value in row],
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        digest.update(b"\n")
    return digest.hexdigest()
