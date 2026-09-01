"""Pure report loading and aggregate gates for v1 walk-forward runs."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_split import PreparedSplits


def is_incomplete_window(splits: PreparedSplits) -> bool:
    """Return whether an annual window lacks any required evaluation phase."""
    return (
        splits.train.rows == 0
        or splits.valid.rows == 0
        or splits.probability_calibration.rows == 0
        or splits.calibration.rows == 0
        or splits.test is None
        or splits.test.rows == 0
    )


def skipped_window(target_year: int, splits: PreparedSplits) -> dict[str, object]:
    """Serialize an annual window that cannot be trained safely."""
    return {
        "year": target_year,
        "status": "skipped",
        "reason": "insufficient chronological rows for full annual phases",
        "train_rows": splits.train.rows,
        "valid_rows": splits.valid.rows,
        "probability_calibration_rows": splits.probability_calibration.rows,
        "calibration_rows": splits.calibration.rows,
        "test_rows": 0 if splits.test is None else splits.test.rows,
    }


def aggregate_windows(windows: list[dict[str, object]], capital: float) -> dict[str, object]:
    """Aggregate completed audits and apply the existing walk-forward gate."""
    completed = [window for window in windows if window["status"] == "completed"]
    if not completed:
        return empty_aggregate()
    candidate_factors: list[float] = []
    random_factors: list[NDArray[np.float64]] = []
    median_excess: list[float] = []
    total_trades = 0
    for window in completed:
        summary = read_json(Path(str(window["audit_summary_path"])))
        threshold = metric_mapping(summary, "threshold_top3")
        terminal = required_float(threshold, "terminal_equity")
        candidate_factors.append(terminal / capital)
        total_trades += required_int(threshold, "trade_count")
        random_terminal = permuted_terminals(Path(str(window["audit_summary_path"])).parent)
        random_factors.append(random_terminal / capital)
        median_excess.append(float(np.median((terminal - random_terminal) / capital)))
    sample_count = min(values.size for values in random_factors)
    candidate_terminal = capital * float(np.prod(candidate_factors))
    random_terminal = capital * np.prod(
        np.vstack([values[:sample_count] for values in random_factors]), axis=0
    )
    paired_excess = (candidate_terminal - random_terminal) / capital
    positive_windows = sum(value > 0.0 for value in median_excess)
    passed = (
        positive_windows >= 4
        and total_trades >= 120
        and float(np.quantile(paired_excess, 0.05)) > 0.0
        and candidate_terminal > capital
    )
    return {
        "completed_windows": len(completed),
        "positive_median_excess_windows": positive_windows,
        "total_trade_count": total_trades,
        "candidate_compounded_terminal_equity": candidate_terminal,
        "permutation_compounded_excess_return_interval": quantiles(paired_excess),
        "walk_forward_passed": passed,
    }


def empty_aggregate() -> dict[str, object]:
    """Return the safe failed result for a run with no completed windows."""
    return {
        "completed_windows": 0,
        "positive_median_excess_windows": 0,
        "total_trade_count": 0,
        "candidate_compounded_terminal_equity": 0.0,
        "permutation_compounded_excess_return_interval": None,
        "walk_forward_passed": False,
    }


def read_json(path: Path) -> dict[str, object]:
    """Read one JSON object used by the walk-forward report."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def metric_mapping(payload: dict[str, object], key: str) -> dict[str, object]:
    """Read one nested metric object with a descriptive error."""
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"walk-forward audit missing {key}")
    return value


def permuted_terminals(audit_dir: Path) -> NDArray[np.float64]:
    """Load all saved threshold-permutation terminal equities."""
    frame = pd.read_csv(audit_dir / "portfolio_audit.csv")
    values = frame.loc[
        frame["strategy"].astype("string").str.startswith("permuted_threshold_"),
        "terminal_equity",
    ].to_numpy(dtype=np.float64)
    if values.size == 0:
        raise ValueError("walk-forward audit has no permutation samples")
    return values


def quantiles(values: NDArray[np.float64]) -> dict[str, float]:
    """Return the report's p05/p50/p95 quantiles."""
    return {
        "p05": float(np.quantile(values, 0.05)),
        "p50": float(np.quantile(values, 0.50)),
        "p95": float(np.quantile(values, 0.95)),
    }


def required_float(payload: dict[str, object], key: str) -> float:
    """Read a finite numeric report field as a float."""
    value = payload.get(key)
    if not isinstance(value, int | float):
        raise ValueError(f"walk-forward audit has invalid {key}")
    return float(value)


def required_int(payload: dict[str, object], key: str) -> int:
    """Read an integer report field without accepting booleans."""
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"walk-forward summary has invalid {key}")
    return value


def required_bool(payload: dict[str, object], key: str) -> bool:
    """Read a boolean report field."""
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"walk-forward summary has invalid {key}")
    return value
