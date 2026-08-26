"""DuckDB raw-only storage and closed-file replacement helpers."""

from __future__ import annotations

import importlib
import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    DEFAULT_TIMEZONE,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.schemas import (
    EXPECTED_DATASETS,
    SCHEMA_NAMES,
    TABLE_SCHEMAS,
    TableSchema,
    build_create_index_sql,
    build_create_table_sql,
)


def load_duckdb() -> Any:
    """Load DuckDB lazily so missing runtime dependencies stay actionable."""
    try:
        return importlib.import_module("duckdb")
    except ModuleNotFoundError as exc:
        raise DataError("duckdb dependency is not installed") from exc


def database_wal_path(database_path: Path) -> Path:
    """Return DuckDB's sidecar WAL path for a database file."""
    return database_path.with_name(database_path.name + ".wal")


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
    connection: Any | None = None
    close_error: BaseException | None = None
    try:
        connection = duckdb.connect(str(database_path), read_only=False)
        _set_timezone(connection, timezone)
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


class DuckDBStorage:
    """Single-writer DuckDB storage."""

    def __init__(self, db_path: Path, *, timezone: str = DEFAULT_TIMEZONE) -> None:
        self.db_path = db_path
        self.timezone = timezone

    @classmethod
    def from_settings(cls, settings: Settings) -> DuckDBStorage:
        """Create storage from resolved project settings."""
        return cls(resolve_project_path(settings.db_path), timezone=settings.timezone)

    @property
    def exists(self) -> bool:
        """Return whether the database main file exists."""
        return self.db_path.is_file()

    @contextmanager
    def connect(self, *, read_only: bool = False) -> Iterator[Any]:
        """Open a connection and protect writes with the single-writer lock.

        Args:
            read_only: Open without the write lock when true.

        Yields:
            An active DuckDB connection.

        Raises:
            DataError: If the connection cannot be opened or closed.
        """
        if not read_only:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        lock = self._new_lock(read_only)
        connection: Any | None = None
        body_error: BaseException | None = None
        close_error: BaseException | None = None
        release_error: BaseException | None = None
        try:
            if lock is not None:
                lock.acquire()
            duckdb = load_duckdb()
            try:
                connection = duckdb.connect(str(self.db_path), read_only=read_only)
                _set_timezone(connection, self.timezone)
            except Exception as exc:
                raise DataError("database connection failed") from exc
            try:
                yield connection
            except BaseException as exc:
                body_error = exc
                raise
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception as exc:
                    close_error = exc
            if lock is not None:
                try:
                    lock.release()
                except Exception as exc:
                    release_error = exc
            if body_error is None:
                if close_error is not None:
                    raise DataError("database connection could not be closed") from close_error
                if release_error is not None:
                    raise DataError("database write lock could not be released") from release_error

    def initialize(self) -> None:
        """Create the raw-only schema without migrating an existing schema."""
        if self.exists:
            with self.connect(read_only=True) as connection:
                existing = set(_list_tables(connection))
                unexpected = sorted(existing.difference(EXPECTED_DATASETS))
                if unexpected:
                    raise DataError("legacy or unsupported tables require atomic rebuild")
        with self.connect() as connection, transaction(connection):
            for schema_name in SCHEMA_NAMES:
                connection.execute(f"CREATE SCHEMA IF NOT EXISTS {_quote_identifier(schema_name)}")
            for schema in TABLE_SCHEMAS.values():
                connection.execute(build_create_table_sql(schema))
            for schema in TABLE_SCHEMAS.values():
                index_sql = build_create_index_sql(schema)
                if index_sql is not None:
                    connection.execute(index_sql)
        self.validate_schema()

    def checkpoint(self) -> None:
        """Checkpoint the database while holding this storage's write lock."""
        with self.connect() as connection:
            connection.execute("CHECKPOINT")

    def validate_schema(self, connection: Any | None = None) -> None:
        """Validate tables, columns, types, nullability, and primary keys.

        Args:
            connection: Optional already-open read or write connection.

        Raises:
            DataError: If the physical schema is not the raw-only schema.
        """
        if connection is None:
            with self.connect(read_only=True) as read_connection:
                self.validate_schema(read_connection)
            return
        tables = set(_list_tables(connection))
        if tables != set(EXPECTED_DATASETS):
            raise DataError("database table inventory does not match raw-only schema")
        for schema in TABLE_SCHEMAS.values():
            _validate_columns(connection, schema)
            _validate_primary_key(connection, schema)

    def table_inventory(self) -> tuple[str, ...]:
        """Return the current physical table inventory."""
        if not self.exists:
            return ()
        with self.connect(read_only=True) as connection:
            return tuple(_list_tables(connection))

    def upsert_frame(self, connection: Any, dataset: str, frame: pd.DataFrame) -> int:
        """Idempotently upsert a raw frame while allowing NULL overwrites.

        Args:
            connection: Active DuckDB connection.
            dataset: Registered raw dataset name.
            frame: DataFrame in the exact registered column order.

        Returns:
            Number of source rows with valid natural keys submitted to DuckDB.

        Raises:
            DataError: If columns, natural keys, or the database write is invalid.
        """
        schema = TABLE_SCHEMAS.get(dataset)
        if schema is None:
            raise DataError(f"dataset is not registered: dataset={dataset}")
        _validate_frame_columns(schema, frame)
        valid_frame = _drop_invalid_natural_key_rows(schema, frame)
        _validate_natural_keys(schema, valid_frame)
        if valid_frame.empty:
            return 0

        staging_name = f"staging_{uuid4().hex}"
        selected = valid_frame.loc[:, list(schema.column_names)]
        columns = ", ".join(_quote_identifier(name) for name in schema.column_names)
        keys = ", ".join(_quote_identifier(name) for name in schema.key_columns)
        updates = ", ".join(
            f"{_quote_identifier(name)} = excluded.{_quote_identifier(name)}"
            for name in schema.column_names
            if name not in schema.key_columns
        )
        action = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
        sql = (
            f"INSERT INTO {_quote_table(dataset)} ({columns}) "
            f"SELECT {columns} FROM {_quote_identifier(staging_name)} "
            f"ON CONFLICT ({keys}) {action}"
        )
        registered = False
        try:
            connection.register(staging_name, selected)
            registered = True
            connection.execute(sql)
        except Exception as exc:
            raise DataError(f"raw data write failed: dataset={dataset}") from exc
        finally:
            if registered:
                with suppress(Exception):
                    connection.unregister(staging_name)
        return len(selected.index)

    def _new_lock(self, read_only: bool) -> SingleWriterLock | None:
        """Build the write lock for a connection, if needed."""
        if read_only:
            return None
        return SingleWriterLock(self.db_path.with_name(self.db_path.name + ".write.lock"))


