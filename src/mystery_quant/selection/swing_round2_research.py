"""Fixed-parameter round2 account research.

This module is deliberately separate from the historical v1 report writer. It
uses the same typed account and event boundaries, but owns the round2 output
namespace and the predeclared rule/model comparison set.
"""

from __future__ import annotations

import csv
import json
import math
import os
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator, Mapping
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Final, Generic, Literal, TypeVar, cast

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.backtest.context import AccountLimits, CandidateIntent, CloseEvent, OpenEvent
from mystery_quant.backtest.engine import run_account
from mystery_quant.backtest.metrics import account_metrics
from mystery_quant.backtest.report import build_account_report
from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.model.swing_backend import load_swing_pair
from mystery_quant.model.swing_validation import (
    PlattCalibration,
    select_model_candidates,
)
from mystery_quant.model.swing_workflow import model_available_date
from mystery_quant.selection.swing_contract import (
    swing_round2_contract_hash,
    swing_semantic_hashes,
)
from mystery_quant.selection.swing_events import SwingEvents, build_swing_events
from mystery_quant.selection.swing_reporting import (
    AccountEvidence,
    build_research_evaluation,
    build_round2_research_evaluation,
    capture_account_evidence,
)
from mystery_quant.strategies.swing import (
    RANDOM_CONTROL_SELECTOR_ID,
    RULE_SELECTOR_ID,
    select_random_control,
    select_random_controls_for_date,
    select_swing_candidates,
)
from mystery_quant.strategies.swing_policy import EntryPolicy, ExitPolicy, FeeSchedule
from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    AdaptiveChunkSizer,
    available_memory_bytes,
    iter_csv_chunks,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

if TYPE_CHECKING:
    from mystery_quant.selection.swing_workflow import SwingResearchResult

_TRIAL_COLUMNS = (
    "trial_id",
    "selector_id",
    "seed",
    "status",
    "candidate_count",
    "filled_order_count",
    "reason",
)
_CANDIDATE_COLUMNS = (
    "trial_id",
    "selector_id",
    "seed",
    "signal_date",
    "ts_code",
    "rank",
    "score",
)
_FUNNEL_COLUMNS = (
    "trial_id",
    "signal_date",
    "raw_signal_rows",
    "selector_pass_rows",
    "top5_intents",
    "next_open_enterable_intents",
    "next_open_unknown_intents",
    "budget_admitted_entries",
    "filled_entries",
    "completed_exits",
    "pending_known_blocked",
    "pending_unknown_execution",
)
_ORDER_COLUMNS = (
    "trial_id",
    "order_id",
    "ts_code",
    "side",
    "signal_date",
    "decision_date",
    "scheduled_execution_date",
    "actual_execution_date",
    "quantity",
    "status",
    "reason_code",
    "price_cents",
    "attempt_count",
    "blocked_attempts",
)
_FILL_COLUMNS = (
    "trial_id",
    "order_id",
    "execution_date",
    "ts_code",
    "side",
    "quantity",
    "economic_quantity",
    "price_cents",
    "notional_cents",
    "fees",
    "cash_delta_cents",
    "corporate_action_proxy",
)
_TRADE_COLUMNS = (
    "trial_id",
    "ts_code",
    "signal_date",
    "entry_date",
    "exit_date",
    "quantity",
    "entry_price_cents",
    "exit_price_cents",
    "entry_cost_cents",
    "exit_proceeds_cents",
    "net_return",
    "holding_nights",
    "entry_fees_cents",
    "exit_fees_cents",
    "corporate_action_proxy",
)
_CENSORING_COLUMNS = (
    "trial_id",
    "open_position_count",
    "stale_position_count",
    "unvalued_position_count",
    "blocked_order_count",
    "unknown_order_count",
    "delayed_exit_count",
)
_NAV_COLUMNS = (
    "trial_id",
    "session_date",
    "cash_cents",
    "nav_cents",
    "known_position_value_cents",
    "gross_exposure_cents",
    "open_position_count",
    "stale_position_count",
    "unvalued_position_count",
    "stress_nav_cents",
    "nav_quality",
)
_RULE_FEATURE_COLUMNS = (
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
    "log_median_amount20",
)
_ROUND2_RULE_SUITE: Final[str] = "round2-rule"
_ROUND2_RULE_START_DATE: Final[date] = date(2017, 1, 3)
_ROUND2_RULE_END_DATE: Final[date] = date(2026, 9, 4)
_ROUND2_RULE_ACCOUNT_END_DATE: Final[date] = date(2026, 9, 10)
_ROUND2_RANDOM_CONTROL_SEEDS: Final[int] = 200
_ROUND2_BOOTSTRAP_SEED: Final[int] = 20260921


