"""Validation, calibration, and candidate rules for swing pair models."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.model.swing_backend import SwingPairModel


@dataclass(frozen=True)
class PlattCalibration:
    """Monotone probability and return calibration fitted on frozen evidence."""

    probability_a: float
    probability_b: float
    return_delta: float
    trade_count: int
    signal_date_count: int
    resolved_return_mean: float | None
    resolved_return_q10: float | None
    calibration_value_lower_bound: float | None
    status: str
    calibration_value_lower_bound_q10: float | None = None
    classification_signal_date_count: int = 0
    return_signal_date_count: int = 0
    classification_count: int = 0
    known_entry_count: int = 0
    unknown_entry_count: int = 0
    unresolved_return_count: int = 0

    def probability(self, raw_probability: NDArray[Any]) -> NDArray[Any]:
        """Apply the non-decreasing Platt transform."""
        clipped = np.clip(raw_probability, 1e-6, 1 - 1e-6)
        logits = np.log(clipped / (1 - clipped))
        return _sigmoid(self.probability_a * logits + self.probability_b)

    def expected_return(self, raw_return: NDArray[Any]) -> NDArray[Any]:
        """Apply the fitted return intercept correction."""
        return raw_return + self.return_delta

    def as_dict(self) -> dict[str, object]:
        """Return JSON-compatible calibration metadata."""
        return {
            "probability_a": self.probability_a,
            "probability_b": self.probability_b,
            "return_delta": self.return_delta,
            "trade_count": self.trade_count,
            "signal_date_count": self.signal_date_count,
            "resolved_return_mean": self.resolved_return_mean,
            "resolved_return_q10": self.resolved_return_q10,
            "calibration_value_lower_bound": self.calibration_value_lower_bound,
            "calibration_value_lower_bound_q10": self.calibration_value_lower_bound_q10,
            "classification_signal_date_count": self.classification_signal_date_count,
            "return_signal_date_count": self.return_signal_date_count,
            "status": self.status,
            "classification_count": self.classification_count,
            "known_entry_count": self.known_entry_count,
            "unknown_entry_count": self.unknown_entry_count,
            "unresolved_return_count": self.unresolved_return_count,
        }


def fit_swing_calibration(
    raw_probability: Iterable[float],
    success: Iterable[int],
    raw_return: Iterable[float],
    resolved_return: Iterable[float],
    signal_dates: Iterable[object],
    *,
    min_trades: int = 200,
    min_signal_dates: int = 40,
    min_sell_commission_cents: int = 500,
    entry_total_cost_cents: Iterable[float] | None = None,
    entry_known: Iterable[bool] | None = None,
) -> PlattCalibration:
    """Fit fixed calibration and report conservative unresolved-return evidence."""
    probabilities = _numeric_array(raw_probability)
    targets = _numeric_array(success)
    raw_returns = _numeric_array(raw_return)
    resolved = _numeric_array(resolved_return)
    dates = tuple(signal_dates)
    if not (len(probabilities) == len(targets) == len(raw_returns) == len(resolved) == len(dates)):
        raise ValueError("calibration inputs must have equal lengths")
    known_entries: NDArray[Any]
    if entry_known is None:
        known_entries = np.ones(len(raw_returns), dtype=bool)
    else:
        known_entries = (
            pd.Series(tuple(entry_known), dtype="boolean").fillna(False).to_numpy(dtype=bool)
        )
        if len(known_entries) != len(raw_returns):
            raise ValueError("entry_known must have the same length as calibration inputs")
    finite_raw_returns = np.isfinite(raw_returns) & known_entries
    finite_class = np.isfinite(probabilities) & np.isfinite(targets) & known_entries
    finite_returns = finite_raw_returns & np.isfinite(resolved)
    classification_count = int(finite_class.sum())
    trade_count = int(finite_returns.sum())
    known_entry_count = int(known_entries.sum())
    unknown_entry_count = int((~known_entries).sum())
    unresolved_return_count = int((finite_raw_returns & ~np.isfinite(resolved)).sum())
    classification_signal_date_count = len(
        {dates[index] for index in range(len(dates)) if finite_class[index]}
    )
    return_signal_date_count = len(
        {dates[index] for index in range(len(dates)) if finite_returns[index]}
    )
    signal_date_count = min(classification_signal_date_count, return_signal_date_count)
    costs = _cost_array(entry_total_cost_cents, len(raw_returns))
    floors = -1.0 - min_sell_commission_cents / costs
    value_mask = finite_raw_returns
    conservative_values = np.where(np.isfinite(resolved), resolved, floors)[value_mask]
    value_dates = tuple(dates[index] for index in np.flatnonzero(value_mask))
    resolved_values = resolved[finite_returns]
    resolved_dates = tuple(dates[index] for index in np.flatnonzero(finite_returns))
    conservative_mean = _date_balanced_mean(conservative_values, value_dates)
    conservative_q10 = _date_balanced_quantile(conservative_values, value_dates, 0.1)
    resolved_mean = _date_balanced_mean(resolved_values, resolved_dates)
    if (
        classification_count < min_trades
        or trade_count < min_trades
        or signal_date_count < min_signal_dates
    ):
        return PlattCalibration(
            1.0,
            0.0,
            0.0,
            trade_count,
            signal_date_count,
            resolved_mean,
            conservative_q10,
            None,
            "insufficient_calibration_evidence",
            calibration_value_lower_bound_q10=conservative_q10,
            classification_signal_date_count=classification_signal_date_count,
            return_signal_date_count=return_signal_date_count,
            classification_count=classification_count,
            known_entry_count=known_entry_count,
            unknown_entry_count=unknown_entry_count,
            unresolved_return_count=unresolved_return_count,
        )
    if len(np.unique(targets[finite_class])) < 2:
        return PlattCalibration(
            1.0,
            0.0,
            0.0,
            trade_count,
            signal_date_count,
            resolved_mean,
            conservative_q10,
            None,
            "calibration_rejected_single_class",
            calibration_value_lower_bound_q10=conservative_q10,
            classification_signal_date_count=classification_signal_date_count,
            return_signal_date_count=return_signal_date_count,
            classification_count=classification_count,
            known_entry_count=known_entry_count,
            unknown_entry_count=unknown_entry_count,
            unresolved_return_count=unresolved_return_count,
        )
    class_weights = _date_balanced_weights(dates, finite_class)
    a, b, converged = _fit_platt(
        probabilities[finite_class],
        targets[finite_class],
        class_weights,
    )
    if not converged:
        return PlattCalibration(
            1.0,
            0.0,
            0.0,
            trade_count,
            signal_date_count,
            resolved_mean,
            conservative_q10,
            None,
            "calibration_rejected_non_converged",
            calibration_value_lower_bound_q10=conservative_q10,
            classification_signal_date_count=classification_signal_date_count,
            return_signal_date_count=return_signal_date_count,
            classification_count=classification_count,
            known_entry_count=known_entry_count,
            unknown_entry_count=unknown_entry_count,
            unresolved_return_count=unresolved_return_count,
        )
    return_weights = _date_balanced_weights(dates, finite_returns)
    delta = float(
        np.average(
            resolved[finite_returns] - raw_returns[finite_returns],
            weights=return_weights,
        )
    )
    lower_bound = conservative_mean
    mean_value = conservative_mean
    q10 = conservative_q10
    status = (
        "calibration_supported"
        if lower_bound is not None and mean_value is not None and mean_value > 0
        else "calibration_rejected"
    )
    return PlattCalibration(
        a,
        b,
        delta,
        trade_count,
        signal_date_count,
        mean_value,
        q10,
        lower_bound,
        status,
        calibration_value_lower_bound_q10=q10,
        classification_signal_date_count=classification_signal_date_count,
        return_signal_date_count=return_signal_date_count,
        classification_count=classification_count,
        known_entry_count=known_entry_count,
        unknown_entry_count=unknown_entry_count,
        unresolved_return_count=unresolved_return_count,
    )


def select_model_candidates(
    features: pd.DataFrame,
    model: SwingPairModel,
    calibration: PlattCalibration,
    *,
    probability_min: float = 0.58,
    expected_return_min: float = 0.003,
    max_candidates: int = 5,
    breadth_min: float = 0.35,
    daily_market_return_min: float = -0.02,
) -> pd.DataFrame:
    """Return only the fixed Top5 candidates passing calibrated thresholds."""
    if max_candidates <= 0:
        raise ValueError("max_candidates must be positive")
    data = features.copy()
    probabilities, returns = model.predict(data)
    data["_raw_probability"] = probabilities
    data["_raw_return"] = returns
    data["p_success_h3_given_entry"] = calibration.probability(probabilities)
    data["mu_net_resolved_cal"] = calibration.expected_return(returns)
    data["calibration_value_lower_bound"] = calibration.calibration_value_lower_bound
    data["calibration_value_lower_bound_q10"] = calibration.calibration_value_lower_bound_q10
    data["calibration_trade_count"] = calibration.trade_count
    data["calibration_signal_days"] = calibration.signal_date_count
    gate = (
        data.get("eligibility_status", pd.Series(False, index=data.index)).eq("eligible")
        & data.get("market_breadth_ma20", pd.Series(np.nan, index=data.index)).ge(breadth_min)
        & data.get("market_return_1d", pd.Series(np.nan, index=data.index)).ge(
            daily_market_return_min
        )
    )
    data["model_gate_passed"] = gate.fillna(False)
    raw = data.loc[gate.fillna(False)].copy()
    if raw.empty or calibration.status != "calibration_supported":
        return _empty_candidates(data)
    raw = raw.sort_values(
        ["signal_date", "_raw_return", "_raw_probability", "ts_code"],
        ascending=[True, False, False, True],
        kind="mergesort",
    )
    raw["rank"] = raw.groupby("signal_date", sort=False).cumcount() + 1
    raw = raw.loc[
        raw["rank"].le(max_candidates)
        & raw["p_success_h3_given_entry"].ge(probability_min)
        & raw["mu_net_resolved_cal"].ge(expected_return_min)
    ].copy()
    raw["selector_id"] = "model_pair_v2"
    raw["score"] = raw["mu_net_resolved_cal"]
    return raw.loc[
        :,
        [
            "signal_date",
            "ts_code",
            "rank",
            "selector_id",
            "score",
            "p_success_h3_given_entry",
            "mu_net_resolved_cal",
            "calibration_value_lower_bound",
            "calibration_value_lower_bound_q10",
            "calibration_trade_count",
            "calibration_signal_days",
        ],
    ].reset_index(drop=True)


def fixed_training_windows(
    signal_dates: Iterable[object],
    *,
    train_sessions: int = 756,
    early_stop_sessions: int = 60,
    calibration_sessions: int = 126,
    evaluation_sessions: int = 60,
    minimum_gap_sessions: int = 4,
) -> dict[str, tuple[object, ...]]:
    """Return the non-overlapping F/E/C/O date windows for one prediction point."""
    dates = tuple(sorted({value for value in signal_dates if isinstance(value, date)}))
    minimum = (
        train_sessions
        + early_stop_sessions
        + calibration_sessions
        + evaluation_sessions
        + 3 * minimum_gap_sessions
    )
    if len(dates) < minimum:
        return {"fit": (), "early_stop": (), "calibration": (), "evaluation": ()}
    end = len(dates)
    evaluation = dates[end - evaluation_sessions : end]
    calibration_end = end - evaluation_sessions - minimum_gap_sessions
    calibration_start = calibration_end - calibration_sessions
    calibration = dates[calibration_start:calibration_end]
    early_end = calibration_start - minimum_gap_sessions
    early_start = early_end - early_stop_sessions
    early_stop = dates[early_start:early_end]
    fit_end = early_start - minimum_gap_sessions
    fit = dates[max(0, fit_end - train_sessions) : fit_end]
    return {
        "fit": fit,
        "early_stop": early_stop,
        "calibration": calibration,
        "evaluation": evaluation,
    }


def _fit_platt(
    probabilities: NDArray[Any],
    targets: NDArray[Any],
    weights: NDArray[Any],
) -> tuple[float, float, bool]:
    clipped = np.clip(probabilities, 1e-6, 1 - 1e-6)
    logits = np.log(clipped / (1 - clipped))
    design = np.column_stack([logits, np.ones(len(logits))])
    beta = np.array([1.0, 0.0], dtype="float64")
    for _ in range(100):
        predicted = _sigmoid(design @ beta)
        gradient = design.T @ (weights * (predicted - targets)) + np.array(
            [0.001 * (beta[0] - 1), 0.001 * beta[1]]
        )
        projected_gradient = gradient.copy()
        if beta[0] == 0.0 and gradient[0] >= 0.0:
            projected_gradient[0] = 0.0
        if float(np.linalg.norm(projected_gradient, ord=np.inf)) <= 1e-7:
            return float(beta[0]), float(beta[1]), True
        curvature = predicted * (1.0 - predicted)
        hessian = design.T @ (weights[:, None] * curvature[:, None] * design) + np.diag(
            [0.001, 0.001]
        )
        try:
            if beta[0] == 0.0 and gradient[0] >= 0.0:
                step = np.array([0.0, gradient[1] / hessian[1, 1]])
            else:
                step = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:
            return float(beta[0]), float(beta[1]), False
        current_loss = _platt_loss(beta, design, targets, weights)
        for scale in (0.5**index for index in range(40)):
            candidate = beta - scale * step
            candidate[0] = max(0.0, candidate[0])
            candidate_loss = _platt_loss(candidate, design, targets, weights)
            if candidate_loss <= current_loss and candidate_loss <= current_loss + 1e-4 * float(
                gradient @ (candidate - beta)
            ):
                beta = candidate
                break
        else:
            return float(beta[0]), float(beta[1]), False
    return float(beta[0]), float(beta[1]), False


def _platt_loss(
    beta: NDArray[Any],
    design: NDArray[Any],
    targets: NDArray[Any],
    weights: NDArray[Any],
) -> float:
    linear = design @ beta
    return float(
        np.sum(weights * (np.logaddexp(0.0, linear) - targets * linear))
        + 0.0005 * ((beta[0] - 1.0) ** 2 + beta[1] ** 2)
    )


def _cost_array(values: Iterable[float] | None, length: int) -> NDArray[Any]:
    if values is None:
        return np.full(length, 1_000_000.0, dtype="float64")
    costs = _numeric_array(values)
    if len(costs) != length:
        return np.full(length, 1_000_000.0, dtype="float64")
    return np.where(np.isfinite(costs) & (costs > 0), costs, 1_000_000.0)


def _empty_candidates(frame: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        columns=[
            "signal_date",
            "ts_code",
            "rank",
            "selector_id",
            "score",
            "p_success_h3_given_entry",
            "mu_net_resolved_cal",
            "calibration_value_lower_bound",
            "calibration_value_lower_bound_q10",
            "calibration_trade_count",
            "calibration_signal_days",
        ]
    )


def _numeric_array(values: Iterable[object]) -> NDArray[Any]:
    """Convert nullable pandas values to finite float arrays without guessing labels."""
    return cast(
        NDArray[Any],
        pd.to_numeric(pd.Series(tuple(values)), errors="coerce").to_numpy(
            dtype="float64", na_value=np.nan
        ),
    )


def _date_balanced_weights(dates: tuple[object, ...], mask: NDArray[Any]) -> NDArray[Any]:
    """Give each observed signal date equal total weight before fitting."""
    selected_dates = [dates[index] for index, included in enumerate(mask) if included]
    if not selected_dates:
        return np.empty(0, dtype="float64")
    counts: dict[object, int] = {}
    for value in selected_dates:
        counts[value] = counts.get(value, 0) + 1
    values = np.asarray(
        [1.0 / counts[value] for value in selected_dates],
        dtype="float64",
    )
    return cast(NDArray[Any], values / values.mean())


def _date_balanced_mean(values: NDArray[Any], dates: tuple[object, ...]) -> float | None:
    if not len(values):
        return None
    weights = _date_balanced_weights(
        dates,
        np.ones(len(values), dtype=bool),
    )
    return float(np.average(values, weights=weights))


def _date_balanced_quantile(
    values: NDArray[Any],
    dates: tuple[object, ...],
    quantile: float,
) -> float | None:
    if not len(values):
        return None
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be in [0, 1]")
    weights = _date_balanced_weights(dates, np.ones(len(values), dtype=bool))
    order = np.argsort(values, kind="mergesort")
    ordered_values = values[order]
    ordered_weights = weights[order]
    threshold = quantile * float(ordered_weights.sum())
    index = int(np.searchsorted(np.cumsum(ordered_weights), threshold, side="left"))
    return float(ordered_values[min(index, len(ordered_values) - 1)])


def _sigmoid(values: NDArray[Any]) -> NDArray[Any]:
    return cast(NDArray[Any], 1.0 / (1.0 + np.exp(-np.clip(values, -40.0, 40.0))))


__all__ = [
    "PlattCalibration",
    "fit_swing_calibration",
    "fixed_training_windows",
    "select_model_candidates",
]
