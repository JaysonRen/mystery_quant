"""Stable terminal rendering for CLI workflow results."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import TextIO

import typer
from loguru import logger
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
from mystery_quant.dataset.swing_workflow import SwingDatasetBuildError, SwingDatasetBuildResult
from mystery_quant.dataset.workflow import DatasetBuildResult
from mystery_quant.model.contract import ModelPredictionResult, ModelTrainResult
from mystery_quant.model.data import ModelCacheResult
from mystery_quant.platform_workflow import PlatformRunResult, PlatformWorkflowError
from mystery_quant.selection.swing_workflow import SwingPredictionResult, SwingResearchResult
from mystery_quant.utils.progress import ProgressUpdate

_CLI_LOGGING_CONFIGURED = False


def configure_cli_logging() -> None:
    """Route Loguru messages through tqdm so logs do not corrupt progress bars."""
    global _CLI_LOGGING_CONFIGURED
    if _CLI_LOGGING_CONFIGURED:
        return
    # 仅替换 Loguru 初始控制台 sink，保留其他调用方持有的 sink。
    with suppress(ValueError):
        logger.remove(0)
    logger.add(
        _write_loguru_message,
        format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}",
        level="INFO",
        colorize=False,
        backtrace=False,
        diagnose=False,
    )
    _CLI_LOGGING_CONFIGURED = True


def _write_loguru_message(message: str) -> None:
    tqdm.write(str(message).rstrip(), file=sys.stderr)


class WorkflowProgressReporter:
    """Render workflow progress updates as terminal bars."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream if stream is not None else sys.stderr
        self._bars: dict[tuple[str, str], tqdm] = {}

    def __call__(self, update: ProgressUpdate) -> None:
        if update.total <= 0:
            return
        key = (update.task, update.stage)
        bar = self._bars.get(key)
        if bar is None:
            bar = tqdm(
                total=update.total,
                desc=f"{update.task}:{update.stage}",
                unit=update.unit,
                ascii=True,
                dynamic_ncols=True,
                file=self._stream,
                leave=True,
            )
            self._bars[key] = bar
        delta = update.completed - int(bar.n)
        if delta > 0:
            bar.update(delta)
        if update.detail:
            bar.set_postfix_str(update.detail, refresh=False)
        if update.completed >= update.total:
            bar.close()
            self._bars.pop(key, None)

    def close(self) -> None:
        """Close unfinished bars after a failed or interrupted workflow."""
        for bar in self._bars.values():
            bar.close()
        self._bars.clear()


def echo_progress(message: str) -> None:
    """Print a workflow progress message."""
    typer.echo(message)


class TqdmProgressReporter:
    """Render supplier-redacted synchronization progress in the terminal."""

    def __init__(self, stream: TextIO | None = None) -> None:
        """Initialize a reporter writing progress bars to the selected stream.

        Args:
            stream: Optional text stream; stderr is used when omitted.

        """
        self._stream = stream if stream is not None else sys.stderr
        self._bars: dict[str, tqdm] = {}
        self._completed: dict[str, int] = {}

    def __call__(self, progress: SyncProgress) -> None:
        """Render one synchronization progress update."""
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


def echo_platform_result(result: PlatformRunResult) -> None:
    """Print the aggregate one-shot platform outcome."""
    missing = "none" if result.missing_partitions is None else str(result.missing_partitions)
    error_type = result.error_type or "none"
    dataset_mode = result.dataset_mode or "not_run"
    model_mode = result.model_mode or "not_run"
    model_run_id = result.model_run_id or "none"
    candidates = (
        "none" if result.prediction_candidates is None else str(result.prediction_candidates)
    )
    failed_stage = result.failed_stage or "none"
    disabled_modules = ",".join(result.disabled_modules) or "none"
    typer.echo(
        f"platform-run status={result.status} run_date={result.run_date} "
        f"data_mode={result.data_mode} target_date={result.target_date} "
        f"dataset_mode={dataset_mode} model_mode={model_mode} "
        f"model_run_id={model_run_id} prediction_candidates={candidates} "
        f"missing_partitions={missing} failed_datasets={len(result.failed_datasets)} "
        f"failed_stage={failed_stage} error_type={error_type} "
        f"disabled_modules={disabled_modules}",
        err=result.status != "succeeded",
    )
    if result.model_validation is not None:
        _echo_model_validation(result.model_validation)


def echo_platform_failure(run_date: date, error: Exception) -> None:
    """Print a stable platform failure without exposing supplier details."""
    if isinstance(error, PlatformWorkflowError):
        result = error.result
        typer.echo(
            f"platform-run status=failed run_date={result.run_date} "
            f"data_mode={result.data_mode} target_date={result.target_date} "
            f"dataset_mode={result.dataset_mode or 'not_run'} model_mode=not_run "
            f"model_run_id=none prediction_candidates=none "
            f"failed_stage={error.stage} error_type={type(error.__cause__).__name__} "
            f"disabled_modules={','.join(result.disabled_modules) or 'none'}",
            err=True,
        )
        return
    message = (
        f"platform-run status=failed run_date={run_date} data_mode=unknown "
        f"target_date=none dataset_mode=not_run model_mode=not_run "
        f"model_run_id=none prediction_candidates=none failed_stage=data "
        f"error_type={type(error).__name__}"
    )
    if isinstance(error, RawRebuildError) and error.resume_path is not None:
        message += f" resume_path={error.resume_path}"
    typer.echo(message, err=True)


