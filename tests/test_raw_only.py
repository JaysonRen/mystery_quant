"""raw-only 数据层离线验收。"""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from conftest import FakeTushareClient

from mystery_quant.config import Settings
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_SUSPEND_DATASET,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.raw_sync import (
    DateEndpoint,
    RawSynchronizer,
    SnapshotEndpoint,
)
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import EXPECTED_DATASETS, get_table_schema
from mystery_quant.data.storage import transaction


def _daily_source(*, rows: int = 1, include_open: bool = True) -> pd.DataFrame:
    values: dict[str, object] = {
        "ts_code": ["600000.SH", "000001.SZ"][:rows],
        "trade_date": ["20200102"] * rows,
        "high": [11.0, 21.0][:rows],
        "low": [9.0, 19.0][:rows],
        "close": [10.0, 20.0][:rows],
        "pre_close": [None, 19.0][:rows],
        "change": [None, 1.0][:rows],
        "pct_chg": [None, 5.0][:rows],
        "vol": [100.0, 200.0][:rows],
        "amount": [1000.0, 4000.0][:rows],
    }
    if include_open:
        values["open"] = [10.0, 20.0][:rows]
    return pd.DataFrame(values)


def _stock_basic_source() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ts_code": ["430001.BJ", "600000.SH"],
            "symbol": ["430001", "600000"],
            "name": ["ST sample", "Bank sample"],
            "area": ["Beijing", "Shanghai"],
            "industry": ["Software", "Bank"],
            "market": ["BSE", "Main"],
            "exchange": ["BSE", "SSE"],
            "list_status": ["L", "L"],
            "list_date": ["20200101", "20000101"],
            "delist_date": [None, None],
            "is_hs": ["N", "H"],
        }
    )


def _single_raw_frame(dataset: str) -> pd.DataFrame:
    schema = get_table_schema(dataset)
    values: dict[str, list[object]] = {column: [None] for column in schema.column_names}
    values["ts_code"] = ["600000.SH"]
    date_column = "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
    values[date_column] = [date(2020, 1, 2)]
    if "suspend_type" in schema.key_columns:
        values["suspend_type"] = ["S"]
    return pd.DataFrame(values).loc[:, list(schema.column_names)]


def test_new_schema_has_only_raw_and_minimal_meta(storage) -> None:
    storage.validate_schema()
    assert set(storage.table_inventory()) == set(EXPECTED_DATASETS)
    assert "core.trade_cal" not in storage.table_inventory()
    assert "retrieved_at" not in get_table_schema(STOCK_DAILY_DATASET).column_names
    assert get_table_schema("raw.stock_suspend").key_columns == (
        "ts_code",
        "trade_date",
        "suspend_type",
    )


def test_initialize_rejects_legacy_tables(test_settings) -> None:
    from mystery_quant.data.exceptions import DataError
    from mystery_quant.data.storage import DuckDBStorage

    storage = DuckDBStorage.from_settings(test_settings)
    with storage.connect() as connection:
        connection.execute('CREATE SCHEMA "core"')
        connection.execute('CREATE TABLE "core"."legacy" ("value" VARCHAR)')
    with pytest.raises(DataError, match="legacy or unsupported"):
        storage.initialize()


def test_missing_non_key_field_is_stored_as_null(test_settings) -> None:
    missing_open = _daily_source(include_open=False)
    client = FakeTushareClient({"daily": [missing_open, missing_open]})
    fetcher = TushareFetcher(client)
    normalized = fetcher.fetch_daily(DateRequest(date(2020, 1, 2), limit=2))
    assert normalized["open"].isna().all()
    assert normalized.loc[0, "ts_code"] == "600000.SH"

    storage = __import__("mystery_quant.data.storage", fromlist=["DuckDBStorage"]).DuckDBStorage(
        test_settings.db_path, timezone=test_settings.timezone
    )
    synchronizer = RawSynchronizer(storage, test_settings)
    result = synchronizer.sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, fetcher.fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )
    assert result.status == STATUS_SUCCEEDED
    stored = DuckDBRepository(storage).get_stock_daily(date(2020, 1, 2), date(2020, 1, 2))
    assert stored.loc[0, "open"] != stored.loc[0, "open"]


def test_empty_response_is_success_and_advances_checkpoint(storage, test_settings) -> None:
    empty_columns = list(get_table_schema(STOCK_DAILY_DATASET).column_names)
    endpoint = DateEndpoint(
        STOCK_DAILY_DATASET,
        2,
        lambda _: pd.DataFrame(columns=empty_columns),
    )
    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )
    assert result.status == STATUS_SUCCEEDED
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date FROM {SYNC_CHECKPOINT_DATASET}"
        ).fetchone()
        run = connection.execute(f"SELECT status FROM {SYNC_RUN_DATASET}").fetchone()
    assert observation == ("empty_confirmed",)
    assert checkpoint == (date(2020, 1, 2),)
    assert run == (STATUS_SUCCEEDED,)


def test_null_update_overwrites_existing_raw_value(storage) -> None:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    first = pd.DataFrame(
        [["600000.SH", date(2020, 1, 2), 20.0, 21.0, 19.0, 20.0, 19.0, 1.0, 5.0, 100.0, 2000.0]],
        columns=list(schema.column_names),
    )
    second = first.copy()
    second.loc[0, "close"] = None
    with storage.connect() as connection:
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, first)
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, second)
    result = DuckDBRepository(storage).get_stock_daily(date(2020, 1, 2), date(2020, 1, 2))
    assert pd.isna(result.loc[0, "close"])


