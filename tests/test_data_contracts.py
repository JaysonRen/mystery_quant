"""Offline protection tests for the raw data boundaries."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    OBSERVATION_EMPTY_CONFIRMED,
    RAW_DATASETS,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_LIMIT_PAGE_SIZE,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.pagination import DateEndpoint
from mystery_quant.data.raw_sync import RawSynchronizer
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import filter_target_stock_rows
from mystery_quant.data.storage import DuckDBStorage, transaction
from mystery_quant.data.sync_audit import SyncRunAudit, SyncRunStats


class FakeProvider:
    """Return a configured frame while recording the supplier request."""

    def __init__(self, responses: Mapping[str, Sequence[pd.DataFrame]]) -> None:
        self.responses = {name: list(frames) for name, frames in responses.items()}
        self.calls: list[tuple[str, dict[str, object]]] = []

    def daily(self, **params: object) -> pd.DataFrame:
        return self._next("daily", params)

    def stk_limit(self, **params: object) -> pd.DataFrame:
        return self._next("stk_limit", params)

    def _next(self, name: str, params: dict[str, object]) -> pd.DataFrame:
        self.calls.append((name, params))
        queue = self.responses.setdefault(name, [])
        if not queue:
            return pd.DataFrame()
        return queue.pop(0).copy()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Build settings that cannot read the project dotenv or active database."""
    return Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        backup_dir=tmp_path / "backups",
        initial_backfill_date=date(2024, 1, 1),
        final_backfill_date=date(2024, 1, 3),
        max_retries=0,
        request_interval_seconds=0,
        backoff_base_seconds=0,
        backoff_max_seconds=0,
    )


@pytest.fixture
def storage(test_settings: Settings) -> DuckDBStorage:
    """Create an isolated raw-only DuckDB database."""
    result = DuckDBStorage.from_settings(test_settings)
    result.initialize()
    return result


def _daily_frame(*, close: object = 10.0) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    return pd.DataFrame(
        [
            [
                "600001.SH",
                date(2024, 1, 2),
                10.0,
                11.0,
                9.0,
                close,
                9.5,
                0.5,
                5.26,
                100.0,
                1_000.0,
            ]
        ],
        columns=list(schema.column_names),
    )


def test_schema_registry_is_the_raw_field_source() -> None:
    for dataset in RAW_DATASETS:
        schema = get_table_schema(dataset)

        assert schema.dataset == dataset
        assert schema.request_fields == ",".join(schema.source_columns)
        assert set(schema.key_columns).issubset(schema.column_names)
        assert set(schema.source_columns).issubset(schema.column_names)


def test_fetcher_normalizes_dates_numbers_and_missing_fields() -> None:
    source = pd.DataFrame(
        {
            "ts_code": [" 600001.SH "],
            "trade_date": ["20240102"],
            "close": ["10.5"],
        }
    )
    provider = FakeProvider({"daily": [source]})
    result = TushareFetcher(provider).fetch_daily(DateRequest(date(2024, 1, 2), offset=7, limit=19))

    assert tuple(result.columns) == get_table_schema(STOCK_DAILY_DATASET).column_names
    assert result.loc[0, "ts_code"] == "600001.SH"
    assert result.loc[0, "trade_date"] == date(2024, 1, 2)
    assert result.loc[0, "close"] == pytest.approx(10.5)
    assert pd.isna(result.loc[0, "open"])
    assert provider.calls[0][1]["fields"] == get_table_schema(STOCK_DAILY_DATASET).request_fields
    assert provider.calls[0][1]["offset"] == 7
    assert provider.calls[0][1]["limit"] == 19


def test_fetcher_keeps_official_limit_endpoint_and_page_size() -> None:
    provider = FakeProvider({"stk_limit": [pd.DataFrame()]})
    TushareFetcher(provider).fetch_limit(DateRequest(date(2024, 1, 2)))

    name, params = provider.calls[0]
    assert name == "stk_limit"
    assert params["limit"] == STOCK_LIMIT_PAGE_SIZE
    assert params["fields"] == get_table_schema(STOCK_LIMIT_DATASET).request_fields


def test_stock_universe_keeps_target_codes_without_using_security_status() -> None:
    source = pd.DataFrame(
        {
            "ts_code": [
                "600001.SH",
                "688001.SH",
                "000001.SZ",
                "300001.SZ",
                "430001.BJ",
                "830001.BJ",
            ],
            "name": ["ST sample", "Paused sample", "Main", "Growth", "BSE", "BSE"],
        }
    )

    result = filter_target_stock_rows(source)

    assert tuple(result.frame["ts_code"]) == (
        "600001.SH",
        "688001.SH",
        "000001.SZ",
        "300001.SZ",
    )
    assert result.rows_filtered == 2


def test_storage_null_upsert_overwrites_previous_value(storage: DuckDBStorage) -> None:
    first = _daily_frame()
    second = _daily_frame(close=None)
    with storage.connect() as connection:
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, first)
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, second)

    result = DuckDBRepository(storage).get_raw(
        STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert len(result) == 1
    assert pd.isna(result.loc[0, "close"])


def test_empty_response_is_successful_and_advances_checkpoint(
    storage: DuckDBStorage, test_settings: Settings
) -> None:
    empty = pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names)
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, lambda _: empty)

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert result.status == STATUS_SUCCEEDED
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date FROM {SYNC_CHECKPOINT_DATASET}"
        ).fetchone()
    assert observation == (OBSERVATION_EMPTY_CONFIRMED,)
    assert checkpoint == (date(2024, 1, 2),)


def test_invalid_primary_key_rows_are_dropped_without_fabricating_data(
    storage: DuckDBStorage, test_settings: Settings
) -> None:
    frame = pd.concat([_daily_frame(), _daily_frame()], ignore_index=True)
    frame.loc[1, "ts_code"] = None
    empty = pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names)
    pages = iter((frame, empty))
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, lambda _: next(pages))

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert result.status == STATUS_SUCCEEDED
    assert result.rows_received == 2
    assert result.rows_written == 1
    stored = DuckDBRepository(storage).get_raw(
        STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 2)
    )
    assert len(stored) == 1


def test_sync_run_audit_keeps_running_and_terminal_writes_separate(
    storage: DuckDBStorage,
) -> None:
    now = lambda: pd.Timestamp("2024-01-02 09:30:00", tz="Asia/Shanghai").to_pydatetime()
    audit = SyncRunAudit(storage, now)
    run_id, started_at = audit.start(
        STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 3)
    )
    audit.update(
        run_id,
        STOCK_DAILY_DATASET,
        date(2024, 1, 2),
        date(2024, 1, 3),
        started_at,
        SyncRunStats(2, 1, date(2024, 1, 2), date(2024, 1, 2)),
    )
    audit.finish(
        run_id,
        STOCK_DAILY_DATASET,
        date(2024, 1, 2),
        date(2024, 1, 3),
        STATUS_FAILED,
        SyncRunStats(2, 1, date(2024, 1, 2), date(2024, 1, 2)),
        "interface_failure",
        started_at,
    )

    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            f"SELECT status, rows_received, rows_written, error_type "
            f"FROM {SYNC_RUN_DATASET} WHERE run_id = ?",
            [run_id],
        ).fetchone()

    assert row == (STATUS_FAILED, 2, 1, "interface_failure")