@contextmanager
def transaction(connection: Any) -> Iterator[Any]:
    """Execute a transaction that rolls back on failure."""
    connection.execute("BEGIN TRANSACTION")
    try:
        yield connection
    except Exception:
        with suppress(Exception):
            connection.execute("ROLLBACK")
        raise
    else:
        connection.execute("COMMIT")


def upsert_records(connection: Any, dataset: str, rows: Sequence[Sequence[object]]) -> int:
    """Write metadata records with parameterized idempotent SQL."""
    schema = TABLE_SCHEMAS.get(dataset)
    if schema is None:
        raise DataError(f"dataset is not registered: dataset={dataset}")
    if any(len(row) != len(schema.columns) for row in rows):
        raise DataError(f"record field count mismatch: dataset={dataset}")
    if not rows:
        return 0
    columns = ", ".join(_quote_identifier(name) for name in schema.column_names)
    keys = ", ".join(_quote_identifier(name) for name in schema.key_columns)
    updates = ", ".join(
        f"{_quote_identifier(name)} = excluded.{_quote_identifier(name)}"
        for name in schema.column_names
        if name not in schema.key_columns
    )
    action = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
    placeholders = ", ".join("?" for _ in schema.columns)
    sql = (
        f"INSERT INTO {_quote_table(dataset)} ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT ({keys}) {action}"
    )
    try:
        connection.executemany(sql, rows)
    except Exception as exc:
        raise DataError(f"metadata write failed: dataset={dataset}") from exc
    return len(rows)


def write_sync_run(connection: Any, row: Sequence[object]) -> None:
    """Upsert one ``meta.sync_run`` record."""
    upsert_records(connection, SYNC_RUN_DATASET, [row])


def write_checkpoint(connection: Any, row: Sequence[object]) -> None:
    """Upsert one ``meta.sync_checkpoint`` record."""
    upsert_records(connection, SYNC_CHECKPOINT_DATASET, [row])


def write_partition_observation(connection: Any, row: Sequence[object]) -> None:
    """Upsert one partition observation record."""
    upsert_records(connection, DATASET_PARTITION_OBSERVATION_DATASET, [row])


