"""Read raw repository data and save independent reso strategy research results."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from mystery_quant.constants import (
    STOCK_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.b1_candidate import scan_b1_candidate
from mystery_quant.reso_strategies.price_structure import scan_price_structures
from mystery_quant.reso_strategies.regime import classify_market
from mystery_quant.reso_strategies.signal_day import scan_signal_day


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


def run_b1_candidate_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Read raw history and save B1 price-structure candidates for manual review.

    Args:
        repository: Read-only raw data boundary.
        as_of: Exact observed market session to scan.
        output_root: Directory under outputs for derived reports.

    Returns:
        Path to a dated JSON report including unknown-state or zero-candidate runs.

    Raises:
        ValueError: The requested date is not an observed trading session.
    """
    sessions = repository.get_trading_dates(as_of - timedelta(days=550), as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start = sessions[-260] if len(sessions) >= 260 else sessions[0]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, as_of)
    limits = repository.get_raw(
        STOCK_LIMIT_DATASET, sessions[-65] if len(sessions) >= 65 else start, as_of
    )
    st = repository.get_raw(STOCK_ST_DATASET, as_of, as_of)
    suspended = repository.get_raw(STOCK_SUSPEND_DATASET, as_of, as_of)
    basic = repository.get_raw_tail(STOCK_BASIC_DATASET, as_of, 1)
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
    if not basic.empty:
        excluded.update(
            basic.loc[basic["name"].fillna("").str.contains("ST|退", case=False), "ts_code"].astype(
                str
            )
        )
    regime = classify_market(daily, limits)
    if basic.empty:
        regime = "unknown"
    today_limit = limits.loc[pd.to_datetime(limits["trade_date"]).dt.date.eq(as_of)]
    signals = scan_b1_candidate(daily, sessions, as_of, regime, excluded, today_limit)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"b1_candidate_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "manual_review_only",
        "strategy_version": "b1_candidate_p1",
        "source": "repository.raw.stock_daily",
        "market_regime": regime,
        "candidates": signals.assign(
            trade_date=lambda data: data["trade_date"].astype(str)
        ).to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination


def run_signal_day_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Read registered raw history and save distinct S1/S2/S7 research signals.

    Args:
        repository: Read-only raw data boundary.
        as_of: Observed signal date.
        output_root: Directory for dated derived reports.

    Returns:
        Path to a dated JSON snapshot, including empty result sets.

    Raises:
        ValueError: The requested date is not an observed market session.
    """
    sessions = repository.get_trading_dates(as_of - timedelta(days=260), as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start = sessions[-121] if len(sessions) >= 121 else sessions[0]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, as_of)
    st = repository.get_raw(STOCK_ST_DATASET, as_of, as_of)
    suspended = repository.get_raw(STOCK_SUSPEND_DATASET, as_of, as_of)
    basic = repository.get_raw_tail(STOCK_BASIC_DATASET, as_of, 1)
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
    if not basic.empty:
        excluded.update(
            basic.loc[basic["name"].fillna("").str.contains("ST|退", case=False), "ts_code"].astype(
                str
            )
        )
    signals = scan_signal_day(daily, sessions, as_of, excluded)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"signal_day_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "manual_review_only",
        "strategy_version": "s1_s2_s7_p1",
        "source": "repository.raw.stock_daily",
        "candidates": signals.assign(
            trade_date=lambda data: data["trade_date"].astype(str)
        ).to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination
