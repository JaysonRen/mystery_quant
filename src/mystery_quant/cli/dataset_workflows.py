"""Limit-up dataset CLI commands."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import typer

from mystery_quant.config import Settings, get_settings, resolve_project_path
from mystery_quant.constants import STOCK_DAILY_DATASET, STOCK_LIMIT_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.selection.limit_up_dataset import (
    DATASET_VERSION,
    DatasetBuildResult,
    LimitUpDatasetBuilder,
)


def register_dataset_workflow_commands(dataset_app: typer.Typer) -> None:
    """Register historical and daily dataset commands."""

    @dataset_app.command("build-history")
    def build_history_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        output: str | None = typer.Option(None, "--output"),
    ) -> None:
        """Build a labeled historical limit-up CSV."""
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        try:
            observed_start, observed_end = repository.get_date_bounds(STOCK_DAILY_DATASET)
            if observed_start is None or observed_end is None:
                raise DataError("stock daily data is empty")
            resolved_start = _parse_date(start_date) if start_date else observed_start
            resolved_end = _parse_date(end_date) if end_date else observed_end
            output_path = _history_output_path(settings, resolved_start, resolved_end, output)
            result = LimitUpDatasetBuilder(
                repository, batch_size=settings.dataset_batch_size
            ).build_history(resolved_start, resolved_end, output_path)
        except (DataError, OSError, ValueError) as exc:
            _fail("build-history", exc)
            raise typer.Exit(code=1) from exc
        _echo_result("build-history", result)

    @dataset_app.command("build-daily")
    def build_daily_command(
        as_of_date: str | None = typer.Option(None, "--as-of-date"),
        output: str | None = typer.Option(None, "--output"),
    ) -> None:
        """Build an unlabeled daily limit-up CSV."""
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        try:
            resolved_date = (
                _parse_date(as_of_date) if as_of_date else _latest_common_date(repository)
            )
            output_path = _daily_output_path(settings, resolved_date, output)
            result = LimitUpDatasetBuilder(
                repository, batch_size=settings.dataset_batch_size
            ).build_daily(resolved_date, output_path)
        except (DataError, OSError, ValueError) as exc:
            _fail("build-daily", exc)
            raise typer.Exit(code=1) from exc
        _echo_result("build-daily", result)


def _latest_common_date(repository: DuckDBRepository) -> date:
    _, daily_end = repository.get_date_bounds(STOCK_DAILY_DATASET)
    _, limit_end = repository.get_date_bounds(STOCK_LIMIT_DATASET)
    if daily_end is None or limit_end is None:
        raise DataError("daily dataset inputs are empty")
    return min(daily_end, limit_end)


def _history_output_path(
    settings: Settings,
    start_date: date,
    end_date: date,
    output: str | None,
) -> Path:
    if output is not None:
        return resolve_project_path(Path(output))
    name = f"history_{start_date:%Y%m%d}_{end_date:%Y%m%d}.csv"
    return _default_output_dir(settings) / name


def _daily_output_path(settings: Settings, as_of_date: date, output: str | None) -> Path:
    if output is not None:
        return resolve_project_path(Path(output))
    return _default_output_dir(settings) / f"daily_{as_of_date:%Y%m%d}.csv"


def _default_output_dir(settings: Settings) -> Path:
    return resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION


def _parse_date(value: str) -> date:
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise ValueError("date must use YYYYMMDD or YYYY-MM-DD")


def _echo_result(action: str, result: DatasetBuildResult) -> None:
    typer.echo(
        f"{action} status=succeeded version={result.version} "
        f"range={result.start_date}:{result.end_date} candidates={result.candidates} "
        f"rows={result.rows} positives={result.positives} columns={result.columns} "
        f"path={result.output_path} sha256={result.sha256}"
    )


def _fail(action: str, error: Exception) -> None:
    typer.echo(
        f"{action} status=failed error_type={type(error).__name__}",
        err=True,
    )
