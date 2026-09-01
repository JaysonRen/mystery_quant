"""Daily ranking metrics and paired uncertainty estimates for limit_up_v2."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import Final, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray

TOP_K: Final[int] = 10


@dataclass(frozen=True)
class BootstrapInterval:
    """One-sided and central paired moving-block bootstrap estimates."""

    mean: float
    lower_5pct: float
    median: float
    upper_95pct: float
    samples: int
    block_size: int


@dataclass(frozen=True)
class RankingSummary:
    """Macro daily ranking quality for a fixed evaluation window."""

    days: int
    precision_at_1: float
    precision_at_3: float
    precision_at_5: float
    precision_at_10: float
    mean_hits_at_10: float
    hit_day_rate: float
    ndcg_at_10: float
    random_precision_at_10: float
    lift_at_10: float
    board_selection_share: dict[str, float]
    board_conditional_precision: dict[str, float]

    def as_dict(self) -> dict[str, object]:
        """Return JSON-compatible metrics."""
        return {
            "days": self.days,
            "precision_at_1": self.precision_at_1,
            "precision_at_3": self.precision_at_3,
            "precision_at_5": self.precision_at_5,
            "precision_at_10": self.precision_at_10,
            "mean_hits_at_10": self.mean_hits_at_10,
            "hit_day_rate": self.hit_day_rate,
            "ndcg_at_10": self.ndcg_at_10,
            "random_precision_at_10": self.random_precision_at_10,
            "lift_at_10": self.lift_at_10,
            "board_selection_share": self.board_selection_share,
            "board_conditional_precision": self.board_conditional_precision,
        }


@dataclass(frozen=True)
class RankingEvaluation:
    """Summary plus one row per evaluated signal day."""

    summary: RankingSummary
    daily: pd.DataFrame
    top_indices: NDArray[np.int64]


def evaluate_daily_ranking(
    signal_dates: NDArray[np.datetime64],
    ts_codes: NDArray[np.bytes_],
    labels: NDArray[np.int8],
    scores: NDArray[np.float64],
    *,
    top_k: int = TOP_K,
) -> RankingEvaluation:
    """Evaluate exact per-day Top-k selections on date-sorted observable rows."""
    _validate_inputs(signal_dates, ts_codes, labels, scores, top_k)
    bounds = _date_bounds(signal_dates)
    daily_rows: list[dict[str, object]] = []
    top_rows: list[NDArray[np.int64]] = []
    board_selected = {"main": 0, "chinext": 0, "star": 0}
    board_hits = {"main": 0, "chinext": 0, "star": 0}
    board_picks = {"main": 0, "chinext": 0, "star": 0}
    for start, stop in pairwise(bounds):
        day_indices = np.arange(start, stop, dtype=np.int64)
        selected = stable_top_k_indices(scores[start:stop], ts_codes[start:stop], top_k=top_k)
        selected = day_indices[selected]
        top_rows.append(selected)
        day_labels = labels[start:stop]
        chosen_labels = labels[selected]
        positives = int(day_labels.sum())
        candidates = len(day_labels)
        row: dict[str, object] = {
            "signal_date": str(signal_dates[start].astype("datetime64[D]")),
            "candidates": candidates,
            "positives": positives,
            "positive_rate": positives / candidates,
            "hits_at_1": int(chosen_labels[:1].sum()),
            "hits_at_3": int(chosen_labels[:3].sum()),
            "hits_at_5": int(chosen_labels[:5].sum()),
            "hits_at_10": int(chosen_labels[:top_k].sum()),
            "precision_at_1": float(chosen_labels[:1].mean()),
            "precision_at_3": float(chosen_labels[:3].mean()),
            "precision_at_5": float(chosen_labels[:5].mean()),
            "precision_at_10": float(chosen_labels[:top_k].mean()),
            "ndcg_at_10": _ndcg(chosen_labels[:top_k], positives),
        }
        daily_rows.append(row)
        chosen_boards = board_names(ts_codes[selected])
        for board in board_selected:
            mask = chosen_boards == board
            count = int(mask.sum())
            board_selected[board] += count
            board_picks[board] += count
            board_hits[board] += int(chosen_labels[mask].sum())
    daily = pd.DataFrame(daily_rows)
    if daily.empty:
        raise ValueError("ranking evaluation has no signal-date groups")
    selected_total = sum(board_selected.values())
    random_precision = float(daily["positive_rate"].mean())
    precision_at_10 = float(daily["precision_at_10"].mean())
    summary = RankingSummary(
        days=len(daily),
        precision_at_1=float(daily["precision_at_1"].mean()),
        precision_at_3=float(daily["precision_at_3"].mean()),
        precision_at_5=float(daily["precision_at_5"].mean()),
        precision_at_10=precision_at_10,
        mean_hits_at_10=float(daily["hits_at_10"].mean()),
        hit_day_rate=float((daily["hits_at_10"] > 0).mean()),
        ndcg_at_10=float(daily["ndcg_at_10"].mean()),
        random_precision_at_10=random_precision,
        lift_at_10=precision_at_10 / random_precision if random_precision > 0.0 else 0.0,
        board_selection_share={
            board: count / selected_total if selected_total else 0.0
            for board, count in board_selected.items()
        },
        board_conditional_precision={
            board: board_hits[board] / count if count else 0.0
            for board, count in board_picks.items()
        },
    )
    return RankingEvaluation(summary, daily, np.concatenate(top_rows))


def stable_top_k_indices(
    scores: NDArray[np.float64],
    codes: NDArray[np.bytes_],
    *,
    top_k: int = TOP_K,
) -> NDArray[np.int64]:
    """Select exactly Top-k with score descending and stock-code ascending ties."""
    if len(scores) != len(codes):
        raise ValueError("score and code rows must align")
    if len(scores) < top_k:
        raise ValueError(f"each ranking group must contain at least {top_k} rows")
    normalized = np.nan_to_num(scores, nan=-np.inf)
    order = np.lexsort((codes.astype("S12"), -normalized))
    return cast(NDArray[np.int64], order[:top_k].astype(np.int64, copy=False))


def ensemble_percentile_scores(
    signal_dates: NDArray[np.datetime64],
    model_scores: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Average within-day percentile ranks across ensemble members."""
    if model_scores.ndim != 2 or len(model_scores) != len(signal_dates):
        raise ValueError("ensemble score matrix must align with signal dates")
    result = np.empty(len(signal_dates), dtype=np.float64)
    bounds = _date_bounds(signal_dates)
    for start, stop in pairwise(bounds):
        block = model_scores[start:stop]
        percentiles = np.empty_like(block, dtype=np.float64)
        for column in range(block.shape[1]):
            percentiles[:, column] = pd.Series(block[:, column]).rank(method="average", pct=True)
        result[start:stop] = percentiles.mean(axis=1)
    return result


