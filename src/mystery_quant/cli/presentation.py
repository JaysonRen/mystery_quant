"""Stable terminal rendering for CLI workflow results."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import TextIO

import typer
from tqdm import tqdm  # type: ignore[import-untyped]  # tqdm 当前未提供内置类型存根。

from mystery_quant.data.backup import BackupResult, RestoreResult
from mystery_quant.data.governance import StockUniverseGovernanceResult
from mystery_quant.data.raw_sync import (
    RawHistoryResult,
    RawLatestPlan,
    RawLatestResult,
    RawPreflightResult,
    SyncProgress,
)
from mystery_quant.data.readiness import ReadinessReport
from mystery_quant.data.rebuild import RawRebuildError, RawRebuildResult
from mystery_quant.selection.limit_up_audit import AuditResult
from mystery_quant.selection.limit_up_metrics import RankingMetrics
from mystery_quant.selection.limit_up_model import PredictResult, TrainResult
from mystery_quant.selection.limit_up_v2_analysis import V2AnalysisResult
from mystery_quant.selection.limit_up_v2_runtime import (
    ForwardAuditResult,
    V2AuditResult,
    V2PredictResult,
)
from mystery_quant.selection.limit_up_v2_training_config import V2TrainResult
from mystery_quant.selection.limit_up_walk_forward import WalkForwardResult
from mystery_quant.selection.limit_up_workflow import DatasetUpdateResult


def format_optional_float(value: float | None) -> str:
    """Render an optional metric without locale-dependent formatting."""
    return "none" if value is None else f"{value:.6f}"


def format_metric_fields(prefix: str, metrics: RankingMetrics | None) -> str:
    """Render the stable ranking metric field group used by model commands."""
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


def format_v2_train_result(result: V2TrainResult) -> str:
    """Render one v2 training result."""
    return (
        f"model-train-v2 status={result.status} "
        f"passed={str(result.passed).lower()} "
        f"candidate_recipe={result.candidate_recipe or 'none'} "
        f"baseline_recipe={result.baseline_recipe or 'none'} "
        f"candidate_p10={format_optional_float(result.outer_precision_at_10)} "
        f"baseline_p10={format_optional_float(result.baseline_precision_at_10)} "
        f"delta_p05={format_optional_float(result.bootstrap_lower_bound)} "
        f"report_path={result.report_path}"
    )


def echo_progress(message: str) -> None:
    """Print a workflow progress message."""
    typer.echo(message)


class TqdmProgressReporter:
    """Render supplier-redacted synchronization progress in the terminal."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._bars: dict[str, tqdm] = {}
        self._completed: dict[str, int] = {}

    def __call__(self, progress: SyncProgress) -> None:
        bar = self._bars.get(progress.dataset)
        if bar is None:
            bar = tqdm(
                total=progress.partitions_total,
                desc=progress.dataset,
                unit="partition",
                ascii=True,
                dynamic_ncols=True,
                file=self._stream,
                leave=True,
            )
            self._bars[progress.dataset] = bar
            self._completed[progress.dataset] = 0

        previous = self._completed[progress.dataset]
        delta = progress.partitions_completed - previous
        if delta > 0:
            bar.update(delta)
        self._completed[progress.dataset] = progress.partitions_completed
        bar.set_postfix(
            rows=progress.rows_written,
            filtered=progress.rows_filtered,
            date=progress.partition_date.isoformat(),
            checkpoint=_format_checkpoint(progress),
        )
        if progress.partitions_completed >= progress.partitions_total:
            bar.close()
            self._bars.pop(progress.dataset, None)
            self._completed.pop(progress.dataset, None)

    def close(self) -> None:
        """Close any bars left open by a failed or interrupted synchronization."""
        for bar in self._bars.values():
            bar.close()
        self._bars.clear()
        self._completed.clear()


def echo_preflight(result: RawPreflightResult) -> None:
    """Print one supplier-redacted interface preflight result."""
    message = f"raw_preflight dataset={result.dataset} status={result.status} rows={result.rows}"
    if result.error_type:
        message += f" error_type={result.error_type}"
    typer.echo(message, err=result.status == "failed")


def echo_history_result(result: RawHistoryResult) -> None:
    """Print each raw historical synchronization result."""
    for item in result.results:
        message = (
            f"raw_sync dataset={item.dataset} status={item.status} run_id={item.run_id} "
            f"range={item.requested_start}:{item.requested_end} "
            f"rows_received={item.rows_received} rows_filtered={item.rows_filtered} "
            f"rows_written={item.rows_written} "
            f"observed={item.observed_start}:{item.observed_end}"
        )
        if item.error_type:
            message += f" error_type={item.error_type}"
        typer.echo(message, err=item.status != "succeeded")


