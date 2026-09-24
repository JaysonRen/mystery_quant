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
from mystery_quant.reso_strategies.b1_legacy import scan_b1_legacy
from mystery_quant.reso_strategies.leader_wave import scan_leader_wave
from mystery_quant.reso_strategies.price_structure import scan_price_structures
from mystery_quant.reso_strategies.regime import classify_market
from mystery_quant.reso_strategies.signal_day import scan_signal_day
from mystery_quant.reso_strategies.v2_legacy import scan_v2_legacy
from mystery_quant.reso_strategies.v3_compatibility import map_v3_compatibility
from mystery_quant.reso_strategies.watch_patterns import scan_watch_patterns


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


def run_box_and_watch_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Save point-in-time S3 box events and S4/S5 watch-only patterns.

    Args:
        repository: Read-only repository boundary.
        as_of: Observed signal-day close.
        output_root: Directory for dated research snapshots.

    Returns:
        Dated JSON report with distinct strategy and event identities.

    Raises:
        ValueError: The requested date is not an observed trading session.
    """
    sessions = repository.get_trading_dates(as_of - timedelta(days=260), as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start = sessions[-121] if len(sessions) >= 121 else sessions[0]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, as_of)
    limits = repository.get_raw(STOCK_LIMIT_DATASET, start, as_of)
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
    box = scan_leader_wave(daily, limits, sessions, as_of, excluded)
    watch = scan_watch_patterns(daily, limits, sessions, as_of, excluded)
    signals = pd.concat([box, watch], ignore_index=True)
    records = signals.astype(object).where(pd.notna(signals), None)
    for column in ("trade_date", "box_start", "box_end"):
        if column in records:
            records[column] = records[column].map(
                lambda value: value.isoformat() if isinstance(value, date) else value
            )
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"box_and_watch_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "manual_review_only",
        "strategy_version": "s3_s4_s5_p1",
        "source": "repository.raw.stock_daily+stock_limit",
        "candidates": records.to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination


def run_b1_legacy_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Save the B1 direct-scanner baseline separately from the active P1 candidate.

    Args:
        repository: Registered read-only raw data access.
        as_of: Exact observed signal date.
        output_root: Derived research output directory.

    Returns:
        Dated historical-baseline report path.

    Raises:
        ValueError: The requested date is not an observed trading session.
    """
    sessions = repository.get_trading_dates(as_of - timedelta(days=550), as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start = sessions[-260] if len(sessions) >= 260 else sessions[0]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, as_of)
    limits = repository.get_raw(STOCK_LIMIT_DATASET, sessions[-1], as_of)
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
    current = daily.loc[pd.to_datetime(daily["trade_date"]).dt.date.eq(as_of)]
    returns = pd.to_numeric(current["pct_chg"], errors="coerce")
    volume = pd.to_numeric(current["vol"], errors="coerce")
    observed = returns.loc[volume.gt(0) & returns.notna()]
    breadth = float(observed.gt(0).mean()) if not observed.empty else 0.0
    regime = (
        classify_market(daily, repository.get_raw(STOCK_LIMIT_DATASET, sessions[-65], as_of))
        if len(sessions) >= 65
        else "unknown"
    )
    signals = scan_b1_legacy(daily, sessions, as_of, regime, breadth, excluded, basic, limits)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"b1_legacy_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "historical_baseline_only",
        "strategy_version": "b1_direct_legacy_baseline",
        "source": "repository.raw.stock_daily+stock_limit",
        "market_regime": regime,
        "breadth": breadth,
        "candidates": signals.assign(
            trade_date=lambda data: data["trade_date"].astype(str)
        ).to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination


def run_v2_legacy_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Save the frozen V2 legacy scorer as an independent research baseline.

    Args:
        repository: Registered read-only raw data access.
        as_of: Observed close date.
        output_root: Derived report directory.

    Returns:
        Path to a dated V2 historical report.

    Raises:
        ValueError: The requested date is not an observed market session.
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
    today_limits = limits.loc[pd.to_datetime(limits["trade_date"]).dt.date.eq(as_of)]
    signals = scan_v2_legacy(daily, sessions, as_of, regime, excluded, basic, today_limits)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"v2_legacy_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "historical_baseline_only",
        "strategy_version": "v2_shadow_001",
        "source": "repository.raw.stock_daily+stock_limit",
        "market_regime": regime,
        "candidates": signals.assign(
            trade_date=lambda data: data["trade_date"].astype(str)
        ).to_dict(orient="records"),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination


def run_v3_compatibility_scan(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Save historical V3 codes mapped to independently observed strategy events.

    Args:
        repository: Point-in-time raw data boundary.
        as_of: Exact observed trading session.
        output_root: Derived compatibility-report directory.

    Returns:
        Path to a dated historical-compatibility JSON report.

    Raises:
        ValueError: The requested date is not an observed market session.
    """
    sessions = repository.get_trading_dates(as_of - timedelta(days=550), as_of)
    if not sessions or sessions[-1] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start = sessions[-260] if len(sessions) >= 260 else sessions[0]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, as_of)
    limits = repository.get_raw(
        STOCK_LIMIT_DATASET, sessions[-121] if len(sessions) >= 121 else start, as_of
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
    price = scan_price_structures(daily, sessions, as_of, excluded)
    today_limits = limits.loc[pd.to_datetime(limits["trade_date"]).dt.date.eq(as_of)]
    b1 = scan_b1_candidate(daily, sessions, as_of, regime, excluded, today_limits)
    signal_day = scan_signal_day(daily, sessions, as_of, excluded)
    leader = scan_leader_wave(daily, limits, sessions, as_of, excluded)
    mapped = map_v3_compatibility(price, b1, signal_day, leader, daily, basic, as_of)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"v3_compatibility_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    report = {
        "as_of": as_of.isoformat(),
        "mode": "historical_compatibility_only",
        "source": "repository.raw.stock_daily+stock_limit+stock_basic",
        "legacy_codes": [
            "leader_second_wave",
            "strong_divergence_reflow",
            "sector_resonance_breakout",
            "oversold_repair",
        ],
        "candidates": mapped.assign(trade_date=lambda data: data["trade_date"].astype(str)).to_dict(
            orient="records"
        ),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination
