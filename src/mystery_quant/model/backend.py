"""LightGBM boundary for fixed ranking training and prediction."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, cast

import lightgbm
import numpy as np
import numpy.typing as npt
import pandas as pd

from mystery_quant.model.contract import (
    EARLY_STOPPING_ROUNDS,
    MODEL_PARAMETERS,
    NUM_BOOST_ROUND,
)
from mystery_quant.model.data import PreparedModelData
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS


class RankingModel(Protocol):
    """Minimal trained-model interface used by artifact and prediction workflows."""

    def predict(self, frame: pd.DataFrame) -> npt.NDArray[np.float64]:
        """Return one score per input row."""

    def save_model(self, path: str) -> None:
        """Persist the model at ``path``."""


class RankingBackend(Protocol):
    """Injectable model backend used by offline tests and production LightGBM."""

    @property
    def version(self) -> str:
        """Return the backend version recorded in model metadata."""

    def train(self, prepared: PreparedModelData) -> tuple[RankingModel, int]:
        """Train the fixed grouped ranking recipe."""

    def load(self, path: Path) -> RankingModel:
        """Load a persisted model."""


class LightGBMBackend:
    """Production backend that reads bounded file-backed model inputs."""

    @property
    def version(self) -> str:
        """Return the installed LightGBM version."""
        return str(lightgbm.__version__)

    def train(self, prepared: PreparedModelData) -> tuple[RankingModel, int]:
        """Train the fixed LambdaRank model from prepared CSV files."""
        dataset_parameters = {"header": False, "label_column": 0}
        training = lightgbm.Dataset(
            str(prepared.train_path),
            params=dataset_parameters,
            feature_name=list(FEATURE_COLUMNS),
            free_raw_data=False,
        )
        validation = lightgbm.Dataset(
            str(prepared.validation_path),
            params=dataset_parameters,
            feature_name=list(FEATURE_COLUMNS),
            reference=training,
            free_raw_data=False,
        )
        training.set_group(list(prepared.train_groups))
        validation.set_group(list(prepared.validation_groups))
        model = lightgbm.train(
            dict(MODEL_PARAMETERS),
            training,
            num_boost_round=NUM_BOOST_ROUND,
            valid_sets=[validation],
            valid_names=["validation"],
            callbacks=[
                lightgbm.early_stopping(EARLY_STOPPING_ROUNDS, verbose=False),
                lightgbm.log_evaluation(period=0),
            ],
        )
        return cast(RankingModel, model), int(model.best_iteration)

    def load(self, path: Path) -> RankingModel:
        """Load a LightGBM text model."""
        return cast(RankingModel, lightgbm.Booster(model_file=str(path)))
