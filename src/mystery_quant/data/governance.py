"""Offline target-stock-universe governance for an existing raw database."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from mystery_quant.config import (
    PROJECT_ROOT,
    Settings,
    resolve_project_path,
    settings_with_database,
)
from mystery_quant.constants import META_DATASETS, RAW_DATASETS, SYNC_CHECKPOINT_DATASET
from mystery_quant.data.backup import BackupResult, DuckDBBackupService
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import TARGET_STOCK_CODE_PATTERN
from mystery_quant.data.storage import (
    DuckDBStorage,
    database_wal_path,
    replace_database_file,
    transaction,
)


class StockUniverseGovernanceError(DataError):
    """Stock-universe governance failed without replacing the activity database."""


@dataclass(frozen=True)
class TableGovernanceResult:
    """Logical row counts for one governed raw table."""

    dataset: str
    before: int
    removed: int
    after: int


@dataclass(frozen=True)
class StockUniverseGovernanceResult:
    """Successful governance summary."""

    backup: BackupResult
    database_path: Path
    tables: tuple[TableGovernanceResult, ...]
    installed: bool


@dataclass(frozen=True)
class _MetaState:
    counts: tuple[tuple[str, int], ...]
    checkpoints: tuple[tuple[object, ...], ...]


class StockUniverseGovernor:
    """Govern all raw tables in a validated temporary DuckDB copy."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.active_path = resolve_project_path(settings.db_path)
        self.backup_dir = resolve_project_path(settings.backup_dir)

    def govern(self, *, install: bool = True) -> StockUniverseGovernanceResult:
        """Create, govern, validate, and optionally install a candidate database."""
        if not self.active_path.is_file():
            raise StockUniverseGovernanceError("activity database does not exist")
        _assert_external_backup_dir(self.backup_dir)
        candidate_path = self.active_path.with_name(
            f".{self.active_path.name}.stock-universe-{uuid4().hex}.tmp"
        )
        preserve_candidate = False
        try:
            backup = self._create_verified_backup()
            shutil.copy2(backup.path / "database.duckdb", candidate_path)
            storage = DuckDBStorage.from_settings(
                settings_with_database(self.settings, candidate_path)
            )
            storage.validate_schema()
            meta_before = _read_meta_state(storage)
            table_results = tuple(_govern_table(storage, dataset) for dataset in RAW_DATASETS)
            _validate_candidate(storage, meta_before)
            _remove_empty_sidecars(candidate_path)
            if not install:
                preserve_candidate = True
                return StockUniverseGovernanceResult(backup, candidate_path, table_results, False)
            self._replace_activity(candidate_path)
            return StockUniverseGovernanceResult(backup, self.active_path, table_results, True)
        except StockUniverseGovernanceError:
            raise
        except Exception as exc:
            raise StockUniverseGovernanceError("stock-universe governance failed") from exc
        finally:
            if not preserve_candidate:
                _cleanup_candidate(candidate_path)

    def _create_verified_backup(self) -> BackupResult:
        service = DuckDBBackupService(
            self.active_path,
            self.backup_dir,
            timezone=self.settings.timezone,
        )
        backup = service.create_backup(kind="daily")
        service.verify_backup(backup.path)
        return backup

    def _replace_activity(self, candidate_path: Path) -> None:
        lock_path = self.active_path.with_name(self.active_path.name + ".write.lock")
        with SingleWriterLock(lock_path):
            replace_database_file(
                candidate_path,
                self.active_path,
                timezone=self.settings.timezone,
            )


def _govern_table(storage: DuckDBStorage, dataset: str) -> TableGovernanceResult:
    table = _quote_table(dataset)
    with storage.connect() as connection, transaction(connection):
        before = _count_rows(connection, table)
        connection.execute(
            f"DELETE FROM {table} WHERE ts_code IS NULL OR NOT regexp_full_match(ts_code, ?)",
            [TARGET_STOCK_CODE_PATTERN],
        )
        after = _count_rows(connection, table)
    storage.checkpoint()
    return TableGovernanceResult(dataset, before, before - after, after)


def _validate_candidate(storage: DuckDBStorage, meta_before: _MetaState) -> None:
    storage.checkpoint()
    storage.validate_schema()
    with storage.connect(read_only=True) as connection:
        for dataset in RAW_DATASETS:
            table = _quote_table(dataset)
            row = connection.execute(
                f"SELECT COUNT(*) FROM {table} "
                "WHERE ts_code IS NULL OR NOT regexp_full_match(ts_code, ?)",
                [TARGET_STOCK_CODE_PATTERN],
            ).fetchone()
            if row is None or int(row[0]) != 0:
                raise StockUniverseGovernanceError(
                    f"candidate contains out-of-universe rows: dataset={dataset}"
                )
    if _read_meta_state(storage) != meta_before:
        raise StockUniverseGovernanceError("candidate metadata changed during governance")
    _assert_no_wal(storage.db_path)
    lock_path = storage.db_path.with_name(storage.db_path.name + ".write.lock")
    if lock_path.exists():
        raise StockUniverseGovernanceError("candidate write lock remains after governance")


def _read_meta_state(storage: DuckDBStorage) -> _MetaState:
    counts: list[tuple[str, int]] = []
    checkpoints: tuple[tuple[object, ...], ...] = ()
    with storage.connect(read_only=True) as connection:
        for dataset in META_DATASETS:
            counts.append((dataset, _count_rows(connection, _quote_table(dataset))))
        schema = get_table_schema(SYNC_CHECKPOINT_DATASET)
        order_by = ", ".join(_quote_identifier(key) for key in schema.key_columns)
        serialized_columns = ", ".join(
            f"CAST({_quote_identifier(column)} AS VARCHAR)" for column in schema.column_names
        )
        checkpoints = tuple(
            tuple(row)
            for row in connection.execute(
                f"SELECT {serialized_columns} "
                f"FROM {_quote_table(SYNC_CHECKPOINT_DATASET)} ORDER BY {order_by}"
            ).fetchall()
        )
    return _MetaState(tuple(counts), checkpoints)


def _count_rows(connection: Any, table: str) -> int:
    row = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
    if row is None:
        raise StockUniverseGovernanceError("database row count could not be read")
    return int(row[0])


def _assert_external_backup_dir(backup_dir: Path) -> None:
    project_root = PROJECT_ROOT.resolve()
    resolved = backup_dir.resolve()
    if resolved == project_root or project_root in resolved.parents:
        raise StockUniverseGovernanceError("backup directory must be outside the project")


def _assert_no_wal(database_path: Path) -> None:
    wal_path = database_wal_path(database_path)
    if wal_path.exists() and wal_path.stat().st_size:
        raise StockUniverseGovernanceError("candidate WAL remains after checkpoint")


def _remove_empty_sidecars(database_path: Path) -> None:
    _assert_no_wal(database_path)
    database_wal_path(database_path).unlink(missing_ok=True)
    database_path.with_name(database_path.name + ".write.lock").unlink(missing_ok=True)


def _cleanup_candidate(database_path: Path) -> None:
    database_wal_path(database_path).unlink(missing_ok=True)
    database_path.with_name(database_path.name + ".write.lock").unlink(missing_ok=True)
    database_path.unlink(missing_ok=True)


def _quote_identifier(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _quote_table(dataset: str) -> str:
    schema_name, table_name = dataset.split(".", maxsplit=1)
    return f"{_quote_identifier(schema_name)}.{_quote_identifier(table_name)}"
