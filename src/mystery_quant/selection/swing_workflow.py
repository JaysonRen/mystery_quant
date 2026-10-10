"""Independent P2 rule research and prediction workflows."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Final, Literal, cast

import pandas as pd
from loguru import logger

from mystery_quant.backtest.context import (
    AccountLimits,
    CandidateIntent,
    CloseEvent,
    Fill,
    OpenEvent,
    Order,
)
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
from mystery_quant.selection.swing_contract import swing_contract_hash
from mystery_quant.selection.swing_events import build_swing_events
from mystery_quant.selection.swing_reporting import (
    AccountEvidence,
    build_research_evaluation,
    capture_account_evidence,
)
from mystery_quant.strategies.swing import (
    RANDOM_CONTROL_SELECTOR_ID,
    RULE_SELECTOR_ID,
    select_random_control,
    select_swing_candidates,
)
from mystery_quant.strategies.swing_policy import EntryPolicy, ExitPolicy, FeeSchedule
from mystery_quant.utils.adaptive_memory import AdaptiveChunkConfig, read_csv_adaptive
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_FEATURE_USE_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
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
    "eligibility_status",
)
_PREDICTION_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "generated_at",
    "expected_entry_date",
    "entry_date_status",
    "ts_code",
    "display_name",
    "display_name_snapshot_date",
    "rank",
    "selector_id",
    "model_run_id",
    "contract_hash",
    "rule_score",
    "p_success_h3",
    "expected_net_return",
    "return_q10",
    "return_q90",
    "estimate_kind",
    "calibration_trade_count",
    "calibration_signal_days",
    "reference_close_cents",
    "entry_gap_min",
    "entry_gap_max",
    "reference_budget_cents",
    "indicative_quantity",
    "earliest_exit_offset",
    "latest_planned_exit_offset",
    "reason_codes",
    "data_risk_flags",
)
_TRIAL_COLUMNS: Final[tuple[str, ...]] = (
    "trial_id",
    "selector_id",
    "seed",
    "status",
    "candidate_count",
    "filled_order_count",
    "reason",
)
_CANDIDATE_COLUMNS: Final[tuple[str, ...]] = (
    "trial_id",
    "selector_id",
    "seed",
    "signal_date",
    "ts_code",
    "rank",
    "score",
    "contract_hash",
)
_ORDER_COLUMNS: Final[tuple[str, ...]] = (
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
_FILL_COLUMNS: Final[tuple[str, ...]] = (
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
_TRADE_COLUMNS: Final[tuple[str, ...]] = (
    "trial_id",
    "ts_code",
    "signal_date",
    "entry_date",
    "exit_date",
    "entry_price_cents",
    "exit_price_cents",
    "entry_quantity",
    "exit_quantity",
    "status",
)
_NAV_COLUMNS: Final[tuple[str, ...]] = (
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
_EMPTY_MODEL_COLUMNS: Final[tuple[str, ...]] = ("status", "reason")


class SwingWorkflowError(RuntimeError):
    """Raised when a swing artifact or research request is not usable."""


@dataclass(frozen=True)
class SwingDatasetSnapshot:
    """Validated immutable view of the current swing dataset generation."""

    root: Path
    generation_root: Path
    generation_id: str
    contract_hash: str
    state: dict[str, object]
    features_path: Path
    calendar_path: Path


@dataclass(frozen=True)
class SwingPredictionResult:
    """Published rule-prediction artifact summary."""

    status: str
    signal_date: date
    candidate_count: int
    output_path: Path
    decision_path: Path


@dataclass(frozen=True)
class SwingResearchResult:
    """Published rule and random-control research summary."""

    status: str
    experiment_id: str
    output_path: Path
    trial_count: int
    candidate_count: int
    decision: str


def load_swing_dataset(settings: Settings) -> SwingDatasetSnapshot:
    """Load and validate the generation pointed to by the current state."""
    root = resolve_project_path(settings.swing.output_root)
    pointer = _read_mapping(root / "current.json", "swing dataset pointer")
    contract_hash = pointer.get("contract_hash")
    expected_hash = swing_contract_hash(settings)
    if contract_hash != expected_hash:
        raise SwingWorkflowError("swing dataset contract hash is incompatible")
    generation_id = pointer.get("generation_id")
    generation_path = pointer.get("generation_path")
    if not isinstance(generation_id, str) or not isinstance(generation_path, str):
        raise SwingWorkflowError("swing dataset pointer is incomplete")
    generation_root = _safe_relative_path(root, generation_path)
    state = _read_mapping(generation_root / "state.json", "swing dataset state")
    if state.get("contract_hash") != expected_hash or state.get("generation_id") != generation_id:
        raise SwingWorkflowError("swing dataset state is incompatible")
    features_path = generation_root / "features.csv"
    calendar_path = generation_root / "calendar.csv"
    if not features_path.is_file() or not calendar_path.is_file():
        raise SwingWorkflowError("swing dataset generation is incomplete")
    return SwingDatasetSnapshot(
        root=root,
        generation_root=generation_root,
        generation_id=generation_id,
        contract_hash=expected_hash,
        state=state,
        features_path=features_path,
        calendar_path=calendar_path,
    )


def _read_features(path: Path, settings: Settings) -> pd.DataFrame:
    try:
        frame = read_csv_adaptive(
            path,
            usecols=_FEATURE_USE_COLUMNS,
            config=_csv_config(settings),
        )
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise SwingWorkflowError("swing feature artifact is invalid") from exc
    if frame.empty:
        return frame.reindex(columns=list(_FEATURE_USE_COLUMNS))
    frame["signal_date"] = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
    return frame.dropna(subset=["signal_date", "ts_code"]).copy()


def _read_calendar(path: Path) -> tuple[date, ...]:
    try:
        frame = pd.read_csv(path, usecols=["session_date"])
    except (OSError, ValueError, pd.errors.ParserError) as exc:
        raise SwingWorkflowError("swing calendar artifact is invalid") from exc
    dates = tuple(value for value in (_date_value(item) for item in frame["session_date"]) if value)
    if not dates or any(left >= right for left, right in pairwise(dates)):
        raise SwingWorkflowError("swing calendar artifact is invalid")
    return dates


def _filter_dates(frame: pd.DataFrame, start_date: date, end_date: date) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    return frame.loc[frame["signal_date"].between(start_date, end_date)].copy()


def _state_date(state: Mapping[str, object], name: str) -> date | None:
    return _date_value(state.get(name))


def _state_date_set(state: Mapping[str, object], name: str) -> set[date]:
    values = state.get(name)
    if not isinstance(values, list):
        return set()
    return {value for value in (_date_value(item) for item in values) if value is not None}


def _read_mapping(path: Path, description: str) -> dict[str, object]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SwingWorkflowError(f"{description} is unavailable") from exc
    if not isinstance(value, dict):
        raise SwingWorkflowError(f"{description} is invalid")
    return cast(dict[str, object], value)


def _safe_relative_path(root: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise SwingWorkflowError("swing artifact path is invalid")
    resolved = root / path
    if root not in resolved.parents and resolved != root:
        raise SwingWorkflowError("swing artifact path is outside the output root")
    return resolved


def _csv_config(settings: Settings) -> AdaptiveChunkConfig:
    memory = settings.memory
    return AdaptiveChunkConfig(
        reserve_bytes=memory.reserve_mib * 1024 * 1024,
        target_fraction=memory.target_fraction,
        min_target_bytes=memory.min_target_mib * 1024 * 1024,
        max_target_bytes=memory.max_target_mib * 1024 * 1024,
        min_units=1,
        max_units=memory.max_csv_rows,
        initial_units=min(memory.min_csv_rows, memory.max_csv_rows),
    )


def _date_value(value: object) -> date | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        parsed = pd.to_datetime(str(value), errors="coerce")
    except (TypeError, ValueError):
        return None
    if pd.isna(parsed):
        return None
    if isinstance(parsed, pd.Timestamp):
        return parsed.date()
    return None


def _text_or_none(value: object) -> str | None:
    if value is None or value is pd.NA:
        return None
    text = str(value).strip()
    return text if text and text.lower() != "nan" else None


def _decimal_or_none(value: object) -> Decimal | None:
    text = _text_or_none(value)
    if text is None:
        return None
    try:
        result = Decimal(text)
    except (ArithmeticError, ValueError):
        return None
    return result if result.is_finite() and result > 0 else None


def _float_or_none(value: object) -> float | None:
    if value is None or value is pd.NA:
        return None
    try:
        result = float(str(value))
    except (TypeError, ValueError):
        return None
    return result if pd.notna(result) else None


def _int_or_none(value: object) -> int | None:
    if value is None or value is pd.NA:
        return None
    try:
        result = int(str(value))
    except (TypeError, ValueError):
        return None
    return result


def run_swing_prediction(
    settings: Settings,
    *,
    as_of_date: date,
    selector: str = "rule",
    mode: str = "research",
) -> SwingPredictionResult:
    """Generate an atomic, non-executable rule candidate snapshot."""
    if selector != "rule":
        raise SwingWorkflowError("only the rule selector is available in P2")
    if mode != "research":
        raise SwingWorkflowError("only research prediction mode is available in P2")
    snapshot = load_swing_dataset(settings)
    latest = _state_date(snapshot.state, "completed_signal_date")
    if latest is None or as_of_date > latest:
        raise SwingWorkflowError("swing prediction date is newer than the dataset")
    processed_dates = _state_date_set(snapshot.state, "processed_signal_dates")
    if as_of_date not in processed_dates:
        raise SwingWorkflowError("swing prediction date is absent from the dataset")
    features = _read_features(snapshot.features_path, settings)
    selected = select_swing_candidates(
        features,
        as_of_date,
        max_candidates=settings.swing.entry.pool_size,
        breadth_min=settings.swing.market_gate.breadth_min,
        daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
    )
    calendar = _read_calendar(snapshot.calendar_path)
    generated_at = datetime.now(UTC).isoformat()
    output_root = snapshot.root / "predictions"
    output_root.mkdir(parents=True, exist_ok=True)
    run_id = _run_id("prediction", snapshot.contract_hash)
    staging = Path(tempfile.mkdtemp(prefix=".swing-predict-", dir=output_root))
    final_root = output_root / run_id / as_of_date.isoformat()
    try:
        prediction_frame = _prediction_frame(selected, as_of_date, calendar, settings, generated_at)
        _write_csv(staging / "candidates.csv", prediction_frame, _PREDICTION_COLUMNS)
        status = "no_candidates" if selected.empty else "succeeded"
        reason = _empty_candidate_reason(features, as_of_date) if selected.empty else "rule_pass"
        decision = {
            "status": status,
            "candidate_count": len(selected.index),
            "reason": reason,
            "contract_id": settings.swing.contract_id,
            "contract_hash": snapshot.contract_hash,
            "signal_date": as_of_date.isoformat(),
            "data_date": latest.isoformat(),
            "dataset_generation_id": snapshot.generation_id,
            "selector_id": RULE_SELECTOR_ID,
            "execution_mode": "manual_review_only",
            "replay": as_of_date < latest,
            "calendar_quality": "observed_calendar_only",
            "generated_at": generated_at,
        }
        _write_json(staging / "decision.json", decision)
        _write_json(
            staging / "manifest.json",
            {
                "status": status,
                "artifact_kind": "swing_prediction",
                "run_id": run_id,
                "contract_id": settings.swing.contract_id,
                "contract_hash": snapshot.contract_hash,
                "dataset_generation_id": snapshot.generation_id,
                "signal_date": as_of_date.isoformat(),
                "data_date": latest.isoformat(),
                "selector_id": RULE_SELECTOR_ID,
                "execution_mode": "manual_review_only",
                "replay": as_of_date < latest,
                "decision_path": "decision.json",
                "candidates_path": "candidates.csv",
                "generated_at": generated_at,
            },
        )
        _write_markdown(staging / "candidates.md", decision, prediction_frame)
        final_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final_root)
        _write_json_atomic(
            output_root / "current.json",
            {
                "status": status,
                "run_id": run_id,
                "signal_date": as_of_date.isoformat(),
                "contract_id": settings.swing.contract_id,
                "contract_hash": snapshot.contract_hash,
                "output_path": str(final_root.relative_to(snapshot.root)),
                "manifest_path": str((final_root / "manifest.json").relative_to(snapshot.root)),
                "published_at": datetime.now(UTC).isoformat(),
            },
        )
    except Exception:
        _remove_directory(staging)
        raise
    return SwingPredictionResult(
        status,
        as_of_date,
        len(selected.index),
        final_root,
        final_root / "decision.json",
    )


def run_swing_research(
    repository: DataRepository,
    settings: Settings,
    *,
    start_date: date,
    end_date: date,
    suite: Literal["core", "model-pair", "round2-rule"] = "core",
    progress_callback: ProgressCallback | None = None,
) -> SwingResearchResult:
    """Run the registered rule and fixed random-control account studies."""
    logger.info(
        "swing-research started suite={} signal_range={}:{}",
        suite,
        start_date,
        end_date,
    )
    if suite in {"model-pair", "round2-rule"}:
        from mystery_quant.selection.swing_round2_research import run_swing_round2_research

        return run_swing_round2_research(
            repository,
            settings,
            start_date=start_date,
            end_date=end_date,
            suite=suite,
            progress_callback=progress_callback,
        )
    if suite != "core":
        raise SwingWorkflowError("unknown swing research suite")
    if start_date > end_date:
        raise SwingWorkflowError("research start date must not exceed end date")
    logger.info("swing-research loading dataset contract={}", settings.swing.contract_id)
    snapshot = load_swing_dataset(settings)
    latest = _state_date(snapshot.state, "completed_signal_date")
    if latest is None or end_date > latest:
        raise SwingWorkflowError("swing research range exceeds the dataset")
    features = _filter_dates(_read_features(snapshot.features_path, settings), start_date, end_date)
    logger.info(
        "swing-research dataset loaded generation={} feature_rows={} signal_dates={}",
        snapshot.generation_id,
        len(features.index),
        features["signal_date"].nunique() if "signal_date" in features else 0,
    )
    calendar = _read_calendar(snapshot.calendar_path)
    _validate_calendar_range(calendar, start_date, end_date)
    research_calendar = calendar[calendar.index(start_date) :]
    rule_candidates = select_swing_candidates(
        features,
        max_candidates=settings.swing.entry.pool_size,
        breadth_min=settings.swing.market_gate.breadth_min,
        daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
    )
    trial_frames: list[tuple[str, str, int | None, pd.DataFrame]] = [
        ("rule", RULE_SELECTOR_ID, None, rule_candidates)
    ]
    target_counts = _candidate_counts(rule_candidates, features)
    seed_count = settings.swing.research.random_control_seeds
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-research",
                stage="random-controls",
                completed=0,
                total=seed_count,
                unit="seed",
                detail="building fixed random controls",
            )
        )
    for seed in range(seed_count):
        random_candidates = select_random_control(
            features,
            seed=seed,
            pool_size=settings.swing.entry.pool_size,
            target_counts=target_counts,
            reference_candidates=rule_candidates,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
        )
        trial_frames.append(
            (f"random-{seed:03d}", RANDOM_CONTROL_SELECTOR_ID, seed, random_candidates)
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-research",
                    stage="random-controls",
                    completed=seed + 1,
                    total=seed_count,
                    unit="seed",
                    detail=f"seed={seed} candidates={len(random_candidates.index)}",
                )
            )
    codes = sorted(
        {
            str(code)
            for _, _, _, candidate_frame in trial_frames
            for code in candidate_frame.get("ts_code", pd.Series(dtype="string")).dropna()
        }
    )
    logger.info(
        "swing-research candidates ready rule_candidates={} trials={} unique_codes={}",
        len(rule_candidates.index),
        len(trial_frames),
        len(codes),
    )
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-research",
                stage="market-events",
                completed=0,
                total=1,
                unit="load",
                detail=f"codes={len(codes)}",
            )
        )
    logger.info(
        "swing-research loading market events range={}:{} codes={}",
        research_calendar[0],
        research_calendar[-1],
        len(codes),
    )
    open_events, close_events = _build_market_events(
        repository,
        research_calendar[0],
        research_calendar[-1],
        codes,
        research_calendar,
    )
    logger.info(
        "swing-research market events loaded open_events={} close_events={}",
        len(open_events),
        len(close_events),
    )
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-research",
                stage="market-events",
                completed=1,
                total=1,
                unit="load",
                detail=f"open={len(open_events)} close={len(close_events)}",
            )
        )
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
    experiment_id = _run_id("research", snapshot.contract_hash)
    output_root = snapshot.root / "research"
    output_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".swing-research-", dir=output_root))
    final_root = output_root / experiment_id
    try:
        candidate_rows: list[dict[str, object]] = []
        trial_rows: list[dict[str, object]] = []
        order_rows: list[dict[str, object]] = []
        fill_rows: list[dict[str, object]] = []
        nav_rows: list[dict[str, object]] = []
        trade_rows: list[dict[str, object]] = []
        trial_metrics: dict[str, object] = {}
        accounts: dict[str, AccountEvidence] = {}
        stress_accounts: dict[int, dict[str, AccountEvidence]] = {
            impact_bps: {} for impact_bps in settings.swing.cost.stress_impact_bps
        }
        generated_at = datetime.now(UTC).isoformat()
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-research",
                    stage="account-replay",
                    completed=0,
                    total=len(trial_frames),
                    unit="trial",
                    detail="base and cost-stress accounts",
                )
            )
        for trial_index, (trial_id, selector_id, trial_seed, frame) in enumerate(
            trial_frames, start=1
        ):
            intents = _candidate_intents(frame, selector_id)
            for row in frame.itertuples(index=False):
                candidate_rows.append(
                    {
                        "trial_id": trial_id,
                        "selector_id": selector_id,
                        "seed": trial_seed,
                        "signal_date": _date_value(getattr(row, "signal_date", None)),
                        "ts_code": str(getattr(row, "ts_code", "")),
                        "rank": int(getattr(row, "rank", 0)),
                        "score": _float_or_none(getattr(row, "score", None)),
                        "contract_hash": snapshot.contract_hash,
                    }
                )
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
            accounts[trial_id] = capture_account_evidence(account)
            stress_metrics: dict[str, object] = {}
            for impact_bps, stress_trial_accounts in stress_accounts.items():
                stress_account = run_account(
                    research_calendar,
                    intents,
                    open_events,
                    close_events,
                    limits=limits,
                    fees=_fee_schedule(settings, impact_bps=impact_bps),
                    entry_policy=entry_policy,
                    exit_policy=exit_policy,
                )
                stress_trial_accounts[trial_id] = capture_account_evidence(stress_account)
                stress_metrics[str(impact_bps)] = account_metrics(stress_account).as_dict()
            report = build_account_report(account)
            metrics = account_metrics(account).as_dict()
            trial_metrics[trial_id] = {**metrics, "cost_stress": stress_metrics}
            for order_record in cast(list[dict[str, object]], report["orders"]):
                order_rows.append({"trial_id": trial_id, **order_record})
            for fill_record in cast(list[dict[str, object]], report["fills"]):
                fill_rows.append({"trial_id": trial_id, **fill_record})
            for nav_record in cast(list[dict[str, object]], report["nav"]):
                nav_rows.append({"trial_id": trial_id, **nav_record})
            trade_rows.extend(_trade_rows(trial_id, account.fills, account.orders))
            trial_rows.append(
                {
                    "trial_id": trial_id,
                    "selector_id": selector_id,
                    "seed": trial_seed,
                    "status": "completed",
                    "candidate_count": len(frame.index),
                    "filled_order_count": metrics["filled_order_count"],
                    "reason": "rule_and_random_control_replay",
                }
            )
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        task="swing-research",
                        stage="account-replay",
                        completed=trial_index,
                        total=len(trial_frames),
                        unit="trial",
                        detail=(
                            f"trial={trial_id} candidates={len(frame.index)} "
                            f"fills={metrics['filled_order_count']}"
                        ),
                    )
                )
            if trial_index == 1 or trial_index % 25 == 0 or trial_index == len(trial_frames):
                logger.info(
                    "swing-research replay progress={}/{} trial={} fills={}",
                    trial_index,
                    len(trial_frames),
                    trial_id,
                    metrics["filled_order_count"],
                )
        logger.info("swing-research evaluating completed account paths trials={}", len(accounts))
        evaluation = build_research_evaluation(
            accounts,
            stress_accounts,
            settings.swing.research,
            bootstrap_seed=settings.swing.model.seed,
        )
        _write_csv(staging / "trial_registry.csv", pd.DataFrame(trial_rows), _TRIAL_COLUMNS)
        _write_csv(
            staging / "candidate_intents.csv",
            pd.DataFrame(candidate_rows),
            _CANDIDATE_COLUMNS,
        )
        _write_csv(staging / "orders.csv", pd.DataFrame(order_rows), _ORDER_COLUMNS)
        _write_csv(staging / "fills.csv", pd.DataFrame(fill_rows), _FILL_COLUMNS)
        _write_csv(staging / "trades.csv", pd.DataFrame(trade_rows), _TRADE_COLUMNS)
        _write_csv(staging / "nav.csv", pd.DataFrame(nav_rows), _NAV_COLUMNS)
        _write_csv(staging / "folds.csv", pd.DataFrame(), _EMPTY_MODEL_COLUMNS)
        _write_csv(staging / "oof_predictions.csv", pd.DataFrame(), _EMPTY_MODEL_COLUMNS)
        manifest = {
            "status": "completed",
            "experiment_id": experiment_id,
            "contract_id": settings.swing.contract_id,
            "contract_hash": snapshot.contract_hash,
            "dataset_generation_id": snapshot.generation_id,
            "start_date": start_date.isoformat(),
            "end_date": end_date.isoformat(),
            "calendar_start": research_calendar[0].isoformat(),
            "calendar_end": research_calendar[-1].isoformat(),
            "calendar_quality": "observed_calendar_only",
            "suite": suite,
            "model_status": "deferred_p3",
            "research_decision": evaluation["decision"],
            "research_decision_reasons": evaluation["reasons"],
            "report_revision": "p2_acceptance_v1",
            "rule_selector_id": RULE_SELECTOR_ID,
            "random_control_selector_id": RANDOM_CONTROL_SELECTOR_ID,
            "random_control_seed_count": seed_count,
            "candidate_count": len(candidate_rows),
            "trial_count": len(trial_rows),
            "generated_at": generated_at,
            "source_fingerprints": snapshot.state.get("source_fingerprints", {}),
        }
        _write_json(staging / "manifest.json", manifest)
        _write_json(
            staging / "metrics.json",
            {
                "status": "completed",
                "evaluation_kind": "retrospective_rule_replay",
                "historical_strategy_selection_contamination": True,
                "raw_point_in_time_versioning": "unavailable",
                "trials": trial_metrics,
                "evaluation": evaluation,
            },
        )
        _write_audit(staging / "audit.md", manifest, trial_rows, evaluation)
        final_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final_root)
        _write_json_atomic(
            output_root / "current.json",
            {
                "status": "completed",
                "experiment_id": experiment_id,
                "contract_id": settings.swing.contract_id,
                "contract_hash": snapshot.contract_hash,
                "research_decision": evaluation["decision"],
                "output_path": str(final_root.relative_to(snapshot.root)),
                "manifest_path": str((final_root / "manifest.json").relative_to(snapshot.root)),
                "published_at": datetime.now(UTC).isoformat(),
            },
        )
    except Exception as exc:
        _remove_directory(staging)
        logger.error("swing-research failed error_type={}", type(exc).__name__)
        raise
    logger.info(
        "swing-research completed experiment={} decision={} trials={} candidates={} output={}",
        experiment_id,
        evaluation["decision"],
        len(trial_rows),
        len(candidate_rows),
        final_root,
    )
    return SwingResearchResult(
        "completed",
        experiment_id,
        final_root,
        len(trial_rows),
        len(candidate_rows),
        str(evaluation["decision"]),
    )


def _prediction_frame(
    selected: pd.DataFrame,
    signal_date: date,
    calendar: tuple[date, ...],
    settings: Settings,
    generated_at: str,
) -> pd.DataFrame:
    expected_entry = _next_session(signal_date, calendar)
    rows: list[dict[str, object]] = []
    for row in selected.itertuples(index=False):
        rows.append(
            {
                "signal_date": signal_date.isoformat(),
                "generated_at": generated_at,
                "expected_entry_date": expected_entry.isoformat() if expected_entry else "",
                "entry_date_status": "known" if expected_entry else "unknown",
                "ts_code": str(getattr(row, "ts_code", "")),
                "display_name": "",
                "display_name_snapshot_date": "",
                "rank": int(getattr(row, "rank", 0)),
                "selector_id": str(getattr(row, "selector_id", RULE_SELECTOR_ID)),
                "model_run_id": "",
                "contract_hash": swing_contract_hash(settings),
                "rule_score": _float_or_none(getattr(row, "score", None)),
                "p_success_h3": "",
                "expected_net_return": "",
                "return_q10": "",
                "return_q90": "",
                "estimate_kind": "",
                "calibration_trade_count": "",
                "calibration_signal_days": "",
                "reference_close_cents": "",
                "entry_gap_min": settings.swing.entry.gap_min,
                "entry_gap_max": settings.swing.entry.gap_max,
                "reference_budget_cents": settings.swing.portfolio.per_position_cash_cap_cents,
                "indicative_quantity": "",
                "earliest_exit_offset": 1,
                "latest_planned_exit_offset": settings.swing.exit.maximum_planned_nights,
                "reason_codes": "rule_pass",
                "data_risk_flags": "observed_calendar_only",
            }
        )
    return pd.DataFrame(rows).reindex(columns=list(_PREDICTION_COLUMNS))


def _build_market_events(
    repository: DataRepository,
    start_date: date,
    end_date: date,
    codes: Sequence[str],
    calendar: tuple[date, ...],
) -> tuple[tuple[OpenEvent, ...], tuple[CloseEvent, ...]]:
    if not codes:
        return (), ()
    daily = repository.get_raw(STOCK_DAILY_DATASET, start_date, end_date)
    limits = repository.get_raw(STOCK_LIMIT_DATASET, start_date, end_date)
    factors = repository.get_raw(STOCK_ADJ_FACTOR_DATASET, start_date, end_date)
    suspensions = repository.get_raw(STOCK_SUSPEND_DATASET, start_date, end_date)
    risks = repository.get_raw(STOCK_ST_DATASET, start_date, end_date)
    suspension_observations = repository.get_partition_observations(
        STOCK_SUSPEND_DATASET, start_date, end_date
    )
    risk_observations = repository.get_partition_observations(
        STOCK_ST_DATASET,
        start_date,
        end_date,
    )
    events = build_swing_events(
        daily,
        limits,
        suspensions,
        factors,
        risks,
        stock_st_observations=risk_observations,
        stock_suspend_observations=suspension_observations,
        calendar=calendar,
        codes=codes,
    )
    return events.open_events, events.close_events


def _candidate_intents(frame: pd.DataFrame, selector_id: str) -> tuple[CandidateIntent, ...]:
    intents: list[CandidateIntent] = []
    for row in frame.itertuples(index=False):
        signal_date = _date_value(getattr(row, "signal_date", None))
        code = getattr(row, "ts_code", None)
        rank = _int_or_none(getattr(row, "rank", None))
        if signal_date is None or not isinstance(code, str) or rank is None:
            continue
        intents.append(
            CandidateIntent(
                signal_date=signal_date,
                ts_code=code,
                rank=rank,
                selector_id=selector_id,
                score=_float_or_none(getattr(row, "score", None)),
            )
        )
    return tuple(intents)


def _candidate_counts(
    candidates: pd.DataFrame,
    features: pd.DataFrame,
) -> dict[date, int]:
    dates = {
        value
        for value in (_date_value(item) for item in features["signal_date"])
        if value is not None
    }
    counts = {value: 0 for value in dates}
    if not candidates.empty:
        grouped = candidates.groupby("signal_date").size()
        counts.update({value: int(grouped.get(value, 0)) for value in dates})
    return counts


def _trade_rows(
    trial_id: str, fills: Iterable[Fill], orders: Iterable[Order] = ()
) -> list[dict[str, object]]:
    open_fills: dict[str, list[Fill]] = defaultdict(list)
    signal_dates = {order.order_id: order.signal_date for order in orders if order.side == "buy"}
    rows: list[dict[str, object]] = []
    for fill in fills:
        if fill.side == "buy":
            open_fills[fill.ts_code].append(fill)
            continue
        entry = open_fills[fill.ts_code].pop(0) if open_fills[fill.ts_code] else None
        rows.append(
            {
                "trial_id": trial_id,
                "ts_code": fill.ts_code,
                "signal_date": signal_dates.get(entry.order_id) if entry else None,
                "entry_date": entry.execution_date.isoformat() if entry else "",
                "exit_date": fill.execution_date.isoformat(),
                "entry_price_cents": entry.price_cents if entry else "",
                "exit_price_cents": fill.price_cents,
                "entry_quantity": entry.quantity if entry else "",
                "exit_quantity": fill.quantity,
                "status": "completed" if entry else "unmatched_exit",
            }
        )
    return rows


def _account_limits(settings: Settings) -> AccountLimits:
    value = settings.swing
    return AccountLimits(
        initial_cash_cents=value.portfolio.initial_cash_cents,
        max_positions=value.portfolio.max_positions,
        per_position_cash_cap_cents=value.portfolio.per_position_cash_cap_cents,
        per_position_nav_fraction=value.portfolio.per_position_nav_fraction,
        max_entry_exposure_fraction=value.portfolio.max_entry_exposure_fraction,
        reserve_nav_fraction=value.portfolio.reserve_nav_fraction,
        max_new_positions_per_day=value.entry.max_new_positions_per_day,
        pool_size=value.entry.pool_size,
        lot_size=value.entry.lot_size,
        recycle_same_open_proceeds=value.entry.recycle_same_open_proceeds,
    )


def _fee_schedule(settings: Settings, *, impact_bps: int | None = None) -> FeeSchedule:
    value = settings.swing.cost
    return FeeSchedule(
        commission_ppm=value.commission_ppm,
        minimum_commission_cents=value.minimum_commission_cents,
        transfer_ppm=value.transfer_ppm,
        sell_stamp_ppm=value.sell_stamp_ppm,
        impact_bps=value.impact_bps if impact_bps is None else impact_bps,
    )


def _successful_observation_dates(frame: pd.DataFrame) -> set[date]:
    if not {"partition_date", "observation_status"}.issubset(frame.columns):
        return set()
    values = frame.loc[
        frame["observation_status"]
        .astype("string")
        .str.lower()
        .isin({"rows_observed", "empty_confirmed"}),
        "partition_date",
    ]
    return {value for value in (_date_value(item) for item in values) if value is not None}


def _keyed_rows(
    frame: pd.DataFrame,
    value_columns: Sequence[str],
) -> dict[tuple[date, str], dict[str, object]]:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return {}
    columns = ["ts_code", "trade_date", *value_columns]
    result = frame.reindex(columns=[column for column in columns if column in frame.columns]).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce").dt.date
    for column in value_columns:
        if column not in result.columns:
            result[column] = pd.NA
    result = result.dropna(subset=["ts_code", "trade_date"]).drop_duplicates(
        ["trade_date", "ts_code"], keep="last"
    )
    keyed: dict[tuple[date, str], dict[str, object]] = {}
    for row in result.loc[:, ["trade_date", "ts_code", *value_columns]].to_dict("records"):
        row_date = _date_value(row.get("trade_date"))
        code = row.get("ts_code")
        if row_date is not None and isinstance(code, str):
            keyed[(row_date, code)] = {str(key): value for key, value in row.items()}
    return keyed


def _validate_calendar_range(calendar: tuple[date, ...], start_date: date, end_date: date) -> None:
    if start_date not in calendar or end_date not in calendar:
        raise SwingWorkflowError("research range is not present in the dataset calendar")


def _next_session(session: date, calendar: tuple[date, ...]) -> date | None:
    try:
        index = calendar.index(session)
    except ValueError:
        return None
    return calendar[index + 1] if index + 1 < len(calendar) else None


def _empty_candidate_reason(features: pd.DataFrame, signal_date: date) -> str:
    rows = features.loc[features["signal_date"].eq(signal_date)]
    if rows.empty:
        return "no_signal_rows"
    gate = rows["market_breadth_ma20"].ge(0.35) & rows["market_return_1d"].ge(-0.02)
    return (
        "market_gate" if not bool(gate.fillna(False).any()) else "rule_constraints_or_no_eligible"
    )


def _run_id(prefix: str, contract_hash: str) -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{timestamp}-{prefix}-{contract_hash[:12]}"


def _write_csv(path: Path, frame: pd.DataFrame, columns: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.reindex(columns=list(columns)).to_csv(path, index=False, lineterminator="\n")


def _write_json(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        json.dump(dict(value), stream, ensure_ascii=True, indent=2, sort_keys=True, default=str)
        stream.write("\n")


def _write_json_atomic(path: Path, value: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        _write_json(temporary, value)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_markdown(path: Path, decision: Mapping[str, object], frame: pd.DataFrame) -> None:
    rows = [
        f"# Swing prediction {decision['signal_date']}",
        "",
        f"- status: {decision['status']}",
        f"- candidates: {decision['candidate_count']}",
        f"- reason: {decision['reason']}",
        f"- execution_mode: {decision['execution_mode']}",
        "",
        "| rank | ts_code | score |",
        "| ---: | --- | ---: |",
    ]
    for row in frame.itertuples(index=False):
        rows.append(
            f"| {getattr(row, 'rank', '')} | {getattr(row, 'ts_code', '')} | "
            f"{getattr(row, 'rule_score', '')} |"
        )
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")


def _write_audit(
    path: Path,
    manifest: Mapping[str, object],
    trials: Sequence[Mapping[str, object]],
    evaluation: Mapping[str, object],
) -> None:
    rule = evaluation.get("rule")
    rule_metrics = rule.get("metrics") if isinstance(rule, Mapping) else None
    stress = evaluation.get("cost_stress")
    stress_25 = stress.get("25") if isinstance(stress, Mapping) else None
    stress_25_metrics = stress_25.get("rule_metrics") if isinstance(stress_25, Mapping) else None
    lines = [
        "# Swing P2 research audit",
        "",
        f"- status: {manifest['status']}",
        f"- research_decision: {evaluation.get('decision')}",
        f"- research_decision_reasons: {evaluation.get('reasons')}",
        f"- contract_hash: {manifest['contract_hash']}",
        f"- range: {manifest['start_date']} to {manifest['end_date']}",
        f"- trials: {len(trials)}",
        f"- rule_completed_trade_count: {_nested_value(rule_metrics, 'closed_position_count')}",
        f"- rule_total_return: {_nested_value(rule_metrics, 'total_return')}",
        f"- stress_25bp_total_return: {_nested_value(stress_25_metrics, 'total_return')}",
        "- evaluation_kind: retrospective_rule_replay",
        "- model_status: deferred_p3",
        "- execution_mode: manual_review_only",
        "",
        "The result is offline research evidence, not an approval or an automatic "
        "order instruction.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _nested_value(value: object, key: str) -> object:
    if isinstance(value, Mapping):
        return value.get(key)
    return None


def _remove_directory(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


__all__ = [
    "SwingDatasetSnapshot",
    "SwingPredictionResult",
    "SwingResearchResult",
    "SwingWorkflowError",
    "load_swing_dataset",
    "run_swing_prediction",
    "run_swing_research",
]
