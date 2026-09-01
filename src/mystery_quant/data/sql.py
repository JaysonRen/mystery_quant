"""Small SQL helpers for registered DuckDB identifiers."""

from __future__ import annotations


def quote_identifier(identifier: str) -> str:
    """Quote one DuckDB identifier without interpolating its value semantics."""
    return '"' + identifier.replace('"', '""') + '"'


def quote_table(dataset: str) -> str:
    """Quote a schema-qualified dataset name."""
    schema_name, table_name = dataset.split(".", maxsplit=1)
    return f"{quote_identifier(schema_name)}.{quote_identifier(table_name)}"
