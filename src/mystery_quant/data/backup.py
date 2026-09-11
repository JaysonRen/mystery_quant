"""Consistent DuckDB backup, restore, validation, and retention operations."""

from __future__ import annotations

import logging
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import Final
from uuid import uuid4
from zoneinfo import ZoneInfo

from mystery_quant.data.backup_artifacts import (
    DATABASE_NAME as _DATABASE_NAME,
)
from mystery_quant.data.backup_artifacts import (
    MANIFEST_NAME as _MANIFEST_NAME,
)
from mystery_quant.data.backup_artifacts import (
    BackupError,
)
from mystery_quant.data.backup_artifacts import (
    build_manifest as _build_manifest,
)
from mystery_quant.data.backup_artifacts import (
    file_digest as _file_digest,
)
from mystery_quant.data.backup_artifacts import (
    read_manifest as _read_manifest,
)
from mystery_quant.data.backup_artifacts import (
    resolve_artifact_path as _resolve_artifact_path,
)
from mystery_quant.data.backup_artifacts import (
    validate_manifest as _validate_manifest_artifact,
)
from mystery_quant.data.backup_artifacts import (
    verify_file as _verify_file,
)
from mystery_quant.data.backup_artifacts import (
    write_manifest as _write_manifest,
)
from mystery_quant.data.database_files import (
    checkpoint_database,
    database_lock_path,
    database_wal_path,
    load_duckdb,
    replace_database_file,
)
from mystery_quant.data.lock import SingleWriterLock

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BackupResult:
    """Redacted result for one successful backup."""

    path: Path
    manifest_path: Path
    kind: str
    created_at: datetime
    sha256: str


@dataclass(frozen=True)
class RestoreResult:
    """Redacted result for one successful restore."""

    backup_path: Path
    database_path: Path
    created_at: datetime
    sha256: str


_RETENTION_LIMITS: Final[Mapping[str, int]] = {"daily": 7, "monthly": 3}