def run_swing_round2_research(
    repository: DataRepository,
    settings: Settings,
    *,
    start_date: date,
    end_date: date,
    suite: Literal["model-pair", "round2-rule"] = "model-pair",
    progress_callback: ProgressCallback | None = None,
) -> SwingResearchResult:
    """Replay fixed round2 candidates through continuous accounts."""
    from mystery_quant.selection.swing_workflow import SwingResearchResult

    if suite not in {"model-pair", _ROUND2_RULE_SUITE}:
        raise ValueError("unknown round2 research suite")
    if start_date > end_date:
        raise ValueError("round2 research start date must not exceed end date")
    if suite == _ROUND2_RULE_SUITE and (
        start_date != _ROUND2_RULE_START_DATE or end_date != _ROUND2_RULE_END_DATE
    ):
        raise ValueError("round2-rule research uses the fixed 2017-01-03:2026-09-04 signal range")
    research_settings = settings.swing.research
    if research_settings.random_control_seeds != _ROUND2_RANDOM_CONTROL_SEEDS:
        raise ValueError("round2 research requires exactly 200 random-control seeds")
    if research_settings.bootstrap_samples != 5_000:
        raise ValueError("round2 research requires exactly 5000 bootstrap samples")
    logger.info("swing-round2-research loading generation for {}:{}", start_date, end_date)
    root, generation, state = _load_generation(settings)
    calendar = _read_calendar(generation / "calendar.csv")
    if start_date not in calendar or end_date not in calendar:
        raise ValueError("round2 research range is not present in the dataset calendar")
    latest = _date_value(state.get("completed_signal_date"))
    if latest is None or end_date > latest:
        raise ValueError("round2 research range exceeds the dataset")
    account_end_date = (
        _ROUND2_RULE_ACCOUNT_END_DATE if suite == _ROUND2_RULE_SUITE else calendar[-1]
    )
    if account_end_date not in calendar or account_end_date < end_date:
        raise ValueError("round2 research account calendar does not cover its fixed end date")
    # 信号区间与账户区间分开：末个信号的延期退出需要消费其后的已知会话。
    research_calendar = calendar[calendar.index(start_date) : calendar.index(account_end_date) + 1]
    signal_calendar = calendar[calendar.index(start_date) : calendar.index(end_date) + 1]
    progress_task = f"swing-research-{suite}"
    if suite == _ROUND2_RULE_SUITE:
        trials, rule, feature_rows, signal_date_count = _load_round2_rule_trials(
            generation / "features.csv",
            settings,
            signal_calendar,
            progress_callback=progress_callback,
            task=progress_task,
        )
        logger.info(
            "swing-round2-research dataset streamed generation={} rows={} signal_dates={}",
            state.get("generation_id"),
            feature_rows,
            signal_date_count,
        )
    else:
        features = _read_frame(generation / "features.csv")
        selected_features = features.loc[
            features["signal_date"].between(start_date, end_date)
        ].copy()
        feature_rows = len(selected_features.index)
        signal_date_count = int(selected_features["signal_date"].nunique())
        logger.info(
            "swing-round2-research dataset loaded generation={} rows={} signal_dates={}",
            state.get("generation_id"),
            feature_rows,
            signal_date_count,
        )
        rule = select_swing_candidates(
            selected_features,
            max_candidates=settings.swing.entry.pool_size,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
        )
        trials = {"rule": (RULE_SELECTOR_ID, None, rule)}
    if suite == "model-pair":
        for name, recipe in (("linear", "linear_pair_v2"), ("tree", "lgbm_pair_v2")):
            logger.info("swing-round2-research loading model candidates recipe={}", recipe)
            generation_id = state.get("generation_id")
            source_snapshot_id = state.get("source_snapshot_id")
            model_frame = _load_model_candidates(
                root,
                selected_features,
                settings,
                recipe,
                generation_id=generation_id if isinstance(generation_id, str) else None,
                source_snapshot_id=(
                    source_snapshot_id if isinstance(source_snapshot_id, str) else None
                ),
            )
            if model_frame is not None:
                trials[name] = ("model_pair_v2", None, model_frame)
    seed_count = _ROUND2_RANDOM_CONTROL_SEEDS
    if suite != _ROUND2_RULE_SUITE:
        base_trials = tuple(trials.items())
        control_total = len(base_trials) * seed_count
        control_completed = 0
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task=progress_task,
                    stage="random-controls",
                    completed=0,
                    total=control_total,
                    unit="seed",
                    detail=f"base_trials={len(base_trials)}",
                )
            )
        for base_name, (_, _, base_frame) in base_trials:
            target_counts = _candidate_counts(base_frame, selected_features)
            for random_seed in range(seed_count):
                random_frame = select_random_control(
                    selected_features,
                    seed=random_seed,
                    pool_size=settings.swing.entry.pool_size,
                    target_counts=target_counts,
                    reference_candidates=base_frame,
                    breadth_min=settings.swing.market_gate.breadth_min,
                    daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
                )
                trials[f"random-{base_name}-{random_seed:03d}"] = (
                    RANDOM_CONTROL_SELECTOR_ID,
                    random_seed,
                    random_frame,
                )
                control_completed += 1
                if progress_callback is not None:
                    progress_callback(
                        ProgressUpdate(
                            task=progress_task,
                            stage="random-controls",
                            completed=control_completed,
                            total=control_total,
                            unit="seed",
                            detail=f"base={base_name} seed={random_seed}",
                        )
                    )

    codes = sorted(
        {
            str(code)
            for _, _, frame in trials.values()
            for code in frame.get("ts_code", pd.Series(dtype="string")).dropna()
        }
    )
    logger.info(
        "swing-round2-research candidates ready rule_rows={} trials={} unique_codes={}",
        len(rule.index),
        len(trials),
        len(codes),
    )
    logger.info(
        "swing-round2-research loading market events range={}:{} codes={}",
        research_calendar[0],
        research_calendar[-1],
        len(codes),
    )
    event_store = _market_events(
        repository,
        settings,
        codes,
        research_calendar,
        progress_callback=progress_callback,
        task=progress_task,
    )
    logger.info(
        "swing-round2-research market event index loaded events={}",
        event_store.event_count,
    )
    open_events = event_store.open_events
    close_events = event_store.close_events
    limits = _account_limits(settings)
    fees = _fee_schedule(settings)
    entry_policy = EntryPolicy(
        gap_min=settings.swing.entry.gap_min,
        gap_max=settings.swing.entry.gap_max,
    )
    exit_policy = ExitPolicy(
        close_stop_return=settings.swing.exit.close_stop_return,
        close_take_return=settings.swing.exit.close_take_return,
        no_progress_after_one_night=settings.swing.exit.no_progress_after_one_night,
        maximum_planned_nights=settings.swing.exit.maximum_planned_nights,
    )
    accounts: dict[str, AccountEvidence] = {}
    stress_accounts: dict[int, dict[str, AccountEvidence]] = {
        impact: {} for impact in settings.swing.cost.stress_impact_bps
    }
    trial_rows: list[dict[str, object]] = []
    censoring_rows: list[dict[str, object]] = []
    candidate_row_count = 0
    artifact_temp_root = event_store.directory / "artifacts"
    artifact_temp_root.mkdir()
    streamed_artifacts = {
        "candidate_intents.csv": _CANDIDATE_COLUMNS,
        "orders.csv": _ORDER_COLUMNS,
        "fills.csv": _FILL_COLUMNS,
        "trades.csv": _TRADE_COLUMNS,
        "nav.csv": _NAV_COLUMNS,
        "funnel_daily.csv": _FUNNEL_COLUMNS,
    }
    artifact_paths = {name: artifact_temp_root / name for name in streamed_artifacts}
    for name, columns in streamed_artifacts.items():
        _write_csv_rows(artifact_paths[name], (), columns)
    generated_at = datetime.now(UTC).isoformat()
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task=progress_task,
                stage="account-replay",
                completed=0,
                total=len(trials),
                unit="trial",
                detail="base and cost-stress accounts",
            )
        )
    for trial_index, (trial_id, (selector_id, seed, frame)) in enumerate(trials.items(), start=1):
        intents = _candidate_intents(frame, selector_id)
        trial_candidate_rows = _candidate_rows(trial_id, selector_id, seed, frame)
        candidate_row_count += len(trial_candidate_rows)
        _write_csv_rows(
            artifact_paths["candidate_intents.csv"],
            trial_candidate_rows,
            _CANDIDATE_COLUMNS,
        )
        del trial_candidate_rows
        account = run_account(
            research_calendar,
            intents,
            open_events,
            close_events,
            limits=limits,
            fees=fees,
            entry_policy=entry_policy,
            exit_policy=exit_policy,
        )
        evidence = capture_account_evidence(account)
        accounts[trial_id] = evidence
        metrics = account_metrics(account).as_dict()
        report = build_account_report(account)
        trial_rows.append(
            {
                "trial_id": trial_id,
                "selector_id": selector_id,
                "seed": seed,
                "status": "completed",
                "candidate_count": len(frame.index),
                "filled_order_count": metrics.get("filled_order_count", 0),
                "reason": "round2_continuous_account_replay",
            }
        )
        _write_csv_rows(artifact_paths["nav.csv"], _nav_rows(trial_id, report), _NAV_COLUMNS)
        _write_csv_rows(
            artifact_paths["orders.csv"],
            _report_rows(trial_id, report, "orders"),
            _ORDER_COLUMNS,
        )
        _write_csv_rows(
            artifact_paths["fills.csv"],
            _report_rows(trial_id, report, "fills"),
            _FILL_COLUMNS,
        )
        _write_csv_rows(
            artifact_paths["trades.csv"],
            _trade_rows(trial_id, report, research_calendar),
            _TRADE_COLUMNS,
        )
        _write_csv_rows(
            artifact_paths["funnel_daily.csv"],
            _funnel_rows(trial_id, frame, report),
            _FUNNEL_COLUMNS,
        )
        censoring_rows.append(
            {
                "trial_id": trial_id,
                "open_position_count": metrics.get("open_position_count", 0),
                "stale_position_count": metrics.get("stale_position_count", 0),
                "unvalued_position_count": metrics.get("unvalued_position_count", 0),
                "blocked_order_count": metrics.get("blocked_order_count", 0),
                "unknown_order_count": metrics.get("unknown_order_count", 0),
                "delayed_exit_count": metrics.get("delayed_exit_count", 0),
            }
        )
        for impact in stress_accounts:
            stress_account = run_account(
                research_calendar,
                intents,
                open_events,
                close_events,
                limits=limits,
                fees=_fee_schedule(settings, impact_bps=impact),
                entry_policy=entry_policy,
                exit_policy=exit_policy,
            )
            stress_accounts[impact][trial_id] = capture_account_evidence(stress_account)
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task=progress_task,
                    stage="account-replay",
                    completed=trial_index,
                    total=len(trials),
                    unit="trial",
                    detail=(
                        f"trial={trial_id} candidates={len(frame.index)} "
                        f"fills={metrics.get('filled_order_count', 0)}"
                    ),
                )
            )
        if trial_index == 1 or trial_index % 25 == 0 or trial_index == len(trials):
            logger.info(
                "swing-round2-research replay progress={}/{} trial={} fills={}",
                trial_index,
                len(trials),
                trial_id,
                metrics.get("filled_order_count", 0),
            )
    event_store.close_connection()

    if suite == _ROUND2_RULE_SUITE:
        primary_accounts = {"rule": accounts["rule"]}
        primary_stress = {
            impact: {"rule": values["rule"]} for impact, values in stress_accounts.items()
        }
        evaluation = build_research_evaluation(
            accounts,
            stress_accounts,
            research_settings,
            bootstrap_seed=_ROUND2_BOOTSTRAP_SEED,
        )
        evaluation["decision"] = {
            "research_passed": "research_supported",
            "research_rejected": "research_rejected",
            "insufficient_evidence": "insufficient_evidence",
        }[cast(str, evaluation["decision"])]
        evaluation["evaluation_kind"] = "round2_m2_fixed_rule_replay"
        evaluation["is_out_of_sample"] = False
    else:
        primary_accounts = {
            name: accounts[name] for name in ("rule", "linear", "tree") if name in accounts
        }
        primary_stress = {
            impact: {
                name: evidence for name, evidence in values.items() if name in primary_accounts
            }
            for impact, values in stress_accounts.items()
        }
        evaluation = build_round2_research_evaluation(
            primary_accounts,
            primary_stress,
            research_settings,
            bootstrap_seed=_ROUND2_BOOTSTRAP_SEED,
        )
        evaluation["evaluation_kind"] = "round2_fixed_account_comparison"
        evaluation["is_out_of_sample"] = False
    logger.info(
        "swing-round2-research evaluated suite={} primary_accounts={}",
        suite,
        len(primary_accounts),
    )
    report_accounts = accounts if suite == _ROUND2_RULE_SUITE else primary_accounts
    report_stress = stress_accounts if suite == _ROUND2_RULE_SUITE else primary_stress
    experiment_id = _experiment_id(swing_round2_contract_hash(settings), suite)
    output_root = root / "research"
    output_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".swing-round2-research-", dir=output_root))
    final_root = output_root / experiment_id
    try:
        _write_csv(staging / "trial_registry.csv", trial_rows, _TRIAL_COLUMNS)
        for name in streamed_artifacts:
            os.replace(artifact_paths[name], staging / name)
        _write_csv(staging / "censoring_report.csv", censoring_rows, _CENSORING_COLUMNS)
        event_store.close()
        manifest = {
            "status": "completed",
            "experiment_id": experiment_id,
            "contract_id": settings.swing.contract_id,
            "contract_hash": swing_round2_contract_hash(settings),
            "dataset_generation_id": state.get("generation_id"),
            "start_date": start_date,
            "end_date": end_date,
            "signal_end_date": end_date,
            "account_end_date": research_calendar[-1],
            "calendar_start": research_calendar[0],
            "calendar_end": research_calendar[-1],
            "calendar_quality": "observed_calendar_only",
            "suite": suite,
            "source_snapshot_id": state.get("source_snapshot_id"),
            "research_decision": evaluation["decision"],
            "research_decision_reasons": evaluation["reasons"],
            "random_control_seed_count": seed_count,
            "generated_at": generated_at,
        }
        _write_json(staging / "manifest.json", manifest)
        _write_json(
            staging / "metrics.json",
            {
                "status": "completed",
                "evaluation_kind": evaluation["evaluation_kind"],
                "evaluation": evaluation,
                "accounts": {name: evidence.metrics for name, evidence in report_accounts.items()},
                "stress_accounts": {
                    str(impact): {name: evidence.metrics for name, evidence in values.items()}
                    for impact, values in report_stress.items()
                },
            },
        )
        (staging / "audit.md").write_text(
            f"# Swing round2 {suite} research\n\n"
            f"decision: `{evaluation['decision']}`\n\n"
            "The research is a retrospective account replay, not out-of-sample evidence. "
            "The registered economic parameters and rule thresholds were not tuned.\n",
            encoding="utf-8",
        )
        final_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final_root)
        _write_json_atomic(
            output_root / "round2_current.json",
            {
                "status": "completed",
                "experiment_id": experiment_id,
                "contract_id": settings.swing.contract_id,
                "contract_hash": swing_round2_contract_hash(settings),
                "research_decision": evaluation["decision"],
                "suite": suite,
                "output_path": str(final_root.relative_to(root)),
                "published_at": datetime.now(UTC).isoformat(),
            },
        )
    except Exception as exc:
        _remove_directory(staging)
        logger.error("swing-round2-research failed error_type={}", type(exc).__name__)
        raise
    logger.info(
        "swing-round2-research completed experiment={} decision={} trials={} candidates={} "
        "output={}",
        experiment_id,
        evaluation["decision"],
        len(trial_rows),
        candidate_row_count,
        final_root,
    )
    return SwingResearchResult(
        "completed",
        experiment_id,
        final_root,
        len(trial_rows),
        candidate_row_count,
        str(evaluation["decision"]),
    )


