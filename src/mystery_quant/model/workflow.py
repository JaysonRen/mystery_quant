"""Model training, bounded optimization, prediction, and calendar routing."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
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
from mystery_quant.dataset.artifacts import (
    DatasetArtifactPaths,
    DatasetArtifactStore,
    mapping_fingerprint,
)
from mystery_quant.model.artifacts import (
    CurrentModel,
    ModelArtifactError,
    ModelArtifactPaths,
    ModelArtifactStore,
    write_model_json,
)
from mystery_quant.model.backend import (
    LightGBMBackend,
    RankingBackend,
    RankingBackendError,
    RankingModel,
    RankingTrainingResult,
)
from mystery_quant.model.contract import (
    DEFAULT_RECIPE,
    MODEL_CONTRACT_REVISION,
    TRAINING_LOG_PERIOD,
    TRAINING_SEMANTICS_REVISION,
    ModelPredictionResult,
    ModelRecipe,
    ModelTrainResult,
    feature_contract_fingerprint,
    label_contract_fingerprint,
    parameter_fingerprint,
    recipe_from_metadata,
)
from mystery_quant.model.data import (
    ModelCacheResult,
    PreparedModelData,
    TemporalFold,
    prepare_temporal_folds,
)
from mystery_quant.model.evaluation import (
    evaluate_rankings,
    paired_bootstrap_lower_bound,
    stable_top,
)
from mystery_quant.model.evidence import source_evidence
from mystery_quant.model.optimization import TemporalModelOptimizer
from mystery_quant.selection.dataset_contract import (
    DAILY_DISPLAY_COLUMNS,
    FEATURE_COLUMNS,
    LABEL_GAIN,
)
from mystery_quant.utils.adaptive_memory import AdaptiveChunkConfig, read_csv_adaptive

_PREDICTION_COLUMNS = (
    "signal_date",
    "ts_code",
    "rank",
    "score",
    *DAILY_DISPLAY_COLUMNS,
)
_PRIMARY_PROMOTION_METRIC = "opening_gate_precision_at_10"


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
    """Train the active recipe or run bounded temporal optimization."""

    def __init__(
        self,
        settings: Settings,
        *,
        backend: RankingBackend | None = None,
        dataset_paths: DatasetArtifactPaths | Path | None = None,
        model_paths: ModelArtifactPaths | Path | None = None,
        progress_callback: Callable[[str], None] | None = None,
    ) -> None:
        """Initialize a trainer around settings and injectable model boundaries.

        Args:
            settings: Project settings controlling dataset and model output paths.
            backend: Optional ranking backend used for training and optimization.
            dataset_paths: Optional dataset artifact paths override.
            model_paths: Optional model artifact paths override.
            progress_callback: Optional callback for training progress messages.

        """
        self.settings = settings
        self.backend = backend or LightGBMBackend()
        self.dataset_paths = _dataset_paths(settings, dataset_paths)
        self.model_paths = _model_paths(settings, model_paths)
        self.store = ModelArtifactStore(self.model_paths)
        self.progress_callback = progress_callback or (lambda message: None)

    def train(
        self,
        *,
        optimize: bool = False,
        show_progress: bool = True,
    ) -> ModelTrainResult:
        """Train, validate, and optionally optimize without touching raw data."""
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        state = dict(snapshot.state)
        current = self._load_current()
        if optimize:
            return self._optimize(state, current, show_progress=show_progress)

        recipe = _current_recipe(current) if current is not None else DEFAULT_RECIPE
        fingerprints = _fingerprints(state, recipe)
        compatible = self._compatible_current(current, fingerprints)
        if compatible is not None:
            return _existing_result(compatible, recipe)

        cache = self._prepare_cache(state, show_progress=show_progress)
        prepared = _cache_prepared(cache)
        self._report_training_start(
            prepared,
            recipe,
            dataset_fingerprint=fingerprints["dataset_fingerprint"],
        )
        try:
            trained = self.backend.train(
                prepared,
                recipe,
                show_progress=show_progress,
                cache=cache,
            )
        except RankingBackendError as exc:
            raise ModelWorkflowError("model training failed") from exc
        validation_rows = prepared.read_validation_rows()
        validation_report = _validation_report(trained, validation_rows)
        run_id = _run_id(fingerprints["dataset_fingerprint"])
        metadata = self._metadata(run_id, fingerprints, prepared, trained, recipe)
        run_path = self._install_run(
            run_id,
            trained,
            metadata,
            validation_report,
            update_current=True,
        )
        return ModelTrainResult(
            "trained",
            run_id,
            run_path / "model.txt",
            run_path / "metadata.json",
            run_path / "validation.json",
            prepared.training_dates,
            prepared.validation_dates,
            validation_report,
            recipe.recipe_id,
            run_id,
        )

    def prepare_cache(
        self,
        *,
        show_progress: bool = True,
        include_folds: bool = False,
    ) -> ModelCacheResult:
        """Prepare the current model-data cache without creating model artifacts."""
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        state = dict(snapshot.state)
        cache = self._prepare_cache(state, show_progress=show_progress, retain_datasets=False)
        if include_folds:
            self._prepare_folds(state, _cache_prepared(cache), show_progress=show_progress)
        return cache

    def _prepare_folds(
        self,
        state: Mapping[str, object],
        prepared: PreparedModelData,
        *,
        show_progress: bool,
    ) -> tuple[TemporalFold, ...]:
        folds = prepare_temporal_folds(self.dataset_paths, prepared)
        return self.backend.prepare_folds(
            self.dataset_paths.history,
            folds,
            prepared.train_path.parent,
            str(state["dataset_fingerprint"]),
            str(state["schema_fingerprint"]),
            progress_callback=self.progress_callback if show_progress else None,
        )

    def _prepare_cache(
        self,
        state: Mapping[str, object],
        *,
        show_progress: bool,
        retain_datasets: bool = False,
    ) -> ModelCacheResult:
        try:
            return self.backend.prepare_cache(
                self.dataset_paths,
                state,
                self.model_paths.cache,
                progress_callback=self.progress_callback if show_progress else None,
                retain_datasets=retain_datasets,
            )
        except RankingBackendError as exc:
            raise ModelWorkflowError("model cache preparation failed") from exc

    def _optimize(
        self,
        state: Mapping[str, object],
        current: CurrentModel | None,
        *,
        show_progress: bool,
    ) -> ModelTrainResult:
        if current is None:
            raise ModelWorkflowError("optimization requires a current baseline model")
        _validate_model_contract(current.metadata)
        session_factory = getattr(self.backend, "tuning_session", None)
        if not callable(session_factory):
            raise ModelWorkflowError("model backend does not support optimization")

        preparation_started = time.monotonic()
        cache = self._prepare_cache(state, show_progress=show_progress)
        prepared = _cache_prepared(cache)
        folds = self._prepare_folds(state, prepared, show_progress=show_progress)
        preparation_seconds = time.monotonic() - preparation_started
        self.progress_callback(
            f"model-optimize status=started dataset={str(state['dataset_fingerprint'])[:12]} "
            f"training_dates={len(prepared.training_dates)} "
            f"validation_dates={len(prepared.validation_dates)} "
            f"training_rows={sum(prepared.train_groups)} "
            f"validation_rows={sum(prepared.validation_groups)}"
        )
        session = session_factory(prepared, cache=cache)
        outcome = TemporalModelOptimizer(
            session,
            folds,
            progress_callback=self.progress_callback,
            show_progress=show_progress,
        ).run()
        optimization_id = _run_id(str(state["dataset_fingerprint"]))
        report: dict[str, object] = {
            "training_semantics_revision": TRAINING_SEMANTICS_REVISION,
            "source_evidence": source_evidence(),
            "optimization_id": optimization_id,
            "dataset_fingerprint": state["dataset_fingerprint"],
            "outer_validation_dates": [value.isoformat() for value in prepared.validation_dates],
            "cache": cache.as_dict(),
            "inner": outcome.as_dict(),
            "cache_preparation_seconds": preparation_seconds,
        }
        current_validation = self._evaluate_current(current, prepared)

        if not outcome.has_improving_candidate:
            report["promotion"] = {
                "accepted": False,
                "reasons": ["no_inner_candidate_passed"],
            }
            report_path = self._write_optimization_report(optimization_id, report)
            return ModelTrainResult(
                "optimized_rejected",
                current.run_id,
                current.model_path,
                current.metadata_path,
                current.validation_path,
                prepared.training_dates,
                prepared.validation_dates,
                current_validation,
                _current_recipe(current).recipe_id,
                current.run_id,
                report_path,
                report,
            )

        selected = outcome.selected_recipe
        self._report_training_start(
            prepared,
            selected,
            dataset_fingerprint=str(state["dataset_fingerprint"]),
            prefix="model-optimize-outer",
        )
        try:
            trained = session.train_outer(selected, show_progress=show_progress)
        except RankingBackendError as exc:
            raise ModelWorkflowError("optimized outer training failed") from exc
        validation_rows = prepared.read_validation_rows()
        candidate_validation = _validation_report(trained, validation_rows)
        promotion = _promotion_decision(candidate_validation, current_validation)
        fingerprints = _fingerprints(state, selected)
        run_id = _run_id(fingerprints["dataset_fingerprint"])
        metadata = self._metadata(run_id, fingerprints, prepared, trained, selected)
        run_path = self._install_run(
            run_id,
            trained,
            metadata,
            candidate_validation,
            update_current=False,
        )
        report["outer"] = {
            "current_run_id": current.run_id,
            "candidate_run_id": run_id,
            "current_validation": current_validation,
            "candidate_validation": candidate_validation,
        }
        report["promotion"] = promotion
        report_path = self._write_optimization_report(optimization_id, report)
        accepted = bool(promotion["accepted"])
        if accepted:
            self.store.update_current(_pointer_payload(metadata))
        return ModelTrainResult(
            "optimized_promoted" if accepted else "optimized_rejected",
            run_id,
            run_path / "model.txt",
            run_path / "metadata.json",
            run_path / "validation.json",
            prepared.training_dates,
            prepared.validation_dates,
            candidate_validation,
            selected.recipe_id,
            run_id if accepted else current.run_id,
            report_path,
            report,
        )

    def _load_current(self) -> CurrentModel | None:
        try:
            current = self.store.load_current()
            model = self.backend.load(current.model_path)
            _minimal_prediction(model)
            _current_recipe(current)
        except (ModelArtifactError, OSError, ValueError):
            return None
        return current

    def _compatible_current(
        self,
        current: CurrentModel | None,
        fingerprints: Mapping[str, str],
    ) -> CurrentModel | None:
        if current is None:
            return None
        if current.metadata.get("training_semantics_revision") != TRAINING_SEMANTICS_REVISION:
            return None
        if any(current.pointer.get(name) != value for name, value in fingerprints.items()):
            return None
        return current

    def _evaluate_current(
        self,
        current: CurrentModel,
        prepared: PreparedModelData,
    ) -> dict[str, object]:
        rows = prepared.read_validation_rows()
        model = self.backend.load(current.model_path)
        scores = _predict(model, rows.loc[:, list(FEATURE_COLUMNS)])
        return evaluate_rankings(rows, scores)

    def _report_training_start(
        self,
        prepared: PreparedModelData,
        recipe: ModelRecipe,
        *,
        dataset_fingerprint: str,
        prefix: str = "model-train",
    ) -> None:
        self.progress_callback(
            f"{prefix} dataset={dataset_fingerprint[:12]} recipe_id={recipe.recipe_id} "
            f"train={prepared.training_dates[0]}:{prepared.training_dates[-1]} "
            f"validation={prepared.validation_dates[0]}:{prepared.validation_dates[-1]} "
            f"training_rows={sum(prepared.train_groups)} "
            f"validation_rows={sum(prepared.validation_groups)}"
        )

    def _metadata(
        self,
        run_id: str,
        fingerprints: Mapping[str, str],
        prepared: PreparedModelData,
        trained: RankingTrainingResult,
        recipe: ModelRecipe,
    ) -> dict[str, object]:
        return {
            "model_contract_revision": MODEL_CONTRACT_REVISION,
            "training_semantics_revision": TRAINING_SEMANTICS_REVISION,
            "training_evidence": dict(trained.evidence),
            "source_evidence": source_evidence(),
            "run_id": run_id,
            **fingerprints,
            "features": list(FEATURE_COLUMNS),
            "parameters": dict(recipe.parameters),
            "recipe": recipe.as_dict(),
            "training_dates": [value.isoformat() for value in prepared.training_dates],
            "validation_dates": [value.isoformat() for value in prepared.validation_dates],
            "train_groups": list(prepared.train_groups),
            "validation_groups": list(prepared.validation_groups),
            "best_iteration": trained.best_iteration,
            "lightgbm_version": self.backend.version,
            "generated_at": datetime.now(UTC).isoformat(),
        }

    def _install_run(
        self,
        run_id: str,
        trained: RankingTrainingResult,
        metadata: Mapping[str, object],
        validation_report: Mapping[str, object],
        *,
        update_current: bool,
    ) -> Path:
        self.model_paths.runs.mkdir(parents=True, exist_ok=True)
        run_path = self.model_paths.run(run_id)
        if run_path.exists():
            raise ModelWorkflowError("immutable model run already exists")
        build_path = Path(tempfile.mkdtemp(prefix=".model-run-", dir=self.model_paths.runs))
        try:
            trained.model.save_model(str(build_path / "model.txt"))
            write_model_json(build_path / "metadata.json", metadata)
            write_model_json(build_path / "validation.json", validation_report)
            write_model_json(
                build_path / "training_history.json",
                {
                    "best_iteration": trained.best_iteration,
                    "log_period": TRAINING_LOG_PERIOD,
                    "evaluation": {
                        dataset: {metric: list(values) for metric, values in metrics.items()}
                        for dataset, metrics in trained.evaluation_history.items()
                    },
                },
            )
            loaded = self.backend.load(build_path / "model.txt")
            _minimal_prediction(loaded)
            os.replace(build_path, run_path)
            if update_current:
                self.store.update_current(_pointer_payload(metadata))
        except Exception as exc:
            shutil.rmtree(build_path, ignore_errors=True)
            raise ModelWorkflowError("model run installation failed") from exc
        return run_path

    def _write_optimization_report(
        self,
        optimization_id: str,
        report: Mapping[str, object],
    ) -> Path:
        root = self.model_paths.optimizations
        root.mkdir(parents=True, exist_ok=True)
        output = root / optimization_id
        if output.exists():
            raise ModelWorkflowError("immutable optimization report already exists")
        build = Path(tempfile.mkdtemp(prefix=".model-optimization-", dir=root))
        try:
            write_model_json(build / "report.json", report)
            os.replace(build, output)
        except Exception as exc:
            shutil.rmtree(build, ignore_errors=True)
            raise ModelWorkflowError("optimization report installation failed") from exc
        return output / "report.json"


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
        """Initialize a predictor around settings and an injectable backend.

        Args:
            settings: Project settings controlling dataset and model paths.
            backend: Optional ranking backend used only for loading and prediction.
            dataset_paths: Optional dataset artifact paths override.
            model_paths: Optional model artifact paths override.
            prediction_root: Optional output directory for prediction watchlists.

        """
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
        daily = read_csv_adaptive(
            self.dataset_paths.daily,
            config=AdaptiveChunkConfig(
                min_units=2_048,
                max_units=100_000,
                initial_units=100_000,
            ),
        )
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


def _fingerprints(
    state: Mapping[str, object],
    recipe: ModelRecipe,
) -> dict[str, str]:
    dataset_fingerprint = state.get("dataset_fingerprint")
    schema_fingerprint = state.get("schema_fingerprint")
    if not isinstance(dataset_fingerprint, str) or not isinstance(schema_fingerprint, str):
        raise ModelWorkflowError("dataset fingerprints are missing")
    return {
        "dataset_fingerprint": dataset_fingerprint,
        "dataset_schema_fingerprint": schema_fingerprint,
        "feature_contract_fingerprint": feature_contract_fingerprint(),
        "label_contract_fingerprint": label_contract_fingerprint(),
        "parameter_fingerprint": parameter_fingerprint(recipe),
    }


def _validate_prediction_contract(
    metadata: Mapping[str, object],
    state: Mapping[str, object],
) -> None:
    _validate_model_contract(metadata)
    expected = _fingerprints(state, recipe_from_metadata(metadata))
    for name in (
        "dataset_schema_fingerprint",
        "feature_contract_fingerprint",
        "label_contract_fingerprint",
    ):
        if metadata.get(name) != expected[name]:
            raise ModelWorkflowError(f"current model contract mismatch: {name}")
    if not model_dataset_history_is_compatible(metadata, state):
        raise ModelWorkflowError("current model contract mismatch: dataset_fingerprint")


def validate_prediction_contract(
    metadata: Mapping[str, object],
    state: Mapping[str, object],
) -> None:
    """Validate a saved model against a current dataset, including frozen runs."""
    _validate_prediction_contract(metadata, state)


def model_dataset_history_is_compatible(
    metadata: Mapping[str, object],
    state: Mapping[str, object],
) -> bool:
    """Return whether a model matches the dataset or its unchanged historical prefix."""
    dataset_fingerprint = state.get("dataset_fingerprint")
    if metadata.get("dataset_fingerprint") == dataset_fingerprint:
        return isinstance(dataset_fingerprint, str) and bool(dataset_fingerprint)
    try:
        historical_fingerprint = _historical_prefix_fingerprint(metadata, state)
    except (KeyError, ModelWorkflowError, TypeError, ValueError):
        return False
    return metadata.get("dataset_fingerprint") == historical_fingerprint


def _historical_prefix_fingerprint(
    metadata: Mapping[str, object],
    state: Mapping[str, object],
) -> str:
    validation_dates = _metadata_dates(metadata, "validation_dates")
    if not validation_dates:
        raise ModelWorkflowError("model metadata has no validation dates")
    statistics = state.get("date_statistics")
    schema = state.get("schema_fingerprint")
    if not isinstance(statistics, dict) or not isinstance(schema, str):
        raise ModelWorkflowError("dataset history fingerprints are missing")
    cutoff = validation_dates[-1].isoformat()
    dates: dict[str, object] = {}
    for name, value in sorted(statistics.items()):
        if not isinstance(name, str) or not isinstance(value, dict):
            raise ModelWorkflowError("dataset history fingerprints are invalid")
        if name <= cutoff and value.get("history_rows", 0) > 0:
            dates[name] = value.get("content_fingerprint")
    return mapping_fingerprint({"schema": schema, "dates": dates})


def _validate_model_contract(metadata: Mapping[str, object]) -> None:
    if metadata.get("model_contract_revision") != MODEL_CONTRACT_REVISION:
        raise ModelWorkflowError("current model contract revision mismatch")
    if metadata.get("features") != list(FEATURE_COLUMNS):
        raise ModelWorkflowError("current model feature order mismatch")
    try:
        recipe_from_metadata(metadata)
    except ValueError as exc:
        raise ModelWorkflowError("current model recipe is invalid") from exc


def _current_recipe(current: CurrentModel) -> ModelRecipe:
    try:
        return recipe_from_metadata(current.metadata)
    except ValueError as exc:
        raise ModelArtifactError("current model recipe is invalid") from exc


def _existing_result(current: CurrentModel, recipe: ModelRecipe) -> ModelTrainResult:
    return ModelTrainResult(
        "skipped_unchanged",
        current.run_id,
        current.model_path,
        current.metadata_path,
        current.validation_path,
        _metadata_dates(current.metadata, "training_dates"),
        _metadata_dates(current.metadata, "validation_dates"),
        _read_json(current.validation_path, "model validation"),
        recipe.recipe_id,
        current.run_id,
    )


def _validation_report(
    trained: RankingTrainingResult,
    validation_rows: pd.DataFrame,
) -> dict[str, object]:
    started = time.monotonic()
    scores = _predict(trained.model, validation_rows.loc[:, list(FEATURE_COLUMNS)])
    prediction_seconds = time.monotonic() - started
    started = time.monotonic()
    report = evaluate_rankings(validation_rows, scores)
    report["training_evidence"] = dict(trained.evidence)
    report["timings"] = {
        "prediction_seconds": prediction_seconds,
        "evaluation_seconds": time.monotonic() - started,
    }
    relevance = pd.to_numeric(validation_rows["target_relevance"], errors="raise").astype(int)
    relevance_counts = relevance.value_counts().reindex(range(len(LABEL_GAIN)), fill_value=0)
    report["label_distribution"] = {
        str(label): int(count) for label, count in relevance_counts.items()
    }
    ordered = sorted(
        trained.feature_importance,
        key=lambda item: (-_as_float(item["gain"]), str(item["feature"])),
    )
    ordered_by_split = sorted(
        trained.feature_importance,
        key=lambda item: (-_as_float(item["split"]), str(item["feature"])),
    )
    total_gain = sum(_as_float(item["gain"]) for item in ordered)
    report["feature_importance"] = list(ordered)
    report["feature_importance_by_split"] = list(ordered_by_split)
    report["feature_gain_concentration"] = {
        f"top_{limit}": (
            sum(_as_float(item["gain"]) for item in ordered[:limit]) / total_gain
            if total_gain > 0.0
            else 0.0
        )
        for limit in (1, 3, 5, 10, 20)
    }
    return report


def _promotion_decision(
    candidate: Mapping[str, object],
    current: Mapping[str, object],
) -> dict[str, object]:
    candidate_model = _report_model(candidate)
    current_model = _report_model(current)
    candidate_daily = _report_daily(candidate)
    current_daily = _report_daily(current)
    lower_bound = paired_bootstrap_lower_bound(
        candidate_daily,
        current_daily,
        _PRIMARY_PROMOTION_METRIC,
    )
    deltas = {
        name: _as_float(candidate_model[name]) - _as_float(current_model[name])
        for name in (
            _PRIMARY_PROMOTION_METRIC,
            "precision_at_10",
            "top50_recall",
            "ndcg_at_50",
            "ineligible_sealed_top10_ratio",
            "growth_board_top50_recall",
        )
    }
    checks = {
        "opening_gate_bootstrap_lower_bound_positive": lower_bound > 0.0,
        "precision_at_10_noninferior": deltas["precision_at_10"] >= -0.005,
        "top50_recall_noninferior": deltas["top50_recall"] >= -0.005,
        "ndcg_at_50_noninferior": deltas["ndcg_at_50"] >= -0.01,
        "ineligible_sealed_top10_nonincreasing": (deltas["ineligible_sealed_top10_ratio"] <= 0.0),
        "growth_board_top50_recall_noninferior": (deltas["growth_board_top50_recall"] >= 0.0),
    }
    return {
        "accepted": all(checks.values()),
        "primary_metric": _PRIMARY_PROMOTION_METRIC,
        "bootstrap_quantile": 0.10,
        "bootstrap_lower_bound": lower_bound,
        "deltas": deltas,
        "checks": checks,
        "reasons": [name for name, passed in checks.items() if not passed],
    }


def _report_model(report: Mapping[str, object]) -> Mapping[str, object]:
    value = report.get("model")
    if not isinstance(value, dict):
        raise ModelWorkflowError("validation model metrics are invalid")
    return value


def _report_daily(report: Mapping[str, object]) -> list[dict[str, object]]:
    value = report.get("daily")
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ModelWorkflowError("validation daily metrics are invalid")
    return value


def _as_float(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ModelWorkflowError("validation metric is invalid")
    return float(value)


def _pointer_payload(metadata: Mapping[str, object]) -> dict[str, object]:
    return {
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


def _cache_prepared(cache: ModelCacheResult) -> PreparedModelData:
    if cache.prepared is None:
        raise ModelWorkflowError("model cache did not return prepared data")
    return cache.prepared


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


def _read_json(path: Path, kind: str) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ModelArtifactError(f"{kind} cannot be read") from exc
    if not isinstance(value, dict):
        raise ModelArtifactError(f"{kind} must be an object")
    return value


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
