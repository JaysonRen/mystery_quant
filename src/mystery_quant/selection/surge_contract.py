"""Frozen raw-input contract for the surge peer reproduction study."""

from __future__ import annotations

from typing import Final

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.schemas import get_table_schema

CONTRACT_ID: Final[str] = "surge_peer_v1"
CALCULATION_REVISION: Final[str] = "input_contract_v1"
GRAPH_LOOKBACK_SESSIONS: Final[int] = 120

SOURCE_FIELDS: Final[dict[str, tuple[str, ...]]] = {
    STOCK_DAILY_DATASET: (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "pct_chg",
        "amount",
        "vol",
    ),
    STOCK_ADJ_FACTOR_DATASET: ("ts_code", "trade_date", "adj_factor"),
    STOCK_DAILY_BASIC_DATASET: ("ts_code", "trade_date", "turnover_rate", "circ_mv"),
    STOCK_LIMIT_DATASET: ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit"),
    STOCK_ST_DATASET: ("ts_code", "trade_date", "type", "type_name"),
    STOCK_SUSPEND_DATASET: (
        "ts_code",
        "trade_date",
        "suspend_type",
        "suspend_timing",
    ),
    STOCK_BASIC_DATASET: (
        "ts_code",
        "snapshot_date",
        "name",
        "industry",
        "market",
        "list_status",
        "list_date",
        "delist_date",
    ),
}

UNIT_CONVERSIONS: Final[dict[str, str]] = {
    "raw.stock_daily.pct_chg": "fraction = pct_chg / 100",
    "raw.stock_daily.amount": "yuan = amount * 1000",
    "raw.stock_daily.vol": "hands, unchanged",
    "raw.stock_daily_basic.turnover_rate": "percentage points, unchanged",
    "raw.stock_daily_basic.circ_mv": "ten thousand yuan, unchanged",
}


def validate_source_contract() -> None:
    """Check consumed raw fields and keys against the physical registry."""
    for dataset, fields in SOURCE_FIELDS.items():
        schema = get_table_schema(dataset)
        if not set(fields).issubset(schema.column_names):
            raise ValueError(f"surge source fields differ from schema: {dataset}")
        if not set(schema.key_columns).issubset(fields):
            raise ValueError(f"surge source key is incomplete: {dataset}")
