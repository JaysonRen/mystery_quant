"""Read and validate frozen surge inputs without changing raw data."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mystery_quant.constants import (
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_ROWS_OBSERVED,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.selection.surge_contract import (
    CALCULATION_REVISION,
    CONTRACT_ID,
    GRAPH_LOOKBACK_SESSIONS,
    SOURCE_FIELDS,
    UNIT_CONVERSIONS,
    validate_source_contract,
)

_VALID_OBSERVATIONS = frozenset((OBSERVATION_ROWS_OBSERVED, OBSERVATION_EMPTY_CONFIRMED))
_STATUS_COLUMNS = (
    "signal_date",
    "ts_code",
    "input_status",
    "missing_reason",
    "st_status",
    "suspend_status",
    "pct_chg_fraction",
    "amount_yuan",
)


def _canonical_value(value: Any) -> Any:
    if value is None or bool(pd.isna(value)):
        return None
    if isinstance(value, (date, datetime, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, np.generic):
        return value.item()
    return value


def _frame_hash(frame: pd.DataFrame, columns: tuple[str, ...], keys: tuple[str, ...]) -> str:
    digest = hashlib.sha256()
    ordered = frame.loc[:, list(columns)].sort_values(list(keys), kind="stable")
    for row in ordered.itertuples(index=False, name=None):
        payload = json.dumps(
            [_canonical_value(value) for value in row],
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        digest.update(payload.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _validated_frame(dataset: str, frame: pd.DataFrame) -> pd.DataFrame:
    schema = get_table_schema(dataset)
    if tuple(frame.columns) != schema.column_names:
        raise ValueError(f"raw column order differs from schema: {dataset}")
    if frame.loc[:, list(schema.key_columns)].isna().any().any():
        raise ValueError(f"raw key is missing: {dataset}")
    if frame.duplicated(list(schema.key_columns)).any():
        raise ValueError(f"duplicate raw key: {dataset}")
    return frame


def _month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, next_month - timedelta(days=1)


def prepare_surge_month(
    repository: DataRepository,
    month: date,
    signal_start: date,
    signal_end: date,
    output_dir: Path,
    expected_source_hash: str | None = None,
) -> dict[str, Any]:
    """Validate one market month and write a bounded input-status artifact.

    Args:
        repository: Read-only registered raw-data interface.
        month: Any date in the requested market month.
        signal_start: First signal date in this output block.
        signal_end: Last signal date in this output block.
        output_dir: Caller-owned directory for derived files.
        expected_source_hash: Optional identity frozen by an earlier block.

    Returns:
        Source identity and output metadata for this block.

    Raises:
        ValueError: The date coverage, raw contract, or frozen identity is invalid.
    """
    validate_source_contract()
    month_start, month_end = _month_bounds(month)
    if not month_start <= signal_start <= signal_end <= month_end:
        raise ValueError("signal block must lie within the requested month")
    prior = repository.get_trading_dates(end_date=month_start - timedelta(days=1))
    sessions = repository.get_trading_dates(month_start, month_end)
    if len(prior) < GRAPH_LOOKBACK_SESSIONS or not sessions:
        raise ValueError("insufficient observed market calendar coverage")
    if signal_start not in sessions or signal_end not in sessions:
        raise ValueError("signal boundary is absent from observed market calendar")
    calendar = tuple(prior[-GRAPH_LOOKBACK_SESSIONS:]) + sessions
    if len(set(calendar)) != len(calendar) or tuple(sorted(calendar)) != calendar:
        raise ValueError("observed market calendar is not ordered and unique")
    source_start, source_end = calendar[0], sessions[-1]

    raw: dict[str, pd.DataFrame] = {}
    observations: dict[str, pd.DataFrame] = {}
    source_details: dict[str, dict[str, Any]] = {}
    for dataset in SOURCE_FIELDS:
        frame = _validated_frame(dataset, repository.get_raw(dataset, source_start, source_end))
        raw[dataset] = frame
        schema = get_table_schema(dataset)
        audit = repository.get_partition_observations(dataset, source_start, source_end)
        audit_schema = get_table_schema("meta.dataset_partition_observation")
        if tuple(audit.columns) != audit_schema.column_names:
            raise ValueError(f"observation columns differ from schema: {dataset}")
        if audit.duplicated(["dataset", "partition_date"]).any():
            raise ValueError(f"duplicate latest partition observation: {dataset}")
        observations[dataset] = audit
        source_details[dataset] = {
            "bounds": [source_start.isoformat(), source_end.isoformat()],
            "rows": len(frame),
            "columns": list(schema.column_names),
            "content_hash": _frame_hash(frame, schema.column_names, schema.key_columns),
            "observation_hash": _frame_hash(
                audit, audit_schema.column_names, ("dataset", "partition_date", "run_id")
            ),
            "observation_rows": len(audit),
            "observation_columns": list(audit_schema.column_names),
            "observation_run_ids": sorted(audit["run_id"].dropna().astype(str).unique().tolist()),
        }

    calendar_hash = hashlib.sha256(
        "\n".join(day.isoformat() for day in calendar).encode("ascii")
    ).hexdigest()
    source_identity = {
        "contract_id": CONTRACT_ID,
        "calculation_revision": CALCULATION_REVISION,
        "month": month_start.isoformat()[:7],
        "source_bounds": [source_start.isoformat(), source_end.isoformat()],
        "calendar_hash": calendar_hash,
        "sources": source_details,
        "unit_conversions": UNIT_CONVERSIONS,
    }
    source_hash = hashlib.sha256(
        json.dumps(source_identity, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()
    if expected_source_hash is not None and expected_source_hash != source_hash:
        raise ValueError("surge source identity changed")

    daily = raw[STOCK_DAILY_DATASET].copy()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"]).dt.date
    block_days = tuple(day for day in sessions if signal_start <= day <= signal_end)
    first_seen = daily.groupby("ts_code")["trade_date"].min()
    grid = pd.MultiIndex.from_product(
        [block_days, sorted(first_seen.index)], names=["signal_date", "ts_code"]
    ).to_frame(index=False)
    grid = grid.loc[grid["signal_date"].ge(grid["ts_code"].map(first_seen))]
    bars = daily.rename(columns={"trade_date": "signal_date"})
    status = grid.merge(
        bars, on=["signal_date", "ts_code"], how="left", validate="one_to_one", indicator=True
    )

    price_names = ("open", "high", "low", "close", "pre_close")
    prices = status.loc[:, list(price_names)].apply(pd.to_numeric, errors="coerce")
    price_valid = np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
    ohlc_valid = (
        prices["low"].le(prices[["open", "close"]].min(axis=1))
        & prices["high"].ge(prices[["open", "close"]].max(axis=1))
        & prices["low"].le(prices["high"])
    )
    has_bar = status["_merge"].eq("both")
    status["input_status"] = np.select(
        [~has_bar, ~price_valid | ~ohlc_valid], ["unknown", "invalid"], default="valid"
    )
    status["missing_reason"] = np.select(
        [~has_bar, ~price_valid, ~ohlc_valid],
        ["daily_missing", "price_invalid", "ohlc_inconsistent"],
        default="",
    )
    pct_chg = pd.to_numeric(status["pct_chg"], errors="coerce")
    amount = pd.to_numeric(status["amount"], errors="coerce")
    volume = pd.to_numeric(status["vol"], errors="coerce")
    status["pct_chg_fraction"] = pct_chg / 100
    status["amount_yuan"] = amount * 1000
    for field, values, must_be_nonnegative in (
        ("pct_chg", pct_chg, False),
        ("amount", amount, True),
        ("vol", volume, True),
    ):
        invalid = ~np.isfinite(values)
        if must_be_nonnegative:
            invalid |= values.lt(0)
        affected = invalid & has_bar & status["input_status"].eq("valid")
        status.loc[affected, "input_status"] = "unknown"
        status.loc[affected & status["missing_reason"].eq(""), "missing_reason"] = (
            f"daily_{field}_unknown"
        )

    for dataset, column in (
        (STOCK_ST_DATASET, "st_status"),
        (STOCK_SUSPEND_DATASET, "suspend_status"),
    ):
        records = raw[dataset].copy()
        records["trade_date"] = pd.to_datetime(records["trade_date"]).dt.date
        marked = pd.MultiIndex.from_frame(records[["trade_date", "ts_code"]])
        audit = observations[dataset].copy()
        audit["partition_date"] = pd.to_datetime(audit["partition_date"]).dt.date
        confirmed = set(
            audit.loc[audit["observation_status"].isin(_VALID_OBSERVATIONS), "partition_date"]
        )
        keys = pd.MultiIndex.from_frame(status[["signal_date", "ts_code"]])
        status[column] = np.select(
            [keys.isin(marked), status["signal_date"].isin(confirmed)],
            ["marked", "not_marked"],
            default="unknown",
        )
        unknown = status[column].eq("unknown")
        status.loc[unknown & status["input_status"].eq("valid"), "input_status"] = "unknown"
        status.loc[unknown & status["missing_reason"].eq(""), "missing_reason"] = (
            "st_observation_unknown"
            if dataset == STOCK_ST_DATASET
            else "suspend_observation_unknown"
        )

    for dataset, field in (
        (STOCK_ADJ_FACTOR_DATASET, "adj_factor"),
        (STOCK_DAILY_BASIC_DATASET, "turnover_rate"),
        (STOCK_DAILY_BASIC_DATASET, "circ_mv"),
        (STOCK_LIMIT_DATASET, "up_limit"),
        (STOCK_LIMIT_DATASET, "down_limit"),
    ):
        frame = raw[dataset].rename(columns={"trade_date": "signal_date"})
        frame["signal_date"] = pd.to_datetime(frame["signal_date"]).dt.date
        values = status[["signal_date", "ts_code"]].merge(
            frame[["signal_date", "ts_code", field]],
            on=["signal_date", "ts_code"],
            how="left",
            validate="one_to_one",
        )[field]
        numeric = pd.to_numeric(values, errors="coerce")
        missing = ~np.isfinite(numeric)
        if field in ("adj_factor", "circ_mv", "up_limit", "down_limit"):
            missing |= numeric.le(0)
        affected = missing & status["input_status"].eq("valid")
        status.loc[affected, "input_status"] = "unknown"
        status.loc[affected & status["missing_reason"].eq(""), "missing_reason"] = (
            f"{dataset.rsplit('.', 1)[-1]}_{field}_unknown"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_path = output_dir / "input_status.csv"
    json_path = output_dir / "source_identity.json"
    status.loc[:, list(_STATUS_COLUMNS)].to_csv(csv_path, index=False, encoding="utf-8")
    result = {
        **source_identity,
        "source_hash": source_hash,
        "signal_bounds": [signal_start.isoformat(), signal_end.isoformat()],
        "status_rows": len(status),
        "status_path": csv_path.name,
    }
    json_path.write_text(
        json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return result
