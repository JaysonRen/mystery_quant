"""Limit-up ranking model CLI workflow."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from mystery_quant.config import Settings, get_settings, resolve_project_path
from mystery_quant.selection.limit_up_audit import AuditConfig, audit_limit_up_model
from mystery_quant.selection.limit_up_dataset import DATASET_VERSION
from mystery_quant.selection.limit_up_metrics import RankingMetrics
from mystery_quant.selection.limit_up_model import (
    CANDIDATE_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    MODEL_FILENAME,
    PredictResult,
    TrainConfig,
    TrainResult,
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
                progress=typer.echo,
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-train", exc)
            raise typer.Exit(code=1) from exc
        _echo_train_result(result)

    @model_app.command("train-v2")
    def train_v2_model_command(
        full: bool = typer.Option(False, "--full"),
        max_hours: float = typer.Option(24.0, "--max-hours", min=0.01),
    ) -> None:
        """Train the pure T+1 effective-limit-up LambdaRank model."""
        if not full:
            _fail("model-train-v2", ValueError("train-v2 requires --full"))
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
            _fail("model-train-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"model-train-v2 status={result.status} "
            f"passed={str(result.passed).lower()} "
            f"candidate_recipe={result.candidate_recipe or 'none'} "
            f"baseline_recipe={result.baseline_recipe or 'none'} "
            f"candidate_p10={_optional_float(result.outer_precision_at_10)} "
            f"baseline_p10={_optional_float(result.baseline_precision_at_10)} "
            f"delta_p05={_optional_float(result.bootstrap_lower_bound)} "
            f"report_path={result.report_path}"
        )

    @model_app.command("analyze-v2")
    def analyze_v2_model_dataset_command() -> None:
        """Stream static feature and label diagnostics for v2."""
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        try:
            report = analyze_v2_store(dataset_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-analyze-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-analyze-v2 status=succeeded "
            f"rows={report.rows} "
            f"selected_features={len(report.selected_features)} "
            f"constant_features={len(report.constant_features)} "
            f"duplicate_features={len(report.duplicate_features)} "
            f"correlation_clusters={len(report.correlation_clusters)} "
            f"output_path={report.output_path}"
        )

    @model_app.command("predict-v2")
    def predict_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
    ) -> None:
        """Score v2 daily.csv and write its daily Top10 ranking."""
        if not candidate:
            _fail("model-predict-v2", ValueError("predict-v2 currently requires --candidate"))
            raise typer.Exit(code=1)
        settings = get_settings()
        dataset_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        prediction_dir = resolve_project_path(settings.prediction_output_dir) / V2_DATASET_VERSION
        try:
            result = predict_v2_candidate(dataset_dir, model_dir, prediction_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-predict-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-predict-v2 status=succeeded "
            f"signal_date={result.signal_date} rows={result.rows} "
            f"candidate_path={result.candidate_path} baseline_path={result.baseline_path}"
        )

    @model_app.command("audit-v2")
    def audit_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
        random_samples: int = typer.Option(200, "--random-samples", min=1),
    ) -> None:
        """Audit locked historical v2 evidence and random Top10 baskets."""
        if not candidate:
            _fail("model-audit-v2", ValueError("audit-v2 currently requires --candidate"))
            raise typer.Exit(code=1)
        settings = get_settings()
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            result = audit_v2_candidate(model_dir, random_samples=random_samples)
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-audit-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-audit-v2 status=succeeded "
            f"candidate_p10={result.candidate_precision_at_10:.6f} "
            f"baseline_p10={result.baseline_precision_at_10:.6f} "
            f"random_p10={result.random_mean_precision_at_10:.6f} "
            f"delta_p05={result.bootstrap_lower_bound:.6f} "
            f"output_path={result.output_path}"
        )

    @model_app.command("audit-forward-v2")
    def audit_forward_v2_model_command(
        candidate: bool = typer.Option(False, "--candidate"),
        min_days: int = typer.Option(40, "--min-days", min=1),
    ) -> None:
        """Audit complete post-lock v2 shadow days."""
        if not candidate:
            _fail(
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
            _fail("model-audit-forward-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"model-audit-forward-v2 status={result.status} "
            f"passed={str(result.passed).lower()} complete_days={result.complete_days} "
            f"candidate_p10={_optional_float(result.candidate_precision_at_10)} "
            f"baseline_p10={_optional_float(result.baseline_precision_at_10)} "
            f"output_path={result.output_path}"
        )

    @model_app.command("promote-v2")
    def promote_v2_model_command() -> None:
        """Explicitly install a candidate with passing historical and forward evidence."""
        settings = get_settings()
        model_dir = resolve_project_path(settings.model_output_dir) / V2_DATASET_VERSION
        try:
            formal_dir, meta_path = promote_v2_candidate(model_dir)
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-promote-v2", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            f"model-promote-v2 status=succeeded formal_dir={formal_dir} meta_path={meta_path}"
        )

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
                progress=typer.echo,
            )
        except (FileNotFoundError, OSError, ValueError) as exc:
            _fail("model-tune", exc)
            raise typer.Exit(code=1) from exc
        for result in results:
            _echo_train_result(result)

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
            _fail("model-predict", exc)
            raise typer.Exit(code=1) from exc
        _echo_predict_result(result)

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
            _fail("model-audit", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-audit status=succeeded "
            f"model_kind={artifact_kind} "
            f"output_dir={result.output_dir} "
            f"fixed_equity={result.fixed_top3.terminal_equity:.2f} "
            f"threshold_equity={result.threshold_top3.terminal_equity:.2f} "
            f"permutation_p50_equity={result.permutation_terminal_equity_p50:.2f} "
            f"threshold_passed={str(result.threshold_passed).lower()}"
        )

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
            _fail("model-promote-candidate", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-promote-candidate status=succeeded "
            f"model_path={model_path} meta_path={meta_path}"
        )

    @model_app.command("walk-forward")
    def walk_forward_model_command(
        full: bool = typer.Option(False, "--full"),
        random_samples: int = typer.Option(200, "--random-samples", min=1),
        recipe: str = typer.Option("rank_v1", "--recipe"),
    ) -> None:
        """Run explicit annual full-data walk-forward candidate validation."""
        if not full:
            _fail("model-walk-forward", ValueError("walk-forward requires --full"))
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
            _fail("model-walk-forward", exc)
            raise typer.Exit(code=1) from exc
        typer.echo(
            "model-walk-forward status=succeeded "
            f"output_dir={result.output_dir} "
            f"completed_windows={result.completed_windows} "
            f"total_trade_count={result.total_trade_count} "
            f"passed={str(result.passed).lower()}"
        )


def _peek_signal_date(daily_path: Path) -> str:
    if not daily_path.is_file():
        raise FileNotFoundError(f"daily dataset not found: {daily_path}")
    with daily_path.open("r", encoding="utf-8", newline="") as stream:
        stream.readline()
        first_row = stream.readline()
    if not first_row.strip():
        return "empty"
    return first_row.split(",", 1)[0]


def _echo_train_result(result: TrainResult) -> None:
    test = result.test_metrics
    typer.echo(
        "model-train status=succeeded "
        f"mode={result.mode} full={str(result.full).lower()} "
        f"elapsed_seconds={result.elapsed_seconds} "
        f"overwrite={str(result.overwrite.accepted).lower()} "
        f"reason={result.overwrite.reason} "
        f"train_rows={result.train_rows} train_positives={result.train_positives} "
        f"valid_rows={result.valid_rows} valid_positives={result.valid_positives} "
        f"test_rows={result.test_rows} test_positives={result.test_positives} "
        f"best_iteration={result.best_iteration} "
        f"hardware={result.hardware_name} "
        f"ram_avail_gb={result.available_ram_bytes / (1024**3):.2f} "
        f"threads={result.num_threads} max_bin={result.max_bin} "
        f"num_leaves={result.num_leaves} train_rows_full={result.train_rows_full} "
        f"downsample={result.negative_per_positive or 'none'} "
        f"refit={str(result.refit_performed).lower()} "
        f"{_metric_fields('valid', result.valid_metrics)} "
        f"{_metric_fields('test', test)} "
        f"valid_auc={_optional_float(result.valid_auc)} "
        f"valid_average_precision={_optional_float(result.valid_average_precision)} "
        f"model_path={result.model_path} meta_path={result.meta_path}"
    )


def _echo_predict_result(result: PredictResult) -> None:
    codes = ",".join(result.codes) if result.codes else "none"
    signal = "none" if result.signal_date is None else result.signal_date.isoformat()
    typer.echo(
        "model-predict status=succeeded "
        f"signal_date={signal} rows={result.rows} selected_rows={result.selected_rows} "
        f"actionable_rows={result.actionable_rows} "
        f"codes={codes} output_path={result.output_path}"
    )


def _metric_fields(prefix: str, metrics: RankingMetrics | None) -> str:
    if metrics is None:
        return (
            f"{prefix}_precision_at_k=none {prefix}_hit_rate_at_k=none "
            f"{prefix}_mean_hits_at_k=none {prefix}_days=none"
        )
    return (
        f"{prefix}_precision_at_k={metrics.precision_at_k:.6f} "
        f"{prefix}_hit_rate_at_k={metrics.hit_rate_at_k:.6f} "
        f"{prefix}_mean_hits_at_k={metrics.mean_hits_at_k:.6f} "
        f"{prefix}_days={metrics.days}"
    )


def _optional_float(value: float | None) -> str:
    return "none" if value is None else f"{value:.6f}"


def _execution_costs(settings: Settings) -> ExecutionCosts:
    return ExecutionCosts(
        buy_commission_rate=float(settings.trade_buy_commission_rate),
        sell_commission_rate=float(settings.trade_sell_commission_rate),
        min_commission_cny=float(settings.trade_min_commission_cny),
        sell_stamp_tax_rate=float(settings.trade_sell_stamp_tax_rate),
        transfer_fee_rate=float(settings.trade_transfer_fee_rate),
    )


def _fail(command: str, error: Exception) -> None:
    typer.echo(
        f"{command} status=failed error_type={type(error).__name__} error={error}",
        err=True,
    )
