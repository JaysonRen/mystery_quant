"""Explicit commands for the independent V3 economic study."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from mystery_quant.cli.presentation import WorkflowProgressReporter
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.research.swing_v3_evidence import diagnose_v3_rule
from mystery_quant.selection.swing_v3_contract import create_v3_plan
from mystery_quant.selection.swing_v3_pilot import run_v3_pilot
from mystery_quant.selection.swing_v3_workflow import prepare_v3_sidecar


def register_swing_v3_commands(swing_app: typer.Typer) -> None:
    """Attach read-only planning and historical evidence attribution."""
    v3_app = typer.Typer(help="Independent V3 economic study.")
    swing_app.add_typer(v3_app, name="v3")

    @v3_app.command("plan")
    def plan_command(
        generation: Annotated[str, typer.Option("--generation")],
        cutoff: Annotated[str, typer.Option("--cutoff")],
    ) -> None:
        """Freeze a generation identity and actual market-session windows."""
        settings = get_settings()
        try:
            path = create_v3_plan(
                settings.swing_v3,
                resolve_project_path(settings.swing.output_root),
                generation,
                date.fromisoformat(cutoff),
            )
        except (OSError, KeyError, ValueError) as exc:
            typer.echo(f"v3 plan failed: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        typer.echo(str(path))

    @v3_app.command("diagnose")
    def diagnose_command(
        plan: Annotated[Path, typer.Option("--plan")],
        research_run: Annotated[Path, typer.Option("--research-run")],
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Reconcile the frozen rule fills and report missing price evidence."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = get_settings()
            root = resolve_project_path(settings.swing_v3.output_root)
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            path = diagnose_v3_rule(
                plan, research_run, root, repository, progress_callback=reporter
            )
        except (DataError, OSError, KeyError, ValueError, TypeError) as exc:
            typer.echo(f"v3 diagnose failed: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        typer.echo(str(path))

    @v3_app.command("prepare")
    def prepare_command(
        plan: Annotated[Path, typer.Option("--plan")],
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Build narrow monthly CSVs from an already completed generation."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            root = resolve_project_path(get_settings().swing_v3.output_root)
            path = prepare_v3_sidecar(plan, root, progress_callback=reporter)
        except (OSError, KeyError, ValueError) as exc:
            typer.echo(f"v3 prepare failed: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        typer.echo(str(path))

    @v3_app.command("pilot")
    def pilot_command(
        plan: Annotated[Path, typer.Option("--plan")],
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Run only the frozen first fold and stop at its economic budget."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = get_settings()
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            root = resolve_project_path(settings.swing_v3.output_root)
            path = run_v3_pilot(plan, root, repository, progress_callback=reporter)
        except (DataError, OSError, KeyError, ValueError, TypeError) as exc:
            typer.echo(f"v3 pilot failed: {exc}", err=True)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        typer.echo(str(path))
