"""CLI assembly for frozen forward model observations."""

from __future__ import annotations

import typer

from mystery_quant.cli.presentation import echo_model_failure, echo_observation_result
from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.model.observation import ModelObservationWorkflow


def register_observation_commands(model_app: typer.Typer) -> None:
    """Register explicit research operations without changing daily platform routing."""
    observe = typer.Typer(help="Frozen forward ranking observations.")
    model_app.add_typer(observe, name="observe")

    @observe.command("freeze")
    def freeze_command() -> None:
        """Freeze a compatible current model and two fixed rule baselines."""
        _run("freeze", None)

    @observe.command("capture")
    def capture_command(observation_id: str = typer.Option(..., "--observation-id")) -> None:
        """Capture today's post-close rankings without backfilling past dates."""
        _run("capture", observation_id)

    @observe.command("evaluate")
    def evaluate_command(observation_id: str = typer.Option(..., "--observation-id")) -> None:
        """Evaluate saved rankings against subsequently available labels."""
        _run("evaluate", observation_id)


def _run(operation: str, observation_id: str | None) -> None:
    try:
        workflow = ModelObservationWorkflow(get_settings())
        if operation == "freeze":
            result = workflow.freeze()
        elif observation_id is not None and operation == "capture":
            result = workflow.capture(observation_id)
        elif observation_id is not None and operation == "evaluate":
            result = workflow.evaluate(observation_id)
        else:
            raise ValueError("observation operation is invalid")
    except (DataError, OSError, ValueError, KeyError, TypeError) as exc:
        echo_model_failure(f"observe-{operation}", exc)
        raise typer.Exit(code=1) from exc
    echo_observation_result(operation, result)
