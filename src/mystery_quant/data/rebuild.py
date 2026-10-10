"""Raw-only temporary rebuild and atomic activity-file replacement."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast
from uuid import uuid4

from mystery_quant.config import (
    PROJECT_ROOT,
    Settings,
    resolve_project_path,
    settings_with_database,
)
from mystery_quant.constants import RAW_DATASETS, STOCK_BASIC_DATASET, SYNC_RUN_DATASET
from mystery_quant.data.backup import BackupResult, DuckDBBackupService
from mystery_quant.data.database_files import (
    database_lock_path,
    database_wal_path,
    replace_database_file,
)
from mystery_quant.data.exceptions import DataConfigurationError, DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.raw_sync import (
    PreflightCallback,
    ProgressCallback,
    RawHistoryResult,
    RawHistorySynchronizer,
    RawPreflightError,
    RawSynchronizer,
)
from mystery_quant.data.storage import DuckDBStorage


class RawRebuildError(DataError):
    """Temporary raw-only rebuild failed; the activity database was not replaced."""

    def __init__(self, message: str, *, resume_path: Path | None = None) -> None:
        """Initialize a rebuild failure and an optional resumable database path.

        Args:
            message: Safe failure message.
            resume_path: Temporary database that can be resumed, when available.

        """
        super().__init__(message)
        self.resume_path = resume_path


@dataclass(frozen=True)
class RawRebuildResult:
    """Successful rebuild summary."""

    backup: BackupResult | None
    history: RawHistoryResult
    database_path: Path
    installed: bool = True


class RawDatabaseRebuilder:
    """Build a new raw-only database and atomically replace the activity file."""

    def __init__(self, settings: Settings) -> None:
        """Initialize a rebuilder from resolved project settings.

        Args:
            settings: Project settings containing the active database location.

        """
        self.settings = settings
        self.active_path = resolve_project_path(settings.db_path)

    def rebuild(
        self,
        start_date: date,
        end_date: date,
        *,
        fetcher: TushareFetcher | None = None,
        resume_path: Path | None = None,
        progress_callback: ProgressCallback | None = None,
        install: bool = True,
        preflight: bool = True,
        reuse_existing: bool = True,
        refresh_stock_basic: bool = False,
        preflight_callback: PreflightCallback | None = None,
    ) -> RawRebuildResult:
        """Run a rebuild, optionally stopping after temporary-database validation."""
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        if resume_path is not None and not reuse_existing:
            raise ValueError("--fresh cannot be used with --resume-path")
        temporary_path, is_resume = self._resolve_temporary_path(resume_path)
        preserve_temporary = is_resume
        temporary_ready = False
        backup: BackupResult | None = None
        try:
            if is_resume:
                self._validate_resume_temporary(temporary_path, start_date, end_date)
            backup = self._create_backup()
            if not is_resume:
                self._seed_temporary(temporary_path, backup, reuse_existing)
                if reuse_existing and self.active_path.is_file():
                    _validate_resume_range(
                        DuckDBStorage.from_settings(
                            settings_with_database(self.settings, temporary_path)
                        ),
                        start_date,
                        end_date,
                        self.settings.final_backfill_date or end_date,
                        error_message=(
                            "activity database range is incompatible; use --fresh "
                            "for a new full-range rebuild"
                        ),
                    )
            temporary_ready = True
            history = self._sync_temporary(
                temporary_path,
                start_date,
                end_date,
                fetcher,
                progress_callback,
                preflight,
                refresh_stock_basic,
                preflight_callback,
            )
            _raise_for_failed_history(history)
            self._validate_temporary(temporary_path)
            if install:
                self._replace_activity(temporary_path)
                preserve_temporary = False
                return RawRebuildResult(backup, history, self.active_path, True)
            _remove_sidecars(temporary_path)
            preserve_temporary = True
            return RawRebuildResult(backup, history, temporary_path, False)
        except RawPreflightError:
            raise
        except RawRebuildError as exc:
            if temporary_ready and _make_resumable(temporary_path, self.settings.timezone):
                preserve_temporary = True
                if exc.resume_path is not None:
                    raise
                raise RawRebuildError(str(exc), resume_path=temporary_path) from exc
            raise
        except DataConfigurationError as exc:
            raise RawRebuildError("raw-only database rebuild failed") from exc
        except KeyboardInterrupt as exc:
            if temporary_ready and _make_resumable(temporary_path, self.settings.timezone):
                preserve_temporary = True
                # 取消仍按原异常传播，同时向 CLI 暴露已校验的恢复原件。
                exc.__dict__["resume_path"] = temporary_path
            raise
        except Exception as exc:
            if temporary_ready and _make_resumable(temporary_path, self.settings.timezone):
                preserve_temporary = True
                raise RawRebuildError(
                    "raw-only database rebuild failed", resume_path=temporary_path
                ) from exc
            raise RawRebuildError("raw-only database rebuild failed") from exc
        finally:
            if not preserve_temporary:
                _cleanup_temporary(temporary_path)

    def _create_backup(self) -> BackupResult | None:
        if not self.active_path.is_file():
            return None
        backup_dir = resolve_project_path(self.settings.backup_dir).resolve()
        if backup_dir.is_relative_to(PROJECT_ROOT.resolve()):
            raise RawRebuildError("backup directory must be outside the project")
        service = DuckDBBackupService(
            self.active_path,
            backup_dir,
            timezone=self.settings.timezone,
        )
        backup = service.create_backup(kind="daily")
        service.verify_backup(backup.path)
        return backup

    def _resolve_temporary_path(self, resume_path: Path | None) -> tuple[Path, bool]:
        if resume_path is None:
            path = self.active_path.with_name(
                f".{self.active_path.name}.raw-rebuild-{uuid4().hex}.tmp"
            )
            return path, False
        path = resolve_project_path(resume_path).resolve()
        active = self.active_path.resolve()
        if path == active or path.parent != active.parent:
            raise RawRebuildError("resume path must be a sibling of the activity database")
        if not path.name.startswith(f".{active.name}.raw-rebuild-") or not path.name.endswith(
            ".tmp"
        ):
            raise RawRebuildError("resume path is not an approved raw rebuild artifact")
        if not path.is_file():
            raise RawRebuildError("resume path does not exist")
        return path, True

    def _seed_temporary(
        self,
        temporary_path: Path,
        backup: BackupResult | None,
        reuse_existing: bool,
    ) -> None:
        temporary_path.parent.mkdir(parents=True, exist_ok=True)
        if reuse_existing and self.active_path.is_file():
            if backup is None:
                raise RawRebuildError("active database backup is unavailable")
            source_path = backup.path / "database.duckdb"
            try:
                shutil.copy2(source_path, temporary_path)
            except OSError as exc:
                raise RawRebuildError(
                    "activity database could not be copied to temporary path"
                ) from exc
        temporary_storage = DuckDBStorage.from_settings(
            settings_with_database(self.settings, temporary_path)
        )
        temporary_storage.initialize()
        temporary_storage.validate_schema()

    def _validate_resume_temporary(
        self, temporary_path: Path, start_date: date, end_date: date
    ) -> None:
        lock_path = database_lock_path(temporary_path)
        if lock_path.exists():
            raise RawRebuildError("resume path has a write lock")
        _assert_no_wal(temporary_path)
        temporary_storage = DuckDBStorage.from_settings(
            settings_with_database(self.settings, temporary_path)
        )
        temporary_storage.validate_schema()
        _validate_resume_range(
            temporary_storage,
            start_date,
            end_date,
            self.settings.final_backfill_date or end_date,
        )

    def _validate_temporary(self, temporary_path: Path) -> None:
        temporary_storage = DuckDBStorage.from_settings(
            settings_with_database(self.settings, temporary_path)
        )
        temporary_storage.checkpoint()
        temporary_storage.validate_schema()
        _assert_no_failed_runs(temporary_storage)
        _assert_no_wal(temporary_path)

    def _sync_temporary(
        self,
        temporary_path: Path,
        start_date: date,
        end_date: date,
        fetcher: TushareFetcher | None,
        progress_callback: ProgressCallback | None,
        preflight: bool,
        refresh_stock_basic: bool,
        preflight_callback: PreflightCallback | None,
    ) -> RawHistoryResult:
        temporary_settings = settings_with_database(self.settings, temporary_path)
        temporary_storage = DuckDBStorage.from_settings(temporary_settings)
        selected_fetcher = fetcher or TushareFetcher.from_settings(self.settings)
        runner = RawHistorySynchronizer(
            RawSynchronizer(temporary_storage, temporary_settings, progress_callback),
            selected_fetcher,
        )
        return runner.sync_all(
            start_date,
            end_date,
            resume=True,
            refresh_stock_basic=refresh_stock_basic,
            preflight=preflight,
            preflight_callback=preflight_callback,
        )

    def _replace_activity(self, temporary_path: Path) -> None:
        lock_path = database_lock_path(self.active_path)
        with SingleWriterLock(lock_path):
            replace_database_file(
                temporary_path,
                self.active_path,
                timezone=self.settings.timezone,
            )


def list_rebuild_artifacts(active_path: Path) -> tuple[Path, ...]:
    """List possible interrupted rebuild files without modifying them."""
    prefix = f".{active_path.name}.raw-rebuild-"
    return tuple(
        sorted(path for path in active_path.parent.glob(f"{prefix}*.tmp*") if path.is_file())
    )


def _raise_for_failed_history(history: RawHistoryResult) -> None:
    if history.status == "succeeded":
        return
    failed = next((result for result in history.results if result.status == "failed"), None)
    if failed is None:
        raise RawRebuildError("raw history contains failed interface runs")
    failed_date = failed.failed_date.isoformat() if failed.failed_date is not None else "unknown"
    raise RawRebuildError(
        "raw history contains failed interface run: "
        f"dataset={failed.dataset} error_type={failed.error_type or 'unknown'} "
        f"failed_date={failed_date}"
    )


def _assert_no_failed_runs(storage: DuckDBStorage) -> None:
    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            "SELECT COUNT(*) FROM (SELECT status, ROW_NUMBER() OVER "
            "(PARTITION BY dataset ORDER BY started_at DESC, run_id DESC) AS row_number "
            'FROM "meta"."sync_run") WHERE row_number = 1 AND status <> ?',
            ["succeeded"],
        ).fetchone()
    if row is not None and cast(int, row[0]) != 0:
        raise RawRebuildError("temporary raw-only database has incomplete latest runs")


def _validate_resume_range(
    storage: DuckDBStorage,
    start_date: date,
    end_date: date,
    snapshot_date: date,
    *,
    error_message: str = "resume path range is incompatible with requested range",
) -> None:
    """Reject a resume artifact whose latest run cannot cover the requested range."""
    placeholders = ", ".join("?" for _ in RAW_DATASETS)
    schema_name, table_name = SYNC_RUN_DATASET.split(".", maxsplit=1)
    sync_run_table = f'"{schema_name}"."{table_name}"'
    query = (
        "SELECT dataset, requested_start, requested_end FROM ("
        "SELECT dataset, requested_start, requested_end, "
        "ROW_NUMBER() OVER (PARTITION BY dataset ORDER BY started_at DESC, run_id DESC) "
        f"AS row_number FROM {sync_run_table} "
        f"WHERE dataset IN ({placeholders})"
        ") WHERE row_number = 1"
    )
    with storage.connect(read_only=True) as connection:
        rows = connection.execute(query, list(RAW_DATASETS)).fetchall()
    latest_by_dataset = {
        str(dataset): (requested_start, requested_end)
        for dataset, requested_start, requested_end in rows
    }
    if set(latest_by_dataset) != set(RAW_DATASETS):
        raise RawRebuildError(error_message)

    for dataset in RAW_DATASETS:
        requested_start, requested_end = latest_by_dataset[dataset]
        if dataset == STOCK_BASIC_DATASET:
            compatible = requested_start == snapshot_date and requested_end == snapshot_date
        else:
            compatible = (
                isinstance(requested_start, date)
                and isinstance(requested_end, date)
                and requested_start <= start_date
                and requested_end >= end_date
            )
        if not compatible:
            raise RawRebuildError(error_message)


def _assert_no_wal(database_path: Path) -> None:
    wal_path = database_wal_path(database_path)
    if not wal_path.exists():
        return
    if wal_path.stat().st_size:
        raise RawRebuildError("temporary raw-only database WAL remains after checkpoint")
    wal_path.unlink(missing_ok=True)


def _make_resumable(database_path: Path, timezone: str) -> bool:
    """Checkpoint and validate a temporary file before advertising its resume path."""
    try:
        storage = DuckDBStorage(database_path, timezone=timezone)
        storage.checkpoint()
        storage.validate_schema()
        _assert_no_wal(database_path)
        database_lock_path(database_path).unlink(missing_ok=True)
    except (DataError, OSError):
        return False
    return True


def _remove_sidecars(database_path: Path) -> None:
    database_wal_path(database_path).unlink(missing_ok=True)
    database_lock_path(database_path).unlink(missing_ok=True)


def _cleanup_temporary(database_path: Path) -> None:
    """Remove a failed rebuild database and both known sidecars."""
    _remove_sidecars(database_path)
    database_path.unlink(missing_ok=True)
