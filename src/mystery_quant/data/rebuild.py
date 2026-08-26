"""Raw-only temporary rebuild and atomic activity-file replacement."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from uuid import uuid4

from mystery_quant.config import Settings, resolve_project_path, settings_with_database
from mystery_quant.data.backup import BackupResult, DuckDBBackupService
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.raw_sync import (
    ProgressCallback,
    RawHistoryResult,
    RawHistorySynchronizer,
    RawSynchronizer,
)
from mystery_quant.data.storage import (
    DuckDBStorage,
    database_wal_path,
    replace_database_file,
)


class RawRebuildError(DataError):
    """Temporary raw-only rebuild failed; the activity database was not replaced."""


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
    ) -> RawRebuildResult:
        """Run a rebuild, optionally stopping after temporary-database validation."""
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        backup = self._create_backup()
        temporary_path, _ = self._resolve_temporary_path(resume_path)
        preserve_temporary = False
        try:
            history = self._sync_temporary(
                temporary_path, start_date, end_date, fetcher, progress_callback
            )
            _raise_for_failed_history(history)
            temporary_storage = DuckDBStorage.from_settings(
                settings_with_database(self.settings, temporary_path)
            )
            temporary_storage.checkpoint()
            temporary_storage.validate_schema()
            _assert_no_failed_runs(temporary_storage)
            _assert_no_wal(temporary_path)
            if install:
                self._replace_activity(temporary_path)
                return RawRebuildResult(backup, history, self.active_path, True)
            _remove_sidecars(temporary_path)
            preserve_temporary = True
            return RawRebuildResult(backup, history, temporary_path, False)
        except RawRebuildError:
            raise
        except Exception as exc:
            raise RawRebuildError("raw-only database rebuild failed") from exc
        finally:
            if not preserve_temporary:
                _cleanup_temporary(temporary_path)

    def _create_backup(self) -> BackupResult | None:
        if not self.active_path.is_file():
            return None
        service = DuckDBBackupService(
            self.active_path,
            resolve_project_path(self.settings.backup_dir),
            timezone=self.settings.timezone,
        )
        return service.create_backup(kind="daily")

    def _resolve_temporary_path(self, resume_path: Path | None) -> tuple[Path, bool]:
        if resume_path is None:
            path = self.active_path.with_name(
                f".{self.active_path.name}.raw-rebuild-{uuid4().hex}.tmp"
            )
            return path, True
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
        return path, False

    def _sync_temporary(
        self,
        temporary_path: Path,
        start_date: date,
        end_date: date,
        fetcher: TushareFetcher | None,
        progress_callback: ProgressCallback | None,
    ) -> RawHistoryResult:
        temporary_settings = settings_with_database(self.settings, temporary_path)
        temporary_storage = DuckDBStorage.from_settings(temporary_settings)
        selected_fetcher = fetcher or TushareFetcher.from_settings(self.settings)
        runner = RawHistorySynchronizer(
            RawSynchronizer(temporary_storage, temporary_settings, progress_callback),
            selected_fetcher,
        )
        return runner.sync_all(start_date, end_date, resume=True)

    def _replace_activity(self, temporary_path: Path) -> None:
        lock_path = self.active_path.with_name(self.active_path.name + ".write.lock")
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
    if row is not None and int(row[0]) != 0:
        raise RawRebuildError("temporary raw-only database has incomplete latest runs")


def _assert_no_wal(database_path: Path) -> None:
    wal_path = database_wal_path(database_path)
    if not wal_path.exists():
        return
    if wal_path.stat().st_size:
        raise RawRebuildError("temporary raw-only database WAL remains after checkpoint")
    wal_path.unlink(missing_ok=True)


def _remove_sidecars(database_path: Path) -> None:
    database_wal_path(database_path).unlink(missing_ok=True)
    database_path.with_name(database_path.name + ".write.lock").unlink(missing_ok=True)


def _cleanup_temporary(database_path: Path) -> None:
    """Remove a failed rebuild database and both known sidecars."""
    _remove_sidecars(database_path)
    database_path.unlink(missing_ok=True)
