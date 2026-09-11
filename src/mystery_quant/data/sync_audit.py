"""Persistence boundary for raw synchronization run metadata."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import uuid4

from mystery_quant.constants import (
    STATUS_FAILED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.sql import quote_identifier, quote_table
from mystery_quant.data.storage import DuckDBStorage, transaction, write_sync_run


@dataclass(frozen=True)
class SyncRunStats:
    """Counters and observed bounds persisted for a synchronization run."""

    rows_received: int
    rows_written: int
    observed_start: date | None
    observed_end: date | None


class SyncRunAudit:
    """Write redacted run lifecycle records through the storage boundary."""

    def __init__(self, storage: DuckDBStorage, now: Callable[[], datetime]) -> None:
        """Initialize audit persistence with storage and an injectable clock.

        Args:
            storage: Raw-only storage where audit rows are written.
            now: Callable returning the current timezone-aware timestamp.

        """
        self.storage = storage
        self.now = now

    def start(self, dataset: str, start_date: date, end_date: date) -> tuple[str, datetime]:
        """Create a running record and return its stable run context."""
        run_id = uuid4().hex
        started_at = self.now()
        self._write(
            run_id,
            dataset,
            start_date,
            end_date,
            STATUS_RUNNING,
            SyncRunStats(0, 0, None, None),
            None,
            started_at,
            None,
        )
        return run_id, started_at

    def update(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        started_at: datetime,
        stats: SyncRunStats,
    ) -> None:
        """Persist progress while keeping the run in the running state."""
        self._write(
            run_id,
            dataset,
            start_date,
            end_date,
            STATUS_RUNNING,
            stats,
            None,
            started_at,
            None,
        )

    def finish(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        status: str,
        stats: SyncRunStats,
        error_type: str | None,
        started_at: datetime,
    ) -> None:
        """Persist a terminal run status with a redacted error category."""
        self._write(
            run_id,
            dataset,
            start_date,
            end_date,
            status,
            stats,
            error_type,
            started_at,
            self.now(),
        )

    def record_completed(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        observed_date: date | None,
    ) -> str:
        """Record a successful no-op run when its checkpoint is already complete."""
        run_id = uuid4().hex
        started_at = self.now()
        self._write(
            run_id,
            dataset,
            start_date,
            end_date,
            STATUS_SUCCEEDED,
            SyncRunStats(0, 0, observed_date, observed_date),
            None,
            started_at,
            self.now(),
        )
        return run_id

    def mark_interrupted(self, dataset: str) -> None:
        """Close previous running records before a new attempt begins."""
        with self.storage.connect() as connection, transaction(connection):
            connection.execute(
                f"UPDATE {quote_table(SYNC_RUN_DATASET)} "
                f"SET {quote_identifier('status')} = ?, "
                f"{quote_identifier('error_type')} = ?, "
                f"{quote_identifier('ended_at')} = ? "
                f"WHERE {quote_identifier('dataset')} = ? "
                f"AND {quote_identifier('status')} = ?",
                [STATUS_FAILED, "interrupted", self.now(), dataset, STATUS_RUNNING],
            )

    def _write(
        self,
        run_id: str,
        dataset: str,
        start_date: date,
        end_date: date,
        status: str,
        stats: SyncRunStats,
        error_type: str | None,
        started_at: datetime,
        ended_at: datetime | None,
    ) -> None:
        row: tuple[Any, ...] = (
            run_id,
            dataset,
            start_date,
            end_date,
            status,
            stats.rows_received,
            stats.rows_written,
            stats.observed_start,
            stats.observed_end,
            error_type,
            started_at,
            ended_at,
        )
        with self.storage.connect() as connection, transaction(connection):
            write_sync_run(connection, row)
