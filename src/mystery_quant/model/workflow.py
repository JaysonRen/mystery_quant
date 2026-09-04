"""Fixed model training, close-time prediction, and calendar routing."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol, cast

import numpy as np
import numpy.typing as npt
import pandas as pd

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.dataset.artifacts import DatasetArtifactPaths, DatasetArtifactStore
from mystery_quant.model.artifacts import (
    CurrentModel,
    ModelArtifactError,
    ModelArtifactPaths,
    ModelArtifactStore,
    write_model_json,
)
from mystery_quant.model.backend import LightGBMBackend, RankingBackend, RankingModel
from mystery_quant.model.contract import (
    MODEL_CONTRACT_REVISION,
    MODEL_PARAMETERS,
    ModelPredictionResult,
    ModelTrainResult,
    feature_contract_fingerprint,
    label_contract_fingerprint,
    parameter_fingerprint,
)
from mystery_quant.model.data import PreparedModelData, prepare_model_data
from mystery_quant.model.evaluation import evaluate_rankings, stable_top
from mystery_quant.selection.dataset_contract import (
    DAILY_DISPLAY_COLUMNS,
    FEATURE_COLUMNS,
)

_PREDICTION_COLUMNS = (
    "signal_date",
    "ts_code",
    "rank",
    "score",
    *DAILY_DISPLAY_COLUMNS,
)


class ModelWorkflowError(DataError):
    """Raised when model training or prediction cannot satisfy its contract."""


class TrainWorkflow(Protocol):
    """Minimal training interface used by calendar routing."""

    def train(self) -> ModelTrainResult:
        """Train or skip an unchanged model."""


class PredictWorkflow(Protocol):
    """Minimal prediction interface used by calendar routing."""

    def predict(self) -> ModelPredictionResult:
        """Generate the close-time Top50 candidate file."""


class LimitUpModelTrainer:
    """Train the fixed LambdaRank recipe from compatible dataset artifacts."""

    def __init__(
        self,
        settings: Settings,
        *,
        backend: RankingBackend | None = None,
        dataset_paths: DatasetArtifactPaths | Path | None = None,
        model_paths: ModelArtifactPaths | Path | None = None,
    ) -> None:
        self.settings = settings
        self.backend = backend or LightGBMBackend()
        self.dataset_paths = _dataset_paths(settings, dataset_paths)
        self.model_paths = _model_paths(settings, model_paths)
        self.store = ModelArtifactStore(self.model_paths)

    def train(self) -> ModelTrainResult:
        """Train, validate, install, and point to one immutable model run."""
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        state = dict(snapshot.state)
        fingerprints = _fingerprints(state)
        current = self._compatible_current(fingerprints)
        if current is not None:
            training_dates = _metadata_dates(current.metadata, "training_dates")
            validation_dates = _metadata_dates(current.metadata, "validation_dates")
            return ModelTrainResult(
                "skipped_unchanged",
                current.run_id,
                current.model_path,
                current.metadata_path,
                current.validation_path,
                training_dates,
                validation_dates,
            )

        prepared = prepare_model_data(self.dataset_paths, state, self.model_paths.cache)
        model, best_iteration = self.backend.train(prepared)
        validation_rows = prepared.read_validation_rows()
        scores = _predict(model, validation_rows.loc[:, list(FEATURE_COLUMNS)])
        validation_report = evaluate_rankings(validation_rows, scores)
        run_id = _run_id(fingerprints["dataset_fingerprint"])
        metadata = self._metadata(run_id, fingerprints, prepared, best_iteration)
        run_path = self._install_run(run_id, model, metadata, validation_report)
        return ModelTrainResult(
            "trained",
            run_id,
            run_path / "model.txt",
            run_path / "metadata.json",
            run_path / "validation.json",
            prepared.training_dates,
            prepared.validation_dates,
        )

    def _compatible_current(self, fingerprints: Mapping[str, str]) -> CurrentModel | None:
        try:
            current = self.store.load_current()
            if any(current.pointer.get(name) != value for name, value in fingerprints.items()):
                return None
            model = self.backend.load(current.model_path)
            _minimal_prediction(model)
        except (ModelArtifactError, OSError, ValueError):
            return None
        return current

    def _metadata(
        self,
        run_id: str,
        fingerprints: Mapping[str, str],
        prepared: PreparedModelData,
        best_iteration: int,
    ) -> dict[str, object]:
        return {
            "model_contract_revision": MODEL_CONTRACT_REVISION,
            "run_id": run_id,
            **fingerprints,
            "features": list(FEATURE_COLUMNS),
            "parameters": MODEL_PARAMETERS,
            "training_dates": [value.isoformat() for value in prepared.training_dates],
            "validation_dates": [value.isoformat() for value in prepared.validation_dates],
            "train_groups": list(prepared.train_groups),
            "validation_groups": list(prepared.validation_groups),
            "best_iteration": best_iteration,
            "lightgbm_version": self.backend.version,
            "generated_at": datetime.now(UTC).isoformat(),
        }

    def _install_run(
        self,
        run_id: str,
        model: RankingModel,
        metadata: Mapping[str, object],
        validation_report: Mapping[str, object],
    ) -> Path:
        self.model_paths.runs.mkdir(parents=True, exist_ok=True)
        run_path = self.model_paths.run(run_id)
        if run_path.exists():
            raise ModelWorkflowError("immutable model run already exists")
        build_path = Path(tempfile.mkdtemp(prefix=".model-run-", dir=self.model_paths.runs))
        try:
            model.save_model(str(build_path / "model.txt"))
            write_model_json(build_path / "metadata.json", metadata)
            write_model_json(build_path / "validation.json", validation_report)
            loaded = self.backend.load(build_path / "model.txt")
            _minimal_prediction(loaded)
            os.replace(build_path, run_path)
            pointer = {
                name: metadata[name]
                for name in (
                    "run_id",
                    "dataset_fingerprint",
                    "dataset_schema_fingerprint",
                    "feature_contract_fingerprint",
                    "label_contract_fingerprint",
                    "parameter_fingerprint",
                )
            }
            self.store.update_current(pointer)
        except Exception as exc:
            shutil.rmtree(build_path, ignore_errors=True)
            raise ModelWorkflowError("model run installation failed") from exc
        return run_path


class LimitUpModelPredictor:
    """Load the current compatible model and write the stable close-time Top50."""

    def __init__(
        self,
        settings: Settings,
        *,
        backend: RankingBackend | None = None,
        dataset_paths: DatasetArtifactPaths | Path | None = None,
        model_paths: ModelArtifactPaths | Path | None = None,
        prediction_root: Path | None = None,
    ) -> None:
        self.backend = backend or LightGBMBackend()
        self.dataset_paths = _dataset_paths(settings, dataset_paths)
        self.model_paths = _model_paths(settings, model_paths)
        self.prediction_root = prediction_root or (
            resolve_project_path(settings.prediction_output_dir) / "limit_up"
        )

    def predict(self) -> ModelPredictionResult:
        """Score the latest daily dataset and atomically write at most 50 rows."""
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        current = ModelArtifactStore(self.model_paths).load_current()
        _validate_prediction_contract(current.metadata, snapshot.state)
        daily = pd.read_csv(self.dataset_paths.daily)
        if daily.empty:
            raise ModelWorkflowError("daily dataset contains no candidates")
        signal_dates = pd.to_datetime(daily["signal_date"], errors="raise").dt.date.unique()
        if len(signal_dates) != 1:
            raise ModelWorkflowError("daily dataset must contain one signal date")
        model = self.backend.load(current.model_path)
        scores = _predict(model, daily.loc[:, list(FEATURE_COLUMNS)])
        ranked = stable_top(daily.assign(score=scores), 50)
        ranked.insert(2, "rank", np.arange(1, len(ranked.index) + 1, dtype="int64"))
        output = ranked.loc[:, list(_PREDICTION_COLUMNS)]
        signal_date = cast(date, signal_dates[0])
        output_path = self.prediction_root / f"{signal_date:%Y%m%d}_watchlist.csv"
        _write_prediction(output_path, output)
        return ModelPredictionResult(
            "predicted",
            current.run_id,
            signal_date,
            output_path,
            len(output.index),
        )


@dataclass(frozen=True)
class DailyModelWorkflow:
    """Route an injected calendar day to prediction or training, never both."""

    trainer: TrainWorkflow
    predictor: PredictWorkflow
    is_trading_day: Callable[[date], bool]

    def run(self, run_date: date) -> ModelTrainResult | ModelPredictionResult:
        """Predict on trading days and train only on non-trading days."""
        if self.is_trading_day(run_date):
            return self.predictor.predict()
        return self.trainer.train()


def _dataset_paths(
    settings: Settings,
    value: DatasetArtifactPaths | Path | None,
) -> DatasetArtifactPaths:
    if isinstance(value, DatasetArtifactPaths):
        return value
    root = value or (resolve_project_path(settings.dataset_output_dir) / "limit_up")
    return DatasetArtifactPaths(root)


def _model_paths(
    settings: Settings,
    value: ModelArtifactPaths | Path | None,
) -> ModelArtifactPaths:
    if isinstance(value, ModelArtifactPaths):
        return value
    root = value or (resolve_project_path(settings.model_output_dir) / "limit_up")
    return ModelArtifactPaths(root)


def _fingerprints(state: Mapping[str, object]) -> dict[str, str]:
    dataset_fingerprint = state.get("dataset_fingerprint")
    schema_fingerprint = state.get("schema_fingerprint")
    if not isinstance(dataset_fingerprint, str) or not isinstance(schema_fingerprint, str):
        raise ModelWorkflowError("dataset fingerprints are missing")
    return {
        "dataset_fingerprint": dataset_fingerprint,
        "dataset_schema_fingerprint": schema_fingerprint,
        "feature_contract_fingerprint": feature_contract_fingerprint(),
        "label_contract_fingerprint": label_contract_fingerprint(),
        "parameter_fingerprint": parameter_fingerprint(),
    }


def _validate_prediction_contract(
    metadata: Mapping[str, object],
    state: Mapping[str, object],
) -> None:
    expected = _fingerprints(state)
    for name in (
        "dataset_schema_fingerprint",
        "feature_contract_fingerprint",
        "label_contract_fingerprint",
        "parameter_fingerprint",
    ):
        if metadata.get(name) != expected[name]:
            raise ModelWorkflowError(f"current model contract mismatch: {name}")
    if metadata.get("features") != list(FEATURE_COLUMNS):
        raise ModelWorkflowError("current model feature order mismatch")


def _predict(model: RankingModel, features: pd.DataFrame) -> npt.NDArray[np.float64]:
    scores = np.asarray(model.predict(features), dtype="float64").reshape(-1)
    if len(scores) != len(features.index) or not np.isfinite(scores).all():
        raise ModelWorkflowError("model prediction is invalid")
    return scores


def _minimal_prediction(model: RankingModel) -> None:
    frame = pd.DataFrame(np.zeros((1, len(FEATURE_COLUMNS))), columns=list(FEATURE_COLUMNS))
    _predict(model, frame)


def _metadata_dates(metadata: Mapping[str, object], name: str) -> tuple[date, ...]:
    values = metadata.get(name)
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise ModelArtifactError(f"model metadata dates are invalid: {name}")
    return tuple(date.fromisoformat(value) for value in values)


def _run_id(dataset_fingerprint: str) -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{timestamp}-{dataset_fingerprint[:12]}"


def _write_prediction(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        prefix=f".{path.stem}-", suffix=".csv", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as stream:
            frame.to_csv(stream, index=False, lineterminator="\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
