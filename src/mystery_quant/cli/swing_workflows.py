"""CLI assembly for the independent short-swing P2 workflows."""

from __future__ import annotations

from datetime import date

import typer

from mystery_quant.cli.presentation import (
    echo_swing_build_result,
    echo_swing_failure,
    echo_swing_prediction_result,
    echo_swing_research_result,
)
from mystery_quant.config import get_settings
from mystery_quant.constants import STOCK_DAILY_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.swing_workflow import SwingDatasetBuildError, SwingDatasetWorkflow
from mystery_quant.selection.swing_workflow import (
    SwingWorkflowError,
    run_swing_prediction,
    run_swing_research,
)


def register_swing_workflow_commands(swing_app: typer.Typer) -> None:
    """Register independent P2 commands without changing the root run workflow."""

    @swing_app.command("build")
    def build_swing_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        fresh: bool = typer.Option(False, "--fresh"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Build or incrementally update the short-swing dataset generation."""
        del progress
        try:
            settings = get_settings()
            start = _parse_date(start_date, "start-date")
            end = _parse_date(end_date, "end-date")
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            _validate_build_range(repository, start, end)
            result = SwingDatasetWorkflow(repository, settings).build(
                fresh=fresh,
                start_date=start,
                end_date=end,
            )
        except (DataError, OSError, ValueError, SwingDatasetBuildError, SwingWorkflowError) as exc:
            echo_swing_failure("build", exc)
            raise typer.Exit(code=1) from exc
        echo_swing_build_result(result)

    @swing_app.command("research")
    def research_swing_command(
        start_date: str = typer.Option(..., "--start-date"),
        end_date: str = typer.Option(..., "--end-date"),
        suite: str = typer.Option("core", "--suite"),
    ) -> None:
        """Run the rule and fixed random-control research suite."""
        try:
            settings = get_settings()
            start = _parse_date(start_date, "start-date")
            end = _parse_date(end_date, "end-date")
            if start is None or end is None:
                raise SwingWorkflowError("research dates are required")
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            result = run_swing_research(
                repository,
                settings,
                start_date=start,
                end_date=end,
                suite=suite,
            )
        except (DataError, OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("research", exc)
            raise typer.Exit(code=1) from exc
        echo_swing_research_result(result)

    @swing_app.command("predict")
    def predict_swing_command(
        as_of: str = typer.Option(..., "--asof"),
        selector: str = typer.Option("rule", "--selector"),
        mode: str = typer.Option("research", "--mode"),
    ) -> None:
        """Generate a historical rule candidate file for manual review."""
        try:
            settings = get_settings()
            as_of_date = _parse_date(as_of, "asof")
            if as_of_date is None:
                raise SwingWorkflowError("asof date is required")
            result = run_swing_prediction(
                settings,
                as_of_date=as_of_date,
                selector=selector,
                mode=mode,
            )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("predict", exc)
            raise typer.Exit(code=1) from exc
        echo_swing_prediction_result(result)


def _parse_date(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SwingWorkflowError(f"{name} must use ISO date format") from exc


def _validate_build_range(
    repository: DuckDBRepository,
    start_date: date | None,
    end_date: date | None,
) -> None:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise SwingWorkflowError("build start date must not exceed end date")
    raw_start, raw_end = repository.get_date_bounds(STOCK_DAILY_DATASET)
    if raw_start is None or raw_end is None:
        raise SwingWorkflowError("swing source data is unavailable")
    if end_date is not None and end_date > raw_end:
        raise SwingWorkflowError("build end date exceeds the available source data")
    if start_date is not None and start_date > raw_end:
        raise SwingWorkflowError("build start date exceeds the available source data")
