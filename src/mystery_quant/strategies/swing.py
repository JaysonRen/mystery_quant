"""The registered pure-rule selector for ``short_swing_v1``."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Final, cast

import numpy as np
import pandas as pd

RULE_SELECTOR_ID: Final[str] = "rule_trend_pullback_v1"
RULE_SCORE_COLUMNS: Final[tuple[str, ...]] = (
    "rank_relative_return_20d",
    "rank_distance_ma5",
    "rank_close_location",
    "rank_volatility_20d",
)
RANDOM_CONTROL_SELECTOR_ID: Final[str] = "random_control_v1"


def select_economic_v3(
    predictions: pd.DataFrame,
    *,
    calibration_supported: bool,
    top_k: int = 5,
) -> pd.DataFrame:
    """Select at most five positive frozen predictions per signal date."""
    columns = ["signal_date", "ts_code", "predicted_net_h2_reference", "rank", "selector_id"]
    if not calibration_supported:
        return pd.DataFrame(columns=[*columns, "reason_code"]).assign(
            reason_code=pd.Series(dtype="string")
        )
    if top_k <= 0:
        raise ValueError("top_k must be positive")
    required = {
        "signal_date",
        "ts_code",
        "predicted_net_h2_reference",
        "universe_status",
        "feature_status",
    }
    if not required.issubset(predictions.columns):
        raise ValueError("v3 candidate input is missing required columns")
    selected = predictions.loc[
        predictions["universe_status"].eq("eligible")
        & predictions["feature_status"].eq("available")
        & pd.to_numeric(predictions["predicted_net_h2_reference"], errors="coerce").gt(0),
        ["signal_date", "ts_code", "predicted_net_h2_reference"],
    ].copy()
    selected = (
        selected.sort_values(
            ["signal_date", "predicted_net_h2_reference", "ts_code"],
            ascending=[True, False, True],
            kind="mergesort",
        )
        .groupby("signal_date", sort=False)
        .head(top_k)
    )
    selected["rank"] = selected.groupby("signal_date", sort=False).cumcount() + 1
    selected["selector_id"] = "economic_v3"
    selected["reason_code"] = "positive_prediction"
    return selected.reset_index(drop=True)


def score_trend_pullback(
    features: pd.DataFrame,
    *,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> pd.DataFrame:
    """Score eligible rows using the fixed four-component percentile score.

    Ranking is performed within the complete local eligible universe for each
    signal date.  Rows with an unknown score component are retained in the
    scored frame but cannot pass the rule.

    Args:
        features: Output of :func:`mystery_quant.factors.swing_features.build_swing_features`.
        breadth_min: Inclusive lower market-breadth gate.
        daily_market_return_min: Inclusive lower one-day market-return gate.

    Returns:
        Eligible rows with percentile components, ``rule_score``, and boolean
        ``rule_pass``/``market_gate_passed`` columns.
    """
    _validate_gate(breadth_min, daily_market_return_min)
    data = _prepare_features(features)
    if data.empty:
        return _empty_scored()
    data = data.loc[data["eligibility_status"].eq("eligible")].copy()
    if data.empty:
        return _empty_scored()

    score_inputs = {
        "relative_return_20d": "rank_relative_return_20d",
        "_negative_abs_distance_ma5": "rank_distance_ma5",
        "close_location": "rank_close_location",
        "_negative_volatility_20d": "rank_volatility_20d",
    }
    data["_negative_abs_distance_ma5"] = -data["distance_ma5"].abs()
    data["_negative_volatility_20d"] = -data["volatility_20d"]
    for input_column, rank_column in score_inputs.items():
        data[rank_column] = data.groupby("signal_date", sort=False)[input_column].rank(
            method="average", pct=True
        )
    data["rule_score"] = data.loc[:, list(RULE_SCORE_COLUMNS)].mean(axis=1, skipna=False)
    data["_shape_pass"] = (
        data["distance_ma20"].gt(0)
        & data["ma20_slope_5d"].gt(0)
        & data["return_20d"].gt(0)
        & data["return_3d"].between(-0.06, 0.01, inclusive="both")
        & data["distance_ma5"].between(-0.03, 0.02, inclusive="both")
        & data["close_location"].ge(0.5)
        & data["atr14_pct"].le(0.05)
    ).fillna(False)
    data["market_gate_passed"] = _market_gate(data, breadth_min, daily_market_return_min)
    data["rule_pass"] = (
        data["_shape_pass"] & data["market_gate_passed"] & data["rule_score"].notna()
    )
    data["selector_id"] = RULE_SELECTOR_ID
    return data.sort_values(["signal_date", "ts_code"], kind="mergesort").reset_index(drop=True)


def select_trend_pullback(
    features: pd.DataFrame,
    signal_date: date | None = None,
    *,
    max_candidates: int = 5,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> pd.DataFrame:
    """Return at most five deterministic rule candidates per requested date.

    The returned frame is a candidate-intent table and can be converted to the
    typed account vocabulary by a caller.  A blocked or unknown market gate
    yields an empty candidate set for that date.
    """
    if type(max_candidates) is not int or max_candidates <= 0:
        raise ValueError("max_candidates must be a positive integer")
    scored = score_trend_pullback(
        features,
        breadth_min=breadth_min,
        daily_market_return_min=daily_market_return_min,
    )
    if signal_date is not None:
        scored = scored.loc[scored["signal_date"].eq(signal_date)].copy()
    selected = scored.loc[scored["rule_pass"]].copy()
    if selected.empty:
        return _empty_candidates()
    selected = selected.sort_values(
        ["signal_date", "rule_score", "ts_code"],
        ascending=[True, False, True],
        kind="mergesort",
    )
    selected["rank"] = selected.groupby("signal_date", sort=False).cumcount() + 1
    selected = selected.loc[selected["rank"].le(max_candidates)].copy()
    return (
        selected.loc[:, ["signal_date", "ts_code", "rank", "selector_id", "rule_score"]]
        .rename(columns={"rule_score": "score"})
        .reset_index(drop=True)
    )


def select_swing_candidates(
    features: pd.DataFrame,
    signal_date: date | None = None,
    *,
    max_candidates: int = 5,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> pd.DataFrame:
    """Alias for :func:`select_trend_pullback` used by workflow callers."""
    return select_trend_pullback(
        features,
        signal_date,
        max_candidates=max_candidates,
        breadth_min=breadth_min,
        daily_market_return_min=daily_market_return_min,
    )


def select_random_control(
    features: pd.DataFrame,
    *,
    seed: int = 0,
    pool_size: int = 5,
    target_counts: Mapping[date, int] | None = None,
    reference_candidates: pd.DataFrame | None = None,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> pd.DataFrame:
    """Sample a deterministic, same-day risk-stratified control pool.

    Amount and volatility strata are formed from values known on each signal
    date only.  Sampling is without replacement and never uses any label or
    future price.  ``reference_candidates`` is a convenience for matching a
    rule/model intention count without changing the random draw itself.
    """
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if type(pool_size) is not int or pool_size <= 0:
        raise ValueError("pool_size must be a positive integer")
    _validate_gate(breadth_min, daily_market_return_min)
    data = _prepare_random_features(features)
    if data.empty:
        return _empty_candidates()
    data["_gate"] = _market_gate(data, breadth_min, daily_market_return_min)
    data = data.loc[data["_gate"]].copy()
    if data.empty:
        return _empty_candidates()
    counts = _target_counts(target_counts, reference_candidates, data, pool_size)
    generator = np.random.default_rng(seed)
    selected: list[pd.DataFrame] = []
    for raw_signal_date, group in data.groupby("signal_date", sort=True):
        signal_date = cast(date, raw_signal_date)
        target = min(counts.get(signal_date, pool_size), len(group.index))
        if target <= 0:
            continue
        sampled = _sample_strata(group, target, generator)
        sampled = sampled.assign(
            rank=np.arange(1, len(sampled.index) + 1),
            selector_id=RANDOM_CONTROL_SELECTOR_ID,
            score=pd.Series([None] * len(sampled.index), index=sampled.index, dtype="object"),
        )
        selected.append(sampled.loc[:, ["signal_date", "ts_code", "rank", "selector_id", "score"]])
    if not selected:
        return _empty_candidates()
    return (
        pd.concat(selected, ignore_index=True)
        .sort_values(["signal_date", "rank", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def select_random_controls_for_date(
    features: pd.DataFrame,
    *,
    generators: Mapping[int, np.random.Generator],
    target_count: int,
    pool_size: int = 5,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> dict[int, pd.DataFrame]:
    """Select multiple seeded controls after preparing one signal date once."""
    if type(target_count) is not int or target_count < 0:
        raise ValueError("target_count must be a non-negative integer")
    if type(pool_size) is not int or pool_size <= 0:
        raise ValueError("pool_size must be a positive integer")
    _validate_gate(breadth_min, daily_market_return_min)
    if any(type(seed) is not int for seed in generators):
        raise ValueError("random-control seeds must be integers")
    data = _prepare_random_features(features)
    if data.empty:
        return {seed: _empty_candidates() for seed in generators}
    data = data.loc[_market_gate(data, breadth_min, daily_market_return_min)].copy()
    if data.empty:
        return {seed: _empty_candidates() for seed in generators}
    if data["signal_date"].nunique() != 1:
        raise ValueError("multi-seed random controls require exactly one signal date")
    target = min(target_count, pool_size, len(data.index))
    if target == 0:
        return {seed: _empty_candidates() for seed in generators}

    amount_bucket = _rank_bucket(data["log_median_amount20"])
    volatility_bucket = _rank_bucket(data["volatility_20d"])
    strata = (amount_bucket + ":" + volatility_bucket).to_numpy(dtype=object)
    stratum_positions = tuple(np.flatnonzero(strata == value) for value in np.unique(strata))
    result: dict[int, pd.DataFrame] = {}
    for seed, generator in generators.items():
        random_order = generator.random(len(data.index))
        representatives = np.asarray(
            [positions[np.argmin(random_order[positions])] for positions in stratum_positions],
            dtype=np.int64,
        )
        is_representative = np.zeros(len(data.index), dtype=bool)
        is_representative[representatives] = True
        remaining = np.flatnonzero(~is_representative)
        fill_count = max(0, target - len(representatives))
        if fill_count < len(remaining):
            remaining = remaining[
                np.argpartition(random_order[remaining], fill_count - 1)[:fill_count]
            ]
        selected_positions = np.concatenate((representatives, remaining))
        selected_positions = selected_positions[
            np.argsort(random_order[selected_positions], kind="stable")[:target]
        ]
        sampled = data.iloc[selected_positions].copy()
        sampled["rank"] = np.arange(1, len(sampled.index) + 1)
        sampled["selector_id"] = RANDOM_CONTROL_SELECTOR_ID
        sampled["score"] = None
        result[seed] = sampled.loc[
            :, ["signal_date", "ts_code", "rank", "selector_id", "score"]
        ].reset_index(drop=True)
    return result


def _prepare_features(frame: pd.DataFrame) -> pd.DataFrame:
    required = {
        "signal_date",
        "ts_code",
        "eligibility_status",
        "relative_return_20d",
        "distance_ma5",
        "close_location",
        "volatility_20d",
        "distance_ma20",
        "ma20_slope_5d",
        "return_20d",
        "return_3d",
        "atr14_pct",
        "market_breadth_ma20",
        "market_return_1d",
    }
    if not required.issubset(frame.columns):
        return pd.DataFrame()
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce").dt.date
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    numeric = required - {"signal_date", "ts_code", "eligibility_status"}
    for column in numeric:
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return result.dropna(subset=["signal_date", "ts_code"]).drop_duplicates(
        ["signal_date", "ts_code"]
    )


def _prepare_random_features(frame: pd.DataFrame) -> pd.DataFrame:
    required = {
        "signal_date",
        "ts_code",
        "eligibility_status",
        "market_breadth_ma20",
        "market_return_1d",
        "log_median_amount20",
        "volatility_20d",
    }
    if not required.issubset(frame.columns):
        return pd.DataFrame()
    result = frame.loc[:, list(required)].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce").dt.date
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    for column in required - {"signal_date", "ts_code", "eligibility_status"}:
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    result = result.loc[result["eligibility_status"].eq("eligible")].copy()
    return result.dropna(subset=["signal_date", "ts_code"]).drop_duplicates(
        ["signal_date", "ts_code"]
    )


def _target_counts(
    target_counts: Mapping[date, int] | None,
    reference_candidates: pd.DataFrame | None,
    data: pd.DataFrame,
    pool_size: int,
) -> dict[date, int]:
    if target_counts is not None:
        result = dict(target_counts)
    elif reference_candidates is not None and {
        "signal_date",
        "ts_code",
    }.issubset(reference_candidates.columns):
        dates = pd.to_datetime(reference_candidates["signal_date"], errors="coerce").dt.date
        result = {}
        for raw_day, raw_count in dates.value_counts().items():
            if isinstance(raw_day, date):
                result[raw_day] = int(raw_count)
    else:
        result = {}
    for value in result.values():
        if type(value) is not int or value < 0:
            raise ValueError("target candidate counts must be non-negative integers")
    return {day: min(count, pool_size) for day, count in result.items()}


def _sample_strata(
    group: pd.DataFrame,
    target: int,
    generator: np.random.Generator,
) -> pd.DataFrame:
    data = group.copy()
    data["_amount_bucket"] = _rank_bucket(data["log_median_amount20"])
    data["_volatility_bucket"] = _rank_bucket(data["volatility_20d"])
    data["_stratum"] = (
        data["_amount_bucket"].astype("string") + ":" + data["_volatility_bucket"].astype("string")
    )
    order = generator.random(len(data.index))
    data["_random_order"] = order
    sampled_indices: list[object] = []
    for _, stratum in data.groupby("_stratum", sort=True):
        sampled_indices.extend(stratum.sort_values("_random_order").index[:1].tolist())
    remaining = data.drop(index=sampled_indices).sort_values("_random_order")
    sampled_indices.extend(remaining.index[: max(0, target - len(sampled_indices))].tolist())
    selected = data.loc[sampled_indices].sort_values("_random_order").head(target).copy()
    return selected


def _rank_bucket(values: pd.Series) -> pd.Series:
    ranks = values.rank(method="average", pct=True)
    result = pd.Series("unknown", index=values.index, dtype="string")
    known = ranks.notna()
    result.loc[known] = np.ceil(ranks.loc[known] * 3).astype(int).astype(str)
    return result


def _market_gate(frame: pd.DataFrame, breadth_min: float, return_min: float) -> pd.Series:
    gate = frame["market_breadth_ma20"].ge(breadth_min) & frame["market_return_1d"].ge(return_min)
    return gate.fillna(False)


def _validate_gate(breadth_min: float, return_min: float) -> None:
    if not np.isfinite(breadth_min) or not 0 <= breadth_min <= 1:
        raise ValueError("breadth_min must be in [0, 1]")
    if not np.isfinite(return_min) or not -1 <= return_min <= 1:
        raise ValueError("daily_market_return_min must be in [-1, 1]")


def _empty_scored() -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "signal_date",
            "ts_code",
            *RULE_SCORE_COLUMNS,
            "rule_score",
            "_shape_pass",
            "market_gate_passed",
            "rule_pass",
            "selector_id",
        ]
    )


def _empty_candidates() -> pd.DataFrame:
    return pd.DataFrame(columns=["signal_date", "ts_code", "rank", "selector_id", "score"])


__all__ = [
    "RANDOM_CONTROL_SELECTOR_ID",
    "RULE_SCORE_COLUMNS",
    "RULE_SELECTOR_ID",
    "score_trend_pullback",
    "select_random_control",
    "select_random_controls_for_date",
    "select_swing_candidates",
    "select_trend_pullback",
]
