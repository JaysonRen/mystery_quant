"""CLI assembly for the independent short-swing P2 workflows."""

from __future__ import annotations

import json
from datetime import date
from typing import Literal, cast

import typer
from loguru import logger

from mystery_quant.cli.presentation import (
    WorkflowProgressReporter,
    echo_swing_build_result,
    echo_swing_failure,
    echo_swing_prediction_result,
    echo_swing_research_result,
)
from mystery_quant.cli.swing_v3_workflows import register_swing_v3_commands
from mystery_quant.config import Settings, get_settings
from mystery_quant.constants import STOCK_DAILY_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.swing_workflow import SwingDatasetBuildError, SwingDatasetWorkflow
from mystery_quant.model.swing_backend import SwingRecipe
from mystery_quant.model.swing_observation import (
    capture_swing_observation,
    evaluate_swing_observation,
    freeze_swing_observation,
)
from mystery_quant.model.swing_workflow import predict_swing_model, train_swing_model
from mystery_quant.selection.swing_audit import audit_swing_inputs
from mystery_quant.selection.swing_contract import SWING_ROUND2_CONTRACT_ID
from mystery_quant.selection.swing_workflow import (
    SwingWorkflowError,
    run_swing_prediction,
    run_swing_research,
)


def register_swing_workflow_commands(swing_app: typer.Typer) -> None:
    """Register independent P2 commands without changing the root run workflow."""

    register_swing_v3_commands(swing_app)

    @swing_app.command("build")
    def build_swing_command(
        start_date: str | None = typer.Option(None, "--start-date"),
        end_date: str | None = typer.Option(None, "--end-date"),
        fresh: bool = typer.Option(False, "--fresh"),
        round2: bool = typer.Option(False, "--round2"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Build or incrementally update one explicit short-swing contract."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = get_settings()
            settings = _round2_settings(settings) if round2 else settings
            start = _parse_date(start_date, "start-date")
            end = _parse_date(end_date, "end-date")
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            _validate_build_range(repository, start, end)
            result = SwingDatasetWorkflow(repository, settings).build(
                fresh=fresh,
                start_date=start,
                end_date=end,
                progress_callback=reporter,
            )
        except (DataError, OSError, ValueError, SwingDatasetBuildError, SwingWorkflowError) as exc:
            echo_swing_failure("build", exc)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        echo_swing_build_result(result)

    @swing_app.command("research")
    def research_swing_command(
        start_date: str = typer.Option(..., "--start-date"),
        end_date: str = typer.Option(..., "--end-date"),
        suite: Literal["core", "model-pair", "round2-rule"] = typer.Option("core", "--suite"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Run one registered rule or model research suite."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = (
                _round2_settings(get_settings())
                if suite in {"model-pair", "round2-rule"}
                else get_settings()
            )
            start = _parse_date(start_date, "start-date")
            end = _parse_date(end_date, "end-date")
            if start is None or end is None:
                raise SwingWorkflowError("research dates are required")
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            result = run_swing_research(
                repository,
                settings,
                start_date=start,
                end_date=end,
                suite=suite,
                progress_callback=reporter,
            )
        except (DataError, OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("research", exc)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        echo_swing_research_result(result)

    @swing_app.command("audit-inputs")
    def audit_swing_inputs_command(
        generation_id: str = typer.Option(..., "--generation"),
        compare_generation: str | None = typer.Option(None, "--compare-generation"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Write read-only round2 source, code, and archive identity evidence."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = _round2_settings(get_settings())
            repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
            result = audit_swing_inputs(
                repository,
                settings,
                generation_id=generation_id,
                compare_generation=compare_generation,
                progress_callback=reporter,
            )
        except (DataError, OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("audit-inputs", exc)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        if result.get("source_identity_mismatch"):
            logger.warning(
                "swing-audit completed audit_id={} source_identity_mismatch=true root={}",
                result["audit_id"],
                result["root"],
            )
        else:
            logger.info(
                "swing-audit completed audit_id={} source_identity_mismatch=false root={}",
                result["audit_id"],
                result["root"],
            )
        typer.echo(
            f"swing-audit status=succeeded audit_id={result['audit_id']} root={result['root']}"
        )

    @swing_app.command("train")
    def train_swing_command(
        recipe: str = typer.Option(..., "--recipe"),
        cutoff: str = typer.Option(..., "--cutoff"),
        progress: bool = typer.Option(True, "--progress/--no-progress"),
    ) -> None:
        """Train one fixed round2 model recipe from an existing generation."""
        reporter = WorkflowProgressReporter() if progress else None
        try:
            settings = _round2_settings(get_settings())
            if recipe not in {"linear_pair_v2", "lgbm_pair_v2"}:
                raise SwingWorkflowError("round2 recipe must be linear_pair_v2 or lgbm_pair_v2")
            cutoff_date = _parse_date(cutoff, "cutoff")
            if cutoff_date is None:
                raise SwingWorkflowError("cutoff date is required")
            result = train_swing_model(
                settings,
                recipe=cast(SwingRecipe, recipe),
                cutoff=cutoff_date,
                progress_callback=reporter,
            )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            logger.error("swing-train failed error_type={} detail={}", type(exc).__name__, exc)
            echo_swing_failure("train", exc)
            raise typer.Exit(code=1) from exc
        finally:
            if reporter is not None:
                reporter.close()
        typer.echo(
            f"swing-train status={result.status} recipe={result.recipe} "
            f"model_run_id={result.model_run_id} calibration={result.calibration_status} "
            f"output={result.output_path}"
        )

    @swing_app.command("predict")
    def predict_swing_command(
        as_of: str | None = typer.Option(None, "--asof", "--as-of-date"),
        selector: str = typer.Option("rule", "--selector"),
        mode: str = typer.Option("research", "--mode"),
        model_run_id: str | None = typer.Option(None, "--model-run-id"),
    ) -> None:
        """Generate a historical rule or explicit round2 model candidate file."""
        try:
            settings = get_settings()
            as_of_date = _parse_date(as_of, "asof")
            if as_of_date is None:
                raise SwingWorkflowError("asof date is required")
            if selector == "model":
                if model_run_id is None:
                    raise SwingWorkflowError("--model-run-id is required for model selector")
                model_result = predict_swing_model(
                    _round2_settings(settings),
                    model_run_id=model_run_id,
                    as_of_date=as_of_date,
                )
                typer.echo(
                    f"swing-predict status={model_result.status} "
                    f"signal_date={model_result.signal_date} "
                    f"model_run_id={model_result.model_run_id} "
                    f"candidate_count={model_result.candidate_count} "
                    f"output={model_result.output_path}"
                )
                return
            else:
                rule_result = run_swing_prediction(
                    settings,
                    as_of_date=as_of_date,
                    selector=selector,
                    mode=mode,
                )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("predict", exc)
            raise typer.Exit(code=1) from exc
        echo_swing_prediction_result(rule_result)

    observe = typer.Typer(help="Frozen forward round2 model observations.")
    swing_app.add_typer(observe, name="observe")

    @observe.command("freeze")
    def freeze_swing_command(
        policy_run_id: str = typer.Option(..., "--policy-run-id"),
    ) -> None:
        """Freeze an explicit published round2 model and its input identities."""
        try:
            result = freeze_swing_observation(
                _round2_settings(get_settings()),
                policy_run_id=policy_run_id,
            )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("observe-freeze", exc)
            raise typer.Exit(code=1) from exc
        _echo_round2_observation("freeze", result)

    @observe.command("capture")
    def capture_swing_command(
        observation_id: str = typer.Option(..., "--observation-id"),
        as_of: str = typer.Option(..., "--as-of-date", "--asof"),
    ) -> None:
        """Capture one signal date while leaving unresolved outcomes pending."""
        try:
            as_of_date = _parse_date(as_of, "as-of-date")
            if as_of_date is None:
                raise SwingWorkflowError("as-of-date is required")
            result = capture_swing_observation(
                _round2_settings(get_settings()),
                observation_id=observation_id,
                as_of_date=as_of_date,
            )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("observe-capture", exc)
            raise typer.Exit(code=1) from exc
        _echo_round2_observation("capture", result)

    @observe.command("evaluate")
    def evaluate_swing_command(
        observation_id: str = typer.Option(..., "--observation-id"),
        as_of: str = typer.Option(..., "--as-of-date", "--asof"),
    ) -> None:
        """Evaluate captured outcomes without treating unknowns as losses."""
        try:
            as_of_date = _parse_date(as_of, "as-of-date")
            if as_of_date is None:
                raise SwingWorkflowError("as-of-date is required")
            result = evaluate_swing_observation(
                _round2_settings(get_settings()),
                observation_id=observation_id,
                as_of_date=as_of_date,
            )
        except (OSError, ValueError, SwingWorkflowError) as exc:
            echo_swing_failure("observe-evaluate", exc)
            raise typer.Exit(code=1) from exc
        _echo_round2_observation("evaluate", result)


def _parse_date(value: str | None, name: str) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SwingWorkflowError(f"{name} must use ISO date format") from exc


def _validate_build_range(
    repository: DuckDBRepository,
    start_date: date | None,
    end_date: date | None,
) -> None:
    if start_date is not None and end_date is not None and start_date > end_date:
        raise SwingWorkflowError("build start date must not exceed end date")
    raw_start, raw_end = repository.get_date_bounds(STOCK_DAILY_DATASET)
    if raw_start is None or raw_end is None:
        raise SwingWorkflowError("swing source data is unavailable")
    if end_date is not None and end_date > raw_end:
        raise SwingWorkflowError("build end date exceeds the available source data")
    if start_date is not None and start_date > raw_end:
        raise SwingWorkflowError("build start date exceeds the available source data")


def _round2_settings(settings: Settings) -> Settings:
    """Return settings explicitly bound to the round2 contract."""
    if not hasattr(settings, "swing"):
        raise TypeError("settings object is invalid")
    model = settings.swing.model.model_copy(
        update={
            "recipe": "linear_pair_v2",
            "calibration_sessions": 126,
            "seed": 20260921,
        }
    )
    research = settings.swing.research.model_copy(
        update={"random_control_seeds": 200, "bootstrap_samples": 5_000}
    )
    return settings.model_copy(
        update={
            "swing": settings.swing.model_copy(
                update={
                    "contract_id": SWING_ROUND2_CONTRACT_ID,
                    "model": model,
                    "research": research,
                }
            )
        }
    )


def _echo_round2_observation(operation: str, result: dict[str, object]) -> None:
    """Print a compact observation result without exposing internal payloads."""
    fields = {
        key: result[key] for key in ("status", "observation_id", "path", "root") if key in result
    }
    typer.echo(f"swing-observe-{operation} {json.dumps(fields, default=str, sort_keys=True)}")