def echo_latest_plan(plan: RawLatestPlan) -> None:
    """Print the concise latest-date synchronization plan."""
    typer.echo(
        f"raw_sync status=started target_date={plan.target_date} "
        f"missing_partitions={plan.missing_count}"
    )


def echo_latest_result(result: RawLatestResult) -> None:
    """Print raw latest-date dataset and aggregate outcomes."""
    for item in result.results:
        typer.echo(
            f"raw_sync dataset={item.dataset} status={item.status} run_id={item.run_id} "
            f"rows_received={item.rows_received} rows_filtered={item.rows_filtered} "
            f"rows_written={item.rows_written}",
            err=item.status != "succeeded",
        )
    typer.echo(
        f"raw_sync status={result.status} target_date={result.plan.target_date} "
        f"missing_partitions={result.plan.missing_count} "
        f"failed_datasets={len(result.failed_datasets)}",
        err=result.status != "succeeded",
    )


def echo_data_failure(action: str, error: Exception) -> None:
    """Print a stable raw error while retaining resumable-path information."""
    message = f"{action} status=failed error_type={type(error).__name__}"
    if isinstance(error, RawRebuildError):
        message += f" detail={error}"
        if error.resume_path is not None:
            message += f" resume_path={error.resume_path}"
    typer.echo(message, err=True)


def echo_rebuild_result(result: RawRebuildResult) -> None:
    """Print a raw rebuild result."""
    backup = f" backup={result.backup.path}" if result.backup is not None else ""
    action = "installed" if result.installed else "validated"
    typer.echo(
        f"rebuild-raw status=succeeded action={action} database={result.database_path}{backup} "
        f"datasets={len(result.history.results)}"
    )


def echo_governance_result(result: StockUniverseGovernanceResult) -> None:
    """Print table-level and aggregate stock-universe governance results."""
    for table in result.tables:
        typer.echo(
            f"stock_universe_govern dataset={table.dataset} before={table.before} "
            f"removed={table.removed} after={table.after}"
        )
    action = "installed" if result.installed else "validated"
    typer.echo(
        f"govern-stock-universe status=succeeded action={action} "
        f"database={result.database_path} backup={result.backup.path}"
    )


def echo_readiness_result(report: ReadinessReport) -> None:
    """Print readiness summary and individual checks."""
    typer.echo(
        f"check-readiness status={report.status} ready={str(report.ready).lower()} "
        f"failed_runs={report.failed_runs}"
    )
    for check in report.checks:
        typer.echo(f"readiness_check name={check.name} status={check.status}")


def echo_backup_result(result: BackupResult) -> None:
    """Print backup metadata."""
    typer.echo(f"backup status=succeeded path={result.path} sha256={result.sha256}")


def echo_restore_result(result: RestoreResult) -> None:
    """Print restore metadata."""
    typer.echo(f"restore status=succeeded sha256={result.sha256}")


def echo_dataset_result(result: DatasetUpdateResult) -> None:
    """Print the unified v1 dataset update result."""
    missing_inputs = ";".join(
        f"{dataset}:{len(dates)}" for dataset, dates in result.missing_input_dates.items()
    )
    typer.echo(
        f"dataset-build status=succeeded latest_date={result.latest_date} "
        f"history_action={result.history_action} "
        f"missing_history_dates={len(result.missing_history_dates)} "
        f"pending_label_dates={len(result.pending_label_dates)} "
        f"missing_input_dates={missing_inputs or 'none'} "
        f"added_dates={result.added_dates} added_rows={result.added_rows} "
        f"history_rows={result.history_rows} history_positives={result.history_positives} "
        f"history_size={result.history_size_bytes} history_path={result.history_path} "
        f"daily_rows={result.daily.rows} daily_size={result.daily.size_bytes} "
        f"daily_path={result.daily.output_path}"
    )


def echo_v2_dataset_result(result: Mapping[str, object], output_dir: Path) -> None:
    """Print the v2 dataset build result."""
    typer.echo(
        "dataset-build-v2 status=succeeded "
        f"rows={result['total_rows']} positives={result['positives']} "
        f"latest_date={result['latest_date']} output_dir={output_dir}"
    )


def echo_dataset_failure(error: Exception) -> None:
    """Print the stable v1 dataset error type."""
    typer.echo(f"dataset-build status=failed error_type={type(error).__name__}", err=True)


def echo_v2_train_result(result: V2TrainResult) -> None:
    """Print a v2 training result."""
    typer.echo(format_v2_train_result(result))


