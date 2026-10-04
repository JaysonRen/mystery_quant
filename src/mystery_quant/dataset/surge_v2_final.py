"""Monthly final-only derivation after the caller verifies a unique frozen recipe."""

from __future__ import annotations

from datetime import date
from typing import Any

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.surge_v2_build import _check_sources
from mystery_quant.dataset.surge_v2_events import build_surge_v2_execution_rows
from mystery_quant.dataset.surge_v2_workflow import _read_month
from mystery_quant.factors.surge_v2_features import build_surge_v2_features
from mystery_quant.model.surge_v2 import SurgeV2Models
from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe, build_surge_v2_candidates
from mystery_quant.selection.surge_v2_selection import build_surge_v2_model_candidates

FINAL_START = date(2026, 3, 11)
FINAL_END = date(2026, 9, 10)


def read_surge_v2_final_month(
    repository: DataRepository,
    start: date,
    end: date,
    calendar: tuple[date, ...],
    audited: list[dict[str, Any]],
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], list[dict[str, Any]]]:
    """Read an audited full month, including at most 61 prior observed market days."""
    if start < date(2026, 3, 1) or end > FINAL_END:
        raise ValueError("final source read lies outside frozen monthly bounds")
    raw, observations, hashes = _read_month(repository, start, end, calendar)
    _check_sources(hashes, audited, end)
    return raw, observations, hashes


def derive_surge_v2_final_month(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
    start: date,
    end: date,
    recipe: SurgeV2Recipe,
    recipe_id: str,
    models: SurgeV2Models | None = None,
) -> dict[str, pd.DataFrame]:
    """Derive one frozen policy, retaining the full feature pool for matched controls.

    Args:
        raw: Registered monthly raw tables with bounded historical prefixes.
        observations: Latest audited partition observations.
        calendar: Observed market calendar, truncated at the final cutoff.
        start: Audited month start; March outputs begin on March 11.
        end: Inclusive month end, never beyond September 10.
        recipe: Unique frozen base rule.
        recipe_id: Frozen rule or model identity.
        models: Loaded frozen pair; prediction only, without fitting or calibration.

    Returns:
        Monthly features, quality, execution, candidates and optional predictions.
    """
    first = max(start, FINAL_START)
    if first > end or end > FINAL_END:
        raise ValueError("final feature dates escape the frozen interval")
    result = build_surge_v2_features(raw, observations, calendar, first, end)
    days = tuple(day for day in calendar if first <= day <= end)
    candidates = build_surge_v2_candidates(result.features, days, recipe=recipe)
    frames = {
        "features.csv.gz": result.features,
        "quality.csv.gz": result.quality,
        "execution.csv.gz": build_surge_v2_execution_rows(raw, observations, first, end),
    }
    if models is not None:
        keys = candidates.loc[candidates.queue_status.eq("candidate"), ["signal_date", "ts_code"]]
        inputs = keys.merge(result.features, on=["signal_date", "ts_code"], validate="one_to_one")
        predictions = models.predict(inputs)
        candidates = build_surge_v2_model_candidates(candidates, predictions, days, recipe_id)
        frames["predictions.csv.gz"] = predictions
    elif recipe_id != recipe.recipe_id:
        raise ValueError("rule final identity differs from its frozen base recipe")
    frames["candidates.csv.gz"] = candidates
    return frames
