"""Train, gate, and score the limit-up LightGBM ranking model."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, cast

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray
from tqdm.auto import tqdm  # type: ignore[import-untyped]  # tqdm has no bundled stubs.

from mystery_quant.selection.limit_up_calibration import (
    PlattCalibrator,
    calibrator_from_dict,
    fit_platt_calibrator,
)
from mystery_quant.selection.limit_up_candidates import (
    TARGET_COLUMN,
)
from mystery_quant.selection.limit_up_dataset import (
    DATASET_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_VERSION,
    FEATURE_COLUMNS,
    REFERENCE_PRICE_COLUMN,
)
from mystery_quant.selection.limit_up_hardware import (
    HardwareProfile,
    choose_negative_per_positive,
    resolve_hardware_profile,
)
from mystery_quant.selection.limit_up_metrics import (
    RankingMetrics,
    TradeMetrics,
    daily_ranking_metrics,
    empty_ranking_metrics,
    random_top_k_trade_outcomes,
    top_k_trade_outcomes,
)
from mystery_quant.selection.limit_up_portfolio import (
    DEFAULT_EXECUTION_COSTS,
    STAGGERED_SLOTS,
    ExecutionCosts,
    ExecutionMode,
    PortfolioMetrics,
    allocate_daily_positions,
    select_probability_threshold,
    simulate_portfolio,
)
from mystery_quant.selection.limit_up_sequence import SEQUENCE_BATCH_ROWS, MemmapFeatureSequence
from mystery_quant.selection.limit_up_split import (
    ModelSplit,
    PreparedSplits,
    ProgressCallback,
    TrainMode,
    codes_as_text,
    downsample_train_split,
    prepare_history_splits,
)
from mystery_quant.selection.output import write_top_k_prediction
from mystery_quant.selection.rank import rank_top_k

LIGHTGBM_TRAIN_PARAMS: Final[dict[str, object]] = {
    "objective": "binary",
    "metric": ["binary_logloss", "average_precision"],
    "boosting_type": "gbdt",
    "learning_rate": 0.035,
    "num_leaves": 48,
    "max_depth": 7,
    "min_child_samples": 400,
    "feature_fraction": 0.75,
    "feature_fraction_bynode": 0.8,
    "bagging_fraction": 0.8,
    "bagging_freq": 1,
    "lambda_l1": 0.1,
    "lambda_l2": 5.0,
    "min_gain_to_split": 0.01,
    "path_smooth": 10.0,
    "max_bin": 255,
    "num_threads": 0,
    "seed": 42,
    "feature_pre_filter": False,
    "verbose": -1,
}
TUNE_RECIPES: Final[dict[str, dict[str, object]]] = {
    "rank_v1": {},
    "rank_compact": {"num_leaves": 31, "min_child_samples": 600, "lambda_l2": 8.0},
    "rank_balanced": {"num_leaves": 40, "min_child_samples": 500, "lambda_l1": 0.2},
    "rank_expressive": {"num_leaves": 63, "min_child_samples": 300, "lambda_l2": 8.0},
}
NUM_BOOST_ROUND: Final[int] = 3000
EARLY_STOPPING_ROUNDS: Final[int] = 150
QUICK_NUM_BOOST_ROUND: Final[int] = 200
QUICK_EARLY_STOPPING_ROUNDS: Final[int] = 20
LOG_EVALUATION_PERIOD: Final[int] = 50
MIN_PRECISION_IMPROVEMENT: Final[float] = 0.005
MAX_HIT_RATE_DECLINE: Final[float] = 0.02
BOOTSTRAP_SAMPLES: Final[int] = 1_000
MODEL_FILENAME: Final[str] = "model.txt"
META_FILENAME: Final[str] = "model.meta.json"
PREV_MODEL_FILENAME: Final[str] = "model.prev.txt"
PREV_META_FILENAME: Final[str] = "model.prev.meta.json"
CANDIDATE_MODEL_FILENAME: Final[str] = "model.candidate.txt"
CANDIDATE_META_FILENAME: Final[str] = "model.candidate.meta.json"
QUICK_MODEL_FILENAME: Final[str] = "model.quick.txt"
QUICK_META_FILENAME: Final[str] = "model.quick.meta.json"
RUNS_FILENAME: Final[str] = "train_runs.jsonl"
LAST_RUN_FILENAME: Final[str] = "last_run.json"
FULL_MAX_BIN: Final[int] = 255
FULL_HISTOGRAM_POOL_SIZE: Final[int] = 256
FULL_THREAD_CAP: Final[int] = 2
WEIGHT_ARTIFACT_NAMES: Final[tuple[str, ...]] = (
    MODEL_FILENAME,
    META_FILENAME,
    PREV_MODEL_FILENAME,
    PREV_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    CANDIDATE_META_FILENAME,
    QUICK_MODEL_FILENAME,
    QUICK_META_FILENAME,
)


@dataclass(frozen=True)
class TrainConfig:
    """Filesystem and split settings for one training run."""

    history_path: Path
    output_dir: Path
    train_end: date
    valid_end: date
    weekly: bool
    quick: bool
    top_k: int
    weekly_valid_days: int
    max_positions: int = 3
    account_capital_cny: float = 50_000.0
    execution_costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS
    full: bool = False
    booster_params: dict[str, object] | None = None
    num_boost_round: int | None = None
    early_stopping_rounds: int | None = None
    show_progress: bool = True
    hardware_profile: str = "auto"
    hardware: HardwareProfile | None = None
    recipe: str = "rank_v1"
    prepared_splits: PreparedSplits | None = None
    execution_mode: ExecutionMode = STAGGERED_SLOTS


@dataclass(frozen=True)
class OverwriteDecision:
    """Posterior comparison between a new model and the saved current model."""

    accepted: bool
    reason: str
    new_precision_at_k: float
    old_precision_at_k: float | None
    new_hit_rate_at_k: float
    old_hit_rate_at_k: float | None
    precision_delta_lower_bound: float | None = None
    new_basket_win_rate: float | None = None
    old_basket_win_rate: float | None = None
    net_return_delta_lower_bound: float | None = None

    def as_dict(self) -> dict[str, object]:
        """Return JSON-serializable overwrite fields."""
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "new_precision_at_k": self.new_precision_at_k,
            "old_precision_at_k": self.old_precision_at_k,
            "new_hit_rate_at_k": self.new_hit_rate_at_k,
            "old_hit_rate_at_k": self.old_hit_rate_at_k,
            "precision_delta_lower_bound": self.precision_delta_lower_bound,
            "new_basket_win_rate": self.new_basket_win_rate,
            "old_basket_win_rate": self.old_basket_win_rate,
            "net_return_delta_lower_bound": self.net_return_delta_lower_bound,
        }


@dataclass(frozen=True)
class TrainResult:
    """Summary of one training run and the artifact that was written."""

    mode: TrainMode
    overwrite: OverwriteDecision
    train_rows: int
    train_positives: int
    valid_rows: int
    valid_positives: int
    test_rows: int
    test_positives: int
    best_iteration: int
    valid_metrics: RankingMetrics
    test_metrics: RankingMetrics | None
    valid_trade_metrics: TradeMetrics
    test_trade_metrics: TradeMetrics | None
    valid_auc: float | None
    valid_average_precision: float | None
    model_path: Path
    meta_path: Path
    feature_importance_top20: tuple[tuple[str, float], ...]
    hardware_name: str
    available_ram_bytes: int
    num_threads: int
    max_bin: int
    num_leaves: int
    train_rows_full: int
    negative_per_positive: int | None
    refit_performed: bool
    full: bool
    elapsed_seconds: float


@dataclass(frozen=True)
class PredictResult:
    """Summary of one daily Top-k export."""

    signal_date: date | None
    rows: int
    selected_rows: int
    actionable_rows: int
    output_path: Path
    codes: tuple[str, ...]


def available_tune_recipes() -> tuple[str, ...]:
    """Return the small fixed candidate set used by the offline tuner."""
    return tuple(TUNE_RECIPES)


def tune_limit_up_model(
    config: TrainConfig,
    progress: ProgressCallback | None = None,
) -> tuple[TrainResult, ...]:
    """Run the fixed quick ranking candidates without replacing the current model."""
    if config.full:
        raise ValueError("model tune does not support full training")
    results: list[TrainResult] = []
    recipes = available_tune_recipes()
    recipe_progress = tqdm(
        total=len(recipes), desc="Tuning recipes", unit="recipe", disable=not config.show_progress
    )
    try:
        for recipe in recipes:
            params = dict(LIGHTGBM_TRAIN_PARAMS)
            params.update(TUNE_RECIPES[recipe])
            candidate = TrainConfig(
                history_path=config.history_path,
                output_dir=config.output_dir / "tuning" / recipe,
                train_end=config.train_end,
                valid_end=config.valid_end,
                weekly=False,
                quick=True,
                top_k=config.top_k,
                weekly_valid_days=config.weekly_valid_days,
                max_positions=config.max_positions,
                account_capital_cny=config.account_capital_cny,
                execution_costs=config.execution_costs,
                booster_params=params,
                num_boost_round=config.num_boost_round,
                early_stopping_rounds=config.early_stopping_rounds,
                show_progress=config.show_progress,
                hardware_profile=config.hardware_profile,
                hardware=config.hardware,
                recipe=recipe,
                execution_mode=config.execution_mode,
            )
            results.append(train_limit_up_model(candidate, progress))
            recipe_progress.update(1)
    finally:
        recipe_progress.close()
    return tuple(results)


def decide_overwrite(
    new_metrics: RankingMetrics,
    old_metrics: RankingMetrics | None,
    *,
    precision_delta_lower_bound: float | None = None,
) -> OverwriteDecision:
    """Accept a candidate only after its paired daily ranking evidence passes."""
    if old_metrics is None:
        return OverwriteDecision(
            True,
            "no_current_model",
            new_metrics.precision_at_k,
            None,
            new_metrics.hit_rate_at_k,
            None,
        )
    precision_ok = (
        new_metrics.precision_at_k >= old_metrics.precision_at_k + MIN_PRECISION_IMPROVEMENT - 1e-12
    )
    hit_rate_ok = new_metrics.hit_rate_at_k >= old_metrics.hit_rate_at_k - MAX_HIT_RATE_DECLINE
    bootstrap_ok = precision_delta_lower_bound is not None and precision_delta_lower_bound >= 0.0
    accepted = precision_ok and hit_rate_ok and bootstrap_ok
    return OverwriteDecision(
        accepted,
        "validation_gate_passed" if accepted else "validation_gate_rejected",
        new_metrics.precision_at_k,
        old_metrics.precision_at_k,
        new_metrics.hit_rate_at_k,
        old_metrics.hit_rate_at_k,
        precision_delta_lower_bound,
    )


def train_limit_up_model(
    config: TrainConfig,
    progress: ProgressCallback | None = None,
) -> TrainResult:
    """Train LightGBM, evaluate daily top-k metrics, and apply the overwrite gate.

    Raises:
        ValueError: If exclusive training flags are combined, or the training split is empty.
        FileNotFoundError: If the history CSV is missing.
    """
    started_at = datetime.now(UTC).replace(microsecond=0)
    timer = time.perf_counter()
    mode = _train_mode(config)
    profile = config.hardware or resolve_hardware_profile(config.hardware_profile)
    _emit(progress, _hardware_summary(profile))
    _emit(progress, f"training_mode={mode} full={str(config.full).lower()}")
    splits = config.prepared_splits or prepare_history_splits(
        config.history_path,
        cache_dir=config.output_dir / "cache",
        mode=mode,
        train_end=config.train_end,
        valid_end=config.valid_end,
        weekly_valid_days=config.weekly_valid_days,
        progress=progress,
        show_progress=config.show_progress,
        chunk_rows=profile.csv_chunk_rows,
    )
    _emit(progress, _split_summary(splits))
    if splits.train.rows == 0:
        raise ValueError("training split is empty")
    labeled_train = splits.train.labeled()
    labeled_valid = splits.valid.labeled()
    if labeled_train.rows == 0:
        raise ValueError("training split has no known profitability labels")
    train_full_rows = labeled_train.rows
    ratio = (
        None
        if config.full
        else choose_negative_per_positive(
            labeled_train.rows,
            labeled_train.positives,
            len(FEATURE_COLUMNS),
            profile,
        )
    )
    train = labeled_train
    if ratio is not None:
        train = downsample_train_split(train, ratio)
        _emit(
            progress,
            f"train downsample ratio={ratio} rows={train.rows} "
            f"positives={train.positives} full_rows={train_full_rows}",
        )
    elif config.full:
        _emit(progress, f"full training rows={train.rows} positives={train.positives}")
    params = _booster_params(config, profile)
    _apply_class_weight(params, train)
    num_boost_round, early_stopping_rounds = _round_limits(config, mode)
    stopped = _fit_booster(
        train,
        labeled_valid,
        params=params,
        num_boost_round=num_boost_round,
        early_stopping_rounds=early_stopping_rounds,
        progress=progress,
        use_sequence=config.full,
        show_progress=config.show_progress,
    )
    best_iteration = _effective_iteration(stopped)
    probability_split = splits.probability_calibration.labeled()
    score_calibrator = fit_platt_calibrator(
        _predict_scores(stopped, probability_split.features), probability_split.labels
    )
    valid_metrics = _split_metrics(stopped, splits.valid, config.top_k)
    test_metrics = (
        None if splits.test is None else _split_metrics(stopped, splits.test, config.top_k)
    )
    valid_trade_metrics, valid_summary, valid_details = _split_trade_metrics(
        stopped, splits.valid, config.top_k
    )
    calibration_frame = _portfolio_frame(stopped, splits.calibration, score_calibrator)
    calibration_portfolio = select_probability_threshold(
        calibration_frame,
        max_positions=config.max_positions,
        initial_capital=config.account_capital_cny,
        costs=config.execution_costs,
        execution_mode=config.execution_mode,
    )
    threshold = calibration_portfolio.threshold
    test_portfolio = (
        None
        if splits.test is None or threshold is None
        else simulate_portfolio(
            _portfolio_frame(stopped, splits.test, score_calibrator),
            threshold=threshold,
            max_positions=config.max_positions,
            initial_capital=config.account_capital_cny,
            costs=config.execution_costs,
            execution_mode=config.execution_mode,
        )
    )
    baseline_trade_metrics, baseline_summary, baseline_details = _random_split_trade_metrics(
        splits.valid, config.top_k
    )
    test_trade_result = (
        None if splits.test is None else _split_trade_metrics(stopped, splits.test, config.top_k)
    )
    test_trade_metrics = None if test_trade_result is None else test_trade_result[0]
    valid_scores = _booster_metric_scores(stopped, "valid")
    production = stopped
    refit_performed = False
    importance = _top_importance(production)
    _emit(progress, _importance_summary(importance))
    precision_lower_bound = (
        None
        if mode == "quick"
        else _current_precision_delta_lower_bound(
            config.output_dir, stopped, splits.valid, config.top_k
        )
    )
    decision = (
        OverwriteDecision(
            False,
            "quick_preview",
            valid_metrics.precision_at_k,
            None,
            valid_metrics.hit_rate_at_k,
            None,
        )
        if mode == "quick"
        else _decide_portfolio_overwrite(
            valid_metrics,
            test_portfolio,
            _load_current_metrics(config.output_dir, config.top_k),
            _load_current_portfolio_metrics(config.output_dir),
            precision_delta_lower_bound=precision_lower_bound,
        )
    )
    model_path, meta_path = _persist_run(
        config.output_dir,
        production,
        splits,
        config,
        decision,
        best_iteration,
        valid_metrics,
        test_metrics,
        valid_trade_metrics,
        test_trade_metrics,
        valid_scores,
        importance,
        params,
        {
            "hardware_name": profile.name,
            "available_ram_bytes": profile.available_ram_bytes,
            "train_rows_full": train_full_rows,
            "train_rows_sampled": train.rows,
            "negative_per_positive": ratio,
            "refit_performed": refit_performed,
            "full": config.full,
            "action_probability_threshold": threshold,
            "score_calibration": score_calibrator.as_dict(),
            "calibration_portfolio_metrics": calibration_portfolio.as_dict(),
            "test_portfolio_metrics": None if test_portfolio is None else test_portfolio.as_dict(),
            "max_positions": config.max_positions,
            "account_capital_cny": config.account_capital_cny,
            "model_execution_mode": config.execution_mode,
        },
    )
    _write_trade_outputs(config.output_dir, "valid", valid_summary, valid_details)
    _write_trade_outputs(config.output_dir, "random", baseline_summary, baseline_details)
    if test_trade_result is not None:
        _write_trade_outputs(config.output_dir, "test", test_trade_result[1], test_trade_result[2])
    elapsed_seconds = round(time.perf_counter() - timer, 3)
    _write_run_record(
        config.output_dir,
        {
            "started_at": started_at.isoformat(),
            "finished_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
            "elapsed_seconds": elapsed_seconds,
            "mode": mode,
            "full": config.full,
            "hardware_name": profile.name,
            "available_ram_bytes": profile.available_ram_bytes,
            "params": params,
            "train_rows": train.rows,
            "train_positives": train.positives,
            "train_rows_full": train_full_rows,
            "valid_rows": splits.valid.rows,
            "valid_positives": splits.valid.positives,
            "test_rows": 0 if splits.test is None else splits.test.rows,
            "test_positives": 0 if splits.test is None else splits.test.positives,
            "negative_per_positive": ratio,
            "best_iteration": best_iteration,
            "valid_auc": valid_scores.get("auc"),
            "valid_average_precision": valid_scores.get("average_precision"),
            "valid_ndcg_at_10": valid_scores.get("ndcg@10"),
            "train_group_count": int(_group_sizes(train.signal_dates).size),
            "valid_group_count": int(_group_sizes(splits.valid.signal_dates).size),
            "recipe": config.recipe,
            "valid_metrics": valid_metrics.as_dict(),
            "test_metrics": None if test_metrics is None else test_metrics.as_dict(),
            "valid_trade_metrics": valid_trade_metrics.as_dict(),
            "calibration_portfolio_metrics": calibration_portfolio.as_dict(),
            "test_portfolio_metrics": None if test_portfolio is None else test_portfolio.as_dict(),
            "valid_random_trade_metrics": baseline_trade_metrics.as_dict(),
            "test_trade_metrics": None
            if test_trade_metrics is None
            else test_trade_metrics.as_dict(),
            "overwrite": decision.as_dict(),
            "model_path": str(model_path),
            "meta_path": str(meta_path),
            "refit_performed": refit_performed,
        },
    )
    _emit(
        progress,
        f"model overwrite accepted={str(decision.accepted).lower()} reason={decision.reason} "
        f"elapsed_seconds={elapsed_seconds}",
    )
    return TrainResult(
        mode,
        decision,
        train.rows,
        train.positives,
        splits.valid.rows,
        splits.valid.positives,
        0 if splits.test is None else splits.test.rows,
        0 if splits.test is None else splits.test.positives,
        best_iteration,
        valid_metrics,
        test_metrics,
        valid_trade_metrics,
        test_trade_metrics,
        valid_scores.get("auc"),
        valid_scores.get("average_precision"),
        model_path,
        meta_path,
        importance,
        profile.name,
        profile.available_ram_bytes,
        _param_int(params, "num_threads", profile.num_threads),
        _param_int(params, "max_bin", profile.max_bin),
        _param_int(params, "num_leaves", profile.num_leaves),
        train_full_rows,
        ratio,
        refit_performed,
        config.full,
        elapsed_seconds,
    )


def predict_daily_top_k(
    *,
    daily_path: Path,
    model_path: Path,
    output_path: Path,
    top_k: int,
    max_positions: int = 3,
    available_cash: float = 50_000.0,
    open_positions: int = 0,
    model_meta_path: Path | None = None,
    costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS,
    account_capital_cny: float | None = None,
    execution_mode: ExecutionMode = STAGGERED_SLOTS,
) -> PredictResult:
    """Score an unlabeled daily CSV and write the top-k codes.

    Labels in the daily file are ignored. An empty daily frame writes an empty
    prediction CSV and is treated as a successful empty observation.
    """
    if top_k <= 0 or max_positions <= 0 or available_cash < 0 or open_positions < 0:
        raise ValueError("top_k must be positive")
    if not daily_path.is_file():
        raise FileNotFoundError(f"daily dataset not found: {daily_path}")
    if not model_path.is_file():
        raise FileNotFoundError(f"model artifact not found: {model_path}")
    _validate_prediction_execution_mode(model_meta_path, execution_mode)
    frame = _read_daily_frame(daily_path).copy()
    if frame.empty:
        frame["model_score"] = pd.Series(dtype="float64")
        frame["ranking_score"] = pd.Series(dtype="float64")
        frame["probability"] = pd.Series(dtype="float64")
        empty = rank_top_k(frame, score_column="ranking_score", k=top_k)
        empty = allocate_daily_positions(
            empty,
            threshold=None,
            max_positions=max_positions,
            available_cash=available_cash,
            open_positions=open_positions,
            reference_price_column=REFERENCE_PRICE_COLUMN,
            costs=costs,
            account_capital_cny=account_capital_cny,
            execution_mode=execution_mode,
        )
        write_top_k_prediction(empty, output_path)
        return PredictResult(None, 0, 0, 0, output_path, ())
    booster = lgb.Booster(model_file=str(model_path))
    values = frame.loc[:, list(FEATURE_COLUMNS)].to_numpy(dtype=np.float32, copy=True)
    features = np.ascontiguousarray(np.where(np.isfinite(values), values, np.nan), dtype=np.float32)
    frame["model_score"] = _predict_scores(booster, features)
    frame["ranking_score"] = frame["model_score"]
    frame["probability"] = _load_score_calibrator(model_meta_path).transform(
        frame["model_score"].to_numpy(dtype=np.float64)
    )
    ranked = rank_top_k(frame, score_column="ranking_score", k=top_k)
    threshold = _load_action_threshold(model_meta_path)
    ranked = allocate_daily_positions(
        ranked,
        threshold=threshold,
        max_positions=max_positions,
        available_cash=available_cash,
        open_positions=open_positions,
        reference_price_column=REFERENCE_PRICE_COLUMN,
        costs=costs,
        account_capital_cny=account_capital_cny,
        execution_mode=execution_mode,
    )
    write_top_k_prediction(ranked, output_path)
    signal = pd_to_date(frame["signal_date"].iloc[0])
    codes = tuple(str(code) for code in ranked["ts_code"].tolist())
    return PredictResult(
        signal,
        len(frame.index),
        len(ranked.index),
        int(ranked["is_actionable"].sum()),
        output_path,
        codes,
    )


def _portfolio_frame(
    booster: lgb.Booster,
    split: ModelSplit,
    calibrator: PlattCalibrator | None = None,
) -> pd.DataFrame:
    """Build chronological probability and return rows for threshold calibration."""
    if (
        split.entry_prices is None
        or split.entry_dates is None
        or split.exit_prices is None
        or split.exit_dates is None
    ):
        return pd.DataFrame(
            columns=[
                "signal_date",
                "ts_code",
                "probability",
                "entry_date",
                "entry_price",
                "exit_price",
                "exit_date",
            ]
        )
    scores = _predict_scores(booster, split.features)
    probabilities = (calibrator or PlattCalibrator()).transform(scores)
    return pd.DataFrame(
        {
            "signal_date": split.signal_dates.astype("datetime64[D]"),
            "ts_code": codes_as_text(split.ts_codes),
            "probability": probabilities,
            "entry_date": split.entry_dates.astype("datetime64[D]"),
            "entry_price": split.entry_prices,
            "exit_price": split.exit_prices,
            "exit_date": split.exit_dates.astype("datetime64[D]"),
        }
    )


def _load_action_threshold(meta_path: Path | None) -> float | None:
    """Read the calibrated probability threshold when the matching metadata exists."""
    if meta_path is None or not meta_path.is_file():
        return None
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    value = payload.get("action_probability_threshold") if isinstance(payload, dict) else None
    return float(value) if isinstance(value, int | float) else None


def _validate_prediction_execution_mode(
    meta_path: Path | None, execution_mode: ExecutionMode
) -> None:
    if meta_path is None:
        return
    if not meta_path.is_file():
        raise FileNotFoundError(f"model metadata not found: {meta_path}")
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("model_execution_mode") != execution_mode:
        raise ValueError("model execution mode does not match current configuration")


def _load_score_calibrator(meta_path: Path | None) -> PlattCalibrator:
    if meta_path is None or not meta_path.is_file():
        return PlattCalibrator()
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    value = payload.get("score_calibration") if isinstance(payload, dict) else None
    return calibrator_from_dict(value)


def pd_to_date(value: object) -> date:
    """Convert a CSV date cell to ``date``."""
    return date.fromisoformat(str(value)[:10])


def _train_mode(config: TrainConfig) -> TrainMode:
    if config.weekly and config.quick:
        raise ValueError("weekly and quick training modes are mutually exclusive")
    if config.full and config.quick:
        raise ValueError("full and quick training modes are mutually exclusive")
    if config.weekly:
        return "weekly"
    if config.quick:
        return "quick"
    return "research"


def _booster_params(config: TrainConfig, profile: HardwareProfile) -> dict[str, object]:
    if config.booster_params is not None:
        params = dict(config.booster_params)
        if config.full:
            thread_count = min(profile.num_threads, FULL_THREAD_CAP)
        else:
            thread_count = profile.num_threads
        params.setdefault("num_threads", thread_count)
        if config.full:
            params.setdefault("histogram_pool_size", FULL_HISTOGRAM_POOL_SIZE)
        return params
    params = dict(LIGHTGBM_TRAIN_PARAMS)
    if config.recipe not in TUNE_RECIPES:
        raise ValueError(f"unknown model recipe: {config.recipe}")
    params.update(TUNE_RECIPES[config.recipe])
    if config.full:
        params["num_threads"] = min(profile.num_threads, FULL_THREAD_CAP)
        params["max_bin"] = FULL_MAX_BIN
        params["histogram_pool_size"] = FULL_HISTOGRAM_POOL_SIZE
        return params
    params["num_threads"] = profile.num_threads
    params["max_bin"] = profile.max_bin
    if config.recipe == "rank_v1":
        params["num_leaves"] = profile.num_leaves
        params["min_child_samples"] = profile.min_child_samples
    return params


def _round_limits(config: TrainConfig, mode: TrainMode) -> tuple[int, int]:
    if config.num_boost_round is not None and config.early_stopping_rounds is not None:
        return config.num_boost_round, config.early_stopping_rounds
    if mode == "quick":
        return (
            config.num_boost_round or QUICK_NUM_BOOST_ROUND,
            config.early_stopping_rounds or QUICK_EARLY_STOPPING_ROUNDS,
        )
    return (
        config.num_boost_round or NUM_BOOST_ROUND,
        config.early_stopping_rounds or EARLY_STOPPING_ROUNDS,
    )


def _apply_class_weight(params: dict[str, object], train: ModelSplit) -> None:
    """Balance rare target returns without changing validation or test samples."""
    positives = train.positives
    negatives = train.rows - positives
    if positives > 0 and negatives > 0:
        params["scale_pos_weight"] = negatives / positives


def _fit_booster(
    train: ModelSplit,
    valid: ModelSplit,
    *,
    params: dict[str, object],
    num_boost_round: int,
    early_stopping_rounds: int,
    progress: ProgressCallback | None,
    use_sequence: bool = False,
    show_progress: bool = False,
) -> lgb.Booster:
    _emit(
        progress,
        f"training lightgbm train_rows={train.rows} valid_rows={valid.rows} "
        f"sequence={str(use_sequence).lower()}",
    )
    train_set = _as_dataset(train, params, free_raw_data=True, use_sequence=use_sequence)
    callbacks: list[Callable[..., object]] = []
    progress_bar = _boosting_progress(num_boost_round, show_progress, "Training LightGBM")
    if progress_bar is not None:
        callbacks.append(_boosting_callback(progress_bar))
    else:
        callbacks.append(lgb.log_evaluation(LOG_EVALUATION_PERIOD))
    # 全量评估训练集每轮都要扫千万行，早停只看 valid。
    if valid.rows > 0:
        valid_sets = [
            _as_dataset(
                valid,
                params,
                reference=train_set,
                free_raw_data=False,
                use_sequence=use_sequence,
            )
        ]
        valid_names = ["valid"]
        callbacks.append(lgb.early_stopping(early_stopping_rounds, verbose=not show_progress))
    else:
        valid_sets = [train_set]
        valid_names = ["train"]
    try:
        return lgb.train(
            params,
            train_set,
            num_boost_round=num_boost_round,
            valid_sets=valid_sets,
            valid_names=valid_names,
            callbacks=callbacks,
        )
    finally:
        if progress_bar is not None:
            progress_bar.close()


def _boosting_progress(total: int, enabled: bool, description: str) -> Any | None:
    if not enabled:
        return None
    return tqdm(total=total, desc=description, unit="iter")


def _boosting_callback(progress_bar: object) -> Callable[..., object]:
    completed = 0

    def callback(environment: object) -> None:
        nonlocal completed
        iteration = int(cast(Any, environment).iteration) + 1
        update = max(0, iteration - completed)
        if update:
            cast(Any, progress_bar).update(update)
            completed = iteration

    return callback


def _refit_booster(
    train: ModelSplit,
    valid: ModelSplit,
    *,
    params: dict[str, object],
    num_boost_round: int,
    progress: ProgressCallback | None,
) -> lgb.Booster:
    combined = _concat_splits(train, valid, "train_valid")
    _emit(
        progress,
        f"refitting lightgbm rows={combined.rows} num_boost_round={max(num_boost_round, 1)}",
    )
    return lgb.train(
        params,
        _as_dataset(combined, params, free_raw_data=True),
        num_boost_round=max(num_boost_round, 1),
    )


def _as_dataset(
    split: ModelSplit,
    params: dict[str, object],
    reference: lgb.Dataset | None = None,
    *,
    free_raw_data: bool,
    use_sequence: bool = False,
) -> lgb.Dataset:
    dataset_params: dict[str, object] = {
        "max_bin": params.get("max_bin", 255),
        "feature_pre_filter": params.get("feature_pre_filter", False),
    }
    pool_size = params.get("histogram_pool_size")
    if pool_size is not None:
        dataset_params["histogram_pool_size"] = pool_size
    labels = np.ascontiguousarray(split.labels, dtype=np.float32)
    data: MemmapFeatureSequence | NDArray[np.float32]
    if use_sequence:
        data = MemmapFeatureSequence(split.features)
    else:
        data = np.ascontiguousarray(split.features, dtype=np.float32)
    return lgb.Dataset(
        data,
        label=labels,
        feature_name=list(FEATURE_COLUMNS),
        reference=reference,
        free_raw_data=free_raw_data,
        params=dataset_params,
    )


def _group_sizes(signal_dates: NDArray[np.datetime64]) -> NDArray[np.int32]:
    """Return contiguous per-date ranking groups for an already sorted split."""
    if signal_dates.size == 0:
        return np.empty(0, dtype=np.int32)
    dates = signal_dates.astype("datetime64[D]")
    if np.any(dates[1:] < dates[:-1]):
        raise ValueError("ranking split signal dates must be sorted")
    starts = np.concatenate(([0], np.flatnonzero(dates[1:] != dates[:-1]) + 1))
    stops = np.concatenate((starts[1:], [dates.size]))
    return np.ascontiguousarray(stops - starts, dtype=np.int32)


def _concat_splits(left: ModelSplit, right: ModelSplit, name: str) -> ModelSplit:
    return ModelSplit(
        name,
        np.concatenate([left.signal_dates, right.signal_dates]),
        np.concatenate([left.ts_codes, right.ts_codes]),
        np.concatenate([left.features, right.features], axis=0),
        np.concatenate([left.labels, right.labels]),
        None
        if left.net_returns is None or right.net_returns is None
        else np.concatenate([left.net_returns, right.net_returns]),
        None
        if left.entry_prices is None or right.entry_prices is None
        else np.concatenate([left.entry_prices, right.entry_prices]),
        None
        if left.entry_dates is None or right.entry_dates is None
        else np.concatenate([left.entry_dates, right.entry_dates]),
        None
        if left.exit_prices is None or right.exit_prices is None
        else np.concatenate([left.exit_prices, right.exit_prices]),
        None
        if left.exit_dates is None or right.exit_dates is None
        else np.concatenate([left.exit_dates, right.exit_dates]),
        None
        if left.limit_up_targets is None or right.limit_up_targets is None
        else np.concatenate([left.limit_up_targets, right.limit_up_targets]),
    )


def _split_metrics(booster: lgb.Booster, split: ModelSplit, top_k: int) -> RankingMetrics:
    labeled = split.labeled()
    if labeled.rows == 0:
        return empty_ranking_metrics(top_k)
    scores = _predict_scores(booster, labeled.features)
    return daily_ranking_metrics(
        labeled.signal_dates,
        codes_as_text(labeled.ts_codes),
        scores,
        labeled.labels,
        k=top_k,
    )


def _split_trade_metrics(
    booster: lgb.Booster,
    split: ModelSplit,
    top_k: int,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Score all candidates before evaluating strict executable Top-k baskets."""
    scores = _predict_scores(booster, split.features)
    return top_k_trade_outcomes(
        split.signal_dates,
        codes_as_text(split.ts_codes),
        scores,
        split.net_returns,
        split.limit_up_targets,
        k=top_k,
    )


