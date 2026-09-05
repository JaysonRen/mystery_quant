"""Independent model training and prediction CLI commands."""

from __future__ import annotations

import typer

from mystery_quant.cli.presentation import (
    echo_model_failure,
    echo_model_prediction_result,
    echo_model_train_result,
    echo_progress,
)
from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.model.workflow import LimitUpModelPredictor, LimitUpModelTrainer


def register_model_workflow_commands(model_app: typer.Typer) -> None:
    """Register explicit model commands without changing root ``run``."""

    @model_app.command("train")
    def train_model_command(
        optimize: bool = typer.Option(False, "--optimize"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Train, reuse, or optimize the platform ranking model."""
        try:
            trainer = LimitUpModelTrainer(
                get_settings(),
                progress_callback=echo_progress if progress else None,
            )
            result = trainer.train(optimize=optimize, show_progress=progress)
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
