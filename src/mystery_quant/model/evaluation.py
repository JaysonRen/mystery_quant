"""Deterministic ranking metrics for the fixed validation contract."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

import numpy as np
import pandas as pd

from mystery_quant.model.contract import (
    BOOTSTRAP_SAMPLES,
    BOOTSTRAP_SEED,
    RANDOM_BASELINE_SEED,
)
from mystery_quant.selection.dataset_contract import LABEL_GAIN


def evaluate_saved_rankings(frame: pd.DataFrame, rank_column: str) -> dict[str, object]:
    """Evaluate frozen ranks without replacing selected rows with later-labelled rows.

    Args:
        frame: Captured universe joined to nullable next-session labels.
        rank_column: Unique, positive capture-time rank within each signal date.

    Returns:
        Metrics over known labels, or a reason when a selected label is unknown.
        Missing labels outside Top50 reduce the documented recall denominator only.

    """
    ranks = pd.to_numeric(frame[rank_column], errors="raise")
    if (
        ranks.isna().any()
        or not np.isfinite(ranks).all()
        or ranks.le(0).any()
        or ranks.ne(np.floor(ranks)).any()
        or frame.duplicated(["signal_date", rank_column]).any()
    ):
        raise ValueError("saved ranks must be unique positive integers per date")
    ordered = frame.assign(**{rank_column: ranks}).sort_values(
        ["signal_date", rank_column],
        kind="mergesort",
    )
    required = [
        "target_relevance",
        "target_effective_limit_up",
        "target_open_eligible",
        "target_close_sealed",
        "target_one_price_limit_up",
    ]
    selected = ordered.groupby("signal_date", sort=False).head(50)
    if selected.loc[:, required].isna().any().any():
        return {"status": "labels_pending", "reason": "selected_top50_labels_unknown"}
    known = ordered.dropna(subset=required)
    if known.empty:
        return {"status": "labels_pending", "reason": "no_known_labels"}
    # 前五十标签完整，因此移除后排未知标签不会改变任何选中名额
    report = evaluate_rankings(known, -pd.to_numeric(known[rank_column]), include_diagnostics=False)
    report.update(
        {
            "status": "evaluated",
            "captured_candidates": len(frame.index),
            "known_label_candidates": len(known.index),
            "label_coverage": len(known.index) / len(frame.index),
            "recall_scope": "complete_universe"
            if len(known) == len(frame)
            else "known_labels_only",
            "ndcg_scope": "complete_universe" if len(known) == len(frame) else "known_labels_only",
        }
    )
    return report


def paired_moving_block_lower_bound(
    values: Iterable[float],
    *,
    block_days: int = 5,
    quantile: float = 0.10,
) -> float | None:
    """Return a non-circular moving-block mean bound, or None for short samples."""
    samples = np.asarray(tuple(values), dtype="float64")
    if block_days <= 0 or not 0.0 < quantile < 1.0 or not np.isfinite(samples).all():
        raise ValueError("invalid moving-block bootstrap inputs")
    if samples.size < block_days:
        return None
    generator = np.random.default_rng(BOOTSTRAP_SEED)
    blocks = (len(samples) + block_days - 1) // block_days
    starts = generator.integers(
        0,
        len(samples) - block_days + 1,
        size=(BOOTSTRAP_SAMPLES, blocks),
    )
    indices = (starts[:, :, None] + np.arange(block_days)).reshape(BOOTSTRAP_SAMPLES, -1)
    means = samples[indices[:, : len(samples)]].mean(axis=1)
    return float(np.quantile(means, quantile))


_NDCG_LIMITS: Final[tuple[int, ...]] = (1, 3, 10, 50)


def evaluate_rankings(
    frame: pd.DataFrame,
    scores: Iterable[float],
    *,
    include_diagnostics: bool = True,
) -> dict[str, object]:
    """Evaluate scores, optionally adding final-report diagnostics."""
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
    daily = _daily_summaries(ranked)
    report: dict[str, object] = {
        "model": model,
        "daily": daily,
    }
    if include_diagnostics:
        report.update(
            {
                "random_baseline": _random_summary(evaluated),
                "exact_random_baseline": _exact_random_summary(ranked),
                "confidence_intervals": _confidence_intervals(daily),
                "random_seed": RANDOM_BASELINE_SEED,
                "bootstrap_seed": BOOTSTRAP_SEED,
                "bootstrap_samples": BOOTSTRAP_SAMPLES,
            }
        )
    return report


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
    summary["ndcg_days"] = int(day_count)
    summary["ndcg_candidates"] = len(ranked.index)
    summary["ndcg_relevant_candidates"] = int(
        pd.to_numeric(ranked["target_relevance"], errors="raise").gt(0).sum()
    )
    for limit in _NDCG_LIMITS:
        summary[f"ndcg_at_{limit}"] = _mean_ndcg(ranked, limit)

    top10 = ranked.groupby("signal_date", sort=False).head(10)
    top10_relevance = pd.to_numeric(top10["target_relevance"], errors="raise").astype(int)
    top10_counts = top10_relevance.value_counts().reindex(range(len(LABEL_GAIN)), fill_value=0)
    summary["top10_label_distribution"] = {
        str(label): int(count) for label, count in top10_counts.items()
    }
    hit_rows = top10.assign(_hit=_as_boolean(top10["target_effective_limit_up"]))
    hit_days = int(hit_rows.groupby("signal_date", sort=False)["_hit"].any().sum())
    summary["top10_hit_day_ratio"] = _ratio(hit_days, day_count)
    summary["top10_hit_days"] = hit_days
    summary.update(_structure_summary(ranked, top10, top50))
    summary.update(_opening_gate_summary(top50, day_count))
    return summary


def _structure_summary(
    ranked: pd.DataFrame,
    top10: pd.DataFrame,
    top50: pd.DataFrame,
) -> dict[str, object]:
    summary: dict[str, object] = {}
    for name, selected in (("top10", top10), ("top50", top50)):
        signal_sealed = int(_as_boolean(selected["is_close_sealed_1d"]).sum())
        signal_one_price = int(_as_boolean(selected["is_one_price_limit_up_1d"]).sum())
        summary[f"signal_sealed_{name}_count"] = signal_sealed
        summary[f"signal_sealed_{name}_ratio"] = _ratio(signal_sealed, len(selected.index))
        summary[f"signal_one_price_{name}_count"] = signal_one_price
        summary[f"signal_one_price_{name}_ratio"] = _ratio(signal_one_price, len(selected.index))

    ineligible_sealed = _as_boolean(top10["target_close_sealed"]) & ~_as_boolean(
        top10["target_open_eligible"]
    )
    one_price = _as_boolean(top10["target_one_price_limit_up"])
    summary["ineligible_sealed_top10_count"] = int(ineligible_sealed.sum())
    summary["ineligible_sealed_top10_ratio"] = _ratio(
        int(ineligible_sealed.sum()), len(top10.index)
    )
    summary["one_price_limit_up_top10_count"] = int(one_price.sum())
    summary["one_price_limit_up_top10_ratio"] = _ratio(int(one_price.sum()), len(top10.index))
    summary.update(_board_recall_summary(ranked, top50))
    return summary


def _board_recall_summary(ranked: pd.DataFrame, top50: pd.DataFrame) -> dict[str, object]:
    effective_all = _as_boolean(ranked["target_effective_limit_up"])
    effective_top50 = _as_boolean(top50["target_effective_limit_up"])
    cohorts = {
        "main_board": (
            _as_boolean(ranked["is_main_board"]),
            _as_boolean(top50["is_main_board"]),
        ),
        "growth_board": (
            _as_boolean(ranked["is_chinext"]) | _as_boolean(ranked["is_star_market"]),
            _as_boolean(top50["is_chinext"]) | _as_boolean(top50["is_star_market"]),
        ),
    }
    summary: dict[str, object] = {}
    for name, (all_mask, top50_mask) in cohorts.items():
        positives = int((effective_all & all_mask).sum())
        hits = int((effective_top50 & top50_mask).sum())
        summary[f"{name}_top50_candidates"] = int(top50_mask.sum())
        summary[f"{name}_top50_hits"] = hits
        summary[f"{name}_positive_candidates"] = positives
        summary[f"{name}_top50_recall"] = _ratio(hits, positives)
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


def _mean_ndcg(frame: pd.DataFrame, limit: int | None = None) -> float:
    values = [_ndcg(group, limit) for _, group in frame.groupby("signal_date", sort=False)]
    return float(np.mean(values)) if values else 0.0


def _ndcg(group: pd.DataFrame, limit: int | None = None) -> float:
    relevance = pd.to_numeric(group["target_relevance"], errors="raise").astype(int)
    gains = np.asarray([LABEL_GAIN[value] for value in relevance], dtype="float64")
    size = len(gains) if limit is None else min(limit, len(gains))
    discounts = 1.0 / np.log2(np.arange(size, dtype="float64") + 2.0)
    actual = float(np.sum(gains[:size] * discounts))
    ideal = float(np.sum(np.sort(gains)[::-1][:size] * discounts))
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


def _daily_summaries(ranked: pd.DataFrame) -> list[dict[str, object]]:
    daily: list[dict[str, object]] = []
    for signal_date, group in ranked.groupby("signal_date", sort=True):
        positives = int(_as_boolean(group["target_effective_limit_up"]).sum())
        top10 = group.head(10)
        top50 = group.head(50)
        gate = top50.loc[_as_boolean(top50["target_open_eligible"])].head(10)
        top10_hits = int(_as_boolean(top10["target_effective_limit_up"]).sum())
        top50_hits = int(_as_boolean(top50["target_effective_limit_up"]).sum())
        gate_hits = int(_as_boolean(gate["target_close_sealed"]).sum())
        item: dict[str, object] = {
            "signal_date": str(signal_date),
            "candidates": len(group.index),
            "positive_candidates": positives,
            "top50_recall": _ratio(top50_hits, positives),
            "top50_hits": top50_hits,
            "top10_hit_day": int(top10_hits > 0),
            "opening_gate_precision_at_10": _ratio(gate_hits, len(gate.index)),
            "opening_gate_hits": gate_hits,
            "opening_gate_candidates": len(gate.index),
            "opening_gate_zero_selection": int(gate.empty),
        }
        item.update(_structure_summary(group, top10, top50))
        for limit in (1, 3, 10):
            selected = group.head(limit)
            hits = int(_as_boolean(selected["target_effective_limit_up"]).sum())
            item[f"precision_at_{limit}"] = _ratio(hits, len(selected.index))
            item[f"precision_at_{limit}_hits"] = hits
        for limit in _NDCG_LIMITS:
            item[f"ndcg_at_{limit}"] = _ndcg(group, limit)
        daily.append(item)
    return daily


def _exact_random_summary(ranked: pd.DataFrame) -> dict[str, object]:
    expected_hits = {limit: 0.0 for limit in (1, 3, 10, 50)}
    selected = {limit: 0 for limit in (1, 3, 10, 50)}
    positives = 0
    for _, group in ranked.groupby("signal_date", sort=False):
        rows = len(group.index)
        daily_positives = int(_as_boolean(group["target_effective_limit_up"]).sum())
        positives += daily_positives
        for limit in expected_hits:
            count = min(limit, rows)
            expected_hits[limit] += count * _ratio(daily_positives, rows)
            selected[limit] += count
    return {
        "precision_at_1": expected_hits[1] / selected[1] if selected[1] else 0.0,
        "precision_at_3": expected_hits[3] / selected[3] if selected[3] else 0.0,
        "precision_at_10": expected_hits[10] / selected[10] if selected[10] else 0.0,
        "top50_recall": expected_hits[50] / positives if positives else 0.0,
    }


def _confidence_intervals(daily: list[dict[str, object]]) -> dict[str, list[float]]:
    return {
        name: list(
            bootstrap_confidence_interval(
                [_as_float(item[name], name) for item in daily],
                confidence=0.95,
            )
        )
        for name in (
            "precision_at_10",
            "top50_recall",
            "opening_gate_precision_at_10",
            "ndcg_at_10",
            "ndcg_at_50",
            "ineligible_sealed_top10_ratio",
            "growth_board_top50_recall",
        )
    }


def bootstrap_confidence_interval(
    values: Iterable[float],
    *,
    confidence: float,
) -> tuple[float, float]:
    """Return a deterministic day-clustered percentile interval for a mean."""
    samples = np.asarray(tuple(values), dtype="float64")
    if samples.size == 0 or not np.isfinite(samples).all():
        raise ValueError("bootstrap values must be finite and non-empty")
    if not 0.0 < confidence < 1.0:
        raise ValueError("bootstrap confidence must be between zero and one")
    generator = np.random.default_rng(BOOTSTRAP_SEED)
    indices = generator.integers(0, samples.size, size=(BOOTSTRAP_SAMPLES, samples.size))
    means = samples[indices].mean(axis=1)
    tail = (1.0 - confidence) / 2.0
    lower, upper = np.quantile(means, (tail, 1.0 - tail))
    return float(lower), float(upper)


def paired_bootstrap_lower_bound(
    candidate_daily: Iterable[dict[str, object]],
    baseline_daily: Iterable[dict[str, object]],
    metric: str,
    *,
    quantile: float = 0.10,
) -> float:
    """Return a deterministic one-sided lower bound for paired daily deltas."""
    candidate = {
        str(item["signal_date"]): _as_float(item[metric], metric) for item in candidate_daily
    }
    baseline = {
        str(item["signal_date"]): _as_float(item[metric], metric) for item in baseline_daily
    }
    if candidate.keys() != baseline.keys() or not candidate:
        raise ValueError("paired bootstrap dates must match and be non-empty")
    if not 0.0 < quantile < 1.0:
        raise ValueError("paired bootstrap quantile must be between zero and one")
    dates = sorted(candidate)
    deltas = np.asarray([candidate[value] - baseline[value] for value in dates])
    generator = np.random.default_rng(BOOTSTRAP_SEED)
    indices = generator.integers(0, len(deltas), size=(BOOTSTRAP_SAMPLES, len(deltas)))
    return float(np.quantile(deltas[indices].mean(axis=1), quantile))


def _ratio(numerator: int, denominator: int) -> float:
    return float(numerator / denominator) if denominator else 0.0


def _as_float(value: object, name: str) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError(f"ranking metric is invalid: {name}")
    return float(value)


def _as_boolean(values: pd.Series) -> pd.Series:
    if pd.api.types.is_bool_dtype(values.dtype):
        return values.fillna(False).astype(bool)
    if pd.api.types.is_numeric_dtype(values.dtype):
        numeric = pd.to_numeric(values, errors="coerce")
        invalid = numeric.notna() & ~numeric.isin((0, 1))
        if invalid.any():
            raise ValueError("boolean value contains invalid values")
        return numeric.eq(1)
    normalized = values.astype("string").str.strip().str.lower()
    invalid = normalized.notna() & ~normalized.isin(("true", "false", "1", "0"))
    if invalid.any():
        raise ValueError("boolean label contains invalid values")
    return normalized.isin(("true", "1"))
