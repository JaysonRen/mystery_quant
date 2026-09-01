"""Pure ranking, trade-basket, and artifact-score evaluation helpers."""

from __future__ import annotations

from collections.abc import Mapping

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_metrics import (
    RankingMetrics,
    TradeMetrics,
    daily_ranking_metrics,
    empty_ranking_metrics,
    random_top_k_trade_outcomes,
    top_k_trade_outcomes,
)
from mystery_quant.selection.limit_up_scoring import score_model
from mystery_quant.selection.limit_up_split import ModelSplit, codes_as_text
from mystery_quant.selection.rank import rank_top_k


def evaluate_split_ranking(
    booster: lgb.Booster,
    split: ModelSplit,
    top_k: int,
) -> RankingMetrics:
    """Evaluate daily Top-k ranking quality on known labels only."""
    labeled = split.labeled()
    if labeled.rows == 0:
        return empty_ranking_metrics(top_k)
    scores = score_model(booster, labeled.features)
    return daily_ranking_metrics(
        labeled.signal_dates,
        codes_as_text(labeled.ts_codes),
        scores,
        labeled.labels,
        k=top_k,
    )


def evaluate_split_trades(
    booster: lgb.Booster,
    split: ModelSplit,
    top_k: int,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Evaluate strict executable Top-k baskets on the complete split."""
    scores = score_model(booster, split.features)
    return top_k_trade_outcomes(
        split.signal_dates,
        codes_as_text(split.ts_codes),
        scores,
        split.net_returns,
        split.limit_up_targets,
        k=top_k,
    )


def evaluate_random_split_trades(
    split: ModelSplit,
    top_k: int,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Evaluate the deterministic random baseline on the same candidate universe."""
    return random_top_k_trade_outcomes(
        split.signal_dates,
        codes_as_text(split.ts_codes),
        split.net_returns,
        split.limit_up_targets,
        k=top_k,
    )


def booster_metric_scores(booster: lgb.Booster, dataset_name: str) -> dict[str, float]:
    """Read numeric best-score metrics for one LightGBM dataset name."""
    payload = getattr(booster, "best_score", {})
    if not isinstance(payload, Mapping):
        return {}
    scores = payload.get(dataset_name, {})
    if not isinstance(scores, Mapping):
        return {}
    return {str(key): float(value) for key, value in scores.items()}


def top_feature_importance(
    booster: lgb.Booster,
    *,
    limit: int = 20,
) -> tuple[tuple[str, float], ...]:
    """Return the highest-gain feature names from a trained booster."""
    if limit <= 0:
        return ()
    gain = np.asarray(booster.feature_importance(importance_type="gain"), dtype=np.float64)
    names = [str(name) for name in booster.feature_name()]
    if gain.size == 0 or not names:
        return ()
    order = np.argsort(-gain)[:limit]
    return tuple((names[int(index)], float(gain[int(index)])) for index in order)


def daily_top_k_hits(
    booster: lgb.Booster,
    split: ModelSplit,
    top_k: int,
) -> NDArray[np.float64]:
    """Return one selected-hit count per signal date in stable date order."""
    scores = score_model(booster, split.features)
    frame = pd.DataFrame(
        {
            "signal_date": split.signal_dates.astype("datetime64[D]"),
            "ts_code": codes_as_text(split.ts_codes),
            "ranking_score": scores,
            "label": split.labels,
        }
    )
    ranked = rank_top_k(frame, score_column="ranking_score", k=top_k)
    return ranked.groupby("signal_date", sort=False)["label"].sum().to_numpy(dtype=np.float64)
