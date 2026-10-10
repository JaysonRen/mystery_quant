"""Root platform CLI command."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import typer

from mystery_quant.cli.presentation import (
    TqdmProgressReporter,
    echo_latest_plan,
    echo_platform_failure,
    echo_platform_result,
    echo_preflight,
    echo_progress,
)
from mystery_quant.config import Settings, get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.platform_workflow import DailyPlatformWorkflow


def register_platform_workflow_command(root_app: typer.Typer) -> None:
    """Register the one-shot daily platform entrypoint."""

    @root_app.command("run")
    def run_command(
        request_interval: float | None = typer.Option(None, "--request-interval"),
        preflight: bool = typer.Option(True, "--preflight/--no-preflight"),
    ) -> None:
        """Run the currently implemented daily platform stages once."""
        settings = _with_request_interval(get_settings(), request_interval)
        current_time = datetime.now(ZoneInfo("Asia/Shanghai"))
        run_date = current_time.date()
        reporter = TqdmProgressReporter()
        try:
            result = DailyPlatformWorkflow(
                settings,
                progress_callback=reporter,
                model_progress_callback=echo_progress,
                show_progress=True,
                now=lambda: current_time,
            ).run(
                preflight=preflight,
                preflight_callback=echo_preflight,
                plan_callback=echo_latest_plan,
            )
        except (DataError, ValueError) as exc:
            echo_platform_failure(run_date, exc)
            raise typer.Exit(code=1) from exc
        finally:
            reporter.close()
        echo_platform_result(result)
        if result.status != "succeeded":
            raise typer.Exit(code=1)


def _with_request_interval(settings: Settings, value: float | None) -> Settings:
    if value is None:
        return settings
    if value < 0:
        raise typer.BadParameter("request interval must be non-negative")
    return settings.model_copy(update={"request_interval_seconds": value})
