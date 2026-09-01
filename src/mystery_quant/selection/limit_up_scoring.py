"""Shared, bounded-memory scoring for persisted limit-up models."""

from __future__ import annotations

import lightgbm as lgb
import numpy as np
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_sequence import SEQUENCE_BATCH_ROWS


def score_model(
    booster: lgb.Booster,
    features: NDArray[np.float32],
) -> NDArray[np.float64]:
    """Score feature rows using the best available booster iteration.

    The chunked call keeps prediction memory bounded for the full-market
    dataset while preserving the historical model output dtype and ordering.
    """
    n_rows = int(features.shape[0]) if features.ndim == 2 else 0
    if n_rows == 0:
        return np.empty(0, dtype=np.float64)
    iteration = effective_iteration(booster)
    num_iteration = iteration if iteration > 0 else None
    scores = np.empty(n_rows, dtype=np.float64)
    for start in range(0, n_rows, SEQUENCE_BATCH_ROWS):
        stop = min(start + SEQUENCE_BATCH_ROWS, n_rows)
        chunk = np.ascontiguousarray(features[start:stop], dtype=np.float32)
        raw = booster.predict(chunk, num_iteration=num_iteration)
        scores[start:stop] = np.asarray(raw, dtype=np.float64)
    return scores


def effective_iteration(booster: lgb.Booster) -> int:
    """Return the best iteration, falling back to the trained tree count."""
    best = int(getattr(booster, "best_iteration", 0) or 0)
    if best > 0:
        return best
    current = getattr(booster, "current_iteration", None)
    if callable(current):
        value = current()
        if value:
            return int(value)
    return int(booster.num_trees())
