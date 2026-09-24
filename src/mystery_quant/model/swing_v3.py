"""Date-balanced ridge regression for the fixed two-night V3 reference return."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.factors.swing_v3_features import MODEL_COLUMNS

_MARKET = ("market_return_5d", "market_breadth_ma20")
_TARGET = "target_net_h2_reference"


@dataclass(frozen=True)
class V3RidgeModel:
    """Fixed-order ridge coefficients and fit-only market normalization."""

    coefficients: tuple[float, ...]
    market_mean: tuple[float, float]
    market_std: tuple[float, float]
    fit_dates: int
    fit_rows: int
    condition_number: float
    samples_per_date: tuple[tuple[str, int], ...]
    mean_squared_residual: float

    def predict(self, frame: pd.DataFrame) -> NDArray[np.float64]:
        """Score only explicitly registered inputs, never a future target column."""
        data = frame.loc[:, list(MODEL_COLUMNS)].to_numpy(dtype=np.float64, copy=True)
        data[:, 10:12] = (data[:, 10:12] - self.market_mean) / self.market_std
        result: NDArray[np.float64] = np.column_stack((np.ones(len(data)), data)) @ np.asarray(
            self.coefficients
        )
        return result


def fit_v3_ridge(
    days: Callable[[], Iterable[pd.DataFrame]],
    *,
    alpha: float = 0.01,
    next_segment_start: str,
) -> V3RidgeModel:
    """Fit one date-equal absolute-return regression with an unpenalized intercept.

    The callable can stream monthly sidecars twice, without retaining a market
    matrix. Market transform parameters use all fit dates with valid T evidence,
    independently of future label completeness.
    """
    if not np.isfinite(alpha) or alpha <= 0:
        raise ValueError("ridge alpha must be positive and finite")
    market_dates: list[NDArray[np.float64]] = []
    for frame in days():
        eligible = frame.loc[
            frame["universe_status"].eq("eligible") & frame["feature_status"].eq("available")
        ]
        if eligible.empty:
            continue
        market = eligible.loc[:, list(_MARKET)].iloc[0].to_numpy(dtype=np.float64)
        if np.isfinite(market).all():
            market_dates.append(market)
    if not market_dates:
        raise ValueError("fit window has no valid market dates")
    matrix = np.stack(market_dates)
    mean = matrix.mean(axis=0)
    std = matrix.std(axis=0)
    std[std == 0] = 1.0
    gram = np.zeros((15, 15), dtype=np.float64)
    response = np.zeros(15, dtype=np.float64)
    date_count = row_count = 0
    per_date: list[tuple[str, int]] = []
    for frame in days():
        target = pd.to_numeric(frame[_TARGET], errors="coerce")
        eligible = (
            frame["universe_status"].eq("eligible")
            & frame["feature_status"].eq("available")
            & frame["entry_status"].eq("entered")
            & frame["fixed_h2_status"].eq("complete")
            & frame["target_available_date_h2"].lt(next_segment_start)
            & np.isfinite(target)
        )
        if not eligible.any():
            continue
        features = frame.loc[eligible, list(MODEL_COLUMNS)].to_numpy(dtype=np.float64, copy=True)
        features[:, 10:12] = (features[:, 10:12] - mean) / std
        y = target.loc[eligible].to_numpy(dtype=np.float64)
        if not np.isfinite(features).all():
            raise ValueError("registered model features must be finite")
        design = np.column_stack((np.ones(len(features)), features))
        gram += design.T @ design / len(features)
        response += design.T @ y / len(features)
        date_count += 1
        row_count += len(features)
        per_date.append((str(frame["signal_date"].iloc[0]), len(features)))
    if date_count == 0:
        raise ValueError("fit window has no mature training targets")
    gram /= date_count
    response /= date_count
    penalty = np.diag([0.0, *([alpha] * 14)])
    regularized = gram + penalty
    condition = float(np.linalg.cond(regularized))
    if not np.isfinite(condition) or condition > 1e12:
        raise ValueError("ridge system is ill-conditioned")
    coefficients = np.linalg.solve(regularized, response)
    squared_residual = 0.0
    for frame in days():
        target = pd.to_numeric(frame[_TARGET], errors="coerce")
        eligible = (
            frame["universe_status"].eq("eligible")
            & frame["feature_status"].eq("available")
            & frame["entry_status"].eq("entered")
            & frame["fixed_h2_status"].eq("complete")
            & frame["target_available_date_h2"].lt(next_segment_start)
            & np.isfinite(target)
        )
        if not eligible.any():
            continue
        features = frame.loc[eligible, list(MODEL_COLUMNS)].to_numpy(dtype=np.float64, copy=True)
        features[:, 10:12] = (features[:, 10:12] - mean) / std
        predictions = np.column_stack((np.ones(len(features)), features)) @ coefficients
        squared_residual += float(
            np.mean((target.loc[eligible].to_numpy(dtype=float) - predictions) ** 2)
        )
    return V3RidgeModel(
        coefficients=tuple(float(value) for value in coefficients),
        market_mean=(float(mean[0]), float(mean[1])),
        market_std=(float(std[0]), float(std[1])),
        fit_dates=date_count,
        fit_rows=row_count,
        condition_number=condition,
        samples_per_date=tuple(per_date),
        mean_squared_residual=squared_residual / date_count,
    )


def calibrate_v3_bias(
    days: Iterable[pd.DataFrame], model: V3RidgeModel, *, top_k: int = 5
) -> tuple[float | None, int, int]:
    """Estimate only the dated mean residual of known TopK normal executions."""
    per_date: list[float] = []
    entries = 0
    for frame in days:
        eligible = frame.loc[
            frame["universe_status"].eq("eligible") & frame["feature_status"].eq("available")
        ].copy()
        if eligible.empty:
            continue
        eligible["prediction"] = model.predict(eligible)
        selected = eligible.sort_values(
            ["prediction", "ts_code"], ascending=[False, True], kind="mergesort"
        ).head(top_k)
        target = pd.to_numeric(selected[_TARGET], errors="coerce")
        known = (
            selected["entry_status"].eq("entered")
            & selected["fixed_h2_status"].eq("complete")
            & np.isfinite(target)
        )
        if known.any():
            entries += int(known.sum())
            per_date.append(float((target.loc[known] - selected.loc[known, "prediction"]).mean()))
    if not per_date:
        return None, 0, 0
    return float(np.mean(per_date)), entries, len(per_date)
