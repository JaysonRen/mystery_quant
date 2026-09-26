"""One-shot workflow for the currently implemented daily platform stages."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from mystery_quant.config import Settings
from mystery_quant.constants import STATUS_SUCCEEDED
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.raw_sync import (
    PreflightCallback,
    ProgressCallback,
    RawHistorySynchronizer,
    RawLatestPlan,
    RawSynchronizer,
)
from mystery_quant.data.rebuild import RawDatabaseRebuilder
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.workflow import DatasetBuildResult, DatasetMode, LimitUpDatasetWorkflow
from mystery_quant.model.contract import ModelMode, ModelPredictionResult, ModelTrainResult
from mystery_quant.model.workflow import LimitUpModelPredictor, LimitUpModelTrainer
from mystery_quant.utils.trading_calendar import latest_available_trading_date

PlatformDataMode = Literal["initialized", "incremental", "disabled"]
PlanCallback = Callable[[RawLatestPlan], None]
ModelProgressCallback = Callable[[str], None]


class DatasetWorkflow(Protocol):
    """Minimal dataset interface used by the platform orchestrator."""

    def build(self, *, fresh: bool = False) -> DatasetBuildResult:
        """Build or incrementally update the platform CSV artifacts."""


class ModelTrainerWorkflow(Protocol):
    """Minimal training interface used by the platform orchestrator."""

    def train(self, *, show_progress: bool = True) -> ModelTrainResult:
        """Train or reuse the current model without optimization."""


class ModelPredictorWorkflow(Protocol):
    """Minimal prediction interface used by the platform orchestrator."""

    def predict(self) -> ModelPredictionResult:
        """Generate the close-time candidate list."""


@dataclass(frozen=True)
class PlatformRunResult:
    """Machine-readable outcome of the implemented platform stages."""

    status: str
    run_date: date
    data_mode: PlatformDataMode
    target_date: date
    missing_partitions: int | None = None
    failed_datasets: tuple[str, ...] = ()
    error_type: str | None = None
    dataset_mode: DatasetMode | None = None
    model_mode: ModelMode | None = None
    model_run_id: str | None = None
    prediction_candidates: int | None = None
    model_validation: Mapping[str, object] | None = None
    failed_stage: Literal["data", "dataset", "model"] | None = None
    disabled_modules: tuple[str, ...] = ()


class PlatformWorkflowError(DataError):
    """Identify the failed platform stage while keeping its details private."""

    def __init__(
        self,
        stage: Literal["dataset", "model"],
        result: PlatformRunResult,
    ) -> None:
        """Create an error containing the failed stage and partial result.

        Args:
            stage: Platform stage that failed.
            result: Aggregate result available before the failure.

        """
        super().__init__(f"platform {stage} stage failed")
        self.stage = stage
        self.result = replace(result, failed_stage=stage)


class DailyPlatformWorkflow:
    """Run the implemented data, dataset, and model stages once in order."""

    def __init__(
        self,
        settings: Settings,
        *,
        fetcher: TushareFetcher | None = None,
        storage: DuckDBStorage | None = None,
        progress_callback: ProgressCallback | None = None,
        dataset_workflow: DatasetWorkflow | None = None,
        trainer: ModelTrainerWorkflow | None = None,
        predictor: ModelPredictorWorkflow | None = None,
        model_progress_callback: ModelProgressCallback | None = None,
        show_progress: bool = True,
        today: Callable[[], date] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Configure the ordered platform stages and optional test seams.

        Args:
            settings: Runtime configuration for all platform stages.
            fetcher: Optional provider fetcher, primarily for dependency injection.
            storage: Optional raw database storage boundary.
            progress_callback: Optional raw synchronization progress renderer.
            dataset_workflow: Optional dataset workflow implementation.
            trainer: Optional model trainer implementation.
            predictor: Optional model predictor implementation.
            model_progress_callback: Optional model progress renderer.
            show_progress: Whether dataset and model workflows should render progress.
            today: Optional date-only clock for compatibility with older callers.
            now: Optional aware datetime clock used for date-boundary tests.

        Raises:
            ValueError: If both clock injection arguments are provided.

        """
        self.settings = settings
        self.storage = storage or DuckDBStorage.from_settings(settings)
        self._fetcher = fetcher
        self.progress_callback = progress_callback
        self._dataset_workflow = dataset_workflow
        self._trainer = trainer
        self._predictor = predictor
        self.model_progress_callback = model_progress_callback
        self.show_progress = show_progress
        if today is not None and now is not None:
            raise ValueError("today and now cannot both be provided")
        if now is not None:
            self._now = now
        elif today is not None:
            self._now = lambda: datetime.combine(
                today(),
                time.max,
                tzinfo=ZoneInfo("Asia/Shanghai"),
            )
        else:
            self._now = lambda: datetime.now(ZoneInfo("Asia/Shanghai"))

    def run(
        self,
        *,
        preflight: bool = True,
        preflight_callback: PreflightCallback | None = None,
        plan_callback: PlanCallback | None = None,
    ) -> PlatformRunResult:
        """Execute the data, dataset, and model stages for the current local date.

        Args:
            preflight: Probe each raw interface before writing business data.
            preflight_callback: Optional renderer for supplier-redacted probe results.
            plan_callback: Optional renderer for an incremental synchronization plan.

        Returns:
            Aggregate outcome for every completed platform stage.

        Raises:
            DataError: If schema validation, supplier access, or synchronization fails.
            ValueError: If the configured historical range is invalid.

        """
        current_time = self._now()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise ValueError("current time must be timezone-aware")
        run_date = current_time.astimezone(ZoneInfo("Asia/Shanghai")).date()
        modules = self.settings.platform_modules
        disabled_modules = tuple(
            module.name
            for module in (modules.database, modules.dataset, modules.model)
            if not module.enabled
        )
        if not self.settings.platform_modules.database.enabled:
            data_result = PlatformRunResult(
                STATUS_SUCCEEDED,
                run_date,
                "disabled",
                self.settings.final_backfill_date or run_date,
            )
        elif self.storage.has_raw_sync_state():
            data_result = self._run_incremental(
                run_date,
                current_time,
                preflight=preflight,
                preflight_callback=preflight_callback,
                plan_callback=plan_callback,
            )
        else:
            data_result = self._run_initialization(
                run_date,
                current_time,
                preflight=preflight,
                preflight_callback=preflight_callback,
            )
        if data_result.status != STATUS_SUCCEEDED:
            return replace(data_result, failed_stage="data", disabled_modules=disabled_modules)
        return self._run_downstream(replace(data_result, disabled_modules=disabled_modules))

    def _run_downstream(self, data_result: PlatformRunResult) -> PlatformRunResult:
        with_dataset = data_result
        if self.settings.platform_modules.dataset.enabled:
            try:
                dataset = self._get_dataset_workflow().build()
            except (DataError, OSError, ValueError) as exc:
                raise PlatformWorkflowError("dataset", data_result) from exc
            target_date = data_result.target_date
            if data_result.data_mode == "disabled" and dataset.latest_daily_date is not None:
                target_date = dataset.latest_daily_date
            with_dataset = replace(data_result, dataset_mode=dataset.mode, target_date=target_date)
        if not self.settings.platform_modules.model.enabled:
            return with_dataset
        try:
            if with_dataset.target_date == with_dataset.run_date:
                prediction = self._get_predictor().predict()
                return replace(
                    with_dataset,
                    model_mode=prediction.mode,
                    model_run_id=prediction.run_id,
                    prediction_candidates=prediction.candidates,
                )
            training = self._get_trainer().train(show_progress=self.show_progress)
        except (DataError, OSError, ValueError) as exc:
            raise PlatformWorkflowError("model", with_dataset) from exc
        return replace(
            with_dataset,
            model_mode=training.mode,
            model_run_id=training.run_id,
            model_validation=training.validation,
        )

    def _get_dataset_workflow(self) -> DatasetWorkflow:
        if self._dataset_workflow is None:
            self._dataset_workflow = LimitUpDatasetWorkflow(
                DuckDBRepository(self.storage),
                self.settings,
                show_progress=self.show_progress,
            )
        return self._dataset_workflow

    def _get_trainer(self) -> ModelTrainerWorkflow:
        if self._trainer is None:
            self._trainer = LimitUpModelTrainer(
                self.settings,
                progress_callback=self.model_progress_callback,
            )
        return self._trainer

    def _get_predictor(self) -> ModelPredictorWorkflow:
        if self._predictor is None:
            self._predictor = LimitUpModelPredictor(self.settings)
        return self._predictor

    def _run_initialization(
        self,
        run_date: date,
        current_time: datetime,
        *,
        preflight: bool,
        preflight_callback: PreflightCallback | None,
    ) -> PlatformRunResult:
        fetcher = self._get_fetcher()
        target_date = self.settings.final_backfill_date
        if target_date is None:
            trading_dates = fetcher.fetch_open_trade_dates(
                self.settings.initial_backfill_date,
                run_date,
            )
            target_date = latest_available_trading_date(trading_dates, current_time)
        resolved_settings = self.settings.model_copy(update={"final_backfill_date": target_date})
        result = RawDatabaseRebuilder(resolved_settings).rebuild(
            self.settings.initial_backfill_date,
            target_date,
            fetcher=fetcher,
            progress_callback=self.progress_callback,
            install=True,
            preflight=preflight,
            reuse_existing=False,
            preflight_callback=preflight_callback,
        )
        return PlatformRunResult(
            result.history.status,
            run_date,
            "initialized",
            target_date,
            failed_datasets=result.history.failed_datasets,
            error_type=_first_history_error_type(result.history.results),
        )

    def _run_incremental(
        self,
        run_date: date,
        current_time: datetime,
        *,
        preflight: bool,
        preflight_callback: PreflightCallback | None,
        plan_callback: PlanCallback | None,
    ) -> PlatformRunResult:
        fetcher = self._get_fetcher()
        synchronizer = RawHistorySynchronizer(
            RawSynchronizer(self.storage, self.settings, self.progress_callback),
            fetcher,
        )
        result = synchronizer.sync_latest(
            resume=True,
            preflight=preflight,
            preflight_callback=preflight_callback,
            plan_callback=plan_callback,
            as_of_time=current_time,
        )
        return PlatformRunResult(
            result.status,
            run_date,
            "incremental",
            result.plan.target_date,
            missing_partitions=result.plan.missing_count,
            failed_datasets=result.failed_datasets,
            error_type=_first_history_error_type(result.results),
        )

    def _get_fetcher(self) -> TushareFetcher:
        if self._fetcher is None:
            self._fetcher = TushareFetcher.from_settings(self.settings)
        return self._fetcher


def _first_history_error_type(results: tuple[object, ...]) -> str | None:
    for result in results:
        if getattr(result, "status", STATUS_SUCCEEDED) != STATUS_SUCCEEDED:
            error_type = getattr(result, "error_type", None)
            return str(error_type) if error_type else "interface_failure"
    return None
