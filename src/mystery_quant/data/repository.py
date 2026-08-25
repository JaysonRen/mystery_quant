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
from mystery_quant.data.schemas import get_table_schema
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
        conditions = [f'"{date_column}" BETWEEN ? AND ?']
        parameters: list[object] = [start_date, end_date]
        if ts_code is not None:
            conditions.append('"ts_code" = ?')
            parameters.append(ts_code)
        schema_name, table_name = dataset.split(".", maxsplit=1)
        selected_columns = ", ".join(f'"{column}"' for column in schema.column_names)
        sql = (
            f"SELECT {selected_columns} "
            f'FROM "{schema_name}"."{table_name}" '
            f"WHERE {' AND '.join(conditions)} "
            f'ORDER BY "{date_column}", "ts_code"'
        )
        if not self.storage.exists:
            return pd.DataFrame(columns=list(schema.column_names))
        with self.storage.connect(read_only=True) as connection:
            try:
                return cast(pd.DataFrame, connection.execute(sql, parameters).fetchdf())
            except Exception as exc:
                raise DataError("raw repository query failed") from exc

    def get_stock_basic_snapshot(self, snapshot_date: date | None = None) -> pd.DataFrame:
        if snapshot_date is None:
            if not self.storage.exists:
                return pd.DataFrame(
                    columns=list(get_table_schema(STOCK_BASIC_DATASET).column_names)
                )
            with self.storage.connect(read_only=True) as connection:
                row = connection.execute(
                    'SELECT MAX("snapshot_date") FROM "raw"."stock_basic"'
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
