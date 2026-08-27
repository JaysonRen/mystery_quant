"""Raw-only data CLI commands."""

from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path
from typing import TextIO

import typer
from tqdm import tqdm  # type: ignore[import-untyped]  # tqdm 当前未提供内置类型存根。

from mystery_quant.config import Settings, get_settings, resolve_project_path
from mystery_quant.data.backup import DuckDBBackupService
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.governance import StockUniverseGovernor
from mystery_quant.data.raw_sync import (
    RawHistoryResult,
    RawHistorySynchronizer,
    RawLatestPlan,
    RawLatestResult,
    RawPreflightResult,
    SyncProgress,
)
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.rebuild import RawDatabaseRebuilder, RawRebuildError
from mystery_quant.data.storage import DuckDBStorage


def register_data_workflow_commands(data_app: typer.Typer) -> None:
    """Register the supported raw-only data commands."""

    @data_app.command("sync-daily-all")
    def sync_daily_all_command(
        request_interval: float | None = typer.Option(None, "--request-interval"),
        resume: bool = typer.Option(True, "--resume/--no-resume"),
        preflight: bool = typer.Option(True, "--preflight/--no-preflight"),
    ) -> None:
        """Synchronize only missing raw partitions through the latest trading day."""
        settings = _with_request_interval(get_settings(), request_interval)
        reporter = _TqdmProgressReporter()
        try:
            synchronizer = RawHistorySynchronizer.from_settings(
                settings, progress_callback=reporter
            )
            result = synchronizer.sync_latest(
                resume=resume,
                preflight=preflight,
                preflight_callback=_echo_preflight,
                plan_callback=_echo_latest_plan,
            )
        except (DataError, ValueError) as exc:
            _fail("sync-daily-all", exc)
            raise typer.Exit(code=1) from exc
        finally:
            reporter.close()
        _echo_latest_result(result)
        if result.status != "succeeded":
            raise typer.Exit(code=1)

    @data_app.command("rebuild-raw")
    def rebuild_raw_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        request_interval: float | None = typer.Option(None, "--request-interval"),
        resume_path: str | None = typer.Option(None, "--resume-path"),
        validate_only: bool = typer.Option(False, "--validate-only"),
        preflight: bool = typer.Option(True, "--preflight/--no-preflight"),
        reuse_existing: bool = typer.Option(True, "--reuse-existing/--fresh"),
        refresh_stock_basic: bool = typer.Option(False, "--refresh-stock-basic"),
    ) -> None:
        """Build a raw-only database and atomically install it after validation."""
        settings = _with_request_interval(get_settings(), request_interval)
        resolved_start, resolved_end = _resolve_range(
            settings.initial_backfill_date, settings.final_backfill_date, start_date, end_date
        )
        reporter = _TqdmProgressReporter()
        try:
            result = RawDatabaseRebuilder(settings).rebuild(
                resolved_start,
                resolved_end,
                resume_path=resolve_project_path(Path(resume_path)) if resume_path else None,
                progress_callback=reporter,
                install=not validate_only,
                preflight=preflight,
                reuse_existing=reuse_existing,
                refresh_stock_basic=refresh_stock_basic,
                preflight_callback=_echo_preflight,
            )
        except (DataError, ValueError, RawRebuildError) as exc:
            _fail("rebuild-raw", exc)
            raise typer.Exit(code=1) from exc
        finally:
            reporter.close()
        backup = f" backup={result.backup.path}" if result.backup is not None else ""
        action = "installed" if result.installed else "validated"
        typer.echo(
            f"rebuild-raw status=succeeded action={action} database={result.database_path}{backup} "
            f"datasets={len(result.history.results)}"
        )

    @data_app.command("govern-stock-universe")
    def govern_stock_universe_command(
        validate_only: bool = typer.Option(False, "--validate-only"),
    ) -> None:
        """Remove out-of-universe raw rows through a validated database copy."""
        try:
            result = StockUniverseGovernor(get_settings()).govern(install=not validate_only)
        except DataError as exc:
            _fail("govern-stock-universe", exc)
            raise typer.Exit(code=1) from exc
        for table in result.tables:
            typer.echo(
                f"stock_universe_govern dataset={table.dataset} before={table.before} "
                f"removed={table.removed} after={table.after}"
            )
        action = "installed" if result.installed else "validated"
        typer.echo(
            f"govern-stock-universe status=succeeded action={action} "
            f"database={result.database_path} backup={result.backup.path}"
        )

    @data_app.command("check-readiness")
    def check_readiness_command() -> None:
        """Check only explicit failures in the latest interface runs."""
        settings = get_settings()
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
        settings = get_settings()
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
        settings = get_settings()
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


