"""Independent model training and prediction CLI commands."""

from __future__ import annotations

import typer

from mystery_quant.cli.model_observation import register_observation_commands
from mystery_quant.cli.presentation import (
    echo_model_cache_result,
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
    register_observation_commands(model_app)

    @model_app.command("prepare-cache")
    def prepare_model_cache_command(
        progress: bool = typer.Option(True, "--progress/--no-progress"),
        include_folds: bool = typer.Option(False, "--include-folds"),
    ) -> None:
        """Prepare or upgrade the current dataset's LightGBM cache."""
        try:
            trainer = LimitUpModelTrainer(
                get_settings(),
                progress_callback=echo_progress if progress else None,
            )
            result = trainer.prepare_cache(show_progress=progress, include_folds=include_folds)
        except (DataError, OSError, ValueError) as exc:
            echo_model_failure("prepare-cache", exc)
            raise typer.Exit(code=1) from exc
        echo_model_cache_result(result)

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
