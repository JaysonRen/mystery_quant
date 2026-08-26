"""Checkpoint, operational-safety, and atomic-rebuild tests."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import call, patch

import pandas as pd
import pytest
from conftest import FakeTushareClient
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    RAW_DATASETS,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_DAILY_DATASET,
    SYNC_CHECKPOINT_DATASET,
)
from mystery_quant.data.backup import BackupError, DuckDBBackupService
from mystery_quant.data.exceptions import DataError, SyncError
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.lock import LockError, SingleWriterLock
from mystery_quant.data.raw_sync import DateEndpoint, RawHistorySynchronizer, RawSynchronizer
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.rebuild import (
    RawDatabaseRebuilder,
    RawRebuildError,
    list_rebuild_artifacts,
)
from mystery_quant.data.schemas import TABLE_SCHEMAS, get_table_schema
from mystery_quant.data.storage import (
    DuckDBStorage,
    database_wal_path,
    replace_database_file,
    transaction,
)


def _empty_frame(dataset: str) -> pd.DataFrame:
    return pd.DataFrame(columns=get_table_schema(dataset).column_names)


def _daily_frame(trade_date: date = date(2020, 1, 2)) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    return pd.DataFrame(
        [
            [
                "600000.SH",
                trade_date,
                20.0,
                21.0,
                19.0,
                20.0,
                19.0,
                1.0,
                5.0,
                100.0,
                2000.0,
            ]
        ],
        columns=list(schema.column_names),
    )


def _duplicate_daily_frame() -> pd.DataFrame:
    return pd.concat([_daily_frame(), _daily_frame()], ignore_index=True)


def test_date_checkpoint_resumes_from_next_partition(storage, test_settings) -> None:
    calls: list[tuple[date, int]] = []
    should_fail = True

    def fetch(request: DateRequest) -> pd.DataFrame:
        nonlocal should_fail
        calls.append((request.trade_date, request.offset))
        if request.trade_date == date(2020, 1, 2) and should_fail:
            should_fail = False
            raise SyncError("temporary provider failure", provider_error_category="transport")
        return _empty_frame(STOCK_DAILY_DATASET)

    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, fetch)
    first = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 1), date(2020, 1, 3)
    )
    assert first.status == STATUS_FAILED

    second = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 1), date(2020, 1, 3)
    )
    assert second.status == STATUS_SUCCEEDED
    assert calls == [
        (date(2020, 1, 1), 0),
        (date(2020, 1, 2), 0),
        (date(2020, 1, 2), 0),
        (date(2020, 1, 3), 0),
    ]
    with storage.connect(read_only=True) as connection:
        checkpoint = connection.execute(
            f"SELECT last_success_date, last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} "
            "WHERE dataset = 'raw.stock_daily'"
        ).fetchone()
    assert checkpoint == (date(2020, 1, 3), None)


def test_page_checkpoint_resumes_at_last_successful_offset(storage, test_settings) -> None:
    first_page = _daily_frame()
    client = FakeTushareClient({"daily": [first_page, SyncError("page failed")]})
    fetcher = TushareFetcher(client)
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 1, fetcher.fetch_daily)

    first = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )
    assert first.status == STATUS_FAILED
    with storage.connect(read_only=True) as connection:
        checkpoint = connection.execute(
            f"SELECT last_success_date, last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} "
            "WHERE dataset = 'raw.stock_daily'"
        ).fetchone()
    assert checkpoint == (date(2020, 1, 2), "1")

    second = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )
    assert second.status == STATUS_SUCCEEDED
    assert [params["offset"] for _, params in client.calls] == [0, 1, 1]
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET} "
            "WHERE dataset = 'raw.stock_daily' AND partition_date = '2020-01-02' "
            "ORDER BY observed_at DESC LIMIT 1"
        ).fetchone()
    assert observation == ("rows_observed",)


def test_sync_all_continues_after_a_failed_endpoint(storage, test_settings) -> None:
    endpoint_names = [
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]
    client = FakeTushareClient(
        {
            "stock_basic": [RuntimeError("provider down")],
            **{name: [pd.DataFrame()] for name in endpoint_names},
        }
    )
    history = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    ).sync_all(date(2020, 1, 2), date(2020, 1, 2))

    assert history.status == STATUS_FAILED
    assert len(history.results) == 8
    assert history.results[0].status == STATUS_FAILED
    assert all(result.status == STATUS_SUCCEEDED for result in history.results[1:])
    assert [name for name, _ in client.calls] == ["stock_basic", *endpoint_names]


def test_readiness_failure_is_cleared_by_a_later_success(storage, test_settings) -> None:
    invalid = _duplicate_daily_frame()
    client = FakeTushareClient({"daily": [invalid, _daily_frame()]})
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily)
    synchronizer = RawSynchronizer(storage, test_settings)

    first = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert first.status == STATUS_FAILED
    assert ReadinessChecker(storage).check().ready is False

    second = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert second.status == STATUS_SUCCEEDED
    report = ReadinessChecker(storage).check()
    assert report.ready is True
    assert report.failed_runs == 0


def test_readiness_blocks_when_the_latest_run_fails(storage, test_settings) -> None:
    invalid = _duplicate_daily_frame()
    client = FakeTushareClient({"daily": [invalid, _daily_frame(), invalid]})
    endpoint = DateEndpoint(
        STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily, short_page_is_final=True
    )
    synchronizer = RawSynchronizer(storage, test_settings)

    first = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    second = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert first.status == STATUS_FAILED
    assert second.status == STATUS_SUCCEEDED
    assert (
        synchronizer.sync_date_endpoint(
            endpoint, date(2020, 1, 2), date(2020, 1, 2), resume=False
        ).status
        == STATUS_FAILED
    )

    report = ReadinessChecker(storage).check()
    assert report.ready is False
    assert report.failed_runs == 1


def test_provider_interval_applies_to_retry_and_success(storage, test_settings) -> None:
    settings = test_settings.model_copy(update={"max_retries": 1, "request_interval_seconds": 0.25})
    attempts = 0

    def fetch(_: DateRequest) -> pd.DataFrame:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SyncError("retry me", provider_error_category="transport")
        return _empty_frame(STOCK_DAILY_DATASET)

    with patch("mystery_quant.data.pagination.sleep") as mocked_sleep:
        result = RawSynchronizer(storage, settings).sync_date_endpoint(
            DateEndpoint(STOCK_DAILY_DATASET, 2, fetch), date(2020, 1, 2), date(2020, 1, 2)
        )
    assert result.status == STATUS_SUCCEEDED
    assert mocked_sleep.call_args_list == [call(0.25), call(0.25)]


def test_vendor_truncated_page_is_a_pagination_failure(storage, test_settings) -> None:
    page = _daily_frame()
    offsets: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        offsets.append(request.offset)
        return page

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, fetch, short_page_is_final=False),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert result.status == STATUS_FAILED
    assert result.error_type == "pagination_failure"
    assert offsets == [0, 1]
    assert result.rows_written == 1


def test_dead_lock_is_removed_but_live_lock_is_protected(tmp_path: Path) -> None:
    dead_path = tmp_path / "dead.lock"
    dead_path.write_text("pid=2147483647 owner=" + "a" * 32 + "\n", encoding="ascii")
    dead_lock = SingleWriterLock(dead_path)
    with patch("mystery_quant.data.lock._process_is_alive", return_value=False):
        dead_lock.acquire()
    dead_lock.release()
    assert not dead_path.exists()

    live_path = tmp_path / "live.lock"
    live_path.write_text(f"pid={os.getpid()} owner={'b' * 32}\n", encoding="ascii")
    with pytest.raises(LockError, match="already held"):
        SingleWriterLock(live_path).acquire()
    assert live_path.exists()


def test_storage_releases_lock_when_connection_close_fails(storage) -> None:
    class CloseFailConnection:
        def execute(self, _: str) -> None:
            return None

        def close(self) -> None:
            raise RuntimeError("close failed")

    class CloseFailDuckDB:
        def connect(self, _: str, *, read_only: bool) -> CloseFailConnection:
            return CloseFailConnection()

    lock_path = storage.db_path.with_name(storage.db_path.name + ".write.lock")
    replacement = patch("mystery_quant.data.storage.load_duckdb", return_value=CloseFailDuckDB())
    with replacement, pytest.raises(DataError, match="could not be closed"), storage.connect():
        pass
    assert not lock_path.exists()


def test_storage_releases_lock_after_operation_failure(storage) -> None:
    lock_path = storage.db_path.with_name(storage.db_path.name + ".write.lock")
    with pytest.raises(RuntimeError, match="expected test failure"), storage.connect():
        raise RuntimeError("expected test failure")
    assert not lock_path.exists()


def test_registry_drives_supplier_fields_for_all_raw_datasets() -> None:
    for dataset in RAW_DATASETS:
        schema = TABLE_SCHEMAS[dataset]
        assert tuple(schema.request_fields.split(",")) == schema.source_columns
        table_fields = tuple(name for name in schema.column_names if name != "snapshot_date")
        assert schema.source_columns == table_fields


def test_initialize_rejects_wrong_registered_schema(test_settings) -> None:
    storage = DuckDBStorage.from_settings(test_settings)
    with storage.connect() as connection:
        connection.execute('CREATE SCHEMA "raw"')
        connection.execute(
            'CREATE TABLE "raw"."stock_daily" '
            '("ts_code" VARCHAR, "trade_date" DATE, PRIMARY KEY ("ts_code", "trade_date"))'
        )
    with pytest.raises(DataError, match="columns do not match"):
        storage.initialize()


def test_backup_restore_removes_target_wal_and_preserves_checksum(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    backup = backup_service.create_backup()
    original_digest = hashlib.sha256(storage.db_path.read_bytes()).hexdigest()
    database_wal_path(storage.db_path).write_bytes(b"stale wal")

    restored = backup_service.restore(backup.path)
    assert restored.sha256 == backup.sha256
    assert not database_wal_path(storage.db_path).exists()
    assert hashlib.sha256(storage.db_path.read_bytes()).hexdigest() == original_digest
    assert backup_service.verify_backup(backup.path) == backup.sha256


def test_backup_prunes_daily_and_monthly_artifacts(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    for offset in range(8):
        backup_service.create_backup(
            kind="daily",
            created_at=datetime(2026, 1, 1) + timedelta(days=offset),
        )
    for offset in range(4):
        backup_service.create_backup(
            kind="monthly",
            created_at=datetime(2026, 1, 1) + timedelta(days=offset),
        )

    old_backup = backup_service.create_backup(
        kind="daily",
        created_at=datetime(2025, 1, 1),
    )

    assert len(list(test_settings.backup_dir.glob("daily-*"))) == 7
    assert len(list(test_settings.backup_dir.glob("monthly-*"))) == 3
    assert old_backup.path.is_dir()


def test_restore_failure_does_not_replace_active_database(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    backup = backup_service.create_backup()
    original_digest = hashlib.sha256(storage.db_path.read_bytes()).hexdigest()
    manifest_path = backup.manifest_path
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BackupError):
        backup_service.restore(backup.path)
    assert hashlib.sha256(storage.db_path.read_bytes()).hexdigest() == original_digest


def test_failed_database_replace_restores_active_wal(
    storage, tmp_path: Path, test_settings
) -> None:
    source_path = tmp_path / "replacement.duckdb"
    source_path.write_bytes(storage.db_path.read_bytes())
    wal_path = database_wal_path(storage.db_path)
    wal_path.write_bytes(b"active wal")
    original_replace = os.replace
    calls = 0

    def fail_swap(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("swap failed")
        original_replace(source, target)

    with (
        patch("mystery_quant.data.storage.os.replace", side_effect=fail_swap),
        pytest.raises(DataError, match="database replacement failed"),
    ):
        replace_database_file(source_path, storage.db_path, timezone=test_settings.timezone)
    assert wal_path.read_bytes() == b"active wal"
    assert source_path.exists()


def test_validate_only_rebuild_keeps_activity_database(test_settings) -> None:
    client = FakeTushareClient({})
    fetcher = TushareFetcher(client)
    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1), date(2020, 1, 1), fetcher=fetcher, install=False
    )
    assert result.installed is False
    assert result.database_path.is_file()
    assert not test_settings.db_path.exists()
    DuckDBStorage(result.database_path, timezone=test_settings.timezone).validate_schema()
    assert not database_wal_path(result.database_path).exists()


def test_rebuild_installs_when_activity_database_is_missing(test_settings) -> None:
    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1), date(2020, 1, 1), fetcher=TushareFetcher(FakeTushareClient({}))
    )
    assert result.installed is True
    assert result.database_path == test_settings.db_path
    DuckDBStorage(result.database_path, timezone=test_settings.timezone).validate_schema()
    assert not database_wal_path(result.database_path).exists()


def test_failed_rebuild_does_not_replace_activity_database(storage, test_settings) -> None:
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, _daily_frame())
    client = FakeTushareClient({"daily": [_duplicate_daily_frame()]})

    with pytest.raises(RawRebuildError):
        RawDatabaseRebuilder(test_settings).rebuild(
            date(2020, 1, 1), date(2020, 1, 1), fetcher=TushareFetcher(client)
        )
    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            f"SELECT COUNT(*) FROM {STOCK_DAILY_DATASET} WHERE ts_code = '600000.SH'"
        ).fetchone()
    assert row == (1,)


def test_failed_rebuild_cleans_auto_and_explicit_resume_artifacts(test_settings) -> None:
    invalid = _duplicate_daily_frame()
    failing_fetcher = TushareFetcher(FakeTushareClient({"daily": [invalid]}))
    rebuilder = RawDatabaseRebuilder(test_settings)

    with pytest.raises(RawRebuildError):
        rebuilder.rebuild(date(2020, 1, 1), date(2020, 1, 1), fetcher=failing_fetcher)
    assert not list(test_settings.db_path.parent.glob(".market.duckdb.raw-rebuild-*.tmp"))

    resume_path = test_settings.db_path.with_name(".market.duckdb.raw-rebuild-resume.tmp")
    DuckDBStorage(resume_path, timezone=test_settings.timezone).initialize()
    with pytest.raises(RawRebuildError):
        rebuilder.rebuild(
            date(2020, 1, 1),
            date(2020, 1, 1),
            fetcher=TushareFetcher(FakeTushareClient({"daily": [invalid]})),
            resume_path=resume_path,
        )
    assert not resume_path.exists()
    assert not database_wal_path(resume_path).exists()
    assert not resume_path.with_name(resume_path.name + ".write.lock").exists()


def test_rebuild_artifact_inventory_is_read_only(test_settings) -> None:
    staging_path = test_settings.db_path.with_name(".market.duckdb.raw-rebuild-interrupted.tmp")
    wal_path = staging_path.with_name(staging_path.name + ".wal")
    staging_path.write_bytes(b"partial rebuild")
    wal_path.write_bytes(b"partial wal")
    try:
        assert list_rebuild_artifacts(test_settings.db_path) == (staging_path, wal_path)
        assert staging_path.exists()
        assert wal_path.exists()
    finally:
        staging_path.unlink(missing_ok=True)
        wal_path.unlink(missing_ok=True)


def test_cli_registers_raw_only_commands() -> None:
    runner = CliRunner()
    for command in ("sync-daily-all", "check-readiness", "backup", "restore", "rebuild-raw"):
        result = runner.invoke(app, ["data", command, "--help"])
        assert result.exit_code == 0, result.stdout
    rebuild_help = runner.invoke(app, ["data", "rebuild-raw", "--help"])
    assert "--validate-only" in rebuild_help.stdout
    assert "--resume-path" in rebuild_help.stdout
