"""Explicit V2 event research and saved-artifact review commands."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import typer
from loguru import logger

from mystery_quant.cli.presentation import WorkflowProgressReporter
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.research.adaptive_short_probe import run_adaptive_short
from mystery_quant.research.adaptive_short_saved_review import run_saved_review
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError, validate_id


def _display(result: dict[str, Any]) -> None:
    typer.echo(
        f"adaptive-short execution_status={result['execution_status']} "
        f"research_conclusion={result['research_conclusion']} output={result['output_dir']}"
    )
    if result["execution_status"] == "interrupted":
        raise typer.Exit(130)
    if result["execution_status"] == "paused":
        raise typer.Exit(75)


def _run(
    research_id: str,
    preflight_only: bool,
    resume: bool,
    log_file: Path | None,
    progress: bool,
    mode: str,
) -> None:
    reporter = WorkflowProgressReporter() if progress else None
    sink = stream = None
    try:
        validate_id(research_id)
        root = resolve_project_path(Path("."))
        logs = root / "outputs/adaptive_short_v2" / research_id / "logs"
        path = resolve_project_path(log_file) if log_file else logs / (uuid4().hex + ".log")
        if not path.resolve().is_relative_to(logs.resolve()):
            raise AdaptiveIdentityError("log path must be inside this V2 research logs directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("x", encoding="utf-8")
        sink = logger.add(stream, backtrace=False, diagnose=False)
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        result = run_adaptive_short(
            repository,
            research_id,
            project_root=root,
            preflight_only=preflight_only,
            resume=resume,
            progress=reporter,
            resources=settings.adaptive_short,
            research_mode=mode,
        )
    except AdaptiveIdentityError:
        typer.echo(
            "adaptive-short error=identity_conflict; inspect saved inputs or use a fresh id",
            err=True,
        )
        raise typer.Exit(2) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except (DataError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        logger.error("adaptive-short error=engineering_failure type={}", type(exc).__name__)
        raise typer.Exit(1) from None
    finally:
        if reporter:
            reporter.close()
        if sink is not None:
            logger.remove(sink)
        if stream:
            stream.close()
    _display(result)


def register_adaptive_short_commands(research_app: typer.Typer) -> None:
    """Register V2 proxy research without announcement collection or settlement."""
    app = typer.Typer(help="Adaptive-short V2 adjusted-price proxy research.")
    research_app.add_typer(app, name="adaptive-short")

    @app.command("probe")
    def probe(
        research_id: Annotated[str, typer.Option("--research-id")],
        preflight_only: bool = typer.Option(False, "--preflight-only"),
        resume: bool = typer.Option(False, "--resume"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Evaluate the frozen dynamic exits; long historical runs remain manual."""
        _run(research_id, preflight_only, resume, log_file, progress, "dynamic_exit")

    @app.command("mechanism-diagnostic")
    def mechanism_diagnostic(
        research_id: Annotated[str, typer.Option("--research-id")],
        preflight_only: bool = typer.Option(False, "--preflight-only"),
        resume: bool = typer.Option(False, "--resume"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Evaluate fixed D1/D5 endpoints, separately from dynamic results."""
        _run(research_id, preflight_only, resume, log_file, progress, "fixed_d1_d5")

    @app.command("review-saved")
    def review_saved(
        source_run: Annotated[Path, typer.Option("--source-run")],
        research_id: Annotated[str, typer.Option("--research-id")],
    ) -> None:
        """Recalculate saved fixed-event economics without a database or supplier."""
        try:
            result = run_saved_review(
                resolve_project_path(source_run),
                research_id,
                project_root=resolve_project_path(Path(".")),
            )
        except AdaptiveIdentityError:
            typer.echo("adaptive-short review error=artifact_conflict", err=True)
            raise typer.Exit(2) from None
        except (DataError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            logger.error(
                "adaptive-short review error=engineering_failure type={}", type(exc).__name__
            )
            raise typer.Exit(1) from None
        _display(result)
