"""LightGBM boundary for fixed ranking training and prediction."""

from __future__ import annotations

import warnings
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

import lightgbm
import numpy as np
import numpy.typing as npt
import pandas as pd

from mystery_quant.model.contract import (
    BASELINE_RECIPE,
    TRAINING_LOG_PERIOD,
    ModelRecipe,
)
from mystery_quant.model.data import PreparedModelData, TemporalFold
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS


class RankingModel(Protocol):
    """Minimal trained-model interface used by artifact and prediction workflows."""

    def predict(self, frame: pd.DataFrame) -> npt.NDArray[np.float64]:
        """Return one score per input row."""

    def save_model(self, path: str) -> None:
        """Persist the model at ``path``."""


@dataclass(frozen=True)
class RankingTrainingResult:
    """Trained model plus reproducible diagnostics."""

    model: RankingModel
    best_iteration: int
    evaluation_history: Mapping[str, Mapping[str, tuple[float, ...]]]
    feature_importance: tuple[dict[str, object], ...]


class RankingBackend(Protocol):
    """Injectable model backend used by offline tests and production LightGBM."""

    @property
    def version(self) -> str:
        """Return the backend version recorded in model metadata."""

    def train(
        self,
        prepared: PreparedModelData,
        recipe: ModelRecipe = BASELINE_RECIPE,
        *,
        show_progress: bool = True,
    ) -> RankingTrainingResult:
        """Train one grouped ranking recipe."""

    def load(self, path: Path) -> RankingModel:
        """Load a persisted model."""


class RankingBackendError(ValueError):
    """Raised when LightGBM cannot prepare, train, or load a ranking model."""


class _LightGBMCallback(Protocol):
    """Structural type for LightGBM callbacks with scheduling attributes."""

    order: int
    before_iteration: bool

    def __call__(self, env: lightgbm.callback.CallbackEnv) -> None:
        """Handle one callback environment."""


class _OrderedEvaluationCallback:
    """Present selected metrics to one callback in contract order."""

    def __init__(
        self,
        callback: _LightGBMCallback,
        metric_names: tuple[str, ...],
        *,
        include_only: bool,
    ) -> None:
        self.callback = callback
        self.metric_names = metric_names
        self.include_only = include_only
        self.order = callback.order
        self.before_iteration = callback.before_iteration

    def __call__(self, env: lightgbm.callback.CallbackEnv) -> None:
        """Temporarily reorder evaluation results without mutating other callbacks."""
        original = env.evaluation_result_list
        if original is None:
            self.callback(env)
            return
        ordered = [
            item for metric_name in self.metric_names for item in original if item[1] == metric_name
        ]
        if not self.include_only:
            ordered.extend(item for item in original if item not in ordered)
        if not ordered:
            raise RankingBackendError("required LightGBM evaluation metric is missing")
        env.evaluation_result_list = ordered
        try:
            self.callback(env)
        finally:
            env.evaluation_result_list = original


class LightGBMBackend:
    """Production backend that reads bounded file-backed model inputs."""

    @property
    def version(self) -> str:
        """Return the installed LightGBM version."""
        return str(lightgbm.__version__)

    def train(
        self,
        prepared: PreparedModelData,
        recipe: ModelRecipe = BASELINE_RECIPE,
        *,
        show_progress: bool = True,
    ) -> RankingTrainingResult:
        """Train one LambdaRank recipe from prepared CSV files."""
        try:
            source = _file_dataset(prepared.train_path)
            source.set_group(list(prepared.train_groups))
            training, training_groups = _training_view(
                source,
                prepared.train_groups,
                recipe,
            )
            validation = lightgbm.Dataset(
                str(prepared.validation_path),
                params=_DATASET_PARAMETERS,
                feature_name=list(FEATURE_COLUMNS),
                reference=training,
                free_raw_data=False,
            )
            training.set_group(list(training_groups))
            validation.set_group(list(prepared.validation_groups))
            return _train_model(training, validation, recipe, show_progress=show_progress)
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM training failed") from exc

    def tuning_session(self, prepared: PreparedModelData) -> LightGBMTuningSession:
        """Construct one shared dataset for sequential temporal-fold trials."""
        return LightGBMTuningSession(prepared)

    def load(self, path: Path) -> RankingModel:
        """Load a LightGBM text model."""
        try:
            return cast(RankingModel, lightgbm.Booster(model_file=str(path)))
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM model loading failed") from exc