def _random_split_trade_metrics(
    split: ModelSplit,
    top_k: int,
) -> tuple[TradeMetrics, pd.DataFrame, pd.DataFrame]:
    """Evaluate the deterministic random baseline on the validation universe."""
    return random_top_k_trade_outcomes(
        split.signal_dates,
        codes_as_text(split.ts_codes),
        split.net_returns,
        split.limit_up_targets,
        k=top_k,
    )


def _predict_scores(booster: lgb.Booster, features: NDArray[np.float32]) -> NDArray[np.float64]:
    n_rows = int(features.shape[0]) if features.ndim == 2 else 0
    if n_rows == 0:
        return np.empty(0, dtype=np.float64)
    iteration = _effective_iteration(booster)
    num_iteration = iteration if iteration > 0 else None
    scores = np.empty(n_rows, dtype=np.float64)
    for start in range(0, n_rows, SEQUENCE_BATCH_ROWS):
        stop = min(start + SEQUENCE_BATCH_ROWS, n_rows)
        chunk = np.ascontiguousarray(features[start:stop], dtype=np.float32)
        raw = booster.predict(chunk, num_iteration=num_iteration)
        scores[start:stop] = np.asarray(raw, dtype=np.float64)
    return scores


def _effective_iteration(booster: lgb.Booster) -> int:
    best = int(getattr(booster, "best_iteration", 0) or 0)
    if best > 0:
        return best
    current = getattr(booster, "current_iteration", None)
    if callable(current):
        value = current()
        if value:
            return int(value)
    return int(booster.num_trees())


