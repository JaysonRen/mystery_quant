"""Raw-only synchronization orchestration and public endpoint API."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from time import sleep
from zoneinfo import ZoneInfo

import pandas as pd

from mystery_quant.config import Settings
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_ROWS_OBSERVED,
    SCOPE_ALL,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_ADJ_FACTOR_PAGE_SIZE,
    STOCK_BASIC_DATASET,
    STOCK_BASIC_PAGE_SIZE,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_BASIC_PAGE_SIZE,
    STOCK_DAILY_DATASET,
    STOCK_DAILY_PAGE_SIZE,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_FACTOR_PRO_PAGE_SIZE,
    STOCK_LIMIT_DATASET,
    STOCK_LIMIT_PAGE_SIZE,
    STOCK_ST_DATASET,
    STOCK_ST_PAGE_SIZE,
    STOCK_SUSPEND_DATASET,
    STOCK_SUSPEND_PAGE_SIZE,
    SYNC_CHECKPOINT_DATASET,
)
from mystery_quant.data.exceptions import DataError, SyncError
from mystery_quant.data.fetcher import DateRequest, StockBasicRequest, TushareFetcher
from mystery_quant.data.pagination import (
    DateEndpoint,
    ProgressCallback,
    RawSyncResult,
    SnapshotEndpoint,
    SyncProgress,
    _add_partition,
    _CheckpointState,
    _emit_progress,
    _empty_checkpoint,
    _error_type,
    _observed_date,
    _PageRunner,
    _PartitionResult,
    _read_checkpoint,
    _record_completed,
    _request_interval_for,
    _resume_position,
    _RunTotals,
    _success_result,
    _validate_range,
)
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import (
    DuckDBStorage,
    transaction,
    write_checkpoint,
)
from mystery_quant.data.sync_audit import SyncRunAudit, SyncRunStats
from mystery_quant.utils.trading_calendar import latest_available_trading_date

STOCK_BASIC_LIST_STATUSES = ("L", "D", "P")

__all__ = (
    "PreflightCallback",
    "ProgressCallback",
    "RawHistoryResult",
    "RawLatestPlan",
    "RawLatestResult",
    "RawPreflightError",
    "RawPreflightResult",
    "SyncProgress",
)


@dataclass(frozen=True)
class RawPreflightResult:
    """Supplier-redacted result for one raw interface probe."""

    dataset: str
    status: str
    rows: int
    error_type: str | None = None


PreflightCallback = Callable[[RawPreflightResult], None]


class RawPreflightError(DataError):
    """At least one raw interface failed its non-writing preflight probe."""

    def __init__(self, failed_datasets: tuple[str, ...]) -> None:
        """Initialize an error listing datasets that failed preflight.

        Args:
            failed_datasets: Dataset identifiers whose non-writing probes failed.

        """
        super().__init__("raw interface preflight failed")
        self.failed_datasets = failed_datasets


def _emit_progress_state(
    callback: ProgressCallback | None,
    endpoint: DateEndpoint | SnapshotEndpoint,
    partition_date: date,
    observation_status: str,
    completed: int,
    total: int,
    checkpoint_date: date | None,
    checkpoint_cursor: str | None,
) -> None:
    if callback is None:
        return
    callback(
        SyncProgress(
            endpoint.dataset,
            partition_date,
            observation_status,
            completed,
            total,
            0,
            0,
            0,
            checkpoint_date,
            checkpoint_cursor,
        )
    )


class RawSynchronizer:
    """Synchronize raw endpoints with checkpoint-aware short transactions."""

    def __init__(
        self,
        storage: DuckDBStorage,
        settings: Settings,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        """Initialize synchronization helpers for one storage and settings pair.

        Args:
            storage: Raw-only storage used for checkpoints and writes.
            settings: Runtime settings controlling dates, retries, and request pacing.
            progress_callback: Optional callback receiving per-partition progress.

        """
        self.storage = storage
        self.settings = settings
        self.progress_callback = progress_callback
        self._pages = _PageRunner(storage, settings, self._now)
        self._audit = SyncRunAudit(storage, self._now)

    def sync_date_endpoint(
        self,
        endpoint: DateEndpoint,
        start_date: date,
        end_date: date,
        *,
        resume: bool = True,
    ) -> RawSyncResult:
        """Synchronize every natural day in an inclusive date range."""
        _validate_range(start_date, end_date)
        total = (end_date - start_date).days + 1
        state, position = self._prepare(endpoint.dataset, start_date, end_date, resume)
        if position is None:
            result = _record_completed(
                self.storage, endpoint.dataset, start_date, end_date, state, self._now
            )
            _emit_progress_state(
                self.progress_callback,
                endpoint,
                end_date,
                "completed",
                total,
                total,
                state.last_date,
                state.cursor,
            )
            return result
        completed_before = max((position[0] - start_date).days, 0)
        _emit_progress_state(
            self.progress_callback,
            endpoint,
            position[0],
            "pending",
            completed_before,
            total,
            state.last_date,
            state.cursor,
        )
        run_id, started_at = self._start_run(endpoint.dataset, start_date, end_date)
        return self._run_range(
            endpoint,
            start_date,
            end_date,
            position,
            run_id,
            started_at,
            completed_before,
        )

    def sync_snapshot(
        self,
        endpoint: SnapshotEndpoint,
        snapshot_date: date,
        *,
        resume: bool = True,
        refresh: bool = False,
    ) -> RawSyncResult:
        """Synchronize one stock-basic snapshot with checkpoint resume."""
        state, cursor = self._prepare_snapshot(endpoint.dataset, snapshot_date, resume, refresh)
        if cursor is None:
            result = _record_completed(
                self.storage, endpoint.dataset, snapshot_date, snapshot_date, state, self._now
            )
            _emit_progress_state(
                self.progress_callback,
                endpoint,
                snapshot_date,
                "completed",
                1,
                1,
                state.last_date,
                state.cursor,
            )
            return result
        _emit_progress_state(
            self.progress_callback,
            endpoint,
            snapshot_date,
            "pending",
            0,
            1,
            state.last_date,
            state.cursor,
        )
        run_id, started_at = self._start_run(endpoint.dataset, snapshot_date, snapshot_date)
        partition = self._pages.sync_segments(
            endpoint.dataset,
            snapshot_date,
            cursor,
            run_id,
            endpoint.page_size,
            STOCK_BASIC_LIST_STATUSES,
            lambda list_status, offset: endpoint.fetch_page(
                StockBasicRequest(snapshot_date, list_status, offset, endpoint.page_size)
            ),
        )
        return self._finish_snapshot(endpoint, snapshot_date, run_id, started_at, partition)

    def sync_date_partitions(
        self,
        endpoint: DateEndpoint,
        partition_dates: tuple[date, ...],
        requested_end: date,
        *,
        resume: bool = True,
    ) -> RawSyncResult:
        """Synchronize only unconfirmed trading-day partitions for one endpoint."""
        ordered_dates = tuple(sorted(set(partition_dates)))
        state, _ = self._prepare(endpoint.dataset, requested_end, requested_end, resume)
        if not ordered_dates:
            return _record_completed(
                self.storage, endpoint.dataset, requested_end, requested_end, state, self._now
            )

        start_date, end_date = ordered_dates[0], ordered_dates[-1]
        run_id, started_at = self._start_run(endpoint.dataset, start_date, end_date)
        totals = _RunTotals()
        for partition_date in ordered_dates:
            offset = _partition_offset(state, partition_date)
            failure = self._process_partition(
                endpoint,
                partition_date,
                offset,
                start_date,
                end_date,
                run_id,
                started_at,
                totals,
                len(ordered_dates),
                0,
            )
            if failure is not None:
                return failure
        self._restore_later_checkpoint(endpoint.dataset, state, end_date)
        self._finish_run(
            run_id,
            endpoint.dataset,
            start_date,
            end_date,
            STATUS_SUCCEEDED,
            totals,
            None,
            started_at,
        )
        return _success_result(endpoint.dataset, run_id, start_date, end_date, totals)

    def _prepare_snapshot(
        self, dataset: str, snapshot_date: date, resume: bool, refresh: bool
    ) -> tuple[_CheckpointState, str | None]:
        self.storage.initialize()
        self._audit.mark_interrupted(dataset)
        state = (
            _read_checkpoint(self.storage, dataset) if resume or refresh else _empty_checkpoint()
        )
        if refresh and not _is_resumable_stock_basic_refresh(state, snapshot_date):
            self._reset_stock_basic_snapshot(snapshot_date)
            state = _empty_checkpoint()
        if state.last_date is None or state.last_date < snapshot_date:
            return state, f"{STOCK_BASIC_LIST_STATUSES[0]}:0"
        if state.last_date > snapshot_date or state.cursor is None:
            return state, None
        return state, state.cursor

    def _reset_stock_basic_snapshot(self, snapshot_date: date) -> None:
        with self.storage.connect() as connection, transaction(connection):
            connection.execute(
                'DELETE FROM "raw"."stock_basic" WHERE snapshot_date = ?',
                [snapshot_date],
            )
            connection.execute(
                f"DELETE FROM {SYNC_CHECKPOINT_DATASET} WHERE dataset = ? AND scope = ?",
                [STOCK_BASIC_DATASET, SCOPE_ALL],
            )

    def _prepare(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        resume: bool,
    ) -> tuple[_CheckpointState, tuple[date, int] | None]:
        self.storage.initialize()
        self._audit.mark_interrupted(dataset)
        state = _read_checkpoint(self.storage, dataset) if resume else _empty_checkpoint()
        return state, _resume_position(state, start_date, end_date)

    def _restore_later_checkpoint(
        self, dataset: str, state: _CheckpointState, completed_end: date
    ) -> None:
        """Keep a newer continuous checkpoint when filling only an old audit gap."""
        if state.last_date is None or state.last_date <= completed_end:
            return
        with self.storage.connect() as connection, transaction(connection):
            write_checkpoint(
                connection,
                (dataset, SCOPE_ALL, state.last_date, state.cursor, state.run_id, self._now()),
            )

    def _finish_snapshot(
        self,
        endpoint: SnapshotEndpoint,
        snapshot_date: date,
        run_id: str,
        started_at: datetime,
        partition: _PartitionResult,
    ) -> RawSyncResult:
        status = STATUS_FAILED if partition.error is not None else STATUS_SUCCEEDED
        observed = _observed_date(snapshot_date, partition.rows_received)
        totals = _RunTotals(
            rows_received=partition.rows_received,
            rows_filtered=partition.rows_filtered,
            rows_written=partition.rows_written,
            partitions=1,
            observed_start=observed,
            observed_end=observed,
        )
        self._finish_run_safely(
            run_id,
            endpoint.dataset,
            snapshot_date,
            snapshot_date,
            status,
            totals,
            _error_type(partition.error),
            started_at,
        )
        _emit_progress(self.progress_callback, endpoint, partition, snapshot_date, 1, 1, totals)
        return RawSyncResult(
            endpoint.dataset,
            run_id,
            status,
            snapshot_date,
            snapshot_date,
            partition.rows_received,
            partition.rows_filtered,
            partition.rows_written,
            1,
            observed,
            observed,
            _error_type(partition.error),
            snapshot_date if partition.error is not None else None,
        )

    def _run_range(
        self,
        endpoint: DateEndpoint,
        start_date: date,
        end_date: date,
        position: tuple[date, int],
        run_id: str,
        started_at: datetime,
        completed_before: int,
    ) -> RawSyncResult:
        totals = _RunTotals()
        current, offset = position
        total = (end_date - start_date).days + 1
        while current <= end_date:
            failure = self._process_partition(
                endpoint,
                current,
                offset,
                start_date,
                end_date,
                run_id,
                started_at,
                totals,
                total,
                completed_before,
            )
            if failure is not None:
                return failure
            current += timedelta(days=1)
            offset = 0
        self._finish_run(
            run_id,
            endpoint.dataset,
            start_date,
            end_date,
            STATUS_SUCCEEDED,
            totals,
            None,
            started_at,
        )
        return _success_result(endpoint.dataset, run_id, start_date, end_date, totals)

    def _process_partition(
        self,
        endpoint: DateEndpoint,
        partition_date: date,
        offset: int,
        start_date: date,
        end_date: date,
        run_id: str,
        started_at: datetime,
        totals: _RunTotals,
        total: int,
        completed_before: int,
    ) -> RawSyncResult | None:
        partition = self._sync_partition(endpoint, partition_date, offset, run_id)
        _add_partition(totals, partition, partition_date)
        try:
            self._update_running(
                run_id, endpoint.dataset, start_date, end_date, started_at, totals, partition
            )
        except DataError as exc:
            return self._failed_result(
                endpoint.dataset,
                run_id,
                start_date,
                end_date,
                totals,
                exc,
                partition_date,
                started_at,
            )
        _emit_progress(
            self.progress_callback,
            endpoint,
            partition,
            partition_date,
            completed_before + totals.partitions,
            total,
            totals,
        )
        if partition.error is not None:
            return self._failed_result(
                endpoint.dataset,
                run_id,
                start_date,
                end_date,
                totals,
                partition.error,
                partition_date,
                started_at,
            )
        return None

    def _sync_partition(
        self, endpoint: DateEndpoint, partition_date: date, offset: int, run_id: str
    ) -> _PartitionResult:
        return self._pages.sync(
            endpoint.dataset,
            partition_date,
            offset,
            run_id,
            endpoint.page_size,
            endpoint.short_page_is_final,
            endpoint.oversized_page_is_final,
            endpoint.fetch_page,
            lambda page_offset: DateRequest(partition_date, page_offset, endpoint.page_size),
        )

    def _start_run(self, dataset: str, start_date: date, end_date: date) -> tuple[str, datetime]:
        return self._audit.start(dataset, start_date, end_date)

    def _update_running(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        started_at: datetime,
        totals: _RunTotals,
        partition: _PartitionResult,
    ) -> None:
        if (
            partition.error is None
            and totals.partitions % 100 != 0
            and partition.checkpoint_date != end_date
        ):
            return
        self._audit.update(
            run_id,
            dataset,
            start_date,
            end_date,
            started_at,
            SyncRunStats(
                totals.rows_received,
                totals.rows_written,
                totals.observed_start,
                totals.observed_end,
            ),
        )

    def _finish_run_safely(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        status: str,
        totals: _RunTotals,
        error_type: str | None,
        started_at: datetime,
    ) -> None:
        with suppress(DataError):
            self._finish_run(
                run_id, dataset, start_date, end_date, status, totals, error_type, started_at
            )

    def _finish_run(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        status: str,
        totals: _RunTotals,
        error_type: str | None,
        started_at: datetime,
    ) -> None:
        self._audit.finish(
            run_id,
            dataset,
            start_date,
            end_date,
            status,
            SyncRunStats(
                totals.rows_received,
                totals.rows_written,
                totals.observed_start,
                totals.observed_end,
            ),
            error_type,
            started_at,
        )

    def _failed_result(
        self,
        dataset: str,
        run_id: str,
        start_date: date,
        end_date: date,
        totals: _RunTotals,
        error: DataError,
        failed_date: date,
        started_at: datetime,
    ) -> RawSyncResult:
        error_type = _error_type(error)
        self._finish_run_safely(
            run_id,
            dataset,
            start_date,
            end_date,
            STATUS_FAILED,
            totals,
            error_type,
            started_at,
        )
        return RawSyncResult(
            dataset,
            run_id,
            STATUS_FAILED,
            start_date,
            end_date,
            totals.rows_received,
            totals.rows_filtered,
            totals.rows_written,
            totals.partitions,
            totals.observed_start,
            totals.observed_end,
            error_type,
            failed_date,
        )

    def _now(self) -> datetime:
        return datetime.now(ZoneInfo(self.settings.timezone))


@dataclass(frozen=True)
class RawHistoryResult:
    """Summary of all raw-only interface runs."""

    status: str
    results: tuple[RawSyncResult, ...]

    @property
    def failed_datasets(self) -> tuple[str, ...]:
        """Return datasets with an explicitly failed run."""
        return tuple(result.dataset for result in self.results if result.status == STATUS_FAILED)


@dataclass(frozen=True)
class RawLatestPlan:
    """The latest trading date and missing partitions selected for one daily run."""

    target_date: date
    missing_partitions: tuple[tuple[str, tuple[date, ...]], ...]

    @property
    def missing_count(self) -> int:
        """Return the total number of date partitions that require a supplier request."""
        return sum(len(partitions) for _, partitions in self.missing_partitions)


@dataclass(frozen=True)
class RawLatestResult:
    """Summary for the regular latest-date raw synchronization entrypoint."""

    status: str
    plan: RawLatestPlan
    results: tuple[RawSyncResult, ...]

    @property
    def failed_datasets(self) -> tuple[str, ...]:
        """Return datasets with an explicitly failed run."""
        return tuple(result.dataset for result in self.results if result.status == STATUS_FAILED)


class RawHistorySynchronizer:
    """Execute the fixed raw-only endpoint sequence."""

    def __init__(
        self,
        synchronizer: RawSynchronizer,
        fetcher: TushareFetcher,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self.synchronizer = synchronizer
        self.fetcher = fetcher
        if progress_callback is not None:
            self.synchronizer.progress_callback = progress_callback

    @classmethod
    def from_settings(
        cls, settings: Settings, progress_callback: ProgressCallback | None = None
    ) -> RawHistorySynchronizer:
        """Create a raw history synchronizer from resolved settings."""
        storage = DuckDBStorage.from_settings(settings)
        fetcher = TushareFetcher.from_settings(settings)
        return cls(RawSynchronizer(storage, settings, progress_callback), fetcher)

    def sync_all(
        self,
        start_date: date,
        end_date: date,
        *,
        resume: bool = True,
        refresh_stock_basic: bool = False,
        preflight: bool = True,
        progress_callback: ProgressCallback | None = None,
        preflight_callback: PreflightCallback | None = None,
    ) -> RawHistoryResult:
        """Synchronize stock-basic and all date endpoints in fixed order."""
        _validate_range(start_date, end_date)
        snapshot_date = self._snapshot_date(end_date)
        if progress_callback is not None:
            self.synchronizer.progress_callback = progress_callback
        if preflight:
            probes = self.preflight(
                start_date,
                end_date,
                resume=resume,
                snapshot_date=snapshot_date,
                callback=preflight_callback,
            )
            failed_datasets = tuple(probe.dataset for probe in probes if probe.status == "failed")
            if failed_datasets:
                raise RawPreflightError(failed_datasets)
        snapshot = self.synchronizer.sync_snapshot(
            SnapshotEndpoint(
                STOCK_BASIC_DATASET,
                STOCK_BASIC_PAGE_SIZE,
                self.fetcher.fetch_stock_basic,
            ),
            snapshot_date,
            resume=resume,
            refresh=refresh_stock_basic,
        )
        results = [snapshot]
        for endpoint in build_date_endpoints(self.fetcher):
            result = self.synchronizer.sync_date_endpoint(
                endpoint, start_date, end_date, resume=resume
            )
            results.append(result)
        status = (
            STATUS_FAILED
            if any(item.status == STATUS_FAILED for item in results)
            else STATUS_SUCCEEDED
        )
        return RawHistoryResult(status, tuple(results))

    def sync_latest(
        self,
        *,
        resume: bool = True,
        preflight: bool = True,
        preflight_callback: PreflightCallback | None = None,
        plan_callback: Callable[[RawLatestPlan], None] | None = None,
        as_of_date: date | None = None,
        as_of_time: datetime | None = None,
    ) -> RawLatestResult:
        """Synchronize unconfirmed partitions through the latest published trading day."""
        current_time = self._resolve_current_time(as_of_date, as_of_time)
        trading_dates = self.fetcher.fetch_open_trade_dates(
            self.synchronizer.settings.initial_backfill_date,
            current_time.astimezone(ZoneInfo("Asia/Shanghai")).date(),
        )
        configured_end = self.synchronizer.settings.final_backfill_date
        target_date = configured_end or latest_available_trading_date(trading_dates, current_time)
        target_dates = tuple(value for value in trading_dates if value <= target_date)
        if not target_dates:
            raise ValueError("no trading dates are available through the target date")
        plan = self._build_latest_plan(target_dates, target_date)
        if plan_callback is not None:
            plan_callback(plan)
        if preflight:
            probes = self.preflight(
                self.synchronizer.settings.initial_backfill_date,
                plan.target_date,
                resume=resume,
                snapshot_date=target_date,
                callback=preflight_callback,
            )
            failed_datasets = tuple(probe.dataset for probe in probes if probe.status == "failed")
            if failed_datasets:
                raise RawPreflightError(failed_datasets)

        snapshot = self.synchronizer.sync_snapshot(
            SnapshotEndpoint(
                STOCK_BASIC_DATASET,
                STOCK_BASIC_PAGE_SIZE,
                self.fetcher.fetch_stock_basic,
            ),
            target_date,
            resume=resume,
        )
        results = [snapshot]
        missing_by_dataset = dict(plan.missing_partitions)
        for endpoint in build_date_endpoints(self.fetcher):
            results.append(
                self.synchronizer.sync_date_partitions(
                    endpoint,
                    missing_by_dataset[endpoint.dataset],
                    plan.target_date,
                    resume=resume,
                )
            )
        status = (
            STATUS_FAILED
            if any(item.status == STATUS_FAILED for item in results)
            else STATUS_SUCCEEDED
        )
        return RawLatestResult(status, plan, tuple(results))

    def _build_latest_plan(
        self,
        trading_dates: tuple[date, ...],
        target_date: date | None = None,
    ) -> RawLatestPlan:
        missing_partitions = tuple(
            (endpoint.dataset, self._missing_dates(endpoint.dataset, trading_dates))
            for endpoint in build_date_endpoints(self.fetcher)
        )
        return RawLatestPlan(target_date or trading_dates[-1], missing_partitions)

    def _resolve_current_time(
        self,
        as_of_date: date | None,
        as_of_time: datetime | None,
    ) -> datetime:
        if as_of_date is not None and as_of_time is not None:
            raise ValueError("as_of_date and as_of_time cannot both be provided")
        if as_of_time is not None:
            if as_of_time.tzinfo is None or as_of_time.utcoffset() is None:
                raise ValueError("current time must be timezone-aware")
            return as_of_time
        if as_of_date is not None:
            return datetime.combine(
                as_of_date,
                time.max,
                tzinfo=ZoneInfo("Asia/Shanghai"),
            )
        return self.synchronizer._now()

    def _missing_dates(self, dataset: str, trading_dates: tuple[date, ...]) -> tuple[date, ...]:
        self.synchronizer.storage.initialize()
        with self.synchronizer.storage.connect(read_only=True) as connection:
            rows = connection.execute(
                "SELECT partition_date FROM ("
                "SELECT partition_date, observation_status, ROW_NUMBER() OVER ("
                "PARTITION BY dataset, partition_date "
                "ORDER BY observed_at DESC NULLS LAST, run_id DESC) AS row_number "
                f"FROM {DATASET_PARTITION_OBSERVATION_DATASET} WHERE dataset = ?"
                ") WHERE row_number = 1 AND observation_status IN (?, ?)",
                [dataset, OBSERVATION_ROWS_OBSERVED, OBSERVATION_EMPTY_CONFIRMED],
            ).fetchall()
        completed_dates = {row[0] for row in rows}
        return tuple(value for value in trading_dates if value not in completed_dates)

    def preflight(
        self,
        start_date: date,
        end_date: date,
        *,
        resume: bool = True,
        snapshot_date: date | None = None,
        callback: PreflightCallback | None = None,
    ) -> tuple[RawPreflightResult, ...]:
        """Probe each raw interface once without writing storage state.

        Args:
            start_date: First historical date used to choose a probe position.
            end_date: Last historical date used to choose a probe position.
            resume: Whether the existing checkpoint chooses the probe position.
            snapshot_date: Resolved stock-basic snapshot date, if different from
                the requested date range end.
            callback: Optional callback for redacted per-interface results.

        Returns:
            One result for the stock snapshot and each date endpoint.

        Raises:
            DataError: If the local checkpoint cannot be read.

        """
        _validate_range(start_date, end_date)
        effective_snapshot_date = snapshot_date
        if effective_snapshot_date is None:
            effective_snapshot_date = self.synchronizer.settings.final_backfill_date
        if effective_snapshot_date is None:
            effective_snapshot_date = end_date
        snapshot = SnapshotEndpoint(
            STOCK_BASIC_DATASET,
            STOCK_BASIC_PAGE_SIZE,
            self.fetcher.fetch_stock_basic,
        )
        results: list[RawPreflightResult] = []
        snapshot_rows = 0
        snapshot_error_type: str | None = None
        for list_status in STOCK_BASIC_LIST_STATUSES:
            try:
                frame = snapshot.fetch_page(
                    StockBasicRequest(
                        effective_snapshot_date,
                        list_status,
                        0,
                        snapshot.page_size,
                    )
                )
                _validate_preflight_frame(snapshot.dataset, frame)
                snapshot_rows += len(frame.index)
            except DataError as exc:
                snapshot_error_type = snapshot_error_type or _error_type(exc)
            finally:
                interval = _request_interval_for(
                    snapshot.dataset, self.synchronizer.settings.request_interval_seconds
                )
                if interval > 0:
                    sleep(interval)
        snapshot_result = RawPreflightResult(
            snapshot.dataset,
            "failed" if snapshot_error_type is not None else "passed",
            snapshot_rows,
            snapshot_error_type,
        )
        results.append(snapshot_result)
        if callback is not None:
            callback(snapshot_result)

        probes: list[tuple[str, Callable[[], pd.DataFrame]]] = []
        for endpoint in build_date_endpoints(self.fetcher):
            probe_date, probe_offset = self._probe_position(
                endpoint.dataset, start_date, end_date, resume
            )
            probes.append(
                (
                    endpoint.dataset,
                    partial(
                        endpoint.fetch_page,
                        DateRequest(probe_date, probe_offset, endpoint.page_size),
                    ),
                )
            )

        for dataset, fetch in probes:
            try:
                frame = fetch()
                _validate_preflight_frame(dataset, frame)
                result = RawPreflightResult(dataset, "passed", len(frame.index))
            except DataError as exc:
                result = RawPreflightResult(dataset, "failed", 0, _error_type(exc))
            finally:
                interval = _request_interval_for(
                    dataset, self.synchronizer.settings.request_interval_seconds
                )
                if interval > 0:
                    sleep(interval)
            results.append(result)
            if callback is not None:
                callback(result)
        return tuple(results)

    def _snapshot_date(self, end_date: date) -> date:
        configured = self.synchronizer.settings.final_backfill_date
        return configured if configured is not None else end_date

    def _probe_position(
        self, dataset: str, start_date: date, end_date: date, resume: bool
    ) -> tuple[date, int]:
        if not resume or not self.synchronizer.storage.exists:
            return start_date, 0
        state = _read_checkpoint(self.synchronizer.storage, dataset)
        position = _resume_position(state, start_date, end_date)
        return position if position is not None else (end_date, 0)


def _is_resumable_stock_basic_refresh(state: _CheckpointState, snapshot_date: date) -> bool:
    if state.last_date != snapshot_date or state.cursor is None:
        return False
    try:
        list_status, raw_offset = state.cursor.split(":", maxsplit=1)
        offset = int(raw_offset)
    except ValueError:
        return False
    return list_status in STOCK_BASIC_LIST_STATUSES and offset >= 0


def _partition_offset(state: _CheckpointState, partition_date: date) -> int:
    """Resume only when the checkpoint belongs to the partition being retried."""
    if state.last_date != partition_date or state.cursor is None:
        return 0
    try:
        offset = int(state.cursor)
    except ValueError as exc:
        raise DataError("sync checkpoint cursor is invalid") from exc
    if offset < 0:
        raise DataError("sync checkpoint cursor is invalid")
    return offset


def _validate_preflight_frame(dataset: str, frame: object) -> None:
    """Validate the normalized probe frame without applying business filters."""
    if not isinstance(frame, pd.DataFrame):
        raise SyncError("provider response type is invalid", provider_error_category="provider")
    expected = get_table_schema(dataset).column_names
    if tuple(str(column) for column in frame.columns) != expected:
        raise SyncError("provider response columns are invalid", provider_error_category="provider")


def build_date_endpoints(fetcher: TushareFetcher) -> tuple[DateEndpoint, ...]:
    """Return the fixed endpoint order and supplier page sizes."""
    return (
        *(
            DateEndpoint(*spec)
            for spec in (
                (STOCK_DAILY_DATASET, STOCK_DAILY_PAGE_SIZE, fetcher.fetch_daily),
                (STOCK_DAILY_BASIC_DATASET, STOCK_DAILY_BASIC_PAGE_SIZE, fetcher.fetch_daily_basic),
                (STOCK_ADJ_FACTOR_DATASET, STOCK_ADJ_FACTOR_PAGE_SIZE, fetcher.fetch_adj_factor),
                (STOCK_ST_DATASET, STOCK_ST_PAGE_SIZE, fetcher.fetch_stock_st),
                (STOCK_SUSPEND_DATASET, STOCK_SUSPEND_PAGE_SIZE, fetcher.fetch_suspend),
                (
                    STOCK_LIMIT_DATASET,
                    STOCK_LIMIT_PAGE_SIZE,
                    fetcher.fetch_limit,
                    True,
                    True,
                ),
                (STOCK_FACTOR_PRO_DATASET, STOCK_FACTOR_PRO_PAGE_SIZE, fetcher.fetch_factor_pro),
            )
        ),
    )