class LightGBMTuningSession:
    """Reuse one binned training dataset across bounded optimization trials."""

    def __init__(self, prepared: PreparedModelData) -> None:
        self.prepared = prepared
        try:
            self.source = _file_dataset(prepared.train_path)
            self.source.set_group(list(prepared.train_groups))
            self.source.construct()
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM tuning dataset failed") from exc

    def train_fold(
        self,
        fold: TemporalFold,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train one recipe on one expanding temporal fold."""
        try:
            group_start = _window_group_start(fold.train_groups, recipe)
            source_group_start = fold.train_group_start + group_start
            row_start = sum(self.prepared.train_groups[:source_group_start])
            row_end = sum(self.prepared.train_groups[: fold.train_group_end])
            validation_start = sum(self.prepared.train_groups[: fold.validation_group_start])
            validation_end = sum(self.prepared.train_groups[: fold.validation_group_end])
            training_groups = fold.train_groups[group_start:]
            training = _subset_dataset(self.source, row_start, row_end, training_groups)
            validation = _subset_dataset(
                self.source,
                validation_start,
                validation_end,
                fold.validation_groups,
            )
            _set_date_weights(training, training_groups, recipe)
            return _train_model(training, validation, recipe, show_progress=show_progress)
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM fold training failed") from exc

    def train_outer(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train the selected recipe on all pre-outer dates."""
        try:
            training, training_groups = _training_view(
                self.source,
                self.prepared.train_groups,
                recipe,
            )
            validation = lightgbm.Dataset(
                str(self.prepared.validation_path),
                params=_DATASET_PARAMETERS,
                feature_name=list(FEATURE_COLUMNS),
                reference=training,
                free_raw_data=False,
            )
            training.set_group(list(training_groups))
            validation.set_group(list(self.prepared.validation_groups))
            return _train_model(training, validation, recipe, show_progress=show_progress)
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM outer training failed") from exc


_DATASET_PARAMETERS = {
    "header": False,
    "label_column": 0,
    "feature_pre_filter": False,
}


def _file_dataset(path: Path) -> lightgbm.Dataset:
    return lightgbm.Dataset(
        str(path),
        params=_DATASET_PARAMETERS,
        feature_name=list(FEATURE_COLUMNS),
        free_raw_data=True,
    )


def _training_view(
    source: lightgbm.Dataset,
    groups: tuple[int, ...],
    recipe: ModelRecipe,
) -> tuple[lightgbm.Dataset, tuple[int, ...]]:
    group_start = _window_group_start(groups, recipe)
    selected_groups = groups[group_start:]
    if group_start == 0:
        training = source
    else:
        row_start = sum(groups[:group_start])
        training = _subset_dataset(source, row_start, sum(groups), selected_groups)
    _set_date_weights(training, selected_groups, recipe)
    return training, selected_groups


def _window_group_start(groups: tuple[int, ...], recipe: ModelRecipe) -> int:
    if recipe.training_window_dates is None:
        return 0
    return max(0, len(groups) - recipe.training_window_dates)


def _subset_dataset(
    source: lightgbm.Dataset,
    row_start: int,
    row_end: int,
    groups: tuple[int, ...],
) -> lightgbm.Dataset:
    indices = np.arange(row_start, row_end, dtype="int32").tolist()
    subset = source.subset(indices)
    subset.set_group(list(groups))
    return subset


def _set_date_weights(
    training: lightgbm.Dataset,
    groups: tuple[int, ...],
    recipe: ModelRecipe,
) -> None:
    half_life = recipe.date_weight_half_life
    if half_life is None:
        return
    ages = np.arange(len(groups) - 1, -1, -1, dtype="float64")
    query_weights = np.power(0.5, ages / float(half_life))
    row_weights = np.repeat(query_weights, np.asarray(groups, dtype="int64"))
    training.set_weight(row_weights)


def _train_model(
    training: lightgbm.Dataset,
    validation: lightgbm.Dataset,
    recipe: ModelRecipe,
    *,
    show_progress: bool,
) -> RankingTrainingResult:
    evaluation_history: dict[str, dict[str, list[float]]] = {}
    early_stopping = cast(
        _LightGBMCallback,
        lightgbm.early_stopping(
            recipe.early_stopping_rounds,
            verbose=show_progress,
            first_metric_only=recipe.first_metric_only,
        ),
    )
    log_evaluation = cast(
        _LightGBMCallback,
        lightgbm.log_evaluation(period=TRAINING_LOG_PERIOD if show_progress else 0),
    )
    record_evaluation = cast(
        _LightGBMCallback,
        lightgbm.record_evaluation(evaluation_history),
    )
    if recipe.first_metric_only:
        early_stopping = _OrderedEvaluationCallback(
            early_stopping,
            ("ndcg@50",),
            include_only=True,
        )
        log_evaluation = _OrderedEvaluationCallback(
            log_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
        record_evaluation = _OrderedEvaluationCallback(
            record_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
    elif recipe.recipe_id == BASELINE_RECIPE.recipe_id and "eval_at" not in recipe.parameters:
        early_stopping = _OrderedEvaluationCallback(
            early_stopping,
            ("ndcg@1", "ndcg@2", "ndcg@3", "ndcg@4", "ndcg@5"),
            include_only=True,
        )
        log_evaluation = _OrderedEvaluationCallback(
            log_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
        record_evaluation = _OrderedEvaluationCallback(
            record_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
    with warnings.catch_warnings():
        # 复用已构造 Dataset 时 Booster 参数会附加到引用参数，LightGBM 会发出已知误导性提示。
        warnings.filterwarnings(
            "ignore",
            message="Overriding the parameters from Reference Dataset.",
            category=UserWarning,
        )
        model = lightgbm.train(
            _runtime_parameters(recipe, show_progress=show_progress),
            training,
            num_boost_round=recipe.num_boost_round,
            valid_sets=[validation],
            valid_names=["validation"],
            callbacks=[
                early_stopping,
                log_evaluation,
                record_evaluation,
            ],
        )
    best_iteration = int(model.best_iteration or model.current_iteration())
    immutable_history = {
        dataset: {metric: tuple(values) for metric, values in metrics.items()}
        for dataset, metrics in evaluation_history.items()
    }
    gain = model.feature_importance(importance_type="gain")
    split = model.feature_importance(importance_type="split")
    importance = tuple(
        {
            "feature": name,
            "gain": float(gain_value),
            "split": int(split_value),
        }
        for name, gain_value, split_value in zip(model.feature_name(), gain, split, strict=True)
    )
    return RankingTrainingResult(
        cast(RankingModel, model),
        best_iteration,
        immutable_history,
        importance,
    )


def _runtime_parameters(
    recipe: ModelRecipe,
    *,
    show_progress: bool,
) -> dict[str, object]:
    """Add target-cutoff diagnostics without changing legacy baseline early stopping."""
    parameters = dict(recipe.parameters)
    if recipe.recipe_id == BASELINE_RECIPE.recipe_id and "eval_at" not in parameters:
        parameters["eval_at"] = [1, 2, 3, 4, 5, 50, 10]
    if not show_progress:
        parameters["verbosity"] = -1
    return parameters
