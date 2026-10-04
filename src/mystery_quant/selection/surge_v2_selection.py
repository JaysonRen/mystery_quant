"""Frozen study qualification, model queues and deterministic candidate comparison."""

from __future__ import annotations

from datetime import date
from typing import Any

import numpy as np
import pandas as pd

YEARS = tuple(map(str, range(2018, 2026)))
SEGMENTS = (*YEARS, "supplement")


def build_surge_v2_model_candidates(
    candidates: pd.DataFrame,
    predictions: pd.DataFrame,
    dates: tuple[date, ...],
    model_id: str,
) -> pd.DataFrame:
    """Freeze positive-score Top5 in probability/score/code order, retaining empty days."""
    base = candidates.loc[candidates.queue_status.eq("candidate")].copy()
    base["signal_date"] = pd.to_datetime(base.signal_date).dt.date
    predictions = predictions.copy()
    if not predictions.empty:
        predictions["signal_date"] = pd.to_datetime(predictions.signal_date).dt.date
        if predictions.duplicated(["signal_date", "ts_code"]).any():
            raise ValueError("duplicate prediction key")
        fields = ["score", "calibrated_probability"]
        predictions[fields] = predictions[fields].apply(pd.to_numeric, errors="raise")
        if not np.isfinite(predictions[fields].to_numpy(dtype=float)).all():
            raise ValueError("nonfinite model queue predictions")
        base = base.drop(columns=[name for name in ("score", "rank", "is_top5") if name in base])
        selected = base.merge(predictions, on=["signal_date", "ts_code"], validate="one_to_one")
        selected = selected.loc[selected.score.gt(0)].sort_values(
            ["signal_date", "calibrated_probability", "score", "ts_code"],
            ascending=[True, False, False, True],
        )
        selected["rank"] = selected.groupby("signal_date").cumcount() + 1
        selected["is_top5"] = selected["rank"].le(5)
    else:
        selected = base.iloc[:0].copy()
    empty = pd.DataFrame(
        {"signal_date": [day for day in dates if day not in set(selected.signal_date)]}
    )
    empty["queue_status"], empty["is_top5"] = "queue_empty", False
    empty["reason"] = "no_positive_model_score"
    result = pd.concat([selected, empty], ignore_index=True)
    result["recipe_id"] = model_id
    return result.sort_values(["signal_date", "rank"])


def assess_surge_v2_strategy(
    summary: pd.DataFrame, recipe_id: str, mechanism: str
) -> dict[str, Any]:
    """Assess the eight-year absolute gates and retain uncertain ranking evidence."""
    main = summary.loc[summary.recipe_id.eq(recipe_id) & summary.intraday_order.eq("stop_first")]
    annual = main.loc[main.segment_id.isin(YEARS)]
    keys = {
        (str(row["segment_id"]), int(row["cost_scenario"])) for row in annual.to_dict("records")
    }
    expected = {(year, cost) for year in YEARS for cost in (10, 25)}
    result: dict[str, Any] = {
        "recipe_id": recipe_id,
        "mechanism": mechanism,
        "status": "insufficient_evidence",
        "reason": "annual_evidence_missing",
        "median_25bp": None,
        "median_10bp": None,
        "positive_years_25bp": None,
        "supplement_25bp": None,
        "touch_rate_25bp": None,
        "max_drawdown": None,
        "ranking_status": "unknown",
    }
    if keys != expected or len(annual) != 16:
        return result
    if (
        annual[["total_return", "max_drawdown"]].isna().any().any()
        or not annual.nav_known.eq(True).all()
    ):
        result["reason"] = "annual_nav_unknown"
        return result
    r25 = annual.loc[annual.cost_scenario.eq(25), "total_return"]
    r10 = annual.loc[annual.cost_scenario.eq(10), "total_return"]
    result.update(
        median_25bp=float(r25.median()),
        median_10bp=float(r10.median()),
        positive_years_25bp=int(r25.gt(0).sum()),
        max_drawdown=float(annual.max_drawdown.max()),
    )
    supplement = main.loc[main.segment_id.eq("supplement") & main.cost_scenario.eq(25)]
    if len(supplement) == 1 and bool(supplement.iloc[0].nav_known):
        value = supplement.iloc[0].total_return
        result["supplement_25bp"] = None if pd.isna(value) else float(value)
    touches = annual.loc[annual.cost_scenario.eq(25)]
    known = int(touches.touch_known.sum())
    unknown = int(touches.touch_unknown.sum())
    if known > 0 and unknown == 0:
        result["touch_rate_25bp"] = float(touches.touch_hits.sum()) / known
    if result["supplement_25bp"] is not None and result["touch_rate_25bp"] is not None:
        result["ranking_status"] = "known"
    eligible = (
        result["positive_years_25bp"] >= 5
        and result["median_25bp"] > 0
        and result["median_10bp"] > 0
        and result["max_drawdown"] <= 0.10
    )
    result.update(
        status="qualified" if eligible else "research_rejected",
        reason="" if eligible else "annual_gate_failed",
    )
    return result


def select_surge_v2_candidate(assessments: list[dict[str, Any]]) -> dict[str, Any]:
    """Select deterministically when every possible winner has known sorting metrics."""
    eligible = [row for row in assessments if row["status"] == "qualified"]
    if not eligible:
        return {"status": "no_candidate", "recipe_id": None, "reason": "no_qualified_rule"}

    def outranks(left: dict[str, Any], right: dict[str, Any]) -> bool:
        for field, direction in (
            ("median_25bp", -1),
            ("supplement_25bp", -1),
            ("touch_rate_25bp", -1),
            ("max_drawdown", 1),
        ):
            a, b = left[field], right[field]
            if a is None or b is None:
                return False
            if a != b:
                return bool(direction * a < direction * b)
        return bool(left["recipe_id"] < right["recipe_id"])

    winners = [
        row for row in eligible if all(other is row or outranks(row, other) for other in eligible)
    ]
    if len(winners) != 1:
        return {"status": "insufficient_evidence", "recipe_id": None, "reason": "ranking_unknown"}
    winner = winners[0]
    return {"status": "selected", "recipe_id": winner["recipe_id"], "reason": ""}


def can_replace_surge_v2_rule(rule: dict[str, Any], model: dict[str, Any]) -> tuple[bool, str]:
    """Require qualified model and strict return improvement without a lower known hit rate."""
    if model["status"] != "qualified":
        return False, model["reason"]
    if any(row["touch_rate_25bp"] is None for row in (rule, model)):
        return False, "touch_comparison_unknown"
    if model["median_25bp"] <= rule["median_25bp"]:
        return False, "return_not_strictly_improved"
    if model["touch_rate_25bp"] < rule["touch_rate_25bp"]:
        return False, "touch_rate_declined"
    return True, ""
