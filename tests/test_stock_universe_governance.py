"""Offline stock-universe database governance tests."""

from __future__ import annotations

from datetime import date
from unittest.mock import patch

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.constants import META_DATASETS, RAW_DATASETS, STOCK_BASIC_DATASET
from mystery_quant.data.governance import (
    StockUniverseGovernanceError,
    StockUniverseGovernor,
)
from mystery_quant.data.pagination import DateEndpoint
from mystery_quant.data.raw_sync import RawSynchronizer
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, database_wal_path, transaction


def test_validate_only_governance_keeps_activity_and_preserves_meta(storage, test_settings) -> None:
    _seed_raw_tables(storage)
    _seed_meta(storage, test_settings)
    meta_before = _read_meta(storage)

    result = StockUniverseGovernor(test_settings).govern(install=False)

    assert result.installed is False
    assert result.database_path.is_file()
    assert result.backup.path.is_dir()
    assert all(item.removed == 1 for item in result.tables)
    assert _out_of_universe_count(storage) == len(RAW_DATASETS)

    candidate = DuckDBStorage(result.database_path, timezone=test_settings.timezone)
    candidate.validate_schema()
    assert _out_of_universe_count(candidate) == 0
    assert _read_meta(candidate) == meta_before
    assert not database_wal_path(result.database_path).exists()
    assert not result.database_path.with_name(result.database_path.name + ".write.lock").exists()


def test_stock_universe_governance_is_idempotent(storage, test_settings) -> None:
    _seed_raw_tables(storage)
    first = StockUniverseGovernor(test_settings).govern(install=False)
    second_settings = test_settings.model_copy(update={"db_path": first.database_path})

    second = StockUniverseGovernor(second_settings).govern(install=False)

    assert all(item.removed == 0 for item in second.tables)
    assert (
        _out_of_universe_count(DuckDBStorage(second.database_path, timezone=test_settings.timezone))
        == 0
    )


def test_installed_governance_atomically_replaces_activity(storage, test_settings) -> None:
    _seed_raw_tables(storage)

    result = StockUniverseGovernor(test_settings).govern(install=True)

    assert result.installed is True
    assert result.database_path == storage.db_path
    assert _out_of_universe_count(storage) == 0
    with storage.connect(read_only=True) as connection:
        for dataset in RAW_DATASETS:
            assert connection.execute(
                f"SELECT COUNT(*) FROM {_quote_table(dataset)}"
            ).fetchone() == (1,)
    assert not database_wal_path(storage.db_path).exists()
    assert not storage.db_path.with_name(storage.db_path.name + ".write.lock").exists()


def test_failed_governance_does_not_replace_activity_or_keep_candidate(
    storage, test_settings
) -> None:
    _seed_raw_tables(storage)
    prefix = f".{storage.db_path.name}.stock-universe-"

    with (
        patch(
            "mystery_quant.data.governance._validate_candidate",
            side_effect=StockUniverseGovernanceError("forced validation failure"),
        ),
        pytest.raises(StockUniverseGovernanceError, match="forced validation failure"),
    ):
        StockUniverseGovernor(test_settings).govern(install=True)

    assert _out_of_universe_count(storage) == len(RAW_DATASETS)
    assert list(storage.db_path.parent.glob(f"{prefix}*.tmp*")) == []


def _seed_raw_tables(storage: DuckDBStorage) -> None:
    with storage.connect() as connection, transaction(connection):
        for dataset in RAW_DATASETS:
            storage.upsert_frame(connection, dataset, _raw_frame(dataset))


def _seed_meta(storage: DuckDBStorage, test_settings: Settings) -> None:
    empty = pd.DataFrame(columns=get_table_schema("raw.stock_daily").column_names)
    RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint("raw.stock_daily", 2, lambda _: empty),
        date(2020, 1, 3),
        date(2020, 1, 3),
        resume=False,
    )


def _raw_frame(dataset: str) -> pd.DataFrame:
    schema = get_table_schema(dataset)
    rows: list[dict[str, object]] = []
    for code in ("600000.SH", "430001.BJ"):
        row = {column: None for column in schema.column_names}
        row["ts_code"] = code
        date_column = "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
        row[date_column] = date(2020, 1, 2)
        if "suspend_type" in schema.key_columns:
            row["suspend_type"] = "S"
        rows.append(row)
    return pd.DataFrame(rows, columns=schema.column_names)


def _out_of_universe_count(storage: DuckDBStorage) -> int:
    with storage.connect(read_only=True) as connection:
        return sum(
            int(
                connection.execute(
                    f"SELECT COUNT(*) FROM {_quote_table(dataset)} WHERE ts_code = '430001.BJ'"
                ).fetchone()[0]
            )
            for dataset in RAW_DATASETS
        )


def _read_meta(
    storage: DuckDBStorage,
) -> tuple[tuple[tuple[str, int], ...], tuple[tuple[object, ...], ...]]:
    checkpoint_schema = get_table_schema("meta.sync_checkpoint")
    checkpoint_columns = ", ".join(
        f'CAST("{column}" AS VARCHAR)' for column in checkpoint_schema.column_names
    )
    with storage.connect(read_only=True) as connection:
        counts = tuple(
            (
                dataset,
                int(
                    connection.execute(f"SELECT COUNT(*) FROM {_quote_table(dataset)}").fetchone()[
                        0
                    ]
                ),
            )
            for dataset in META_DATASETS
        )
        checkpoints = tuple(
            tuple(row)
            for row in connection.execute(
                f'SELECT {checkpoint_columns} FROM "meta"."sync_checkpoint" '
                'ORDER BY "dataset", "scope"'
            ).fetchall()
        )
    return counts, checkpoints


def _quote_table(dataset: str) -> str:
    schema_name, table_name = dataset.split(".", maxsplit=1)
    return f'"{schema_name}"."{table_name}"'