class _TqdmProgressReporter:
    """Render supplier-redacted synchronization progress in the terminal."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._bars: dict[str, tqdm] = {}
        self._completed: dict[str, int] = {}

    def __call__(self, progress: SyncProgress) -> None:
        bar = self._bars.get(progress.dataset)
        if bar is None:
            bar = tqdm(
                total=progress.partitions_total,
                desc=progress.dataset,
                unit="partition",
                ascii=True,
                dynamic_ncols=True,
                file=self._stream,
                leave=True,
            )
            self._bars[progress.dataset] = bar
            self._completed[progress.dataset] = 0

        previous = self._completed[progress.dataset]
        delta = progress.partitions_completed - previous
        if delta > 0:
            bar.update(delta)
        self._completed[progress.dataset] = progress.partitions_completed
        bar.set_postfix(
            rows=progress.rows_written,
            filtered=progress.rows_filtered,
            date=progress.partition_date.isoformat(),
            checkpoint=_format_checkpoint(progress),
        )
        if progress.partitions_completed >= progress.partitions_total:
            bar.close()
            self._bars.pop(progress.dataset, None)
            self._completed.pop(progress.dataset, None)

    def close(self) -> None:
        """Close any bars left open by a failed or interrupted synchronization."""
        for bar in self._bars.values():
            bar.close()
        self._bars.clear()
        self._completed.clear()


def _format_checkpoint(progress: SyncProgress) -> str:
    if progress.checkpoint_date is None:
        return "-"
    return f"{progress.checkpoint_date.isoformat()}:{progress.checkpoint_cursor or '-'}"


def _echo_preflight(result: RawPreflightResult) -> None:
    """Print one supplier-redacted interface preflight result."""
    message = f"raw_preflight dataset={result.dataset} status={result.status} rows={result.rows}"
    if result.error_type:
        message += f" error_type={result.error_type}"
    typer.echo(message, err=result.status == "failed")


def _echo_history_result(result: RawHistoryResult) -> None:
    for item in result.results:
        message = (
            f"raw_sync dataset={item.dataset} status={item.status} run_id={item.run_id} "
            f"range={item.requested_start}:{item.requested_end} "
            f"rows_received={item.rows_received} rows_filtered={item.rows_filtered} "
            f"rows_written={item.rows_written} "
            f"observed={item.observed_start}:{item.observed_end}"
        )
        if item.error_type:
            message += f" error_type={item.error_type}"
        typer.echo(message, err=item.status != "succeeded")


def _echo_latest_plan(plan: RawLatestPlan) -> None:
    """Print the concise daily synchronization plan before raw requests begin."""
    typer.echo(
        f"raw_sync status=started target_date={plan.target_date} "
        f"missing_partitions={plan.missing_count}"
    )


def _echo_latest_result(result: RawLatestResult) -> None:
    """Print one summary per dataset and the aggregate daily outcome."""
    for item in result.results:
        typer.echo(
            f"raw_sync dataset={item.dataset} status={item.status} run_id={item.run_id} "
            f"rows_received={item.rows_received} rows_filtered={item.rows_filtered} "
            f"rows_written={item.rows_written}",
            err=item.status != "succeeded",
        )
    typer.echo(
        f"raw_sync status={result.status} target_date={result.plan.target_date} "
        f"missing_partitions={result.plan.missing_count} "
        f"failed_datasets={len(result.failed_datasets)}",
        err=result.status != "succeeded",
    )


def _fail(action: str, error: Exception) -> None:
    """Print a stable error type without supplier text or credentials."""
    message = f"{action} status=failed error_type={type(error).__name__}"
    if isinstance(error, RawRebuildError):
        message += f" detail={error}"
        if error.resume_path is not None:
            message += f" resume_path={error.resume_path}"
    typer.echo(message, err=True)