def echo_dataset_result(result: DatasetBuildResult) -> None:
    """Print a stable dataset build summary."""
    completed = (
        result.completed_signal_date.isoformat()
        if result.completed_signal_date is not None
        else "none"
    )
    latest_history = (
        result.latest_history_date.isoformat() if result.latest_history_date is not None else "none"
    )
    latest_daily = (
        result.latest_daily_date.isoformat() if result.latest_daily_date is not None else "none"
    )
    typer.echo(
        f"dataset-build status=succeeded mode={result.mode} "
        f"history_rows={result.history_rows} daily_rows={result.daily_rows} "
        f"completed_signal_date={completed} latest_history_date={latest_history} "
        f"latest_daily_date={latest_daily}"
    )


def echo_dataset_failure(error: Exception) -> None:
    """Print a stable dataset failure without exposing raw query details."""
    typer.echo(f"dataset-build status=failed error_type={type(error).__name__}", err=True)


def echo_model_train_result(result: ModelTrainResult) -> None:
    """Print a stable model training summary."""
    current_run_id = result.current_run_id or result.run_id
    typer.echo(
        f"model-train status=succeeded model_mode={result.mode} run_id={result.run_id} "
        f"current_run_id={current_run_id} recipe_id={result.recipe_id} "
        f"training_dates={len(result.training_dates)} "
        f"validation_dates={len(result.validation_dates)}"
    )
    if result.validation is not None:
        _echo_model_validation(result.validation)
    if result.optimization_report_path is not None:
        typer.echo(f"model-optimization report={result.optimization_report_path}")
    if result.optimization is not None:
        _echo_model_optimization(result.optimization)


def echo_model_cache_result(result: ModelCacheResult) -> None:
    """Print a stable model-cache preparation summary."""
    typer.echo(
        f"model-cache status=succeeded mode={result.mode} "
        f"dataset_fingerprint={result.dataset_fingerprint} "
        f"cache_format_revision={result.cache_format_revision} "
        f"train_rows={result.train_rows} validation_rows={result.validation_rows} "
        f"train_bytes={result.train_bytes} validation_bytes={result.validation_bytes} "
        f"validation_rows_bytes={result.validation_rows_bytes} "
        f"elapsed_seconds={result.elapsed_seconds:.3f}"
    )
    typer.echo(
        f"model-cache-files train={result.train_path} validation={result.validation_path} "
        f"validation_rows={result.validation_rows_path}"
    )


def echo_model_prediction_result(result: ModelPredictionResult) -> None:
    """Print a stable model prediction summary."""
    typer.echo(
        f"model-predict status=succeeded model_mode={result.mode} run_id={result.run_id} "
        f"signal_date={result.signal_date.isoformat()} candidates={result.candidates}"
    )


def echo_model_failure(action: str, error: Exception) -> None:
    """Print a stable model failure without exposing artifact contents."""
    typer.echo(
        f"model-{action} status=failed error_type={type(error).__name__}",
        err=True,
    )


def _echo_model_validation(validation: Mapping[str, object]) -> None:
    model = validation.get("model")
    if not isinstance(model, dict):
        return
    typer.echo(
        "model-validation "
        f"trading_days={model.get('trading_days', 0)} "
        f"p1={_metric(model, 'precision_at_1')} "
        f"p3={_metric(model, 'precision_at_3')} "
        f"p10={_metric(model, 'precision_at_10')} "
        f"top50_recall={_metric(model, 'top50_recall')} "
        f"ndcg10={_metric(model, 'ndcg_at_10')} "
        f"ndcg50={_metric(model, 'ndcg_at_50')} "
        f"opening_gate_p10={_metric(model, 'opening_gate_precision_at_10')} "
        f"ineligible_sealed_top10="
        f"{_metric(model, 'ineligible_sealed_top10_ratio')} "
        f"growth_top50_recall={_metric(model, 'growth_board_top50_recall')}"
    )


def echo_data_failure(action: str, error: BaseException) -> None:
    """Print a stable raw error while retaining resumable-path information."""
    message = f"{action} status=failed error_type={type(error).__name__}"
    if isinstance(error, RawRebuildError):
        message += f" detail={error}"
    resume_path = getattr(error, "resume_path", None)
    if isinstance(error, (RawRebuildError, KeyboardInterrupt)) and resume_path is not None:
        message += f" resume_path={resume_path}"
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


def _format_checkpoint(progress: SyncProgress) -> str:
    if progress.checkpoint_date is None:
        return "-"
    return f"{progress.checkpoint_date.isoformat()}:{progress.checkpoint_cursor or '-'}"