def _load_round2_rule_trials(
    feature_path: Path,
    settings: Settings,
    calendar: tuple[date, ...],
    *,
    progress_callback: ProgressCallback | None,
    task: str,
) -> tuple[dict[str, tuple[str, int | None, pd.DataFrame]], pd.DataFrame, int, int]:
    """Build the fixed rule and all seeded controls one complete signal day at a time."""
    if not calendar:
        raise ValueError("round2 signal calendar must not be empty")
    memory = settings.memory
    chunk_config = AdaptiveChunkConfig(
        reserve_bytes=memory.reserve_mib * 1024 * 1024,
        target_fraction=memory.target_fraction,
        min_target_bytes=min(memory.min_target_mib, 1) * 1024 * 1024,
        max_target_bytes=memory.max_target_mib * 1024 * 1024,
        min_units=1,
        max_units=memory.max_csv_rows,
        initial_units=min(memory.min_csv_rows, memory.max_csv_rows),
    )
    generators = {seed: np.random.default_rng(seed) for seed in range(_ROUND2_RANDOM_CONTROL_SEEDS)}
    rule_parts: list[pd.DataFrame] = []
    control_parts: dict[int, list[pd.DataFrame]] = {
        seed: [] for seed in range(_ROUND2_RANDOM_CONTROL_SEEDS)
    }
    calendar_positions = {value: index + 1 for index, value in enumerate(calendar)}
    allowed_sessions = set(calendar)
    dates_seen = 0
    rows_seen = 0
    candidate_rows = 0
    progress_interval = 25

    def process_dates(frame: pd.DataFrame) -> None:
        nonlocal dates_seen, rows_seen, candidate_rows
        if frame.empty:
            return
        chunk_rules: list[pd.DataFrame] = []
        chunk_controls: dict[int, list[pd.DataFrame]] = {
            seed: [] for seed in range(_ROUND2_RANDOM_CONTROL_SEEDS)
        }
        for raw_day, day_frame in frame.groupby("signal_date", sort=True):
            signal_date = _date_value(raw_day)
            if signal_date is None or signal_date not in allowed_sessions:
                raise ValueError("round2 feature signal date is outside the generation calendar")
            selected = select_swing_candidates(
                day_frame,
                max_candidates=settings.swing.entry.pool_size,
                breadth_min=settings.swing.market_gate.breadth_min,
                daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
            )
            chunk_rules.append(selected)
            rows_seen += len(day_frame.index)
            candidate_rows += len(selected.index)
            if not selected.empty:
                daily_controls = select_random_controls_for_date(
                    day_frame,
                    generators=generators,
                    target_count=len(selected.index),
                    pool_size=settings.swing.entry.pool_size,
                    breadth_min=settings.swing.market_gate.breadth_min,
                    daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
                )
                for seed, candidates in daily_controls.items():
                    if not candidates.empty:
                        chunk_controls[seed].append(candidates)
            dates_seen += 1
            completed = calendar_positions[signal_date]
            if progress_callback is not None and (
                dates_seen == 1 or dates_seen % progress_interval == 0
            ):
                progress_callback(
                    ProgressUpdate(
                        task=task,
                        stage="random-controls",
                        completed=completed,
                        total=len(calendar),
                        unit="session",
                        detail=f"signal_dates={dates_seen} rows={rows_seen}",
                    )
                )
            if dates_seen == 1 or dates_seen % 100 == 0:
                logger.info(
                    "swing-round2-research feature progress signal_date={} dates={} "
                    "rows={} rule_candidates={}",
                    signal_date,
                    dates_seen,
                    rows_seen,
                    candidate_rows,
                )
        if chunk_rules:
            rule_parts.append(pd.concat(chunk_rules, ignore_index=True))
        for seed, parts in chunk_controls.items():
            if parts:
                control_parts[seed].append(pd.concat(parts, ignore_index=True))

    carry = pd.DataFrame(columns=list(_RULE_FEATURE_COLUMNS))
    dtype = {
        "signal_date": "string",
        "ts_code": "string",
        "eligibility_status": "string",
    }
    for chunk in iter_csv_chunks(
        feature_path,
        usecols=_RULE_FEATURE_COLUMNS,
        dtype=dtype,
        config=chunk_config,
    ):
        chunk["signal_date"] = pd.to_datetime(chunk["signal_date"], errors="coerce").dt.date
        chunk = chunk.loc[chunk["signal_date"].between(calendar[0], calendar[-1])].copy()
        if chunk.empty:
            continue
        combined = pd.concat((carry, chunk), ignore_index=True)
        final_day = combined["signal_date"].iloc[-1]
        complete = combined.loc[combined["signal_date"].ne(final_day)]
        process_dates(complete)
        carry = combined.loc[combined["signal_date"].eq(final_day)].copy()
    process_dates(carry)

    rule = (
        pd.concat(rule_parts, ignore_index=True)
        if rule_parts
        else pd.DataFrame(columns=("signal_date", "ts_code", "rank", "score"))
    )
    trials: dict[str, tuple[str, int | None, pd.DataFrame]] = {
        "rule": (RULE_SELECTOR_ID, None, rule)
    }
    empty_columns = ("signal_date", "ts_code", "rank", "selector_id", "score")
    for seed in range(_ROUND2_RANDOM_CONTROL_SEEDS):
        parts = control_parts[seed]
        candidates = (
            pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=empty_columns)
        )
        trials[f"random-rule-{seed:03d}"] = (RANDOM_CONTROL_SELECTOR_ID, seed, candidates)
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task=task,
                stage="random-controls",
                completed=len(calendar),
                total=len(calendar),
                unit="session",
                detail=f"signal_dates={dates_seen} rows={rows_seen}",
            )
        )
    logger.info(
        "swing-round2-research feature stream completed signal_dates={} rows={} "
        "rule_candidates={} control_candidates={}",
        dates_seen,
        rows_seen,
        candidate_rows,
        sum(len(frame.index) for _, _, frame in trials.values()) - len(rule.index),
    )
    return trials, rule, rows_seen, dates_seen


