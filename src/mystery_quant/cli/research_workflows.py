"""Independent commands for offline short-holding research."""

from datetime import date
from pathlib import Path

import pandas as pd
import typer

from mystery_quant.cli.presentation import echo_progress, echo_research_result
from mystery_quant.config import get_settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.research.export import export_short_holding_inputs
from mystery_quant.research.run import evaluate_export
from mystery_quant.research.workflow import run_short_holding_research


def register_research_commands(research_app: typer.Typer) -> None:
    """Register CSV research commands without changing the daily platform workflow."""

    @research_app.command("short-holding")
    def short_holding(
        feature_csv: Path,
        price_csv: Path,
        score: str = "score",
        output: Path | None = None,
        cost_rate: float = 0.003,
        rules: bool = False,
        periods_csv: Path | None = None,
    ) -> None:
        """Measure T+1 open to T+2/T+3/T+4 close price returns for fixed Top10."""
        try:
            destination = output or get_settings().research_output_dir / "short_holding"
            destination = run_short_holding_research(
                feature_csv, price_csv, destination, score, cost_rate, rules, periods_csv
            )
        except (OSError, ValueError, pd.errors.ParserError) as exc:
            echo_research_result(error=exc)
            raise typer.Exit(code=1) from exc
        echo_research_result(output=destination)

    @research_app.command("short-holding-export")
    def export_command(
        start_date: str = "2017-01-01",
        end_date: str = "2026-09-10",
        output: Path | None = None,
        progress: bool = True,
    ) -> None:
        """Export frozen research inputs through read-only repository batches."""
        try:
            settings = get_settings()
            destination = export_short_holding_inputs(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                output or settings.research_output_dir / "short_holding_inputs",
                date.fromisoformat(start_date),
                date.fromisoformat(end_date),
                settings.research_export_batch_days,
                echo_progress if progress else None,
            )
        except (DataError, OSError, ValueError) as exc:
            echo_research_result(error=exc)
            raise typer.Exit(code=1) from exc
        echo_research_result(output=destination)

    @research_app.command("short-holding-evaluate")
    def evaluate_command(input_dir: Path, output: Path | None = None) -> None:
        """Verify an export and save fixed research results in a new run directory."""
        try:
            destination = evaluate_export(
                input_dir, output or get_settings().research_output_dir / "short_holding_runs"
            )
        except (OSError, ValueError) as exc:
            echo_research_result(error=exc)
            raise typer.Exit(code=1) from exc
        echo_research_result(output=destination)