def _metric(values: dict[str, object], name: str) -> str:
    value = values.get(name)
    if not isinstance(value, int | float) or isinstance(value, bool):
        return "unavailable"
    return f"{float(value):.6f}"


def _echo_model_optimization(report: Mapping[str, object]) -> None:
    promotion = report.get("promotion")
    if not isinstance(promotion, dict):
        return
    accepted = str(bool(promotion.get("accepted"))).lower()
    reasons = promotion.get("reasons")
    reason_text = ",".join(str(value) for value in reasons) if isinstance(reasons, list) else "none"
    outer = report.get("outer")
    if not isinstance(outer, dict):
        typer.echo(
            f"model-optimization-result accepted={accepted} candidate_run_id=none "
            f"reasons={reason_text or 'none'}"
        )
        return
    current = _nested_model(outer.get("current_validation"))
    candidate = _nested_model(outer.get("candidate_validation"))
    deltas = promotion.get("deltas")
    delta_values = deltas if isinstance(deltas, dict) else {}
    typer.echo(
        "model-optimization-result "
        f"accepted={accepted} current_run_id={outer.get('current_run_id')} "
        f"candidate_run_id={outer.get('candidate_run_id')} "
        f"current_opening_gate_p10={_metric(current, 'opening_gate_precision_at_10')} "
        f"candidate_opening_gate_p10={_metric(candidate, 'opening_gate_precision_at_10')} "
        f"delta_opening_gate_p10={_metric(delta_values, 'opening_gate_precision_at_10')} "
        f"current_p10={_metric(current, 'precision_at_10')} "
        f"candidate_p10={_metric(candidate, 'precision_at_10')} "
        f"delta_p10={_metric(delta_values, 'precision_at_10')} "
        f"current_top50_recall={_metric(current, 'top50_recall')} "
        f"candidate_top50_recall={_metric(candidate, 'top50_recall')} "
        f"delta_top50_recall={_metric(delta_values, 'top50_recall')} "
        f"current_ndcg50={_metric(current, 'ndcg_at_50')} "
        f"candidate_ndcg50={_metric(candidate, 'ndcg_at_50')} "
        f"delta_ndcg50={_metric(delta_values, 'ndcg_at_50')} "
        f"delta_ineligible_sealed_top10="
        f"{_metric(delta_values, 'ineligible_sealed_top10_ratio')} "
        f"delta_growth_top50_recall="
        f"{_metric(delta_values, 'growth_board_top50_recall')} "
        f"bootstrap_lower_bound={_metric(promotion, 'bootstrap_lower_bound')} "
        f"reasons={reason_text or 'none'}"
    )


def _nested_model(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    model = value.get("model")
    return model if isinstance(model, dict) else {}


def echo_observation_result(operation: str, result: dict[str, object]) -> None:
    """Display a research result without exposing internal model data."""
    fields = " ".join(
        f"{name}={result[name]}"
        for name in (
            "status",
            "observation_id",
            "signal_date",
            "reason",
            "window_days",
            "paired_days",
            "decision",
            "path",
        )
        if name in result
    )
    typer.echo(f"model-observe-{operation} {fields}")


def echo_research_result(output: Path | None = None, error: Exception | None = None) -> None:
    """Display short-holding completion or a redacted failure type."""
    if error is not None:
        typer.echo(f"short-holding status=failed error_type={type(error).__name__}", err=True)
        return
    typer.echo(f"short-holding status=succeeded output={output}")


def echo_swing_build_result(result: SwingDatasetBuildResult) -> None:
    """Print a stable short-swing dataset summary."""
    completed = (
        result.completed_signal_date.isoformat()
        if result.completed_signal_date is not None
        else "none"
    )
    typer.echo(
        f"swing-build status=succeeded mode={result.mode} generation_id={result.generation_id} "
        f"features_rows={result.features_rows} labels_rows={result.labels_rows} "
        f"completed_signal_date={completed}"
    )


def echo_swing_prediction_result(result: SwingPredictionResult) -> None:
    """Print a stable short-swing prediction summary."""
    typer.echo(
        f"swing-predict status={result.status} signal_date={result.signal_date.isoformat()} "
        f"candidates={result.candidate_count} output={result.output_path} "
        f"decision={result.decision_path}"
    )


def echo_swing_research_result(result: SwingResearchResult) -> None:
    """Print a stable short-swing research summary."""
    typer.echo(
        f"swing-research status={result.status} experiment_id={result.experiment_id} "
        f"trials={result.trial_count} candidates={result.candidate_count} "
        f"decision={result.decision} output={result.output_path}"
    )


def echo_swing_failure(action: str, error: Exception) -> None:
    """Print a redacted short-swing failure."""
    message = f"swing-{action} status=failed error_type={type(error).__name__}"
    if isinstance(error, SwingDatasetBuildError):
        message += f" stage={error.stage}"
        if error.__cause__ is not None:
            message += f" cause_type={type(error.__cause__).__name__}"
            detail = " ".join(str(error.__cause__).split())[:300]
            if detail:
                message += f" reason={detail}"
    typer.echo(message, err=True)
