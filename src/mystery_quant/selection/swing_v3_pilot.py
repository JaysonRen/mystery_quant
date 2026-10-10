"""Frozen first-fold fit, calibration and economic-budget replay for V3."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterator
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import cast

import numpy as np
import pandas as pd
from loguru import logger
from numpy.typing import NDArray

from mystery_quant.backtest.context import (
    AccountLimits,
    AccountRunResult,
    CandidateIntent,
    CloseEvent,
)
from mystery_quant.backtest.engine import run_account
from mystery_quant.backtest.metrics import account_metrics
from mystery_quant.config import SwingV3Settings
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.model.swing_v3 import calibrate_v3_bias, fit_v3_ridge
from mystery_quant.selection.swing_audit import (
    swing_observation_fingerprint,
    swing_partition_fingerprints,
)
from mystery_quant.selection.swing_events import SwingEvents, build_swing_events
from mystery_quant.selection.swing_v3_workflow import (
    SIDECAR_COLUMNS,
    _daily_groups,
    _shard_hash,
    process_peak_rss_bytes,
)
from mystery_quant.strategies.swing import select_economic_v3
from mystery_quant.strategies.swing_policy import EntryPolicy, ExitPolicy, FeeSchedule, OpenEvent
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_EVENT_DATASETS = (
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_SUSPEND_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_ST_DATASET,
)


def _window_days(
    sidecar: Path,
    start: str,
    end: str,
    read_bytes: list[int],
    progress_callback: ProgressCallback | None = None,
    stage: str = "sidecar",
    total: int = 0,
) -> Iterator[pd.DataFrame]:
    """Read only indexed months and retain complete natural-key dates."""
    index = pd.read_csv(sidecar / "month_index.csv", dtype={"month": str})
    completed = 0
    for shard in index.itertuples(index=False):
        month = str(shard.month)
        if not start[:7] <= month <= end[:7]:
            continue
        consumed = [0]
        for day, frame in _daily_groups(sidecar / str(shard.file), SIDECAR_COLUMNS, consumed):
            if start <= day <= end:
                yield frame
                completed += 1
                if progress_callback is not None:
                    progress_callback(
                        ProgressUpdate("swing-v3-pilot", stage, completed, total, "session", day)
                    )
            if day > end:
                break
        read_bytes[0] += consumed[0]
    if progress_callback is not None and total > 0:
        progress_callback(ProgressUpdate("swing-v3-pilot", stage, total, total, "session", end))


def _candidates(
    sidecar: Path,
    window: dict[str, object],
    model: object,
    delta: float,
    top_k: int,
    read_bytes: list[int],
    progress_callback: ProgressCallback | None = None,
    stage: str = "candidates",
) -> list[CandidateIntent]:
    from mystery_quant.model.swing_v3 import V3RidgeModel

    if not isinstance(model, V3RidgeModel):
        raise ValueError("V3 model identity is invalid")
    candidates: list[CandidateIntent] = []
    for frame in _window_days(
        sidecar,
        str(window["start"]),
        str(window["end"]),
        read_bytes,
        progress_callback,
        stage,
        int(str(window["end_index_exclusive"])) - int(str(window["start_index"])),
    ):
        eligible = frame.loc[
            frame["universe_status"].eq("eligible") & frame["feature_status"].eq("available")
        ].copy()
        if eligible.empty:
            continue
        eligible["predicted_net_h2_reference"] = model.predict(eligible) + delta
        selected = select_economic_v3(eligible, calibration_supported=True, top_k=top_k)
        for row in selected.itertuples(index=False):
            candidates.append(
                CandidateIntent(
                    date.fromisoformat(str(row.signal_date)),
                    str(row.ts_code),
                    int(str(row.rank)),
                    selector_id="economic_v3",
                    score=float(str(row.predicted_net_h2_reference)),
                )
            )
    return candidates


def _verified_events(
    repository: DataRepository,
    generation: Path,
    calendar: list[date],
    codes: set[str],
    progress_callback: ProgressCallback | None = None,
    progress_stage: str = "pilot-raw",
) -> tuple[list[OpenEvent], list[CloseEvent]]:
    """Batch-normalize account events after checking consumed raw partitions."""
    openings: list[OpenEvent] = []
    closings: list[CloseEvent] = []
    for events in iter_verified_v3_events(
        repository,
        generation,
        calendar,
        codes,
        progress_callback=progress_callback,
        progress_stage=progress_stage,
    ):
        openings.extend(events.open_events)
        closings.extend(events.close_events)
    return openings, closings


def iter_verified_v3_events(
    repository: DataRepository,
    generation: Path,
    calendar: list[date],
    codes: set[str],
    *,
    progress_callback: ProgressCallback | None = None,
    progress_stage: str = "raw",
) -> Iterator[SwingEvents]:
    """Yield checked raw events in bounded market-session windows."""
    state = json.loads((generation / "state.json").read_text(encoding="utf-8"))
    expected = state.get("source_partition_hashes")
    source_fingerprints = state.get("source_fingerprints")
    if not isinstance(expected, dict) or not isinstance(source_fingerprints, dict):
        raise ValueError("generation lacks consumed partition fingerprints")
    start = date.fromisoformat(state["source_start_date"])
    end = date.fromisoformat(state["source_end_date"])
    for dataset in (STOCK_ST_DATASET, STOCK_SUSPEND_DATASET):
        observed = repository.get_partition_observations(dataset, start, end)
        if swing_observation_fingerprint(observed) != source_fingerprints.get(
            f"observation::{dataset}"
        ):
            raise ValueError("consumed observation partitions changed")
    for offset in range(0, len(calendar), 20):
        batch = calendar[offset : offset + 20]
        first, last = batch[0], batch[-1]
        frames = {dataset: repository.get_raw(dataset, first, last) for dataset in _EVENT_DATASETS}
        for dataset, frame in frames.items():
            previous = expected.get(dataset)
            if not isinstance(previous, dict):
                raise ValueError("generation lacks raw partition identity")
            current = swing_partition_fingerprints(frame)
            for day in batch:
                day_key = day.isoformat()
                if current.get(day_key) != previous.get(day_key):
                    raise ValueError("consumed raw partition changed")
        events = build_swing_events(
            frames[STOCK_DAILY_DATASET],
            frames[STOCK_LIMIT_DATASET],
            frames[STOCK_SUSPEND_DATASET],
            frames[STOCK_ADJ_FACTOR_DATASET],
            frames[STOCK_ST_DATASET],
            stock_st_observations=repository.get_partition_observations(
                STOCK_ST_DATASET, first, last
            ),
            stock_suspend_observations=repository.get_partition_observations(
                STOCK_SUSPEND_DATASET, first, last
            ),
            calendar=batch,
            codes=codes,
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    "swing-v3",
                    progress_stage,
                    min(offset + len(batch), len(calendar)),
                    len(calendar),
                    "session",
                    last.isoformat(),
                )
            )
        yield events


def _block_lower(
    values: NDArray[np.float64], block: int, samples: int, seed: int, alpha: float
) -> float | None:
    """Return the one-sided moving-block lower bound of a complete daily series."""
    if len(values) < block or not np.isfinite(values).all():
        return None
    rng = np.random.default_rng(seed)
    count = (len(values) + block - 1) // block
    starts = rng.integers(0, len(values) - block + 1, size=(samples, count))
    indices = (starts[:, :, None] + np.arange(block)).reshape(samples, -1)[:, : len(values)]
    return float(np.quantile(values[indices].mean(axis=1), alpha))


def _account_evidence(result: AccountRunResult, settings: SwingV3Settings) -> dict[str, object]:
    """Compute complete-calendar NAV and conservative entry-date win evidence."""
    metrics = account_metrics(result).as_dict()
    nav = np.asarray([value.nav_cents for value in result.nav_history], dtype=np.float64)
    previous = np.r_[settings.portfolio.initial_cash_cents, nav[:-1]]
    cash_returns = nav / previous - 1
    buys = {fill.order_id: fill for fill in result.fills if fill.side == "buy"}
    sells = {fill.order_id: fill for fill in result.fills if fill.side == "sell"}
    daily_entries = np.zeros(len(result.calendar), dtype=np.float64)
    daily_wins = np.zeros(len(result.calendar), dtype=np.float64)
    index = {day: position for position, day in enumerate(result.calendar)}
    sale_by_signal = {
        (order.ts_code, order.signal_date): sells[order.order_id]
        for order in result.orders
        if order.side == "sell" and order.order_id in sells
    }
    for order in result.orders:
        buy = buys.get(order.order_id)
        if order.side != "buy" or buy is None:
            continue
        position = index[buy.execution_date]
        daily_entries[position] += 1
        sale = sale_by_signal.get((order.ts_code, order.signal_date))
        if (
            order.signal_date is not None
            and sale is not None
            and sale.execution_date
            == result.calendar[min(index[order.signal_date] + 3, len(result.calendar) - 1)]
        ):
            daily_wins[position] += float(buy.cash_delta_cents + sale.cash_delta_cents > 0)
    entries = int(daily_entries.sum())
    entry_dates = int(np.count_nonzero(daily_entries))
    evidence = settings.evidence
    block = evidence.bootstrap_block_sessions
    samples = evidence.bootstrap_samples
    seed = evidence.bootstrap_seed
    cash_lcb = (
        _block_lower(cash_returns, block, samples, seed, evidence.one_sided_alpha)
        if all(snapshot.nav_quality == "current" for snapshot in result.nav_history)
        else None
    )
    rng = np.random.default_rng(seed)
    win_lcb: float | None = None
    if len(daily_entries) >= block:
        count = (len(daily_entries) + block - 1) // block
        starts = rng.integers(0, len(daily_entries) - block + 1, size=(samples, count))
        indices = (starts[:, :, None] + np.arange(block)).reshape(samples, -1)[
            :, : len(daily_entries)
        ]
        sampled_entries = daily_entries[indices].sum(axis=1)
        sampled_wins = daily_wins[indices].sum(axis=1)
        if np.all(sampled_entries > 0):
            win_lcb = float(np.quantile(sampled_wins / sampled_entries, evidence.one_sided_alpha))
    return {
        **metrics,
        "known_entries": entries,
        "entry_dates": entry_dates,
        "on_time_net_wins": int(daily_wins.sum()),
        "win_rate_lcb": win_lcb,
        "cash_mean_daily_return_lcb": cash_lcb,
        "unknown_orders": sum(order.status == "unknown" for order in result.orders),
        "unknown_entry_intents": sum(
            order.side == "buy" and order.status == "unknown" for order in result.orders
        ),
        "unknown_entry_full_loss_sensitivity_cents": sum(
            order.side == "buy" and order.status == "unknown" for order in result.orders
        )
        * settings.portfolio.per_position_cash_cap_cents,
        "unresolved_positions_zero_value_cents": result.cash_cents,
    }


def _replay(
    repository: DataRepository,
    generation: Path,
    calendar: list[date],
    candidates: list[CandidateIntent],
    settings: SwingV3Settings,
    progress_callback: ProgressCallback | None = None,
    progress_stage: str = "pilot-raw",
) -> AccountRunResult:
    openings, closings = _verified_events(
        repository,
        generation,
        calendar,
        {candidate.ts_code for candidate in candidates},
        progress_callback,
        progress_stage,
    )
    entry = settings.entry
    portfolio = settings.portfolio
    cost = settings.cost
    return run_account(
        calendar,
        candidates,
        openings,
        closings,
        limits=AccountLimits(
            initial_cash_cents=portfolio.initial_cash_cents,
            max_positions=portfolio.max_positions,
            per_position_cash_cap_cents=portfolio.per_position_cash_cap_cents,
            per_position_nav_fraction=portfolio.per_position_nav_fraction,
            max_entry_exposure_fraction=portfolio.max_entry_exposure_fraction,
            reserve_nav_fraction=portfolio.reserve_nav_fraction,
            max_new_positions_per_day=entry.max_new_positions_per_day,
            pool_size=settings.model.top_k,
            lot_size=entry.lot_size,
            recycle_same_open_proceeds=entry.recycle_same_open_proceeds,
        ),
        fees=FeeSchedule(
            commission_ppm=cost.commission_ppm,
            minimum_commission_cents=cost.minimum_commission_cents,
            transfer_ppm=cost.transfer_ppm,
            sell_stamp_ppm=cost.sell_stamp_ppm,
            impact_bps=cost.impact_bps,
        ),
        entry_policy=EntryPolicy(gap_min=entry.gap_min, gap_max=entry.gap_max),
        exit_policy=ExitPolicy(mode="fixed_horizon", maximum_planned_nights=2),
    )


def run_v3_pilot(
    plan_file: Path,
    output_root: Path,
    repository: DataRepository,
    *,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """Evaluate one frozen fold and stop when the pre-registered budget fails."""
    started = time.monotonic()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    settings = SwingV3Settings.model_validate(plan["identity"]["economic"])
    sidecar_id = hashlib.sha256(json.dumps(plan["identity"], sort_keys=True).encode()).hexdigest()[
        :24
    ]
    sidecar = output_root / "sidecars" / sidecar_id
    sidecar_manifest = json.loads((sidecar / "manifest.json").read_text(encoding="utf-8"))
    if (
        sidecar_manifest.get("plan_id") != plan["plan_id"]
        or sidecar_manifest.get("status") != "completed"
    ):
        raise ValueError("sidecar is absent or has a mismatched plan identity")
    months = sidecar_manifest.get("months")
    if not isinstance(months, list):
        raise ValueError("sidecar month identity is missing")
    index = pd.read_csv(sidecar / "month_index.csv", dtype={"month": str})
    if index[["month", "file"]].to_dict("records") != [
        {"month": shard["month"], "file": shard["file"]} for shard in months
    ]:
        raise ValueError("sidecar month index changed")
    for shard in months:
        path = (sidecar / shard["file"]).resolve()
        if not path.is_relative_to(sidecar.resolve()) or not path.is_file():
            raise ValueError("sidecar shard path changed")
        if (
            path.stat().st_size != shard["bytes"]
            or _shard_hash(path, progress_callback) != shard["sha256"]
        ):
            raise ValueError("sidecar shard changed")
    generation = Path(plan["generation_path"])
    source = json.loads((generation / "state.json").read_text(encoding="utf-8"))
    if source.get("source_snapshot_id") != plan["identity"]["source"]["source_snapshot_id"]:
        raise ValueError("source generation snapshot changed")
    fold = plan["folds"][0]
    logger.info("swing-v3 pilot fitting first fold plan_id={}", plan["plan_id"])
    read_bytes = [0]
    fit_pass = [0]

    def fit_days() -> Iterator[pd.DataFrame]:
        fit_pass[0] += 1
        window = fold["fit"]
        return _window_days(
            sidecar,
            window["start"],
            window["end"],
            read_bytes,
            progress_callback,
            f"fit-{fit_pass[0]}",
            window["end_index_exclusive"] - window["start_index"],
        )

    model = fit_v3_ridge(
        fit_days,
        alpha=settings.model.alpha,
        next_segment_start=fold["calibration_a"]["start"],
    )
    delta, entries, dates = calibrate_v3_bias(
        _window_days(
            sidecar,
            fold["calibration_a"]["start"],
            fold["calibration_a"]["end"],
            read_bytes,
            progress_callback,
            "calibration-a",
            fold["calibration_a"]["end_index_exclusive"] - fold["calibration_a"]["start_index"],
        ),
        model,
        top_k=settings.model.top_k,
    )
    report: dict[str, object] = {
        "plan_id": plan["plan_id"],
        "execution_status": "completed",
        "research_decision": "not_evaluated",
        "pilot_continue": False,
        "model": asdict(model),
        "calibration_a": {"delta": delta, "known_entries": entries, "entry_dates": dates},
        "fold": fold,
        "fit_count": 1,
        "source_read_bytes": 0,
        "source_full_scan_count": 0,
        "sidecar_read_bytes": 0,
        "account_lineage_count": 0,
        "cache_hits": 0,
    }
    account_results: dict[str, AccountRunResult] = {}
    if (
        delta is None
        or entries < settings.evidence.calibration_min_entries
        or dates < settings.evidence.calibration_min_entry_dates
    ):
        report["research_decision"] = "insufficient_evidence"
        report["reason"] = "insufficient_calibration_a"
    else:
        logger.info("swing-v3 pilot replaying calibration B plan_id={}", plan["plan_id"])
        raw_calendar = pd.read_csv(
            generation / "calendar.csv", usecols=["session_date"], dtype=str
        )["session_date"].tolist()
        calendar = [date.fromisoformat(day) for day in raw_calendar]
        positions = {day.isoformat(): index for index, day in enumerate(calendar)}
        cal_b = fold["calibration_b"]
        end_index = positions[cal_b["end"]] + 3
        if end_index >= len(calendar):
            raise ValueError("calibration B lacks its fixed exit tail")
        cal_b_calendar = calendar[positions[cal_b["start"]] : end_index + 1]
        cal_b_candidates = _candidates(
            sidecar,
            cal_b,
            model,
            delta,
            settings.model.top_k,
            read_bytes,
            progress_callback,
            "calibration-b-candidates",
        )
        cal_b_result = _replay(
            repository,
            generation,
            cal_b_calendar,
            cal_b_candidates,
            settings,
            progress_callback,
            "calibration-b-raw",
        )
        account_results["calibration_b"] = cal_b_result
        cal_b_metrics = _account_evidence(cal_b_result, settings)
        report["calibration_b"] = cal_b_metrics
        enough = (
            cast(int, cal_b_metrics["known_entries"]) >= settings.evidence.calibration_min_entries
            and cast(int, cal_b_metrics["entry_dates"])
            >= settings.evidence.calibration_min_entry_dates
        )
        total_return = cast(float | None, cal_b_metrics["total_return"])
        drawdown = cast(float | None, cal_b_metrics["max_drawdown"])
        profitable = total_return is not None and total_return > 0
        within_drawdown = drawdown is not None and drawdown >= -settings.evidence.drawdown_budget
        lower = cast(float | None, cal_b_metrics["cash_mean_daily_return_lcb"])
        wins = cast(float | None, cal_b_metrics["win_rate_lcb"])
        supported = (
            enough
            and profitable
            and within_drawdown
            and lower is not None
            and lower > 0
            and wins is not None
            and wins > 0.5
        )
        unknown_loss = cast(int, cal_b_metrics["unknown_entry_full_loss_sensitivity_cents"])
        if (
            supported
            and total_return is not None
            and unknown_loss >= total_return * settings.portfolio.initial_cash_cents
        ):
            supported = False
            report["research_decision"] = "execution_inconclusive"
            report["reason"] = "unknown_entry_sensitivity_reverses_calibration"
        if not supported:
            if report["research_decision"] != "execution_inconclusive":
                report["research_decision"] = "rejected" if enough else "insufficient_evidence"
                report["reason"] = (
                    "calibration_b_gate_failed" if enough else "insufficient_calibration_b"
                )
        else:
            logger.info("swing-v3 pilot evaluating first fold plan_id={}", plan["plan_id"])
            evaluation = fold["evaluation"]
            end_index = positions[evaluation["end"]] + 3
            if end_index >= len(calendar):
                raise ValueError("pilot evaluation lacks its fixed exit tail")
            evaluation_calendar = calendar[positions[evaluation["start"]] : end_index + 1]
            candidates = _candidates(
                sidecar,
                evaluation,
                model,
                delta,
                settings.model.top_k,
                read_bytes,
                progress_callback,
                "evaluation-candidates",
            )
            result = _replay(
                repository,
                generation,
                evaluation_calendar,
                candidates,
                settings,
                progress_callback,
                "evaluation-raw",
            )
            account_results["evaluation"] = result
            metrics = _account_evidence(result, settings)
            report["evaluation"] = metrics
            total_return = cast(float | None, metrics["total_return"])
            drawdown = cast(float | None, metrics["max_drawdown"])
            report["pilot_continue"] = (
                cast(int, metrics["known_entries"]) >= settings.evidence.pilot_min_entries
                and total_return is not None
                and total_return > 0
                and drawdown is not None
                and drawdown >= -settings.evidence.drawdown_budget
            )
            report["research_decision"] = (
                "not_evaluated" if report["pilot_continue"] else "rejected"
            )
            unknown_loss = cast(int, metrics["unknown_entry_full_loss_sensitivity_cents"])
            if (
                report["pilot_continue"]
                and total_return is not None
                and unknown_loss >= total_return * settings.portfolio.initial_cash_cents
            ):
                report["pilot_continue"] = False
                report["research_decision"] = "execution_inconclusive"
            report["reason"] = (
                "pilot_unknown_entry_sensitivity"
                if report["research_decision"] == "execution_inconclusive"
                else "pilot_budget_supported"
                if report["pilot_continue"]
                else "pilot_budget_failed"
            )
    run_id = f"{plan['plan_id']}-fold1"
    destination = output_root / "pilots" / run_id
    if destination.exists():
        raise ValueError("pilot already exists; saved result is immutable")
    staging = destination.with_name(f".{run_id}.tmp")
    if staging.exists():
        raise ValueError("unpublished pilot staging exists; inspect before retry")
    staging.mkdir(parents=True)
    for name, account in account_results.items():
        pd.DataFrame([asdict(order) for order in account.orders]).to_csv(
            staging / f"{name}_orders.csv", index=False
        )
        pd.DataFrame([asdict(fill) for fill in account.fills]).to_csv(
            staging / f"{name}_fills.csv", index=False
        )
        pd.DataFrame([asdict(nav) for nav in account.nav_history]).to_csv(
            staging / f"{name}_nav.csv", index=False
        )
    report["sidecar_read_bytes"] = read_bytes[0]
    report["account_lineage_count"] = len(account_results)
    report["wall_seconds"] = time.monotonic() - started
    report["peak_rss_bytes"] = process_peak_rss_bytes()
    if cast(int, report["peak_rss_bytes"]) > plan["resource_budget"]["max_memory_mib"] * 1024**2:
        report["pilot_continue"] = False
        report["research_decision"] = "resource_exceeded"
        report["reason"] = "peak_memory_budget_exceeded"
    (staging / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    os.replace(staging, destination)
    logger.info(
        "swing-v3 pilot published plan_id={} decision={}",
        plan["plan_id"],
        report["research_decision"],
    )
    return destination
