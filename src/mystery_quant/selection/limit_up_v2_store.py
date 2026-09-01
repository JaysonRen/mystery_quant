"""Shared memmap-backed feature storage for the limit_up_v2 dataset."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Final, cast
from uuid import uuid4

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_sequence import SEQUENCE_BATCH_ROWS
from mystery_quant.selection.limit_up_v2_contract import (
    BASE_FEATURE_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_VERSION,
    EXTRA_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    feature_contract_fingerprint,
)

MANIFEST_FILENAME: Final[str] = "dataset.manifest.json"
LABELS_FILENAME: Final[str] = "labels.npy"
LABEL_STATUS_FILENAME: Final[str] = "label_status.npy"
EXTRA_FEATURES_FILENAME: Final[str] = "extra_features.npy"
TAIL_DATES_FILENAME: Final[str] = "tail_signal_dates.npy"
TAIL_CODES_FILENAME: Final[str] = "tail_ts_codes.npy"
TAIL_FEATURES_FILENAME: Final[str] = "tail_base_features.npy"
CODE_DTYPE: Final[str] = "S12"


@dataclass(frozen=True)
class SharedFeatureCache:
    """Validated read-only v1 point-in-time feature cache."""

    path: Path
    schema_fingerprint: str
    key_fingerprint: str
    rows: int
    signal_dates: NDArray[np.datetime64]
    ts_codes: NDArray[np.bytes_]
    features: NDArray[np.float32]

    @classmethod
    def load(
        cls,
        path: Path,
        *,
        rows: int | None = None,
        max_date: np.datetime64 | None = None,
    ) -> SharedFeatureCache:
        """Open a compatible shared feature cache without copying its arrays."""
        manifest_path = path / "manifest.json"
        required = {
            "signal_dates": path / "signal_dates.npy",
            "ts_codes": path / "ts_codes.npy",
            "features": path / "features.npy",
        }
        if not manifest_path.is_file() or any(not value.is_file() for value in required.values()):
            raise FileNotFoundError(f"compatible v1 feature cache not found: {path}")
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("shared feature cache manifest must be a JSON object")
        columns = tuple(str(value) for value in payload.get("feature_columns", []))
        if columns != BASE_FEATURE_COLUMNS:
            raise ValueError("shared feature cache columns do not match v2 base features")
        packed_rows = int(payload.get("packed_rows", 0))
        if packed_rows <= 0:
            raise ValueError("shared feature cache has no rows")
        all_dates = np.load(required["signal_dates"], mmap_mode="r", allow_pickle=False)
        normalized_dates = cast(
            NDArray[np.datetime64],
            all_dates[:packed_rows].astype("datetime64[D]", copy=False),
        )
        selected_rows = packed_rows if rows is None else rows
        if max_date is not None:
            max_rows = int(normalized_dates.searchsorted(max_date, side="right"))
            selected_rows = min(selected_rows, max_rows)
        if selected_rows <= 0 or selected_rows > packed_rows:
            raise ValueError("shared feature cache row prefix is invalid")
        dates = all_dates[:selected_rows]
        codes = np.load(required["ts_codes"], mmap_mode="r", allow_pickle=False)[:selected_rows]
        features = np.load(required["features"], mmap_mode="r", allow_pickle=False)[:selected_rows]
        if dates.shape != (selected_rows,) or codes.shape != (selected_rows,):
            raise ValueError("shared feature cache key arrays are misaligned")
        if features.shape != (selected_rows, len(BASE_FEATURE_COLUMNS)):
            raise ValueError("shared feature cache matrix is misaligned")
        normalized_codes = codes if codes.dtype.kind == "S" else codes.astype(CODE_DTYPE)
        normalized_date_view = dates.astype("datetime64[D]", copy=False)
        normalized_code_view = normalized_codes.astype(CODE_DTYPE, copy=False)
        key_fingerprint = _validate_and_hash_keys(normalized_date_view, normalized_code_view)
        return cls(
            path.resolve(),
            str(payload.get("schema_fingerprint", "")),
            key_fingerprint,
            selected_rows,
            normalized_date_view,
            normalized_code_view,
            features.astype(np.float32, copy=False),
        )


class CompositeFeatureSource:
    """Logical base-cache, tail, and daily rows used for extension generation."""

    def __init__(
        self,
        shared: SharedFeatureCache,
        tail_dates: NDArray[np.datetime64],
        tail_codes: NDArray[np.bytes_],
        tail_features: NDArray[np.float32],
        daily_dates: NDArray[np.datetime64] | None = None,
        daily_codes: NDArray[np.bytes_] | None = None,
        daily_features: NDArray[np.float32] | None = None,
    ) -> None:
        self._shared = shared
        self._tail_dates = tail_dates.astype("datetime64[D]", copy=False)
        self._tail_codes = tail_codes.astype(CODE_DTYPE, copy=False)
        self._tail_features = tail_features.astype(np.float32, copy=False)
        self._daily_dates = _empty_dates() if daily_dates is None else daily_dates
        self._daily_codes = _empty_codes() if daily_codes is None else daily_codes
        self._daily_features = (
            _empty_features() if daily_features is None else daily_features.astype(np.float32)
        )
        if not (
            len(self._tail_dates) == len(self._tail_codes) == len(self._tail_features)
            and len(self._daily_dates) == len(self._daily_codes) == len(self._daily_features)
        ):
            raise ValueError("composite feature source rows are misaligned")
        if self._tail_features.shape != (len(self._tail_dates), len(BASE_FEATURE_COLUMNS)):
            raise ValueError("composite tail feature columns are incompatible")
        if self._daily_features.shape != (len(self._daily_dates), len(BASE_FEATURE_COLUMNS)):
            raise ValueError("composite daily feature columns are incompatible")
        _validate_key_block(self._tail_dates, self._tail_codes, "tail")
        _validate_key_block(self._daily_dates, self._daily_codes, "daily")
        history_last = self._shared.signal_dates[-1]
        if len(self._tail_dates):
            if self._tail_dates[0] <= history_last:
                raise ValueError("v2 tail keys must follow the shared cache prefix")
            history_last = self._tail_dates[-1]
        if len(self._daily_dates) and self._daily_dates[0] <= history_last:
            raise ValueError("v2 daily keys must follow all history keys")

    @property
    def history_rows(self) -> int:
        """Return shared plus tail history rows."""
        return self._shared.rows + len(self._tail_dates)

    @property
    def daily_rows(self) -> int:
        """Return prediction rows."""
        return len(self._daily_dates)

    @property
    def rows(self) -> int:
        """Return all rows consumed by the extension builder."""
        return self.history_rows + self.daily_rows

    def dates(self, start: int, stop: int) -> NDArray[np.datetime64]:
        """Read logical signal dates."""
        return cast(NDArray[np.datetime64], self._read(start, stop, "dates"))

    def codes(self, start: int, stop: int) -> NDArray[np.bytes_]:
        """Read logical stock codes."""
        return cast(NDArray[np.bytes_], self._read(start, stop, "codes"))

    def base_features(self, start: int, stop: int) -> NDArray[np.float32]:
        """Read logical base features."""
        return cast(NDArray[np.float32], self._read(start, stop, "features"))

    def _read(self, start: int, stop: int, kind: str) -> NDArray[Any]:
        if start < 0 or stop < start or stop > self.rows:
            raise IndexError("logical feature slice is out of bounds")
        arrays = self._arrays(kind)
        lengths = [len(array) for array in arrays]
        pieces: list[NDArray[Any]] = []
        offset = 0
        for array, length in zip(arrays, lengths, strict=True):
            local_start = max(start - offset, 0)
            local_stop = min(stop - offset, length)
            if local_start < local_stop:
                pieces.append(np.asarray(array[local_start:local_stop]))
            offset += length
            if offset >= stop:
                break
        if not pieces:
            return np.asarray(arrays[0][0:0])
        if len(pieces) == 1:
            return pieces[0]
        return np.concatenate(pieces, axis=0)

    def _arrays(self, kind: str) -> tuple[NDArray[Any], ...]:
        if kind == "dates":
            return self._shared.signal_dates, self._tail_dates, self._daily_dates
        if kind == "codes":
            return self._shared.ts_codes, self._tail_codes, self._daily_codes
        if kind == "features":
            return self._shared.features, self._tail_features, self._daily_features
        raise ValueError(f"unsupported logical array kind: {kind}")


@dataclass(frozen=True)
class V2DatasetStore:
    """Low-memory v2 history view over shared and independent feature blocks."""

    dataset_dir: Path
    manifest: dict[str, object]
    shared: SharedFeatureCache
    tail_dates: NDArray[np.datetime64]
    tail_codes: NDArray[np.bytes_]
    tail_features: NDArray[np.float32]
    labels: NDArray[np.int8]
    label_status: NDArray[np.uint8]
    extra_features: NDArray[np.float32]

    @classmethod
    def load(cls, dataset_dir: Path) -> V2DatasetStore:
        """Open and validate a built v2 feature view."""
        path = dataset_dir / MANIFEST_FILENAME
        if not path.is_file():
            raise FileNotFoundError(f"v2 dataset manifest not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("v2 dataset manifest must be a JSON object")
        if int(payload.get("contract_revision", 0)) != DATASET_CONTRACT_REVISION:
            raise ValueError("v2 dataset contract revision is incompatible")
        if tuple(payload.get("feature_columns", [])) != FEATURE_COLUMNS:
            raise ValueError("v2 dataset feature registry is incompatible")
        shared = SharedFeatureCache.load(
            Path(str(payload["shared_cache_dir"])),
            rows=int(payload.get("shared_rows", 0)),
        )
        if shared.schema_fingerprint != str(payload.get("shared_schema_fingerprint", "")):
            raise ValueError("shared feature cache fingerprint changed")
        if shared.key_fingerprint != str(payload.get("shared_key_fingerprint", "")):
            raise ValueError("shared feature cache key fingerprint changed")
        tail_dates = _load_array(dataset_dir / TAIL_DATES_FILENAME, "datetime64[D]")
        tail_codes = _load_array(dataset_dir / TAIL_CODES_FILENAME, CODE_DTYPE)
        tail_features = _load_array(dataset_dir / TAIL_FEATURES_FILENAME, np.float32)
        labels = _load_array(dataset_dir / LABELS_FILENAME, np.int8)
        status = _load_array(dataset_dir / LABEL_STATUS_FILENAME, np.uint8)
        extra = _load_array(dataset_dir / EXTRA_FEATURES_FILENAME, np.float32)
        history_rows = int(payload.get("history_rows", 0))
        tail_rows = int(payload.get("tail_rows", 0))
        if tail_dates.shape != (tail_rows,) or tail_codes.shape != (tail_rows,):
            raise ValueError("v2 tail key arrays are misaligned")
        if tail_features.shape != (tail_rows, len(BASE_FEATURE_COLUMNS)):
            raise ValueError("v2 tail base matrix is misaligned")
        if labels.shape != (history_rows,) or status.shape != (history_rows,):
            raise ValueError("v2 label arrays are misaligned")
        if extra.ndim != 2 or extra.shape[0] < history_rows:
            raise ValueError("v2 extension matrix is incomplete")
        if extra.shape[1] != len(EXTRA_FEATURE_COLUMNS):
            raise ValueError("v2 extension matrix columns are incompatible")
        if shared.rows + tail_rows != history_rows:
            raise ValueError("v2 shared and tail row counts do not form history")
        return cls(
            dataset_dir,
            cast(dict[str, object], payload),
            shared,
            tail_dates,
            tail_codes,
            tail_features,
            labels,
            status,
            extra[:history_rows],
        )

    @property
    def rows(self) -> int:
        """Return history rows including unknown labels."""
        return len(self.labels)

    @cached_property
    def signal_dates(self) -> NDArray[np.datetime64]:
        """Return an aligned logical date array."""
        if len(self.tail_dates) == 0:
            return self.shared.signal_dates
        return np.concatenate([self.shared.signal_dates, self.tail_dates])

    @cached_property
    def ts_codes(self) -> NDArray[np.bytes_]:
        """Return an aligned logical stock-code array."""
        if len(self.tail_codes) == 0:
            return self.shared.ts_codes
        return np.concatenate([self.shared.ts_codes, self.tail_codes])

    @property
    def dataset_fingerprint(self) -> str:
        """Return the immutable build fingerprint."""
        return str(self.manifest["dataset_fingerprint"])

    def read_feature_rows(
        self,
        rows: NDArray[np.int64],
        feature_names: tuple[str, ...],
    ) -> NDArray[np.float32]:
        """Materialize selected logical rows and columns for one batch."""
        if rows.ndim != 1:
            raise ValueError("feature row indices must be one-dimensional")
        base_names = [name for name in feature_names if name in BASE_FEATURE_COLUMNS]
        extra_names = [name for name in feature_names if name in EXTRA_FEATURE_COLUMNS]
        unknown = set(feature_names) - set(base_names) - set(extra_names)
        if unknown:
            raise ValueError(f"unknown v2 feature names: {sorted(unknown)}")
        output = np.empty((len(rows), len(feature_names)), dtype=np.float32)
        base_lookup = {name: index for index, name in enumerate(BASE_FEATURE_COLUMNS)}
        extra_lookup = {name: index for index, name in enumerate(EXTRA_FEATURE_COLUMNS)}
        base_rows = self._read_base_rows(rows) if base_names else None
        extra_rows = np.asarray(self.extra_features[rows]) if extra_names else None
        for target, name in enumerate(feature_names):
            if name in base_lookup:
                assert base_rows is not None
                output[:, target] = base_rows[:, base_lookup[name]]
            else:
                assert extra_rows is not None
                output[:, target] = extra_rows[:, extra_lookup[name]]
        return output

    def _read_base_rows(self, rows: NDArray[np.int64]) -> NDArray[np.float32]:
        output = np.empty((len(rows), len(BASE_FEATURE_COLUMNS)), dtype=np.float32)
        shared_mask = rows < self.shared.rows
        if bool(shared_mask.any()):
            output[shared_mask] = self.shared.features[rows[shared_mask]]
        if bool((~shared_mask).any()):
            output[~shared_mask] = self.tail_features[rows[~shared_mask] - self.shared.rows]
        return output


class V2FeatureSequence(lgb.Sequence):
    """LightGBM Sequence selecting logical v2 feature rows without a full copy."""

    batch_size = SEQUENCE_BATCH_ROWS

    def __init__(
        self,
        store: V2DatasetStore,
        row_indices: NDArray[np.int64],
        feature_names: tuple[str, ...],
        *,
        batch_size: int = SEQUENCE_BATCH_ROWS,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self._store = store
        self._rows = row_indices.astype(np.int64, copy=False)
        self._features = feature_names
        self.batch_size = batch_size

    def __len__(self) -> int:
        """Return selected logical rows."""
        return len(self._rows)

    def __getitem__(self, idx: int | slice | list[int]) -> NDArray[np.float64]:
        """Return requested rows as the float64 array required by LightGBM."""
        if isinstance(idx, (int, np.integer)):
            positions = np.asarray([int(idx)], dtype=np.int64)
            return np.asarray(
                self._store.read_feature_rows(self._rows[positions], self._features)[0],
                dtype=np.float64,
            )
        if isinstance(idx, slice):
            positions = np.arange(*idx.indices(len(self)), dtype=np.int64)
        elif isinstance(idx, list):
            positions = np.asarray(idx, dtype=np.int64)
        else:
            raise TypeError(f"unsupported Sequence index: {type(idx).__name__}")
        return np.ascontiguousarray(
            self._store.read_feature_rows(self._rows[positions], self._features),
            dtype=np.float64,
        )


def dataset_fingerprint(
    shared: SharedFeatureCache,
    tail_dates: NDArray[np.datetime64],
    tail_codes: NDArray[np.bytes_],
    labels: NDArray[np.int8],
) -> str:
    """Hash the source cache, ordered tail keys, labels, and feature contract."""
    digest = hashlib.sha256()
    digest.update(shared.schema_fingerprint.encode("utf-8"))
    digest.update(shared.key_fingerprint.encode("ascii"))
    digest.update(str(shared.rows).encode("ascii"))
    digest.update(feature_contract_fingerprint().encode("ascii"))
    digest.update(np.asarray(tail_dates, dtype="datetime64[D]").tobytes())
    digest.update(np.asarray(tail_codes, dtype=CODE_DTYPE).tobytes())
    digest.update(np.asarray(labels, dtype=np.int8).tobytes())
    return digest.hexdigest()


def write_manifest(path: Path, payload: dict[str, object]) -> None:
    """Atomically install a JSON manifest."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def build_manifest(
    shared: SharedFeatureCache,
    *,
    tail_rows: int,
    history_rows: int,
    daily_rows: int,
    labels: NDArray[np.int8],
    fingerprint: str,
    latest_date: str,
    latest_labeled_date: str | None,
) -> dict[str, object]:
    """Return the revision-2 v2 dataset manifest payload."""
    return {
        "dataset_version": DATASET_VERSION,
        "contract_revision": DATASET_CONTRACT_REVISION,
        "feature_contract_fingerprint": feature_contract_fingerprint(),
        "dataset_fingerprint": fingerprint,
        "shared_cache_dir": str(shared.path),
        "shared_schema_fingerprint": shared.schema_fingerprint,
        "shared_key_fingerprint": shared.key_fingerprint,
        "shared_rows": shared.rows,
        "tail_rows": tail_rows,
        "history_rows": history_rows,
        "daily_rows": daily_rows,
        "labeled_rows": int(np.isin(labels, (0, 1)).sum()),
        "positives": int((labels == 1).sum()),
        "latest_date": latest_date,
        "latest_labeled_date": latest_labeled_date,
        "base_feature_columns": list(BASE_FEATURE_COLUMNS),
        "extra_feature_columns": list(EXTRA_FEATURE_COLUMNS),
        "feature_columns": list(FEATURE_COLUMNS),
    }


