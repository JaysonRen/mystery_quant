"""Pure SQL construction for raw repository reads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from mystery_quant.data.schemas import TableSchema
from mystery_quant.data.sql import quote_identifier, quote_table


@dataclass(frozen=True)
class QuerySpec:
    """A parameterized query and its bound values."""

    sql: str
    parameters: tuple[object, ...] = ()


def build_raw_range_query(
    schema: TableSchema,
    start_date: date,
    end_date: date,
    ts_code: str | None = None,
    *,
    fields: tuple[str, ...] | None = None,
) -> QuerySpec:
    """Build a deterministic raw range query from the registered schema."""
    date_column = _date_column(schema)
    conditions = [f"{quote_identifier(date_column)} BETWEEN ? AND ?"]
    parameters: list[object] = [start_date, end_date]
    if ts_code is not None:
        conditions.append(f"{quote_identifier('ts_code')} = ?")
        parameters.append(ts_code)
    if fields is not None and (
        not fields
        or len(set(fields)) != len(fields)
        or not set(fields).issubset(schema.column_names)
    ):
        raise ValueError("raw projection must contain unique registered fields")
    selected = (
        _selected_columns(schema)
        if fields is None
        else ", ".join(quote_identifier(name) for name in fields)
    )
    return QuerySpec(
        sql=(
            f"SELECT {selected} FROM {quote_table(schema.dataset)} "
            f"WHERE {' AND '.join(conditions)} "
            f"ORDER BY {quote_identifier(date_column)}, {quote_identifier('ts_code')}"
        ),
        parameters=tuple(parameters),
    )


def build_date_bounds_query(schema: TableSchema) -> QuerySpec:
    """Build a date-bound query for one registered raw table."""
    date_column = _date_column(schema)
    return QuerySpec(
        sql=(
            f"SELECT MIN({quote_identifier(date_column)}), "
            f"MAX({quote_identifier(date_column)}) FROM {quote_table(schema.dataset)}"
        )
    )


def build_latest_date_query(schema: TableSchema) -> QuerySpec:
    """Build a query for the latest observed partition date."""
    date_column = _date_column(schema)
    identifier = quote_identifier(date_column)
    return QuerySpec(sql=f"SELECT MAX({identifier}) FROM {quote_table(schema.dataset)}")


def build_distinct_dates_query(
    schema: TableSchema,
    start_date: date | None = None,
    end_date: date | None = None,
) -> QuerySpec:
    """Build an ordered distinct-date query with optional bounds."""
    date_column = _date_column(schema)
    conditions: list[str] = []
    parameters: list[object] = []
    if start_date is not None:
        conditions.append(f"{quote_identifier(date_column)} >= ?")
        parameters.append(start_date)
    if end_date is not None:
        conditions.append(f"{quote_identifier(date_column)} <= ?")
        parameters.append(end_date)
    where_clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
    identifier = quote_identifier(date_column)
    return QuerySpec(
        sql=(
            f"SELECT DISTINCT {identifier} FROM {quote_table(schema.dataset)}"
            f"{where_clause} ORDER BY {identifier}"
        ),
        parameters=tuple(parameters),
    )


def build_raw_tail_query(
    schema: TableSchema,
    before_date: date,
    rows_per_symbol: int,
) -> QuerySpec:
    """Build a bounded latest-rows-per-symbol query."""
    if rows_per_symbol <= 0:
        raise ValueError("rows_per_symbol must be positive")
    date_column = _date_column(schema)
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
    tail_row = quote_identifier("_tail_row")
    selected = _selected_columns(schema)
    return QuerySpec(
        sql=(
            f"SELECT {selected} FROM ("
            f"SELECT {selected}, ROW_NUMBER() OVER ("
            f"PARTITION BY {quote_identifier('ts_code')} ORDER BY {window_order}) "
            f"AS {tail_row} FROM {quote_table(schema.dataset)} "
            f"WHERE {quote_identifier(date_column)} < ?"
            f") WHERE {tail_row} <= ? ORDER BY {result_order}"
        ),
        parameters=(before_date, rows_per_symbol),
    )


def build_partition_observations_query(
    schema: TableSchema, dataset: str, start_date: date, end_date: date
) -> QuerySpec:
    """Select the latest audit evidence per date, including failed observations."""
    return QuerySpec(
        sql=(
            f"SELECT {_selected_columns(schema)} FROM {quote_table(schema.dataset)} "
            "WHERE dataset = ? AND partition_date BETWEEN ? AND ? "
            "QUALIFY ROW_NUMBER() OVER (PARTITION BY dataset, partition_date "
            "ORDER BY observed_at DESC NULLS LAST, run_id DESC) = 1 "
            "ORDER BY partition_date"
        ),
        parameters=(dataset, start_date, end_date),
    )


def _date_column(schema: TableSchema) -> str:
    if schema.date_index_column is None:
        raise ValueError(f"raw schema has no date column: dataset={schema.dataset}")
    return schema.date_index_column


def _selected_columns(schema: TableSchema) -> str:
    return ", ".join(quote_identifier(column) for column in schema.column_names)
