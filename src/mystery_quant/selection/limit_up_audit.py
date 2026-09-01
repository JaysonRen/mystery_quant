"""Read-only comparable Top3 audit for a persisted LightGBM model."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray
from tqdm.auto import tqdm  # type: ignore[import-untyped]  # tqdm has no bundled stubs.

from mystery_quant.selection.limit_up_calibration import PlattCalibrator, calibrator_from_dict
from mystery_quant.selection.limit_up_dataset import DATASET_CONTRACT_REVISION
from mystery_quant.selection.limit_up_model import _predict_scores
from mystery_quant.selection.limit_up_portfolio import (
    STAGGERED_SLOTS,
    ExecutionCosts,
    ExecutionMode,
    PortfolioMetrics,
    simulate_portfolio,
)
from mystery_quant.selection.limit_up_split import (
    ModelSplit,
    codes_as_text,
    prepare_history_splits,
    read_history_state,
)


@dataclass(frozen=True)
class AuditConfig:
    """Inputs for a read-only final-window model audit."""

    history_path: Path
    model_path: Path
    model_meta_path: Path
    output_dir: Path
    train_end: date
    valid_end: date
    weekly_valid_days: int
    max_positions: int
    account_capital_cny: float
    costs: ExecutionCosts
    random_samples: int = 100
    split: ModelSplit | None = None
    model_kind: str = "formal"
    execution_mode: ExecutionMode = STAGGERED_SLOTS
    show_progress: bool = False


@dataclass(frozen=True)
class AuditResult:
    """Locations and selected comparable outcomes from one audit."""

    output_dir: Path
    fixed_top3: PortfolioMetrics
    threshold_top3: PortfolioMetrics
    permutation_terminal_equity_p05: float
    permutation_terminal_equity_p50: float
    permutation_terminal_equity_p95: float
    threshold_passed: bool


def audit_limit_up_model(config: AuditConfig) -> AuditResult:
    """Audit fixed, thresholded, random, and all-cash policies on the final test only."""
    if config.random_samples <= 0:
        raise ValueError("random_samples must be positive")
    if not config.model_path.is_file():
        raise FileNotFoundError(f"model artifact not found: {config.model_path}")
    if config.model_kind not in {"formal", "candidate", "walk_forward"}:
        raise ValueError("model_kind must be formal, candidate, or walk_forward")
    meta = _read_model_meta(config.model_meta_path)
    _validate_model_contract(meta, config.history_path, config.execution_mode)
    test_split = config.split
    if test_split is None:
        splits = prepare_history_splits(
            config.history_path,
            cache_dir=config.output_dir / "cache",
            mode="research",
            train_end=config.train_end,
            valid_end=config.valid_end,
            weekly_valid_days=config.weekly_valid_days,
            show_progress=False,
        )
        test_split = splits.test
    if test_split is None or test_split.rows == 0:
        raise ValueError("final test split is empty")
    booster = lgb.Booster(model_file=str(config.model_path))
    frame = _portfolio_frame(booster, test_split, _read_calibrator(config.model_meta_path))
    fixed = simulate_portfolio(
        frame,
        threshold=None,
        max_positions=config.max_positions,
        initial_capital=config.account_capital_cny,
        costs=config.costs,
        execution_mode=config.execution_mode,
    )
    threshold = _read_threshold(config.model_meta_path)
    thresholded = simulate_portfolio(
        frame,
        threshold=threshold,
        max_positions=config.max_positions,
        initial_capital=config.account_capital_cny,
        costs=config.costs,
        execution_mode=config.execution_mode,
    )
    fixed_random_metrics = _uniform_random_metrics(frame, config, threshold=None)
    threshold_random_metrics = _permutation_metrics(frame, config, threshold)
    destination = config.output_dir / datetime.now().strftime("%Y%m%dT%H%M%S")
    destination.mkdir(parents=True, exist_ok=False)
    all_cash = PortfolioMetrics(None, config.account_capital_cny, 0, 0, 0, 0, 1)
    rows = [
        {"strategy": "fixed_top3", **fixed.as_dict()},
        {"strategy": "threshold_top3", **thresholded.as_dict()},
        {"strategy": "all_cash", **all_cash.as_dict()},
    ]
    rows.extend(
        {"strategy": f"random_top3_{index + 1}", **metric.as_dict()}
        for index, metric in enumerate(fixed_random_metrics)
    )
    rows.extend(
        {"strategy": f"permuted_threshold_{index + 1}", **metric.as_dict()}
        for index, metric in enumerate(threshold_random_metrics)
    )
    pd.DataFrame(rows).to_csv(destination / "portfolio_audit.csv", index=False)
    terminal_values = np.asarray(
        [metric.terminal_equity for metric in fixed_random_metrics], dtype=np.float64
    )
    permutation_values = np.asarray(
        [metric.terminal_equity for metric in threshold_random_metrics], dtype=np.float64
    )
    threshold_interval = _excess_interval(
        thresholded, permutation_values, config.account_capital_cny
    )
    threshold_passed = (
        thresholded.trade_count >= 60
        and thresholded.terminal_equity > config.account_capital_cny
        and threshold_interval["p05"] > 0.0
    )
    summary = {
        "model_kind": config.model_kind,
        "model_path": str(config.model_path),
        "model_meta_path": str(config.model_meta_path),
        "dataset_contract_revision": DATASET_CONTRACT_REVISION,
        "schema_fingerprint": meta["schema_fingerprint"],
        "test_window": _date_bounds(test_split),
        "execution_config": _execution_config(config),
        "random_samples": config.random_samples,
        "fixed_top3": fixed.as_dict(),
        "threshold_top3": thresholded.as_dict(),
        "all_cash": all_cash.as_dict(),
        "random_terminal_equity": {
            "p05": float(np.quantile(terminal_values, 0.05)),
            "p50": float(np.quantile(terminal_values, 0.50)),
            "p95": float(np.quantile(terminal_values, 0.95)),
        },
        "fixed_excess_return_interval": _excess_interval(
            fixed, terminal_values, config.account_capital_cny
        ),
        "threshold_permutation_terminal_equity": _quantiles(permutation_values),
        "threshold_permutation_excess_return_interval": threshold_interval,
        "threshold_random_baseline_passed": threshold_passed,
    }
    (destination / "audit_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return AuditResult(
        destination,
        fixed,
        thresholded,
        float(np.quantile(permutation_values, 0.05)),
        float(np.quantile(permutation_values, 0.50)),
        float(np.quantile(permutation_values, 0.95)),
        threshold_passed,
    )


def _read_model_meta(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(f"model metadata not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("model metadata must be a JSON object")
    return payload


def _validate_model_contract(
    meta: dict[str, object], history_path: Path, execution_mode: ExecutionMode
) -> None:
    if meta.get("dataset_contract_revision") != DATASET_CONTRACT_REVISION:
        raise ValueError("model dataset contract revision does not match current dataset")
    state = read_history_state(history_path)
    fingerprint = meta.get("schema_fingerprint")
    if not isinstance(fingerprint, str) or (state and not fingerprint):
        raise ValueError("model metadata missing schema fingerprint")
    state_fingerprint = state.get("schema_fingerprint")
    if state_fingerprint is not None and state_fingerprint != fingerprint:
        raise ValueError("model schema fingerprint does not match history dataset")
    state_revision = state.get("contract_revision")
    if state_revision is not None and state_revision != DATASET_CONTRACT_REVISION:
        raise ValueError("history dataset contract revision does not match current code")
    if meta.get("model_execution_mode") != execution_mode:
        raise ValueError("model execution mode does not match current configuration")


def _execution_config(config: AuditConfig) -> dict[str, float | int | str]:
    return {
        "execution_mode": config.execution_mode,
        "max_positions": config.max_positions,
        "account_capital_cny": config.account_capital_cny,
        "buy_commission_rate": config.costs.buy_commission_rate,
        "sell_commission_rate": config.costs.sell_commission_rate,
        "min_commission_cny": config.costs.min_commission_cny,
        "sell_stamp_tax_rate": config.costs.sell_stamp_tax_rate,
        "transfer_fee_rate": config.costs.transfer_fee_rate,
    }


def _portfolio_frame(
    booster: lgb.Booster, split: ModelSplit, calibrator: PlattCalibrator
) -> pd.DataFrame:
    if (
        split.entry_prices is None
        or split.entry_dates is None
        or split.exit_prices is None
        or split.exit_dates is None
    ):
        raise ValueError("dataset contract does not contain executable price fields")
    return pd.DataFrame(
        {
            "signal_date": split.signal_dates.astype("datetime64[D]"),
            "ts_code": codes_as_text(split.ts_codes),
            "probability": calibrator.transform(_predict_scores(booster, split.features)),
            "entry_date": split.entry_dates.astype("datetime64[D]"),
            "entry_price": split.entry_prices,
            "exit_price": split.exit_prices,
            "exit_date": split.exit_dates.astype("datetime64[D]"),
        }
    )


def _uniform_random_metrics(
    frame: pd.DataFrame,
    config: AuditConfig,
    threshold: float | None,
) -> tuple[PortfolioMetrics, ...]:
    metrics: list[PortfolioMetrics] = []
    progress = tqdm(
        total=config.random_samples,
        desc="Auditing random Top3",
        unit="sample",
        disable=not config.show_progress,
    )
    try:
        for seed in range(config.random_samples):
            randomized = frame.copy()
            randomized["probability"] = np.random.default_rng(seed).random(len(randomized.index))
            metrics.append(
                simulate_portfolio(
                    randomized,
                    threshold=threshold,
                    max_positions=config.max_positions,
                    initial_capital=config.account_capital_cny,
                    costs=config.costs,
                    execution_mode=config.execution_mode,
                )
            )
            progress.update(1)
    finally:
        progress.close()
    return tuple(metrics)


def _permutation_metrics(
    frame: pd.DataFrame,
    config: AuditConfig,
    threshold: float | None,
) -> tuple[PortfolioMetrics, ...]:
    metrics: list[PortfolioMetrics] = []
    progress = tqdm(
        total=config.random_samples,
        desc="Auditing score permutations",
        unit="sample",
        disable=not config.show_progress,
    )
    try:
        for seed in range(config.random_samples):
            generator = np.random.default_rng(seed)
            randomized = frame.copy()
            groups = randomized.groupby("signal_date", sort=False)["probability"]
            randomized["probability"] = groups.transform(_permuted_scores, generator=generator)
            metrics.append(
                simulate_portfolio(
                    randomized,
                    threshold=threshold,
                    max_positions=config.max_positions,
                    initial_capital=config.account_capital_cny,
                    costs=config.costs,
                    execution_mode=config.execution_mode,
                )
            )
            progress.update(1)
    finally:
        progress.close()
    return tuple(metrics)


def _quantiles(values: NDArray[np.float64]) -> dict[str, float]:
    return {
        "p05": float(np.quantile(values, 0.05)),
        "p50": float(np.quantile(values, 0.50)),
        "p95": float(np.quantile(values, 0.95)),
    }


def _read_threshold(path: Path) -> float | None:
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    value = payload.get("action_probability_threshold") if isinstance(payload, dict) else None
    return float(value) if isinstance(value, int | float) else None


def _read_calibrator(path: Path) -> PlattCalibrator:
    if not path.is_file():
        return calibrator_from_dict(None)
    payload = json.loads(path.read_text(encoding="utf-8"))
    value = payload.get("score_calibration") if isinstance(payload, dict) else None
    return calibrator_from_dict(value)


def _permuted_scores(value: pd.Series, *, generator: np.random.Generator) -> NDArray[np.float64]:
    return generator.permutation(value.to_numpy(dtype=np.float64))


def _date_bounds(split: ModelSplit) -> dict[str, str | None]:
    start, end = split.date_bounds()
    return {
        "start": None if start is None else start.isoformat(),
        "end": None if end is None else end.isoformat(),
    }


def _excess_interval(
    metrics: PortfolioMetrics,
    baseline_terminal_values: NDArray[np.float64],
    capital: float,
) -> dict[str, float]:
    differences = (metrics.terminal_equity - baseline_terminal_values) / capital
    return {
        "p05": float(np.quantile(differences, 0.05)),
        "p50": float(np.quantile(differences, 0.50)),
        "p95": float(np.quantile(differences, 0.95)),
    }
