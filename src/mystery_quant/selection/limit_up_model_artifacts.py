"""Filesystem boundaries for v1 model artifacts and daily input data."""

from __future__ import annotations

import json
import os
from pathlib import Path

import lightgbm as lgb
import pandas as pd

from mystery_quant.selection.limit_up_candidates import TARGET_COLUMN
from mystery_quant.selection.limit_up_dataset import (
    DATASET_COLUMNS,
    FEATURE_COLUMNS,
    REFERENCE_PRICE_COLUMN,
)
from mystery_quant.selection.limit_up_model_parameters import (
    CANDIDATE_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    META_FILENAME,
    MODEL_FILENAME,
    PREV_META_FILENAME,
    PREV_MODEL_FILENAME,
    QUICK_META_FILENAME,
    QUICK_MODEL_FILENAME,
    WEIGHT_ARTIFACT_NAMES,
)
from mystery_quant.selection.limit_up_split_types import TrainMode


def artifact_names(mode: TrainMode, accepted: bool) -> tuple[str, str]:
    """Return the model and metadata names for one training result."""
    del accepted
    if mode == "quick":
        return QUICK_MODEL_FILENAME, QUICK_META_FILENAME
    return CANDIDATE_MODEL_FILENAME, CANDIDATE_META_FILENAME


def save_booster(booster: lgb.Booster, path: Path) -> None:
    """Atomically save a LightGBM booster beside its final artifact path."""
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        booster.save_model(str(temporary))
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def read_daily_frame(path: Path) -> pd.DataFrame:
    """Read a daily dataset using the canonical feature registry."""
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


def _promote_current(output_dir: Path) -> None:
    current_model = output_dir / MODEL_FILENAME
    current_meta = output_dir / META_FILENAME
    if current_model.is_file():
        os.replace(current_model, output_dir / PREV_MODEL_FILENAME)
    if current_meta.is_file():
        os.replace(current_meta, output_dir / PREV_META_FILENAME)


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
