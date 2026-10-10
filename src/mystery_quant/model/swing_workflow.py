"""Offline training and prediction orchestration for swing round2 models."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pandas as pd
from loguru import logger

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.model.swing_backend import (
    SwingModelError,
    SwingRecipe,
    fit_swing_pair,
    load_swing_pair,
    prepare_swing_training_frame,
    save_swing_pair,
)
from mystery_quant.model.swing_validation import (
    PlattCalibration,
    fit_swing_calibration,
    fixed_training_windows,
    select_model_candidates,
)
from mystery_quant.selection.swing_contract import (
    SWING_MODEL_FEATURE_COLUMNS,
    swing_round2_contract_hash,
    swing_semantic_hashes,
)
from mystery_quant.utils.adaptive_memory import AdaptiveChunkConfig, read_csv_adaptive
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


@dataclass(frozen=True)
class SwingTrainingResult:
    """Published or rejected model-run artifact summary."""

    status: str
    recipe: str
    model_run_id: str
    output_path: Path
    calibration_status: str
    model_pointer_path: Path | None


@dataclass(frozen=True)
class SwingModelPredictionResult:
    """Historical model prediction artifact summary."""

    status: str
    model_run_id: str
    signal_date: date
    candidate_count: int
    output_path: Path


def train_swing_model(
    settings: Settings,
    *,
    recipe: SwingRecipe,
    cutoff: date,
    progress_callback: ProgressCallback | None = None,
) -> SwingTrainingResult:
    """Train one fixed model pair from the current round2 generation."""
    logger.info("swing-train started recipe={} cutoff={}", recipe, cutoff)
    root, generation, state = _load_round2_generation(settings)
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="dataset-load",
                completed=0,
                total=2,
                unit="file",
                detail="features.csv",
            )
        )
    logger.info("swing-train reading features generation={}", state.get("generation_id"))
    features = _read_features(generation / "features.csv", settings)
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="dataset-load",
                completed=1,
                total=2,
                unit="file",
                detail=f"features_rows={len(features.index)} labels.csv",
            )
        )
    logger.info("swing-train reading labels generation={}", state.get("generation_id"))
    labels = _read_labels(generation / "labels.csv", settings)
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="dataset-load",
                completed=2,
                total=2,
                unit="file",
                detail=f"features_rows={len(features.index)} labels_rows={len(labels.index)}",
            )
        )
    logger.info(
        "swing-train joining training data features_rows={} labels_rows={}",
        len(features.index),
        len(labels.index),
    )
    joined, class_mask, return_mask, signal_dates, _basic = prepare_swing_training_frame(
        features,
        labels,
        cutoff=cutoff,
        breadth_min=settings.swing.market_gate.breadth_min,
        daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
    )
    available_dates = signal_dates.loc[
        signal_dates.map(lambda value: isinstance(value, date) and value <= cutoff)
    ]
    windows = fixed_training_windows(
        available_dates,
        train_sessions=settings.swing.model.train_sessions,
        early_stop_sessions=settings.swing.model.early_stop_sessions,
        calibration_sessions=settings.swing.model.calibration_sessions,
        evaluation_sessions=settings.swing.model.evaluation_sessions,
        minimum_gap_sessions=settings.swing.model.minimum_gap_sessions,
    )
    if not all(windows[key] for key in ("fit", "early_stop", "calibration", "evaluation")):
        raise SwingModelError("round2 fixed windows do not have enough signal sessions")
    logger.info(
        "swing-train windows fit={} early_stop={} calibration={} evaluation={}",
        len(windows["fit"]),
        len(windows["early_stop"]),
        len(windows["calibration"]),
        len(windows["evaluation"]),
    )
    calibration_dates = set(_window_dates(windows["calibration"]))
    if calibration_dates:
        fit_cutoff = min(calibration_dates)
        joined, class_mask, return_mask, signal_dates, _basic = prepare_swing_training_frame(
            features,
            labels,
            cutoff=fit_cutoff,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
        )
        fit_dates = set(_window_dates(windows["fit"]))
        fit_rows = signal_dates.isin(fit_dates)
        joined = joined.loc[fit_rows].copy()
        class_mask = class_mask.loc[fit_rows].copy()
        return_mask = return_mask.loc[fit_rows].copy()
        signal_dates = signal_dates.loc[fit_rows].copy()
    calibration_start = min(_window_dates(windows["calibration"]))
    early_joined, early_class_mask, early_return_mask, early_signal_dates, _ = (
        prepare_swing_training_frame(
            features,
            labels,
            cutoff=calibration_start,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
        )
    )
    early_rows = early_signal_dates.isin(set(_window_dates(windows["early_stop"])))
    early_frame = early_joined.loc[early_rows].copy()
    early_class_mask = early_class_mask.loc[early_rows].copy()
    early_return_mask = early_return_mask.loc[early_rows].copy()
    logger.info(
        "swing-train fit data ready fit_rows={} classification_rows={} return_rows={} "
        "early_stop_rows={}",
        len(joined.index),
        int(class_mask.sum()),
        int(return_mask.sum()),
        len(early_frame.index),
    )
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="model-heads",
                completed=0,
                total=2,
                unit="head",
                detail=f"recipe={recipe}",
            )
        )
    logger.info(
        "swing-train fitting pair recipe={} fit_rows={} early_stop_rows={}",
        recipe,
        len(joined.index),
        len(early_frame.index),
    )
    model = fit_swing_pair(
        joined,
        class_mask,
        return_mask,
        signal_dates,
        recipe=recipe,
        half_life_sessions=settings.swing.model.date_weight_half_life,
        seed=settings.swing.model.seed,
        validation_frame=early_frame,
        validation_classification_mask=early_class_mask,
        validation_return_mask=early_return_mask,
        maximum_rounds=settings.swing.model.lgbm_maximum_rounds,
        early_stopping_rounds=settings.swing.model.lgbm_early_stopping_rounds,
        num_threads=settings.swing.model.lgbm_num_threads,
        learning_rate=settings.swing.model.lgbm_learning_rate,
        num_leaves=settings.swing.model.lgbm_num_leaves,
        max_depth=settings.swing.model.lgbm_max_depth,
        min_data_in_leaf=settings.swing.model.lgbm_min_data_in_leaf,
        max_bin=settings.swing.model.lgbm_max_bin,
        lambda_l1=settings.swing.model.lgbm_lambda_l1,
        lambda_l2=settings.swing.model.lgbm_lambda_l2,
        progress_callback=progress_callback,
    )
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="calibration",
                completed=0,
                total=1,
                unit="stage",
                detail="evaluating calibration window",
            )
        )
    logger.info("swing-train evaluating calibration window")
    evaluation_dates = _window_dates(windows["evaluation"])
    evaluation_start = min(evaluation_dates) if evaluation_dates else cutoff
    calibration_frame = _calibration_frame(
        features,
        labels,
        model,
        _window_dates(windows["calibration"]),
        available_before=evaluation_start,
        breadth_min=settings.swing.market_gate.breadth_min,
        daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
    )
    if calibration_frame.empty:
        calibration = _empty_calibration()
    else:
        raw_probability, raw_return = model.predict(calibration_frame)
        calibration = fit_swing_calibration(
            raw_probability,
            pd.to_numeric(calibration_frame["success_h3"], errors="coerce"),
            raw_return,
            pd.to_numeric(calibration_frame["net_return"], errors="coerce"),
            calibration_frame["signal_date"],
            min_trades=settings.swing.model.calibration_min_trades,
            min_signal_dates=settings.swing.model.calibration_min_signal_dates,
            min_sell_commission_cents=settings.swing.cost.minimum_commission_cents,
            entry_total_cost_cents=pd.to_numeric(
                calibration_frame.get("entry_total_cost_cents", pd.Series(dtype="float64")),
                errors="coerce",
            ),
            entry_known=calibration_frame.get(
                "entry_status", pd.Series(index=calibration_frame.index)
            ).eq("entered"),
        )
        if calibration.status == "calibration_supported" and (
            calibration.calibration_value_lower_bound_q10 is None
            or calibration.calibration_value_lower_bound_q10
            < settings.swing.model.calibration_q10_min
        ):
            calibration = replace(calibration, status="calibration_rejected")
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="calibration",
                completed=1,
                total=1,
                unit="stage",
                detail=f"status={calibration.status} trades={calibration.trade_count}",
            )
        )
    logger.info(
        "swing-train calibration status={} trades={} signal_dates={} value_lower_bound_q10={}",
        calibration.status,
        calibration.trade_count,
        calibration.signal_date_count,
        calibration.calibration_value_lower_bound_q10,
    )
    run_id = _run_id(recipe, swing_round2_contract_hash(settings))
    model_root = root / "models" / recipe
    model_root.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{run_id}.", dir=model_root))
    final_root = model_root / run_id
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="artifact-write",
                completed=0,
                total=1,
                unit="stage",
                detail=f"model_run_id={run_id}",
            )
        )
    logger.info("swing-train writing model artifacts model_run_id={}", run_id)
    try:
        save_swing_pair(model, staging)
        _write_json(
            staging / "calibration.json",
            calibration.as_dict(),
        )
        _write_json(
            staging / "metadata.json",
            {
                **model.metadata(),
                "model_run_id": run_id,
                "contract_id": "swing_round2_20260921",
                "contract_hash": swing_round2_contract_hash(settings),
                "generation_id": state.get("generation_id"),
                "cutoff": cutoff,
                "windows": {
                    key: [str(value) for value in values] for key, values in windows.items()
                },
                "semantic_hashes": swing_semantic_hashes(
                    settings,
                    data_identity={"source_snapshot_id": state.get("source_snapshot_id")},
                ),
                "training_controls": {
                    "maximum_rounds": settings.swing.model.lgbm_maximum_rounds,
                    "early_stopping_rounds": settings.swing.model.lgbm_early_stopping_rounds,
                    "num_threads": settings.swing.model.lgbm_num_threads,
                    "learning_rate": settings.swing.model.lgbm_learning_rate,
                    "num_leaves": settings.swing.model.lgbm_num_leaves,
                    "max_depth": settings.swing.model.lgbm_max_depth,
                    "min_data_in_leaf": settings.swing.model.lgbm_min_data_in_leaf,
                    "max_bin": settings.swing.model.lgbm_max_bin,
                    "lambda_l1": settings.swing.model.lgbm_lambda_l1,
                    "lambda_l2": settings.swing.model.lgbm_lambda_l2,
                },
                "head_masks": {
                    "classification_rows": int(class_mask.sum()),
                    "return_rows": int(return_mask.sum()),
                    "classification_mask_sha256": _mask_hash(class_mask),
                    "return_mask_sha256": _mask_hash(return_mask),
                },
                "calibration": calibration.as_dict(),
                "status": calibration.status,
                "generated_at": datetime.now(UTC).isoformat(),
            },
        )
        final_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, final_root)
    except Exception:
        _remove_directory(staging)
        raise
    pointer_path: Path | None = None
    status = (
        "published"
        if calibration.status == "calibration_supported"
        else (
            "insufficient_evidence"
            if calibration.status.startswith("insufficient_")
            else "research_rejected"
        )
    )
    if status == "published":
        pointer_path = root / "models" / "current.json"
        _write_json_atomic(
            pointer_path,
            {
                "status": "published",
                "model_run_id": run_id,
                "recipe": recipe,
                "contract_hash": swing_round2_contract_hash(settings),
                "model_path": str(final_root.relative_to(root)),
                "published_at": datetime.now(UTC).isoformat(),
            },
        )
    if progress_callback is not None:
        progress_callback(
            ProgressUpdate(
                task="swing-train",
                stage="artifact-write",
                completed=1,
                total=1,
                unit="stage",
                detail=f"status={status}",
            )
        )
    logger.info(
        "swing-train completed status={} recipe={} model_run_id={} calibration={} output={}",
        status,
        recipe,
        run_id,
        calibration.status,
        final_root,
    )
    return SwingTrainingResult(
        status=status,
        recipe=recipe,
        model_run_id=run_id,
        output_path=final_root,
        calibration_status=calibration.status,
        model_pointer_path=pointer_path,
    )


def model_available_date(metadata: Mapping[str, object]) -> date:
    """Return the first signal date after fitting and label-mature calibration.

    Args:
        metadata: Saved model identity with temporal windows and cutoff.

    Returns:
        First registered evaluation date, or the day after an explicit cutoff.

    Raises:
        SwingModelError: Availability evidence is missing or malformed.
    """
    windows = metadata.get("windows")
    evaluation = windows.get("evaluation") if isinstance(windows, dict) else None
    if isinstance(evaluation, list) and evaluation:
        try:
            return min(date.fromisoformat(str(value)) for value in evaluation)
        except ValueError as exc:
            raise SwingModelError("model availability dates are invalid") from exc
    try:
        cutoff = date.fromisoformat(str(metadata.get("cutoff")))
    except ValueError as exc:
        raise SwingModelError("model availability evidence is missing") from exc
    return cutoff + timedelta(days=1)


def predict_swing_model(
    settings: Settings,
    *,
    model_run_id: str,
    as_of_date: date,
) -> SwingModelPredictionResult:
    """Load an explicit model run and publish one historical prediction file."""
    root, generation, state = _load_round2_generation(settings)
    model_root = _find_model_root(root, model_run_id)
    metadata = _read_json(model_root / "metadata.json")
    expected_hashes = swing_semantic_hashes(
        settings,
        data_identity={"source_snapshot_id": state.get("source_snapshot_id")},
    )
    if (
        metadata.get("contract_hash") != swing_round2_contract_hash(settings)
        or metadata.get("generation_id") != state.get("generation_id")
        or metadata.get("status") != "calibration_supported"
        or metadata.get("semantic_hashes") != expected_hashes
    ):
        raise SwingModelError("model run is incompatible with the current round2 generation")
    if as_of_date < model_available_date(metadata):
        raise SwingModelError("model is not available at this signal date")
    model = load_swing_pair(model_root)
    calibration = _load_calibration(model_root / "calibration.json")
    features = _read_features(generation / "features.csv", settings)
    selected = features.loc[
        pd.to_datetime(features["signal_date"], errors="coerce").dt.date.eq(as_of_date)
    ].copy()
    candidates = select_model_candidates(
        selected,
        model,
        calibration,
        probability_min=settings.swing.model.probability_min,
        expected_return_min=settings.swing.model.expected_net_return_min,
        breadth_min=settings.swing.market_gate.breadth_min,
        daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
    )
    candidates["calibration_shadow_entries"] = calibration.classification_count
    candidates["calibration_resolved_entries"] = calibration.trade_count
    candidates["calibration_signal_days"] = calibration.signal_date_count
    candidates["calibration_value_lower_bound_mean"] = calibration.calibration_value_lower_bound
    candidates["calibration_value_lower_bound_q10"] = calibration.calibration_value_lower_bound_q10
    source_snapshot_id = state.get("source_snapshot_id")
    candidates["source_snapshot_id"] = (
        source_snapshot_id if isinstance(source_snapshot_id, str) else pd.NA
    )
    candidates["feature_revision"] = 2
    candidates["model_run_id"] = model_run_id
    candidates["estimate_scope"] = "conditional_entry_and_resolved_return_projection"
    candidates["reference_close_cents"] = pd.NA
    if not candidates.empty and "reference_close_cents" in selected.columns:
        references = selected.loc[
            :, ["signal_date", "ts_code", "reference_close_cents"]
        ].drop_duplicates(["signal_date", "ts_code"])
        candidates = candidates.drop(columns=["reference_close_cents"]).merge(
            references,
            on=["signal_date", "ts_code"],
            how="left",
            validate="one_to_one",
        )
    run_root = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-model-{model_run_id[:12]}"
    output_root = root / "predictions" / run_root / as_of_date.isoformat()
    output_root.mkdir(parents=True, exist_ok=True)
    output_path = output_root / "candidates.csv"
    candidates.to_csv(output_path, index=False, lineterminator="\n")
    return SwingModelPredictionResult(
        status="published" if not candidates.empty else "no_candidates",
        model_run_id=model_run_id,
        signal_date=as_of_date,
        candidate_count=len(candidates.index),
        output_path=output_path,
    )


def _load_round2_generation(settings: Settings) -> tuple[Path, Path, dict[str, object]]:
    root = resolve_project_path(settings.swing.output_root)
    expected_hash = swing_round2_contract_hash(settings)
    pointer = _read_json(root / "datasets" / expected_hash / "current.json")
    if pointer.get("contract_hash") != expected_hash:
        raise SwingModelError("current swing dataset is not a round2 generation")
    generation_path = pointer.get("generation_path")
    generation_id = pointer.get("generation_id")
    if not isinstance(generation_path, str) or not isinstance(generation_id, str):
        raise SwingModelError("round2 dataset pointer is incomplete")
    generation = (root / generation_path).resolve()
    if root.resolve() not in generation.parents or not generation.is_dir():
        raise SwingModelError("round2 dataset path escapes output root")
    state = _read_json(generation / "state.json")
    if state.get("contract_hash") != expected_hash or state.get("generation_id") != generation_id:
        raise SwingModelError("round2 dataset state is incompatible")
    return root, generation, state


def _read_features(path: Path, settings: Settings) -> pd.DataFrame:
    columns = (
        "signal_date",
        "ts_code",
        *SWING_MODEL_FEATURE_COLUMNS,
        "eligibility_status",
        "market_breadth_ma20",
        "market_return_1d",
        "market_return_5d",
        "reference_close_cents",
    )
    return read_csv_adaptive(path, usecols=columns, config=_csv_config(settings))


def _read_labels(path: Path, settings: Settings) -> pd.DataFrame:
    date_columns = (
        "entry_date",
        "first_exit_decision_date",
        "planned_exit_date",
        "actual_exit_date",
        "nominal_h3_deadline",
        "classification_available_date",
        "return_available_date",
        "label_information_date",
        "label_available_at",
    )
    return read_csv_adaptive(
        path,
        dtype=dict.fromkeys(date_columns, "string"),
        config=_csv_config(settings),
    )


def _calibration_frame(
    features: pd.DataFrame,
    labels: pd.DataFrame,
    model: object,
    calibration_dates: Iterable[object],
    *,
    available_before: date,
    breadth_min: float,
    daily_market_return_min: float,
) -> pd.DataFrame:
    dates = set(calibration_dates)
    if not dates:
        return pd.DataFrame()
    parsed_features = pd.to_datetime(features["signal_date"], errors="coerce").dt.date
    selected = features.loc[parsed_features.isin(dates)].copy()
    if selected.empty:
        return pd.DataFrame()
    gate = (
        selected.get("eligibility_status", pd.Series(False, index=selected.index)).eq("eligible")
        & selected.get("market_breadth_ma20", pd.Series(index=selected.index)).ge(breadth_min)
        & selected.get("market_return_1d", pd.Series(index=selected.index)).ge(
            daily_market_return_min
        )
    ).fillna(False)
    selected = selected.loc[gate].copy()
    if selected.empty:
        return pd.DataFrame()
    raw_probability, raw_return = cast(Any, model).predict(selected)
    selected["_raw_probability"] = raw_probability
    selected["_raw_return"] = raw_return
    selected = selected.sort_values(
        ["signal_date", "_raw_return", "_raw_probability", "ts_code"],
        ascending=[True, False, False, True],
        kind="mergesort",
    )
    selected["_raw_rank"] = selected.groupby("signal_date", sort=False).cumcount() + 1
    selected = selected.loc[selected["_raw_rank"].le(5)].copy()
    joined = selected.merge(
        labels,
        on=["signal_date", "ts_code"],
        how="inner",
        validate="one_to_one",
    )
    result = joined.copy()
    classification_available = pd.to_datetime(
        result.get("classification_available_date", pd.Series(index=result.index)),
        errors="coerce",
    ).dt.date
    return_available = pd.to_datetime(
        result.get("return_available_date", pd.Series(index=result.index)),
        errors="coerce",
    ).dt.date
    if "success_h3" in result.columns:
        result.loc[
            classification_available.isna() | classification_available.ge(available_before),
            "success_h3",
        ] = pd.NA
    if "net_return" in result.columns:
        result.loc[
            return_available.isna() | return_available.ge(available_before),
            "net_return",
        ] = pd.NA
    return result


def _empty_calibration() -> PlattCalibration:
    return PlattCalibration(
        1.0,
        0.0,
        0.0,
        0,
        0,
        None,
        None,
        None,
        "insufficient_calibration_evidence",
    )


def _window_dates(values: Iterable[object]) -> tuple[date, ...]:
    """Keep only concrete session dates from the fixed-window contract."""
    return tuple(sorted(value for value in values if isinstance(value, date)))


def _load_calibration(path: Path) -> PlattCalibration:
    value = _read_json(path)
    return PlattCalibration(
        probability_a=float(cast(float, value["probability_a"])),
        probability_b=float(cast(float, value["probability_b"])),
        return_delta=float(cast(float, value["return_delta"])),
        trade_count=int(cast(int, value["trade_count"])),
        signal_date_count=int(cast(int, value["signal_date_count"])),
        resolved_return_mean=_float_or_none(value.get("resolved_return_mean")),
        resolved_return_q10=_float_or_none(value.get("resolved_return_q10")),
        calibration_value_lower_bound=_float_or_none(value.get("calibration_value_lower_bound")),
        status=str(value["status"]),
        calibration_value_lower_bound_q10=_float_or_none(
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


def _find_model_root(root: Path, model_run_id: str) -> Path:
    matches = list((root / "models").glob(f"*/{model_run_id}"))
    if len(matches) != 1 or not matches[0].is_dir():
        raise SwingModelError(f"model run is not uniquely available: {model_run_id}")
    return matches[0]


def _csv_config(settings: Settings) -> AdaptiveChunkConfig:
    memory = settings.memory
    return AdaptiveChunkConfig(
        reserve_bytes=memory.reserve_mib * 1024 * 1024,
        target_fraction=memory.target_fraction,
        min_target_bytes=memory.min_target_mib * 1024 * 1024,
        max_target_bytes=memory.max_target_mib * 1024 * 1024,
        min_units=1,
        max_units=memory.max_csv_rows,
        initial_units=memory.min_csv_rows,
    )


def _run_id(recipe: str, contract_hash: str) -> str:
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')}-{recipe}-{contract_hash[:12]}"


def _mask_hash(mask: pd.Series) -> str:
    values = mask.fillna(False).astype(bool).to_numpy(dtype="uint8")
    return hashlib.sha256(values.tobytes()).hexdigest()


def _read_json(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SwingModelError(f"invalid swing JSON artifact: {path.name}") from exc
    if not isinstance(value, dict):
        raise SwingModelError(f"swing JSON artifact must be an object: {path.name}")
    return value


def _write_json(path: Path, value: object) -> None:
    payload = json.dumps(value, ensure_ascii=True, indent=2, default=str) + "\n"
    path.write_text(payload, encoding="utf-8")


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    _write_json(temporary, value)
    os.replace(temporary, path)


def _remove_directory(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


def _float_or_none(value: object) -> float | None:
    try:
        parsed = float(cast(float, value))
    except (TypeError, ValueError):
        return None
    return parsed if pd.notna(parsed) else None


__all__ = [
    "SwingModelPredictionResult",
    "SwingTrainingResult",
    "predict_swing_model",
    "train_swing_model",
]
