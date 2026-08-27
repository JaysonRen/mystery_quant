"""Read-only raw repository query tests."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from mystery_quant.constants import STOCK_DAILY_DATASET, SYNC_RUN_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, transaction


def _daily_frame(rows: list[tuple[str, date, float]]) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    values: list[list[object]] = []
    for ts_code, trade_date, close in rows:
        values.append(
            [
                ts_code,
                trade_date,
                close,
                close,
                close,
                close,
                close,
                0.0,
                0.0,
                1.0,
                1.0,
            ]
        )
    return pd.DataFrame(values, columns=list(schema.column_names))


def _write_daily(storage: DuckDBStorage, frame: pd.DataFrame) -> None:
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, frame)


def test_repository_metadata_queries_return_empty_for_missing_database(test_settings) -> None:
    repository = DuckDBRepository(DuckDBStorage.from_settings(test_settings))

    assert repository.get_date_bounds(STOCK_DAILY_DATASET) == (None, None)
    assert repository.get_trading_dates() == ()
    assert repository.get_raw_tail(STOCK_DAILY_DATASET, date(2020, 1, 2), 2).empty


def test_repository_rejects_non_raw_dataset(storage) -> None:
    repository = DuckDBRepository(storage)

    with pytest.raises(DataError, match="only exposes raw"):
        repository.get_date_bounds(SYNC_RUN_DATASET)
    with pytest.raises(DataError, match="only exposes raw"):
        repository.get_raw_tail(SYNC_RUN_DATASET, date(2020, 1, 2), 2)


def test_repository_returns_bounds_and_filtered_trading_dates(storage) -> None:
    _write_daily(
        storage,
        _daily_frame(
            [
                ("600000.SH", date(2020, 1, 2), 10.0),
                ("600000.SH", date(2020, 1, 3), 11.0),
                ("000001.SZ", date(2020, 1, 6), 12.0),
            ]
        ),
    )
    repository = DuckDBRepository(storage)

    assert repository.get_date_bounds(STOCK_DAILY_DATASET) == (
        date(2020, 1, 2),
        date(2020, 1, 6),
    )
    assert repository.get_trading_dates(date(2020, 1, 3), date(2020, 1, 6)) == (
        date(2020, 1, 3),
        date(2020, 1, 6),
    )
    with pytest.raises(ValueError, match="must not exceed"):
        repository.get_trading_dates(date(2020, 1, 6), date(2020, 1, 3))


def test_repository_tail_is_exclusive_sorted_and_limited_per_stock(storage) -> None:
    _write_daily(
        storage,
        _daily_frame(
            [
                ("600000.SH", date(2020, 1, 2), 10.0),
                ("000001.SZ", date(2020, 1, 2), 20.0),
                ("600000.SH", date(2020, 1, 3), 11.0),
                ("000001.SZ", date(2020, 1, 3), 21.0),
                ("600000.SH", date(2020, 1, 6), 12.0),
            ]
        ),
    )
    repository = DuckDBRepository(storage)

    result = repository.get_raw_tail(STOCK_DAILY_DATASET, date(2020, 1, 6), 1)

    assert list(result["ts_code"]) == ["000001.SZ", "600000.SH"]
    assert set(pd.to_datetime(result["trade_date"]).dt.date) == {date(2020, 1, 3)}
    assert tuple(result.columns) == get_table_schema(STOCK_DAILY_DATASET).column_names
    with pytest.raises(ValueError, match="must be positive"):
        repository.get_raw_tail(STOCK_DAILY_DATASET, date(2020, 1, 6), 0)
