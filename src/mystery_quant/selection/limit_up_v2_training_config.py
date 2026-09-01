"""Frozen configuration and recipe registry for limit_up_v2 training."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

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
