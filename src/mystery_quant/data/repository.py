"""raw 数据只读仓储。"""

from __future__ import annotations

from datetime import date
from typing import Protocol, cast

import pandas as pd

from mystery_quant.constants import (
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
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.schemas import TableSchema, get_table_schema
from mystery_quant.data.sql import quote_identifier, quote_table
from mystery_quant.data.storage import DuckDBStorage


class DataRepository(Protocol):
    """因子和上层业务可依赖的只读接口。"""

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame: ...

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]: ...

    def get_trading_dates(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]: ...

    def get_partition_dates(
        self,
        dataset: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]: ...

    def get_raw_tail(
        self,
        dataset: str,
        before_date: date,
        rows_per_symbol: int,
    ) -> pd.DataFrame: ...


class DuckDBRepository:
    """通过 DuckDBStorage 读取 raw 表，不执行过滤或派生写入。"""

    def __init__(self, storage: DuckDBStorage) -> None:
        self.storage = storage

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        if dataset not in RAW_DATASETS:
            raise DataError("repository only exposes raw datasets")
        if start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        schema = get_table_schema(dataset)
        date_column = "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
        conditions = [f"{quote_identifier(date_column)} BETWEEN ? AND ?"]
        parameters: list[object] = [start_date, end_date]
        if ts_code is not None:
            conditions.append(f"{quote_identifier('ts_code')} = ?")
            parameters.append(ts_code)
        selected_columns = ", ".join(quote_identifier(column) for column in schema.column_names)
        sql = (
            f"SELECT {selected_columns} "
            f"FROM {quote_table(dataset)} "
            f"WHERE {' AND '.join(conditions)} "
            f"ORDER BY {quote_identifier(date_column)}, {quote_identifier('ts_code')}"
        )
        if not self.storage.exists:
            return pd.DataFrame(columns=list(schema.column_names))
        with self.storage.connect(read_only=True) as connection:
            try:
                return cast(pd.DataFrame, connection.execute(sql, parameters).fetchdf())
            except Exception as exc:
                raise DataError("raw repository query failed") from exc

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        """Return the observed date bounds for one raw dataset."""
        _validate_raw_dataset(dataset)
        if not self.storage.exists:
            return None, None
        date_column = _date_column(dataset)
        sql = (
            f"SELECT MIN({quote_identifier(date_column)}), MAX({quote_identifier(date_column)}) "
            f"FROM {quote_table(dataset)}"
        )
        with self.storage.connect(read_only=True) as connection:
            try:
                row = connection.execute(sql).fetchone()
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
        conditions: list[str] = []
        parameters: list[object] = []
        if start_date is not None:
            conditions.append('"trade_date" >= ?')
            parameters.append(start_date)
        if end_date is not None:
            conditions.append('"trade_date" <= ?')
            parameters.append(end_date)
        where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        date_identifier = quote_identifier("trade_date")
        sql = (
            f"SELECT DISTINCT {date_identifier} FROM {quote_table(STOCK_DAILY_DATASET)}"
            f"{where_clause} ORDER BY {date_identifier}"
        )
        with self.storage.connect(read_only=True) as connection:
            try:
                rows = connection.execute(sql, parameters).fetchall()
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
        _validate_raw_dataset(dataset)
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("start_date must not exceed end_date")
        if not self.storage.exists:
            return ()
        date_column = _date_column(dataset)
        conditions: list[str] = []
        parameters: list[object] = []
        if start_date is not None:
            conditions.append(f"{quote_identifier(date_column)} >= ?")
            parameters.append(start_date)
        if end_date is not None:
            conditions.append(f"{quote_identifier(date_column)} <= ?")
            parameters.append(end_date)
        where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        date_identifier = quote_identifier(date_column)
        sql = (
            f"SELECT DISTINCT {date_identifier} FROM {quote_table(dataset)}"
            f"{where_clause} ORDER BY {date_identifier}"
        )
        with self.storage.connect(read_only=True) as connection:
            try:
                rows = connection.execute(sql, parameters).fetchall()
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
        date_column = _date_column(dataset)
        selected_columns = ", ".join(quote_identifier(column) for column in schema.column_names)
        tie_breakers = [name for name in schema.key_columns if name not in ("ts_code", date_column)]
        window_order = ", ".join(
            [
                f"{quote_identifier(date_column)} DESC",
                *(f"{quote_identifier(name)} ASC" for name in tie_breakers),
            ]
        )
        result_order = ", ".join(
            [
                quote_identifier(date_column),
                quote_identifier("ts_code"),
                *(quote_identifier(name) for name in tie_breakers),
            ]
        )
        sql = (
            f"SELECT {selected_columns} FROM ("
            f"SELECT {selected_columns}, ROW_NUMBER() OVER ("
            f"PARTITION BY {quote_identifier('ts_code')} ORDER BY {window_order}) "
            f"AS {quote_identifier('_tail_row')} FROM {quote_table(dataset)} "
            f"WHERE {quote_identifier(date_column)} < ?"
            f") WHERE {quote_identifier('_tail_row')} <= ? ORDER BY {result_order}"
        )
        with self.storage.connect(read_only=True) as connection:
            try:
                return cast(
                    pd.DataFrame,
                    connection.execute(sql, [before_date, rows_per_symbol]).fetchdf(),
                )
            except Exception as exc:
                raise DataError("raw repository tail query failed") from exc

    def get_stock_basic_snapshot(self, snapshot_date: date | None = None) -> pd.DataFrame:
        if snapshot_date is None:
            if not self.storage.exists:
                return pd.DataFrame(
                    columns=list(get_table_schema(STOCK_BASIC_DATASET).column_names)
                )
            with self.storage.connect(read_only=True) as connection:
                row = connection.execute(
                    f"SELECT MAX({quote_identifier('snapshot_date')}) "
                    f"FROM {quote_table(STOCK_BASIC_DATASET)}"
                ).fetchone()
            if row is None or row[0] is None:
                return pd.DataFrame(
                    columns=list(get_table_schema(STOCK_BASIC_DATASET).column_names)
                )
            snapshot_date = row[0]
        return self.get_raw(STOCK_BASIC_DATASET, snapshot_date, snapshot_date)

    def get_stock_daily(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_DAILY_DATASET, start_date, end_date, ts_code)

    def get_stock_daily_basic(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_DAILY_BASIC_DATASET, start_date, end_date, ts_code)

    def get_stock_adj_factor(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_ADJ_FACTOR_DATASET, start_date, end_date, ts_code)

    def get_stock_st(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_ST_DATASET, start_date, end_date, ts_code)

    def get_stock_suspend(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_SUSPEND_DATASET, start_date, end_date, ts_code)

    def get_stock_limit(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_LIMIT_DATASET, start_date, end_date, ts_code)

    def get_stock_factor_pro(
        self, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        return self.get_raw(STOCK_FACTOR_PRO_DATASET, start_date, end_date, ts_code)


def _validate_raw_dataset(dataset: str) -> TableSchema:
    """Return the registered raw schema after validating the dataset name."""
    if dataset not in RAW_DATASETS:
        raise DataError("repository only exposes raw datasets")
    return get_table_schema(dataset)


def _date_column(dataset: str) -> str:
    """Return the registered partition date column for a raw dataset."""
    return "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
