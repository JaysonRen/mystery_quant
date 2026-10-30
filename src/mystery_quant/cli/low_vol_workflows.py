"""Independent low-volatility monthly event research command."""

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
from mystery_quant.research.low_vol_probe import run_low_vol
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError, validate_id


def _display(result: dict[str, Any]) -> None:
    typer.echo(
        f"low-vol execution_status={result['execution_status']} "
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
) -> None:
    reporter = WorkflowProgressReporter() if progress else None
    sink = stream = None
    try:
        validate_id(research_id)
        root = resolve_project_path(Path("."))
        logs = root / "outputs/low_vol_v1" / research_id / "logs"
        path = resolve_project_path(log_file) if log_file else logs / (uuid4().hex + ".log")
        if not path.resolve().is_relative_to(logs.resolve()):
            raise AdaptiveIdentityError("log path must be inside this V1 research logs directory")
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("x", encoding="utf-8")
        sink = logger.add(stream, backtrace=False, diagnose=False)
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        result = run_low_vol(
            repository,
            research_id,
            project_root=root,
            preflight_only=preflight_only,
            resume=resume,
            progress=reporter,
            resources=settings.low_vol,
        )
    except AdaptiveIdentityError:
        typer.echo(
            "low-vol error=identity_conflict; inspect saved inputs or use a fresh id",
            err=True,
        )
        raise typer.Exit(2) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    except (DataError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        logger.error("low-vol error=engineering_failure type={}", type(exc).__name__)
        raise typer.Exit(1) from None
    finally:
        if reporter:
            reporter.close()
        if sink is not None:
            logger.remove(sink)
        if stream:
            stream.close()
    _display(result)


def register_low_vol_commands(research_app: typer.Typer) -> None:
    """Register V1 proxy research without announcement collection or settlement."""
    app = typer.Typer(help="Low-volatility V1 monthly adjusted-price proxy research.")
    research_app.add_typer(app, name="low-vol")

    @app.command("probe")
    def probe(
        research_id: Annotated[str, typer.Option("--research-id")],
        preflight_only: bool = typer.Option(False, "--preflight-only"),
        resume: bool = typer.Option(False, "--resume"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Evaluate the frozen T+21 opening exits; long historical runs remain manual."""
        _run(research_id, preflight_only, resume, log_file, progress)