def _set_timezone(connection: Any, timezone: str) -> None:
    """Set the session timezone with an escaped literal."""
    escaped = timezone.replace("'", "''")
    connection.execute(f"SET TimeZone = '{escaped}'")


def _restore_quarantined_wal(target_wal: Path, quarantined_wal: Path, was_moved: bool) -> None:
    """Restore an old WAL without hiding the original replacement error."""
    if not was_moved or target_wal.exists() or not quarantined_wal.exists():
        return
    with suppress(OSError):
        os.replace(quarantined_wal, target_wal)


def _quote_identifier(identifier: str) -> str:
    """Quote a DuckDB identifier."""
    return '"' + identifier.replace('"', '""') + '"'


def _quote_table(dataset: str) -> str:
    """Quote a schema-qualified dataset name."""
    schema_name, table_name = dataset.split(".", maxsplit=1)
    return f"{_quote_identifier(schema_name)}.{_quote_identifier(table_name)}"


def _list_tables(connection: Any) -> list[str]:
    """List user tables in deterministic order."""
    rows = connection.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_type = 'BASE TABLE' "
        "AND table_schema NOT IN ('information_schema', 'pg_catalog') "
        "ORDER BY table_schema, table_name"
    ).fetchall()
    return [f"{row[0]}.{row[1]}" for row in rows]


def _validate_columns(connection: Any, schema: TableSchema) -> None:
    """Compare physical columns with the registered schema."""
    schema_name, table_name = schema.dataset.split(".", maxsplit=1)
    actual = tuple(
        (str(row[0]), _normalize_type(str(row[1])), str(row[2]) == "YES")
        for row in connection.execute(
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_schema = ? AND table_name = ? ORDER BY ordinal_position",
            [schema_name, table_name],
        ).fetchall()
    )
    expected = tuple(
        (column.name, _normalize_type(column.duckdb_type), column.nullable)
        for column in schema.columns
    )
    if actual != expected:
        raise DataError(f"database columns do not match schema: dataset={schema.dataset}")


def _validate_primary_key(connection: Any, schema: TableSchema) -> None:
    """Compare the physical primary key with the registered key order."""
    schema_name, table_name = schema.dataset.split(".", maxsplit=1)
    actual_keys = tuple(
        str(row[0])
        for row in connection.execute(
            "SELECT kcu.column_name FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "ON tc.constraint_name = kcu.constraint_name "
            "AND tc.table_schema = kcu.table_schema "
            "AND tc.table_name = kcu.table_name "
            "WHERE tc.constraint_type = 'PRIMARY KEY' "
            "AND tc.table_schema = ? AND tc.table_name = ? "
            "ORDER BY kcu.ordinal_position",
            [schema_name, table_name],
        ).fetchall()
    )
    if actual_keys != schema.key_columns:
        raise DataError(f"database primary key does not match schema: dataset={schema.dataset}")


def _normalize_type(value: str) -> str:
    """Normalize equivalent DuckDB timestamp type spellings."""
    return value.upper().replace("TIMESTAMP WITH TIME ZONE", "TIMESTAMPTZ")


def _validate_frame_columns(schema: TableSchema, frame: pd.DataFrame) -> None:
    """Require the exact registered frame column order."""
    actual = tuple(str(column) for column in frame.columns)
    if actual != schema.column_names:
        raise DataError(
            f"data columns mismatch: dataset={schema.dataset} expected={schema.column_names}"
        )


def _drop_invalid_natural_key_rows(schema: TableSchema, frame: pd.DataFrame) -> pd.DataFrame:
    """Return only rows that can form the registered natural key."""
    if frame.empty:
        return frame
    valid_rows = pd.Series(True, index=frame.index, dtype="bool")
    for key in schema.key_columns:
        values = frame[key]
        valid_rows &= values.notna()
        if values.dtype == "object" or pd.api.types.is_string_dtype(values):
            valid_rows &= values.astype("string").str.strip().ne("").fillna(False)
    return frame.loc[valid_rows]


def _validate_natural_keys(schema: TableSchema, frame: pd.DataFrame) -> None:
    """Reject duplicate natural keys that cannot be written deterministically."""
    if frame.empty:
        return
    if frame.duplicated(subset=list(schema.key_columns)).any():
        raise DataError(f"duplicate natural key: dataset={schema.dataset}")
