"""Frozen dual LightGBM outputs with date-weighted, point-in-time calibration."""

from __future__ import annotations

import hashlib
import importlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.factors.surge_v2_features import FEATURE_COLUMNS
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

lightgbm: Any = importlib.import_module("lightgbm")
PARAMETERS: dict[str, Any] = {
    "learning_rate": 0.03,
    "num_leaves": 7,
    "max_depth": 3,
    "min_data_in_leaf": 200,
    "max_bin": 63,
    "lambda_l2": 20,
    "seed": 20261001,
    "num_threads": 4,
    "deterministic": True,
    "force_col_wise": True,
    "verbosity": -1,
    "feature_fraction": 1,
    "bagging_fraction": 1,
    "bagging_freq": 0,
}
NUM_BOOST_ROUND = 120


def date_equal_weights(dates: pd.Series) -> NDArray[np.float64]:
    """Give each date equal total weight, normalized to mean row weight one."""
    counts = dates.groupby(dates).transform("size").to_numpy(dtype=float)
    if not len(counts) or dates.isna().any():
        raise ValueError("date weights require nonempty known dates")
    weights = 1 / counts
    return np.asarray(weights / weights.mean(), dtype=np.float64)


def calibrate_surge_v2(
    probabilities: NDArray[np.float64],
    returns: NDArray[np.float64],
    labels: NDArray[np.float64],
    targets: NDArray[np.float64],
    weights: NDArray[np.float64],
) -> tuple[float, float]:
    """Find the frozen logit intercept and date-weighted regression residual offset."""
    if (
        not len(weights)
        or any(len(values) != len(weights) for values in (probabilities, returns, labels, targets))
        or not all(
            np.isfinite(values).all()
            for values in (probabilities, returns, labels, targets, weights)
        )
        or (weights <= 0).any()
        or ((probabilities < 0) | (probabilities > 1)).any()
        or not np.isin(labels, [0, 1]).all()
    ):
        raise ValueError("invalid calibration values")
    clipped = np.clip(probabilities, 1e-6, 1 - 1e-6)
    logits = np.log(clipped / (1 - clipped))
    target = float(np.average(labels, weights=weights))

    def mean(intercept: float) -> float:
        return float(np.average(1 / (1 + np.exp(-(logits + intercept))), weights=weights))

    low, high = -20.0, 20.0
    if not mean(low) <= target <= mean(high):
        raise ValueError("calibration intercept is not solvable")
    for _ in range(100):
        mid = (low + high) / 2
        if mean(mid) < target:
            low = mid
        else:
            high = mid
    return (low + high) / 2, float(np.average(targets - returns, weights=weights))


def _matrix(frame: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        frame[list(FEATURE_COLUMNS)]
        .apply(pd.to_numeric, errors="coerce")
        .replace([np.inf, -np.inf], np.nan)
    )


@dataclass(frozen=True)
class SurgeV2Models:
    """Two native boosters and a frozen calibration identity."""

    classifier: Any
    regressor: Any
    calibration: dict[str, Any]

    def predict(self, features: pd.DataFrame) -> pd.DataFrame:
        """Score without consuming labels or changing fit/calibration parameters."""
        if features.empty:
            return pd.DataFrame(
                columns=[
                    "signal_date",
                    "ts_code",
                    "raw_probability",
                    "raw_prediction",
                    "calibrated_probability",
                    "score",
                ]
            )
        probabilities = np.asarray(self.classifier.predict(_matrix(features)), dtype=float)
        returns = np.asarray(self.regressor.predict(_matrix(features)), dtype=float)
        if (
            probabilities.shape != (len(features),)
            or returns.shape != (len(features),)
            or not np.isfinite(probabilities).all()
            or not np.isfinite(returns).all()
            or ((probabilities < 0) | (probabilities > 1)).any()
        ):
            raise ValueError("model predictions are invalid")
        clipped = np.clip(probabilities, 1e-6, 1 - 1e-6)
        logits = np.log(clipped / (1 - clipped))
        result = features[["signal_date", "ts_code"]].copy()
        result["raw_probability"], result["raw_prediction"] = probabilities, returns
        result["calibrated_probability"] = 1 / (
            1 + np.exp(-(logits + self.calibration["intercept"]))
        )
        result["score"] = returns + self.calibration["delta"]
        if not np.isfinite(result[["calibrated_probability", "score"]].to_numpy()).all():
            raise ValueError("calibrated predictions are invalid")
        return result


@dataclass(frozen=True)
class SurgeV2FitResult:
    """Fit or evidence shortfall, with sample counts and all candidate predictions."""

    fit_id: str
    status: str
    reason: str
    samples: dict[str, Any]
    models: SurgeV2Models | None
    predictions: pd.DataFrame


