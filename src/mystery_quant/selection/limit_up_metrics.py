"""Daily top-k ranking metrics for the limit-up model."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.rank import rank_top_k


@dataclass(frozen=True)
class RankingMetrics:
    """Aggregated per-date top-k quality on labeled rows."""

    precision_at_k: float
    hit_rate_at_k: float
    mean_hits_at_k: float
    days: int
    scored_rows: int
    k: int

    def as_dict(self) -> dict[str, float | int]:
        """Return JSON-serializable metric values."""
        return {
            "precision_at_k": self.precision_at_k,
            "hit_rate_at_k": self.hit_rate_at_k,
            "mean_hits_at_k": self.mean_hits_at_k,
            "days": self.days,
            "scored_rows": self.scored_rows,
            "k": self.k,
        }


def empty_ranking_metrics(k: int) -> RankingMetrics:
    """Return zeroed metrics for an empty evaluation window."""
    return RankingMetrics(0.0, 0.0, 0.0, 0, 0, k)


def daily_ranking_metrics(
    signal_dates: NDArray[np.datetime64],
    ts_codes: NDArray[np.str_],
    scores: NDArray[np.floating],
    labels: NDArray[np.integer],
    *,
    k: int,
) -> RankingMetrics:
    """Compute mean Precision@k and HitRate@k grouped by signal date.

    Precision uses a fixed denominator ``k`` even when a date has fewer rows.
    Empty inputs return zeros and are not treated as an error.
    """
    if k <= 0:
        raise ValueError("k must be positive")
    if labels.size == 0:
        return empty_ranking_metrics(k)
    frame = pd.DataFrame(
        {
            "signal_date": signal_dates.astype("datetime64[D]"),
            "ts_code": ts_codes,
            "score": np.asarray(scores, dtype=np.float64),
            "label": np.asarray(labels, dtype=np.int8),
        }
    )
    ranked = rank_top_k(frame, score_column="score", k=k)
    hits = ranked.groupby("signal_date", sort=False)["label"].sum()
    if hits.empty:
        return empty_ranking_metrics(k)
    hit_values = hits.to_numpy(dtype=np.float64)
    return RankingMetrics(
        float(np.mean(hit_values / k)),
        float(np.mean(hit_values > 0)),
        float(np.mean(hit_values)),
        int(hits.shape[0]),
        int(labels.shape[0]),
        k,
    )


@dataclass(frozen=True)
class TradeMetrics:
    """Strict executable Top-k basket outcomes aggregated by signal date."""

    complete_days: int
    basket_win_rate: float
    mean_net_return: float
    median_net_return: float
    loss_quantile_05: float
    cumulative_independent_return: float

    def as_dict(self) -> dict[str, float | int]:
        return {
            "complete_days": self.complete_days,
            "basket_win_rate": self.basket_win_rate,
            "mean_net_return": self.mean_net_return,
            "median_net_return": self.median_net_return,
            "loss_quantile_05": self.loss_quantile_05,
            "cumulative_independent_return": self.cumulative_independent_return,
        }


def top_k_trade_outcomes(
    signal_dates: NDArray[np.datetime64],
    ts_codes: NDArray[np.str_],
    scores: NDArray[np.floating],
    net_returns: NDArray[np.floating] | None,
    limit_up_targets: NDArray[np.integer] | None,
    *,
    k: int,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Return strict per-day Top-k basket and constituent outcomes.

    A day is included only when exactly ``k`` selected stocks expose finite
    strict-execution returns. This prevents partial baskets from inflating the
    reported win rate.
    """
    empty_details = pd.DataFrame(
        columns=["signal_date", "rank", "ts_code", "ranking_score", "net_return", "limit_up_target"]
    )
    empty_summary = pd.DataFrame(
        columns=[
            "signal_date",
            "selected_rows",
            "is_complete",
            "basket_net_return",
            "basket_win",
            "limit_up_hits",
        ]
    )
    if net_returns is None or signal_dates.size == 0:
        return TradeMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0), empty_summary, empty_details
    targets = (
        np.full(net_returns.shape, -1, dtype=np.int8)
        if limit_up_targets is None
        else np.asarray(limit_up_targets, dtype=np.int8)
    )
    frame = pd.DataFrame(
        {
            "signal_date": signal_dates.astype("datetime64[D]"),
            "ts_code": ts_codes,
            "ranking_score": np.asarray(scores, dtype=np.float64),
            "net_return": np.asarray(net_returns, dtype=np.float64),
            "limit_up_target": targets,
        }
    )
    ranked = rank_top_k(frame, score_column="ranking_score", k=k)
    if ranked.empty:
        return TradeMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0), empty_summary, empty_details
    details = ranked.loc[
        :, ["signal_date", "rank", "ts_code", "ranking_score", "net_return", "limit_up_target"]
    ]
    grouped = details.groupby("signal_date", sort=False)
    summary = grouped.agg(
        selected_rows=("ts_code", "size"),
        basket_net_return=("net_return", "mean"),
        limit_up_hits=("limit_up_target", lambda value: int((value == 1).sum())),
    ).reset_index()
    complete = grouped["net_return"].apply(
        lambda value: len(value) == k and np.isfinite(value).all()
    )
    summary["is_complete"] = complete.to_numpy(dtype=bool)
    summary["basket_net_return"] = summary["basket_net_return"].where(summary["is_complete"])
    summary["basket_win"] = summary["basket_net_return"].gt(0).where(summary["is_complete"])
    complete_returns = summary.loc[summary["is_complete"], "basket_net_return"].to_numpy(
        dtype=np.float64
    )
    if complete_returns.size == 0:
        metrics = TradeMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0)
    else:
        metrics = TradeMetrics(
            int(complete_returns.size),
            float(np.mean(complete_returns > 0)),
            float(np.mean(complete_returns)),
            float(np.median(complete_returns)),
            float(np.quantile(complete_returns, 0.05)),
            float(np.prod(1.0 + complete_returns) - 1.0),
        )
    return metrics, summary, details


def random_top_k_trade_outcomes(
    signal_dates: NDArray[np.datetime64],
    ts_codes: NDArray[np.str_],
    net_returns: NDArray[np.floating] | None,
    limit_up_targets: NDArray[np.integer] | None,
    *,
    k: int,
    seed: int = 42,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Return a deterministic random Top-k baseline on the same candidate universe."""
    generator = np.random.default_rng(seed)
    scores = generator.random(signal_dates.shape[0])
    return top_k_trade_outcomes(
        signal_dates,
        ts_codes,
        scores,
        net_returns,
        limit_up_targets,
        k=k,
    )
