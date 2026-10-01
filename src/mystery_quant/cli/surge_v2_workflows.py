"""Explicit surge v2 input audit with isolated logs and progress resources."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated, TextIO
from uuid import uuid4

import typer
from loguru import logger

from mystery_quant.cli.presentation import WorkflowProgressReporter
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.surge_v2_workflow import audit_surge_v2_inputs
from mystery_quant.selection.surge_v2_contract import SurgeV2IdentityError, validate_research_id


def register_surge_v2_commands(research_app: typer.Typer) -> None:
    """Register only implemented v2 stages, without adding a daily run stage."""
    app = typer.Typer(help="Independent surge v2 research; V2-1 input audit only.")
    research_app.add_typer(app, name="surge-v2")

    @app.callback()
    def surge_v2_group() -> None:
        """Keep a group interface as later stages are implemented."""

    @app.command("audit")
    def audit_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        cutoff: Annotated[str, typer.Option("--cutoff")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        resume: bool = typer.Option(False, "--resume"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Audit fixed raw inputs; full-history scans are manual research jobs."""
        reporter = WorkflowProgressReporter() if progress else None
        stream: TextIO | None = None
        sink: int | None = None
        attempt_id = uuid4().hex
        try:
            validate_research_id(research_id)
            try:
                cutoff_date = date.fromisoformat(cutoff)
            except ValueError as exc:
                raise SurgeV2IdentityError("invalid cutoff date") from exc
            if cutoff_date != date(2026, 9, 10):
                raise SurgeV2IdentityError("cutoff differs from the frozen contract")
            root = resolve_project_path(Path(".")).resolve()
            run = root / "outputs" / "surge_peer_v2" / research_id
            logs = run / "logs"
            path = resolve_project_path(log_file).resolve()
            if (
                not run.resolve().is_relative_to(root / "outputs")
                or not logs.resolve().is_relative_to(run.resolve())
                or not path.is_relative_to(logs.resolve())
            ):
                raise SurgeV2IdentityError("log path escapes this research run")
            if (run / "audit").exists():
                raise SurgeV2IdentityError("completed audit destination already exists")
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                stream = path.open("x", encoding="utf-8")
            except FileExistsError as exc:
                raise SurgeV2IdentityError("log file already exists") from exc
            sink = logger.add(
                stream,
                format="{time:YYYY-MM-DD HH:mm:ss} | {level} | {message}",
                backtrace=False,
                diagnose=False,
            )
            settings = get_settings()
            result = audit_surge_v2_inputs(
                DuckDBRepository(DuckDBStorage.from_settings(settings)),
                research_id,
                cutoff_date,
                resume=resume,
                progress=reporter,
                project_root=root,
                attempt_id=attempt_id,
            )
        except KeyboardInterrupt:
            logger.warning(
                "surge_v2 audit_interrupted research_id={} attempt_id={}", research_id, attempt_id
            )
            raise typer.Exit(code=130) from None
        except SurgeV2IdentityError as exc:
            logger.error(
                "surge_v2 audit_failed error_code=identity_conflict error_type={}",
                type(exc).__name__,
            )
            raise typer.Exit(code=2) from None
        except (DataError, OSError, ValueError, TypeError, KeyError) as exc:
            logger.error(
                "surge_v2 audit_failed error_code=engineering_error error_type={}",
                type(exc).__name__,
            )
            raise typer.Exit(code=1) from None
        finally:
            if reporter is not None:
                reporter.close()
            if sink is not None:
                logger.remove(sink)
            if stream is not None:
                stream.close()
        typer.echo(
            f"audit execution_status={result.execution_status} "
            f"coverage_status={result.coverage_status} research_verdict=pending "
            f"output={result.output_dir}"
        )
