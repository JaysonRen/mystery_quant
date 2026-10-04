"""Fixed final acceptance gates with explicit denominators and conservative unknowns."""

from __future__ import annotations

import math
from typing import Any, TypeGuard

import numpy as np
import pandas as pd


def _finite(value: Any) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and math.isfinite(value)


def assess_surge_v2_final_scenario(
    summary: dict[str, Any],
    labels: pd.DataFrame,
    statistics: dict[str, Any],
    *,
    evidence_complete: bool = True,
) -> dict[str, Any]:
    """Evaluate one cost/order scenario without substituting unknown values with zero.

    Args:
        summary: Complete account summary for one cost and intraday order.
        labels: Actual account labels, retaining unknown returns and maturity dates.
        statistics: Frozen date-paired known and adverse-bound statistics.
        evidence_complete: Whether required input and calendar gaps have been resolved.

    Returns:
        Fixed gates, explicit denominators and a historical research verdict.
    """
    resolved = labels.iloc[:0]
    if not labels.empty:
        resolved = labels.loc[
            labels.status.eq("resolved_proxy")
            & np.isfinite(pd.to_numeric(labels.net_return, errors="coerce"))
            & pd.to_numeric(labels.buy_cash_cents, errors="coerce").gt(0)
            & pd.to_numeric(labels.exit_cash_cents, errors="coerce").gt(0)
            & pd.to_datetime(labels.net_return_known_date, errors="coerce").le("2026-09-10")
        ]
    dates = int(resolved.entry_date.nunique()) if not resolved.empty else 0
    hits = int(resolved.sellable_window_target_touch.eq(True).sum()) if not resolved.empty else 0
    interval = statistics.get("adverse_interval")
    delta = statistics.get("paired_known_difference")
    lower = interval[0] if isinstance(interval, list) and len(interval) == 2 else None
    gates: dict[str, bool | None] = {
        "positive_return": summary["total_return"] > 0
        if _finite(summary.get("total_return"))
        else None,
        "drawdown_limit": summary["max_drawdown"] <= 0.10
        if _finite(summary.get("max_drawdown"))
        else None,
        "resolved_trades": len(resolved) >= 50,
        "entry_dates": dates >= 40,
        "target_hits": hits >= 10,
        "matched_advantage": float(delta) > 0 if _finite(delta) else None,
        "adverse_interval": float(lower) > 0 if _finite(lower) else None,
        "nav_known": bool(summary.get("nav_known")),
        "input_evidence": evidence_complete,
    }
    sample_ready = gates["resolved_trades"] and gates["entry_dates"] and gates["target_hits"]
    if not evidence_complete or not gates["nav_known"]:
        verdict, reason = "insufficient_evidence", "input_or_nav_unknown"
    elif not sample_ready:
        verdict, reason = "insufficient_evidence", "final_sample_shortfall"
    elif gates["positive_return"] is False or gates["drawdown_limit"] is False:
        verdict, reason = "research_rejected", "account_gate_failed"
    elif gates["matched_advantage"] is False:
        paired = statistics.get("paired_dates", [])
        complete_pairs = len(paired) == len(labels) and all(
            not row["matching_incomplete"]
            and row["known_difference"] is not None
            and row["known_controls"] == row["possible_controls"]
            for row in paired
        )
        verdict, reason = (
            ("research_rejected", "matched_advantage_not_positive")
            if complete_pairs
            else ("insufficient_evidence", "matched_advantage_has_unknowns")
        )
    elif any(value is None for value in gates.values()) or gates["adverse_interval"] is False:
        verdict, reason = "insufficient_evidence", "matched_interval_or_evidence_insufficient"
    else:
        verdict, reason = "historical_proxy_passed", ""
    return {
        "cost_scenario": summary["cost_scenario"],
        "intraday_order": summary["intraday_order"],
        "research_verdict": verdict,
        "reason": reason,
        "gates": gates,
        "denominators": {
            "actual_bought": len(labels),
            "resolved_jointly_known": len(resolved),
            "resolved_entry_dates": dates,
            "resolved_target_hits": hits,
            "target_unknown": int(labels.sellable_window_target_touch.isna().sum()),
            "terminal_positions": summary["terminal_positions"],
            "strategy_known": statistics.get("strategy_known_denominator", 0),
            "control_known": statistics.get("control_known_denominator", 0),
            "paired_dates": statistics.get("entry_dates", 0),
        },
        "account": summary,
        "matched": statistics,
        "recommendation_ready": False,
    }


def summarize_surge_v2_final(scenarios: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine the fixed four scenarios; sensitivity never selects another policy.

    Args:
        scenarios: Exactly one result per frozen cost and intraday order combination.

    Returns:
        Joint main/sensitivity verdict and all independent scenario evidence.
    """
    expected = {(cost, order) for cost in (10, 25) for order in ("stop_first", "target_first")}
    keys = [(row["cost_scenario"], row["intraday_order"]) for row in scenarios]
    if len(keys) != 4 or set(keys) != expected:
        raise ValueError("final acceptance requires exactly four independent scenarios")
    if any(
        row["research_verdict"]
        not in ("historical_proxy_passed", "research_rejected", "insufficient_evidence")
        for row in scenarios
    ):
        raise ValueError("final scenario verdict is outside the frozen result domain")
    by_key = dict(zip(keys, scenarios, strict=True))
    orders = {}
    for order in ("stop_first", "target_first"):
        verdicts = [by_key[(cost, order)]["research_verdict"] for cost in (10, 25)]
        orders[order] = (
            "research_rejected"
            if "research_rejected" in verdicts
            else "insufficient_evidence"
            if "insufficient_evidence" in verdicts
            else "historical_proxy_passed"
        )
    stable = orders["stop_first"] == orders["target_first"]
    return {
        "research_verdict": orders["stop_first"] if stable else "insufficient_evidence",
        "reason": "" if stable else "intraday_sensitivity_reverses_verdict",
        "sensitivity_stable": stable,
        "order_verdicts": orders,
        "scenarios": scenarios,
        "recommendation_ready": False,
        "is_independent_out_of_sample": False,
        "evidence_basis": "frozen_historical_daily_proxy",
    }