def test_missing_primary_key_rows_are_skipped_without_fabricating_rows(
    storage, test_settings
) -> None:
    source = _daily_source(rows=2)
    source.loc[0, "ts_code"] = None
    client = FakeTushareClient({"daily": [source]})
    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )
    assert result.status == STATUS_SUCCEEDED
    assert result.rows_received == 2
    assert result.rows_written == 1
    with storage.connect(read_only=True) as connection:
        rows = connection.execute('SELECT COUNT(*) FROM "raw"."stock_daily"').fetchone()
        partition = connection.execute(
            f"SELECT rows_received, rows_written, observation_status "
            f"FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date FROM {SYNC_CHECKPOINT_DATASET}"
        ).fetchone()
    assert rows == (1,)
    assert partition == (2, 1, "rows_observed")
    assert checkpoint == (date(2020, 1, 2),)


@pytest.mark.parametrize(
    ("dataset", "invalid_field", "invalid_value"),
    [
        (STOCK_DAILY_DATASET, "ts_code", "   "),
        (STOCK_DAILY_DATASET, "trade_date", None),
        (STOCK_SUSPEND_DATASET, "suspend_type", None),
    ],
)
def test_invalid_natural_key_rows_advance_without_fabrication(
    storage, test_settings, dataset: str, invalid_field: str, invalid_value: object
) -> None:
    source = _single_raw_frame(dataset)
    source.loc[0, invalid_field] = invalid_value
    endpoint = DateEndpoint(
        dataset,
        2,
        lambda _: source,
        short_page_is_final=True,
    )

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )

    assert result.status == STATUS_SUCCEEDED
    assert result.rows_received == 1
    assert result.rows_written == 0
    assert DuckDBRepository(storage).get_raw(dataset, date(2020, 1, 2), date(2020, 1, 2)).empty
    with storage.connect(read_only=True) as connection:
        partition = connection.execute(
            f"SELECT rows_received, rows_written, observation_status "
            f"FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date FROM {SYNC_CHECKPOINT_DATASET}"
        ).fetchone()
    assert partition == (1, 0, "rows_observed")
    assert checkpoint == (date(2020, 1, 2),)


def test_duplicate_natural_keys_still_fail(storage, test_settings) -> None:
    source = pd.concat([_daily_source(), _daily_source()], ignore_index=True)
    client = FakeTushareClient({"daily": [source]})
    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert result.status == STATUS_FAILED
    assert result.error_type == "primary_key_failure"


def test_partial_pagination_keeps_successful_pages(storage, test_settings) -> None:
    first_page = _daily_source(rows=1)
    client = FakeTushareClient({"daily": [first_page, RuntimeError("provider down")]})
    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 1, TushareFetcher(client).fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )
    assert result.status == STATUS_FAILED
    assert result.rows_written == 1
    assert result.failed_date == date(2020, 1, 2)
    stored = DuckDBRepository(storage).get_stock_daily(date(2020, 1, 2), date(2020, 1, 2))
    assert len(stored) == 1


def test_invalid_provider_response_is_an_interface_failure(storage, test_settings) -> None:
    client = FakeTushareClient({"daily": ["not-a-dataframe"]})
    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )
    assert result.status == STATUS_FAILED
    assert result.error_type == "interface_failure"


def test_default_backfill_range_is_explicit() -> None:
    settings = Settings(_env_file=None)
    assert settings.initial_backfill_date == date(2016, 1, 1)
    assert settings.final_backfill_date == date(2026, 8, 21)


def test_natural_date_range_requests_every_calendar_day(storage, test_settings) -> None:
    requested: list[date] = []

    def empty_page(request: DateRequest) -> pd.DataFrame:
        requested.append(request.trade_date)
        return pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names)

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, empty_page),
        date(2020, 1, 1),
        date(2020, 1, 3),
    )
    assert result.partitions == 3
    assert requested == [date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3)]


def test_stock_basic_syncs_all_statuses_and_excludes_bse(test_settings) -> None:
    from mystery_quant.data.storage import DuckDBStorage

    storage = DuckDBStorage.from_settings(test_settings)
    client = FakeTushareClient({"stock_basic": [_stock_basic_source()]})
    fetcher = TushareFetcher(client)
    result = RawSynchronizer(storage, test_settings).sync_snapshot(
        SnapshotEndpoint(STOCK_BASIC_DATASET, 6000, fetcher.fetch_stock_basic),
        date(2026, 8, 21),
    )
    assert result.status == STATUS_SUCCEEDED
    snapshot = DuckDBRepository(storage).get_stock_basic_snapshot(date(2026, 8, 21))
    assert set(snapshot["ts_code"]) == {"600000.SH"}
    assert {pd.Timestamp(value).date() for value in snapshot["snapshot_date"]} == {
        date(2026, 8, 21)
    }
    assert [params["list_status"] for _, params in client.calls] == ["L", "D", "P"]
    assert result.rows_received == 2
    assert result.rows_filtered == 1


def test_readiness_only_blocks_explicit_failed_runs(storage, test_settings) -> None:
    initial = ReadinessChecker(storage).check()
    assert initial.status == STATUS_SUCCEEDED
    assert initial.ready is True

    source = pd.concat([_daily_source(), _daily_source()], ignore_index=True)
    client = FakeTushareClient({"daily": [source]})
    RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )
    report = ReadinessChecker(storage).check()
    assert report.status == STATUS_FAILED
    assert report.ready is False
    assert report.failed_runs == 1


@pytest.mark.parametrize("dataset", EXPECTED_DATASETS)
def test_all_expected_datasets_are_registered(dataset: str) -> None:
    assert get_table_schema(dataset).dataset == dataset
