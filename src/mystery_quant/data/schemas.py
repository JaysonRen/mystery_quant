"""Raw DuckDB schemas and independent file-evidence supplier fields."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    META_DATASETS,
    RAW_DATASETS,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)


@dataclass(frozen=True)
class ColumnSpec:
    """A physical database column."""

    name: str
    duckdb_type: str
    nullable: bool = True


@dataclass(frozen=True)
class TableSchema:
    """Physical columns, supplier fields, and natural key for one dataset."""

    dataset: str
    columns: tuple[ColumnSpec, ...]
    key_columns: tuple[str, ...]
    source_columns: tuple[str, ...]
    date_columns: tuple[str, ...] = ()
    numeric_columns: tuple[str, ...] = ()
    date_index_column: str | None = None

    @property
    def column_names(self) -> tuple[str, ...]:
        """Return physical columns in insertion order."""
        return tuple(column.name for column in self.columns)

    @property
    def request_fields(self) -> str:
        """Return the supplier field list for this dataset."""
        return ",".join(self.source_columns)

    @property
    def index_name(self) -> str | None:
        """Return the deterministic secondary index name, if applicable."""
        if self.date_index_column is None:
            return None
        return f"idx_{self.dataset.replace('.', '_')}_{self.date_index_column}"


def _column(
    name: str,
    *,
    key: bool = False,
    date: bool = False,
    numeric: bool = False,
    duckdb_type: str | None = None,
) -> ColumnSpec:
    resolved_type = duckdb_type or ("DATE" if date else "DOUBLE" if numeric else "VARCHAR")
    return ColumnSpec(name, resolved_type, nullable=not key)


def _raw_schema(
    dataset: str,
    table_columns: tuple[str, ...],
    source_columns: tuple[str, ...],
    key_columns: tuple[str, ...],
    *,
    date_columns: tuple[str, ...] = (),
    numeric_columns: tuple[str, ...] = (),
    date_index_column: str,
) -> TableSchema:
    columns = tuple(
        _column(
            name,
            key=name in key_columns,
            date=name in date_columns or name == date_index_column,
            numeric=name in numeric_columns,
        )
        for name in table_columns
    )
    return TableSchema(
        dataset,
        columns,
        key_columns,
        source_columns,
        date_columns,
        numeric_columns,
        date_index_column,
    )


# 仅用于文件证据，不进入 TABLE_SCHEMAS 或数据库建表与同步。
DIVIDEND_FIELDS: Final = (
    "ts_code",
    "end_date",
    "ann_date",
    "div_proc",
    "stk_div",
    "stk_bo_rate",
    "stk_co_rate",
    "cash_div",
    "cash_div_tax",
    "record_date",
    "ex_date",
    "pay_date",
    "div_listdate",
    "imp_ann_date",
    "base_date",
    "base_share",
)
DIVIDEND_DATES: Final = (
    "end_date",
    "ann_date",
    "record_date",
    "ex_date",
    "pay_date",
    "div_listdate",
    "imp_ann_date",
    "base_date",
)
DIVIDEND_NUMBERS: Final = (
    "stk_div",
    "stk_bo_rate",
    "stk_co_rate",
    "cash_div",
    "cash_div_tax",
    "base_share",
)
DIVIDEND_EVIDENCE_SCHEMA: Final = TableSchema(
    "evidence.dividend",
    (
        ColumnSpec("response_id", "VARCHAR", False),
        ColumnSpec("row_index", "BIGINT", False),
        *(
            _column(name, date=name in DIVIDEND_DATES, numeric=name in DIVIDEND_NUMBERS)
            for name in DIVIDEND_FIELDS
        ),
    ),
    ("response_id", "row_index"),
    DIVIDEND_FIELDS,
    DIVIDEND_DATES,
    DIVIDEND_NUMBERS,
)


_STOCK_BASIC_SOURCE_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "symbol",
    "name",
    "area",
    "industry",
    "market",
    "exchange",
    "list_status",
    "list_date",
    "delist_date",
    "is_hs",
)
STOCK_BASIC_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_BASIC_DATASET,
    ("ts_code", "snapshot_date", *_STOCK_BASIC_SOURCE_COLUMNS[1:]),
    _STOCK_BASIC_SOURCE_COLUMNS,
    ("ts_code", "snapshot_date"),
    date_columns=("list_date", "delist_date"),
    date_index_column="snapshot_date",
)

STOCK_DAILY_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_DAILY_DATASET,
    (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ),
    (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ),
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    numeric_columns=(
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "change",
        "pct_chg",
        "vol",
        "amount",
    ),
    date_index_column="trade_date",
)

_DAILY_BASIC_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "close",
    "turnover_rate",
    "turnover_rate_f",
    "volume_ratio",
    "pe",
    "pe_ttm",
    "pb",
    "ps",
    "ps_ttm",
    "dv_ratio",
    "dv_ttm",
    "total_share",
    "float_share",
    "free_share",
    "total_mv",
    "circ_mv",
)
STOCK_DAILY_BASIC_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_DAILY_BASIC_DATASET,
    _DAILY_BASIC_COLUMNS,
    _DAILY_BASIC_COLUMNS,
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    numeric_columns=_DAILY_BASIC_COLUMNS[2:],
    date_index_column="trade_date",
)

STOCK_ADJ_FACTOR_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_ADJ_FACTOR_DATASET,
    ("ts_code", "trade_date", "adj_factor"),
    ("ts_code", "trade_date", "adj_factor"),
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    numeric_columns=("adj_factor",),
    date_index_column="trade_date",
)

_ST_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "name",
    "type",
    "type_name",
)
STOCK_ST_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_ST_DATASET,
    _ST_COLUMNS,
    _ST_COLUMNS,
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    date_index_column="trade_date",
)

_SUSPEND_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "suspend_type",
    "suspend_timing",
)
STOCK_SUSPEND_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_SUSPEND_DATASET,
    _SUSPEND_COLUMNS,
    _SUSPEND_COLUMNS,
    ("ts_code", "trade_date", "suspend_type"),
    date_columns=("trade_date",),
    date_index_column="trade_date",
)

_LIMIT_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "pre_close",
    "up_limit",
    "down_limit",
)
STOCK_LIMIT_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_LIMIT_DATASET,
    _LIMIT_COLUMNS,
    _LIMIT_COLUMNS,
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    numeric_columns=_LIMIT_COLUMNS[2:],
    date_index_column="trade_date",
)

_FACTOR_PRO_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "open_hfq",
    "high_hfq",
    "low_hfq",
    "close_hfq",
    "ma_hfq_5",
    "ma_hfq_10",
    "ma_hfq_20",
    "ma_hfq_60",
    "ma_hfq_90",
    "ma_hfq_250",
    "macd_hfq",
    "macd_dea_hfq",
    "macd_dif_hfq",
    "kdj_hfq",
    "kdj_k_hfq",
    "kdj_d_hfq",
    "rsi_hfq_6",
    "rsi_hfq_12",
    "rsi_hfq_24",
    "boll_lower_hfq",
    "boll_mid_hfq",
    "boll_upper_hfq",
    "atr_hfq",
    "cci_hfq",
    "roc_hfq",
    "trix_hfq",
    "obv_hfq",
    "wr_hfq",
)
STOCK_FACTOR_PRO_SCHEMA: Final[TableSchema] = _raw_schema(
    STOCK_FACTOR_PRO_DATASET,
    _FACTOR_PRO_COLUMNS,
    _FACTOR_PRO_COLUMNS,
    ("ts_code", "trade_date"),
    date_columns=("trade_date",),
    numeric_columns=_FACTOR_PRO_COLUMNS[2:],
    date_index_column="trade_date",
)


def _meta_schema(
    dataset: str,
    columns: tuple[ColumnSpec, ...],
    key_columns: tuple[str, ...],
) -> TableSchema:
    names = tuple(column.name for column in columns)
    return TableSchema(dataset, columns, key_columns, names)


SYNC_RUN_SCHEMA: Final[TableSchema] = _meta_schema(
    SYNC_RUN_DATASET,
    (
        _column("run_id", key=True),
        _column("dataset"),
        _column("requested_start", duckdb_type="DATE"),
        _column("requested_end", duckdb_type="DATE"),
        _column("status"),
        _column("rows_received", duckdb_type="BIGINT"),
        _column("rows_written", duckdb_type="BIGINT"),
        _column("observed_start", duckdb_type="DATE"),
        _column("observed_end", duckdb_type="DATE"),
        _column("error_type"),
        _column("started_at", duckdb_type="TIMESTAMPTZ"),
        _column("ended_at", duckdb_type="TIMESTAMPTZ"),
    ),
    ("run_id",),
)

SYNC_CHECKPOINT_SCHEMA: Final[TableSchema] = _meta_schema(
    SYNC_CHECKPOINT_DATASET,
    (
        _column("dataset", key=True),
        _column("scope", key=True),
        _column("last_success_date", duckdb_type="DATE"),
        _column("last_success_cursor"),
        _column("last_run_id"),
        _column("updated_at", duckdb_type="TIMESTAMPTZ"),
    ),
    ("dataset", "scope"),
)

DATASET_PARTITION_OBSERVATION_SCHEMA: Final[TableSchema] = _meta_schema(
    DATASET_PARTITION_OBSERVATION_DATASET,
    (
        _column("dataset", key=True),
        _column("partition_date", key=True, duckdb_type="DATE"),
        _column("run_id", key=True),
        _column("rows_received", duckdb_type="BIGINT"),
        _column("rows_written", duckdb_type="BIGINT"),
        _column("observation_status"),
        _column("observed_at", duckdb_type="TIMESTAMPTZ"),
    ),
    ("dataset", "partition_date", "run_id"),
)


TABLE_SCHEMAS: Mapping[str, TableSchema] = MappingProxyType(
    {
        schema.dataset: schema
        for schema in (
            STOCK_BASIC_SCHEMA,
            STOCK_DAILY_SCHEMA,
            STOCK_DAILY_BASIC_SCHEMA,
            STOCK_ADJ_FACTOR_SCHEMA,
            STOCK_ST_SCHEMA,
            STOCK_SUSPEND_SCHEMA,
            STOCK_LIMIT_SCHEMA,
            STOCK_FACTOR_PRO_SCHEMA,
            SYNC_RUN_SCHEMA,
            SYNC_CHECKPOINT_SCHEMA,
            DATASET_PARTITION_OBSERVATION_SCHEMA,
        )
    }
)

SCHEMA_NAMES: Final[tuple[str, ...]] = ("raw", "meta")
EXPECTED_DATASETS: Final[tuple[str, ...]] = (*RAW_DATASETS, *META_DATASETS)


def get_table_schema(dataset: str) -> TableSchema:
    """Return the registered schema for a dataset."""
    return TABLE_SCHEMAS[dataset]


def build_create_table_sql(schema: TableSchema) -> str:
    """Build a deterministic CREATE TABLE statement."""
    schema_name, table_name = schema.dataset.split(".", maxsplit=1)
    definitions = [
        f'"{column.name}" {column.duckdb_type}{"" if column.nullable else " NOT NULL"}'
        for column in schema.columns
    ]
    keys = ", ".join(f'"{name}"' for name in schema.key_columns)
    definitions.append(f"PRIMARY KEY ({keys})")
    return f'CREATE TABLE IF NOT EXISTS "{schema_name}"."{table_name}" ({", ".join(definitions)});'


def build_create_index_sql(schema: TableSchema) -> str | None:
    """Build the date-range index statement for a raw dataset."""
    if schema.index_name is None or schema.date_index_column is None:
        return None
    schema_name, table_name = schema.dataset.split(".", maxsplit=1)
    return (
        f'CREATE INDEX IF NOT EXISTS "{schema.index_name}" '
        f'ON "{schema_name}"."{table_name}" ("{schema.date_index_column}");'
    )