def _booster_metric_scores(booster: lgb.Booster, dataset_name: str) -> dict[str, float]:
    payload = getattr(booster, "best_score", {})
    if not isinstance(payload, Mapping):
        return {}
    scores = payload.get(dataset_name, {})
    if not isinstance(scores, Mapping):
        return {}
    return {str(key): float(value) for key, value in scores.items()}


def _top_importance(booster: lgb.Booster) -> tuple[tuple[str, float], ...]:
    gain = np.asarray(booster.feature_importance(importance_type="gain"), dtype=np.float64)
    names = [str(name) for name in booster.feature_name()]
    if gain.size == 0 or not names:
        return ()
    order = np.argsort(-gain)[:20]
    return tuple((names[int(index)], float(gain[int(index)])) for index in order)


def _load_current_metrics(output_dir: Path, top_k: int) -> RankingMetrics | None:
    meta_path = output_dir / META_FILENAME
    if not meta_path.is_file():
        return None
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return None
    metrics = payload.get("valid_metrics")
    if not isinstance(metrics, dict):
        return None
    try:
        return RankingMetrics(
            float(metrics["precision_at_k"]),
            float(metrics["hit_rate_at_k"]),
            float(metrics.get("mean_hits_at_k", 0.0)),
            int(metrics.get("days", 0)),
            int(metrics.get("scored_rows", 0)),
            int(metrics.get("k", top_k)),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _load_current_portfolio_metrics(output_dir: Path) -> PortfolioMetrics | None:
    """Load prior final-test portfolio evidence for an equivalent model contract."""
    meta_path = output_dir / META_FILENAME
    if not meta_path.is_file():
        return None
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    metrics = payload.get("test_portfolio_metrics") if isinstance(payload, dict) else None
    if not isinstance(metrics, dict):
        return None
    try:
        threshold = metrics.get("threshold")
        return PortfolioMetrics(
            None if threshold is None else float(threshold),
            float(metrics["terminal_equity"]),
            int(metrics["trade_count"]),
            float(metrics["win_rate"]),
            float(metrics["mean_net_return"]),
            float(metrics["loss_quantile_05"]),
            float(metrics["idle_day_rate"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _decide_portfolio_overwrite(
    new_metrics: RankingMetrics,
    new_portfolio: PortfolioMetrics | None,
    old_metrics: RankingMetrics | None,
    old_portfolio: PortfolioMetrics | None,
    *,
    precision_delta_lower_bound: float | None,
) -> OverwriteDecision:
    """Require a final-test portfolio improvement before replacing formal weights."""
    if old_metrics is None or old_portfolio is None:
        return OverwriteDecision(
            False,
            "no_comparable_current_model",
            new_metrics.precision_at_k,
            None,
            new_metrics.hit_rate_at_k,
            None,
            precision_delta_lower_bound,
            None if new_portfolio is None else new_portfolio.win_rate,
            None,
            None,
        )
    if new_portfolio is None or new_portfolio.trade_count == 0:
        return OverwriteDecision(
            False,
            "final_test_portfolio_unavailable",
            new_metrics.precision_at_k,
            old_metrics.precision_at_k,
            new_metrics.hit_rate_at_k,
            old_metrics.hit_rate_at_k,
            precision_delta_lower_bound,
        )
    return_improvement = new_portfolio.terminal_equity - old_portfolio.terminal_equity
    win_improvement = new_portfolio.win_rate >= old_portfolio.win_rate
    precision_guardrail = new_metrics.precision_at_k >= old_metrics.precision_at_k - 0.02
    accepted = return_improvement > 0 and win_improvement and precision_guardrail
    return OverwriteDecision(
        accepted,
        "final_test_portfolio_gate_passed" if accepted else "final_test_portfolio_gate_rejected",
        new_metrics.precision_at_k,
        old_metrics.precision_at_k,
        new_metrics.hit_rate_at_k,
        old_metrics.hit_rate_at_k,
        precision_delta_lower_bound,
        new_portfolio.win_rate,
        old_portfolio.win_rate,
        return_improvement,
    )


def _write_trade_outputs(
    output_dir: Path,
    split_name: str,
    summary: pd.DataFrame,
    details: pd.DataFrame,
) -> None:
    """Persist reproducible Top-k trade evidence next to one model run."""
    output_dir.mkdir(parents=True, exist_ok=True)
    prefix = "" if split_name == "valid" else f"{split_name}_"
    summary.to_csv(output_dir / f"{prefix}top10_trade_metrics.csv", index=False)
    details.to_csv(output_dir / f"{prefix}top10_trade_details.csv", index=False)


def _current_precision_delta_lower_bound(
    output_dir: Path,
    candidate: lgb.Booster,
    valid: ModelSplit,
    top_k: int,
) -> float | None:
    """Return the paired bootstrap lower bound against the saved model."""
    current_path = output_dir / MODEL_FILENAME
    if not current_path.is_file() or valid.rows == 0:
        return None
    baseline = lgb.Booster(model_file=str(current_path))
    candidate_hits = _daily_top_k_hits(candidate, valid, top_k)
    baseline_hits = _daily_top_k_hits(baseline, valid, top_k)
    if candidate_hits.size == 0 or candidate_hits.shape != baseline_hits.shape:
        return None
    differences = (candidate_hits - baseline_hits) / top_k
    generator = np.random.default_rng(42)
    indices = generator.integers(0, differences.size, size=(BOOTSTRAP_SAMPLES, differences.size))
    estimates = differences[indices].mean(axis=1)
    return float(np.quantile(estimates, 0.05))


def _daily_top_k_hits(booster: lgb.Booster, split: ModelSplit, top_k: int) -> NDArray[np.float64]:
    """Return one Top-k hit count per signal date in stable date order."""
    scores = _predict_scores(booster, split.features)
    frame = pd.DataFrame(
        {
            "signal_date": split.signal_dates.astype("datetime64[D]"),
            "ts_code": codes_as_text(split.ts_codes),
            "ranking_score": scores,
            "label": split.labels,
        }
    )
    ranked = rank_top_k(frame, score_column="ranking_score", k=top_k)
    return ranked.groupby("signal_date", sort=False)["label"].sum().to_numpy(dtype=np.float64)


def _persist_run(
    output_dir: Path,
    booster: lgb.Booster,
    splits: PreparedSplits,
    config: TrainConfig,
    decision: OverwriteDecision,
    best_iteration: int,
    valid_metrics: RankingMetrics,
    test_metrics: RankingMetrics | None,
    valid_trade_metrics: TradeMetrics,
    test_trade_metrics: TradeMetrics | None,
    valid_scores: dict[str, float],
    importance: tuple[tuple[str, float], ...],
    params: dict[str, object],
    extra_meta: dict[str, object],
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    model_name, meta_name = _artifact_names(splits.mode, decision.accepted)
    model_path = output_dir / model_name
    meta_path = output_dir / meta_name
    _save_booster(booster, model_path)
    payload = _meta_payload(
        splits,
        config,
        decision,
        best_iteration,
        valid_metrics,
        test_metrics,
        valid_trade_metrics,
        test_trade_metrics,
        valid_scores,
        importance,
        params,
    )
    payload.update(extra_meta)
    meta_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return model_path, meta_path


def _artifact_names(mode: TrainMode, accepted: bool) -> tuple[str, str]:
    if mode == "quick":
        return QUICK_MODEL_FILENAME, QUICK_META_FILENAME
    return CANDIDATE_MODEL_FILENAME, CANDIDATE_META_FILENAME


def _promote_current(output_dir: Path) -> None:
    current_model = output_dir / MODEL_FILENAME
    current_meta = output_dir / META_FILENAME
    if current_model.is_file():
        os.replace(current_model, output_dir / PREV_MODEL_FILENAME)
    if current_meta.is_file():
        os.replace(current_meta, output_dir / PREV_META_FILENAME)


def _save_booster(booster: lgb.Booster, path: Path) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        booster.save_model(str(temporary))
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _meta_payload(
    splits: PreparedSplits,
    config: TrainConfig,
    decision: OverwriteDecision,
    best_iteration: int,
    valid_metrics: RankingMetrics,
    test_metrics: RankingMetrics | None,
    valid_trade_metrics: TradeMetrics,
    test_trade_metrics: TradeMetrics | None,
    valid_scores: dict[str, float],
    importance: tuple[tuple[str, float], ...],
    params: dict[str, object],
) -> dict[str, object]:
    train_start, train_end = splits.train.date_bounds()
    valid_start, valid_end = splits.valid.date_bounds()
    test_start, test_end = (None, None) if splits.test is None else splits.test.date_bounds()
    return {
        "dataset_version": DATASET_VERSION,
        "dataset_contract_revision": DATASET_CONTRACT_REVISION,
        "mode": splits.mode,
        "schema_fingerprint": splits.schema_fingerprint,
        "top_k": config.top_k,
        "train_start": _iso_date(train_start),
        "train_end": _iso_date(train_end),
        "valid_start": _iso_date(valid_start),
        "valid_end": _iso_date(valid_end),
        "test_start": _iso_date(test_start),
        "test_end": _iso_date(test_end),
        "train_rows": splits.train.rows,
        "train_positives": splits.train.positives,
        "valid_rows": splits.valid.rows,
        "valid_positives": splits.valid.positives,
        "test_rows": 0 if splits.test is None else splits.test.rows,
        "test_positives": 0 if splits.test is None else splits.test.positives,
        "best_iteration": best_iteration,
        "params": params,
        "recipe": config.recipe,
        "score_semantics": "ranking_score",
        "train_group_count": int(_group_sizes(splits.train.signal_dates).size),
        "valid_group_count": int(_group_sizes(splits.valid.signal_dates).size),
        "valid_auc": valid_scores.get("auc"),
        "valid_average_precision": valid_scores.get("average_precision"),
        "valid_ndcg_at_10": valid_scores.get("ndcg@10"),
        "valid_metrics": valid_metrics.as_dict(),
        "test_metrics": None if test_metrics is None else test_metrics.as_dict(),
        "valid_trade_metrics": valid_trade_metrics.as_dict(),
        "test_trade_metrics": None if test_trade_metrics is None else test_trade_metrics.as_dict(),
        "overwrite": decision.as_dict(),
        "feature_importance_top20": [{"name": name, "gain": gain} for name, gain in importance],
        "saved_at": datetime.now(UTC).replace(microsecond=0).isoformat(),
    }


def _read_daily_frame(path: Path) -> pd.DataFrame:
    with path.open("r", encoding="utf-8", newline="") as stream:
        header = stream.readline().strip().split(",")
    if tuple(header) != DATASET_COLUMNS:
        raise ValueError("daily dataset columns do not match the feature registry")
    dtypes = dict.fromkeys(FEATURE_COLUMNS, "float32")
    dtypes["signal_date"] = "string"
    dtypes["ts_code"] = "string"
    dtypes[REFERENCE_PRICE_COLUMN] = "float32"
    dtypes[TARGET_COLUMN] = "float32"
    return pd.read_csv(
        path,
        usecols=list(DATASET_COLUMNS),
        dtype=dtypes,
        na_values=[""],
        keep_default_na=True,
    )


def clear_model_weights(output_dir: Path) -> tuple[str, ...]:
    """Remove saved boosters and metadata, keeping the feature cache.

    Returns:
        Names of files that were deleted.
    """
    removed: list[str] = []
    for name in WEIGHT_ARTIFACT_NAMES:
        path = output_dir / name
        if path.is_file():
            path.unlink()
            removed.append(name)
    return tuple(removed)


def promote_candidate_model(
    output_dir: Path,
    candidate_audit_summary_path: Path,
    formal_audit_summary_path: Path | None = None,
) -> tuple[Path, Path]:
    """Explicitly install a candidate after comparable passing audit evidence."""
    candidate_model = output_dir / CANDIDATE_MODEL_FILENAME
    candidate_meta = output_dir / CANDIDATE_META_FILENAME
    if not candidate_model.is_file() or not candidate_meta.is_file():
        raise FileNotFoundError("candidate model and metadata are required")
    payload = _read_audit_summary(candidate_audit_summary_path)
    if payload.get("model_kind") != "candidate":
        raise ValueError("candidate audit summary must audit the candidate artifact")
    if payload.get("threshold_random_baseline_passed") is not True:
        raise ValueError("audit summary does not pass the threshold random baseline")
    current_model = output_dir / MODEL_FILENAME
    current_meta = output_dir / META_FILENAME
    has_formal = current_model.is_file() or current_meta.is_file()
    if has_formal:
        if not current_model.is_file() or not current_meta.is_file():
            raise ValueError("formal model artifacts are incomplete")
        if formal_audit_summary_path is None:
            raise ValueError("formal audit summary is required to replace a formal model")
        formal_payload = _read_audit_summary(formal_audit_summary_path)
        _validate_comparable_audits(payload, formal_payload)
        candidate_equity = _summary_threshold_equity(payload)
        formal_equity = _summary_threshold_equity(formal_payload)
        if candidate_equity <= formal_equity:
            raise ValueError("candidate threshold terminal equity does not exceed formal model")
        _promote_current(output_dir)
    elif formal_audit_summary_path is not None:
        raise ValueError("formal audit summary requires an existing formal model")
    os.replace(candidate_model, current_model)
    os.replace(candidate_meta, current_meta)
    return current_model, current_meta


def _read_audit_summary(path: Path) -> dict[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("audit summary must be a JSON object")
    return payload


def _validate_comparable_audits(candidate: dict[str, object], formal: dict[str, object]) -> None:
    if formal.get("model_kind") != "formal":
        raise ValueError("formal audit summary must audit the formal artifact")
    for key in ("test_window", "schema_fingerprint", "execution_config"):
        if candidate.get(key) != formal.get(key):
            raise ValueError(f"audit summaries differ on {key}")


def _summary_threshold_equity(payload: dict[str, object]) -> float:
    metrics = payload.get("threshold_top3")
    if not isinstance(metrics, dict):
        raise ValueError("audit summary missing threshold_top3 metrics")
    value = metrics.get("terminal_equity")
    if not isinstance(value, int | float):
        raise ValueError("audit summary has invalid threshold terminal equity")
    return float(value)


def _write_run_record(output_dir: Path, payload: dict[str, object]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / LAST_RUN_FILENAME).write_text(
        json.dumps(payload, indent=2),
        encoding="utf-8",
    )
    with (output_dir / RUNS_FILENAME).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload) + "\n")


def _param_int(params: dict[str, object], key: str, default: int) -> int:
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _hardware_summary(profile: HardwareProfile) -> str:
    gib = 1024**3
    return (
        f"hardware profile={profile.name} "
        f"ram_total_gb={profile.total_ram_bytes / gib:.2f} "
        f"ram_avail_gb={profile.available_ram_bytes / gib:.2f} "
        f"cpu={profile.cpu_count} threads={profile.num_threads} "
        f"max_bin={profile.max_bin} num_leaves={profile.num_leaves} "
        f"refit={str(profile.refit_train_valid).lower()}"
    )


def _split_summary(splits: PreparedSplits) -> str:
    test_rows = 0 if splits.test is None else splits.test.rows
    test_positives = 0 if splits.test is None else splits.test.positives
    return (
        f"split mode={splits.mode} train_rows={splits.train.rows} "
        f"train_positives={splits.train.positives} valid_rows={splits.valid.rows} "
        f"valid_positives={splits.valid.positives} test_rows={test_rows} "
        f"test_positives={test_positives}"
    )


def _importance_summary(importance: tuple[tuple[str, float], ...]) -> str:
    if not importance:
        return "feature_importance_top20=none"
    rendered = ",".join(f"{name}:{gain:.4g}" for name, gain in importance)
    return f"feature_importance_top20={rendered}"


def _iso_date(value: date | None) -> str | None:
    return None if value is None else value.isoformat()


def _emit(progress: ProgressCallback | None, message: str) -> None:
    if progress is not None:
        progress(message)
