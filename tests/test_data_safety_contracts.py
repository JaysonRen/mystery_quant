"""Offline protection tests for data-file safety boundaries."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from mystery_quant.data.backup import BackupError, DuckDBBackupService
from mystery_quant.data.lock import LockError, SingleWriterLock
from mystery_quant.data.storage import DuckDBStorage


def test_single_writer_lock_releases_after_body_failure(tmp_path: Path) -> None:
    lock_path = tmp_path / "market.duckdb.write.lock"

    with pytest.raises(RuntimeError):
        with SingleWriterLock(lock_path):
            assert lock_path.is_file()
            raise RuntimeError("body failed")

    assert not lock_path.exists()
    with SingleWriterLock(lock_path):
        assert lock_path.is_file()


def test_live_lock_is_not_removed_when_acquire_times_out(tmp_path: Path) -> None:
    lock_path = tmp_path / "market.duckdb.write.lock"
    lock_path.write_text("pid=4 owner=0123456789abcdef\n", encoding="ascii")

    with pytest.raises(LockError, match="already held"):
        SingleWriterLock(lock_path).acquire()

    assert lock_path.read_text(encoding="ascii") == "pid=4 owner=0123456789abcdef\n"


def test_corrupt_backup_cannot_replace_database(tmp_path: Path) -> None:
    database_path = tmp_path / "market.duckdb"
    backup_dir = tmp_path / "backups"
    storage = DuckDBStorage(database_path)
    storage.initialize()
    service = DuckDBBackupService(database_path, backup_dir)
    result = service.create_backup(
        created_at=datetime(2024, 1, 2, 9, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    original_bytes = database_path.read_bytes()
    (result.path / "database.duckdb").write_bytes(b"corrupt")

    with pytest.raises(BackupError, match="checksum mismatch"):
        service.restore(result.path)

    assert database_path.read_bytes() == original_bytes
