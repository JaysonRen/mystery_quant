"""Expanding-window annual model training and comparable audit orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from tqdm.auto import tqdm  # type: ignore[import-untyped]  # tqdm has no bundled stubs.

from mystery_quant.selection.limit_up_audit import AuditConfig, audit_limit_up_model
from mystery_quant.selection.limit_up_model import TrainConfig, train_limit_up_model
from mystery_quant.selection.limit_up_split import (
    load_packed_history,
    prepare_annual_walk_forward_splits,
)
from mystery_quant.selection.limit_up_walk_forward_reporting import (
    aggregate_windows,
    is_incomplete_window,
    read_json,
    required_bool,
    required_int,
    skipped_window,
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
            if is_incomplete_window(splits):
                windows.append(skipped_window(target_year, splits))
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
            audit_summary = read_json(summary_path)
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
    aggregate = aggregate_windows(windows, config.train_config.account_capital_cny)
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
        required_bool(aggregate, "walk_forward_passed"),
        required_int(aggregate, "completed_windows"),
        required_int(aggregate, "total_trade_count"),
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
