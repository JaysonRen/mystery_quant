"""Consolidate independent reso research candidates without duplicate positions."""

from __future__ import annotations

from datetime import date

import pandas as pd

PRIORITY = (
    "trend_breakout",
    "strong_pullback_recovery",
    "pre_breakout_accumulation",
    "S1_breakout_acceleration",
    "S2_strong_pullback",
    "S7_wash_single_needle_20",
    "S3_leader_second_wave",
    "B1_TREND_OVERSOLD",
    "B1_BOTTOM_REVERSAL",
    "S4_volatility_squeeze",
    "S5_panic_reversal",
)
PLAN_LIMIT = {"risk_on": 5, "neutral": 3, "risk_off": 1, "panic": 0, "unknown": 0}
RESULT_COLUMNS = (
    "trade_date",
    "ts_code",
    "strategy",
    "event",
    "score",
    "rule_group",
    "group_rank",
    "matched",
    "signal_close",
    "state",
)


def consolidate_candidates(
    frames: tuple[pd.DataFrame, ...],
    as_of: date,
    regime: str,
    rule_groups: pd.Series | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Select up to ten review rows and at most five distinct plan candidates.

    Args:
        frames: Independent strategy result frames from the same observed day.
        as_of: Exact signal-day close.
        regime: Unified market state reconstructed from raw data.
        rule_groups: Signal-day price-limit group indexed by symbol.

    Returns:
        Review candidates and the smaller research plan subset, both deduplicated.
    """
    populated = [frame for frame in frames if not frame.empty]
    if not populated:
        empty = pd.DataFrame(columns=RESULT_COLUMNS)
        return empty, empty.copy()
    combined = pd.concat(populated, ignore_index=True)
    combined["trade_date"] = pd.to_datetime(combined["trade_date"]).dt.date
    combined = combined.loc[combined["trade_date"].eq(as_of)].copy()
    if "event" not in combined:
        combined["event"] = "signal_day"
    else:
        combined["event"] = combined["event"].fillna("signal_day")
    if "state" not in combined:
        combined["state"] = "research_candidate"
    else:
        combined["state"] = combined["state"].fillna("research_candidate")
    combined.loc[
        combined["strategy"].isin(("pre_breakout_accumulation", "B1_BOTTOM_REVERSAL")),
        "state",
    ] = "watch"
    combined["score"] = pd.to_numeric(combined["score"], errors="coerce")
    combined = combined.loc[combined["score"].notna()].copy()
    if combined.empty:
        empty = pd.DataFrame(columns=RESULT_COLUMNS)
        return empty, empty.copy()
    combined["rule_group"] = (
        combined["ts_code"].map(rule_groups).fillna("unknown")
        if rule_groups is not None
        else "unknown"
    )
    group = combined.groupby(["strategy", "event", "rule_group"], sort=False)["score"]
    sizes = group.transform("count")
    combined["group_rank"] = (group.rank(method="average") - 1) / (sizes - 1).where(sizes.gt(1), 1)
    combined.loc[sizes.eq(1), "group_rank"] = 0.5
    combined["priority"] = (
        combined["strategy"]
        .map({name: index for index, name in enumerate(PRIORITY)})
        .fillna(len(PRIORITY))
    )
    combined["is_watch"] = (
        combined["state"].isin(("watch", "research_fallback"))
        | combined["event"].isin(("box_top_lurk", "squeeze_watch", "signal_day_repair"))
        | combined["strategy"].eq("S1_breakout_acceleration")
        | combined["strategy"].eq("S5_panic_reversal")
        | combined["strategy"].eq("pre_breakout_accumulation")
    )
    combined = combined.sort_values(
        ["is_watch", "group_rank", "priority", "ts_code"], ascending=[True, False, True, True]
    )
    labels = combined.groupby("ts_code", sort=False)["strategy"].agg(
        lambda names: list(dict.fromkeys(names))
    )
    labels = labels.map(
        lambda names: [
            *names,
            *(["S6_bottom_reversal"] if "B1_BOTTOM_REVERSAL" in names else []),
        ]
    )
    review = combined.drop_duplicates("ts_code").head(10).copy()
    review["matched"] = review["ts_code"].map(labels)
    review = review.loc[:, list(RESULT_COLUMNS)].reset_index(drop=True)
    allowed = PLAN_LIMIT.get(regime, 0)
    plan = review.loc[~review["state"].isin(("watch", "research_fallback"))].copy()
    plan = (
        plan.loc[
            ~plan["event"].isin(("box_top_lurk", "squeeze_watch", "signal_day_repair"))
            & ~plan["strategy"].isin(
                ("S1_breakout_acceleration", "S5_panic_reversal", "pre_breakout_accumulation")
            )
        ]
        .head(min(5, allowed))
        .reset_index(drop=True)
    )
    return review, plan