def _load_generation(settings: Settings) -> tuple[Path, Path, dict[str, object]]:
    root = resolve_project_path(settings.swing.output_root)
    contract_hash = swing_round2_contract_hash(settings)
    pointer = _read_json(root / "datasets" / contract_hash / "current.json")
    if pointer.get("contract_hash") != contract_hash:
        raise ValueError("round2 dataset pointer is incompatible")
    generation_path = pointer.get("generation_path")
    generation_id = pointer.get("generation_id")
    if not isinstance(generation_path, str) or not isinstance(generation_id, str):
        raise ValueError("round2 dataset pointer is incomplete")
    generation = _safe_path(root, generation_path)
    state = _read_json(generation / "state.json")
    if state.get("generation_id") != generation_id or state.get("contract_hash") != contract_hash:
        raise ValueError("round2 dataset state is incompatible")
    return root, generation, state


def _load_model_candidates(
    root: Path,
    features: pd.DataFrame,
    settings: Settings,
    recipe: str,
    *,
    generation_id: str | None,
    source_snapshot_id: str | None,
) -> pd.DataFrame | None:
    candidates = sorted((root / "models" / recipe).glob("*/metadata.json"))
    for metadata_path in reversed(candidates):
        metadata = _read_json(metadata_path)
        if metadata.get("status") != "calibration_supported":
            continue
        if metadata.get("contract_hash") != swing_round2_contract_hash(settings):
            continue
        if generation_id is None or metadata.get("generation_id") != generation_id:
            continue
        semantic_hashes = metadata.get("semantic_hashes")
        if (
            source_snapshot_id is None
            or not isinstance(semantic_hashes, dict)
            or metadata.get("status") != "calibration_supported"
        ):
            continue
        expected_hashes = swing_semantic_hashes(
            settings,
            data_identity={"source_snapshot_id": source_snapshot_id},
        )
        if any(semantic_hashes.get(key) != value for key, value in expected_hashes.items()):
            continue
        available = model_available_date(metadata)
        signal_dates = pd.to_datetime(features["signal_date"], errors="coerce").dt.date
        usable_features = features.loc[signal_dates.ge(available)].copy()
        if usable_features.empty:
            continue
        model_root = metadata_path.parent
        calibration = _read_calibration(model_root / "calibration.json")
        model = load_swing_pair(model_root)
        return select_model_candidates(
            usable_features,
            model,
            calibration,
            probability_min=settings.swing.model.probability_min,
            expected_return_min=settings.swing.model.expected_net_return_min,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
            max_candidates=settings.swing.entry.pool_size,
        )
    return None


