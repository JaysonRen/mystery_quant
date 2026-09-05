"""Fixed model recipe, fingerprints, and result values."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final, Literal, cast

from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, LABEL_GAIN

MODEL_CONTRACT_REVISION: Final[int] = 1
VALIDATION_DAYS: Final[int] = 60
INNER_FOLDS: Final[int] = 3
INNER_VALIDATION_DAYS: Final[int] = 60
RANDOM_BASELINE_SEED: Final[int] = 20260904
BOOTSTRAP_SEED: Final[int] = 20260905
BOOTSTRAP_SAMPLES: Final[int] = 10_000
NUM_BOOST_ROUND: Final[int] = 1500
EARLY_STOPPING_ROUNDS: Final[int] = 100
TRAINING_LOG_PERIOD: Final[int] = 25
MODEL_PARAMETERS: Final[dict[str, object]] = {
    "objective": "lambdarank",
    "metric": "ndcg",
    "label_gain": list(LABEL_GAIN),
    "num_leaves": 40,
    "max_depth": 7,
    "min_data_in_leaf": 500,
    "learning_rate": 0.035,
    "lambda_l1": 0.2,
    "lambda_l2": 5.0,
    "feature_fraction": 0.8,
}


@dataclass(frozen=True)
class ModelRecipe:
    """One reproducible LightGBM ranking recipe."""

    recipe_id: str
    parameters: Mapping[str, object]
    num_boost_round: int = NUM_BOOST_ROUND
    early_stopping_rounds: int = EARLY_STOPPING_ROUNDS
    first_metric_only: bool = False
    training_window_dates: int | None = None
    date_weight_half_life: int | None = None

    def as_dict(self) -> dict[str, object]:
        """Return the JSON-compatible recipe contract."""
        return {
            "recipe_id": self.recipe_id,
            "parameters": dict(self.parameters),
            "num_boost_round": self.num_boost_round,
            "early_stopping_rounds": self.early_stopping_rounds,
            "first_metric_only": self.first_metric_only,
            "training_window_dates": self.training_window_dates,
            "date_weight_half_life": self.date_weight_half_life,
        }


BASELINE_RECIPE: Final[ModelRecipe] = ModelRecipe("baseline", MODEL_PARAMETERS)

_DETERMINISTIC_RANK50_PARAMETERS: Final[dict[str, object]] = {
    **MODEL_PARAMETERS,
    "eval_at": [50, 10],
    "lambdarank_truncation_level": 53,
    "deterministic": True,
    "force_col_wise": True,
    "num_threads": 2,
    "seed": BOOTSTRAP_SEED,
    "data_random_seed": 1,
    "feature_fraction_seed": 2,
    "bagging_seed": 3,
    "extra_seed": 6,
}


def stage_one_recipes() -> tuple[ModelRecipe, ...]:
    """Return the baseline and three objective-alignment candidates."""
    aligned = dict(_DETERMINISTIC_RANK50_PARAMETERS)
    mild_gain = {**aligned, "label_gain": [0, 1, 2, 4, 15]}
    strong_gain = {**aligned, "label_gain": [0, 1, 2, 3, 20]}
    return (
        BASELINE_RECIPE,
        ModelRecipe("rank50_aligned", aligned, first_metric_only=True),
        ModelRecipe("rank50_mild_gain", mild_gain, first_metric_only=True),
        ModelRecipe("rank50_strong_gain", strong_gain, first_metric_only=True),
    )


def stage_two_recipes(parent: ModelRecipe) -> tuple[ModelRecipe, ...]:
    """Return eight bounded structural candidates derived from ``parent``."""
    common = {
        **parent.parameters,
        "eval_at": [50, 10],
        "lambdarank_truncation_level": 53,
        "deterministic": True,
        "force_col_wise": True,
        "num_threads": 2,
        "seed": BOOTSTRAP_SEED,
        "data_random_seed": 1,
        "feature_fraction_seed": 2,
        "bagging_seed": 3,
        "extra_seed": 6,
    }

    def recipe(recipe_id: str, **overrides: object) -> ModelRecipe:
        return ModelRecipe(
            recipe_id,
            {**common, **overrides},
            first_metric_only=True,
        )

    return (
        recipe("compact_24", num_leaves=24, max_depth=6, min_data_in_leaf=1000),
        recipe(
            "regularized_32",
            num_leaves=32,
            max_depth=7,
            min_data_in_leaf=1000,
            lambda_l1=0.5,
            lambda_l2=10.0,
        ),
        recipe("expressive_64", num_leaves=64, max_depth=8, min_data_in_leaf=750),
        recipe(
            "query_bagging",
            bagging_by_query=True,
            bagging_fraction=0.8,
            bagging_freq=1,
        ),
        recipe("smoothed", path_smooth=10.0, min_gain_to_split=0.01),
        ModelRecipe(
            "recent_weighted",
            common,
            first_metric_only=True,
            date_weight_half_life=252,
        ),
        ModelRecipe(
            "recent_500_dates",
            common,
            first_metric_only=True,
            training_window_dates=500,
        ),
        ModelRecipe(
            "slow_learning",
            {**common, "learning_rate": 0.02},
            num_boost_round=2500,
            early_stopping_rounds=150,
            first_metric_only=True,
        ),
    )


DEFAULT_RECIPE: Final[ModelRecipe] = stage_two_recipes(stage_one_recipes()[2])[5]


def registered_recipes() -> tuple[ModelRecipe, ...]:
    """Return every recipe shape accepted by persisted model metadata."""
    stage_one = stage_one_recipes()
    return (*stage_one, *(recipe for parent in stage_one for recipe in stage_two_recipes(parent)))


ModelMode = Literal[
    "trained",
    "skipped_unchanged",
    "optimized_promoted",
    "optimized_rejected",
    "predicted",
]


@dataclass(frozen=True)
class ModelTrainResult:
    """Outcome of one explicit model training request."""

    mode: Literal["trained", "skipped_unchanged", "optimized_promoted", "optimized_rejected"]
    run_id: str
    model_path: Path
    metadata_path: Path
    validation_path: Path
    training_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]
    validation: Mapping[str, object] | None = None
    recipe_id: str = "baseline"
    current_run_id: str | None = None
    optimization_report_path: Path | None = None
    optimization: Mapping[str, object] | None = None


@dataclass(frozen=True)
class ModelPredictionResult:
    """Outcome of one explicit close-time prediction request."""

    mode: Literal["predicted"]
    run_id: str
    signal_date: date
    output_path: Path
    candidates: int


def feature_contract_fingerprint() -> str:
    """Return the fingerprint of the ordered 63-feature contract."""
    return _fingerprint({"revision": MODEL_CONTRACT_REVISION, "features": FEATURE_COLUMNS})


def label_contract_fingerprint() -> str:
    """Return the fingerprint of the fixed ranking-label gain contract."""
    return _fingerprint({"label": "target_relevance", "gain": LABEL_GAIN})


def parameter_fingerprint(recipe: ModelRecipe = BASELINE_RECIPE) -> str:
    """Return the fingerprint of one complete LightGBM recipe."""
    return _fingerprint(
        {
            "parameters": dict(recipe.parameters),
            "num_boost_round": recipe.num_boost_round,
            "early_stopping_rounds": recipe.early_stopping_rounds,
            **(
                {
                    "first_metric_only": recipe.first_metric_only,
                    "training_window_dates": recipe.training_window_dates,
                    "date_weight_half_life": recipe.date_weight_half_life,
                }
                if recipe != BASELINE_RECIPE
                else {}
            ),
        }
    )


def recipe_from_metadata(metadata: Mapping[str, object]) -> ModelRecipe:
    """Load a recipe while treating pre-optimization metadata as the baseline."""
    value = metadata.get("recipe")
    if value is None:
        if metadata.get("parameters") != MODEL_PARAMETERS:
            raise ValueError("legacy model parameters are not the baseline recipe")
        if metadata.get("parameter_fingerprint") != parameter_fingerprint():
            raise ValueError("legacy model parameter fingerprint mismatch")
        return BASELINE_RECIPE
    if not isinstance(value, dict):
        raise ValueError("model recipe metadata is invalid")
    recipe_id = value.get("recipe_id")
    parameters = value.get("parameters")
    if not isinstance(recipe_id, str) or not recipe_id or not isinstance(parameters, dict):
        raise ValueError("model recipe metadata is invalid")
    recipe = ModelRecipe(
        recipe_id=recipe_id,
        parameters=cast(dict[str, object], parameters),
        num_boost_round=_positive_int(value, "num_boost_round"),
        early_stopping_rounds=_positive_int(value, "early_stopping_rounds"),
        first_metric_only=_boolean(value, "first_metric_only"),
        training_window_dates=_optional_positive_int(value, "training_window_dates"),
        date_weight_half_life=_optional_positive_int(value, "date_weight_half_life"),
    )
    if not any(recipe == allowed for allowed in registered_recipes()):
        raise ValueError("model recipe is not registered")
    if metadata.get("parameter_fingerprint") != parameter_fingerprint(recipe):
        raise ValueError("model recipe fingerprint mismatch")
    return recipe


def _positive_int(value: Mapping[str, object], name: str) -> int:
    item = value.get(name)
    if not isinstance(item, int) or isinstance(item, bool) or item <= 0:
        raise ValueError(f"model recipe field is invalid: {name}")
    return item


def _optional_positive_int(value: Mapping[str, object], name: str) -> int | None:
    item = value.get(name)
    if item is None:
        return None
    if not isinstance(item, int) or isinstance(item, bool) or item <= 0:
        raise ValueError(f"model recipe field is invalid: {name}")
    return item


def _boolean(value: Mapping[str, object], name: str) -> bool:
    item = value.get(name)
    if not isinstance(item, bool):
        raise ValueError(f"model recipe field is invalid: {name}")
    return item


def _fingerprint(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
