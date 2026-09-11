"""Closed DuckDB file lifecycle operations used by data workflows."""

from __future__ import annotations

import importlib
import os
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4

import pandas as pd

from mystery_quant.constants import DEFAULT_TIMEZONE
from mystery_quant.data.exceptions import DataError


class DuckDBQueryResult(Protocol):
    """Minimal query-result interface used by the data layer."""

    def fetchone(self) -> tuple[object, ...] | None:
        """Return the first result row, or ``None`` when no row exists."""
        ...

    def fetchall(self) -> list[tuple[object, ...]]:
        """Return all result rows in query order."""
        ...

    def fetchdf(self) -> pd.DataFrame:
        """Return the query result as a pandas DataFrame."""
        ...


class DuckDBConnection(Protocol):
    """Minimal DuckDB connection interface used by storage workflows."""

    def execute(
        self,
        query: str,
        parameters: Sequence[object] | None = None,
    ) -> DuckDBQueryResult:
        """Execute one SQL statement and return its query result."""
        ...

    def executemany(
        self,
        query: str,
        parameters: Sequence[Sequence[object]],
    ) -> DuckDBQueryResult:
        """Execute one parameterized SQL statement for many rows."""
        ...

    def register(self, view_name: str, value: object) -> object:
        """Register a Python object as a temporary relation."""
        ...

    def unregister(self, view_name: str) -> object:
        """Remove a previously registered temporary relation."""
        ...

    def close(self) -> None:
        """Close the connection and flush pending file state."""
        ...


class DuckDBModule(Protocol):
    """Minimal lazily imported DuckDB module interface."""

    def connect(self, database: str, *, read_only: bool = False) -> DuckDBConnection:
        """Open a DuckDB connection for a database path."""
        ...


def load_duckdb() -> DuckDBModule:
    """Load DuckDB lazily so missing runtime dependencies stay actionable."""
    try:
        return cast(DuckDBModule, importlib.import_module("duckdb"))
    except ModuleNotFoundError as exc:
        raise DataError("duckdb dependency is not installed") from exc


def configure_connection_timezone(connection: DuckDBConnection, timezone: str) -> None:
    """Set a DuckDB session timezone using an escaped literal."""
    escaped = timezone.replace("'", "''")
    connection.execute(f"SET TimeZone = '{escaped}'")


def database_wal_path(database_path: Path) -> Path:
    """Return DuckDB's sidecar WAL path for a database file."""
    return database_path.with_name(database_path.name + ".wal")


def database_lock_path(database_path: Path) -> Path:
    """Return the application lock path associated with a database file."""
    return database_path.with_name(database_path.name + ".write.lock")


def checkpoint_database(database_path: Path, *, timezone: str = DEFAULT_TIMEZONE) -> None:
    """Checkpoint and close a database without acquiring the application lock.

    The caller must already hold the appropriate single-writer lock when the
    database is part of an active workflow.

    Args:
        database_path: Database file to checkpoint.
        timezone: DuckDB session timezone.

    Raises:
        DataError: If DuckDB cannot checkpoint or close the file.

    """
    if not database_path.is_file():
        return
    duckdb = load_duckdb()
    connection: DuckDBConnection | None = None
    close_error: BaseException | None = None
    try:
        connection = duckdb.connect(str(database_path), read_only=False)
        configure_connection_timezone(connection, timezone)
        connection.execute("CHECKPOINT")
    except Exception as exc:
        raise DataError("database checkpoint failed") from exc
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception as exc:
                close_error = exc
    if close_error is not None:
        raise DataError("database connection could not be closed") from close_error


def replace_database_file(
    source_path: Path,
    target_path: Path,
    *,
    timezone: str = DEFAULT_TIMEZONE,
) -> None:
    """Replace a closed database while protecting the target WAL sidecar.

    The caller must hold the target database's single-writer lock. The old
    WAL is quarantined before the target is opened so it cannot replay onto
    the new main file. It is restored when the replacement fails.

    Args:
        source_path: Validated temporary database to install.
        target_path: Active database path.
        timezone: DuckDB session timezone used for the old target.

    Raises:
        DataError: If the source is missing or the replacement fails.

    """
    if not source_path.is_file():
        raise DataError("replacement database does not exist")
    if source_path.resolve() == target_path.resolve():
        raise DataError("replacement database must differ from active database")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_wal = database_wal_path(target_path)
    quarantined_wal = target_path.with_name(f".{target_path.name}.wal-{uuid4().hex}.tmp")
    wal_quarantined = False
    try:
        if target_wal.exists():
            os.replace(target_wal, quarantined_wal)
            wal_quarantined = True
        checkpoint_database(target_path, timezone=timezone)
        os.replace(source_path, target_path)
    except (DataError, OSError) as exc:
        _restore_quarantined_wal(target_wal, quarantined_wal, wal_quarantined)
        raise DataError("database replacement failed") from exc
    try:
        quarantined_wal.unlink(missing_ok=True)
    except OSError as exc:
        raise DataError("database replacement cleanup failed") from exc


def _restore_quarantined_wal(target_wal: Path, quarantined_wal: Path, was_moved: bool) -> None:
    """Restore an old WAL without hiding the original replacement error."""
    if not was_moved or target_wal.exists() or not quarantined_wal.exists():
        return
    with suppress(OSError):
        os.replace(quarantined_wal, target_wal)
