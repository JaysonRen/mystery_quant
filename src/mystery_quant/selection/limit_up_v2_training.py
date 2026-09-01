"""Resumable nested time-series model selection for limit_up_v2."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Final, Literal, cast

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.factors.limit_up_base_features import (
    BASIC_FEATURE_COLUMNS,
    DAY_FEATURE_COLUMNS,
    LIMIT_HISTORY_FEATURE_COLUMNS,
    ROLLING_FEATURE_COLUMNS,
)
from mystery_quant.factors.limit_up_context_features import (
    CALENDAR_FEATURE_COLUMNS,
    MARKET_FEATURE_COLUMNS,
    TECHNICAL_FEATURE_COLUMNS,
)
from mystery_quant.selection.limit_up_sequence import SEQUENCE_BATCH_ROWS
from mystery_quant.selection.limit_up_v2_analysis import (
    CLUSTERS_FILENAME,
    SELECTED_FEATURES_FILENAME,
)
from mystery_quant.selection.limit_up_v2_contract import (
    CROSS_SECTION_FEATURES,
    FREE_TURNOVER_FEATURES,
    LIMIT_ECOLOGY_FEATURES,
    LIMIT_STAGE_FEATURES,
)
from mystery_quant.selection.limit_up_v2_metrics import (
    BootstrapInterval,
    RankingEvaluation,
    ensemble_percentile_scores,
    evaluate_daily_ranking,
    paired_moving_block_bootstrap,
)
from mystery_quant.selection.limit_up_v2_store import (
    V2DatasetStore,
    V2FeatureSequence,
    save_array,
    write_manifest,
)

INNER_YEARS: Final[tuple[int, ...]] = (2019, 2020, 2021, 2022)
OUTER_YEARS: Final[tuple[int, ...]] = (2023, 2024, 2025, 2026)
FINAL_SEEDS: Final[tuple[int, ...]] = (42, 2026, 3407)
EARLY_VALID_DAYS: Final[int] = 126
MAX_BOOST_ROUNDS: Final[int] = 1500
EARLY_STOPPING_ROUNDS: Final[int] = 100
BOOTSTRAP_SAMPLES: Final[int] = 2000
TRAINING_CONTRACT_REVISION: Final[int] = 1
TemporalPolicy = Literal["equal", "half_life_4y", "recent_5y"]


@dataclass(frozen=True)
class Recipe:
    """One bounded LightGBM configuration from the approved search space."""

    name: str
    objective: str
    num_leaves: int
    max_depth: int
    min_child_samples: int
    feature_fraction: float
    lambda_l1: float
    lambda_l2: float
    min_gain_to_split: float = 0.05
    path_smooth: float = 20.0


RECIPES: Final[tuple[Recipe, ...]] = (
    Recipe("rank_balanced", "lambdarank", 40, 7, 500, 0.80, 0.2, 5.0),
    Recipe("rank_stable_31", "lambdarank", 31, 6, 1000, 0.70, 0.5, 10.0),
    Recipe("rank_compact_24", "lambdarank", 24, 6, 1500, 0.65, 0.5, 10.0),
    Recipe("rank_regularized_31", "lambdarank", 31, 6, 2000, 0.70, 1.0, 20.0),
    Recipe("rank_expressive_48", "lambdarank", 48, 7, 500, 0.80, 0.2, 10.0),
    Recipe("xendcg_stable_31", "rank_xendcg", 31, 6, 1000, 0.70, 0.5, 10.0),
    Recipe("xendcg_balanced_40", "rank_xendcg", 40, 7, 500, 0.80, 0.2, 5.0),
    Recipe("xendcg_regularized_31", "rank_xendcg", 31, 6, 2000, 0.70, 1.0, 20.0),
)
BINARY_BASELINE: Final[Recipe] = Recipe(
    "binary_v2_baseline", "binary", 48, 7, 500, 0.75, 0.2, 5.0, 0.01, 10.0
)


@dataclass(frozen=True)
class V2TrainConfig:
    """Runtime controls for one resumable nested experiment run."""

    dataset_dir: Path
    output_dir: Path
    full: bool = True
    max_hours: float = 24.0
    num_threads: int = max(1, min((os.cpu_count() or 2) - 1, 8))
    max_boost_rounds: int = MAX_BOOST_ROUNDS
    early_stopping_rounds: int = EARLY_STOPPING_ROUNDS
    bootstrap_samples: int = BOOTSTRAP_SAMPLES


@dataclass(frozen=True)
class V2TrainResult:
    """Top-level outcome of one complete or budget-limited run."""

    status: str
    passed: bool
    candidate_recipe: str | None
    baseline_recipe: str | None
    outer_precision_at_10: float | None
    baseline_precision_at_10: float | None
    bootstrap_lower_bound: float | None
    report_path: Path


@dataclass(frozen=True)
class FoldRows:
    """Purged, early-stopping, and evaluation row selections for one year."""

    year: int
    train: NDArray[np.int64]
    early_valid: NDArray[np.int64]
    refit: NDArray[np.int64]
    evaluation: NDArray[np.int64]


@dataclass(frozen=True)
class TrialOutcome:
    """Persisted result of one recipe/window/seed experiment."""

    trial_id: str
    recipe: Recipe
    year: int
    policy: TemporalPolicy
    seed: int
    feature_names: tuple[str, ...]
    best_iteration: int
    evaluation: RankingEvaluation
    scores: NDArray[np.float64]
    feature_gain: dict[str, float]
    model_path: Path
    was_trained: bool


@dataclass
class _Budget:
    hours: float
    started: float = field(default_factory=time.monotonic)

    @property
    def exhausted(self) -> bool:
        return time.monotonic() - self.started >= self.hours * 3600.0


class _BudgetReached(RuntimeError):
    pass


def train_v2(config: V2TrainConfig) -> V2TrainResult:
    """Run or resume feature selection, inner search, and locked outer tests."""
    if not config.full:
        raise ValueError("train-v2 requires full=True; compact sampling is inner-screening only")
    if config.max_hours <= 0.0:
        raise ValueError("max_hours must be positive")
    store = V2DatasetStore.load(config.dataset_dir)
    static_features, clusters = _load_analysis_contract(config.dataset_dir, store)
    config.output_dir.mkdir(parents=True, exist_ok=True)
    budget = _Budget(config.max_hours)
    report_path = config.output_dir / "training_report.json"
    try:
        selected_features, ablation = _select_features(
            config, store, static_features, clusters, budget
        )
        baseline_recipe, candidate_recipe, candidate_policy, inner_report = _select_recipes(
            config, store, selected_features, budget
        )
        outer = _run_outer_confirmation(
            config,
            store,
            selected_features,
            baseline_recipe,
            candidate_recipe,
            candidate_policy,
            budget,
        )
    except _BudgetReached:
        budget_payload: dict[str, object] = {
            "status": "budget_exhausted_after_complete_trial",
            "dataset_fingerprint": store.dataset_fingerprint,
            "finished_at": datetime.now(UTC).isoformat(),
            "note": "resume the same command; completed trials are reused",
        }
        write_manifest(report_path, budget_payload)
        return V2TrainResult(
            str(budget_payload["status"]),
            False,
            None,
            None,
            None,
            None,
            None,
            report_path,
        )
    passed = bool(outer["passed"])
    candidate_paths: list[Path] = []
    baseline_paths: list[Path] = []
    if passed:
        try:
            candidate_paths, baseline_paths = _refit_locked_models(
                config,
                store,
                selected_features,
                baseline_recipe,
                candidate_recipe,
                candidate_policy,
                cast(list[int], outer["candidate_iterations"]),
                cast(list[int], outer["baseline_iterations"]),
                budget,
            )
        except _BudgetReached:
            budget_payload = {
                "status": "budget_exhausted_after_complete_refit",
                "dataset_fingerprint": store.dataset_fingerprint,
                "finished_at": datetime.now(UTC).isoformat(),
                "note": "resume the same command; completed refits are reused",
            }
            write_manifest(report_path, budget_payload)
            return V2TrainResult(
                str(budget_payload["status"]),
                False,
                candidate_recipe.name,
                baseline_recipe.name,
                float(cast(float, outer["candidate_precision_at_10"])),
                float(cast(float, outer["baseline_precision_at_10"])),
                None,
                report_path,
            )
        _install_candidate(
            config,
            store,
            selected_features,
            baseline_recipe,
            candidate_recipe,
            candidate_policy,
            candidate_paths,
            baseline_paths,
            outer,
        )
    payload: dict[str, object] = {
        "status": "candidate_created" if passed else "historical_gate_failed",
        "dataset_fingerprint": store.dataset_fingerprint,
        "finished_at": datetime.now(UTC).isoformat(),
        "selected_features": list(selected_features),
        "feature_ablation": ablation,
        "inner_selection": inner_report,
        "outer_confirmation": outer,
        "candidate_artifacts": [str(path) for path in candidate_paths],
        "baseline_artifacts": [str(path) for path in baseline_paths],
    }
    write_manifest(report_path, payload)
    return V2TrainResult(
        str(payload["status"]),
        passed,
        candidate_recipe.name,
        baseline_recipe.name,
        float(cast(float, outer["candidate_precision_at_10"])),
        float(cast(float, outer["baseline_precision_at_10"])),
        float(
            cast(
                float,
                cast(dict[str, object], outer["candidate_vs_baseline_bootstrap"])["lower_5pct"],
            )
        ),
        report_path,
    )


def _load_analysis_contract(
    dataset_dir: Path, store: V2DatasetStore
) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...]]:
    selected_path = dataset_dir / SELECTED_FEATURES_FILENAME
    clusters_path = dataset_dir / CLUSTERS_FILENAME
    if not selected_path.is_file() or not clusters_path.is_file():
        raise FileNotFoundError("run model analyze-v2 before train-v2")
    selected_payload = json.loads(selected_path.read_text(encoding="utf-8"))
    cluster_payload = json.loads(clusters_path.read_text(encoding="utf-8"))
    if not isinstance(selected_payload, dict) or not isinstance(cluster_payload, dict):
        raise ValueError("v2 analysis artifacts must be JSON objects")
    if selected_payload.get("dataset_fingerprint") != store.dataset_fingerprint:
        raise ValueError("v2 static feature analysis does not match the dataset fingerprint")
    raw_features = selected_payload.get("features")
    if not isinstance(raw_features, list) or not all(
        isinstance(value, str) for value in raw_features
    ):
        raise ValueError("v2 selected feature artifact is invalid")
    raw_clusters = cluster_payload.get("clusters", [])
    clusters: list[tuple[str, ...]] = []
    if isinstance(raw_clusters, list):
        for payload in raw_clusters:
            if not isinstance(payload, dict) or not isinstance(payload.get("features"), list):
                raise ValueError("v2 correlation cluster artifact is invalid")
            clusters.append(tuple(str(value) for value in payload["features"]))
    return tuple(raw_features), tuple(clusters)


def _fold_rows(store: V2DatasetStore, year: int) -> FoldRows:
    dates = store.signal_dates.astype("datetime64[D]", copy=False)
    known = np.isin(store.labels, (0, 1))
    evaluation_start = np.datetime64(f"{year:04d}-01-01", "D")
    evaluation_end = np.datetime64(f"{year + 1:04d}-01-01", "D")
    prior_days = np.unique(dates[known & (dates < evaluation_start)])
    if len(prior_days) < EARLY_VALID_DAYS + 2:
        raise ValueError(f"year {year} lacks purged early-stopping history")
    early_days = prior_days[-(EARLY_VALID_DAYS + 1) : -1]
    train_days = prior_days[: -(EARLY_VALID_DAYS + 2)]
    if len(train_days) == 0:
        raise ValueError(f"year {year} has no purged training rows")
    train = np.flatnonzero(known & (dates <= train_days[-1])).astype(np.int64)
    early = np.flatnonzero(known & (dates >= early_days[0]) & (dates <= early_days[-1])).astype(
        np.int64
    )
    refit = np.flatnonzero(known & (dates <= prior_days[-2])).astype(np.int64)
    evaluation = np.flatnonzero(
        known & (dates >= evaluation_start) & (dates < evaluation_end)
    ).astype(np.int64)
    if len(evaluation) == 0:
        raise ValueError(f"year {year} has no observable evaluation rows")
    _require_daily_groups(store, early)
    _require_daily_groups(store, evaluation)
    return FoldRows(year, train, early, refit, evaluation)


def _require_daily_groups(store: V2DatasetStore, rows: NDArray[np.int64]) -> None:
    dates = store.signal_dates[rows]
    bounds = _group_bounds(dates)
    if bool(np.any(np.diff(bounds) < 10)):
        raise ValueError("full-market evaluation contains fewer than ten candidates on a day")


def _compact_training_rows(
    store: V2DatasetStore,
    rows: NDArray[np.int64],
    *,
    seed: int,
) -> NDArray[np.int64]:
    dates = store.signal_dates[rows]
    labels = store.labels[rows]
    bounds = _group_bounds(dates)
    rng = np.random.default_rng(seed)
    selected: list[NDArray[np.int64]] = []
    for start, stop in pairwise(bounds):
        local = np.arange(start, stop, dtype=np.int64)
        positives = local[labels[start:stop] == 1]
        if len(positives) == 0:
            continue
        negatives = local[labels[start:stop] == 0]
        negative_count = min(20 * len(positives), 1000, len(negatives))
        chosen_negative = rng.choice(negatives, size=negative_count, replace=False)
        selected.append(np.sort(rows[np.concatenate((positives, chosen_negative))]))
    if not selected:
        raise ValueError("compact training sample contains no positive date groups")
    return np.concatenate(selected)


def _apply_temporal_policy(
    store: V2DatasetStore,
    rows: NDArray[np.int64],
    policy: TemporalPolicy,
    reference_date: np.datetime64,
) -> tuple[NDArray[np.int64], NDArray[np.float32] | None]:
    dates = store.signal_dates[rows].astype("datetime64[D]", copy=False)
    if policy == "recent_5y":
        cutoff = reference_date - np.timedelta64(5 * 365, "D")
        selected = rows[dates >= cutoff]
        if len(selected) == 0:
            raise ValueError("recent-five-year policy removed all training rows")
        return selected, None
    if policy == "half_life_4y":
        age_days = (reference_date - dates).astype("timedelta64[D]").astype(np.float64)
        weights = np.power(0.5, np.maximum(age_days, 0.0) / (4.0 * 365.25))
        return rows, weights.astype(np.float32)
    return rows, None


def _run_trial(
    config: V2TrainConfig,
    store: V2DatasetStore,
    fold: FoldRows,
    recipe: Recipe,
    feature_names: tuple[str, ...],
    *,
    policy: TemporalPolicy,
    seed: int,
    compact: bool,
) -> TrialOutcome:
    trial_id = _trial_id(recipe, fold.year, policy, seed, feature_names, compact)
    trial_dir = config.output_dir / "experiments" / trial_id
    cached = _load_trial(trial_dir, store, fold, recipe, feature_names, policy, seed)
    if cached is not None:
        return cached
    train_rows = fold.train
    if compact:
        train_rows = _compact_training_rows(store, train_rows, seed=seed)
    reference_date = np.datetime64(f"{fold.year:04d}-01-01", "D")
    train_rows, weights = _apply_temporal_policy(store, train_rows, policy, reference_date)
    params = _booster_params(recipe, seed=seed, num_threads=config.num_threads)
    _apply_binary_class_weight(params, store.labels[train_rows], recipe)
    train_set = _as_lightgbm_dataset(
        store,
        train_rows,
        feature_names,
        recipe,
        params,
        weights=weights,
    )
    valid_set = _as_lightgbm_dataset(
        store,
        fold.early_valid,
        feature_names,
        recipe,
        params,
        reference=train_set,
    )
    booster = lgb.train(
        params,
        train_set,
        num_boost_round=config.max_boost_rounds,
        valid_sets=[valid_set],
        valid_names=["early_valid"],
        callbacks=[
            lgb.early_stopping(config.early_stopping_rounds, verbose=False),
            lgb.log_evaluation(100),
        ],
    )
    best_iteration = _best_iteration(booster)
    del train_set, valid_set, booster
    refit_rows = fold.refit
    if compact:
        refit_rows = _compact_training_rows(store, refit_rows, seed=seed)
    refit_rows, refit_weights = _apply_temporal_policy(store, refit_rows, policy, reference_date)
    refit_params = _booster_params(recipe, seed=seed, num_threads=config.num_threads)
    _apply_binary_class_weight(refit_params, store.labels[refit_rows], recipe)
    refit_set = _as_lightgbm_dataset(
        store,
        refit_rows,
        feature_names,
        recipe,
        refit_params,
        weights=refit_weights,
    )
    booster = lgb.train(refit_params, refit_set, num_boost_round=best_iteration)
    scores = _predict_rows(booster, store, fold.evaluation, feature_names)
    evaluation = evaluate_daily_ranking(
        store.signal_dates[fold.evaluation],
        store.ts_codes[fold.evaluation],
        store.labels[fold.evaluation],
        scores,
    )
    trial_dir.mkdir(parents=True, exist_ok=True)
    model_path = trial_dir / "model.txt"
    booster.save_model(str(model_path), num_iteration=best_iteration)
    save_array(trial_dir / "scores.npy", scores)
    _write_csv(evaluation.daily, trial_dir / "daily.csv")
    gain_values = booster.feature_importance(importance_type="gain")
    gain = {name: float(value) for name, value in zip(feature_names, gain_values, strict=True)}
    meta = {
        "dataset_fingerprint": store.dataset_fingerprint,
        "training_contract_revision": TRAINING_CONTRACT_REVISION,
        "trial_id": trial_id,
        "recipe": recipe.name,
        "year": fold.year,
        "policy": policy,
        "seed": seed,
        "compact": compact,
        "feature_names": list(feature_names),
        "best_iteration": best_iteration,
        "metrics": evaluation.summary.as_dict(),
        "feature_gain": gain,
        "evaluation_rows": len(fold.evaluation),
        "refit_rows": len(refit_rows),
    }
    write_manifest(trial_dir / "meta.json", meta)
    return TrialOutcome(
        trial_id,
        recipe,
        fold.year,
        policy,
        seed,
        feature_names,
        best_iteration,
        evaluation,
        scores,
        gain,
        model_path,
        True,
    )


def _as_lightgbm_dataset(
    store: V2DatasetStore,
    rows: NDArray[np.int64],
    feature_names: tuple[str, ...],
    recipe: Recipe,
    params: dict[str, object],
    *,
    weights: NDArray[np.float32] | None = None,
    reference: lgb.Dataset | None = None,
) -> lgb.Dataset:
    sequence = V2FeatureSequence(store, rows, feature_names)
    group = None
    if recipe.objective != "binary":
        group = np.diff(_group_bounds(store.signal_dates[rows])).astype(np.int32)
    dataset_params = {
        "max_bin": params["max_bin"],
        "histogram_pool_size": params["histogram_pool_size"],
        "feature_pre_filter": False,
    }
    return lgb.Dataset(
        sequence,
        label=np.ascontiguousarray(store.labels[rows], dtype=np.float32),
        weight=None if weights is None else np.ascontiguousarray(weights),
        group=group,
        feature_name=list(feature_names),
        reference=reference,
        free_raw_data=True,
        params=dataset_params,
    )


def _booster_params(recipe: Recipe, *, seed: int, num_threads: int) -> dict[str, object]:
    params: dict[str, object] = {
        "objective": recipe.objective,
        "metric": "binary_logloss" if recipe.objective == "binary" else "ndcg",
        "boosting_type": "gbdt",
        "learning_rate": 0.03,
        "num_leaves": recipe.num_leaves,
        "max_depth": recipe.max_depth,
        "min_child_samples": recipe.min_child_samples,
        "feature_fraction": recipe.feature_fraction,
        "bagging_fraction": 0.80,
        "bagging_freq": 1,
        "lambda_l1": recipe.lambda_l1,
        "lambda_l2": recipe.lambda_l2,
        "min_gain_to_split": recipe.min_gain_to_split,
        "path_smooth": recipe.path_smooth,
        "max_bin": 255,
        "histogram_pool_size": 256,
        "force_col_wise": True,
        "deterministic": True,
        "num_threads": num_threads,
        "seed": seed,
        "data_random_seed": seed,
        "feature_fraction_seed": seed,
        "bagging_seed": seed,
        "feature_pre_filter": False,
        "verbosity": -1,
    }
    if recipe.objective != "binary":
        params.update(
            {
                "eval_at": [10],
                "label_gain": [0, 1],
            }
        )
    if recipe.objective == "lambdarank":
        params["lambdarank_truncation_level"] = 13
    return params


def _predict_rows(
    booster: lgb.Booster,
    store: V2DatasetStore,
    rows: NDArray[np.int64],
    feature_names: tuple[str, ...],
) -> NDArray[np.float64]:
    result = np.empty(len(rows), dtype=np.float64)
    for start in range(0, len(rows), SEQUENCE_BATCH_ROWS):
        stop = min(start + SEQUENCE_BATCH_ROWS, len(rows))
        features = store.read_feature_rows(rows[start:stop], feature_names)
        prediction = booster.predict(features, num_iteration=_best_iteration(booster))
        result[start:stop] = np.asarray(prediction, dtype=np.float64)
    return result


def _load_trial(
    trial_dir: Path,
    store: V2DatasetStore,
    fold: FoldRows,
    recipe: Recipe,
    feature_names: tuple[str, ...],
    policy: TemporalPolicy,
    seed: int,
) -> TrialOutcome | None:
    meta_path = trial_dir / "meta.json"
    model_path = trial_dir / "model.txt"
    scores_path = trial_dir / "scores.npy"
    if not meta_path.is_file() or not model_path.is_file() or not scores_path.is_file():
        return None
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    expected = {
        "dataset_fingerprint": store.dataset_fingerprint,
        "training_contract_revision": TRAINING_CONTRACT_REVISION,
        "recipe": recipe.name,
        "year": fold.year,
        "policy": policy,
        "seed": seed,
        "feature_names": list(feature_names),
        "evaluation_rows": len(fold.evaluation),
    }
    if not isinstance(payload, dict) or any(
        payload.get(key) != value for key, value in expected.items()
    ):
        return None
    scores = np.load(scores_path, mmap_mode="r", allow_pickle=False).astype(np.float64, copy=False)
    if scores.shape != (len(fold.evaluation),):
        return None
    evaluation = evaluate_daily_ranking(
        store.signal_dates[fold.evaluation],
        store.ts_codes[fold.evaluation],
        store.labels[fold.evaluation],
        scores,
    )
    raw_gain = payload.get("feature_gain", {})
    if not isinstance(raw_gain, dict):
        return None
    return TrialOutcome(
        str(payload.get("trial_id", trial_dir.name)),
        recipe,
        fold.year,
        policy,
        seed,
        feature_names,
        int(payload.get("best_iteration", 0)),
        evaluation,
        scores,
        {str(key): float(value) for key, value in raw_gain.items()},
        model_path,
        False,
    )


def _trial_id(
    recipe: Recipe,
    year: int,
    policy: TemporalPolicy,
    seed: int,
    features: tuple[str, ...],
    compact: bool,
) -> str:
    feature_hash = hashlib.sha256("\n".join(features).encode("utf-8")).hexdigest()[:12]
    mode = "compact" if compact else "full"
    return f"{recipe.name}_{policy}_{year}_{seed}_{mode}_{feature_hash}"


def _check_budget(budget: _Budget, outcome: TrialOutcome) -> None:
    if outcome.was_trained and budget.exhausted:
        raise _BudgetReached


def _run_fold_trials(
    config: V2TrainConfig,
    store: V2DatasetStore,
    folds: list[FoldRows],
    recipe: Recipe,
    features: tuple[str, ...],
    *,
    policy: TemporalPolicy,
    seed: int,
    compact: bool,
    budget: _Budget,
) -> list[TrialOutcome]:
    outcomes: list[TrialOutcome] = []
    for fold in folds:
        outcome = _run_trial(
            config,
            store,
            fold,
            recipe,
            features,
            policy=policy,
            seed=seed,
            compact=compact,
        )
        outcomes.append(outcome)
        _check_budget(budget, outcome)
    return outcomes


def _select_features(
    config: V2TrainConfig,
    store: V2DatasetStore,
    static_features: tuple[str, ...],
    clusters: tuple[tuple[str, ...], ...],
    budget: _Budget,
) -> tuple[tuple[str, ...], dict[str, object]]:
    stable = next(recipe for recipe in RECIPES if recipe.name == "rank_stable_31")
    folds = [_fold_rows(store, year) for year in INNER_YEARS]
    full_outcomes = _run_fold_trials(
        config,
        store,
        folds,
        stable,
        static_features,
        policy="equal",
        seed=42,
        compact=True,
        budget=budget,
    )
    representatives = _gain_stable_representatives(clusters, full_outcomes)
    candidates: dict[str, tuple[str, ...]] = {
        "base_day_and_basic": tuple(
            name
            for name in (*DAY_FEATURE_COLUMNS, *BASIC_FEATURE_COLUMNS)
            if name in static_features
        ),
        "base_rolling": tuple(name for name in ROLLING_FEATURE_COLUMNS if name in static_features),
        "base_limit_history": tuple(
            name for name in LIMIT_HISTORY_FEATURE_COLUMNS if name in static_features
        ),
        "context_technical": tuple(
            name for name in TECHNICAL_FEATURE_COLUMNS if name in static_features
        ),
        "context_market": tuple(name for name in MARKET_FEATURE_COLUMNS if name in static_features),
        "context_calendar": tuple(
            name for name in CALENDAR_FEATURE_COLUMNS if name in static_features
        ),
        "limit_stage": tuple(name for name in LIMIT_STAGE_FEATURES if name in static_features),
        "free_turnover": tuple(name for name in FREE_TURNOVER_FEATURES if name in static_features),
        "limit_ecology": tuple(name for name in LIMIT_ECOLOGY_FEATURES if name in static_features),
        "cross_section": tuple(name for name in CROSS_SECTION_FEATURES if name in static_features),
    }
    redundant = tuple(
        name
        for cluster in clusters
        for name in cluster
        if name in static_features and name != representatives.get(cluster)
    )
    if redundant:
        candidates["correlation_redundancy"] = redundant
    decisions: dict[str, object] = {}
    accepted: list[str] = []
    outcomes_by_group: dict[str, list[TrialOutcome]] = {}
    for name, removed in candidates.items():
        if not removed:
            continue
        reduced = tuple(feature for feature in static_features if feature not in removed)
        outcomes = _run_fold_trials(
            config,
            store,
            folds,
            stable,
            reduced,
            policy="equal",
            seed=42,
            compact=True,
            budget=budget,
        )
        passed, evidence = _ablation_gate(full_outcomes, outcomes, samples=config.bootstrap_samples)
        decisions[name] = {
            "removed_features": list(removed),
            "accepted": passed,
            **evidence,
        }
        outcomes_by_group[name] = outcomes
        if passed:
            accepted.append(name)
    removed_union = {feature for name in accepted for feature in candidates[name]}
    selected = tuple(feature for feature in static_features if feature not in removed_union)
    joint_evidence: dict[str, object] | None = None
    if len(accepted) == 1:
        joint_outcomes = outcomes_by_group[accepted[0]]
    elif len(accepted) > 1:
        joint_outcomes = _run_fold_trials(
            config,
            store,
            folds,
            stable,
            selected,
            policy="equal",
            seed=42,
            compact=True,
            budget=budget,
        )
    else:
        joint_outcomes = full_outcomes
    if accepted:
        joint_passed, joint_evidence = _ablation_gate(
            full_outcomes, joint_outcomes, samples=config.bootstrap_samples
        )
        if not joint_passed:
            selected = static_features
            accepted = []
    payload: dict[str, object] = {
        "initial_features": len(static_features),
        "selected_features": len(selected),
        "cluster_representatives": {
            "|".join(cluster): representative for cluster, representative in representatives.items()
        },
        "decisions": decisions,
        "joint_evidence": joint_evidence,
        "accepted_groups": accepted,
    }
    write_manifest(config.output_dir / "feature_ablation.json", payload)
    write_manifest(
        config.output_dir / "locked_features.json",
        {
            "dataset_fingerprint": store.dataset_fingerprint,
            "features": list(selected),
            "selection_windows": list(INNER_YEARS),
            "outer_windows_unseen": list(OUTER_YEARS),
        },
    )
    return selected, payload


def _gain_stable_representatives(
    clusters: tuple[tuple[str, ...], ...],
    outcomes: list[TrialOutcome],
) -> dict[tuple[str, ...], str]:
    normalized: list[dict[str, float]] = []
    for outcome in outcomes:
        total = sum(outcome.feature_gain.values())
        normalized.append(
            {
                name: value / total if total > 0.0 else 0.0
                for name, value in outcome.feature_gain.items()
            }
        )
    representatives: dict[tuple[str, ...], str] = {}
    for cluster in clusters:

        def score(
            name: str, current_cluster: tuple[str, ...] = cluster
        ) -> tuple[float, float, int]:
            values = np.asarray([fold.get(name, 0.0) for fold in normalized])
            return (
                float(np.median(values)),
                -float(values.std()),
                -current_cluster.index(name),
            )

        representatives[cluster] = max(cluster, key=score)
    return representatives


def _ablation_gate(
    full: list[TrialOutcome],
    reduced: list[TrialOutcome],
    *,
    samples: int,
) -> tuple[bool, dict[str, object]]:
    window_deltas: list[float] = []
    daily_differences: list[NDArray[np.float64]] = []
    for full_outcome, reduced_outcome in zip(full, reduced, strict=True):
        left = full_outcome.evaluation.daily.set_index("signal_date")
        right = reduced_outcome.evaluation.daily.set_index("signal_date")
        common = left.index.intersection(right.index)
        difference = right.loc[common, "precision_at_10"].to_numpy(dtype=np.float64) - left.loc[
            common, "precision_at_10"
        ].to_numpy(dtype=np.float64)
        window_deltas.append(float(difference.mean()))
        daily_differences.append(difference)
    interval = paired_moving_block_bootstrap(
        np.concatenate(daily_differences),
        block_size=5,
        samples=samples,
        seed=42,
    )
    passed_windows = sum(delta >= 0.0 for delta in window_deltas)
    passed = passed_windows >= 3 and interval.lower_5pct >= 0.0
    return passed, {
        "window_deltas": window_deltas,
        "non_negative_windows": passed_windows,
        "bootstrap": _interval_dict(interval),
    }


def _select_recipes(
    config: V2TrainConfig,
    store: V2DatasetStore,
    features: tuple[str, ...],
    budget: _Budget,
) -> tuple[Recipe, Recipe, TemporalPolicy, dict[str, object]]:
    folds = [_fold_rows(store, year) for year in INNER_YEARS]
    recipe_outcomes: dict[str, list[TrialOutcome]] = {}
    for recipe in RECIPES:
        outcomes: list[TrialOutcome] = []
        for fold in folds:
            outcome = _run_trial(
                config,
                store,
                fold,
                recipe,
                features,
                policy="equal",
                seed=42,
                compact=True,
            )
            outcomes.append(outcome)
            _check_budget(budget, outcome)
        recipe_outcomes[recipe.name] = outcomes
    binary_outcomes: list[TrialOutcome] = []
    for fold in folds:
        outcome = _run_trial(
            config,
            store,
            fold,
            BINARY_BASELINE,
            features,
            policy="equal",
            seed=42,
            compact=True,
        )
        binary_outcomes.append(outcome)
        _check_budget(budget, outcome)
    balanced = next(recipe for recipe in RECIPES if recipe.name == "rank_balanced")
    baseline_candidates = {
        BINARY_BASELINE.name: binary_outcomes,
        balanced.name: recipe_outcomes[balanced.name],
    }
    baseline_name = max(
        baseline_candidates,
        key=lambda name: _stability_score(baseline_candidates[name]),
    )
    baseline_recipe = BINARY_BASELINE if baseline_name == BINARY_BASELINE.name else balanced

    top_two = sorted(
        RECIPES,
        key=lambda recipe: _stability_score(recipe_outcomes[recipe.name]),
        reverse=True,
    )[:2]
    temporal_outcomes: dict[tuple[str, TemporalPolicy], list[TrialOutcome]] = {}
    for recipe in top_two:
        temporal_outcomes[(recipe.name, "equal")] = recipe_outcomes[recipe.name]
        for policy in ("half_life_4y", "recent_5y"):
            outcomes = []
            for fold in folds:
                outcome = _run_trial(
                    config,
                    store,
                    fold,
                    recipe,
                    features,
                    policy=policy,
                    seed=42,
                    compact=True,
                )
                outcomes.append(outcome)
                _check_budget(budget, outcome)
            temporal_outcomes[(recipe.name, policy)] = outcomes
    eligible_candidate_keys = tuple(
        key
        for key in temporal_outcomes
        if not (key[0] == baseline_recipe.name and key[1] == "equal")
    )
    winner_key = max(
        eligible_candidate_keys,
        key=lambda key: _stability_score(temporal_outcomes[key]),
    )
    candidate_recipe = next(recipe for recipe in RECIPES if recipe.name == winner_key[0])
    candidate_policy = winner_key[1]
    payload: dict[str, object] = {
        "strong_baseline": baseline_recipe.name,
        "candidate_recipe": candidate_recipe.name,
        "candidate_temporal_policy": candidate_policy,
        "recipe_screen": {
            name: _outcome_summary(outcomes) for name, outcomes in recipe_outcomes.items()
        },
        "baseline_screen": {
            name: _outcome_summary(outcomes) for name, outcomes in baseline_candidates.items()
        },
        "temporal_screen": {
            f"{name}:{policy}": _outcome_summary(outcomes)
            for (name, policy), outcomes in temporal_outcomes.items()
        },
    }
    write_manifest(config.output_dir / "inner_selection.json", payload)
    return baseline_recipe, candidate_recipe, candidate_policy, payload


def _stability_score(outcomes: list[TrialOutcome]) -> float:
    precisions = np.asarray(
        [outcome.evaluation.summary.precision_at_10 for outcome in outcomes],
        dtype=np.float64,
    )
    return float(precisions.mean() - precisions.std(ddof=0))


def _outcome_summary(outcomes: list[TrialOutcome]) -> dict[str, object]:
    precisions = np.asarray(
        [outcome.evaluation.summary.precision_at_10 for outcome in outcomes],
        dtype=np.float64,
    )
    random = np.asarray(
        [outcome.evaluation.summary.random_precision_at_10 for outcome in outcomes],
        dtype=np.float64,
    )
    return {
        "years": [outcome.year for outcome in outcomes],
        "precision_at_10": precisions.tolist(),
        "mean_precision_at_10": float(precisions.mean()),
        "std_precision_at_10": float(precisions.std(ddof=0)),
        "stability_score": _stability_score(outcomes),
        "median_excess_over_random": float(np.median(precisions - random)),
        "best_iterations": [outcome.best_iteration for outcome in outcomes],
    }


def _run_outer_confirmation(
    config: V2TrainConfig,
    store: V2DatasetStore,
    features: tuple[str, ...],
    baseline_recipe: Recipe,
    candidate_recipe: Recipe,
    candidate_policy: TemporalPolicy,
    budget: _Budget,
) -> dict[str, object]:
    window_payloads: list[dict[str, object]] = []
    combined_daily: list[pd.DataFrame] = []
    candidate_iterations: list[int] = []
    baseline_iterations: list[int] = []
    for year in OUTER_YEARS:
        fold = _fold_rows(store, year)
        candidate_outcomes: list[TrialOutcome] = []
        baseline_outcomes: list[TrialOutcome] = []
        for seed in FINAL_SEEDS:
            candidate = _run_trial(
                config,
                store,
                fold,
                candidate_recipe,
                features,
                policy=candidate_policy,
                seed=seed,
                compact=not config.full,
            )
            candidate_outcomes.append(candidate)
            candidate_iterations.append(candidate.best_iteration)
            _check_budget(budget, candidate)
            baseline = _run_trial(
                config,
                store,
                fold,
                baseline_recipe,
                features,
                policy="equal",
                seed=seed,
                compact=not config.full,
            )
            baseline_outcomes.append(baseline)
            baseline_iterations.append(baseline.best_iteration)
            _check_budget(budget, baseline)
        dates = store.signal_dates[fold.evaluation]
        codes = store.ts_codes[fold.evaluation]
        labels = store.labels[fold.evaluation]
        candidate_scores = ensemble_percentile_scores(
            dates,
            np.column_stack([outcome.scores for outcome in candidate_outcomes]),
        )
        baseline_scores = ensemble_percentile_scores(
            dates,
            np.column_stack([outcome.scores for outcome in baseline_outcomes]),
        )
        candidate_evaluation = evaluate_daily_ranking(dates, codes, labels, candidate_scores)
        baseline_evaluation = evaluate_daily_ranking(dates, codes, labels, baseline_scores)
        daily = candidate_evaluation.daily.loc[
            :,
            [
                "signal_date",
                "candidates",
                "positives",
                "positive_rate",
                "precision_at_10",
                "hits_at_10",
            ],
        ].rename(
            columns={
                "precision_at_10": "candidate_precision_at_10",
                "hits_at_10": "candidate_hits_at_10",
            }
        )
        daily["baseline_precision_at_10"] = baseline_evaluation.daily["precision_at_10"].to_numpy()
        daily["baseline_hits_at_10"] = baseline_evaluation.daily["hits_at_10"].to_numpy()
        daily["year"] = year
        combined_daily.append(daily)
        delta = (
            candidate_evaluation.summary.precision_at_10
            - baseline_evaluation.summary.precision_at_10
        )
        interval = paired_moving_block_bootstrap(
            daily["candidate_precision_at_10"].to_numpy(dtype=np.float64)
            - daily["baseline_precision_at_10"].to_numpy(dtype=np.float64),
            block_size=5,
            samples=config.bootstrap_samples,
            seed=year,
        )
        window_payloads.append(
            {
                "year": year,
                "candidate": candidate_evaluation.summary.as_dict(),
                "baseline": baseline_evaluation.summary.as_dict(),
                "precision_delta": delta,
                "bootstrap": _interval_dict(interval),
            }
        )
    daily_all = pd.concat(combined_daily, ignore_index=True)
    _write_csv(daily_all, config.output_dir / "outer_daily_metrics.csv")
    paired = paired_moving_block_bootstrap(
        daily_all["candidate_precision_at_10"].to_numpy(dtype=np.float64)
        - daily_all["baseline_precision_at_10"].to_numpy(dtype=np.float64),
        block_size=20,
        samples=config.bootstrap_samples,
        seed=42,
    )
    random_interval = paired_moving_block_bootstrap(
        daily_all["candidate_precision_at_10"].to_numpy(dtype=np.float64)
        - daily_all["positive_rate"].to_numpy(dtype=np.float64),
        block_size=20,
        samples=config.bootstrap_samples,
        seed=2026,
    )
    window_deltas = [float(cast(float, payload["precision_delta"])) for payload in window_payloads]
    monthly = daily_all.copy()
    monthly["month"] = pd.to_datetime(monthly["signal_date"]).dt.to_period("M").astype(str)
    monthly_stability = (
        monthly.groupby("month", sort=True)
        .agg(
            days=("signal_date", "size"),
            candidate_precision_at_10=("candidate_precision_at_10", "mean"),
            baseline_precision_at_10=("baseline_precision_at_10", "mean"),
            random_precision_at_10=("positive_rate", "mean"),
            candidate_mean_hits_at_10=("candidate_hits_at_10", "mean"),
        )
        .reset_index()
    )
    monthly_stability["candidate_vs_baseline_delta"] = (
        monthly_stability["candidate_precision_at_10"]
        - monthly_stability["baseline_precision_at_10"]
    )
    positive_windows = sum(delta > 0.0 for delta in window_deltas)
    passed = (
        paired.lower_5pct > 0.0
        and positive_windows >= 3
        and float(np.median(window_deltas)) > 0.0
        and random_interval.lower_5pct > 0.0
    )
    return {
        "passed": passed,
        "windows": window_payloads,
        "monthly_stability": monthly_stability.to_dict(orient="records"),
        "positive_windows": positive_windows,
        "median_window_delta": float(np.median(window_deltas)),
        "candidate_precision_at_10": float(daily_all["candidate_precision_at_10"].mean()),
        "baseline_precision_at_10": float(daily_all["baseline_precision_at_10"].mean()),
        "candidate_vs_baseline_bootstrap": _interval_dict(paired),
        "candidate_vs_random_bootstrap": _interval_dict(random_interval),
        "candidate_iterations": candidate_iterations,
        "baseline_iterations": baseline_iterations,
    }


def _refit_locked_models(
    config: V2TrainConfig,
    store: V2DatasetStore,
    features: tuple[str, ...],
    baseline_recipe: Recipe,
    candidate_recipe: Recipe,
    candidate_policy: TemporalPolicy,
    candidate_iterations: list[int],
    baseline_iterations: list[int],
    budget: _Budget,
) -> tuple[list[Path], list[Path]]:
    candidate_rounds = max(1, int(np.median(candidate_iterations)))
    baseline_rounds = max(1, int(np.median(baseline_iterations)))
    candidate_paths: list[Path] = []
    baseline_paths: list[Path] = []
    for seed in FINAL_SEEDS:
        candidate_path, trained = _fit_final_model(
            config,
            store,
            features,
            candidate_recipe,
            candidate_policy,
            seed,
            candidate_rounds,
            artifact_kind="candidate",
        )
        candidate_paths.append(candidate_path)
        if trained and budget.exhausted:
            raise _BudgetReached
        baseline_path, trained = _fit_final_model(
            config,
            store,
            features,
            baseline_recipe,
            "equal",
            seed,
            baseline_rounds,
            artifact_kind="baseline",
        )
        baseline_paths.append(baseline_path)
        if trained and budget.exhausted:
            raise _BudgetReached
    return candidate_paths, baseline_paths


def _fit_final_model(
    config: V2TrainConfig,
    store: V2DatasetStore,
    features: tuple[str, ...],
    recipe: Recipe,
    policy: TemporalPolicy,
    seed: int,
    rounds: int,
    *,
    artifact_kind: str,
) -> tuple[Path, bool]:
    feature_hash = hashlib.sha256("\n".join(features).encode("utf-8")).hexdigest()[:12]
    trial_dir = (
        config.output_dir
        / "experiments"
        / f"final_{artifact_kind}_{recipe.name}_{policy}_{seed}_{rounds}_{feature_hash}"
    )
    model_path = trial_dir / "model.txt"
    meta_path = trial_dir / "meta.json"
    if model_path.is_file() and meta_path.is_file():
        payload = json.loads(meta_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and payload == {
            "dataset_fingerprint": store.dataset_fingerprint,
            "training_contract_revision": TRAINING_CONTRACT_REVISION,
            "recipe": recipe.name,
            "policy": policy,
            "seed": seed,
            "rounds": rounds,
            "feature_names": list(features),
        }:
            return model_path, False
    rows = np.flatnonzero(np.isin(store.labels, (0, 1))).astype(np.int64)
    reference_date = store.signal_dates[rows].max() + np.timedelta64(1, "D")
    rows, weights = _apply_temporal_policy(store, rows, policy, reference_date)
    params = _booster_params(recipe, seed=seed, num_threads=config.num_threads)
    _apply_binary_class_weight(params, store.labels[rows], recipe)
    train_set = _as_lightgbm_dataset(
        store,
        rows,
        features,
        recipe,
        params,
        weights=weights,
    )
    booster = lgb.train(params, train_set, num_boost_round=rounds)
    trial_dir.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(model_path), num_iteration=rounds)
    write_manifest(
        meta_path,
        {
            "dataset_fingerprint": store.dataset_fingerprint,
            "training_contract_revision": TRAINING_CONTRACT_REVISION,
            "recipe": recipe.name,
            "policy": policy,
            "seed": seed,
            "rounds": rounds,
            "feature_names": list(features),
        },
    )
    return model_path, True


def _install_candidate(
    config: V2TrainConfig,
    store: V2DatasetStore,
    features: tuple[str, ...],
    baseline_recipe: Recipe,
    candidate_recipe: Recipe,
    candidate_policy: TemporalPolicy,
    candidate_paths: list[Path],
    baseline_paths: list[Path],
    outer: dict[str, object],
) -> None:
    candidate_dir = config.output_dir / "candidate"
    candidate_dir.mkdir(parents=True, exist_ok=True)
    installed_candidates = [
        _atomic_copy(path, candidate_dir / f"model_seed_{seed}.txt")
        for path, seed in zip(candidate_paths, FINAL_SEEDS, strict=True)
    ]
    installed_baselines = [
        _atomic_copy(path, candidate_dir / f"baseline_seed_{seed}.txt")
        for path, seed in zip(baseline_paths, FINAL_SEEDS, strict=True)
    ]
    _atomic_copy(
        config.output_dir / "outer_daily_metrics.csv",
        candidate_dir / "outer_daily_metrics.csv",
    )
    lock_date = str(store.signal_dates.max().astype("datetime64[D]"))
    candidate_id = hashlib.sha256(
        (
            store.dataset_fingerprint
            + candidate_recipe.name
            + candidate_policy
            + "\n".join(features)
        ).encode("utf-8")
    ).hexdigest()
    payload = {
        "artifact_kind": "candidate",
        "training_contract_revision": TRAINING_CONTRACT_REVISION,
        "candidate_id": candidate_id,
        "dataset_fingerprint": store.dataset_fingerprint,
        "contract_fingerprint": store.manifest["feature_contract_fingerprint"],
        "shared_schema_fingerprint": store.shared.schema_fingerprint,
        "lock_date": lock_date,
        "score_semantics": "within_day_percentile_rank_ensemble",
        "top_k": 10,
        "seeds": list(FINAL_SEEDS),
        "features": list(features),
        "candidate_recipe": candidate_recipe.name,
        "candidate_policy": candidate_policy,
        "baseline_recipe": baseline_recipe.name,
        "candidate_models": [path.name for path in installed_candidates],
        "baseline_models": [path.name for path in installed_baselines],
        "historical_gate": outer,
        "created_at": datetime.now(UTC).isoformat(),
        "probability_calibration": None,
        "portfolio_advice": None,
    }
    write_manifest(candidate_dir / "candidate.meta.json", payload)
    write_manifest(
        config.output_dir / "locked_experiment.json",
        {
            "dataset_fingerprint": store.dataset_fingerprint,
            "lock_date": lock_date,
            "features": list(features),
            "candidate_recipe": candidate_recipe.name,
            "candidate_policy": candidate_policy,
            "baseline_recipe": baseline_recipe.name,
            "outer_years": list(OUTER_YEARS),
        },
    )


def _apply_binary_class_weight(
    params: dict[str, object], labels: NDArray[np.int8], recipe: Recipe
) -> None:
    if recipe.objective != "binary":
        return
    positives = int((labels == 1).sum())
    negatives = int((labels == 0).sum())
    if positives and negatives:
        params["scale_pos_weight"] = negatives / positives


def _group_bounds(dates: NDArray[np.datetime64]) -> NDArray[np.int64]:
    if len(dates) == 0:
        return np.asarray([0], dtype=np.int64)
    if bool(np.any(dates[1:] < dates[:-1])):
        raise ValueError("ranking rows must remain date sorted")
    return np.concatenate(
        (
            np.asarray([0], dtype=np.int64),
            np.flatnonzero(dates[1:] != dates[:-1]).astype(np.int64) + 1,
            np.asarray([len(dates)], dtype=np.int64),
        )
    )


def _best_iteration(booster: lgb.Booster) -> int:
    best = int(getattr(booster, "best_iteration", 0) or 0)
    return best if best > 0 else max(1, int(booster.current_iteration()))


def _interval_dict(interval: BootstrapInterval) -> dict[str, object]:
    return {
        "mean": interval.mean,
        "lower_5pct": interval.lower_5pct,
        "median": interval.median,
        "upper_95pct": interval.upper_95pct,
        "samples": interval.samples,
        "block_size": interval.block_size,
    }


def _atomic_copy(source: Path, destination: Path) -> Path:
    temporary = destination.with_name(f".{destination.name}.tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return destination


def _write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        frame.to_csv(temporary, index=False, lineterminator="\n")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