class DuckDBBackupService:
    """Perform lock-protected backup and restore operations for one DuckDB file."""

    def __init__(
        self,
        database_path: Path,
        backup_dir: Path,
        *,
        timezone: str = "Asia/Shanghai",
        lock_path: Path | None = None,
    ) -> None:
        """Initialize backup paths and the associated single-writer lock.

        Args:
            database_path: Active DuckDB main-file path.
            backup_dir: Directory containing backup artifact directories.
            timezone: Timezone used for backup timestamps and DuckDB sessions.
            lock_path: Optional lock path; defaults to the database sidecar path.

        """
        self.database_path = database_path
        self.backup_dir = backup_dir
        self.timezone = timezone
        self.lock_path = lock_path or database_lock_path(database_path)

    def create_backup(
        self,
        *,
        kind: str = "daily",
        created_at: datetime | None = None,
    ) -> BackupResult:
        """Create a consistent backup and apply the configured retention policy."""
        _validate_kind(kind)
        timestamp = _normalize_datetime(created_at, self.timezone)
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        final_path = self._new_artifact_path(kind, timestamp)
        temporary_path = Path(mkdtemp(prefix=f".{final_path.name}.tmp-", dir=self.backup_dir))
        try:
            with SingleWriterLock(self.lock_path):
                checksum, size = self._snapshot_database(temporary_path)
                manifest = _build_manifest(kind, timestamp, checksum, size)
                _write_manifest(temporary_path / _MANIFEST_NAME, manifest)
                _fsync_file(temporary_path / _DATABASE_NAME)
                _fsync_file(temporary_path / _MANIFEST_NAME)
                temporary_path.replace(final_path)
                self._prune_locked(protected_path=final_path)
        except BackupError:
            raise
        except Exception as exc:
            logger.exception("database backup failed")
            raise BackupError("database backup failed") from exc
        finally:
            if temporary_path.exists():
                shutil.rmtree(temporary_path)
        return BackupResult(
            path=final_path,
            manifest_path=final_path / _MANIFEST_NAME,
            kind=kind,
            created_at=timestamp,
            sha256=checksum,
        )

    def verify_backup(self, backup_path: Path) -> str:
        """Independently validate a backup manifest and database checksum."""
        artifact_path = _resolve_artifact_path(backup_path)
        manifest = _read_manifest(artifact_path / _MANIFEST_NAME)
        _, checksum, size = _validate_manifest(manifest)
        _verify_file(artifact_path / _DATABASE_NAME, checksum, size)
        return checksum

    def restore(self, backup_path: Path) -> RestoreResult:
        """Validate a backup and restore it atomically without clobbering on failure."""
        artifact_path = _resolve_artifact_path(backup_path)
        with SingleWriterLock(self.lock_path):
            manifest = _read_manifest(artifact_path / _MANIFEST_NAME)
            created_at, checksum, size = _validate_manifest(manifest)
            backup_database = artifact_path / _DATABASE_NAME
            _verify_file(backup_database, checksum, size)
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            staged_database = self.database_path.with_name(
                f".{self.database_path.name}.restore-{uuid4().hex}.tmp"
            )
            try:
                shutil.copy2(backup_database, staged_database)
                _verify_file(staged_database, checksum, size)
                _validate_duckdb_file(staged_database)
                replace_database_file(
                    staged_database,
                    self.database_path,
                    timezone=self.timezone,
                )
            except BackupError:
                raise
            except Exception as exc:
                logger.exception("database restore failed")
                raise BackupError("database restore failed") from exc
            finally:
                staged_database.unlink(missing_ok=True)
        return RestoreResult(artifact_path, self.database_path, created_at, checksum)

    def prune(self) -> tuple[Path, ...]:
        """Delete recognized daily or monthly backups beyond retention limits."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        with SingleWriterLock(self.lock_path):
            return self._prune_locked()

    def _snapshot_database(self, temporary_path: Path) -> tuple[str, int]:
        """Checkpoint the database, close connections, and copy its main file."""
        if not self.database_path.is_file():
            raise BackupError("database file does not exist")
        try:
            checkpoint_database(self.database_path, timezone=self.timezone)
        except Exception as exc:
            logger.exception("database checkpoint failed")
            raise BackupError("database checkpoint failed") from exc
        wal_path = database_wal_path(self.database_path)
        if wal_path.exists() and wal_path.stat().st_size:
            raise BackupError("database WAL remains after checkpoint")

        destination = temporary_path / _DATABASE_NAME
        try:
            shutil.copy2(self.database_path, destination)
            return _file_digest(destination)
        except OSError as exc:
            raise BackupError("database snapshot failed") from exc

    def _new_artifact_path(self, kind: str, timestamp: datetime) -> Path:
        """Generate a target directory path that cannot overwrite an artifact."""
        stamp = timestamp.strftime("%Y%m%dT%H%M%S%f")
        base = self.backup_dir / f"{kind}-{stamp}"
        if not base.exists():
            return base
        return self.backup_dir / f"{kind}-{stamp}-{uuid4().hex[:8]}"

    def _prune_locked(self, *, protected_path: Path | None = None) -> tuple[Path, ...]:
        """Apply daily and monthly retention while the write lock is held."""
        removed: list[Path] = []
        for kind, limit in _RETENTION_LIMITS.items():
            artifacts = self._artifacts(kind)
            protected = [artifact for artifact, _ in artifacts if artifact == protected_path]
            retained = (
                protected
                + [artifact for artifact, _ in artifacts if artifact != protected_path][
                    : limit - len(protected)
                ]
            )
            retained_paths = set(retained)
            for artifact, _ in artifacts:
                if artifact in retained_paths:
                    continue
                if artifact.parent != self.backup_dir:
                    continue
                shutil.rmtree(artifact)
                removed.append(artifact)
        return tuple(removed)

    def _artifacts(self, kind: str) -> list[tuple[Path, datetime]]:
        """Read direct child artifacts of one kind with valid manifests."""
        artifacts: list[tuple[Path, datetime]] = []
        if not self.backup_dir.is_dir():
            return artifacts
        for path in self.backup_dir.iterdir():
            if not path.is_dir() or not path.name.startswith(f"{kind}-"):
                continue
            try:
                manifest = _read_manifest(path / _MANIFEST_NAME)
                created_at, _, _ = _validate_manifest(manifest)
            except BackupError:
                logger.warning("skipping invalid backup artifact")
                continue
            artifacts.append((path, created_at))
        artifacts.sort(key=lambda item: item[1], reverse=True)
        return artifacts


def _validate_kind(kind: str) -> None:
    """Validate that the backup kind is daily or monthly."""
    if kind not in _RETENTION_LIMITS:
        raise ValueError("backup kind must be daily or monthly")


def _normalize_datetime(value: datetime | None, timezone: str) -> datetime:
    """Normalize a backup timestamp to the project timezone."""
    zone = ZoneInfo(timezone)
    resolved = value or datetime.now(zone)
    if resolved.tzinfo is None:
        return resolved.replace(tzinfo=zone)
    return resolved.astimezone(zone)


def _validate_manifest(manifest: Mapping[str, object]) -> tuple[datetime, str, int]:
    """Validate manifest fields and the artifact filename."""
    return _validate_manifest_artifact(manifest, _RETENTION_LIMITS)


def _validate_duckdb_file(path: Path) -> None:
    """Open a staged restore file read-only to validate it can be queried."""
    duckdb = load_duckdb()
    try:
        connection = duckdb.connect(str(path), read_only=True)
        try:
            connection.execute("SELECT COUNT(*) FROM information_schema.tables").fetchone()
        finally:
            connection.close()
    except Exception as exc:
        raise BackupError("restored database validation failed") from exc


def _fsync_file(path: Path) -> None:
    """Flush a written file to the operating system."""
    try:
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())
    except OSError as exc:
        raise BackupError("backup durability flush failed") from exc