def paired_moving_block_bootstrap(
    daily_differences: NDArray[np.float64],
    *,
    block_size: int,
    samples: int,
    seed: int,
) -> BootstrapInterval:
    """Bootstrap the paired mean difference with overlapping moving blocks."""
    values = np.asarray(daily_differences, dtype=np.float64)
    values = values[np.isfinite(values)]
    if len(values) == 0:
        raise ValueError("paired bootstrap requires finite daily differences")
    if block_size <= 0 or samples <= 0:
        raise ValueError("block size and samples must be positive")
    effective_block = min(block_size, len(values))
    starts = np.arange(len(values) - effective_block + 1, dtype=np.int64)
    blocks_per_sample = int(np.ceil(len(values) / effective_block))
    rng = np.random.default_rng(seed)
    estimates = np.empty(samples, dtype=np.float64)
    offsets = np.arange(effective_block, dtype=np.int64)
    for sample in range(samples):
        chosen = rng.choice(starts, size=blocks_per_sample, replace=True)
        indices = (chosen[:, None] + offsets[None, :]).ravel()[: len(values)]
        estimates[sample] = float(values[indices].mean())
    return BootstrapInterval(
        mean=float(values.mean()),
        lower_5pct=float(np.quantile(estimates, 0.05)),
        median=float(np.median(estimates)),
        upper_95pct=float(np.quantile(estimates, 0.95)),
        samples=samples,
        block_size=effective_block,
    )


def simulate_random_top_k(
    signal_dates: NDArray[np.datetime64],
    labels: NDArray[np.int8],
    *,
    samples: int,
    seed: int,
    top_k: int = TOP_K,
) -> NDArray[np.float64]:
    """Return sample-level macro P@k from fixed-seed within-day random baskets."""
    if len(signal_dates) != len(labels):
        raise ValueError("random baseline rows must align")
    bounds = _date_bounds(signal_dates)
    if any(stop - start < top_k for start, stop in pairwise(bounds)):
        raise ValueError("random baseline groups must contain at least top_k rows")
    rng = np.random.default_rng(seed)
    results = np.zeros(samples, dtype=np.float64)
    for sample in range(samples):
        daily_precision = 0.0
        for start, stop in pairwise(bounds):
            picked = rng.choice(stop - start, size=top_k, replace=False)
            daily_precision += float(labels[start:stop][picked].mean())
        results[sample] = daily_precision / (len(bounds) - 1)
    return results


def board_names(codes: NDArray[np.bytes_]) -> NDArray[np.str_]:
    """Map supported A-share codes to model board names."""
    text = np.char.decode(codes.astype("S12"), "ascii")
    return np.where(
        np.char.startswith(text, "30"),
        "chinext",
        np.where(np.char.startswith(text, "68"), "star", "main"),
    )


def _date_bounds(signal_dates: NDArray[np.datetime64]) -> NDArray[np.int64]:
    if signal_dates.ndim != 1 or len(signal_dates) == 0:
        raise ValueError("signal dates must be a non-empty one-dimensional array")
    if bool(np.any(signal_dates[1:] < signal_dates[:-1])):
        raise ValueError("signal dates must be sorted")
    return np.concatenate(
        (
            np.asarray([0], dtype=np.int64),
            np.flatnonzero(signal_dates[1:] != signal_dates[:-1]).astype(np.int64) + 1,
            np.asarray([len(signal_dates)], dtype=np.int64),
        )
    )


def _ndcg(chosen: NDArray[np.int8], positives: int) -> float:
    discounts = 1.0 / np.log2(np.arange(2, len(chosen) + 2, dtype=np.float64))
    dcg = float(np.dot(chosen.astype(np.float64), discounts))
    ideal_count = min(positives, len(chosen))
    if ideal_count == 0:
        return 0.0
    return dcg / float(discounts[:ideal_count].sum())


def _validate_inputs(
    signal_dates: NDArray[np.datetime64],
    ts_codes: NDArray[np.bytes_],
    labels: NDArray[np.int8],
    scores: NDArray[np.float64],
    top_k: int,
) -> None:
    lengths = {len(signal_dates), len(ts_codes), len(labels), len(scores)}
    if len(lengths) != 1:
        raise ValueError("ranking evaluation arrays must align")
    if top_k <= 0:
        raise ValueError("top_k must be positive")
    if not bool(np.isin(labels, (0, 1)).all()):
        raise ValueError("ranking evaluation labels must be observable binary values")
