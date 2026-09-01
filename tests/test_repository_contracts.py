"""Offline protection tests for raw repository query boundaries."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.constants import STOCK_DAILY_DATASET
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, transaction


@pytest.fixture
def repository(tmp_path: Path) -> DuckDBRepository:
    """Create a repository backed by an isolated temporary database."""
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    rows = pd.DataFrame(
        [
            ["600001.SH", date(2024, 1, 2), 10, 11, 9, 10, 9.5, 0.5, 5, 100, 1000],
            ["600001.SH", date(2024, 1, 3), 10, 11, 9, 10, 9.5, 0.5, 5, 100, 1000],
            ["000001.SZ", date(2024, 1, 3), 20, 21, 19, 20, 19.5, 0.5, 2.5, 200, 2000],
        ],
        columns=list(get_table_schema(STOCK_DAILY_DATASET).column_names),
    )
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, rows)
    return DuckDBRepository(storage)


def test_raw_query_is_date_bounded_and_schema_ordered(repository: DuckDBRepository) -> None:
    result = repository.get_raw(
        STOCK_DAILY_DATASET,
        date(2024, 1, 3),
        date(2024, 1, 3),
        ts_code="600001.SH",
    )

    assert tuple(result.columns) == get_table_schema(STOCK_DAILY_DATASET).column_names
    assert tuple(result["ts_code"]) == ("600001.SH",)
    assert tuple(pd.to_datetime(result["trade_date"]).dt.date) == (date(2024, 1, 3),)


def test_raw_tail_limits_rows_per_symbol_and_keeps_deterministic_order(
    repository: DuckDBRepository,
) -> None:
    result = repository.get_raw_tail(
        STOCK_DAILY_DATASET,
        before_date=date(2024, 1, 4),
        rows_per_symbol=1,
    )

    assert tuple(result["ts_code"]) == ("000001.SZ", "600001.SH")
    assert tuple(pd.to_datetime(result["trade_date"]).dt.date) == (
        date(2024, 1, 3),
        date(2024, 1, 3),
    )
