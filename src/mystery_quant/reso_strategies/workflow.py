"""Read raw repository data and save independent reso strategy research results."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from mystery_quant.constants import STOCK_DAILY_DATASET, STOCK_ST_DATASET, STOCK_SUSPEND_DATASET
from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.price_structure import scan_price_structures


def run_price_structure_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Read repository partitions and write a dated, manual-review-only JSON snapshot.

    Args:
        repository: Read-only raw data boundary.
        as_of: Exact observed market session to scan.
        output_root: Directory under outputs for the derived snapshot.

    Returns:
        Path to the resulting JSON report, including zero-candidate reports.

    Raises:
        ValueError: The requested date is absent from the observed market calendar.
    """
    start = as_of - timedelta(days=400)
    sessions = repository.get_trading_dates(start, as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    daily = repository.get_raw(
        STOCK_DAILY_DATASET, sessions[-121] if len(sessions) >= 121 else start, as_of
    )
    st = repository.get_raw(STOCK_ST_DATASET, as_of, as_of)
    suspended = repository.get_raw(STOCK_SUSPEND_DATASET, as_of, as_of)
    excluded = set(
        pd.concat(
            [
                st.get("ts_code", pd.Series(dtype=str)),
                suspended.get("ts_code", pd.Series(dtype=str)),
            ]
        )
        .dropna()
        .astype(str)
    )
    signals = scan_price_structures(daily, sessions, as_of, excluded)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"price_structure_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "manual_review_only",
        "source": "repository.raw.stock_daily",
        "strategy_version": "candidate_price_structure_v1",
        "candidates": signals.assign(
            trade_date=lambda data: data["trade_date"].astype(str)
        ).to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination
