"""Expanding-window annual model training and comparable audit orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from tqdm.auto import tqdm  # type: ignore[import-untyped]  # tqdm has no bundled stubs.

from mystery_quant.selection.limit_up_audit import AuditConfig, audit_limit_up_model
from mystery_quant.selection.limit_up_model import TrainConfig, train_limit_up_model
from mystery_quant.selection.limit_up_split import (
    PreparedSplits,
    load_packed_history,
    prepare_annual_walk_forward_splits,
)

WALK_FORWARD_START_YEAR = 2021
WALK_FORWARD_END_YEAR = 2026
WALK_FORWARD_PHASE_DAYS = 20


@dataclass(frozen=True)
class WalkForwardConfig:
    """Inputs for one explicit full-data annual walk-forward audit."""

    train_config: TrainConfig
    random_samples: int


@dataclass(frozen=True)
class WalkForwardResult:
    """Persisted aggregate outcome for the annual walk-forward audit."""

    output_dir: Path
    passed: bool
    completed_windows: int
    total_trade_count: int


def walk_forward_limit_up_model(config: WalkForwardConfig) -> WalkForwardResult:
    """Train and audit expanding annual candidate models without formal promotion."""
    if not config.train_config.full:
        raise ValueError("walk-forward requires full training")
    if config.train_config.quick or config.train_config.weekly:
        raise ValueError("walk-forward does not support quick or weekly training")
    if config.random_samples <= 0:
        raise ValueError("random_samples must be positive")
    run_dir = _new_run_dir(config.train_config.output_dir / "walk_forward")
    packed = load_packed_history(
        config.train_config.history_path,
        cache_dir=run_dir / "cache",
        show_progress=True,
    )
    windows: list[dict[str, object]] = []
    progress = tqdm(
        total=WALK_FORWARD_END_YEAR - WALK_FORWARD_START_YEAR + 1,
        desc="Walk-forward years",
        unit="year",
    )
    try:
        for target_year in range(WALK_FORWARD_START_YEAR, WALK_FORWARD_END_YEAR + 1):
            splits = prepare_annual_walk_forward_splits(
                packed, target_year, phase_days=WALK_FORWARD_PHASE_DAYS
            )
            year_dir = run_dir / str(target_year)
            if _is_incomplete_window(splits):
                windows.append(_skipped_window(target_year, splits))
                progress.update(1)
                continue
            result = train_limit_up_model(
                replace(
                    config.train_config,
                    output_dir=year_dir,
                    prepared_splits=splits,
                    show_progress=True,
                )
            )
            audit = audit_limit_up_model(
                AuditConfig(
                    history_path=config.train_config.history_path,
                    model_path=result.model_path,
                    model_meta_path=result.meta_path,
                    output_dir=year_dir / "audits",
                    train_end=config.train_config.train_end,
                    valid_end=config.train_config.valid_end,
                    weekly_valid_days=config.train_config.weekly_valid_days,
                    max_positions=config.train_config.max_positions,
                    account_capital_cny=config.train_config.account_capital_cny,
                    costs=config.train_config.execution_costs,
                    random_samples=config.random_samples,
                    split=splits.test,
                    model_kind="walk_forward",
                    execution_mode=config.train_config.execution_mode,
                    show_progress=True,
                )
            )
            summary_path = audit.output_dir / "audit_summary.json"
            audit_summary = _read_json(summary_path)
            windows.append(
                {
                    "year": target_year,
                    "status": "completed",
                    "model_path": str(result.model_path),
                    "audit_summary_path": str(summary_path),
                    "threshold_top3": audit_summary["threshold_top3"],
                    "threshold_random_baseline_passed": audit.threshold_passed,
                    "test_window": audit_summary["test_window"],
                }
            )
            progress.update(1)
    finally:
        progress.close()
    aggregate = _aggregate_windows(windows, config.train_config.account_capital_cny)
    payload = {
        "created_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "phase_days": WALK_FORWARD_PHASE_DAYS,
        "random_samples": config.random_samples,
        "windows": windows,
        **aggregate,
    }
    summary_path = run_dir / "walk_forward_summary.json"
    summary_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return WalkForwardResult(
        run_dir,
        _required_bool(aggregate, "walk_forward_passed"),
        _required_int(aggregate, "completed_windows"),
        _required_int(aggregate, "total_trade_count"),
    )


def _new_run_dir(parent: Path) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    for suffix in range(1000):
        timestamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        candidate = parent / (timestamp if suffix == 0 else f"{timestamp}_{suffix}")
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate
    raise OSError("unable to allocate walk-forward output directory")


def _is_incomplete_window(splits: PreparedSplits) -> bool:
    return (
        splits.train.rows == 0
        or splits.valid.rows == 0
        or splits.probability_calibration.rows == 0
        or splits.calibration.rows == 0
        or splits.test is None
        or splits.test.rows == 0
    )


def _skipped_window(target_year: int, splits: PreparedSplits) -> dict[str, object]:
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


def _aggregate_windows(windows: list[dict[str, object]], capital: float) -> dict[str, object]:
    completed = [window for window in windows if window["status"] == "completed"]
    if not completed:
        return _empty_aggregate()
    candidate_factors: list[float] = []
    random_factors: list[NDArray[np.float64]] = []
    median_excess: list[float] = []
    total_trades = 0
    for window in completed:
        summary = _read_json(Path(str(window["audit_summary_path"])))
        threshold = _metric_mapping(summary, "threshold_top3")
        terminal = _required_float(threshold, "terminal_equity")
        candidate_factors.append(terminal / capital)
        total_trades += _required_int(threshold, "trade_count")
        random_terminal = _permuted_terminals(Path(str(window["audit_summary_path"])).parent)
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
        "permutation_compounded_excess_return_interval": _quantiles(paired_excess),
        "walk_forward_passed": passed,
    }


def _empty_aggregate() -> dict[str, object]:
    return {
        "completed_windows": 0,
        "positive_median_excess_windows": 0,
        "total_trade_count": 0,
        "candidate_compounded_terminal_equity": 0.0,
        "permutation_compounded_excess_return_interval": None,
        "walk_forward_passed": False,
    }


def _read_json(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _metric_mapping(payload: dict[str, object], key: str) -> dict[str, object]:
    value = payload.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"walk-forward audit missing {key}")
    return value


def _permuted_terminals(audit_dir: Path) -> NDArray[np.float64]:
    frame = pd.read_csv(audit_dir / "portfolio_audit.csv")
    values = frame.loc[
        frame["strategy"].astype("string").str.startswith("permuted_threshold_"),
        "terminal_equity",
    ].to_numpy(dtype=np.float64)
    if values.size == 0:
        raise ValueError("walk-forward audit has no permutation samples")
    return values


def _quantiles(values: NDArray[np.float64]) -> dict[str, float]:
    return {
        "p05": float(np.quantile(values, 0.05)),
        "p50": float(np.quantile(values, 0.50)),
        "p95": float(np.quantile(values, 0.95)),
    }


def _required_float(payload: dict[str, object], key: str) -> float:
    value = payload.get(key)
    if not isinstance(value, int | float):
        raise ValueError(f"walk-forward audit has invalid {key}")
    return float(value)


def _required_int(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"walk-forward summary has invalid {key}")
    return value


def _required_bool(payload: dict[str, object], key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"walk-forward summary has invalid {key}")
    return value
