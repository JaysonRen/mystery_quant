"""Independent CSV dataset CLI commands."""

from __future__ import annotations

import typer

from mystery_quant.cli.presentation import echo_dataset_failure, echo_dataset_result
from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.workflow import LimitUpDatasetWorkflow


def register_dataset_workflow_commands(dataset_app: typer.Typer) -> None:
    """Register the platform dataset commands without changing root ``run``."""

    @dataset_app.command("build")
    def build_dataset_command(
        fresh: bool = typer.Option(False, "--fresh"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Build or incrementally update the platform CSV dataset."""
        settings = get_settings()
        try:
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            result = LimitUpDatasetWorkflow(
                repository,
                settings,
                show_progress=progress,
            ).build(fresh=fresh)
        except (DataError, OSError, ValueError) as exc:
            echo_dataset_failure(exc)
            raise typer.Exit(code=1) from exc
        echo_dataset_result(result)
