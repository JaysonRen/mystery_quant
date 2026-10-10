"""Raw-only data CLI commands."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import typer

from mystery_quant.cli.presentation import (
    TqdmProgressReporter,
    echo_backup_result,
    echo_data_failure,
    echo_governance_result,
    echo_latest_plan,
    echo_latest_result,
    echo_preflight,
    echo_readiness_result,
    echo_rebuild_result,
    echo_restore_result,
)
from mystery_quant.config import Settings, get_settings, resolve_project_path
from mystery_quant.data.backup import DuckDBBackupService
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.governance import StockUniverseGovernor
from mystery_quant.data.raw_sync import (
    RawHistorySynchronizer,
)
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.rebuild import RawDatabaseRebuilder, RawRebuildError
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.utils.trading_calendar import latest_available_trading_date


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
        reporter = TqdmProgressReporter()
        try:
            synchronizer = RawHistorySynchronizer.from_settings(
                settings, progress_callback=reporter
            )
            result = synchronizer.sync_latest(
                resume=resume,
                preflight=preflight,
                preflight_callback=echo_preflight,
                plan_callback=echo_latest_plan,
            )
        except (DataError, ValueError) as exc:
            echo_data_failure("sync-daily-all", exc)
            raise typer.Exit(code=1) from exc
        finally:
            reporter.close()
        echo_latest_result(result)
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
        reporter = TqdmProgressReporter()
        try:
            resolved_start, resolved_end, resolved_settings, fetcher = _resolve_rebuild_inputs(
                settings, start_date, end_date
            )
            result = RawDatabaseRebuilder(resolved_settings).rebuild(
                resolved_start,
                resolved_end,
                fetcher=fetcher,
                resume_path=resolve_project_path(Path(resume_path)) if resume_path else None,
                progress_callback=reporter,
                install=not validate_only,
                preflight=preflight,
                reuse_existing=reuse_existing,
                refresh_stock_basic=refresh_stock_basic,
                preflight_callback=echo_preflight,
            )
        except (DataError, ValueError, RawRebuildError) as exc:
            echo_data_failure("rebuild-raw", exc)
            raise typer.Exit(code=1) from exc
        except KeyboardInterrupt as exc:
            echo_data_failure("rebuild-raw", exc)
            raise typer.Exit(code=130) from exc
        finally:
            reporter.close()
        echo_rebuild_result(result)

    @data_app.command("govern-stock-universe")
    def govern_stock_universe_command(
        validate_only: bool = typer.Option(False, "--validate-only"),
    ) -> None:
        """Remove out-of-universe raw rows through a validated database copy."""
        try:
            result = StockUniverseGovernor(get_settings()).govern(install=not validate_only)
        except DataError as exc:
            echo_data_failure("govern-stock-universe", exc)
            raise typer.Exit(code=1) from exc
        echo_governance_result(result)

    @data_app.command("check-readiness")
    def check_readiness_command() -> None:
        """Check only explicit failures in the latest interface runs."""
        settings = get_settings()
        try:
            report = ReadinessChecker(DuckDBStorage.from_settings(settings)).check()
        except DataError as exc:
            echo_data_failure("check-readiness", exc)
            raise typer.Exit(code=1) from exc
        echo_readiness_result(report)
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
            echo_data_failure("backup", exc)
            raise typer.Exit(code=1) from exc
        echo_backup_result(result)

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
            echo_data_failure("restore", exc)
            raise typer.Exit(code=1) from exc
        echo_restore_result(result)


def _with_request_interval(settings: Settings, value: float | None) -> Settings:
    if value is None:
        return settings
    if value < 0:
        raise typer.BadParameter("request interval must be non-negative")
    return settings.model_copy(update={"request_interval_seconds": value})


def _resolve_rebuild_inputs(
    settings: Settings,
    start_value: str | None,
    end_value: str | None,
    *,
    current_time: datetime | None = None,
) -> tuple[date, date, Settings, TushareFetcher | None]:
    start = _parse_date(start_value) if start_value else settings.initial_backfill_date
    fetcher: TushareFetcher | None = None
    if end_value:
        end = _parse_date(end_value)
    elif settings.final_backfill_date is not None:
        end = settings.final_backfill_date
    else:
        fetcher = TushareFetcher.from_settings(settings)
        resolved_time = current_time or datetime.now(ZoneInfo("Asia/Shanghai"))
        as_of_date = resolved_time.astimezone(ZoneInfo("Asia/Shanghai")).date()
        trading_dates = fetcher.fetch_open_trade_dates(settings.initial_backfill_date, as_of_date)
        end = latest_available_trading_date(trading_dates, resolved_time)
    if start > end:
        raise typer.BadParameter("start date must not exceed end date")
    resolved_settings = settings.model_copy(update={"final_backfill_date": end})
    return start, end, resolved_settings, fetcher


def _parse_date(value: str) -> date:
    for pattern in ("%Y%m%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, pattern).date()
        except ValueError:
            continue
    raise typer.BadParameter("date must use YYYYMMDD or YYYY-MM-DD")