def _read_calibration(path: Path) -> PlattCalibration:
    value = _read_json(path)
    return PlattCalibration(
        probability_a=float(cast(float, value["probability_a"])),
        probability_b=float(cast(float, value["probability_b"])),
        return_delta=float(cast(float, value["return_delta"])),
        trade_count=int(cast(int, value["trade_count"])),
        signal_date_count=int(cast(int, value["signal_date_count"])),
        resolved_return_mean=_optional_float(value.get("resolved_return_mean")),
        resolved_return_q10=_optional_float(value.get("resolved_return_q10")),
        calibration_value_lower_bound=_optional_float(value.get("calibration_value_lower_bound")),
        status=str(value["status"]),
        calibration_value_lower_bound_q10=_optional_float(
            value.get("calibration_value_lower_bound_q10")
        ),
        classification_signal_date_count=int(
            cast(
                int,
                value.get("classification_signal_date_count", value.get("signal_date_count", 0)),
            )
        ),
        return_signal_date_count=int(
            cast(int, value.get("return_signal_date_count", value.get("signal_date_count", 0)))
        ),
        classification_count=int(cast(int, value.get("classification_count", 0))),
        known_entry_count=int(cast(int, value.get("known_entry_count", 0))),
        unknown_entry_count=int(cast(int, value.get("unknown_entry_count", 0))),
        unresolved_return_count=int(cast(int, value.get("unresolved_return_count", 0))),
    )


_EventValue = TypeVar("_EventValue", OpenEvent, CloseEvent)


class _SQLiteSessionEvents(Mapping[str, _EventValue], Generic[_EventValue]):
    def __init__(
        self,
        store: _SQLiteEventStore,
        session_date: date,
        *,
        is_opening: bool,
    ) -> None:
        self._store = store
        self._session_date = session_date
        self._is_opening = is_opening
        self._cache: dict[str, _EventValue] = {}

    def __getitem__(self, ts_code: str) -> _EventValue:
        cached = self._cache.get(ts_code)
        if cached is not None:
            return cached
        event = self._store._read_event(self._session_date, ts_code, self._is_opening)
        if event is None:
            raise KeyError(ts_code)
        value = cast(_EventValue, event)
        self._cache[ts_code] = value
        return value

    def __iter__(self) -> Iterator[str]:
        rows = self._store.connection.execute(
            "SELECT ts_code FROM round2_events WHERE session_date = ? ORDER BY ts_code",
            (self._session_date.isoformat(),),
        )
        return (str(row[0]) for row in rows)

    def __len__(self) -> int:
        row = self._store.connection.execute(
            "SELECT COUNT(*) FROM round2_events WHERE session_date = ?",
            (self._session_date.isoformat(),),
        ).fetchone()
        return int(row[0]) if row is not None else 0

    def clear_cache(self) -> None:
        self._cache.clear()


class _SQLiteEventMapping(Mapping[date, Mapping[str, _EventValue]], Generic[_EventValue]):
    _round2_grouped_events = True

    def __init__(self, store: _SQLiteEventStore, calendar: tuple[date, ...], *, is_opening: bool):
        self._store = store
        self._calendar = calendar
        self._dates = frozenset(calendar)
        self._is_opening = is_opening
        self._current_date: date | None = None
        self._current_events: _SQLiteSessionEvents[_EventValue] | None = None

    def __getitem__(self, session_date: date) -> Mapping[str, _EventValue]:
        if session_date not in self._dates:
            raise KeyError(session_date)
        if self._current_date != session_date or self._current_events is None:
            self._current_date = session_date
            self._current_events = _SQLiteSessionEvents(
                self._store,
                session_date,
                is_opening=self._is_opening,
            )
        return self._current_events

    def __iter__(self) -> Iterator[date]:
        return iter(self._calendar)

    def __len__(self) -> int:
        return len(self._calendar)

    def clear_cache(self) -> None:
        self._current_date = None
        self._current_events = None


