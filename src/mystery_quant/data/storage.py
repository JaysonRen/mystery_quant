"""DuckDB raw-only storage and schema-aware upsert operations."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from uuid import uuid4

import pandas as pd

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    DEFAULT_TIMEZONE,
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_ROWS_OBSERVED,
    RAW_DATASETS,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.database_files import (
    DuckDBConnection,
    checkpoint_database,
    configure_connection_timezone,
    database_lock_path,
    database_wal_path,
    load_duckdb,
    replace_database_file,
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
from mystery_quant.data.sql import quote_identifier, quote_table

__all__ = (
    "DuckDBStorage",
    "checkpoint_database",
    "database_wal_path",
    "load_duckdb",
    "replace_database_file",
    "transaction",
    "upsert_records",
    "write_checkpoint",
    "write_partition_observation",
    "write_sync_run",
)


class DuckDBStorage:
    """Single-writer DuckDB storage."""

    def __init__(self, db_path: Path, *, timezone: str = DEFAULT_TIMEZONE) -> None:
        """Initialize storage for one database path.

        Args:
            db_path: Database main-file path.
            timezone: DuckDB session timezone used for timestamp interpretation.

        """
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
    def connect(self, *, read_only: bool = False) -> Iterator[DuckDBConnection]:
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
        connection: DuckDBConnection | None = None
        body_error: BaseException | None = None
        close_error: BaseException | None = None
        release_error: BaseException | None = None
        try:
            if lock is not None:
                lock.acquire()
            duckdb = load_duckdb()
            try:
                connection = duckdb.connect(str(self.db_path), read_only=read_only)
                configure_connection_timezone(connection, self.timezone)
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
                connection.execute(f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(schema_name)}")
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

    def validate_schema(self, connection: DuckDBConnection | None = None) -> None:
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

    def has_raw_sync_state(self) -> bool:
        """Return whether an existing raw-only database can continue incrementally.

        The check validates the schema first and treats source rows, successful
        partition observations, or a resumable checkpoint as reusable state.

        Raises:
            DataError: If an existing database does not match the raw-only schema.

        """
        if not self.exists:
            return False
        self.validate_schema()
        raw_exists = " OR ".join(
            f"EXISTS (SELECT 1 FROM {quote_table(dataset)} LIMIT 1)" for dataset in RAW_DATASETS
        )
        query = (
            "SELECT "
            f"EXISTS (SELECT 1 FROM {quote_table(DATASET_PARTITION_OBSERVATION_DATASET)} "
            "WHERE observation_status IN (?, ?) LIMIT 1) OR "
            f"EXISTS (SELECT 1 FROM {quote_table(SYNC_CHECKPOINT_DATASET)} "
            "WHERE last_success_date IS NOT NULL OR last_success_cursor IS NOT NULL LIMIT 1) OR "
            f"{raw_exists}"
        )
        with self.connect(read_only=True) as connection:
            row = connection.execute(
                query,
                [OBSERVATION_ROWS_OBSERVED, OBSERVATION_EMPTY_CONFIRMED],
            ).fetchone()
        return bool(row and row[0])

    def upsert_frame(self, connection: DuckDBConnection, dataset: str, frame: pd.DataFrame) -> int:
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
        columns = ", ".join(quote_identifier(name) for name in schema.column_names)
        keys = ", ".join(quote_identifier(name) for name in schema.key_columns)
        updates = ", ".join(
            f"{quote_identifier(name)} = excluded.{quote_identifier(name)}"
            for name in schema.column_names
            if name not in schema.key_columns
        )
        action = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
        sql = (
            f"INSERT INTO {quote_table(dataset)} ({columns}) "
            f"SELECT {columns} FROM {quote_identifier(staging_name)} "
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
        return SingleWriterLock(database_lock_path(self.db_path))


@contextmanager
def transaction(connection: DuckDBConnection) -> Iterator[DuckDBConnection]:
    """Execute a transaction that rolls back on failure."""
    connection.execute("BEGIN TRANSACTION")
    try:
        yield connection
    except BaseException:
        # 中断也必须回滚；调用方捕获中断后可能继续使用同一连接。
        with suppress(Exception):
            connection.execute("ROLLBACK")
        raise
    else:
        connection.execute("COMMIT")


def upsert_records(
    connection: DuckDBConnection, dataset: str, rows: Sequence[Sequence[object]]
) -> int:
    """Write metadata records with parameterized idempotent SQL."""
    schema = TABLE_SCHEMAS.get(dataset)
    if schema is None:
        raise DataError(f"dataset is not registered: dataset={dataset}")
    if any(len(row) != len(schema.columns) for row in rows):
        raise DataError(f"record field count mismatch: dataset={dataset}")
    if not rows:
        return 0
    columns = ", ".join(quote_identifier(name) for name in schema.column_names)
    keys = ", ".join(quote_identifier(name) for name in schema.key_columns)
    updates = ", ".join(
        f"{quote_identifier(name)} = excluded.{quote_identifier(name)}"
        for name in schema.column_names
        if name not in schema.key_columns
    )
    action = f"DO UPDATE SET {updates}" if updates else "DO NOTHING"
    placeholders = ", ".join("?" for _ in schema.columns)
    sql = (
        f"INSERT INTO {quote_table(dataset)} ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT ({keys}) {action}"
    )
    try:
        connection.executemany(sql, rows)
    except Exception as exc:
        raise DataError(f"metadata write failed: dataset={dataset}") from exc
    return len(rows)


def write_sync_run(connection: DuckDBConnection, row: Sequence[object]) -> None:
    """Upsert one ``meta.sync_run`` record."""
    upsert_records(connection, SYNC_RUN_DATASET, [row])


def write_checkpoint(connection: DuckDBConnection, row: Sequence[object]) -> None:
    """Upsert one ``meta.sync_checkpoint`` record."""
    upsert_records(connection, SYNC_CHECKPOINT_DATASET, [row])


def write_partition_observation(connection: DuckDBConnection, row: Sequence[object]) -> None:
    """Upsert one partition observation record."""
    upsert_records(connection, DATASET_PARTITION_OBSERVATION_DATASET, [row])


def _list_tables(connection: DuckDBConnection) -> list[str]:
    """List user tables in deterministic order."""
    rows = connection.execute(
        "SELECT table_schema, table_name FROM information_schema.tables "
        "WHERE table_type = 'BASE TABLE' "
        "AND table_schema NOT IN ('information_schema', 'pg_catalog') "
        "ORDER BY table_schema, table_name"
    ).fetchall()
    return [f"{row[0]}.{row[1]}" for row in rows]


def _validate_columns(connection: DuckDBConnection, schema: TableSchema) -> None:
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


def _validate_primary_key(connection: DuckDBConnection, schema: TableSchema) -> None:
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
