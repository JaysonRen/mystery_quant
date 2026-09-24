"""Coordinate one read-only reso candidate-pool research snapshot."""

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
from mystery_quant.reso_strategies.candidate_pool import consolidate_candidates
from mystery_quant.reso_strategies.leader_wave import scan_leader_wave
from mystery_quant.reso_strategies.price_structure import scan_price_structures
from mystery_quant.reso_strategies.regime import classify_market
from mystery_quant.reso_strategies.research_plan import build_research_plan
from mystery_quant.reso_strategies.signal_day import scan_signal_day
from mystery_quant.reso_strategies.watch_patterns import confirm_squeeze, scan_watch_patterns


def _limit_rule_groups(today_limits: pd.DataFrame, daily: pd.DataFrame, as_of: date) -> pd.Series:
    """Identify price-limit groups only when today's registered prices match a rule."""
    today = daily.loc[pd.to_datetime(daily["trade_date"]).dt.date.eq(as_of)]
    merged = today[["ts_code", "pre_close"]].merge(
        today_limits[["ts_code", "up_limit"]], on="ts_code", how="left"
    )
    previous = pd.to_numeric(merged["pre_close"], errors="coerce")
    upper = pd.to_numeric(merged["up_limit"], errors="coerce")
    groups = pd.Series("unknown", index=merged.index)
    for rate, name in ((0.05, "5pct"), (0.10, "10pct"), (0.20, "20pct"), (0.30, "30pct")):
        matches = previous.gt(0) & (upper - previous * (1 + rate)).abs().le(0.011)
        groups.loc[matches] = name
    return pd.Series(groups.to_numpy(), index=merged["ts_code"])


def run_candidate_pool(repository: DataRepository, as_of: date, output_root: Path) -> Path:
    """Save the source strategy families in a deduplicated research plan.

    Args:
        repository: Sole read-only raw database boundary.
        as_of: Exact observed market session.
        output_root: Directory for local derived research snapshots.

    Returns:
        Dated JSON artifact with review candidates and bounded open plans.

    Raises:
        ValueError: The requested day has no observed market session.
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
    regime = classify_market(daily, limits) if not basic.empty else "unknown"
    today_limits = limits.loc[pd.to_datetime(limits["trade_date"]).dt.date.eq(as_of)]
    rule_groups = _limit_rule_groups(today_limits, daily, as_of) if not daily.empty else None
    today = daily.loc[pd.to_datetime(daily["trade_date"]).dt.date.eq(as_of)].copy()
    today["amount"] = pd.to_numeric(today["amount"], errors="coerce")
    universe = set(
        today.loc[today["amount"].gt(0)]
        .sort_values(["amount", "ts_code"], ascending=[False, True])
        .drop_duplicates("ts_code")
        .head(1500)["ts_code"]
    )
    eligible = daily.loc[daily["ts_code"].isin(universe)]
    price = scan_price_structures(eligible, sessions, as_of, excluded, keep_overlaps=True)
    b1 = scan_b1_candidate(eligible, sessions, as_of, regime, excluded, today_limits)
    signal_day = scan_signal_day(eligible, sessions, as_of, excluded)
    leader = scan_leader_wave(eligible, limits, sessions, as_of, excluded)
    watch = scan_watch_patterns(eligible, limits, sessions, as_of, excluded)
    previous_watch = (
        scan_watch_patterns(eligible, limits, sessions[:-1], sessions[-2], excluded)
        if len(sessions) >= 122
        else pd.DataFrame()
    )
    squeeze_confirmed = confirm_squeeze(previous_watch, eligible, sessions, as_of, excluded)
    review, selected = consolidate_candidates(
        (price, b1, signal_day, leader, watch, squeeze_confirmed), as_of, regime, rule_groups
    )
    plan = build_research_plan(selected)
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / f"candidate_pool_{as_of.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    status = (
        "blocked_data"
        if daily.empty or len(sessions) < 121 or regime == "unknown"
        else "completed_no_signal"
        if review.empty
        else "watch_only"
        if plan.empty
        else "research_plan_ready"
    )
    report = {
        "as_of": as_of.isoformat(),
        "mode": "manual_review_only",
        "strategy_version": "reso_candidate_pool_p1",
        "source": "repository.raw.stock_daily+stock_limit+stock_basic",
        "market_regime": regime,
        "universe": "signal_day_amount_top_1500",
        "universe_size": len(universe),
        "status": status,
        "candidates": review.assign(trade_date=lambda data: data["trade_date"].astype(str)).to_dict(
            orient="records"
        ),
        "plan": plan.assign(trade_date=lambda data: data["trade_date"].astype(str)).to_dict(
            orient="records"
        ),
    }
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(destination)
    return destination
