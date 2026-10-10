"""Explicit surge v2 input audit with isolated logs and progress resources."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Annotated, TextIO
from uuid import uuid4

import typer
from lightgbm.basic import LightGBMError
from loguru import logger

from mystery_quant.cli.presentation import WorkflowProgressReporter
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.surge_v2_build import SurgeV2BuildResult, build_surge_v2_dataset
from mystery_quant.dataset.surge_v2_workflow import SurgeV2AuditResult, audit_surge_v2_inputs
from mystery_quant.research.surge_v2_final import SurgeV2FinalResult, run_surge_v2_final
from mystery_quant.research.surge_v2_final_review import review_surge_v2_final
from mystery_quant.research.surge_v2_freeze import SurgeV2FreezeResult, freeze_surge_v2_recipe
from mystery_quant.research.surge_v2_review import SurgeV2ReviewResult, review_surge_v2_study
from mystery_quant.research.surge_v2_study import SurgeV2StudyResult, run_surge_v2_study
from mystery_quant.selection.surge_v2_contract import (
    SurgeV2Contract,
    SurgeV2IdentityError,
    validate_research_id,
)


def register_surge_v2_commands(research_app: typer.Typer) -> None:
    """Register only implemented v2 stages, without adding a daily run stage."""
    app = typer.Typer(
        help="Independent surge v2 research: audit, build, study, review, freeze and final."
    )
    research_app.add_typer(app, name="surge-v2")

    @app.callback()
    def surge_v2_group() -> None:
        """Keep a group interface as later stages are implemented."""

    @app.command("audit")
    def audit_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        cutoff: Annotated[str, typer.Option("--cutoff")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        execution_contract: Annotated[Path | None, typer.Option("--execution-contract")] = None,
        resume: bool = typer.Option(False, "--resume"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Audit fixed raw inputs; full-history scans are manual research jobs."""
        _execute(
            "audit",
            research_id,
            cutoff,
            log_file,
            resume,
            progress,
            execution_contract=execution_contract,
        )

    @app.command("build")
    def build_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        resume: bool = typer.Option(False, "--resume"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Build research inputs after a completed audit; final raw remains unconsumed."""
        _execute("build", research_id, "2026-09-10", log_file, resume, progress)

    @app.command("study")
    def study_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        resume: bool = typer.Option(False, "--resume"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Run fixed rule and conditional-model research from verified build outputs."""
        _execute("study", research_id, "2026-09-10", log_file, resume, progress)

    @app.command("review")
    def review_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        scope: Annotated[str, typer.Option("--scope")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Verify saved study or final evidence without fitting or replaying accounts."""
        if scope not in ("study", "final"):
            raise typer.BadParameter("scope must be study or final", param_hint="--scope")
        _execute("review/" + scope, research_id, "2026-09-10", log_file, False, progress)

    @app.command("freeze")
    def freeze_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Freeze one reviewed recipe, or publish no_candidate without a recipe."""
        _execute("freeze", research_id, "2026-09-10", log_file, False, progress)

    @app.command("final")
    def final_command(
        research_id: Annotated[str, typer.Option("--research-id")],
        frozen_sha256: Annotated[str, typer.Option("--frozen-sha256")],
        log_file: Annotated[Path, typer.Option("--log-file")],
        resume: bool = typer.Option(False, "--resume"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Evaluate only the frozen recipe; full final runs are manual research jobs."""
        _execute("final", research_id, "2026-09-10", log_file, resume, progress, frozen_sha256)


def _failure_details(exc: BaseException) -> tuple[str, int | None, int | None]:
    """Report code coordinates and numeric OS codes without messages or frame locals."""
    location = "external"
    traceback = exc.__traceback__
    while traceback is not None:
        module = traceback.tb_frame.f_globals.get("__name__", "")
        if isinstance(module, str) and module.startswith("mystery_quant."):
            location = f"{module}:{traceback.tb_frame.f_code.co_name}:{traceback.tb_lineno}"
        traceback = traceback.tb_next
    errno = getattr(exc, "errno", None)
    winerror = getattr(exc, "winerror", None)
    return (
        location,
        errno if isinstance(errno, int) else None,
        winerror if isinstance(winerror, int) else None,
    )


def _execute(
    stage: str,
    research_id: str,
    cutoff: str,
    log_file: Path,
    resume: bool,
    progress: bool,
    frozen_sha256: str | None = None,
    execution_contract: Path | None = None,
) -> None:
    reporter = WorkflowProgressReporter() if progress else None
    stream: TextIO | None = None
    sink: int | None = None
    attempt_id = uuid4().hex
    try:
        validate_research_id(research_id)
        contract = None
        if execution_contract is not None:
            if stage != "audit":
                raise SurgeV2IdentityError("execution contract is only accepted at audit")
            contract = SurgeV2Contract.from_dict(
                json.loads(resolve_project_path(execution_contract).read_text(encoding="utf-8-sig"))
            )
            if contract.factor_policy != "precision_noise_v1":
                raise SurgeV2IdentityError("explicit execution contract must use precision policy")
        if stage == "final" and (
            frozen_sha256 is None
            or len(frozen_sha256) != 64
            or any(value not in "0123456789abcdef" for value in frozen_sha256)
        ):
            raise SurgeV2IdentityError("invalid frozen SHA-256")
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
        if (run / stage).exists():
            raise SurgeV2IdentityError("completed stage destination already exists")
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
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        result: (
            SurgeV2AuditResult
            | SurgeV2BuildResult
            | SurgeV2StudyResult
            | SurgeV2ReviewResult
            | SurgeV2FreezeResult
            | SurgeV2FinalResult
        )
        if stage == "audit":
            result = audit_surge_v2_inputs(
                repository,
                research_id,
                cutoff_date,
                contract=contract,
                resume=resume,
                progress=reporter,
                project_root=root,
                attempt_id=attempt_id,
            )
        elif stage == "build":
            result = build_surge_v2_dataset(
                repository,
                research_id,
                resume=resume,
                progress=reporter,
                project_root=root,
                attempt_id=attempt_id,
            )
        elif stage == "study":
            result = run_surge_v2_study(
                repository,
                research_id,
                resume=resume,
                progress=reporter,
                project_root=root,
                attempt_id=attempt_id,
            )
        elif stage == "final":
            assert frozen_sha256 is not None
            result = run_surge_v2_final(
                repository,
                research_id,
                frozen_sha256,
                resume=resume,
                progress=reporter,
                project_root=root,
                attempt_id=attempt_id,
            )
        else:
            workflow = (
                review_surge_v2_study
                if stage == "review/study"
                else review_surge_v2_final
                if stage == "review/final"
                else freeze_surge_v2_recipe
            )
            result = workflow(
                repository, research_id, progress=reporter, project_root=root, attempt_id=attempt_id
            )
            if isinstance(result, SurgeV2ReviewResult) and not result.verification_passed:
                raise ValueError("research engineering verification failed")
    except KeyboardInterrupt:
        logger.warning(
            "surge_v2 {}_interrupted research_id={} attempt_id={}", stage, research_id, attempt_id
        )
        raise typer.Exit(code=130) from None
    except SurgeV2IdentityError as exc:
        logger.error(
            "surge_v2 {}_failed error_code=identity_conflict error_type={}",
            stage,
            type(exc).__name__,
        )
        raise typer.Exit(code=2) from None
    except (
        DataError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        LightGBMError,
    ) as exc:
        location, errno, winerror = _failure_details(exc)
        logger.error(
            "surge_v2 {}_failed error_code=engineering_error error_type={} "
            "operation={} error_location={} errno={} winerror={} research_id={} attempt_id={}",
            stage,
            type(exc).__name__,
            stage,
            location,
            errno,
            winerror,
            research_id,
            attempt_id,
        )
        raise typer.Exit(code=1) from None
    finally:
        if reporter is not None:
            reporter.close()
        if sink is not None:
            logger.remove(sink)
        if stream is not None:
            stream.close()
    stage_status = getattr(
        result, "freeze_status", getattr(result, "verification_passed", "completed")
    )
    typer.echo(
        f"{stage} execution_status={result.execution_status} "
        f"coverage_status={getattr(result, 'coverage_status', 'parent_audit')} "
        f"research_verdict={result.research_verdict} "
        f"stage_status={stage_status} "
        f"output={result.output_dir}"
    )
