"""Independent model training and prediction CLI commands."""

from __future__ import annotations

import typer

from mystery_quant.cli.presentation import (
    echo_model_failure,
    echo_model_prediction_result,
    echo_model_train_result,
)
from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.model.workflow import LimitUpModelPredictor, LimitUpModelTrainer


def register_model_workflow_commands(model_app: typer.Typer) -> None:
    """Register explicit model commands without changing root ``run``."""

    @model_app.command("train")
    def train_model_command() -> None:
        """Train or reuse the fixed platform ranking model."""
        try:
            result = LimitUpModelTrainer(get_settings()).train()
        except (DataError, OSError, ValueError) as exc:
            echo_model_failure("train", exc)
            raise typer.Exit(code=1) from exc
        echo_model_train_result(result)

    @model_app.command("predict")
    def predict_model_command() -> None:
        """Generate the close-time Top50 from the latest daily dataset."""
        try:
            result = LimitUpModelPredictor(get_settings()).predict()
        except (DataError, OSError, ValueError) as exc:
            echo_model_failure("predict", exc)
            raise typer.Exit(code=1) from exc
        echo_model_prediction_result(result)
