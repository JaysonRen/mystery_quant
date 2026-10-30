"""Read-only repository for registered raw datasets."""

from __future__ import annotations

from datetime import date
from typing import Protocol, cast

import pandas as pd

from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    RAW_DATASETS,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.database_files import database_lock_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository_queries import (
    build_date_bounds_query,
    build_distinct_dates_query,
    build_latest_date_query,
    build_partition_observations_query,
    build_raw_range_query,
    build_raw_tail_query,
)
from mystery_quant.data.schemas import TableSchema, get_table_schema
from mystery_quant.data.storage import DuckDBStorage


class DataRepository(Protocol):
    """Read-only raw-data interface available to factor and business layers."""

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        """Return registered raw rows in an inclusive date range."""
        ...

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        """Return the earliest and latest observed dates for a raw dataset."""
        ...

    def get_trading_dates(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        """Return sorted market dates observed in daily raw data."""
        ...

    def get_partition_dates(
        self,
        dataset: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        """Return sorted dates with observed rows or partition observations."""
        ...

    def get_raw_tail(
        self,
        dataset: str,
        before_date: date,
        rows_per_symbol: int,
    ) -> pd.DataFrame:
        """Return the latest raw rows before a date for each symbol."""
        ...

    def get_partition_observations(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
    ) -> pd.DataFrame:
        """Return the latest recorded observations for each requested partition."""
        ...


class DuckDBRepository:
    """Read raw tables through DuckDBStorage without derived writes."""

    def __init__(self, storage: DuckDBStorage) -> None:
        """Initialize a repository backed by one storage instance.

        Args:
            storage: Storage boundary used for read-only database connections.

        """
        self.storage = storage

    def read_guard(self) -> SingleWriterLock:
        """Exclude cooperating writers during a multi-query research scan."""
        return SingleWriterLock(database_lock_path(self.storage.db_path))

    def get_source_identity(self) -> dict[str, object]:
        """Return non-sensitive file metadata for detecting changes during a scan.

        Returns:
            Main-file and WAL metadata; these are hints, not content fingerprints.
        """
        path = self.storage.db_path.resolve()
        wal = path.with_name(path.name + ".wal")
        result: dict[str, object] = {"kind": "duckdb", "path": str(path)}
        for label, candidate in (("main", path), ("wal", wal)):
            exists = candidate.is_file()
            result[f"{label}_exists"] = exists
            if exists:
                stat = candidate.stat()
                result[f"{label}_size"] = stat.st_size
                result[f"{label}_mtime_ns"] = stat.st_mtime_ns
        return result

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        """Return one registered raw dataset within an inclusive date range."""
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        schema = _validate_raw_dataset(dataset)
        query = build_raw_range_query(schema, start_date, end_date, ts_code)
        if not self.storage.exists:
            return pd.DataFrame(columns=list(schema.column_names))
        with self.storage.connect(read_only=True) as connection:
            try:
                return connection.execute(query.sql, query.parameters).fetchdf()
            except Exception as exc:
                raise DataError("raw repository query failed") from exc

    def get_raw_fields(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        fields: tuple[str, ...],
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        """Read only registered consumed columns, avoiding full technical-factor matrices."""
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        schema = _validate_raw_dataset(dataset)
        query = build_raw_range_query(schema, start_date, end_date, ts_code, fields=fields)
        if not self.storage.exists:
            return pd.DataFrame(columns=list(fields))
        with self.storage.connect(read_only=True) as connection:
            try:
                return connection.execute(query.sql, query.parameters).fetchdf()
            except Exception as exc:
                raise DataError("raw projected repository query failed") from exc

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        """Return the observed date bounds for one raw dataset."""
        schema = _validate_raw_dataset(dataset)
        if not self.storage.exists:
            return None, None
        query = build_date_bounds_query(schema)
        with self.storage.connect(read_only=True) as connection:
            try:
                row = connection.execute(query.sql, query.parameters).fetchone()
            except Exception as exc:
                raise DataError("raw repository bounds query failed") from exc
        if row is None:
            return None, None
        return cast(date | None, row[0]), cast(date | None, row[1])

    def get_trading_dates(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        """Return ordered market dates observed in raw daily bars."""
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        if not self.storage.exists:
            return ()
        schema = _validate_raw_dataset(STOCK_DAILY_DATASET)
        query = build_distinct_dates_query(schema, start_date, end_date)
        with self.storage.connect(read_only=True) as connection:
            try:
                rows = connection.execute(query.sql, query.parameters).fetchall()
            except Exception as exc:
                raise DataError("raw repository trading-date query failed") from exc
        return tuple(cast(date, row[0]) for row in rows)

    def get_partition_dates(
        self,
        dataset: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        """Return ordered distinct partition dates for one raw dataset."""
        schema = _validate_raw_dataset(dataset)
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        if not self.storage.exists:
            return ()
        query = build_distinct_dates_query(schema, start_date, end_date)
        with self.storage.connect(read_only=True) as connection:
            try:
                rows = connection.execute(query.sql, query.parameters).fetchall()
            except Exception as exc:
                raise DataError("raw repository partition-date query failed") from exc
        return tuple(cast(date, row[0]) for row in rows)

    def get_raw_tail(
        self,
        dataset: str,
        before_date: date,
        rows_per_symbol: int,
    ) -> pd.DataFrame:
        """Return the latest raw rows before a date for every stock."""
        schema = _validate_raw_dataset(dataset)
        if rows_per_symbol <= 0:
            raise ValueError("rows_per_symbol must be positive")
        if not self.storage.exists:
            return pd.DataFrame(columns=list(schema.column_names))
        query = build_raw_tail_query(schema, before_date, rows_per_symbol)
        with self.storage.connect(read_only=True) as connection:
            try:
                return connection.execute(query.sql, query.parameters).fetchdf()
            except Exception as exc:
                raise DataError("raw repository tail query failed") from exc

    def get_stock_basic_snapshot(self, snapshot_date: date | None = None) -> pd.DataFrame:
        """Return a stock-basic snapshot, defaulting to the latest observed date."""
        if snapshot_date is None:
            if not self.storage.exists:
                return pd.DataFrame(
                    columns=list(get_table_schema(STOCK_BASIC_DATASET).column_names)
                )
            query = build_latest_date_query(get_table_schema(STOCK_BASIC_DATASET))
            with self.storage.connect(read_only=True) as connection:
                row = connection.execute(query.sql, query.parameters).fetchone()
            if row is None or row[0] is None:
                return pd.DataFrame(
                    columns=list(get_table_schema(STOCK_BASIC_DATASET).column_names)
                )
            snapshot_date = cast(date, row[0])
        return self.get_raw(STOCK_BASIC_DATASET, snapshot_date, snapshot_date)

    def get_partition_observations(
        self, dataset: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        """Read the latest per-date observation without inferring absence from rows.

        Args:
            dataset: Registered raw dataset whose partition audit is requested.
            start_date: Inclusive first partition date.
            end_date: Inclusive last partition date.

        Returns:
            Schema-ordered audit rows, one per observed date; no synthetic dates.
            Failed observations supersede older successes for the same date.

        Raises:
            ValueError: The date range is reversed.
            DataError: The dataset or read-only database query is invalid.
        """
        _validate_raw_dataset(dataset)
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        schema = get_table_schema(DATASET_PARTITION_OBSERVATION_DATASET)
        if not self.storage.exists:
            return pd.DataFrame(columns=list(schema.column_names))
        query = build_partition_observations_query(schema, dataset, start_date, end_date)
        with self.storage.connect(read_only=True) as connection:
            try:
                return connection.execute(query.sql, query.parameters).fetchdf()
            except Exception as exc:
                # 数据库驱动异常统一在数据层转为脱敏业务异常
                raise DataError("repository partition observation query failed") from exc

    def get_stock_daily(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw daily bars for the requested range and optional symbol."""
        return self.get_raw(STOCK_DAILY_DATASET, start_date, end_date, ts_code)

    def get_stock_daily_basic(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw daily-basic rows for the requested range and optional symbol."""
        return self.get_raw(STOCK_DAILY_BASIC_DATASET, start_date, end_date, ts_code)

    def get_stock_adj_factor(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw adjustment factors for the requested range and optional symbol."""
        return self.get_raw(STOCK_ADJ_FACTOR_DATASET, start_date, end_date, ts_code)

    def get_stock_st(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw stock-status rows for the requested range and optional symbol."""
        return self.get_raw(STOCK_ST_DATASET, start_date, end_date, ts_code)

    def get_stock_suspend(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw suspension rows for the requested range and optional symbol."""
        return self.get_raw(STOCK_SUSPEND_DATASET, start_date, end_date, ts_code)

    def get_stock_limit(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw price-limit rows for the requested range and optional symbol."""
        return self.get_raw(STOCK_LIMIT_DATASET, start_date, end_date, ts_code)

    def get_stock_factor_pro(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        """Return raw factor-pro rows for the requested range and optional symbol."""
        return self.get_raw(STOCK_FACTOR_PRO_DATASET, start_date, end_date, ts_code)


def _validate_raw_dataset(dataset: str) -> TableSchema:
    """Return the registered raw schema after validating the dataset name."""
    if dataset not in RAW_DATASETS:
        raise DataError("repository only exposes raw datasets")
    return get_table_schema(dataset)
