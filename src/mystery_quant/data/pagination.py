"""Common raw endpoint pagination, cursor state, and page commits."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from time import sleep
from typing import TypeVar
from uuid import uuid4

import pandas as pd

from mystery_quant.config import Settings
from mystery_quant.constants import (
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_FAILED,
    OBSERVATION_ROWS_OBSERVED,
    SCOPE_ALL,
    STATUS_FAILED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.exceptions import DataError, PaginationError, SyncError
from mystery_quant.data.fetcher import DateRequest, StockBasicRequest
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import filter_target_stock_rows
from mystery_quant.data.storage import (
    DuckDBStorage,
    transaction,
    write_checkpoint,
    write_partition_observation,
    write_sync_run,
)

RequestT = TypeVar("RequestT")
PageFetcher = Callable[[RequestT], pd.DataFrame]
RequestFactory = Callable[[int], RequestT]
RetryFetcher = Callable[[PageFetcher[RequestT], RequestT], pd.DataFrame]
DatePageFetcher = Callable[[DateRequest], pd.DataFrame]
SnapshotPageFetcher = Callable[[StockBasicRequest], pd.DataFrame]
SegmentPageFetcher = Callable[[str, int], pd.DataFrame]
ProgressCallback = Callable[["SyncProgress"], None]


@dataclass(frozen=True)
class DateEndpoint:
    """A paginated natural-day raw endpoint."""

    dataset: str
    page_size: int
    fetch_page: DatePageFetcher
    short_page_is_final: bool = False
    oversized_page_is_final: bool = False


@dataclass(frozen=True)
class SnapshotEndpoint:
    """A one-snapshot raw endpoint."""

    dataset: str
    page_size: int
    fetch_page: SnapshotPageFetcher
    short_page_is_final: bool = True


@dataclass(frozen=True)
class SyncProgress:
    """A periodic supplier-redacted synchronization progress event."""

    dataset: str
    partition_date: date
    observation_status: str
    partitions_completed: int
    partitions_total: int
    rows_received: int
    rows_filtered: int
    rows_written: int
    checkpoint_date: date | None
    checkpoint_cursor: str | None


@dataclass(frozen=True)
class RawSyncResult:
    """Summary of one interface run."""

    dataset: str
    run_id: str
    status: str
    requested_start: date
    requested_end: date
    rows_received: int
    rows_filtered: int
    rows_written: int
    partitions: int
    observed_start: date | None
    observed_end: date | None
    error_type: str | None = None
    failed_date: date | None = None


@dataclass(frozen=True)
class _CheckpointState:
    last_date: date | None
    cursor: str | None
    run_id: str | None


@dataclass(frozen=True)
class _PartitionResult:
    rows_received: int
    rows_filtered: int
    rows_written: int
    observation_status: str
    error: DataError | None
    checkpoint_date: date | None
    checkpoint_cursor: str | None


@dataclass
class _RunTotals:
    rows_received: int = 0
    rows_filtered: int = 0
    rows_written: int = 0
    partitions: int = 0
    observed_start: date | None = None
    observed_end: date | None = None


@dataclass(frozen=True)
class FetchedPage:
    """A validated page and the cursor needed for the next request."""

    frame: pd.DataFrame
    rows_received: int
    rows_filtered: int
    next_offset: int
    complete: bool


class _PageRunner:
    def __init__(
        self,
        storage: DuckDBStorage,
        settings: Settings,
        now: Callable[[], datetime],
    ) -> None:
        self.storage = storage
        self.settings = settings
        self.now = now

    def sync(
        self,
        dataset: str,
        partition_date: date,
        start_offset: int,
        run_id: str,
        page_size: int,
        short_page_is_final: bool,
        oversized_page_is_final: bool,
        page_fetcher: PageFetcher[RequestT],
        request_factory: RequestFactory[RequestT],
    ) -> _PartitionResult:
        received = 0
        filtered = 0
        written = 0
        offset = start_offset
        seen_digests: set[str] = set()
        request_interval_seconds = _request_interval_for(
            dataset, self.settings.request_interval_seconds
        )

        def retry_fetcher(page_fetcher: PageFetcher[RequestT], request: RequestT) -> pd.DataFrame:
            return self._fetch_with_retries(page_fetcher, request, request_interval_seconds)

        while True:
            try:
                page = fetch_page(
                    dataset,
                    offset,
                    page_size,
                    short_page_is_final,
                    oversized_page_is_final,
                    request_factory,
                    page_fetcher,
                    retry_fetcher,
                    seen_digests,
                )
            except DataError as exc:
                self._record_failure(dataset, partition_date, run_id, received, written)
                return _failed_partition(received, filtered, written, exc)
            if page.rows_received == 0:
                return self._finish_partition(
                    dataset,
                    partition_date,
                    run_id,
                    received,
                    filtered,
                    written,
                    _empty_status(received, start_offset),
                )
            try:
                page_written = self._commit_page(
                    dataset,
                    page.frame,
                    partition_date,
                    run_id,
                    received + page.rows_received,
                    written,
                    None if page.complete else str(page.next_offset),
                    page.complete,
                )
            except DataError as exc:
                self._record_failure(dataset, partition_date, run_id, received, written)
                return _failed_partition(received, filtered, written, exc)
            received += page.rows_received
            filtered += page.rows_filtered
            written += page_written
            if page.complete:
                return _PartitionResult(
                    received,
                    filtered,
                    written,
                    OBSERVATION_ROWS_OBSERVED,
                    None,
                    partition_date,
                    None,
                )
            offset = page.next_offset

    def sync_segments(
        self,
        dataset: str,
        partition_date: date,
        start_cursor: str,
        run_id: str,
        page_size: int,
        segments: tuple[str, ...],
        page_fetcher: SegmentPageFetcher,
    ) -> _PartitionResult:
        """Synchronize ordered paginated segments as one logical partition."""
        segment_index, offset = _parse_segment_cursor(start_cursor, segments)
        received = 0
        filtered = 0
        written = 0
        request_interval_seconds = _request_interval_for(
            dataset, self.settings.request_interval_seconds
        )

        def retry_fetcher(
            fetcher: PageFetcher[tuple[str, int]], request: tuple[str, int]
        ) -> pd.DataFrame:
            return self._fetch_with_retries(fetcher, request, request_interval_seconds)

        for index in range(segment_index, len(segments)):
            segment = segments[index]
            current_offset = offset if index == segment_index else 0
            seen_digests: set[str] = set()
            while True:
                try:
                    page = fetch_page(
                        dataset,
                        current_offset,
                        page_size,
                        True,
                        False,
                        partial(_segment_request, segment),
                        lambda request: page_fetcher(*request),
                        retry_fetcher,
                        seen_digests,
                    )
                except DataError as exc:
                    self._record_failure(dataset, partition_date, run_id, received, written)
                    return _failed_partition(received, filtered, written, exc)

                is_last_segment = index == len(segments) - 1
                if page.rows_received == 0:
                    if is_last_segment:
                        return self._finish_partition(
                            dataset,
                            partition_date,
                            run_id,
                            received,
                            filtered,
                            written,
                            _segment_empty_status(received, start_cursor, segments),
                        )
                    next_segment_cursor = f"{segments[index + 1]}:0"
                    try:
                        self._commit_page(
                            dataset,
                            page.frame,
                            partition_date,
                            run_id,
                            received,
                            written,
                            next_segment_cursor,
                            False,
                        )
                    except DataError as exc:
                        self._record_failure(dataset, partition_date, run_id, received, written)
                        return _failed_partition(received, filtered, written, exc)
                    break

                next_cursor: str | None = (
                    None
                    if page.complete and is_last_segment
                    else f"{segments[index + 1]}:0"
                    if page.complete
                    else f"{segment}:{page.next_offset}"
                )
                is_partition_complete = page.complete and is_last_segment
                try:
                    page_written = self._commit_page(
                        dataset,
                        page.frame,
                        partition_date,
                        run_id,
                        received + page.rows_received,
                        written,
                        next_cursor,
                        is_partition_complete,
                    )
                except DataError as exc:
                    self._record_failure(dataset, partition_date, run_id, received, written)
                    return _failed_partition(received, filtered, written, exc)
                received += page.rows_received
                filtered += page.rows_filtered
                written += page_written
                if is_partition_complete:
                    return _PartitionResult(
                        received,
                        filtered,
                        written,
                        OBSERVATION_ROWS_OBSERVED,
                        None,
                        partition_date,
                        None,
                    )
                if page.complete:
                    break
                current_offset = page.next_offset

        raise PaginationError("stock-basic segment pagination did not complete")

    def _commit_page(
        self,
        dataset: str,
        page: pd.DataFrame,
        partition_date: date,
        run_id: str,
        rows_received: int,
        rows_written: int,
        cursor: str | None,
        complete: bool,
    ) -> int:
        with self.storage.connect() as connection, transaction(connection):
            page_written = self.storage.upsert_frame(connection, dataset, page)
            if complete:
                row = (dataset, partition_date, run_id, rows_received, rows_written + page_written,
                       OBSERVATION_ROWS_OBSERVED, self.now())  # fmt: skip
                write_partition_observation(connection, row)
            write_checkpoint(
                connection, (dataset, SCOPE_ALL, partition_date, cursor, run_id, self.now())
            )
        return page_written

    def _finish_partition(
        self,
        dataset: str,
        partition_date: date,
        run_id: str,
        received: int,
        filtered: int,
        written: int,
        status: str,
    ) -> _PartitionResult:
        try:
            with self.storage.connect() as connection, transaction(connection):
                row = (dataset, partition_date, run_id, received, written, status, self.now())
                write_partition_observation(connection, row)
                write_checkpoint(
                    connection, (dataset, SCOPE_ALL, partition_date, None, run_id, self.now())
                )
        except DataError as exc:
            self._record_failure(dataset, partition_date, run_id, received, written)
            return _failed_partition(received, filtered, written, exc)
        return _PartitionResult(received, filtered, written, status, None, partition_date, None)

    def _record_failure(
        self, dataset: str, partition_date: date, run_id: str, received: int, written: int
    ) -> None:
        with suppress(DataError), self.storage.connect() as connection, transaction(connection):
            row = (dataset, partition_date, run_id, received, written,
                   OBSERVATION_FAILED, self.now())  # fmt: skip
            write_partition_observation(connection, row)

    def _fetch_with_retries(
        self,
        page_fetcher: PageFetcher[RequestT],
        request: RequestT,
        request_interval_seconds: float,
    ) -> pd.DataFrame:
        last_error: SyncError | OSError | TimeoutError | None = None
        for attempt in range(self.settings.max_retries + 1):
            try:
                return page_fetcher(request)
            except (SyncError, OSError, TimeoutError) as exc:
                last_error = exc
                if attempt < self.settings.max_retries:
                    delay = min(
                        self.settings.backoff_base_seconds * (2**attempt),
                        self.settings.backoff_max_seconds,
                    )
                    if delay > 0:
                        sleep(delay)
            finally:
                self._pause(request_interval_seconds)
        category = last_error.provider_error_category if isinstance(last_error, SyncError) else None
        raise SyncError(
            "provider request failed after retries", provider_error_category=category
        ) from None

    @staticmethod
    def _pause(request_interval_seconds: float) -> None:
        if request_interval_seconds > 0:
            sleep(request_interval_seconds)


def _request_interval_for(dataset: str, configured_interval: float) -> float:
    """Apply the endpoint-specific minimum request interval."""
    minimum = (
        STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS
        if dataset == STOCK_FACTOR_PRO_DATASET
        else 0.0
    )
    return max(configured_interval, minimum)


def _emit_progress(
    callback: ProgressCallback | None,
    endpoint: DateEndpoint | SnapshotEndpoint,
    result: _PartitionResult,
    partition_date: date,
    completed: int,
    total: int,
    totals: _RunTotals,
) -> None:
    if callback is None:
        return
    callback(
        SyncProgress(
            endpoint.dataset,
            partition_date,
            result.observation_status,
            completed,
            total,
            totals.rows_received,
            totals.rows_filtered,
            totals.rows_written,
            result.checkpoint_date,
            result.checkpoint_cursor,
        )
    )


def fetch_page(
    dataset: str,
    offset: int,
    page_size: int,
    short_page_is_final: bool,
    oversized_page_is_final: bool,
    request_factory: RequestFactory[RequestT],
    page_fetcher: PageFetcher[RequestT],
    retry_fetcher: RetryFetcher[RequestT],
    seen_digests: set[str],
) -> FetchedPage:
    """Fetch, validate, and classify one raw endpoint page."""
    raw_page = retry_fetcher(page_fetcher, request_factory(offset))
    _validate_page(dataset, raw_page)
    _record_page_digest(raw_page, seen_digests)
    rows_received = len(raw_page.index)
    if raw_page.empty:
        return FetchedPage(raw_page, 0, 0, offset, True)
    filtered = filter_target_stock_rows(raw_page)
    next_offset = offset + rows_received
    complete = short_page_is_final and (
        rows_received < page_size or (oversized_page_is_final and rows_received > page_size)
    )
    return FetchedPage(
        filtered.frame,
        rows_received,
        filtered.rows_filtered,
        next_offset,
        complete,
    )


def _validate_page(dataset: str, page: object) -> None:
    if not isinstance(page, pd.DataFrame):
        raise SyncError("provider response type is invalid", provider_error_category="provider")
    if tuple(str(column) for column in page.columns) != get_table_schema(dataset).column_names:
        raise SyncError("provider response columns are invalid", provider_error_category="provider")


def _record_page_digest(page: pd.DataFrame, seen_digests: set[str]) -> None:
    if page.empty:
        return
    try:
        payload = pd.util.hash_pandas_object(page, index=True).to_numpy().tobytes()
    except (TypeError, ValueError) as exc:
        raise PaginationError("page digest could not be calculated") from exc
    digest = hashlib.sha256(payload).hexdigest()
    if digest in seen_digests:
        raise PaginationError("repeated pagination page")
    seen_digests.add(digest)


def _validate_range(start_date: date, end_date: date) -> None:
    if start_date > end_date:
        raise ValueError("start_date must not exceed end_date")


def _read_checkpoint(storage: DuckDBStorage, dataset: str) -> _CheckpointState:
    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            f"SELECT last_success_date, last_success_cursor, last_run_id "
            f"FROM {SYNC_CHECKPOINT_DATASET} WHERE dataset = ? AND scope = ?",
            [dataset, SCOPE_ALL],
        ).fetchone()
    return _CheckpointState(*row) if row is not None else _empty_checkpoint()


def _mark_interrupted(storage: DuckDBStorage, dataset: str, now: datetime) -> None:
    with storage.connect() as connection, transaction(connection):
        connection.execute(
            f"UPDATE {SYNC_RUN_DATASET} SET status = ?, error_type = ?, ended_at = ? "
            "WHERE dataset = ? AND status = ?",
            [STATUS_FAILED, "interrupted", now, dataset, STATUS_RUNNING],
        )


def _record_completed(
    storage: DuckDBStorage,
    dataset: str,
    start_date: date,
    end_date: date,
    state: _CheckpointState,
    now: Callable[[], datetime],
) -> RawSyncResult:
    run_id = uuid4().hex
    started_at = now()
    with storage.connect() as connection, transaction(connection):
        write_sync_run(
            connection,
            (
                run_id,
                dataset,
                start_date,
                end_date,
                STATUS_SUCCEEDED,
                0,
                0,
                state.last_date,
                state.last_date,
                None,
                started_at,
                now(),
            ),
        )
    return RawSyncResult(
        dataset,
        run_id,
        STATUS_SUCCEEDED,
        start_date,
        end_date,
        0,
        0,
        0,
        0,
        state.last_date,
        state.last_date,
    )


def _empty_checkpoint() -> _CheckpointState:
    return _CheckpointState(None, None, None)


def _resume_position(
    state: _CheckpointState, start_date: date, end_date: date
) -> tuple[date, int] | None:
    if state.last_date is None:
        return start_date, 0
    if state.last_date > end_date or (state.last_date == end_date and state.cursor is None):
        return None
    if state.cursor is not None:
        try:
            offset = int(state.cursor)
        except ValueError as exc:
            raise DataError("sync checkpoint cursor is invalid") from exc
        if offset < 0:
            raise DataError("sync checkpoint cursor is invalid")
        return (start_date, 0) if state.last_date < start_date else (state.last_date, offset)
    return max(state.last_date + timedelta(days=1), start_date), 0


def _add_partition(totals: _RunTotals, result: _PartitionResult, partition_date: date) -> None:
    totals.rows_received += result.rows_received
    totals.rows_filtered += result.rows_filtered
    totals.rows_written += result.rows_written
    totals.partitions += 1
    if result.rows_received:
        totals.observed_start = totals.observed_start or partition_date
        totals.observed_end = partition_date


def _empty_status(received: int, start_offset: int) -> str:
    return (
        OBSERVATION_EMPTY_CONFIRMED
        if received == 0 and start_offset == 0
        else OBSERVATION_ROWS_OBSERVED
    )


def _parse_segment_cursor(cursor: str, segments: tuple[str, ...]) -> tuple[int, int]:
    try:
        segment, raw_offset = cursor.split(":", maxsplit=1)
        offset = int(raw_offset)
        index = segments.index(segment)
    except (ValueError, TypeError) as exc:
        raise DataError("sync checkpoint cursor is invalid") from exc
    if offset < 0:
        raise DataError("sync checkpoint cursor is invalid")
    return index, offset


def _segment_request(segment: str, offset: int) -> tuple[str, int]:
    return segment, offset


def _segment_empty_status(received: int, start_cursor: str, segments: tuple[str, ...]) -> str:
    return (
        OBSERVATION_EMPTY_CONFIRMED
        if received == 0 and start_cursor == f"{segments[0]}:0"
        else OBSERVATION_ROWS_OBSERVED
    )


def _failed_partition(
    received: int, filtered: int, written: int, error: DataError
) -> _PartitionResult:
    return _PartitionResult(received, filtered, written, OBSERVATION_FAILED, error, None, None)


def _observed_date(partition_date: date, rows: int) -> date | None:
    return partition_date if rows else None


def _success_result(
    dataset: str, run_id: str, start_date: date, end_date: date, totals: _RunTotals
) -> RawSyncResult:
    return RawSyncResult(
        dataset,
        run_id,
        STATUS_SUCCEEDED,
        start_date,
        end_date,
        totals.rows_received,
        totals.rows_filtered,
        totals.rows_written,
        totals.partitions,
        totals.observed_start,
        totals.observed_end,
    )


def _error_type(error: DataError | None) -> str | None:
    if error is None:
        return None
    if isinstance(error, PaginationError):
        return "pagination_failure"
    if isinstance(error, SyncError):
        return "interface_failure"
    message = str(error)
    if "natural key" in message:
        return "primary_key_failure"
    if "columns" in message:
        return "response_schema_failure"
    return "sync_failure"
