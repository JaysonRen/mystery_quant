"""One-shot platform workflow for the currently implemented daily stages."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Literal
from zoneinfo import ZoneInfo

from mystery_quant.config import Settings
from mystery_quant.constants import STATUS_SUCCEEDED
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.raw_sync import (
    PreflightCallback,
    ProgressCallback,
    RawHistorySynchronizer,
    RawLatestPlan,
    RawSynchronizer,
)
from mystery_quant.data.rebuild import RawDatabaseRebuilder
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.utils.trading_calendar import latest_available_trading_date

PlatformDataMode = Literal["initialized", "incremental"]
PlanCallback = Callable[[RawLatestPlan], None]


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


class DailyPlatformWorkflow:
    """Run the data stage once, choosing safe initialization or incremental sync."""

    def __init__(
        self,
        settings: Settings,
        *,
        fetcher: TushareFetcher | None = None,
        storage: DuckDBStorage | None = None,
        progress_callback: ProgressCallback | None = None,
        today: Callable[[], date] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage or DuckDBStorage.from_settings(settings)
        self._fetcher = fetcher
        self.progress_callback = progress_callback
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
        """Execute only the platform data stage for the current local date.

        Args:
            preflight: Probe each raw interface before writing business data.
            preflight_callback: Optional renderer for supplier-redacted probe results.
            plan_callback: Optional renderer for an incremental synchronization plan.

        Returns:
            Initialization or incremental synchronization outcome.

        Raises:
            DataError: If schema validation, supplier access, or synchronization fails.
            ValueError: If the configured historical range is invalid.
        """
        current_time = self._now()
        if current_time.tzinfo is None or current_time.utcoffset() is None:
            raise ValueError("current time must be timezone-aware")
        run_date = current_time.astimezone(ZoneInfo("Asia/Shanghai")).date()
        if self.storage.has_raw_sync_state():
            return self._run_incremental(
                run_date,
                current_time,
                preflight=preflight,
                preflight_callback=preflight_callback,
                plan_callback=plan_callback,
            )
        return self._run_initialization(
            run_date,
            current_time,
            preflight=preflight,
            preflight_callback=preflight_callback,
        )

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