def _dates(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame["signal_date"] = pd.to_datetime(frame.signal_date).dt.date
    return frame


def _counts(frame: pd.DataFrame) -> dict[str, int]:
    positive = int(frame.sellable_window_target_touch.eq(True).sum())
    return {
        "rows": len(frame),
        "dates": frame.signal_date.nunique(),
        "positive": positive,
        "negative": len(frame) - positive,
    }


def prepare_surge_v2_samples(
    features: pd.DataFrame,
    events: pd.DataFrame,
    candidates: pd.DataFrame,
    splits: pd.DataFrame,
    recipe_id: str,
    segment_id: str,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, Any]]:
    """Prepare known-label funnels without training or consuming evaluation labels."""
    features, events, candidates, splits = map(_dates, (features, events, candidates, splits))
    if segment_id == "final_fit":
        research_end = date(2026, 3, 10)
        features, events, candidates = (
            frame.loc[frame.signal_date.le(research_end)].copy()
            for frame in (features, events, candidates)
        )
    if features.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("duplicate model feature key")
    if events.duplicated(["signal_date", "ts_code", "stop_policy", "cost_scenario"]).any():
        raise ValueError("duplicate model event key")
    selected = candidates.loc[
        candidates.recipe_id.eq(recipe_id) & candidates.queue_status.eq("candidate")
    ].copy()
    if selected.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("duplicate model candidate key")
    labels = events.loc[events.cost_scenario.eq(25)].copy()
    for field in (
        "entry_status",
        "exit_status",
        "net_return",
        "net_return_known_date",
        "sellable_window_target_touch",
        "sellable_window_target_touch_known_date",
    ):
        if field not in labels:
            labels[field] = None
    joined = selected[["signal_date", "ts_code", "stop_policy"]].merge(
        labels, on=["signal_date", "ts_code", "stop_policy"], how="left", validate="one_to_one"
    )
    roles = splits.loc[splits.segment_id.eq(segment_id)]
    joined = joined.merge(
        roles[["signal_date", "role", "label_known_strictly_before"]],
        on="signal_date",
        how="left",
        validate="many_to_one",
    )
    net_known = pd.to_datetime(joined.net_return_known_date, errors="coerce")
    touch_known = pd.to_datetime(joined.sellable_window_target_touch_known_date, errors="coerce")
    cutoff = pd.to_datetime(joined.label_known_strictly_before, errors="coerce")
    net = pd.to_numeric(joined.net_return, errors="coerce")
    joint = (
        joined.entry_status.eq("bought_proxy")
        & joined.exit_status.eq("resolved_proxy")
        & np.isfinite(net)
        & joined.sellable_window_target_touch.isin([True, False])
        & net_known.lt(cutoff)
        & touch_known.lt(cutoff)
    )
    if segment_id == "final_fit":
        joint &= net_known.le(pd.Timestamp("2026-03-10")) & touch_known.le(
            pd.Timestamp("2026-03-10")
        )
    train = joined.loc[joint & joined.role.eq("training")].copy()
    calibration = joined.loc[joint & joined.role.eq("calibration")].copy()
    samples: dict[str, Any] = {
        "candidates": len(selected),
        "training": _counts(train),
        "calibration": _counts(calibration),
        "excluded_training": int(joined.role.eq("training").sum()) - len(train),
        "excluded_calibration": int(joined.role.eq("calibration").sum()) - len(calibration),
    }
    evaluation_dates = set(roles.loc[roles.role.eq("evaluation"), "signal_date"])
    evaluation_keys = selected.loc[
        selected.signal_date.isin(evaluation_dates), ["signal_date", "ts_code"]
    ]
    result = []
    for frame in (train, calibration, evaluation_keys):
        merged = frame.merge(features, on=["signal_date", "ts_code"], validate="one_to_one")
        if len(merged) != len(frame):
            raise ValueError("model candidate features are incomplete")
        result.append(merged.sort_values(["signal_date", "ts_code"]))
    return result[0], result[1], result[2], samples


