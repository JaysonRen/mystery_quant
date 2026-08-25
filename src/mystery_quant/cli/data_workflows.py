"""Raw-only data CLI commands."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import typer

from mystery_quant.config import Settings, get_local_settings, get_settings, resolve_project_path
from mystery_quant.data.backup import DuckDBBackupService
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.raw_sync import (
    RawHistoryResult,
    RawHistorySynchronizer,
    SyncProgress,
)
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.rebuild import RawDatabaseRebuilder, RawRebuildError
from mystery_quant.data.storage import DuckDBStorage


def register_data_workflow_commands(data_app: typer.Typer) -> None:
    """Register the supported raw-only data commands."""

    @data_app.command("sync-daily-all")
    def sync_daily_all_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        request_interval: float | None = typer.Option(None, "--request-interval"),
        resume: bool = typer.Option(True, "--resume/--no-resume"),
    ) -> None:
        """Synchronize all stock raw interfaces by natural day."""
        settings = _with_request_interval(get_settings(), request_interval)
        resolved_start, resolved_end = _resolve_range(
            settings.initial_backfill_date, settings.final_backfill_date, start_date, end_date
        )
        try:
            result = RawHistorySynchronizer.from_settings(
                settings, progress_callback=_echo_progress
            ).sync_all(resolved_start, resolved_end, resume=resume)
        except (DataError, ValueError) as exc:
            _fail("sync-daily-all", exc)
            raise typer.Exit(code=1) from exc
        _echo_history_result(result)
        if result.status != "succeeded":
            raise typer.Exit(code=1)

    @data_app.command("rebuild-raw")
    def rebuild_raw_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        request_interval: float | None = typer.Option(None, "--request-interval"),
        resume_path: str | None = typer.Option(None, "--resume-path"),
        validate_only: bool = typer.Option(False, "--validate-only"),
    ) -> None:
        """Build a raw-only database and atomically install it after validation."""
        settings = _with_request_interval(get_settings(), request_interval)
        resolved_start, resolved_end = _resolve_range(
            settings.initial_backfill_date, settings.final_backfill_date, start_date, end_date
        )
        try:
            result = RawDatabaseRebuilder(settings).rebuild(
                resolved_start,
                resolved_end,
                resume_path=resolve_project_path(Path(resume_path)) if resume_path else None,
                progress_callback=_echo_progress,
                install=not validate_only,
            )
        except (DataError, ValueError, RawRebuildError) as exc:
            _fail("rebuild-raw", exc)
            raise typer.Exit(code=1) from exc
        backup = f" backup={result.backup.path}" if result.backup is not None else ""
        action = "installed" if result.installed else "validated"
        typer.echo(
            f"rebuild-raw status=succeeded action={action} database={result.database_path}{backup} "
            f"datasets={len(result.history.results)}"
        )

    @data_app.command("check-readiness")
    def check_readiness_command() -> None:
        """Check only explicit failures in the latest interface runs."""
        settings = get_local_settings()
        try:
            report = ReadinessChecker(DuckDBStorage.from_settings(settings)).check()
        except DataError as exc:
            _fail("check-readiness", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"check-readiness status={report.status} ready={str(report.ready).lower()} "
            f"failed_runs={report.failed_runs}"
        )
        for check in report.checks:
            typer.echo(f"readiness_check name={check.name} status={check.status}")
        if report.status != "succeeded":
            raise typer.Exit(code=1)

    @data_app.command("backup")
    def backup_command(kind: str = typer.Option("daily", "--kind")) -> None:
        """Create a consistent DuckDB backup."""
        settings = get_local_settings()
        try:
            service = DuckDBBackupService(
                DuckDBStorage.from_settings(settings).db_path,
                resolve_project_path(settings.backup_dir),
                timezone=settings.timezone,
            )
            result = service.create_backup(kind=kind)
        except (DataError, ValueError) as exc:
            _fail("backup", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(f"backup status=succeeded path={result.path} sha256={result.sha256}")

    @data_app.command("restore")
    def restore_command(backup_path: str = typer.Option(..., "--backup-path")) -> None:
        """Validate and atomically restore an explicitly selected backup."""
        settings = get_local_settings()
        try:
            service = DuckDBBackupService(
                DuckDBStorage.from_settings(settings).db_path,
                resolve_project_path(settings.backup_dir),
                timezone=settings.timezone,
            )
            result = service.restore(resolve_project_path(Path(backup_path)))
        except (DataError, ValueError) as exc:
            _fail("restore", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(f"restore status=succeeded sha256={result.sha256}")


def _with_request_interval(settings: Settings, value: float | None) -> Settings:
    if value is None:
        return settings
    if value < 0:
        raise typer.BadParameter("request interval must be non-negative")
    return settings.model_copy(update={"request_interval_seconds": value})


def _resolve_range(
    default_start: date,
    default_end: date,
    start_value: str | None,
    end_value: str | None,
) -> tuple[date, date]:
    start = _parse_date(start_value) if start_value else default_start
    end = _parse_date(end_value) if end_value else default_end
    if start > end:
        raise typer.BadParameter("start date must not exceed end date")
    return start, end


def _parse_date(value: str) -> date:
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise typer.BadParameter("date must use YYYYMMDD or YYYY-MM-DD")


def _echo_progress(progress: SyncProgress) -> None:
    typer.echo(
        f"raw_progress dataset={progress.dataset} date={progress.partition_date} "
        f"status={progress.observation_status} "
        f"partitions={progress.partitions_completed}/{progress.partitions_total} "
        f"rows={progress.rows_written} checkpoint={progress.checkpoint_date}:"
        f"{progress.checkpoint_cursor or '-'}"
    )


def _echo_history_result(result: RawHistoryResult) -> None:
    for item in result.results:
        message = (
            f"raw_sync dataset={item.dataset} status={item.status} run_id={item.run_id} "
            f"range={item.requested_start}:{item.requested_end} rows={item.rows_written} "
            f"observed={item.observed_start}:{item.observed_end}"
        )
        if item.error_type:
            message += f" error_type={item.error_type}"
        typer.echo(message, err=item.status != "succeeded")


def _fail(action: str, error: Exception) -> None:
    """Print a stable error type without supplier text or credentials."""
    message = f"{action} status=failed error_type={type(error).__name__}"
    if isinstance(error, RawRebuildError):
        message += f" detail={error}"
    typer.echo(message, err=True)
