"""Deterministic ranking metrics for the fixed validation contract."""

from __future__ import annotations

from collections.abc import Iterable

import numpy as np
import pandas as pd

from mystery_quant.model.contract import RANDOM_BASELINE_SEED
from mystery_quant.selection.dataset_contract import LABEL_GAIN


def evaluate_rankings(frame: pd.DataFrame, scores: Iterable[float]) -> dict[str, object]:
    """Evaluate model scores and the fixed equal-size random baseline by signal date."""
    evaluated = frame.copy()
    score_values = np.asarray(tuple(scores), dtype="float64")
    if len(evaluated.index) != len(score_values):
        raise ValueError("score count must match validation rows")
    if not np.isfinite(score_values).all():
        raise ValueError("scores must be finite")
    evaluated["score"] = score_values
    evaluated["signal_date"] = pd.to_datetime(evaluated["signal_date"], errors="raise").dt.date
    ranked = evaluated.sort_values(
        ["signal_date", "score", "ts_code"],
        ascending=[True, False, True],
        kind="mergesort",
    )
    model = _ranking_summary(ranked)
    random = _random_summary(evaluated)
    return {"model": model, "random_baseline": random, "random_seed": RANDOM_BASELINE_SEED}


def stable_top(frame: pd.DataFrame, limit: int) -> pd.DataFrame:
    """Return a stable score-descending, code-ascending candidate list."""
    if limit <= 0:
        raise ValueError("candidate limit must be positive")
    return (
        frame.sort_values(["score", "ts_code"], ascending=[False, True], kind="mergesort")
        .head(limit)
        .reset_index(drop=True)
    )


def _ranking_summary(ranked: pd.DataFrame) -> dict[str, object]:
    day_count = ranked["signal_date"].nunique()
    summary: dict[str, object] = {"trading_days": int(day_count)}
    for limit in (1, 3, 10):
        selected = ranked.groupby("signal_date", sort=False).head(limit)
        hits = int(_as_boolean(selected["target_effective_limit_up"]).sum())
        candidates = len(selected.index)
        summary[f"precision_at_{limit}"] = _ratio(hits, candidates)
        summary[f"precision_at_{limit}_hits"] = hits
        summary[f"precision_at_{limit}_candidates"] = candidates

    top50 = ranked.groupby("signal_date", sort=False).head(50)
    top50_hits = int(_as_boolean(top50["target_effective_limit_up"]).sum())
    positives = int(_as_boolean(ranked["target_effective_limit_up"]).sum())
    summary["top50_recall"] = _ratio(top50_hits, positives)
    summary["top50_hits"] = top50_hits
    summary["positive_candidates"] = positives
    summary["ndcg"] = _mean_ndcg(ranked)

    top10 = ranked.groupby("signal_date", sort=False).head(10)
    hit_rows = top10.assign(_hit=_as_boolean(top10["target_effective_limit_up"]))
    hit_days = int(hit_rows.groupby("signal_date", sort=False)["_hit"].any().sum())
    summary["top10_hit_day_ratio"] = _ratio(hit_days, day_count)
    summary["top10_hit_days"] = hit_days
    summary.update(_opening_gate_summary(top50, day_count))
    return summary


def _random_summary(frame: pd.DataFrame) -> dict[str, object]:
    generator = np.random.default_rng(RANDOM_BASELINE_SEED)
    sampled: list[pd.DataFrame] = []
    for _, group in frame.groupby("signal_date", sort=True):
        values = group.copy()
        values["score"] = generator.random(len(values.index))
        sampled.append(values)
    if not sampled:
        return _ranking_summary(frame.assign(score=pd.Series(dtype="float64")))
    ranked = pd.concat(sampled, ignore_index=True).sort_values(
        ["signal_date", "score", "ts_code"],
        ascending=[True, False, True],
        kind="mergesort",
    )
    return _ranking_summary(ranked)


def _mean_ndcg(frame: pd.DataFrame) -> float:
    values = [_ndcg(group) for _, group in frame.groupby("signal_date", sort=False)]
    return float(np.mean(values)) if values else 0.0


def _ndcg(group: pd.DataFrame) -> float:
    relevance = pd.to_numeric(group["target_relevance"], errors="raise").astype(int)
    gains = np.asarray([LABEL_GAIN[value] for value in relevance], dtype="float64")
    discounts = 1.0 / np.log2(np.arange(len(gains), dtype="float64") + 2.0)
    actual = float(np.sum(gains * discounts))
    ideal = float(np.sum(np.sort(gains)[::-1] * discounts))
    return actual / ideal if ideal > 0 else 0.0


def _opening_gate_summary(top50: pd.DataFrame, day_count: int) -> dict[str, object]:
    daily_precision: list[float] = []
    candidates = 0
    hits = 0
    zero_selection_days = 0
    for _, group in top50.groupby("signal_date", sort=False):
        eligible = group.loc[_as_boolean(group["target_open_eligible"])].head(10)
        daily_candidates = len(eligible.index)
        daily_hits = int(_as_boolean(eligible["target_close_sealed"]).sum())
        candidates += daily_candidates
        hits += daily_hits
        daily_precision.append(_ratio(daily_hits, daily_candidates))
        zero_selection_days += int(daily_candidates == 0)
    return {
        "opening_gate_precision_at_10": (
            float(np.mean(daily_precision)) if daily_precision else 0.0
        ),
        "opening_gate_hits": hits,
        "opening_gate_candidates": candidates,
        "opening_gate_zero_selection_days": zero_selection_days,
        "opening_gate_zero_selection_day_ratio": _ratio(zero_selection_days, day_count),
    }


def _ratio(numerator: int, denominator: int) -> float:
    return float(numerator / denominator) if denominator else 0.0


def _as_boolean(values: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(values.dtype):
        return values.fillna(False).astype(bool)
    normalized = values.astype("string").str.strip().str.lower()
    invalid = normalized.notna() & ~normalized.isin(("true", "false", "1", "0"))
    if invalid.any():
        raise ValueError("boolean label contains invalid values")
    return normalized.isin(("true", "1"))
