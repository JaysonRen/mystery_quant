"""Fixed pair-model backends for the independent swing round2 workflow."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np
import pandas as pd
from loguru import logger
from numpy.typing import NDArray

from mystery_quant.selection.swing_contract import SWING_MODEL_FEATURE_COLUMNS
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_lightgbm: Any = None
try:
    import lightgbm as _loaded_lightgbm

    _lightgbm = _loaded_lightgbm
except ImportError:  # pragma: no cover - the project dependency is present in normal runs.
    pass

lightgbm: Any = _lightgbm

SwingRecipe = Literal["linear_pair_v2", "lgbm_pair_v2"]


class SwingModelError(ValueError):
    """Raised when a fixed swing model cannot be trained or loaded."""


@dataclass(frozen=True)
class SwingPreprocess:
    """Serializable preprocessing parameters shared by both model heads."""

    feature_columns: tuple[str, ...]
    medians: tuple[float, ...]
    means: tuple[float, ...]
    scales: tuple[float, ...]
    standardize: tuple[bool, ...] = ()

    def transform(self, frame: pd.DataFrame) -> NDArray[Any]:
        """Transform model columns without looking at rows outside this fit."""
        values = frame.reindex(columns=list(self.feature_columns)).apply(
            pd.to_numeric, errors="coerce"
        )
        array = values.to_numpy(dtype="float64", na_value=np.nan).copy()
        medians = np.asarray(self.medians, dtype="float64")
        means = np.asarray(self.means, dtype="float64")
        scales = np.asarray(self.scales, dtype="float64")
        invalid = ~np.isfinite(array)
        array[invalid] = np.take(medians, np.nonzero(invalid)[1])
        standardize = (
            np.asarray(self.standardize, dtype=bool)
            if self.standardize
            else np.ones(len(means), dtype=bool)
        )
        array[:, standardize] = (array[:, standardize] - means[standardize]) / scales[standardize]
        return cast(NDArray[Any], np.clip(array, -8.0, 8.0))

    def as_dict(self) -> dict[str, object]:
        """Return JSON-compatible preprocessing metadata."""
        return {
            "feature_columns": list(self.feature_columns),
            "medians": list(self.medians),
            "means": list(self.means),
            "scales": list(self.scales),
            "standardize": list(self.standardize),
        }


@dataclass(frozen=True)
class SwingPairModel:
    """A classifier/regressor pair plus its immutable preprocessing contract."""

    recipe: SwingRecipe
    preprocess: SwingPreprocess
    classifier_kind: Literal["linear", "lightgbm"]
    regressor_kind: Literal["linear", "lightgbm"]
    classifier: object
    regressor: object
    training_rows: int
    classification_rows: int
    return_rows: int
    training_dates: tuple[date, ...]

    def predict(self, frame: pd.DataFrame) -> tuple[NDArray[Any], NDArray[Any]]:
        """Return raw success probabilities and conditional net-return estimates."""
        matrix = self.preprocess.transform(frame)
        probabilities = _predict_head(self.classifier, self.classifier_kind, matrix, True)
        returns = _predict_head(self.regressor, self.regressor_kind, matrix, False)
        return probabilities, returns

    def metadata(self) -> dict[str, object]:
        """Return model metadata without embedding model binaries."""
        return {
            "recipe": self.recipe,
            "feature_columns": list(self.preprocess.feature_columns),
            "preprocess": self.preprocess.as_dict(),
            "classifier_kind": self.classifier_kind,
            "regressor_kind": self.regressor_kind,
            "training_rows": self.training_rows,
            "classification_rows": self.classification_rows,
            "return_rows": self.return_rows,
            "training_dates": [value.isoformat() for value in self.training_dates],
            "date_weight": "2**(-age_sessions/252), per-date mean normalized to 1",
            "training_semantics_revision": 2,
        }


def prepare_swing_training_frame(
    features: pd.DataFrame,
    labels: pd.DataFrame,
    *,
    cutoff: date,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> tuple[pd.DataFrame, pd.Series, pd.Series, pd.Series, pd.Series]:
    """Join features and labels and return the two point-in-time head masks.

    The round2 training pool is the basic eligible universe after the fixed
    market gate.  Older synthetic callers without market columns retain the
    compatible basic-eligibility behavior.
    """
    required = {"signal_date", "ts_code", *SWING_MODEL_FEATURE_COLUMNS}
    missing = sorted(required - set(features.columns))
    if missing:
        raise SwingModelError(f"swing features miss model columns: {missing}")
    if not {"signal_date", "ts_code"}.issubset(labels.columns):
        raise SwingModelError("swing labels miss natural key columns")
    joined = features.merge(
        labels,
        on=["signal_date", "ts_code"],
        how="inner",
        validate="one_to_one",
        suffixes=("", "_label"),
    )
    signal_dates = pd.to_datetime(joined["signal_date"], errors="coerce").dt.date
    basic = joined.get("eligibility_status", pd.Series(index=joined.index)).eq("eligible")
    if {"market_breadth_ma20", "market_return_1d"}.issubset(joined.columns):
        basic &= (
            pd.to_numeric(joined["market_breadth_ma20"], errors="coerce").ge(breadth_min)
            & pd.to_numeric(joined["market_return_1d"], errors="coerce").ge(daily_market_return_min)
        ).fillna(False)
    entry_known = joined.get("entry_status", pd.Series(index=joined.index)).eq("entered")
    classification_date = pd.to_datetime(
        joined.get("classification_available_date", pd.Series(index=joined.index)),
        errors="coerce",
    ).dt.date
    return_date = pd.to_datetime(
        joined.get("return_available_date", pd.Series(index=joined.index)),
        errors="coerce",
    ).dt.date
    classification_known = joined.get("success_h3", pd.Series(index=joined.index)).notna()
    return_known = joined.get("net_return", pd.Series(index=joined.index)).notna()
    basic = basic.fillna(False)
    entry_known = entry_known.fillna(False)
    classification_mask = (
        basic
        & entry_known
        & classification_known
        & classification_date.notna()
        & classification_date.lt(cutoff)
    )
    return_mask = basic & entry_known & return_known & return_date.notna() & return_date.lt(cutoff)
    return joined, classification_mask, return_mask, signal_dates, basic


def fit_swing_pair(
    frame: pd.DataFrame,
    classification_mask: pd.Series,
    return_mask: pd.Series,
    signal_dates: pd.Series,
    *,
    recipe: SwingRecipe,
    half_life_sessions: int = 252,
    seed: int = 20260921,
    validation_frame: pd.DataFrame | None = None,
    validation_classification_mask: pd.Series | None = None,
    validation_return_mask: pd.Series | None = None,
    maximum_rounds: int = 800,
    early_stopping_rounds: int = 50,
    num_threads: int = 1,
    learning_rate: float = 0.03,
    num_leaves: int = 15,
    max_depth: int = 4,
    min_data_in_leaf: int = 1000,
    max_bin: int = 63,
    lambda_l1: float = 0.0,
    lambda_l2: float = 10.0,
    progress_callback: ProgressCallback | None = None,
) -> SwingPairModel:
    """Fit exactly one fixed classifier/regressor pair."""
    if recipe not in ("linear_pair_v2", "lgbm_pair_v2"):
        raise SwingModelError(f"unsupported swing model recipe: {recipe}")
    if half_life_sessions <= 0:
        raise SwingModelError("date weight half life must be positive")
    if (
        maximum_rounds <= 0
        or early_stopping_rounds <= 0
        or num_threads <= 0
        or learning_rate <= 0
        or num_leaves <= 1
        or max_depth <= 0
        or min_data_in_leaf <= 0
        or max_bin <= 1
        or lambda_l1 < 0
        or lambda_l2 < 0
    ):
        raise SwingModelError("LightGBM training controls must be positive")
    class_count = int(classification_mask.sum())
    return_count = int(return_mask.sum())
    if class_count == 0 or return_count == 0:
        raise SwingModelError("swing model head has no point-in-time training rows")
    dates = tuple(
        sorted(value for value in signal_dates.dropna().unique() if isinstance(value, date))
    )
    latest = max(dates) if dates else date.min
    weights = _date_weights(signal_dates, latest, half_life_sessions)
    class_weights = _balanced_date_weights(weights, signal_dates, classification_mask)
    return_weights = _balanced_date_weights(weights, signal_dates, return_mask)
    union_mask = classification_mask | return_mask
    preprocess = _fit_preprocess(frame.loc[union_mask], weights[union_mask.to_numpy()])
    matrix = preprocess.transform(frame)
    validation_matrix = (
        preprocess.transform(validation_frame) if validation_frame is not None else None
    )
    y_class = pd.to_numeric(frame["success_h3"], errors="coerce").to_numpy(dtype="float64")
    y_return = pd.to_numeric(frame["net_return"], errors="coerce").to_numpy(dtype="float64")
    class_indices = classification_mask.to_numpy()
    return_indices = return_mask.to_numpy()
    validation_class_indices = (
        validation_classification_mask.to_numpy()
        if validation_classification_mask is not None
        else None
    )
    validation_return_indices = (
        validation_return_mask.to_numpy() if validation_return_mask is not None else None
    )
    validation_class_weights: NDArray[Any] | None = None
    validation_return_weights: NDArray[Any] | None = None
    if validation_frame is not None:
        validation_dates = pd.to_datetime(validation_frame["signal_date"], errors="coerce").dt.date
        validation_latest = max(
            (value for value in validation_dates if isinstance(value, date)),
            default=date.min,
        )
        validation_base_weights = _date_weights(
            validation_dates,
            validation_latest,
            half_life_sessions,
        )
        if validation_classification_mask is not None:
            validation_class_weights = _balanced_date_weights(
                validation_base_weights,
                validation_dates,
                validation_classification_mask,
            )
        if validation_return_mask is not None:
            validation_return_weights = _balanced_date_weights(
                validation_base_weights,
                validation_dates,
                validation_return_mask,
            )
    if len(np.unique(y_class[class_indices])) < 2:
        raise SwingModelError("linear classifier requires both target classes")
    classifier: object
    regressor: object
    if recipe == "linear_pair_v2":
        logger.info("swing-train fitting classifier recipe={} rows={}", recipe, class_count)
        classifier = _fit_logistic(
            matrix[class_indices],
            y_class[class_indices],
            class_weights,
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-train",
                    stage="model-heads",
                    completed=1,
                    total=2,
                    unit="head",
                    detail="classifier complete",
                )
            )
        logger.info("swing-train fitting regressor recipe={} rows={}", recipe, return_count)
        regressor = _fit_ridge(
            matrix[return_indices],
            y_return[return_indices],
            return_weights,
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-train",
                    stage="model-heads",
                    completed=2,
                    total=2,
                    unit="head",
                    detail="regressor complete",
                )
            )
        classifier_kind: Literal["linear", "lightgbm"] = "linear"
        regressor_kind: Literal["linear", "lightgbm"] = "linear"
    else:
        logger.info("swing-train fitting classifier recipe={} rows={}", recipe, class_count)
        classifier = _fit_lightgbm(
            matrix[class_indices],
            y_class[class_indices],
            class_weights,
            objective="binary",
            seed=seed,
            valid_matrix=(
                validation_matrix[validation_class_indices]
                if validation_matrix is not None and validation_class_indices is not None
                else None
            ),
            valid_target=(
                pd.to_numeric(validation_frame["success_h3"], errors="coerce").to_numpy(
                    dtype="float64"
                )[validation_class_indices]
                if validation_frame is not None and validation_class_indices is not None
                else None
            ),
            valid_weights=validation_class_weights,
            maximum_rounds=maximum_rounds,
            early_stopping_rounds=early_stopping_rounds,
            num_threads=num_threads,
            learning_rate=learning_rate,
            num_leaves=num_leaves,
            max_depth=max_depth,
            min_data_in_leaf=min_data_in_leaf,
            max_bin=max_bin,
            lambda_l1=lambda_l1,
            lambda_l2=lambda_l2,
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-train",
                    stage="model-heads",
                    completed=1,
                    total=2,
                    unit="head",
                    detail="classifier complete",
                )
            )
        logger.info("swing-train fitting regressor recipe={} rows={}", recipe, return_count)
        regressor = _fit_lightgbm(
            matrix[return_indices],
            y_return[return_indices],
            return_weights,
            objective="regression",
            seed=seed,
            valid_matrix=(
                validation_matrix[validation_return_indices]
                if validation_matrix is not None and validation_return_indices is not None
                else None
            ),
            valid_target=(
                pd.to_numeric(validation_frame["net_return"], errors="coerce").to_numpy(
                    dtype="float64"
                )[validation_return_indices]
                if validation_frame is not None and validation_return_indices is not None
                else None
            ),
            valid_weights=validation_return_weights,
            maximum_rounds=maximum_rounds,
            early_stopping_rounds=early_stopping_rounds,
            num_threads=num_threads,
            learning_rate=learning_rate,
            num_leaves=num_leaves,
            max_depth=max_depth,
            min_data_in_leaf=min_data_in_leaf,
            max_bin=max_bin,
            lambda_l1=lambda_l1,
            lambda_l2=lambda_l2,
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-train",
                    stage="model-heads",
                    completed=2,
                    total=2,
                    unit="head",
                    detail="regressor complete",
                )
            )
        classifier_kind = "lightgbm"
        regressor_kind = "lightgbm"
    return SwingPairModel(
        recipe=recipe,
        preprocess=preprocess,
        classifier_kind=classifier_kind,
        regressor_kind=regressor_kind,
        classifier=classifier,
        regressor=regressor,
        training_rows=int((classification_mask | return_mask).sum()),
        classification_rows=class_count,
        return_rows=return_count,
        training_dates=dates,
    )


def save_swing_pair(model: SwingPairModel, destination: Path) -> None:
    """Write one model run atomically at the caller-provided staging path."""
    destination.mkdir(parents=True, exist_ok=True)
    _write_json(destination / "metadata.json", model.metadata())
    _write_json(destination / "preprocess.json", model.preprocess.as_dict())
    _write_head(destination / "classifier", model.classifier, model.classifier_kind)
    _write_head(destination / "regressor", model.regressor, model.regressor_kind)


def load_swing_pair(root: Path) -> SwingPairModel:
    """Load a previously persisted fixed model pair."""
    metadata = _read_json(root / "metadata.json")
    preprocess_value = _read_json(root / "preprocess.json")
    preprocess = SwingPreprocess(
        feature_columns=tuple(cast(list[str], preprocess_value["feature_columns"])),
        medians=tuple(float(value) for value in cast(list[float], preprocess_value["medians"])),
        means=tuple(float(value) for value in cast(list[float], preprocess_value["means"])),
        scales=tuple(float(value) for value in cast(list[float], preprocess_value["scales"])),
        standardize=tuple(
            bool(value)
            for value in cast(
                list[object],
                preprocess_value.get(
                    "standardize",
                    [True] * len(cast(list[object], preprocess_value["means"])),
                ),
            )
        ),
    )
    recipe_value = metadata.get("recipe")
    if recipe_value not in ("linear_pair_v2", "lgbm_pair_v2"):
        raise SwingModelError("swing model recipe is not a round2 pair recipe")
    if recipe_value == "linear_pair_v2":
        recipe: SwingRecipe = "linear_pair_v2"
    else:
        recipe = "lgbm_pair_v2"
    if tuple(preprocess.feature_columns) != SWING_MODEL_FEATURE_COLUMNS:
        raise SwingModelError("swing model feature columns are incompatible")
    classifier_kind = cast(Literal["linear", "lightgbm"], metadata["classifier_kind"])
    regressor_kind = cast(Literal["linear", "lightgbm"], metadata["regressor_kind"])
    expected_kind = "linear" if recipe == "linear_pair_v2" else "lightgbm"
    if classifier_kind != expected_kind or regressor_kind != expected_kind:
        raise SwingModelError("swing model head backend is incompatible with its recipe")
    dates = tuple(
        date.fromisoformat(value) for value in cast(list[str], metadata["training_dates"])
    )
    return SwingPairModel(
        recipe=recipe,
        preprocess=preprocess,
        classifier=_read_head(root / "classifier", classifier_kind),
        regressor=_read_head(root / "regressor", regressor_kind),
        classifier_kind=classifier_kind,
        regressor_kind=regressor_kind,
        training_rows=int(cast(int, metadata["training_rows"])),
        classification_rows=int(cast(int, metadata["classification_rows"])),
        return_rows=int(cast(int, metadata["return_rows"])),
        training_dates=dates,
    )


def _fit_preprocess(frame: pd.DataFrame, weights: NDArray[Any] | None = None) -> SwingPreprocess:
    values = frame.reindex(columns=list(SWING_MODEL_FEATURE_COLUMNS)).apply(
        pd.to_numeric, errors="coerce"
    )
    array = values.to_numpy(dtype="float64", na_value=np.nan).copy()
    if weights is None or len(weights) != len(array):
        weights = np.ones(len(array), dtype="float64")
    weights = np.asarray(weights, dtype="float64")
    weights = np.where(np.isfinite(weights) & (weights > 0), weights, 1.0)
    medians = np.asarray(
        [_weighted_median(array[:, index], weights) for index in range(array.shape[1])],
        dtype="float64",
    )
    medians = np.where(np.isfinite(medians), medians, 0.0)
    invalid = ~np.isfinite(array)
    array[invalid] = np.take(medians, np.nonzero(invalid)[1])
    means = np.average(array, axis=0, weights=weights)
    centered = array - means
    scales = np.sqrt(np.average(centered * centered, axis=0, weights=weights))
    scales = np.where(np.isfinite(scales) & (scales > 0), scales, 1.0)
    standardize = tuple(
        column not in {"missing_turnover_rate", "missing_log_circ_mv"}
        for column in SWING_MODEL_FEATURE_COLUMNS
    )
    means = np.where(np.asarray(standardize, dtype=bool), means, 0.0)
    scales = np.where(np.asarray(standardize, dtype=bool), scales, 1.0)
    return SwingPreprocess(
        feature_columns=SWING_MODEL_FEATURE_COLUMNS,
        medians=tuple(float(value) for value in medians),
        means=tuple(float(value) for value in means),
        scales=tuple(float(value) for value in scales),
        standardize=standardize,
    )


def _date_weights(signal_dates: pd.Series, latest: date, half_life: int) -> NDArray[Any]:
    ordered = sorted({value for value in signal_dates if isinstance(value, date)})
    session_index = {value: index for index, value in enumerate(ordered)}
    latest_index = session_index.get(latest, len(ordered) - 1)
    ages = np.array(
        [
            max(0, latest_index - session_index.get(value, latest_index))
            if isinstance(value, date)
            else 0
            for value in signal_dates
        ],
        dtype="float64",
    )
    return np.power(2.0, -ages / float(half_life))


def _balanced_date_weights(
    weights: NDArray[Any],
    signal_dates: pd.Series,
    mask: pd.Series,
) -> NDArray[Any]:
    values = weights[mask.to_numpy()].copy()
    dates = signal_dates[mask].to_numpy()
    if not len(values):
        return cast(NDArray[Any], values)
    sums: dict[object, float] = {}
    for value, key in zip(values, dates, strict=True):
        sums[key] = sums.get(key, 0.0) + float(value)
    date_count = len(sums)
    for index, key in enumerate(dates):
        values[index] = values[index] / sums[key] * date_count
    return cast(NDArray[Any], values / values.mean())


def _fit_logistic(
    matrix: NDArray[Any], target: NDArray[Any], weights: NDArray[Any]
) -> NDArray[Any]:
    design = np.column_stack([np.ones(len(matrix)), matrix])
    weight_total = float(np.sum(weights))
    beta: NDArray[Any] = np.zeros(design.shape[1], dtype="float64")
    regularization = np.eye(design.shape[1], dtype="float64") * 0.1
    regularization[0, 0] = 0.0
    previous = _logistic_loss(design, target, weights, beta, regularization)
    for iteration in range(100):
        probabilities = _sigmoid(design @ beta)
        gradient = (
            design.T @ (weights * (probabilities - target)) / weight_total + regularization @ beta
        )
        curvature = weights * probabilities * (1.0 - probabilities)
        hessian = design.T @ (curvature[:, None] * design) / weight_total + regularization
        try:
            step = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError as exc:
            raise SwingModelError("linear classifier Hessian is singular") from exc
        if float(np.linalg.norm(gradient, ord=np.inf)) <= 1e-7:
            return beta
        if iteration == 0 or (iteration + 1) % 10 == 0:
            logger.info(
                "swing-train linear classifier progress={}/100 loss={:.6f}",
                iteration + 1,
                previous,
            )
        accepted = False
        for scale in (1.0, 0.5, 0.25, 0.125, 0.0625):
            candidate = beta - scale * step
            loss = _logistic_loss(design, target, weights, candidate, regularization)
            if loss <= previous:
                beta = candidate
                previous = loss
                accepted = True
                break
        if not accepted:
            raise SwingModelError("linear classifier did not converge")
    if float(np.linalg.norm(gradient, ord=np.inf)) > 1e-7:
        raise SwingModelError("linear classifier did not converge")
    return beta


def _fit_ridge(matrix: NDArray[Any], target: NDArray[Any], weights: NDArray[Any]) -> NDArray[Any]:
    design = np.column_stack([np.ones(len(matrix)), matrix])
    weight_total = float(np.sum(weights))
    regularization = np.eye(design.shape[1], dtype="float64") * 0.01
    regularization[0, 0] = 0.0
    left = design.T @ (weights[:, None] * design) / weight_total + regularization
    right = design.T @ (weights * target) / weight_total
    try:
        return np.linalg.solve(left, right)
    except np.linalg.LinAlgError as exc:
        raise SwingModelError("linear return regression is singular") from exc


def _fit_lightgbm(
    matrix: NDArray[Any],
    target: NDArray[Any],
    weights: NDArray[Any],
    *,
    objective: Literal["binary", "regression"],
    seed: int,
    valid_matrix: NDArray[Any] | None = None,
    valid_target: NDArray[Any] | None = None,
    valid_weights: NDArray[Any] | None = None,
    maximum_rounds: int = 800,
    early_stopping_rounds: int = 50,
    num_threads: int = 1,
    learning_rate: float = 0.03,
    num_leaves: int = 15,
    max_depth: int = 4,
    min_data_in_leaf: int = 1000,
    max_bin: int = 63,
    lambda_l1: float = 0.0,
    lambda_l2: float = 10.0,
) -> object:
    if lightgbm is None:
        raise SwingModelError("LightGBM is required for lgbm_pair_v2")
    if objective == "binary" and len(np.unique(target)) < 2:
        raise SwingModelError("classifier requires both target classes")
    dataset = lightgbm.Dataset(matrix, label=target, weight=weights, free_raw_data=False)
    parameters: dict[str, object] = {
        "objective": objective,
        "metric": "binary_logloss" if objective == "binary" else "l2",
        "boosting_type": "gbdt",
        "learning_rate": learning_rate,
        "num_leaves": num_leaves,
        "max_depth": max_depth,
        "min_data_in_leaf": min_data_in_leaf,
        "max_bin": max_bin,
        "feature_fraction": 1.0,
        "bagging_fraction": 1.0,
        "lambda_l1": lambda_l1,
        "lambda_l2": lambda_l2,
        "deterministic": True,
        "force_col_wise": True,
        "seed": seed,
        "verbosity": -1,
        "num_threads": num_threads,
    }
    valid_sets: list[Any] = []
    callbacks: list[Any] = [_LightGBMProgressLogger(objective, maximum_rounds)]
    if valid_matrix is not None and valid_target is not None and len(valid_matrix):
        valid_sets.append(
            lightgbm.Dataset(
                valid_matrix,
                label=valid_target,
                weight=valid_weights,
                free_raw_data=False,
            )
        )
        callbacks.append(lightgbm.early_stopping(early_stopping_rounds, verbose=False))
    logger.info(
        "swing-train LightGBM started head={} rows={} rounds={} early_stopping={}",
        objective,
        len(matrix),
        maximum_rounds,
        early_stopping_rounds,
    )
    model = lightgbm.train(
        parameters,
        dataset,
        num_boost_round=maximum_rounds,
        valid_sets=valid_sets or None,
        callbacks=callbacks,
    )
    current_iteration = getattr(model, "current_iteration", None)
    trained_rounds = current_iteration() if callable(current_iteration) else maximum_rounds
    logger.info(
        "swing-train LightGBM completed head={} rounds={} best_iteration={}",
        objective,
        trained_rounds,
        getattr(model, "best_iteration", None),
    )
    return model


@dataclass(frozen=True)
class _LightGBMProgressLogger:
    """Log bounded LightGBM checkpoints through the application logger."""

    objective: str
    maximum_rounds: int
    order: int = 10
    before_iteration: bool = False

    def __call__(self, environment: Any) -> None:
        iteration = int(environment.iteration) + 1
        if iteration == 1 or iteration % 100 == 0:
            logger.info(
                "swing-train LightGBM progress head={} iteration={}/{} metrics={}",
                self.objective,
                iteration,
                self.maximum_rounds,
                environment.evaluation_result_list or (),
            )


def _predict_head(
    model: object,
    kind: Literal["linear", "lightgbm"],
    matrix: NDArray[Any],
    classification: bool,
) -> NDArray[Any]:
    if kind == "linear":
        coefficients = np.asarray(model, dtype="float64")
        values = np.column_stack([np.ones(len(matrix)), matrix]) @ coefficients
        return _sigmoid(values) if classification else values
    booster = cast(Any, model)
    return np.asarray(booster.predict(matrix), dtype="float64")


def _logistic_loss(
    design: NDArray[Any],
    target: NDArray[Any],
    weights: NDArray[Any],
    beta: NDArray[Any],
    regularization: NDArray[Any],
) -> float:
    logits = design @ beta
    loss = np.logaddexp(0.0, logits) - target * logits
    return float(np.sum(weights * loss) / np.sum(weights) + 0.5 * beta @ regularization @ beta)


def _sigmoid(values: NDArray[Any]) -> NDArray[Any]:
    clipped = np.clip(values, -40.0, 40.0)
    return cast(NDArray[Any], 1.0 / (1.0 + np.exp(-clipped)))


def _weighted_median(values: NDArray[Any], weights: NDArray[Any]) -> float:
    """Return a finite weighted median, falling back to zero for empty columns."""
    valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not np.any(valid):
        return 0.0
    ordered = np.argsort(values[valid], kind="mergesort")
    sorted_values = values[valid][ordered]
    sorted_weights = weights[valid][ordered]
    cutoff = float(sorted_weights.sum()) / 2.0
    position = int(np.searchsorted(np.cumsum(sorted_weights), cutoff, side="left"))
    return float(sorted_values[min(position, len(sorted_values) - 1)])


def _write_head(path: Path, model: object, kind: str) -> None:
    if kind == "linear":
        path.with_suffix(".json").write_text(
            json.dumps(np.asarray(model, dtype="float64").tolist()) + "\n",
            encoding="utf-8",
        )
        return
    cast(Any, model).save_model(str(path.with_suffix(".txt")))


def _read_head(path: Path, kind: Literal["linear", "lightgbm"]) -> object:
    if kind == "linear":
        return np.asarray(json.loads(path.with_suffix(".json").read_text(encoding="utf-8")))
    if lightgbm is None:
        raise SwingModelError("LightGBM is required to load lgbm_pair_v2")
    try:
        return lightgbm.Booster(model_file=str(path.with_suffix(".txt")))
    except Exception as exc:
        raise SwingModelError("swing LightGBM artifact is invalid") from exc


def _write_json(path: Path, value: object) -> None:
    payload = json.dumps(value, ensure_ascii=True, indent=2, default=str) + "\n"
    path.write_text(payload, encoding="utf-8")


def _read_json(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SwingModelError("swing model metadata is invalid") from exc
    if not isinstance(value, dict):
        raise SwingModelError("swing model metadata must be an object")
    return value


__all__ = [
    "SwingModelError",
    "SwingPairModel",
    "SwingPreprocess",
    "SwingRecipe",
    "fit_swing_pair",
    "load_swing_pair",
    "prepare_swing_training_frame",
    "save_swing_pair",
]
