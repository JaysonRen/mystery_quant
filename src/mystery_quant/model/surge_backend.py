"""Fixed LightGBM ablations for the offline surge peer study."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mystery_quant.factors.surge_features import MODEL_COLUMNS, Revision

_lightgbm: Any = None
try:
    import lightgbm as _lightgbm
except ImportError:  # pragma: no cover - declared project dependency.
    _lightgbm = None

lightgbm: Any = _lightgbm

PARAMETERS: dict[str, object] = {
    "objective": "regression",
    "learning_rate": 0.03,
    "num_leaves": 7,
    "max_depth": 3,
    "min_data_in_leaf": 200,
    "max_bin": 63,
    "lambda_l2": 20,
    "seed": 20260926,
    "num_threads": 4,
    "verbosity": -1,
    "deterministic": True,
    "force_col_wise": True,
}
NUM_BOOST_ROUND = 120
RECIPES = ("own_and_market", "own_market_and_peers")
TRAIN_END = date(2023, 9, 22)
CALIBRATION_START = date(2023, 10, 1)
CALIBRATION_END = date(2023, 12, 22)
TEST_START = date(2024, 1, 1)
TEST_END = date(2024, 3, 29)
PREDICTION_COLUMNS = (
    "recipe",
    "split",
    "signal_date",
    "ts_code",
    "raw_prediction",
    "calibration_delta",
    "score",
    "rank",
    "positive_selected",
)


@dataclass(frozen=True)
class SurgeModelSplit:
    """Complete observed market calendar used for fixed date sampling."""

    calendar: tuple[date, ...]

    def __post_init__(self) -> None:
        if tuple(sorted(set(self.calendar))) != self.calendar:
            raise ValueError("surge model calendar must be ordered and unique")


@dataclass(frozen=True)
class SurgeModelContract:
    """Calculation identity declared by the feature artifact producer."""

    revision: Revision

    def __post_init__(self) -> None:
        if self.revision not in ("literal", "calculation_revision"):
            raise ValueError("unsupported surge model revision")


@dataclass(frozen=True)
class SurgeAblationResult:
    """Frozen candidate predictions and per-recipe calibration evidence."""

    predictions: pd.DataFrame
    calibration: pd.DataFrame
    evaluation: pd.DataFrame


EVALUATION_COLUMNS = (
    "recipe",
    "rank_group",
    "policy",
    "signals",
    "resolved_count",
    "unresolved_count",
    "mean_net_return",
)


def _read_inputs(
    features_csv: Path, events_csv: Path, split: SurgeModelSplit, contract: SurgeModelContract
) -> tuple[pd.DataFrame, pd.DataFrame]:
    features = pd.read_csv(features_csv, dtype={"ts_code": str})
    events = pd.read_csv(events_csv, dtype={"ts_code": str})
    required_features = {
        "signal_date",
        "ts_code",
        "eligibility_status",
        "calculation_revision",
        *MODEL_COLUMNS,
    }
    if not required_features.issubset(features.columns):
        raise ValueError("surge feature columns are incomplete")
    if tuple(features.columns[-len(MODEL_COLUMNS) :]) != MODEL_COLUMNS:
        raise ValueError("surge model feature order differs from the fixed contract")
    required_events = {
        "signal_date",
        "ts_code",
        "calculation_revision",
        "cost_scenario",
        "exit_status",
        "exit_date",
        "net_return",
    }
    if not required_events.issubset(events.columns):
        raise ValueError("surge event columns are incomplete")
    if not features.empty and set(features["calculation_revision"]) != {contract.revision}:
        raise ValueError("feature artifact and model revisions differ")
    for frame in (features, events):
        for field in ("signal_date", "exit_date"):
            if field in frame:
                parsed = pd.to_datetime(frame[field], format="%Y-%m-%d", errors="coerce")
                if parsed.isna().sum() != frame[field].isna().sum():
                    raise ValueError(f"surge {field} contains an invalid date")
                frame[field] = parsed.dt.date
        if frame["signal_date"].isna().any():
            raise ValueError("surge signal date is invalid")
    if features.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("duplicate surge feature key")
    if events.duplicated(["signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate surge event key")
    if not set(events["cost_scenario"]).issubset({"10bp", "25bp"}):
        raise ValueError("unsupported surge cost scenario")
    if not events.empty and set(events["calculation_revision"]) != {contract.revision}:
        raise ValueError("feature contract and event revisions differ")
    if not set(features["signal_date"]).issubset(split.calendar):
        raise ValueError("feature signal date is absent from the market calendar")
    if not set(events["signal_date"]).issubset(split.calendar):
        raise ValueError("event signal date is absent from the market calendar")
    events = events.loc[events["cost_scenario"].eq("25bp")].copy()
    events["net_return"] = pd.to_numeric(events["net_return"], errors="coerce")
    events.loc[~np.isfinite(events["net_return"]), "net_return"] = np.nan
    resolved = events["exit_status"].eq("resolved_proxy")
    if (resolved & (events["exit_date"].isna() | events["net_return"].isna())).any():
        raise ValueError("resolved surge event lacks a mature 25bp label")
    if events.loc[resolved, "exit_date"].le(events.loc[resolved, "signal_date"]).any():
        raise ValueError("resolved surge event ends before its signal can mature")
    if events.loc[~resolved, "net_return"].notna().any():
        raise ValueError("unresolved surge event must not contain a return")
    calendar_positions = {day: index for index, day in enumerate(split.calendar)}
    resolved_events = events.loc[resolved]
    signal_positions = resolved_events["signal_date"].map(calendar_positions)
    exit_positions = resolved_events["exit_date"].map(calendar_positions)
    if exit_positions.isna().any() or not exit_positions.sub(signal_positions).between(1, 4).all():
        raise ValueError("resolved surge event falls outside the four-session label window")
    for field in MODEL_COLUMNS:
        values = pd.to_numeric(features[field], errors="coerce")
        features[field] = values.where(np.isfinite(values))
    return features, events


def _frozen_predictions(
    model: Any, candidates: pd.DataFrame, columns: tuple[str, ...], recipe: str, name: str
) -> pd.DataFrame:
    if candidates.empty:
        return pd.DataFrame(columns=list(PREDICTION_COLUMNS))
    matrix = candidates.loc[:, list(columns)].to_numpy(dtype=np.float32)
    predictions = np.asarray(model.predict(matrix), dtype=float)
    if predictions.shape != (len(candidates),) or not np.isfinite(predictions).all():
        raise ValueError("surge model predictions must be finite and row-aligned")
    ranked = candidates.loc[:, ["signal_date", "ts_code"]].copy()
    ranked["raw_prediction"] = predictions
    ranked = ranked.sort_values(
        ["signal_date", "raw_prediction", "ts_code"],
        ascending=[True, False, True],
        kind="stable",
    ).reset_index(drop=True)
    ranked["rank"] = ranked.groupby("signal_date", sort=False).cumcount() + 1
    ranked.insert(0, "recipe", recipe)
    ranked.insert(1, "split", name)
    ranked["calibration_delta"] = np.nan
    ranked["score"] = np.nan
    ranked["positive_selected"] = pd.NA
    return ranked.loc[:, list(PREDICTION_COLUMNS)]


def fit_surge_ablation(
    features_csv: Path,
    events_csv: Path,
    split: SurgeModelSplit,
    contract: SurgeModelContract,
) -> SurgeAblationResult:
    """Fit only the two frozen recipes and calibrate their 25bp proxy predictions.

    Args:
        features_csv: Derived feature CSV with the 25 fixed model columns last.
        events_csv: Derived scenario event CSV; only 25bp labels are consumed.
        split: Complete observed calendar, including dates without candidates.
        contract: Feature artifact calculation identity, checked against events.

    Returns:
        Frozen calibration/test ranks and per-recipe sample counts and status.

    Raises:
        ValueError: Input identity, column order, keys, or label maturity is invalid.
    """
    features, events = _read_inputs(features_csv, events_csv, split, contract)
    eligible = (
        features.loc[features["eligibility_status"].eq("eligible")]
        .sort_values(["signal_date", "ts_code"])
        .copy()
    )
    known = eligible.merge(
        events[["signal_date", "ts_code", "exit_status", "exit_date", "net_return"]],
        on=["signal_date", "ts_code"],
        how="left",
        validate="one_to_one",
    )
    year_sessions = [day for day in split.calendar if day.year == 2023]
    sampled = {day for index, day in enumerate(year_sessions) if index % 5 == 0 and day < TRAIN_END}
    training = known.loc[
        known["signal_date"].isin(sampled) & known["exit_status"].eq("resolved_proxy")
    ].copy()
    calibration = eligible.loc[
        eligible["signal_date"].between(CALIBRATION_START, CALIBRATION_END)
    ].copy()
    testing = eligible.loc[eligible["signal_date"].between(TEST_START, TEST_END)].copy()
    if training["exit_date"].ge(CALIBRATION_START).any():
        raise ValueError("surge training label crosses the calibration boundary")
    cal_events = events.loc[
        events["signal_date"].between(CALIBRATION_START, CALIBRATION_END)
        & events["exit_status"].eq("resolved_proxy")
    ]
    if cal_events["exit_date"].ge(TEST_START).any():
        raise ValueError("surge calibration label crosses the test boundary")
    train_dates = tuple(sorted(training["signal_date"].unique()))
    weights = np.zeros(len(training), dtype=float)
    if not training.empty:
        counts = training.groupby("signal_date")["ts_code"].transform("size")
        weights[:] = (1 / counts).to_numpy(dtype=float)
        weights /= weights.mean()

    rows: list[dict[str, object]] = []
    predictions: list[pd.DataFrame] = []
    for recipe, width in zip(RECIPES, (17, 25), strict=True):
        columns = MODEL_COLUMNS[:width]
        record: dict[str, object] = {
            "recipe": recipe,
            "calculation_revision": contract.revision,
            "status": "insufficient_evidence",
            "reason": "training_empty",
            "parameters": PARAMETERS.copy(),
            "num_boost_round": NUM_BOOST_ROUND,
            "feature_columns": list(columns),
            "training_dates": [day.isoformat() for day in train_dates],
            "training_rows": len(training),
            "calibration_candidates": len(calibration),
            "calibration_dates": calibration["signal_date"].nunique(),
            "calibration_top5": 0,
            "calibration_resolved_top5": 0,
            "calibration_resolved_dates": 0,
            "test_candidates": len(testing),
            "test_dates": testing["signal_date"].nunique(),
            "calibration_delta": np.nan,
        }
        if training.empty:
            rows.append(record)
            continue
        if lightgbm is None:
            raise RuntimeError("LightGBM is unavailable")
        dataset = lightgbm.Dataset(
            training.loc[:, list(columns)].to_numpy(dtype=np.float32),
            label=training["net_return"].to_numpy(dtype=float),
            weight=weights,
            feature_name=list(columns),
        )
        model = lightgbm.train(PARAMETERS.copy(), dataset, num_boost_round=NUM_BOOST_ROUND)
        cal_ranked = _frozen_predictions(model, calibration, columns, recipe, "calibration")
        top5 = cal_ranked.loc[cal_ranked["rank"].le(5)].merge(
            events[["signal_date", "ts_code", "exit_status", "exit_date", "net_return"]],
            on=["signal_date", "ts_code"],
            how="left",
            validate="one_to_one",
        )
        resolved = top5.loc[top5["exit_status"].eq("resolved_proxy")].copy()
        record["calibration_top5"] = len(top5)
        record["calibration_resolved_top5"] = len(resolved)
        record["calibration_resolved_dates"] = resolved["signal_date"].nunique()
        if resolved.empty:
            record["reason"] = "calibration_top5_unresolved"
            predictions.append(cal_ranked)
            rows.append(record)
            continue
        delta = float((resolved["net_return"] - resolved["raw_prediction"]).mean())
        record["status"] = "calibrated"
        record["reason"] = ""
        record["calibration_delta"] = delta
        test_ranked = _frozen_predictions(model, testing, columns, recipe, "test")
        for ranked in (cal_ranked, test_ranked):
            ranked["calibration_delta"] = delta
            ranked["score"] = ranked["raw_prediction"] + delta
            ranked["positive_selected"] = ranked["score"].gt(0)
            predictions.append(ranked)
        rows.append(record)
    combined = (
        pd.concat(predictions, ignore_index=True)
        if predictions
        else pd.DataFrame(columns=list(PREDICTION_COLUMNS))
    )
    test_rows = combined.loc[combined["split"].eq("test")].merge(
        events[["signal_date", "ts_code", "exit_status", "net_return"]],
        on=["signal_date", "ts_code"],
        how="left",
        validate="many_to_one",
    )
    evaluation = []
    for recipe in RECIPES:
        recipe_rows = test_rows.loc[test_rows["recipe"].eq(recipe)]
        for rank_group, maximum in (("Top1", 1), ("Top5", 5)):
            frozen = recipe_rows.loc[recipe_rows["rank"].le(maximum)]
            for policy, mask in (
                ("ungated_ranking", pd.Series(True, index=frozen.index)),
                ("calibrated_positive", frozen["positive_selected"].eq(True)),
            ):
                selected = frozen.loc[mask]
                resolved_returns = selected.loc[
                    selected["exit_status"].eq("resolved_proxy") & selected["net_return"].notna(),
                    "net_return",
                ]
                evaluation.append(
                    (
                        recipe,
                        rank_group,
                        policy,
                        len(selected),
                        len(resolved_returns),
                        len(selected) - len(resolved_returns),
                        float(resolved_returns.mean()) if len(resolved_returns) else np.nan,
                    )
                )
    return SurgeAblationResult(
        combined, pd.DataFrame(rows), pd.DataFrame(evaluation, columns=list(EVALUATION_COLUMNS))
    )
