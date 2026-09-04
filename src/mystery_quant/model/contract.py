"""Fixed model recipe, fingerprints, and result values."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final, Literal

from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, LABEL_GAIN

MODEL_CONTRACT_REVISION: Final[int] = 1
VALIDATION_DAYS: Final[int] = 60
RANDOM_BASELINE_SEED: Final[int] = 20260904
NUM_BOOST_ROUND: Final[int] = 1500
EARLY_STOPPING_ROUNDS: Final[int] = 100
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

ModelMode = Literal["trained", "skipped_unchanged", "predicted"]


@dataclass(frozen=True)
class ModelTrainResult:
    """Outcome of one explicit model training request."""

    mode: Literal["trained", "skipped_unchanged"]
    run_id: str
    model_path: Path
    metadata_path: Path
    validation_path: Path
    training_dates: tuple[date, ...]
    validation_dates: tuple[date, ...]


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


def parameter_fingerprint() -> str:
    """Return the fingerprint of the fixed LightGBM recipe."""
    return _fingerprint(
        {
            "parameters": MODEL_PARAMETERS,
            "num_boost_round": NUM_BOOST_ROUND,
            "early_stopping_rounds": EARLY_STOPPING_ROUNDS,
        }
    )


def _fingerprint(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
