"""DuckDB 一致性备份、校验恢复和备份保留策略。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import mkdtemp
from typing import Final, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from mystery_quant.data.database_files import (
    checkpoint_database,
    database_wal_path,
    load_duckdb,
    replace_database_file,
)
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock

logger = logging.getLogger(__name__)


class BackupError(DataError):
    """备份或恢复操作失败。"""


@dataclass(frozen=True)
class BackupResult:
    """一次成功备份的脱敏结果。"""

    path: Path
    manifest_path: Path
    kind: str
    created_at: datetime
    sha256: str


@dataclass(frozen=True)
class RestoreResult:
    """一次成功恢复的脱敏结果。"""

    backup_path: Path
    database_path: Path
    created_at: datetime
    sha256: str


_MANIFEST_NAME: Final[str] = "manifest.json"
_DATABASE_NAME: Final[str] = "database.duckdb"
_MANIFEST_VERSION: Final[int] = 1
_CHECKSUM_CHUNK_SIZE: Final[int] = 1024 * 1024
_RETENTION_LIMITS: Final[Mapping[str, int]] = {"daily": 7, "monthly": 3}


class DuckDBBackupService:
    """对单个 DuckDB 文件执行受锁保护的备份和恢复。"""

    def __init__(
        self,
        database_path: Path,
        backup_dir: Path,
        *,
        timezone: str = "Asia/Shanghai",
        lock_path: Path | None = None,
    ) -> None:
        self.database_path = database_path
        self.backup_dir = backup_dir
        self.timezone = timezone
        self.lock_path = lock_path or database_path.with_name(database_path.name + ".write.lock")

    def create_backup(
        self,
        *,
        kind: str = "daily",
        created_at: datetime | None = None,
    ) -> BackupResult:
        """生成一致性备份并执行已配置的保留策略。"""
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
        """校验备份后原子恢复，任何校验失败都不覆盖目标数据库。"""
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
        """删除超出日/月保留数量的已识别备份。"""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        with SingleWriterLock(self.lock_path):
            return self._prune_locked()

    def _snapshot_database(self, temporary_path: Path) -> tuple[str, int]:
        """在连接关闭后复制已 checkpoint 的数据库文件。"""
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
        """生成不会覆盖已有备份的目标目录。"""
        stamp = timestamp.strftime("%Y%m%dT%H%M%S%f")
        base = self.backup_dir / f"{kind}-{stamp}"
        if not base.exists():
            return base
        return self.backup_dir / f"{kind}-{stamp}-{uuid4().hex[:8]}"

    def _prune_locked(self, *, protected_path: Path | None = None) -> tuple[Path, ...]:
        """在已经持有写锁时执行安全的日/月保留清理。"""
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
        """读取指定类型且 manifest 有效的直接子目录。"""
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
    """验证备份类型只允许日备份或月备份。"""
    if kind not in _RETENTION_LIMITS:
        raise ValueError("backup kind must be daily or monthly")


def _normalize_datetime(value: datetime | None, timezone: str) -> datetime:
    """将备份时间规范化到项目时区。"""
    zone = ZoneInfo(timezone)
    resolved = value or datetime.now(zone)
    if resolved.tzinfo is None:
        return resolved.replace(tzinfo=zone)
    return resolved.astimezone(zone)


def _build_manifest(kind: str, created_at: datetime, checksum: str, size: int) -> dict[str, object]:
    """生成不含路径、凭据和请求信息的 manifest。"""
    return {
        "format_version": _MANIFEST_VERSION,
        "kind": kind,
        "created_at": created_at.isoformat(),
        "database_file": _DATABASE_NAME,
        "size_bytes": size,
        "sha256": checksum,
    }


def _write_manifest(path: Path, manifest: Mapping[str, object]) -> None:
    """以稳定 JSON 格式写入 manifest。"""
    try:
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(manifest, stream, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except OSError as exc:
        raise BackupError("backup manifest could not be written") from exc


def _read_manifest(path: Path) -> Mapping[str, object]:
    """读取并解析 manifest，解析失败不泄露底层路径。"""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BackupError("backup manifest is invalid") from exc
    if not isinstance(value, dict):
        raise BackupError("backup manifest is invalid")
    return cast(Mapping[str, object], value)


def _validate_manifest(manifest: Mapping[str, object]) -> tuple[datetime, str, int]:
    """验证 manifest 字段和安全文件名。"""
    if manifest.get("format_version") != _MANIFEST_VERSION:
        raise BackupError("backup manifest version is unsupported")
    if manifest.get("database_file") != _DATABASE_NAME:
        raise BackupError("backup manifest database file is invalid")
    kind = manifest.get("kind")
    if not isinstance(kind, str) or kind not in _RETENTION_LIMITS:
        raise BackupError("backup manifest kind is invalid")
    created_value = manifest.get("created_at")
    checksum = manifest.get("sha256")
    size = manifest.get("size_bytes")
    if not isinstance(created_value, str) or not isinstance(checksum, str):
        raise BackupError("backup manifest fields are invalid")
    if len(checksum) != 64 or any(char not in "0123456789abcdef" for char in checksum):
        raise BackupError("backup manifest checksum is invalid")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        raise BackupError("backup manifest size is invalid")
    try:
        created_at = datetime.fromisoformat(created_value)
    except ValueError as exc:
        raise BackupError("backup manifest timestamp is invalid") from exc
    return created_at, checksum, size


def _resolve_artifact_path(value: Path) -> Path:
    """解析备份目录或其 manifest 路径。"""
    path = value.parent if value.is_file() and value.name == _MANIFEST_NAME else value
    if not path.is_dir():
        raise BackupError("backup artifact does not exist")
    return path


def _verify_file(path: Path, expected_checksum: str, expected_size: int) -> None:
    """校验备份文件大小和 SHA-256。"""
    if not path.is_file():
        raise BackupError("backup database file does not exist")
    actual_checksum, actual_size = _file_digest(path)
    if actual_size != expected_size or actual_checksum != expected_checksum:
        raise BackupError("backup database checksum mismatch")


def _file_digest(path: Path) -> tuple[str, int]:
    """分块计算文件 SHA-256 和字节数。"""
    digest = hashlib.sha256()
    size = 0
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(_CHECKSUM_CHUNK_SIZE):
                digest.update(chunk)
                size += len(chunk)
    except OSError as exc:
        raise BackupError("backup file could not be read") from exc
    return digest.hexdigest(), size


def _validate_duckdb_file(path: Path) -> None:
    """用只读 DuckDB 连接验证恢复暂存文件可打开。"""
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
    """将已写文件刷新到操作系统。"""
    try:
        with path.open("r+b") as stream:
            os.fsync(stream.fileno())
    except OSError as exc:
        raise BackupError("backup durability flush failed") from exc
