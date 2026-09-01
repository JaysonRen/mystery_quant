"""Limit-up ranking model CLI workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from mystery_quant.cli.presentation import (
    echo_candidate_promotion,
    echo_model_audit_result,
    echo_model_failure,
    echo_predict_result,
    echo_progress,
    echo_train_result,
    echo_v2_analysis_result,
    echo_v2_audit_result,
    echo_v2_forward_result,
    echo_v2_predict_result,
    echo_v2_promote_result,
    echo_v2_train_result,
    echo_walk_forward_result,
)
from mystery_quant.config import Settings, get_settings, resolve_project_path
from mystery_quant.selection.limit_up_audit import AuditConfig, audit_limit_up_model
from mystery_quant.selection.limit_up_dataset import DATASET_VERSION
from mystery_quant.selection.limit_up_model import (
    CANDIDATE_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    MODEL_FILENAME,
    TrainConfig,
    predict_daily_top_k,
    promote_candidate_model,
    train_limit_up_model,
    tune_limit_up_model,
)
from mystery_quant.selection.limit_up_portfolio import ExecutionCosts
from mystery_quant.selection.limit_up_v2 import DATASET_VERSION as V2_DATASET_VERSION
from mystery_quant.selection.limit_up_v2_analysis import analyze_store as analyze_v2_store
from mystery_quant.selection.limit_up_v2_runtime import (
    audit_candidate as audit_v2_candidate,
)
from mystery_quant.selection.limit_up_v2_runtime import (
    audit_forward as audit_v2_forward,
)
from mystery_quant.selection.limit_up_v2_runtime import (
    predict_candidate as predict_v2_candidate,
)
from mystery_quant.selection.limit_up_v2_runtime import (
    promote_candidate as promote_v2_candidate,
)
from mystery_quant.selection.limit_up_v2_training import V2TrainConfig, train_v2
from mystery_quant.selection.limit_up_walk_forward import (
    WalkForwardConfig,
    walk_forward_limit_up_model,
)


def register_model_workflow_commands(model_app: typer.Typer) -> None:
    """Register training and daily Top-k prediction commands."""

    @model_app.command("train")
    def train_model_command(
        weekly: bool = typer.Option(False, "--weekly"),
        quick: bool = typer.Option(False, "--quick"),
        full: bool = typer.Option(False, "--full"),
        recipe: str = typer.Option("rank_v1", "--recipe"),
    ) -> None:
        """Train the limit-up LightGBM model from history_dataset.csv."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        output_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        try:
            result = train_limit_up_model(
                TrainConfig(
                    history_path=dataset_dir / "history_dataset.csv",
                    output_dir=output_dir,
                    train_end=settings.model_train_end,
                    valid_end=settings.model_valid_end,
                    weekly=weekly,
                    quick=quick,
                    full=full,
                    top_k=settings.model_top_k,
                    weekly_valid_days=settings.model_weekly_valid_days,
                    max_positions=settings.model_max_positions,
                    account_capital_cny=settings.account_capital_cny,
                    execution_costs=_execution_costs(settings),
                    execution_mode=settings.model_execution_mode,
                    hardware_profile=settings.model_hardware_profile,
                    recipe=recipe,
                ),
                progress=echo_progress,
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-train", exc)
            raise typer.Exit(code=1) from exc
        echo_train_result(result)

    @model_app.command("train-v2")
    def train_v2_model_command(
        full: bool = typer.Option(False, "--full"),
        max_hours: float = typer.Option(24.0, "--max-hours", min=0.01),
    ) -> None:
        """Train the pure T+1 effective-limit-up LambdaRank model."""
        if not full:
            echo_model_failure("model-train-v2", ValueError("train-v2 requires --full"))
            raise typer.Exit(code=1)
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        output_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            result = train_v2(
                V2TrainConfig(
                    dataset_dir=dataset_dir,
                    output_dir=output_dir,
                    full=True,
                    max_hours=max_hours,
                )
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-train-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_train_result(result)

    @model_app.command("analyze-v2")
    def analyze_v2_model_dataset_command() -> None:
        """Stream static feature and label diagnostics for v2."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        try:
            report = analyze_v2_store(dataset_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-analyze-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_analysis_result(report)

    @model_app.command("predict-v2")
    def predict_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
    ) -> None:
        """Score v2 daily.csv and write its daily Top10 ranking."""
        if not candidate:
            echo_model_failure(
                "model-predict-v2", ValueError("predict-v2 currently requires --candidate")
            )
            raise typer.Exit(code=1)
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        prediction_dir = resolve_project_path(settings.prediction_output_dir) / V2_DATASET_VERSION
        try:
            result = predict_v2_candidate(dataset_dir, model_dir, prediction_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-predict-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_predict_result(result)

    @model_app.command("audit-v2")
    def audit_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
        random_samples: int = typer.Option(200, "--random-samples", min=1),
    ) -> None:
        """Audit locked historical v2 evidence and random Top10 baskets."""
        if not candidate:
            echo_model_failure(
                "model-audit-v2", ValueError("audit-v2 currently requires --candidate")
            )
            raise typer.Exit(code=1)
        settings = get_settings()
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            result = audit_v2_candidate(model_dir, random_samples=random_samples)
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-audit-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_audit_result(result)

    @model_app.command("audit-forward-v2")
    def audit_forward_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
        min_days: int = typer.Option(40, "--min-days", min=1),
    ) -> None:
        """Audit complete post-lock v2 shadow days."""
        if not candidate:
            echo_model_failure(
                "model-audit-forward-v2",
                ValueError("audit-forward-v2 currently requires --candidate"),
            )
            raise typer.Exit(code=1)
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            result = audit_v2_forward(dataset_dir, model_dir, min_days=min_days)
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-audit-forward-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_forward_result(result)

    @model_app.command("promote-v2")
    def promote_v2_model_command() -> None:
        """Explicitly install a candidate with passing historical and forward evidence."""
        settings = get_settings()
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            formal_dir, meta_path = promote_v2_candidate(model_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-promote-v2", exc)
            raise typer.Exit(code=1) from exc
        echo_v2_promote_result(formal_dir, meta_path)

    @model_app.command("tune")
    def tune_model_command() -> None:
        """Screen the four fixed LambdaRank recipes on the recent time window."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        output_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        try:
            results = tune_limit_up_model(
                TrainConfig(
                    history_path=dataset_dir / "history_dataset.csv",
                    output_dir=output_dir,
                    train_end=settings.model_train_end,
                    valid_end=settings.model_valid_end,
                    weekly=False,
                    quick=False,
                    top_k=settings.model_top_k,
                    weekly_valid_days=settings.model_weekly_valid_days,
                    max_positions=settings.model_max_positions,
                    account_capital_cny=settings.account_capital_cny,
                    execution_costs=_execution_costs(settings),
                    execution_mode=settings.model_execution_mode,
                    hardware_profile=settings.model_hardware_profile,
                ),
                progress=echo_progress,
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-tune", exc)
            raise typer.Exit(code=1) from exc
        for result in results:
            echo_train_result(result)

    @model_app.command("predict")
    def predict_model_command(
        available_cash: float | None = typer.Option(None, "--available-cash"),
        open_positions: int = typer.Option(0, "--open-positions"),
    ) -> None:
        """Score daily.csv and write the Top-k stock codes."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        model_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        prediction_dir = resolve_project_path(settings.prediction_output_dir) / DATASET_VERSION
        daily_path = dataset_dir / "daily.csv"
        try:
            signal_date = _peek_signal_date(daily_path)
            output_path = prediction_dir / f"{signal_date}_top{settings.model_top_k}.csv"
            result = predict_daily_top_k(
                daily_path=daily_path,
                model_path=model_dir / MODEL_FILENAME,
                output_path=output_path,
                top_k=settings.model_top_k,
                max_positions=settings.model_max_positions,
                available_cash=(
                    settings.account_capital_cny if available_cash is None else available_cash
                ),
                open_positions=open_positions,
                model_meta_path=model_dir / "model.meta.json",
                costs=_execution_costs(settings),
                account_capital_cny=settings.account_capital_cny,
                execution_mode=settings.model_execution_mode,
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-predict", exc)
            raise typer.Exit(code=1) from exc
        echo_predict_result(result)

    @model_app.command("audit")
    def audit_model_command(
        random_samples: int = typer.Option(100, "--random-samples", min=1),
        candidate: bool = typer.Option(False, "--candidate"),
    ) -> None:
        """Audit the formal or candidate model on the untouched final test window."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        model_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        model_name = CANDIDATE_MODEL_FILENAME if candidate else MODEL_FILENAME
        meta_name = CANDIDATE_META_FILENAME if candidate else "model.meta.json"
        artifact_kind = "candidate" if candidate else "formal"
        try:
            result = audit_limit_up_model(
                AuditConfig(
                    history_path=dataset_dir / "history_dataset.csv",
                    model_path=model_dir / model_name,
                    model_meta_path=model_dir / meta_name,
                    output_dir=model_dir / "audits" / artifact_kind,
                    train_end=settings.model_train_end,
                    valid_end=settings.model_valid_end,
                    weekly_valid_days=settings.model_weekly_valid_days,
                    max_positions=settings.model_max_positions,
                    account_capital_cny=settings.account_capital_cny,
                    costs=_execution_costs(settings),
                    random_samples=random_samples,
                    model_kind=artifact_kind,
                    execution_mode=settings.model_execution_mode,
                    show_progress=True,
                )
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-audit", exc)
            raise typer.Exit(code=1) from exc
        echo_model_audit_result(result, artifact_kind)

    @model_app.command("promote-candidate")
    def promote_candidate_command(
        candidate_audit_summary: Annotated[Path, typer.Option("--candidate-audit-summary")],
        formal_audit_summary: Annotated[Path | None, typer.Option("--formal-audit-summary")] = None,
    ) -> None:
        """Explicitly install a candidate after a passing saved audit."""
        settings = get_settings()
        model_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        try:
            model_path, meta_path = promote_candidate_model(
                model_dir, candidate_audit_summary, formal_audit_summary
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-promote-candidate", exc)
            raise typer.Exit(code=1) from exc
        echo_candidate_promotion(model_path, meta_path)

    @model_app.command("walk-forward")
    def walk_forward_model_command(
        full: bool = typer.Option(False, "--full"),
        random_samples: int = typer.Option(200, "--random-samples", min=1),
        recipe: str = typer.Option("rank_v1", "--recipe"),
    ) -> None:
        """Run explicit annual full-data walk-forward candidate validation."""
        if not full:
            echo_model_failure("model-walk-forward", ValueError("walk-forward requires --full"))
            raise typer.Exit(code=1)
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        output_dir = resolve_project_path(settings.model_output_dir) / DATASET_VERSION
        try:
            result = walk_forward_limit_up_model(
                WalkForwardConfig(
                    TrainConfig(
                        history_path=dataset_dir / "history_dataset.csv",
                        output_dir=output_dir,
                        train_end=settings.model_train_end,
                        valid_end=settings.model_valid_end,
                        weekly=False,
                        quick=False,
                        full=True,
                        top_k=settings.model_top_k,
                        weekly_valid_days=settings.model_weekly_valid_days,
                        max_positions=settings.model_max_positions,
                        account_capital_cny=settings.account_capital_cny,
                        execution_costs=_execution_costs(settings),
                        execution_mode=settings.model_execution_mode,
                        hardware_profile=settings.model_hardware_profile,
                        recipe=recipe,
                    ),
                    random_samples=random_samples,
                )
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            echo_model_failure("model-walk-forward", exc)
            raise typer.Exit(code=1) from exc
        echo_walk_forward_result(result)


def _peek_signal_date(daily_path: Path) -> str:
    if not daily_path.is_file():
        raise FileNotFoundError(f"daily dataset not found: {daily_path}")
    with daily_path.open("r", encoding="utf-8", newline="") as stream:
        stream.readline()
        first_row = stream.readline()
    if not first_row.strip():
        return "empty"
    return first_row.split(",", 1)[0]


def _execution_costs(settings: Settings) -> ExecutionCosts:
    return ExecutionCosts(
        buy_commission_rate=float(settings.trade_buy_commission_rate),
        sell_commission_rate=float(settings.trade_sell_commission_rate),
        min_commission_cny=float(settings.trade_min_commission_cny),
        sell_stamp_tax_rate=float(settings.trade_sell_stamp_tax_rate),
        transfer_fee_rate=float(settings.trade_transfer_fee_rate),
    )
