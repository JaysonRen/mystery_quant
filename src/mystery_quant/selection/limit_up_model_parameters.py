"""Stable v1 LightGBM recipes and training-parameter assembly."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from mystery_quant.selection.limit_up_hardware import HardwareProfile
from mystery_quant.selection.limit_up_split import TrainMode

LIGHTGBM_TRAIN_PARAMS: Final[dict[str, object]] = {
    "objective": "binary",
    "metric": ["binary_logloss", "average_precision"],
    "boosting_type": "gbdt",
    "learning_rate": 0.035,
    "num_leaves": 48,
    "max_depth": 7,
    "min_child_samples": 400,
    "feature_fraction": 0.75,
    "feature_fraction_bynode": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l1": 0.1,
    "lambda_l2": 5.0,
    "min_gain_to_split": 0.01,
    "path_smooth": 10.0,
    "max_bin": 255,
    "num_threads": 0,
    "seed": 42,
    "feature_pre_filter": False,
    "verbose": -1,
}
TUNE_RECIPES: Final[dict[str, dict[str, object]]] = {
    "rank_v1": {},
    "rank_compact": {"num_leaves": 31, "min_child_samples": 600, "lambda_l2": 8.0},
    "rank_balanced": {"num_leaves": 40, "min_child_samples": 500, "lambda_l1": 0.2},
    "rank_expressive": {"num_leaves": 63, "min_child_samples": 300, "lambda_l2": 8.0},
}
NUM_BOOST_ROUND: Final[int] = 3000
EARLY_STOPPING_ROUNDS: Final[int] = 150
QUICK_NUM_BOOST_ROUND: Final[int] = 200
QUICK_EARLY_STOPPING_ROUNDS: Final[int] = 20
LOG_EVALUATION_PERIOD: Final[int] = 50
MIN_PRECISION_IMPROVEMENT: Final[float] = 0.005
MAX_HIT_RATE_DECLINE: Final[float] = 0.02
BOOTSTRAP_SAMPLES: Final[int] = 1_000
MODEL_FILENAME: Final[str] = "model.txt"
META_FILENAME: Final[str] = "model.meta.json"
PREV_MODEL_FILENAME: Final[str] = "model.prev.txt"
PREV_META_FILENAME: Final[str] = "model.prev.meta.json"
CANDIDATE_MODEL_FILENAME: Final[str] = "model.candidate.txt"
CANDIDATE_META_FILENAME: Final[str] = "model.candidate.meta.json"
QUICK_MODEL_FILENAME: Final[str] = "model.quick.txt"
QUICK_META_FILENAME: Final[str] = "model.quick.meta.json"
RUNS_FILENAME: Final[str] = "train_runs.jsonl"
LAST_RUN_FILENAME: Final[str] = "last_run.json"
FULL_MAX_BIN: Final[int] = 255
FULL_HISTOGRAM_POOL_SIZE: Final[int] = 256
FULL_THREAD_CAP: Final[int] = 2
WEIGHT_ARTIFACT_NAMES: Final[tuple[str, ...]] = (
    MODEL_FILENAME,
    META_FILENAME,
    PREV_MODEL_FILENAME,
    PREV_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    CANDIDATE_META_FILENAME,
    QUICK_MODEL_FILENAME,
    QUICK_META_FILENAME,
)


def resolve_train_mode(weekly: bool, quick: bool, full: bool) -> TrainMode:
    """Resolve the mutually exclusive public training mode flags."""
    if weekly and quick:
        raise ValueError("weekly and quick training modes are mutually exclusive")
    if full and quick:
        raise ValueError("full and quick training modes are mutually exclusive")
    if weekly:
        return "weekly"
    if quick:
        return "quick"
    return "research"


def build_booster_params(
    custom_params: Mapping[str, object] | None,
    *,
    recipe: str,
    full: bool,
    profile: HardwareProfile,
) -> dict[str, object]:
    """Build LightGBM parameters without mutating shared recipes."""
    if custom_params is not None:
        params = dict(custom_params)
        thread_count = min(profile.num_threads, FULL_THREAD_CAP) if full else profile.num_threads
        params.setdefault("num_threads", thread_count)
        if full:
            params.setdefault("histogram_pool_size", FULL_HISTOGRAM_POOL_SIZE)
        return params
    if recipe not in TUNE_RECIPES:
        raise ValueError(f"unknown model recipe: {recipe}")
    params = dict(LIGHTGBM_TRAIN_PARAMS)
    params.update(TUNE_RECIPES[recipe])
    if full:
        params["num_threads"] = min(profile.num_threads, FULL_THREAD_CAP)
        params["max_bin"] = FULL_MAX_BIN
        params["histogram_pool_size"] = FULL_HISTOGRAM_POOL_SIZE
        return params
    params["num_threads"] = profile.num_threads
    params["max_bin"] = profile.max_bin
    if recipe == "rank_v1":
        params["num_leaves"] = profile.num_leaves
        params["min_child_samples"] = profile.min_child_samples
    return params


def resolve_round_limits(
    mode: TrainMode,
    num_boost_round: int | None,
    early_stopping_rounds: int | None,
) -> tuple[int, int]:
    """Resolve explicit or mode-specific LightGBM round limits."""
    if num_boost_round is not None and early_stopping_rounds is not None:
        return num_boost_round, early_stopping_rounds
    if mode == "quick":
        return (
            num_boost_round or QUICK_NUM_BOOST_ROUND,
            early_stopping_rounds or QUICK_EARLY_STOPPING_ROUNDS,
        )
    return (
        num_boost_round or NUM_BOOST_ROUND,
        early_stopping_rounds or EARLY_STOPPING_ROUNDS,
    )


def apply_class_weight(params: dict[str, object], *, rows: int, positives: int) -> None:
    """Add the rare-positive weight to one mutable training parameter set."""
    negatives = rows - positives
    if positives > 0 and negatives > 0:
        params["scale_pos_weight"] = negatives / positives
