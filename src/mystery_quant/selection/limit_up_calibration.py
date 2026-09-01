"""Chronological Platt sigmoid calibration for threshold decisions."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray


@dataclass(frozen=True)
class PlattCalibrator:
    """Two-parameter sigmoid mapping from model score to calibrated probability."""

    slope: float = 1.0
    intercept: float = 0.0
    fitted: bool = False

    def transform(self, scores: NDArray[np.float64]) -> NDArray[np.float64]:
        """Map raw scores to bounded probabilities."""
        logits = np.clip(self.slope * scores + self.intercept, -35.0, 35.0)
        return 1.0 / (1.0 + np.exp(-logits))

    def as_dict(self) -> dict[str, float | bool]:
        return {"slope": self.slope, "intercept": self.intercept, "fitted": self.fitted}


def fit_platt_calibrator(scores: NDArray[np.float64], labels: NDArray[np.int8]) -> PlattCalibrator:
    """Fit a regularized sigmoid using only the supplied chronological calibration rows."""
    known = np.isfinite(scores) & np.isin(labels, (0, 1))
    x = scores[known]
    y = labels[known].astype(np.float64)
    if x.size < 20 or np.unique(y).size < 2:
        return PlattCalibrator()
    slope = 0.0
    intercept = float(np.log(np.mean(y) / (1.0 - np.mean(y))))
    for _ in range(50):
        logits = np.clip(slope * x + intercept, -35.0, 35.0)
        probability = 1.0 / (1.0 + np.exp(-logits))
        weight = probability * (1.0 - probability)
        gradient = np.array([np.sum((probability - y) * x) + 1e-3 * slope, np.sum(probability - y)])
        hessian = np.array(
            [
                [np.sum(weight * x * x) + 1e-3, np.sum(weight * x)],
                [np.sum(weight * x), np.sum(weight)],
            ]
        )
        try:
            update = np.linalg.solve(hessian, gradient)
        except np.linalg.LinAlgError:
            break
        slope -= float(update[0])
        intercept -= float(update[1])
        if float(np.max(np.abs(update))) < 1e-7:
            break
    return PlattCalibrator(float(slope), float(intercept), True)


def calibrator_from_dict(payload: object) -> PlattCalibrator:
    """Read optional persisted calibration metadata without rejecting old artifacts."""
    if not isinstance(payload, dict):
        return PlattCalibrator()
    try:
        return PlattCalibrator(
            float(payload["slope"]), float(payload["intercept"]), bool(payload.get("fitted", False))
        )
    except (KeyError, TypeError, ValueError):
        return PlattCalibrator()
