"""Frozen rule recipes, scored candidates, and purged market-date splits."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from itertools import product

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SurgeV2Recipe:
    """One of exactly 24 independent mechanism and stop recipes."""

    mechanism: str
    a: int
    b: int
    s: int

    @property
    def recipe_id(self) -> str:
        """Return the frozen recipe identifier."""
        return f"{self.mechanism}-a{self.a}-b{self.b}-s{self.s}"


def surge_v2_recipes() -> tuple[SurgeV2Recipe, ...]:
    """Enumerate the frozen budget even when every recipe has an empty queue."""
    return tuple(
        SurgeV2Recipe(mechanism, a, b, s)
        for mechanism in ("h1", "h2", "h3")
        for a, b, s in product(range(2), repeat=3)
    )


def percentile(values: pd.Series) -> pd.Series:
    """Compute ascending average-rank percentile, with singleton score 0.5."""
    if len(values) <= 1:
        return pd.Series(0.5, index=values.index, dtype=float)
    return (values.rank(method="average", ascending=True) - 1) / (len(values) - 1)


def build_surge_v2_candidates(
    features: pd.DataFrame,
    dates: tuple[date, ...],
    *,
    recipe: SurgeV2Recipe | None = None,
) -> pd.DataFrame:
    """Score all mechanism-qualified rows and mark frozen Top5, including empty dates.

    Args:
        features: Point-in-time feature rows with public qualification.
        dates: Output signal dates; empty queues are registered for every recipe.
        recipe: Optional single frozen recipe; final never scores alternative recipes.

    Returns:
        Scored rows with rank/is_top5, or a single queue_empty row per empty recipe/date.
    """
    features = features.copy()
    if "signal_date" in features:
        features["signal_date"] = pd.to_datetime(features.signal_date).dt.date
    columns = [
        "signal_date",
        "ts_code",
        "mechanism",
        "recipe_id",
        "stop_policy",
        "score",
        "rank",
        "is_top5",
        "queue_status",
        "feature_status",
        "reason",
        "stop_ratio",
        "target_ratio",
        "atr20_yuan",
        "evidence_basis",
        "frozen_as_of",
    ]
    results: list[pd.DataFrame] = []
    recipes = surge_v2_recipes() if recipe is None else (recipe,)
    if any(value not in surge_v2_recipes() for value in recipes):
        raise ValueError("recipe is outside the frozen rule budget")
    for recipe in recipes:
        f = features
        market = (
            f.board_breadth.ge(0.35) & f.board_r1.ge(-0.02)
            if not f.empty
            else pd.Series(dtype=bool)
        )
        if f.empty:
            eligible = f.copy()
            score_fields: list[str] = []
        elif recipe.mechanism == "h1":
            condition = (
                f[f"high{(20, 60)[recipe.a]}_distance"].gt(0)
                & f.amount_ratio20.ge((1.5, 2.0)[recipe.b])
                & f.close_position.ge(0.7)
                & f.r1.gt(0)
                & market
            )
            eligible = f.loc[f.rule_eligible & condition].copy()
            eligible["log_amount_ratio20"] = np.log(
                pd.to_numeric(eligible.amount_ratio20, errors="raise").to_numpy(dtype=float)
            )
            score_fields = ["excess_r5", "log_amount_ratio20", "close_position"]
        elif recipe.mechanism == "h2":
            condition = (
                f.board_r3_prev.le((-0.02, -0.03)[recipe.a])
                & f.excess_r5.ge((0, 0.02)[recipe.b])
                & f.board_r1.gt(0)
                & f.board_breadth.ge(0.55)
                & f.r1.gt(0)
                & f.breakout_prev_high.gt(0)
            )
            eligible = f.loc[f.rule_eligible & condition].copy()
            score_fields = ["excess_r5", "r1", "close_position"]
        else:
            condition = (
                f.r20_prev.ge((0.10, 0.15)[recipe.a])
                & f.pullback_amount_ratio.le((0.6, 0.8)[recipe.b])
                & f.ma5_prev_ge_ma20.eq(True)
                & f.ma20_prev_ge_past.eq(True)
                & f.pullback_r3.between(-0.06, -0.01)
                & f.pullback_above_ma20.eq(True)
                & f.breakout_high3.gt(0)
                & f.r1.gt(0)
                & f.amount_ge_pullback.eq(True)
                & market
            )
            eligible = f.loc[f.rule_eligible & condition].copy()
            eligible["negative_pullback_amount"] = -eligible.pullback_amount_ratio
            score_fields = ["r20_prev", "negative_pullback_amount", "close_position"]
        excluded = eligible.iloc[:0].copy()
        if score_fields:
            eligible[score_fields] = eligible[score_fields].apply(pd.to_numeric, errors="raise")
            finite = pd.DataFrame(
                np.isfinite(eligible[score_fields].to_numpy(dtype=float)), index=eligible.index
            )
            valid_score = finite.all(axis=1)
            if recipe.s == 1:
                valid_score &= eligible.atr20_ratio.notna()
            excluded = eligible.loc[~valid_score].copy()
            excluded["queue_status"] = "score_unknown"
            excluded["reason"] = "mechanism_score_or_atr_unknown"
            excluded["feature_status"] = "unknown"
            excluded["is_top5"] = False
            eligible = eligible.loc[valid_score].copy()
        if not eligible.empty:
            scores = [
                eligible.groupby("signal_date")[field].transform(percentile)
                for field in score_fields
            ]
            eligible["score"] = sum(scores) / 3
            eligible = eligible.sort_values(
                ["signal_date", "score", "ts_code"], ascending=[True, False, True]
            )
            eligible["rank"] = eligible.groupby("signal_date").cumcount() + 1
            eligible["is_top5"] = eligible["rank"].le(5)
            eligible["queue_status"] = "candidate"
            fixed_stop = np.where(eligible.board.eq("main"), 0.04, 0.06)
            eligible["stop_ratio"] = (
                fixed_stop
                if recipe.s == 0
                else np.clip(1.5 * eligible.atr20_ratio, 0.02, fixed_stop)
            )
            eligible["target_ratio"] = np.where(eligible.board.eq("main"), 0.08, 0.12)
        available_dates = set(eligible.signal_date) if not eligible.empty else set()
        empty = pd.DataFrame({"signal_date": [day for day in dates if day not in available_dates]})
        empty["queue_status"] = "queue_empty"
        empty["is_top5"] = False
        empty["feature_status"] = "not_applicable"
        combined = pd.concat([eligible, excluded, empty], ignore_index=True)
        combined["recipe_id"] = recipe.recipe_id
        combined["mechanism"] = recipe.mechanism
        combined["stop_policy"] = "fixed" if recipe.s == 0 else "atr"
        combined["evidence_basis"] = "daily_proxy_assumption"
        combined["frozen_as_of"] = combined.signal_date.map(
            lambda day: f"{day.isoformat()}T20:00:00+08:00;strictly_after_assumed"
        )
        results.append(combined.reindex(columns=columns))
    return pd.concat(results, ignore_index=True).sort_values(["signal_date", "recipe_id", "rank"])


def build_surge_v2_splits(calendar: tuple[date, ...]) -> pd.DataFrame:
    """Freeze signal-date splits, including explicit maturity cutoffs for delayed exits."""
    rows = []
    for segment, start, end in [
        *((str(year), date(year, 1, 1), date(year, 12, 31)) for year in range(2018, 2026)),
        ("supplement", date(2026, 1, 1), date(2026, 3, 10)),
        ("final_fit", date(2026, 3, 11), date(2026, 9, 10)),
    ]:
        evaluation = tuple(day for day in calendar if start <= day <= end)
        evaluation_start = evaluation[0] if evaluation else start
        mature = [
            day
            for index, day in enumerate(calendar)
            if index + 4 < len(calendar) and calendar[index + 4] < evaluation_start
        ]
        calibration = mature[-126:]
        calibration_start = calibration[0] if calibration else None
        for index, day in enumerate(calendar):
            d4 = calendar[index + 4] if index + 4 < len(calendar) else None
            role = "excluded"
            known_before = None
            if day in calibration:
                role, known_before = "calibration", evaluation_start
            elif calibration_start is not None and day < calibration_start:
                if d4 is not None and d4 < calibration_start:
                    role, known_before = "training", calibration_start
            elif start <= day <= end:
                role = "evaluation" if segment != "final_fit" else "final_unconsumed"
            rows.append(
                {
                    "segment_id": segment,
                    "signal_date": day,
                    "role": role,
                    "d4": d4,
                    "label_known_strictly_before": known_before,
                    "evaluation_start": evaluation_start,
                    "evaluation_end": end,
                    "calibration_dates": len(calibration),
                    "split_status": "ready" if len(calibration) == 126 else "insufficient_history",
                }
            )
    return pd.DataFrame(rows)


def purge_surge_v2_labels(
    events: pd.DataFrame, splits: pd.DataFrame, segment_id: str, role: str
) -> pd.DataFrame:
    """Select only jointly-known labels available strictly before the split boundary."""
    events, splits = events.copy(), splits.copy()
    events["signal_date"] = pd.to_datetime(events.signal_date).dt.date
    splits["signal_date"] = pd.to_datetime(splits.signal_date).dt.date
    permitted = splits.loc[splits.segment_id.eq(segment_id) & splits.role.eq(role)]
    merged = events.merge(
        permitted[["signal_date", "label_known_strictly_before"]],
        on="signal_date",
        how="inner",
        validate="many_to_one",
    )
    known = pd.to_datetime(merged["net_return_known_date"], errors="coerce")
    touch_known = pd.to_datetime(merged["sellable_window_target_touch_known_date"], errors="coerce")
    cutoff = pd.to_datetime(merged["label_known_strictly_before"])
    return merged.loc[
        merged.net_return.notna()
        & merged.sellable_window_target_touch.notna()
        & known.lt(cutoff)
        & touch_known.lt(cutoff)
    ].copy()
