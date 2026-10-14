"""Explicit minimal adaptive-short command with isolated logs and no parameter search."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated
from uuid import uuid4

import typer
from loguru import logger

from mystery_quant.cli.presentation import WorkflowProgressReporter
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.provider_client import validate_api_url
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.research.adaptive_short_equity import run_equity_sample
from mystery_quant.research.adaptive_short_probe import run_adaptive_short
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError, validate_id


def register_adaptive_short_commands(research_app: typer.Typer) -> None:
    """Register the only implemented V1 entry; daily platform run is unaffected."""
    app = typer.Typer(help="Frozen adaptive-short V1 independent-event diagnostic.")
    research_app.add_typer(app, name="adaptive-short")

    @app.callback()
    def group() -> None:
        """Keep the explicit command group even with a single probe entry."""

    @app.command("probe")
    def probe(
        research_id: Annotated[str, typer.Option("--research-id")],
        preflight_only: bool = typer.Option(False, "--preflight-only"),
        resume: bool = typer.Option(False, "--resume"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
        equity_input: Annotated[Path | None, typer.Option("--equity-input")] = None,
    ) -> None:
        """Run preflight first; long four-year probes remain explicit manual jobs."""
        reporter = WorkflowProgressReporter() if progress else None
        sink = None
        stream = None
        try:
            validate_id(research_id)
            root = resolve_project_path(Path("."))
            logs = root / "outputs" / "adaptive_short_v1" / research_id / "logs"
            path = resolve_project_path(log_file) if log_file else logs / (uuid4().hex + ".log")
            if not path.resolve().is_relative_to(logs.resolve()):
                raise AdaptiveIdentityError(
                    "adaptive log must be inside its research logs directory"
                )
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open("x", encoding="utf-8")
            sink = logger.add(stream, backtrace=False, diagnose=False)
            repository = DuckDBRepository(DuckDBStorage.from_settings(get_settings()))
            result = run_adaptive_short(
                repository,
                research_id,
                project_root=root,
                preflight_only=preflight_only,
                resume=resume,
                progress=reporter,
                equity_input=resolve_project_path(equity_input) if equity_input else None,
            )
        except KeyboardInterrupt:
            typer.echo("adaptive-short execution_status=interrupted", err=True)
            raise typer.Exit(130) from None
        except AdaptiveIdentityError:
            typer.echo("adaptive-short error=identity_conflict", err=True)
            raise typer.Exit(2) from None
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
        typer.echo(
            f"adaptive-short execution_status={result['execution_status']} "
            f"research_conclusion={result['research_conclusion']} "
            f"output={result['output_dir']}"
        )

    @app.command("equity-sample")
    def equity_sample(
        evidence_id: Annotated[str, typer.Option("--evidence-id")],
        resume: bool = typer.Option(False, "--resume"),
        log_file: Annotated[Path | None, typer.Option("--log-file")] = None,
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Capture only four frozen dividend histories; full coverage remains unknown."""
        reporter = WorkflowProgressReporter() if progress else None
        sink = None
        stream = None
        try:
            validate_id(evidence_id)
            root = resolve_project_path(Path("."))
            logs = root / "outputs" / "adaptive_short_equity" / evidence_id / "logs"
            path = resolve_project_path(log_file) if log_file else logs / (uuid4().hex + ".log")
            if not path.resolve().is_relative_to(logs.resolve()):
                raise AdaptiveIdentityError("equity log must be inside its evidence logs directory")
            path.parent.mkdir(parents=True, exist_ok=True)
            stream = path.open("x", encoding="utf-8")
            sink = logger.add(stream, backtrace=False, diagnose=False)
            settings = get_settings().model_copy(update={"request_timeout_seconds": 30.0})
            provider = validate_api_url(settings.tushare_api_url) or "tushare_default"
            result = run_equity_sample(
                evidence_id,
                project_root=root,
                fetcher_factory=lambda: TushareFetcher.from_settings(settings),
                provider=provider,
                resume=resume,
                progress=reporter,
            )
        except KeyboardInterrupt:
            typer.echo("adaptive-short-equity execution_status=interrupted", err=True)
            raise typer.Exit(130) from None
        except AdaptiveIdentityError:
            typer.echo("adaptive-short-equity error=identity_conflict", err=True)
            raise typer.Exit(2) from None
        except (DataError, OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            logger.error(
                "adaptive-short-equity error=engineering_failure type={}", type(exc).__name__
            )
            raise typer.Exit(1) from None
        finally:
            if reporter:
                reporter.close()
            if sink is not None:
                logger.remove(sink)
            if stream:
                stream.close()
        typer.echo(
            f"adaptive-short-equity execution_status={result['execution_status']} "
            f"research_conclusion={result['research_conclusion']} output={result['output_dir']}"
        )