class _SQLiteEventStore:
    def __init__(self, root: Path, calendar: tuple[date, ...]) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory(
            prefix=".swing-round2-events-",
            dir=root,
        )
        self.directory = Path(self._temporary_directory.name)
        self.connection = sqlite3.connect(self.directory / "events.sqlite3")
        self.connection.execute("PRAGMA journal_mode = OFF")
        self.connection.execute("PRAGMA synchronous = OFF")
        self.connection.execute(
            """
            CREATE TABLE round2_events (
                session_date TEXT NOT NULL,
                ts_code TEXT NOT NULL,
                open_cents INTEGER,
                pre_close_cents INTEGER,
                up_limit_cents INTEGER,
                down_limit_cents INTEGER,
                suspend_type TEXT,
                suspend_timing TEXT,
                risk_status,
                open_evidence_status TEXT NOT NULL,
                risk_status_unknown INTEGER NOT NULL,
                adj_factor TEXT,
                close_cents INTEGER,
                close_evidence_status TEXT NOT NULL,
                PRIMARY KEY (session_date, ts_code)
            ) WITHOUT ROWID
            """
        )
        self.open_events: Mapping[date, Mapping[str, OpenEvent]] = _SQLiteEventMapping(
            self,
            calendar,
            is_opening=True,
        )
        self.close_events: Mapping[date, Mapping[str, CloseEvent]] = _SQLiteEventMapping(
            self,
            calendar,
            is_opening=False,
        )
        self.event_count = 0
        self._connection_closed = False
        self._directory_cleaned = False

    def _read_event(
        self,
        session_date: date,
        ts_code: str,
        is_opening: bool,
    ) -> OpenEvent | CloseEvent | None:
        row = self.connection.execute(
            """
            SELECT open_cents, pre_close_cents, up_limit_cents, down_limit_cents,
                   suspend_type, suspend_timing, risk_status, open_evidence_status,
                   risk_status_unknown, adj_factor, close_cents, close_evidence_status
            FROM round2_events
            WHERE session_date = ? AND ts_code = ?
            """,
            (session_date.isoformat(), ts_code),
        ).fetchone()
        if row is None:
            return None
        if is_opening:
            return OpenEvent(
                session_date=session_date,
                ts_code=ts_code,
                open_cents=row[0],
                pre_close_cents=row[1],
                up_limit_cents=row[2],
                down_limit_cents=row[3],
                suspend_type=row[4],
                suspend_timing=row[5],
                risk_status=row[6],
                evidence_status=str(row[7]),
                risk_status_unknown=bool(row[8]),
                adj_factor=row[9],
            )
        return CloseEvent(
            session_date=session_date,
            ts_code=ts_code,
            close_cents=row[10],
            adj_factor=row[9],
            evidence_status=str(row[11]),
        )

    def insert_events(self, normalized: SwingEvents) -> int:
        rows = (
            (
                session_date.isoformat(),
                ts_code,
                opening.open_cents,
                opening.pre_close_cents,
                opening.up_limit_cents,
                opening.down_limit_cents,
                opening.suspend_type,
                opening.suspend_timing,
                opening.risk_status,
                opening.evidence_status,
                int(opening.risk_status_unknown),
                str(opening.adj_factor) if opening.adj_factor is not None else None,
                closing.close_cents,
                closing.evidence_status,
            )
            for (session_date, ts_code), opening in normalized.openings.items()
            if (closing := normalized.closings.get((session_date, ts_code))) is not None
        )
        cursor = self.connection.executemany(
            """
            INSERT INTO round2_events (
                session_date, ts_code, open_cents, pre_close_cents, up_limit_cents,
                down_limit_cents, suspend_type, suspend_timing, risk_status,
                open_evidence_status, risk_status_unknown, adj_factor, close_cents,
                close_evidence_status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.connection.commit()
        inserted = cursor.rowcount
        return max(inserted, 0)

    def close_connection(self) -> None:
        if not self._connection_closed:
            self.connection.close()
            self._connection_closed = True

    def close(self) -> None:
        self.close_connection()
        if not self._directory_cleaned:
            self._temporary_directory.cleanup()
            self._directory_cleaned = True


def _market_events(
    repository: DataRepository,
    settings: Settings,
    codes: list[str],
    calendar: tuple[date, ...],
    *,
    progress_callback: ProgressCallback | None,
    task: str,
) -> _SQLiteEventStore:
    """Normalize raw market events in memory-sized date windows into a temporary index."""
    root = resolve_project_path(settings.swing.output_root)
    root.mkdir(parents=True, exist_ok=True)
    store = _SQLiteEventStore(root, calendar)
    complete = False
    try:
        if codes and calendar:
            memory = settings.memory
            maximum = max(1, min(memory.max_session_batch, len(calendar)))
            config = AdaptiveChunkConfig(
                reserve_bytes=memory.reserve_mib * 1024 * 1024,
                target_fraction=memory.target_fraction,
                min_target_bytes=min(memory.min_target_mib, 1) * 1024 * 1024,
                max_target_bytes=memory.max_target_mib * 1024 * 1024,
                min_units=1,
                max_units=maximum,
                initial_units=1,
            )
            sizer = AdaptiveChunkSizer(config, initial_bytes_per_unit=8 * 1024 * 1024)
            offset = 0
            batch_number = 0
            while offset < len(calendar):
                units = min(sizer.next_units(), len(calendar) - offset)
                batch_calendar = calendar[offset : offset + units]
                batch_start, batch_end = batch_calendar[0], batch_calendar[-1]
                memory_before = available_memory_bytes()
                frames = {
                    STOCK_DAILY_DATASET: repository.get_raw(
                        STOCK_DAILY_DATASET, batch_start, batch_end
                    ),
                    STOCK_LIMIT_DATASET: repository.get_raw(
                        STOCK_LIMIT_DATASET, batch_start, batch_end
                    ),
                    STOCK_SUSPEND_DATASET: repository.get_raw(
                        STOCK_SUSPEND_DATASET, batch_start, batch_end
                    ),
                    STOCK_ADJ_FACTOR_DATASET: repository.get_raw(
                        STOCK_ADJ_FACTOR_DATASET, batch_start, batch_end
                    ),
                    STOCK_ST_DATASET: repository.get_raw(STOCK_ST_DATASET, batch_start, batch_end),
                }
                st_observations = repository.get_partition_observations(
                    STOCK_ST_DATASET, batch_start, batch_end
                )
                suspend_observations = repository.get_partition_observations(
                    STOCK_SUSPEND_DATASET, batch_start, batch_end
                )
                source_rows = sum(len(frame.index) for frame in frames.values())
                source_bytes = sum(
                    int(frame.memory_usage(index=True, deep=True).sum())
                    for frame in frames.values()
                )
                source_bytes += int(st_observations.memory_usage(index=True, deep=True).sum())
                source_bytes += int(suspend_observations.memory_usage(index=True, deep=True).sum())
                events = build_swing_events(
                    frames[STOCK_DAILY_DATASET],
                    frames[STOCK_LIMIT_DATASET],
                    frames[STOCK_SUSPEND_DATASET],
                    frames[STOCK_ADJ_FACTOR_DATASET],
                    frames[STOCK_ST_DATASET],
                    stock_st_observations=st_observations,
                    stock_suspend_observations=suspend_observations,
                    calendar=batch_calendar,
                    codes=codes,
                )
                batch_events = len(events.openings)
                inserted = store.insert_events(events)
                store.event_count += inserted
                memory_after = available_memory_bytes()
                memory_delta = max(0, memory_before - memory_after)
                estimated_peak_bytes = max(source_bytes * 3, batch_events * 2_048, memory_delta)
                sizer.observe(estimated_peak_bytes, len(batch_calendar))
                offset += len(batch_calendar)
                batch_number += 1
                next_units = min(sizer.next_units(memory_after), len(calendar) - offset)
                if batch_number == 1 or batch_number % 10 == 0 or offset == len(calendar):
                    logger.info(
                        "swing-round2-research event chunk={} range={}:{} sessions={} "
                        "source_rows={} events={} stored={} estimated_mib={} "
                        "available_mib={} next_sessions={}",
                        batch_number,
                        batch_start,
                        batch_end,
                        len(batch_calendar),
                        source_rows,
                        batch_events,
                        inserted,
                        estimated_peak_bytes // (1024 * 1024),
                        memory_after // (1024 * 1024),
                        max(next_units, 0),
                    )
                if progress_callback is not None:
                    progress_callback(
                        ProgressUpdate(
                            task=task,
                            stage="market-events",
                            completed=offset,
                            total=len(calendar),
                            unit="session",
                            detail=(
                                f"range={batch_start}:{batch_end} "
                                f"events={store.event_count} "
                                f"available_mib={memory_after // (1024 * 1024)}"
                            ),
                        )
                    )
                del events, frames, st_observations, suspend_observations
            logger.info(
                "swing-round2-research event index ready sessions={} events={} path={}",
                len(calendar),
                store.event_count,
                store.directory,
            )
        complete = True
        return store
    finally:
        if not complete:
            store.close()


def _account_limits(settings: Settings) -> AccountLimits:
    from mystery_quant.selection.swing_workflow import _account_limits as build_limits

    return build_limits(settings)


def _fee_schedule(settings: Settings, *, impact_bps: int | None = None) -> FeeSchedule:
    value = settings.swing.cost
    return FeeSchedule(
        commission_ppm=value.commission_ppm,
        minimum_commission_cents=value.minimum_commission_cents,
        transfer_ppm=value.transfer_ppm,
        sell_stamp_ppm=value.sell_stamp_ppm,
        impact_bps=value.impact_bps if impact_bps is None else impact_bps,
    )


def _candidate_intents(frame: pd.DataFrame, selector_id: str) -> tuple[CandidateIntent, ...]:
    rows: list[CandidateIntent] = []
    for value in frame.itertuples(index=False):
        signal_date = _date_value(getattr(value, "signal_date", None))
        code = getattr(value, "ts_code", None)
        rank = _optional_int(getattr(value, "rank", None))
        if signal_date is None or not isinstance(code, str) or rank is None:
            continue
        score = _optional_float(getattr(value, "score", None))
        rows.append(CandidateIntent(signal_date, code, rank, selector_id, score))
    return tuple(rows)


def _candidate_rows(
    trial_id: str,
    selector_id: str,
    seed: int | None,
    frame: pd.DataFrame,
) -> list[dict[str, object]]:
    return [
        {
            "trial_id": trial_id,
            "selector_id": selector_id,
            "seed": seed,
            "signal_date": row.signal_date,
            "ts_code": row.ts_code,
            "rank": row.rank,
            "score": getattr(row, "score", None),
        }
        for row in frame.itertuples(index=False)
    ]


def _candidate_counts(candidates: pd.DataFrame, features: pd.DataFrame) -> dict[date, int]:
    dates = {value for value in (_date_value(item) for item in features["signal_date"]) if value}
    counts = {value: 0 for value in dates}
    if not candidates.empty:
        grouped = candidates.groupby("signal_date").size()
        for value in dates:
            counts[value] = int(grouped.get(value, 0))
    return counts


def _nav_rows(trial_id: str, report: Mapping[str, object]) -> list[dict[str, object]]:
    values = report.get("nav")
    if not isinstance(values, list):
        return []
    return [{"trial_id": trial_id, **cast(dict[str, object], value)} for value in values]


def _report_rows(
    trial_id: str,
    report: Mapping[str, object],
    key: str,
) -> list[dict[str, object]]:
    """Attach a trial identity and make nested report fields CSV-safe."""
    values = report.get(key)
    if not isinstance(values, list):
        return []
    rows: list[dict[str, object]] = []
    for value in values:
        if not isinstance(value, Mapping):
            continue
        row: dict[str, object] = {"trial_id": trial_id}
        for field, item in value.items():
            row[str(field)] = (
                json.dumps(item, ensure_ascii=True, sort_keys=True)
                if isinstance(item, (dict, list, tuple))
                else item
            )
        rows.append(row)
    return rows


def _trade_rows(
    trial_id: str,
    report: Mapping[str, object],
    calendar: tuple[date, ...],
) -> list[dict[str, object]]:
    """Pair confirmed buy/sell fills without inventing a trade for open state."""
    raw_orders = report.get("orders")
    raw_fills = report.get("fills")
    if not isinstance(raw_orders, list) or not isinstance(raw_fills, list):
        return []
    orders = {
        str(value.get("order_id")): value
        for value in raw_orders
        if isinstance(value, Mapping) and value.get("order_id") is not None
    }
    open_buys: dict[str, list[tuple[Mapping[str, object], Mapping[str, object]]]] = {}
    rows: list[dict[str, object]] = []
    for raw_fill in raw_fills:
        if not isinstance(raw_fill, Mapping):
            continue
        code = str(raw_fill.get("ts_code", ""))
        order = orders.get(str(raw_fill.get("order_id")), {})
        if raw_fill.get("side") == "buy":
            open_buys.setdefault(code, []).append((raw_fill, order))
            continue
        if raw_fill.get("side") != "sell":
            continue
        entry = open_buys.get(code, [])
        buy_fill, buy_order = entry.pop(0) if entry else ({}, {})
        entry_date = _date_value(buy_fill.get("execution_date"))
        exit_date = _date_value(raw_fill.get("execution_date"))
        entry_cost = _optional_int(buy_fill.get("cash_delta_cents"))
        entry_cost = -entry_cost if entry_cost is not None else None
        exit_proceeds = _optional_int(raw_fill.get("cash_delta_cents"))
        net_return = (
            exit_proceeds / entry_cost - 1.0 if entry_cost and exit_proceeds is not None else None
        )
        rows.append(
            {
                "trial_id": trial_id,
                "ts_code": code,
                "signal_date": buy_order.get("signal_date"),
                "entry_date": buy_fill.get("execution_date"),
                "exit_date": raw_fill.get("execution_date"),
                "quantity": raw_fill.get("quantity"),
                "entry_price_cents": buy_fill.get("price_cents"),
                "exit_price_cents": raw_fill.get("price_cents"),
                "entry_cost_cents": entry_cost,
                "exit_proceeds_cents": exit_proceeds,
                "net_return": net_return,
                "holding_nights": _session_distance(calendar, entry_date, exit_date),
                "entry_fees_cents": _fee_total(buy_fill.get("fees")),
                "exit_fees_cents": _fee_total(raw_fill.get("fees")),
                "corporate_action_proxy": bool(raw_fill.get("corporate_action_proxy")),
            }
        )
    return rows


def _funnel_rows(
    trial_id: str,
    candidates: pd.DataFrame,
    report: Mapping[str, object],
) -> list[dict[str, object]]:
    """Summarize candidate and account transitions by signal date."""
    if candidates.empty or "signal_date" not in candidates.columns:
        return []
    raw_orders = report.get("orders")
    raw_fills = report.get("fills")
    orders = (
        [value for value in raw_orders if isinstance(value, Mapping)]
        if isinstance(raw_orders, list)
        else []
    )
    fills = (
        [value for value in raw_fills if isinstance(value, Mapping)]
        if isinstance(raw_fills, list)
        else []
    )
    rows: list[dict[str, object]] = []
    for raw_date, group in candidates.groupby("signal_date", sort=True):
        signal_date = _date_value(raw_date)
        if signal_date is None:
            continue
        day_orders = [
            value for value in orders if value.get("signal_date") == signal_date.isoformat()
        ]
        buy_orders = [value for value in day_orders if value.get("side") == "buy"]
        buy_ids = {str(value.get("order_id")) for value in buy_orders}
        day_fills = [value for value in fills if str(value.get("order_id")) in buy_ids]
        sell_ids = {
            str(value.get("order_id"))
            for value in orders
            if value.get("side") == "sell" and value.get("signal_date") == signal_date.isoformat()
        }
        sell_fills = [value for value in fills if str(value.get("order_id")) in sell_ids]
        rows.append(
            {
                "trial_id": trial_id,
                "signal_date": signal_date,
                "raw_signal_rows": len(group.index),
                "selector_pass_rows": len(group.index),
                "top5_intents": len(group.index),
                "next_open_enterable_intents": sum(
                    value.get("status") in {"scheduled", "filled"} for value in buy_orders
                ),
                "next_open_unknown_intents": sum(
                    value.get("status") == "unknown" for value in buy_orders
                ),
                "budget_admitted_entries": len(day_fills),
                "filled_entries": sum(value.get("side") == "buy" for value in day_fills),
                "completed_exits": sum(value.get("side") == "sell" for value in sell_fills),
                "pending_known_blocked": sum(
                    value.get("status") == "blocked" for value in day_orders
                ),
                "pending_unknown_execution": sum(
                    value.get("status") == "unknown" for value in day_orders
                ),
            }
        )
    return rows


def _fee_total(value: object) -> int | None:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return None
        value = parsed
    if not isinstance(value, Mapping):
        return None
    amounts = [item for item in value.values() if isinstance(item, (int, float))]
    return int(sum(amounts)) if amounts else 0


def _session_distance(
    calendar: tuple[date, ...],
    start: date | None,
    end: date | None,
) -> int | None:
    if start is None or end is None:
        return None
    try:
        return calendar.index(end) - calendar.index(start)
    except ValueError:
        return None


def _read_calendar(path: Path) -> tuple[date, ...]:
    frame = pd.read_csv(path, usecols=["session_date"])
    values = tuple(
        value for value in (_date_value(item) for item in frame["session_date"]) if value
    )
    if not values or any(left >= right for left, right in pairwise(values)):
        raise ValueError("round2 calendar is invalid")
    return values


def _read_frame(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(path)
    if "signal_date" in frame.columns:
        frame["signal_date"] = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
    return frame


def _read_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return cast(dict[str, object], value)


def _safe_path(root: Path, relative: str) -> Path:
    path = Path(relative)
    resolved = (root / path).resolve()
    if path.is_absolute() or root.resolve() not in resolved.parents:
        raise ValueError("round2 artifact path escapes output root")
    return resolved


def _write_csv_rows(
    path: Path,
    rows: Iterable[Mapping[str, object]],
    columns: Iterable[str],
) -> None:
    columns_tuple = tuple(columns)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=columns_tuple,
            extrasaction="ignore",
            lineterminator="\n",
        )
        if write_header:
            writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    key: ""
                    if value is None
                    or value is pd.NA
                    or (isinstance(value, float) and math.isnan(value))
                    else value
                    for key, value in row.items()
                }
            )


def _write_csv(path: Path, rows: Iterable[dict[str, object]], columns: Iterable[str]) -> None:
    frame = pd.DataFrame(list(rows))
    columns_tuple = tuple(columns)
    if columns_tuple:
        frame = frame.reindex(columns=list(columns_tuple))
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(path, index=False, lineterminator="\n")


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=True, indent=2, default=str) + "\n", encoding="utf-8"
    )


def _write_json_atomic(path: Path, value: object) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    _write_json(temporary, value)
    os.replace(temporary, path)


def _remove_directory(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def _experiment_id(contract_hash: str, suite: str) -> str:
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{suite}-{contract_hash[:12]}"


def _date_value(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(str(value), errors="coerce")
    return parsed.date() if isinstance(parsed, pd.Timestamp) else None


def _optional_float(value: object) -> float | None:
    try:
        number = float(cast(float, value))
    except (TypeError, ValueError):
        return None
    return number if pd.notna(number) else None


def _optional_int(value: object) -> int | None:
    try:
        return int(cast(int, value))
    except (TypeError, ValueError):
        return None


__all__ = ["run_swing_round2_research"]