def save_array(path: Path, values: NDArray[Any]) -> None:
    """Atomically save one numpy array."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as stream:
            np.save(stream, values, allow_pickle=False)
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _load_array(path: Path, dtype: object) -> NDArray[Any]:
    if not path.is_file():
        raise FileNotFoundError(f"v2 dataset array not found: {path}")
    array = np.load(path, mmap_mode="r", allow_pickle=False)
    return cast(NDArray[Any], array.astype(dtype, copy=False))


def _empty_dates() -> NDArray[np.datetime64]:
    return np.empty(0, dtype="datetime64[D]")


def _empty_codes() -> NDArray[np.bytes_]:
    return np.empty(0, dtype=CODE_DTYPE)


def _empty_features() -> NDArray[np.float32]:
    return np.empty((0, len(BASE_FEATURE_COLUMNS)), dtype=np.float32)


def _validate_and_hash_keys(dates: NDArray[np.datetime64], codes: NDArray[np.bytes_]) -> str:
    _validate_key_block(dates, codes, "shared cache")
    date_digest = hashlib.sha256()
    code_digest = hashlib.sha256()
    chunk_rows = 500_000
    for start in range(0, len(dates), chunk_rows):
        stop = min(start + chunk_rows, len(dates))
        date_digest.update(np.ascontiguousarray(dates[start:stop]).tobytes())
        code_digest.update(np.ascontiguousarray(codes[start:stop]).tobytes())
    combined = hashlib.sha256()
    combined.update(date_digest.digest())
    combined.update(code_digest.digest())
    combined.update(str(len(dates)).encode("ascii"))
    return combined.hexdigest()


def _validate_key_block(
    dates: NDArray[np.datetime64], codes: NDArray[np.bytes_], name: str
) -> None:
    if dates.shape != codes.shape:
        raise ValueError(f"{name} key arrays are misaligned")
    if len(dates) < 2:
        return
    if bool(np.any(dates[1:] < dates[:-1])):
        raise ValueError(f"{name} dates must be sorted")
    same_date = dates[1:] == dates[:-1]
    if bool(np.any(same_date & (codes[1:] <= codes[:-1]))):
        raise ValueError(f"{name} codes must be strictly sorted within each date")
