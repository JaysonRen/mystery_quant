"""Immutable model runs and atomic current-pointer management."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from mystery_quant.model.contract import MODEL_CONTRACT_REVISION
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS


class ModelArtifactError(ValueError):
    """Raised when model artifacts are missing or contract-incompatible."""


@dataclass(frozen=True)
class ModelArtifactPaths:
    """Fixed paths for the single platform ranking model."""

    root: Path

    @property
    def runs(self) -> Path:
        """Return the immutable runs directory."""
        return self.root / "runs"

    @property
    def cache(self) -> Path:
        """Return the file-backed training cache directory."""
        return self.root / "cache"

    @property
    def optimizations(self) -> Path:
        """Return the immutable optimization-report directory."""
        return self.root / "optimizations"

    @property
    def current(self) -> Path:
        """Return the atomic current-model pointer."""
        return self.root / "current.json"

    def run(self, run_id: str) -> Path:
        """Return one immutable run directory after validating its identifier."""
        if not run_id or Path(run_id).name != run_id or run_id.startswith("."):
            raise ModelArtifactError("model run id is invalid")
        return self.runs / run_id


@dataclass(frozen=True)
class CurrentModel:
    """Validated current pointer and its immutable run metadata."""

    run_id: str
    run_path: Path
    model_path: Path
    metadata_path: Path
    validation_path: Path
    pointer: Mapping[str, object]
    metadata: Mapping[str, object]


class ModelArtifactStore:
    """Read and atomically update the model pointer without mutating runs."""

    def __init__(self, paths: ModelArtifactPaths | Path) -> None:
        """Initialize an artifact store from fixed paths or a model root.

        Args:
            paths: Existing model paths or the root directory containing them.

        """
        self.paths = paths if isinstance(paths, ModelArtifactPaths) else ModelArtifactPaths(paths)

    def load_current(self) -> CurrentModel:
        """Load and validate the current pointer and referenced run."""
        pointer = _read_json(self.paths.current, "model pointer")
        run_id = pointer.get("run_id")
        if not isinstance(run_id, str):
            raise ModelArtifactError("model pointer run id is missing")
        run_path = self.paths.run(run_id)
        model_path = run_path / "model.txt"
        metadata_path = run_path / "metadata.json"
        validation_path = run_path / "validation.json"
        if not all(path.is_file() for path in (model_path, metadata_path, validation_path)):
            raise ModelArtifactError("current model run is incomplete")
        metadata = _read_json(metadata_path, "model metadata")
        _read_json(validation_path, "model validation")
        if metadata.get("model_contract_revision") != MODEL_CONTRACT_REVISION:
            raise ModelArtifactError("model contract revision mismatch")
        if metadata.get("features") != list(FEATURE_COLUMNS):
            raise ModelArtifactError("model feature order mismatch")
        for name in (
            "dataset_fingerprint",
            "dataset_schema_fingerprint",
            "feature_contract_fingerprint",
            "label_contract_fingerprint",
            "parameter_fingerprint",
        ):
            if pointer.get(name) != metadata.get(name):
                raise ModelArtifactError(f"model pointer fingerprint mismatch: {name}")
        if metadata.get("run_id") != run_id:
            raise ModelArtifactError("model metadata run id mismatch")
        return CurrentModel(
            run_id,
            run_path,
            model_path,
            metadata_path,
            validation_path,
            pointer,
            metadata,
        )

    def update_current(self, payload: Mapping[str, object]) -> None:
        """Durably replace ``current.json`` with a validated pointer payload."""
        self.paths.root.mkdir(parents=True, exist_ok=True)
        handle, temporary_name = tempfile.mkstemp(
            prefix=".current-", suffix=".json", dir=self.paths.root
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
                json.dump(payload, stream, ensure_ascii=True, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.paths.current)
        except Exception:
            temporary.unlink(missing_ok=True)
            raise


def write_model_json(path: Path, payload: Mapping[str, object]) -> None:
    """Write one JSON run artifact durably before immutable installation."""
    with path.open("w", encoding="utf-8", newline="") as stream:
        json.dump(payload, stream, ensure_ascii=True, indent=2, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _read_json(path: Path, kind: str) -> Mapping[str, object]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ModelArtifactError(f"{kind} cannot be read") from exc
    if not isinstance(value, dict):
        raise ModelArtifactError(f"{kind} must be an object")
    return value
