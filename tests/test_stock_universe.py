"""Target-stock-universe filtering and stock-basic segmented sync tests."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest
from conftest import FakeTushareClient

from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    SYNC_CHECKPOINT_DATASET,
)
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.pagination import DateEndpoint, SnapshotEndpoint
from mystery_quant.data.raw_sync import RawSynchronizer
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import filter_target_stock_rows


@pytest.mark.parametrize(
    "ts_code",
    [
        "000001.SZ",
        "002001.SZ",
        "300001.SZ",
        "301001.SZ",
        "600000.SH",
        "601001.SH",
        "603001.SH",
        "605001.SH",
        "688001.SH",
    ],
)
def test_target_stock_universe_keeps_only_supported_a_share_prefixes(ts_code: str) -> None:
    result = filter_target_stock_rows(pd.DataFrame({"ts_code": [ts_code]}))
    assert result.frame["ts_code"].tolist() == [ts_code]
    assert result.rows_filtered == 0


@pytest.mark.parametrize(
    "ts_code",
    [
        "150001.SZ",
        "160001.SZ",
        "500001.SH",
        "510001.SH",
        "520001.SH",
        "560001.SH",
        "580001.SH",
        "200001.SZ",
        "900901.SH",
        "920001.BJ",
        "430001.BJ",
        "430001.NQ",
        "400001.NQ",
        "60000.SH",
        "600000.SZ",
        "600000SH",
        "",
        None,
    ],
)
def test_target_stock_universe_excludes_funds_b_shares_and_other_markets(
    ts_code: str | None,
) -> None:
    result = filter_target_stock_rows(pd.DataFrame({"ts_code": [ts_code]}))
    assert result.frame.empty
    assert result.rows_filtered == 1


def test_full_raw_page_uses_raw_offset_after_filtering(storage, test_settings) -> None:
    calls: list[int] = []
    pages = {
        0: _daily_frame(["150001.SZ", "510001.SH", "430001.BJ", "600000.SH"]),
        4: _daily_frame([]),
    }

    def fetch(request: DateRequest) -> pd.DataFrame:
        offset = request.offset
        calls.append(offset)
        return pages[offset]

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 4, fetch),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert calls == [0, 4]
    assert result.rows_received == 4
    assert result.rows_filtered == 3
    assert result.rows_written == 1


def test_full_raw_page_filtered_empty_still_requests_next_offset(storage, test_settings) -> None:
    calls: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        offset = request.offset
        calls.append(offset)
        return _daily_frame(["150001.SZ", "430001.BJ"]) if offset == 0 else _daily_frame([])

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, fetch),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert calls == [0, 2]
    assert (result.rows_received, result.rows_filtered, result.rows_written) == (2, 2, 0)
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
    assert observation == ("rows_observed",)


def test_short_raw_page_filtered_empty_finishes_as_observed(storage, test_settings) -> None:
    calls: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        calls.append(request.offset)
        return _daily_frame(["200001.SZ", "900901.SH"])

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 3, fetch, short_page_is_final=True),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert calls == [0]
    assert result.status == STATUS_SUCCEEDED
    assert (result.rows_received, result.rows_filtered, result.rows_written) == (2, 2, 0)


def test_stock_limit_oversized_page_finishes_without_offset(storage, test_settings) -> None:
    calls: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        calls.append(request.offset)
        if request.offset != 0:
            raise AssertionError("stock-limit oversized response must not request another offset")
        return _limit_frame(["600000.SH", "000001.SZ", "430001.BJ"])

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(
            STOCK_LIMIT_DATASET,
            2,
            fetch,
            short_page_is_final=True,
            oversized_page_is_final=True,
        ),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert calls == [0]
    assert result.status == STATUS_SUCCEEDED
    assert (result.rows_received, result.rows_filtered, result.rows_written) == (3, 1, 2)


def test_repeated_raw_page_is_detected_when_filtered_pages_are_empty(
    storage, test_settings
) -> None:
    page = _daily_frame(["150001.SZ", "430001.BJ"])
    calls: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        calls.append(request.offset)
        return page.copy()

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, fetch),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert calls == [0, 2]
    assert result.status == STATUS_FAILED
    assert result.error_type == "pagination_failure"


def test_stock_basic_writes_delisted_and_paused_target_stocks(storage, test_settings) -> None:
    client = FakeTushareClient(
        {
            "stock_basic": [
                _stock_basic_source("600000.SH", "L", "Bank"),
                _stock_basic_source("000022.SZ", "D", "Delisted"),
                _stock_basic_source("300001.SZ", "P", "Paused"),
            ]
        }
    )
    result = RawSynchronizer(storage, test_settings).sync_snapshot(
        SnapshotEndpoint(
            STOCK_BASIC_DATASET,
            6000,
            TushareFetcher(client).fetch_stock_basic,
        ),
        test_settings.final_backfill_date,
        refresh=True,
    )

    assert result.status == STATUS_SUCCEEDED
    assert [params["list_status"] for _, params in client.calls] == ["L", "D", "P"]
    with storage.connect(read_only=True) as connection:
        rows = connection.execute(
            'SELECT ts_code, list_status FROM "raw"."stock_basic" ORDER BY ts_code'
        ).fetchall()
        observations = connection.execute(
            f"SELECT COUNT(*) FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
    assert rows == [("000022.SZ", "D"), ("300001.SZ", "P"), ("600000.SH", "L")]
    assert observations == (1,)


def test_stock_basic_refresh_removes_stale_snapshot_rows(storage, test_settings) -> None:
    first_client = FakeTushareClient(
        {
            "stock_basic": [
                _stock_basic_source("600000.SH", "L", "Old snapshot"),
                pd.DataFrame(),
                pd.DataFrame(),
            ]
        }
    )
    endpoint = SnapshotEndpoint(
        STOCK_BASIC_DATASET,
        6000,
        TushareFetcher(first_client).fetch_stock_basic,
    )
    RawSynchronizer(storage, test_settings).sync_snapshot(
        endpoint, test_settings.final_backfill_date
    )

    empty_client = FakeTushareClient({})
    refreshed = RawSynchronizer(storage, test_settings).sync_snapshot(
        SnapshotEndpoint(
            STOCK_BASIC_DATASET,
            6000,
            TushareFetcher(empty_client).fetch_stock_basic,
        ),
        test_settings.final_backfill_date,
        refresh=True,
    )

    assert refreshed.status == STATUS_SUCCEEDED
    with storage.connect(read_only=True) as connection:
        count = connection.execute('SELECT COUNT(*) FROM "raw"."stock_basic"').fetchone()
    assert count == (0,)


def test_stock_basic_resumes_from_composite_status_cursor(storage, test_settings) -> None:
    first_client = FakeTushareClient(
        {
            "stock_basic": [
                _stock_basic_source("600000.SH", "L", "Listed"),
                pd.DataFrame(),
                RuntimeError("D segment failed"),
            ]
        }
    )
    first = RawSynchronizer(storage, test_settings).sync_snapshot(
        SnapshotEndpoint(
            STOCK_BASIC_DATASET,
            1,
            TushareFetcher(first_client).fetch_stock_basic,
        ),
        test_settings.final_backfill_date,
        refresh=True,
    )
    assert first.status == STATUS_FAILED
    with storage.connect(read_only=True) as connection:
        checkpoint = connection.execute(
            f"SELECT last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} WHERE dataset = ?",
            [STOCK_BASIC_DATASET],
        ).fetchone()
    assert checkpoint == ("D:0",)

    second_client = FakeTushareClient(
        {
            "stock_basic": [
                _stock_basic_source("000022.SZ", "D", "Delisted"),
                pd.DataFrame(),
                _stock_basic_source("300001.SZ", "P", "Paused"),
                pd.DataFrame(),
            ]
        }
    )
    second = RawSynchronizer(storage, test_settings).sync_snapshot(
        SnapshotEndpoint(
            STOCK_BASIC_DATASET,
            1,
            TushareFetcher(second_client).fetch_stock_basic,
        ),
        test_settings.final_backfill_date,
        refresh=True,
    )

    assert second.status == STATUS_SUCCEEDED
    assert [params["list_status"] for _, params in second_client.calls] == ["D", "D", "P", "P"]
    with storage.connect(read_only=True) as connection:
        codes = connection.execute(
            'SELECT ts_code FROM "raw"."stock_basic" ORDER BY ts_code'
        ).fetchall()
    assert codes == [("000022.SZ",), ("300001.SZ",), ("600000.SH",)]


def _daily_frame(codes: list[str]) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    rows: list[dict[str, object]] = []
    for code in codes:
        row = {column: None for column in schema.column_names}
        row["ts_code"] = code
        row["trade_date"] = date(2020, 1, 2)
        rows.append(row)
    return pd.DataFrame(rows, columns=schema.column_names)


def _limit_frame(codes: list[str]) -> pd.DataFrame:
    schema = get_table_schema(STOCK_LIMIT_DATASET)
    rows: list[dict[str, object]] = []
    for code in codes:
        row = {column: None for column in schema.column_names}
        row["ts_code"] = code
        row["trade_date"] = date(2020, 1, 2)
        rows.append(row)
    return pd.DataFrame(rows, columns=schema.column_names)


def _stock_basic_source(ts_code: str, list_status: str, name: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "ts_code": [ts_code],
            "symbol": [ts_code[:6]],
            "name": [name],
            "area": ["sample"],
            "industry": ["sample"],
            "market": ["Main"],
            "exchange": ["SSE" if ts_code.endswith(".SH") else "SZSE"],
            "list_status": [list_status],
            "list_date": ["20000101"],
            "delist_date": ["20200101" if list_status == "D" else None],
            "is_hs": ["N"],
        }
    )