def fit_surge_v2_models(
    features: pd.DataFrame,
    events: pd.DataFrame,
    candidates: pd.DataFrame,
    splits: pd.DataFrame,
    recipe_id: str,
    segment_id: str,
    *,
    progress: ProgressCallback | None = None,
) -> SurgeV2FitResult:
    """Fit the fixed pair only on jointly-known training/calibration candidates.

    Args:
        features: Frozen research feature table, including native auxiliary NaNs.
        events: Independent ten-thousand-yuan labels for the frozen cost scenarios.
        candidates: All mechanism-qualified rows, including candidates outside Top5.
        splits: Frozen signal-date roles and strict known-date boundaries.
        recipe_id: Selected rule identity; its stop policy determines labels.
        segment_id: Annual, supplement or final_fit; final_fit consumes research labels only.
        progress: Optional per-round callback for each model output.

    Returns:
        Fit result; evidence shortfalls retain counts and do not relax parameters.
    """
    if segment_id not in (*map(str, range(2018, 2026)), "supplement", "final_fit"):
        raise ValueError("model segment is outside the research budget")
    fit_id = f"{recipe_id}-{segment_id}-dual25bp"
    train, calibration, evaluation, samples = prepare_surge_v2_samples(
        features, events, candidates, splits, recipe_id, segment_id
    )
    empty = pd.DataFrame()
    for name, thresholds in (
        ("training", (2000, 126, 50)),
        ("calibration", (500, 40, 20)),
    ):
        counts = samples[name]
        if (
            counts["rows"] < thresholds[0]
            or counts["dates"] < thresholds[1]
            or min(counts["positive"], counts["negative"]) < thresholds[2]
        ):
            return SurgeV2FitResult(
                fit_id, "insufficient_evidence", name + "_sample_shortfall", samples, None, empty
            )
    train_weights = date_equal_weights(train.signal_date)
    calibration_weights = date_equal_weights(calibration.signal_date)
    boosters = []
    for objective, target_column in (
        ("binary", "sellable_window_target_touch"),
        ("regression", "net_return"),
    ):

        def report(environment: Any, objective: str = objective) -> None:
            if progress is not None:
                progress(
                    ProgressUpdate(
                        "surge-v2-model",
                        fit_id + "-" + objective,
                        environment.iteration + 1,
                        NUM_BOOST_ROUND,
                        "round",
                    )
                )

        training = lightgbm.Dataset(
            _matrix(train),
            label=train[target_column].to_numpy(dtype=float),
            weight=train_weights,
            feature_name=list(FEATURE_COLUMNS),
            free_raw_data=False,
        )
        boosters.append(
            lightgbm.train(
                {**PARAMETERS, "objective": objective},
                training,
                num_boost_round=NUM_BOOST_ROUND,
                callbacks=[report],
            )
        )
    probabilities = np.asarray(boosters[0].predict(_matrix(calibration)), dtype=float)
    returns = np.asarray(boosters[1].predict(_matrix(calibration)), dtype=float)
    try:
        intercept, delta = calibrate_surge_v2(
            probabilities,
            returns,
            calibration.sellable_window_target_touch.to_numpy(dtype=float),
            calibration.net_return.to_numpy(dtype=float),
            calibration_weights,
        )
    except ValueError:
        return SurgeV2FitResult(
            fit_id, "insufficient_evidence", "calibration_invalid", samples, None, empty
        )
    metadata = {
        "fit_id": fit_id,
        "recipe_id": recipe_id,
        "segment_id": segment_id,
        "intercept": intercept,
        "delta": delta,
        "feature_columns": list(FEATURE_COLUMNS),
        "parameters": PARAMETERS.copy(),
        "rounds": NUM_BOOST_ROUND,
        "samples": samples,
        "training_end": str(train.signal_date.max()),
        "calibration_end": str(calibration.signal_date.max()),
        "training_weight_sha256": hashlib.sha256(train_weights.tobytes()).hexdigest(),
        "calibration_weight_sha256": hashlib.sha256(calibration_weights.tobytes()).hexdigest(),
    }
    models = SurgeV2Models(boosters[0], boosters[1], metadata)
    try:
        predictions = models.predict(evaluation)
    except ValueError:
        return SurgeV2FitResult(
            fit_id, "insufficient_evidence", "prediction_invalid", samples, None, empty
        )
    return SurgeV2FitResult(fit_id, "fitted", "", samples, models, predictions)


def save_surge_v2_models(models: SurgeV2Models, directory: Path) -> None:
    """Save two native boosters and calibration inside an unpublished fit block."""
    directory.mkdir(parents=True, exist_ok=True)
    for name, booster in (("classifier", models.classifier), ("regressor", models.regressor)):
        path = directory / (name + ".txt")
        if path.exists():
            raise ValueError("model destination already exists")
        booster.save_model(str(path))
    (directory / "calibration.json").write_text(
        json.dumps(models.calibration, ensure_ascii=False, sort_keys=True, allow_nan=False),
        encoding="utf-8",
    )


def load_surge_v2_models(directory: Path) -> SurgeV2Models:
    """Load a previously hash-verified native pair without fitting again."""
    metadata = json.loads((directory / "calibration.json").read_text(encoding="utf-8"))
    if (
        metadata["feature_columns"] != list(FEATURE_COLUMNS)
        or metadata["rounds"] != NUM_BOOST_ROUND
        or metadata["parameters"] != PARAMETERS
    ):
        raise ValueError("model contract differs")
    return SurgeV2Models(
        lightgbm.Booster(model_file=str(directory / "classifier.txt")),
        lightgbm.Booster(model_file=str(directory / "regressor.txt")),
        metadata,
    )
