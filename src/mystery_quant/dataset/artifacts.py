"""CSV and state-file contracts for the platform dataset."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd

from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
    SIGNAL_KEY_COLUMNS,
)

_CSV_CHUNK_SIZE: Final[int] = 100_000
_BOOLEAN_LABEL_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "target_open_eligible",
        "target_close_sealed",
        "target_effective_limit_up",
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
    """Return the stable fingerprint of the ordered dataset schema."""
    payload = json.dumps(
        {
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


def build_dataset_state(
    history_path: Path,
    daily_path: Path,
    *,
    completed_signal_date: date | None,
    database_start_date: date | None,
    database_end_date: date | None,
    processed_signal_dates: tuple[date, ...],
    mode: str,
) -> dict[str, object]:
    """Build the persisted state object for already-written CSV files."""
    history_rows, latest_history_date = _validate_csv(history_path, HISTORY_COLUMNS)
    daily_rows, latest_daily_date = _validate_csv(daily_path, DAILY_COLUMNS)
    history_fingerprint = file_fingerprint(history_path)
    daily_fingerprint = file_fingerprint(daily_path)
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
        "artifacts": {
            "history": history_fingerprint,
            "daily": daily_fingerprint,
        },
        "history_sha256": history_fingerprint["sha256"],
        "history_size": history_fingerprint["size"],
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
    try:
        header = tuple(pd.read_csv(path, nrows=0).columns.astype(str))
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise ArtifactValidationError(f"dataset CSV cannot be read: {path.name}") from exc
    if header != columns:
        raise ArtifactValidationError(f"dataset CSV columns mismatch: {path.name}")

    row_count = 0
    latest_date: date | None = None
    previous_key: tuple[date, str] | None = None
    seen_keys: set[tuple[date, str]] = set()
    try:
        chunks = pd.read_csv(path, chunksize=_CSV_CHUNK_SIZE)
        for chunk in chunks:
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
                if key in seen_keys:
                    raise ArtifactValidationError(
                        f"dataset CSV contains duplicate keys: {path.name}"
                    )
                if previous_key is not None and key < previous_key:
                    raise ArtifactValidationError(f"dataset CSV is not stably sorted: {path.name}")
                seen_keys.add(key)
                previous_key = key
            row_count += len(chunk.index)
            chunk_latest = date_values.max().date()
            if latest_date is None or chunk_latest > latest_date:
                latest_date = chunk_latest
    except ArtifactValidationError:
        raise
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise ArtifactValidationError(f"dataset CSV cannot be read: {path.name}") from exc

    if columns == DAILY_COLUMNS and len({key[0] for key in seen_keys}) > 1:
        raise ArtifactValidationError("daily CSV must contain one signal date")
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
            invalid = invalid & ~text_values.isin(("true", "false"))
        if invalid.any():
            raise ArtifactValidationError(f"dataset CSV contains non-numeric values: {name}")
        numeric_array = numeric.to_numpy(dtype="float64", na_value=np.nan)
        if np.isinf(numeric_array).any():
            raise ArtifactValidationError(f"dataset CSV contains infinite values: {name}")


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
    if state.get("mode") not in ("full", "incremental"):
        raise ArtifactValidationError("dataset state mode is invalid")
    for name, expected in expected_lists.items():
        value = state.get(name)
        if not isinstance(value, (list, tuple)) or tuple(value) != expected:
            raise ArtifactValidationError(f"dataset state columns mismatch: {name}")
    if state.get("schema_fingerprint") != schema_fingerprint():
        raise ArtifactValidationError("dataset schema fingerprint mismatch")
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

    artifacts = state.get("artifacts")
    if not isinstance(artifacts, dict):
        raise ArtifactValidationError("dataset state artifact fingerprints are missing")
    for name, path in (("history", history_path), ("daily", daily_path)):
        metadata = artifacts.get(name)
        if not isinstance(metadata, dict):
            raise ArtifactValidationError(f"dataset state fingerprint is missing: {name}")
        current = file_fingerprint(path)
        if (
            metadata.get("sha256") != current["sha256"]
            or metadata.get("size") != current["size"]
            or metadata.get("bytes") != current["bytes"]
        ):
            raise ArtifactValidationError(f"dataset state fingerprint mismatch: {name}")
        direct_hash = state.get(f"{name}_sha256")
        direct_size = state.get(f"{name}_size")
        if direct_hash != current["sha256"] or direct_size != current["size"]:
            raise ArtifactValidationError(f"dataset state direct fingerprint mismatch: {name}")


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
