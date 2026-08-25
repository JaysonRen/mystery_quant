"""Raw-only synchronization orchestration and public endpoint API."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from mystery_quant.config import Settings
from mystery_quant.constants import (
    STATUS_FAILED,
    STATUS_RUNNING,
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
)
from mystery_quant.data.exceptions import DataError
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
    _mark_interrupted,
    _observed_date,
    _PageRunner,
    _PartitionResult,
    _read_checkpoint,
    _record_completed,
    _resume_position,
    _RunTotals,
    _success_result,
    _validate_range,
)
from mystery_quant.data.storage import DuckDBStorage, transaction, write_sync_run

__all__ = ("ProgressCallback", "SyncProgress")


class RawSynchronizer:
    """Synchronize raw endpoints with checkpoint-aware short transactions."""

    def __init__(
        self,
        storage: DuckDBStorage,
        settings: Settings,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self.storage = storage
        self.settings = settings
        self.progress_callback = progress_callback
        self._pages = _PageRunner(storage, settings, self._now)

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
        state, position = self._prepare(endpoint.dataset, start_date, end_date, resume)
        if position is None:
            return _record_completed(
                self.storage, endpoint.dataset, start_date, end_date, state, self._now
            )
        run_id, started_at = self._start_run(endpoint.dataset, start_date, end_date)
        return self._run_range(endpoint, start_date, end_date, position, run_id, started_at)

    def sync_snapshot(
        self,
        endpoint: SnapshotEndpoint,
        snapshot_date: date,
        *,
        resume: bool = True,
    ) -> RawSyncResult:
        """Synchronize one stock-basic snapshot with checkpoint resume."""
        state, position = self._prepare(endpoint.dataset, snapshot_date, snapshot_date, resume)
        if position is None:
            return _record_completed(
                self.storage, endpoint.dataset, snapshot_date, snapshot_date, state, self._now
            )
        run_id, started_at = self._start_run(endpoint.dataset, snapshot_date, snapshot_date)
        partition = self._pages.sync(
            endpoint.dataset,
            snapshot_date,
            position[1],
            run_id,
            endpoint.page_size,
            endpoint.short_page_is_final,
            endpoint.fetch_page,
            lambda offset: StockBasicRequest(snapshot_date, offset, endpoint.page_size),
        )
        return self._finish_snapshot(endpoint, snapshot_date, run_id, started_at, partition)

    def _prepare(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        resume: bool,
    ) -> tuple[_CheckpointState, tuple[date, int] | None]:
        self.storage.initialize()
        _mark_interrupted(self.storage, dataset, self._now())
        state = _read_checkpoint(self.storage, dataset) if resume else _empty_checkpoint()
        return state, _resume_position(state, start_date, end_date)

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
        totals = _RunTotals(partition.rows_received, partition.rows_written, 1, observed, observed)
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
    ) -> RawSyncResult:
        totals = _RunTotals()
        current, offset = position
        total = (end_date - start_date).days + 1
        while current <= end_date:
            failure = self._process_partition(
                endpoint, current, offset, start_date, end_date, run_id, started_at, totals, total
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
            totals.partitions,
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
            endpoint.fetch_page,
            lambda page_offset: DateRequest(partition_date, page_offset, endpoint.page_size),
        )

    def _start_run(self, dataset: str, start_date: date, end_date: date) -> tuple[str, datetime]:
        run_id = uuid4().hex
        started_at = self._now()
        self._write_run(
            (
                run_id,
                dataset,
                start_date,
                end_date,
                STATUS_RUNNING,
                0,
                0,
                None,
                None,
                None,
                started_at,
                None,
            )
        )
        return run_id, started_at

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
        self._write_run(
            (
                run_id,
                dataset,
                start_date,
                end_date,
                STATUS_RUNNING,
                totals.rows_received,
                totals.rows_written,
                totals.observed_start,
                totals.observed_end,
                None,
                started_at,
                None,
            )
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
        self._write_run(
            (
                run_id,
                dataset,
                start_date,
                end_date,
                status,
                totals.rows_received,
                totals.rows_written,
                totals.observed_start,
                totals.observed_end,
                error_type,
                started_at,
                self._now(),
            )
        )

    def _write_run(self, row: tuple[object, ...]) -> None:
        with self.storage.connect() as connection, transaction(connection):
            write_sync_run(connection, row)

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
        progress_callback: ProgressCallback | None = None,
    ) -> RawHistoryResult:
        """Synchronize stock-basic and all date endpoints in fixed order."""
        _validate_range(start_date, end_date)
        if progress_callback is not None:
            self.synchronizer.progress_callback = progress_callback
        snapshot = self.synchronizer.sync_snapshot(
            SnapshotEndpoint(
                STOCK_BASIC_DATASET,
                STOCK_BASIC_PAGE_SIZE,
                self.fetcher.fetch_stock_basic,
            ),
            self.synchronizer.settings.final_backfill_date,
            resume=resume,
        )
        results = [snapshot]
        if snapshot.status == STATUS_FAILED:
            return RawHistoryResult(STATUS_FAILED, tuple(results))
        for endpoint in build_date_endpoints(self.fetcher):
            result = self.synchronizer.sync_date_endpoint(
                endpoint, start_date, end_date, resume=resume
            )
            results.append(result)
            if result.status == STATUS_FAILED:
                break
        status = (
            STATUS_FAILED
            if any(item.status == STATUS_FAILED for item in results)
            else STATUS_SUCCEEDED
        )
        return RawHistoryResult(status, tuple(results))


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
                (STOCK_LIMIT_DATASET, STOCK_LIMIT_PAGE_SIZE, fetcher.fetch_limit, True),
                (STOCK_FACTOR_PRO_DATASET, STOCK_FACTOR_PRO_PAGE_SIZE, fetcher.fetch_factor_pro),
            )
        ),
    )