def echo_v2_analysis_result(report: V2AnalysisResult) -> None:
    """Print a v2 static-analysis result."""
    typer.echo(
        "model-analyze-v2 status=succeeded "
        f"rows={report.rows} "
        f"selected_features={len(report.selected_features)} "
        f"constant_features={len(report.constant_features)} "
        f"duplicate_features={len(report.duplicate_features)} "
        f"correlation_clusters={len(report.correlation_clusters)} "
        f"output_path={report.output_path}"
    )


def echo_v2_predict_result(result: V2PredictResult) -> None:
    """Print a v2 daily prediction result."""
    typer.echo(
        "model-predict-v2 status=succeeded "
        f"signal_date={result.signal_date} rows={result.rows} "
        f"candidate_path={result.candidate_path} baseline_path={result.baseline_path}"
    )


def echo_v2_audit_result(result: V2AuditResult) -> None:
    """Print a v2 historical audit result."""
    typer.echo(
        "model-audit-v2 status=succeeded "
        f"candidate_p10={result.candidate_precision_at_10:.6f} "
        f"baseline_p10={result.baseline_precision_at_10:.6f} "
        f"random_p10={result.random_mean_precision_at_10:.6f} "
        f"delta_p05={result.bootstrap_lower_bound:.6f} "
        f"output_path={result.output_path}"
    )


def echo_v2_forward_result(result: ForwardAuditResult) -> None:
    """Print a v2 forward-audit result."""
    typer.echo(
        f"model-audit-forward-v2 status={result.status} "
        f"passed={str(result.passed).lower()} complete_days={result.complete_days} "
        f"candidate_p10={format_optional_float(result.candidate_precision_at_10)} "
        f"baseline_p10={format_optional_float(result.baseline_precision_at_10)} "
        f"output_path={result.output_path}"
    )


def echo_v2_promote_result(formal_dir: Path, meta_path: Path) -> None:
    """Print a v2 promotion result."""
    typer.echo(f"model-promote-v2 status=succeeded formal_dir={formal_dir} meta_path={meta_path}")


def echo_train_result(result: TrainResult) -> None:
    """Print a v1 training result."""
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
        f"{format_metric_fields('valid', result.valid_metrics)} "
        f"{format_metric_fields('test', test)} "
        f"valid_auc={format_optional_float(result.valid_auc)} "
        f"valid_average_precision={format_optional_float(result.valid_average_precision)} "
        f"model_path={result.model_path} meta_path={result.meta_path}"
    )


def echo_predict_result(result: PredictResult) -> None:
    """Print a v1 daily prediction result."""
    codes = ",".join(result.codes) if result.codes else "none"
    signal = "none" if result.signal_date is None else result.signal_date.isoformat()
    typer.echo(
        "model-predict status=succeeded "
        f"signal_date={signal} rows={result.rows} selected_rows={result.selected_rows} "
        f"actionable_rows={result.actionable_rows} "
        f"codes={codes} output_path={result.output_path}"
    )


def echo_model_audit_result(result: AuditResult, artifact_kind: str) -> None:
    """Print a v1 model audit result."""
    typer.echo(
        "model-audit status=succeeded "
        f"model_kind={artifact_kind} "
        f"output_dir={result.output_dir} "
        f"fixed_equity={result.fixed_top3.terminal_equity:.2f} "
        f"threshold_equity={result.threshold_top3.terminal_equity:.2f} "
        f"permutation_p50_equity={result.permutation_terminal_equity_p50:.2f} "
        f"threshold_passed={str(result.threshold_passed).lower()}"
    )


def echo_candidate_promotion(model_path: Path, meta_path: Path) -> None:
    """Print a v1 candidate promotion result."""
    typer.echo(
        f"model-promote-candidate status=succeeded model_path={model_path} meta_path={meta_path}"
    )


def echo_walk_forward_result(result: WalkForwardResult) -> None:
    """Print a v1 walk-forward result."""
    typer.echo(
        "model-walk-forward status=succeeded "
        f"output_dir={result.output_dir} "
        f"completed_windows={result.completed_windows} "
        f"total_trade_count={result.total_trade_count} "
        f"passed={str(result.passed).lower()}"
    )


def echo_model_failure(command: str, error: Exception) -> None:
    """Print the historical model error shape."""
    typer.echo(
        f"{command} status=failed error_type={type(error).__name__} error={error}",
        err=True,
    )


def _format_checkpoint(progress: SyncProgress) -> str:
    if progress.checkpoint_date is None:
        return "-"
    return f"{progress.checkpoint_date.isoformat()}:{progress.checkpoint_cursor or '-'}"
