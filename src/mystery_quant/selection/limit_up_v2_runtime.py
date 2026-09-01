"""Prediction, historical audit, forward audit, and explicit v2 promotion."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, cast

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_v2_contract import (
    DATASET_COLUMNS,
    validate_dataset_frame,
)
from mystery_quant.selection.limit_up_v2_metrics import (
    ensemble_percentile_scores,
    paired_moving_block_bootstrap,
    stable_top_k_indices,
)
from mystery_quant.selection.limit_up_v2_store import V2DatasetStore, write_manifest

SHADOW_FILENAME: Final[str] = "forward_shadow.csv"
FORWARD_AUDIT_FILENAME: Final[str] = "forward_audit.json"


@dataclass(frozen=True)
class V2PredictResult:
    """Paths and signal date produced by one shadow prediction."""

    signal_date: str
    candidate_path: Path
    baseline_path: Path
    rows: int


@dataclass(frozen=True)
class V2AuditResult:
    """Saved historical candidate audit summary."""

    candidate_precision_at_10: float
    baseline_precision_at_10: float
    random_mean_precision_at_10: float
    bootstrap_lower_bound: float
    output_path: Path


@dataclass(frozen=True)
class ForwardAuditResult:
    """Forward observation status for an already locked candidate."""

    status: str
    complete_days: int
    candidate_precision_at_10: float | None
    baseline_precision_at_10: float | None
    passed: bool
    output_path: Path


def predict_candidate(
    dataset_dir: Path,
    model_dir: Path,
    prediction_dir: Path,
) -> V2PredictResult:
    """Score latest daily rows and save candidate plus strong-baseline Top10."""
    candidate_dir = model_dir / "candidate"
    meta = _load_json(candidate_dir / "candidate.meta.json")
    dataset_meta = _load_json(dataset_dir / "dataset.manifest.json")
    if dataset_meta.get("feature_contract_fingerprint") != meta.get(
        "contract_fingerprint"
    ) or dataset_meta.get("shared_schema_fingerprint") != meta.get("shared_schema_fingerprint"):
        raise ValueError("current v2 dataset contract does not match the candidate")
    daily_path = dataset_dir / "daily.csv"
    if not daily_path.is_file():
        raise FileNotFoundError(f"v2 daily dataset not found: {daily_path}")
    daily = validate_dataset_frame(pd.read_csv(daily_path).loc[:, list(DATASET_COLUMNS)])
    if daily.empty:
        raise ValueError("v2 daily dataset is empty")
    unique_dates = daily["signal_date"].dt.strftime("%Y-%m-%d").unique()
    if len(unique_dates) != 1:
        raise ValueError("v2 daily dataset must contain exactly one signal date")
    features = _string_tuple(meta, "features")
    missing = [name for name in features if name not in daily.columns]
    if missing:
        raise ValueError(f"v2 daily dataset is missing locked features: {missing}")
    matrix = daily.loc[:, list(features)].to_numpy(dtype=np.float32)
    dates = daily["signal_date"].to_numpy(dtype="datetime64[D]")
    codes = np.asarray(daily["ts_code"].astype(str), dtype="S12")
    candidate_scores = _ensemble_boosters(
        candidate_dir, _string_tuple(meta, "candidate_models"), matrix, dates
    )
    baseline_scores = _ensemble_boosters(
        candidate_dir, _string_tuple(meta, "baseline_models"), matrix, dates
    )
    candidate_top = _top10_frame(daily, codes, candidate_scores, "candidate")
    baseline_top = _top10_frame(daily, codes, baseline_scores, "strong_baseline")
    signal_date = str(unique_dates[0])
    prediction_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = prediction_dir / f"{signal_date}_candidate_top10.csv"
    baseline_path = prediction_dir / f"{signal_date}_baseline_top10.csv"
    _write_csv(candidate_top, candidate_path)
    _write_csv(baseline_top, baseline_path)
    shadow = pd.concat([candidate_top, baseline_top], ignore_index=True)
    shadow["candidate_id"] = str(meta["candidate_id"])
    shadow["lock_date"] = str(meta["lock_date"])
    shadow["contract_fingerprint"] = str(meta["contract_fingerprint"])
    _merge_shadow(candidate_dir / SHADOW_FILENAME, shadow)
    return V2PredictResult(signal_date, candidate_path, baseline_path, 10)


def audit_candidate(
    model_dir: Path,
    *,
    random_samples: int,
) -> V2AuditResult:
    """Recompute historical paired and fixed-seed random evidence."""
    if random_samples <= 0:
        raise ValueError("random_samples must be positive")
    candidate_meta = _load_json(model_dir / "candidate" / "candidate.meta.json")
    daily_path = model_dir / "candidate" / "outer_daily_metrics.csv"
    if not daily_path.is_file():
        raise FileNotFoundError(f"v2 outer daily metrics not found: {daily_path}")
    daily = pd.read_csv(daily_path)
    required = {
        "candidates",
        "positives",
        "positive_rate",
        "candidate_precision_at_10",
        "baseline_precision_at_10",
    }
    if not required.issubset(daily.columns):
        raise ValueError("v2 outer daily metrics use an incompatible contract")
    paired = paired_moving_block_bootstrap(
        daily["candidate_precision_at_10"].to_numpy(dtype=np.float64)
        - daily["baseline_precision_at_10"].to_numpy(dtype=np.float64),
        block_size=20,
        samples=max(1000, random_samples),
        seed=42,
    )
    rng = np.random.default_rng(3407)
    candidates = daily["candidates"].to_numpy(dtype=np.int64)
    positives = daily["positives"].to_numpy(dtype=np.int64)
    random_precision = np.empty(random_samples, dtype=np.float64)
    for sample in range(random_samples):
        hits = rng.hypergeometric(positives, candidates - positives, 10)
        random_precision[sample] = float(np.mean(hits / 10.0))
    output_dir = model_dir / "audits" / "candidate"
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(
        pd.DataFrame({"sample": np.arange(random_samples), "precision_at_10": random_precision}),
        output_dir / "random_top10_samples.csv",
    )
    candidate_precision = float(daily["candidate_precision_at_10"].mean())
    baseline_precision = float(daily["baseline_precision_at_10"].mean())
    random_precision_mean = float(random_precision.mean())
    payload = {
        "candidate_id": candidate_meta["candidate_id"],
        "candidate_precision_at_10": candidate_precision,
        "baseline_precision_at_10": baseline_precision,
        "analytic_random_precision_at_10": float(daily["positive_rate"].mean()),
        "random_sample_mean_precision_at_10": random_precision_mean,
        "random_samples": random_samples,
        "candidate_vs_baseline_bootstrap": _bootstrap_dict(paired),
        "historical_gate_passed": bool(
            cast(dict[str, object], candidate_meta["historical_gate"])["passed"]
        ),
    }
    output_path = output_dir / "audit_summary.json"
    write_manifest(output_path, payload)
    return V2AuditResult(
        candidate_precision,
        baseline_precision,
        random_precision_mean,
        paired.lower_5pct,
        output_path,
    )


def audit_forward(
    dataset_dir: Path,
    model_dir: Path,
    *,
    min_days: int,
) -> ForwardAuditResult:
    """Evaluate only complete post-lock signal days from saved shadow rankings."""
    if min_days < 1:
        raise ValueError("min_days must be positive")
    candidate_dir = model_dir / "candidate"
    meta = _load_json(candidate_dir / "candidate.meta.json")
    shadow_path = candidate_dir / SHADOW_FILENAME
    if not shadow_path.is_file():
        raise FileNotFoundError("no v2 forward shadow predictions have been saved")
    store = V2DatasetStore.load(dataset_dir)
    has_drift = (
        str(meta["contract_fingerprint"]) != str(store.manifest["feature_contract_fingerprint"])
        or str(meta["shared_schema_fingerprint"]) != store.shared.schema_fingerprint
    )
    shadow = pd.read_csv(shadow_path, dtype={"ts_code": "string"})
    shadow = shadow.loc[
        (shadow["candidate_id"] == str(meta["candidate_id"]))
        & (pd.to_datetime(shadow["signal_date"]) > pd.Timestamp(str(meta["lock_date"])))
    ].copy()
    daily = _forward_daily_metrics(store, shadow)
    _write_csv(daily, candidate_dir / "forward_daily_metrics.csv")
    complete_days = len(daily)
    candidate_precision = None if daily.empty else float(daily["candidate_precision_at_10"].mean())
    baseline_precision = None if daily.empty else float(daily["baseline_precision_at_10"].mean())
    passed = bool(
        complete_days >= min_days
        and not has_drift
        and candidate_precision is not None
        and baseline_precision is not None
        and candidate_precision >= baseline_precision
    )
    status = "passed" if passed else "observing"
    if has_drift:
        status = "fingerprint_drift"
    elif complete_days >= min_days and not passed:
        status = "forward_regression"
    payload = {
        "candidate_id": meta["candidate_id"],
        "status": status,
        "passed": passed,
        "minimum_days": min_days,
        "complete_days": complete_days,
        "candidate_precision_at_10": candidate_precision,
        "baseline_precision_at_10": baseline_precision,
        "fingerprint_drift": has_drift,
        "audited_at": datetime.now(UTC).isoformat(),
    }
    output_path = candidate_dir / FORWARD_AUDIT_FILENAME
    write_manifest(output_path, payload)
    return ForwardAuditResult(
        status,
        complete_days,
        candidate_precision,
        baseline_precision,
        passed,
        output_path,
    )


def promote_candidate(model_dir: Path) -> tuple[Path, Path]:
    """Explicitly install a historically and forward-qualified v2 candidate."""
    candidate_dir = model_dir / "candidate"
    meta = _load_json(candidate_dir / "candidate.meta.json")
    audit = _load_json(candidate_dir / FORWARD_AUDIT_FILENAME)
    if audit.get("candidate_id") != meta.get("candidate_id") or not bool(audit.get("passed")):
        raise ValueError("v2 candidate has no passing matching forward audit")
    historical = meta.get("historical_gate")
    if not isinstance(historical, dict) or not bool(historical.get("passed")):
        raise ValueError("v2 candidate has no passing historical gate")
    formal_dir = model_dir / "formal"
    formal_dir.mkdir(parents=True, exist_ok=True)
    installed: list[str] = []
    for name in _string_tuple(meta, "candidate_models"):
        _atomic_copy(candidate_dir / name, formal_dir / name)
        installed.append(name)
    formal_meta = dict(meta)
    formal_meta.update(
        {
            "artifact_kind": "formal",
            "models": installed,
            "promoted_at": datetime.now(UTC).isoformat(),
            "forward_audit": audit,
        }
    )
    meta_path = formal_dir / "formal.meta.json"
    write_manifest(meta_path, formal_meta)
    return formal_dir, meta_path


def _ensemble_boosters(
    model_dir: Path,
    names: tuple[str, ...],
    matrix: NDArray[np.float32],
    dates: NDArray[np.datetime64],
) -> NDArray[np.float64]:
    if len(names) != 3:
        raise ValueError("v2 ensemble must contain exactly three models")
    raw = np.empty((len(matrix), len(names)), dtype=np.float64)
    for index, name in enumerate(names):
        path = model_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"v2 ensemble model not found: {path}")
        raw[:, index] = np.asarray(lgb.Booster(model_file=str(path)).predict(matrix))
    return ensemble_percentile_scores(dates, raw)


def _top10_frame(
    daily: pd.DataFrame,
    codes: NDArray[np.bytes_],
    scores: NDArray[np.float64],
    model_kind: str,
) -> pd.DataFrame:
    selected = stable_top_k_indices(scores, codes)
    result = daily.iloc[selected].loc[:, ["signal_date", "ts_code", "signal_close"]].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"]).dt.strftime("%Y-%m-%d")
    result.insert(2, "rank", np.arange(1, 11, dtype=np.int8))
    result["rank_score"] = scores[selected]
    result["score_type"] = "within_day_percentile_rank"
    result["model_kind"] = model_kind
    return result


def _merge_shadow(path: Path, rows: pd.DataFrame) -> None:
    rows = rows.copy()
    rows["signal_date"] = pd.to_datetime(rows["signal_date"]).dt.strftime("%Y-%m-%d")
    if path.is_file():
        existing = pd.read_csv(path, dtype={"ts_code": "string"})
        existing["signal_date"] = pd.to_datetime(existing["signal_date"]).dt.strftime("%Y-%m-%d")
        keys = rows.loc[:, ["signal_date", "model_kind"]].drop_duplicates()
        existing = existing.merge(
            keys.assign(_replace=1),
            on=["signal_date", "model_kind"],
            how="left",
        )
        existing = existing.loc[existing["_replace"].isna()].drop(columns="_replace")
        rows = pd.concat([existing, rows], ignore_index=True)
    rows = rows.sort_values(["signal_date", "model_kind", "rank"], kind="mergesort")
    _write_csv(rows, path)


def _forward_daily_metrics(store: V2DatasetStore, shadow: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "signal_date",
        "candidate_precision_at_10",
        "baseline_precision_at_10",
        "candidate_hits_at_10",
        "baseline_hits_at_10",
    ]
    if shadow.empty:
        return pd.DataFrame(columns=columns)
    dates = store.signal_dates.astype("datetime64[D]", copy=False)
    rows: list[dict[str, object]] = []
    for signal_date, group in shadow.groupby("signal_date", sort=True):
        value = np.datetime64(str(signal_date), "D")
        start = int(dates.searchsorted(value, side="left"))
        stop = int(dates.searchsorted(value, side="right"))
        if start == stop or not bool(np.isin(store.labels[start:stop], (0, 1)).all()):
            continue
        kinds = set(group["model_kind"].astype(str))
        if kinds != {"candidate", "strong_baseline"}:
            continue
        day_codes = store.ts_codes[start:stop]
        day_labels = store.labels[start:stop]
        metrics: dict[str, int] = {}
        is_complete = True
        for kind in ("candidate", "strong_baseline"):
            selected_codes = np.asarray(
                group.loc[group["model_kind"] == kind].sort_values("rank")["ts_code"].astype(str),
                dtype="S12",
            )
            if len(selected_codes) != 10:
                is_complete = False
                break
            positions = day_codes.searchsorted(selected_codes)
            if bool((positions >= len(day_codes)).any()) or not np.array_equal(
                day_codes[positions], selected_codes
            ):
                is_complete = False
                break
            metrics[kind] = int(day_labels[positions].sum())
        if is_complete:
            rows.append(
                {
                    "signal_date": str(signal_date),
                    "candidate_precision_at_10": metrics["candidate"] / 10.0,
                    "baseline_precision_at_10": metrics["strong_baseline"] / 10.0,
                    "candidate_hits_at_10": metrics["candidate"],
                    "baseline_hits_at_10": metrics["strong_baseline"],
                }
            )
    return pd.DataFrame(rows, columns=columns)


def _string_tuple(payload: dict[str, object], key: str) -> tuple[str, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"v2 metadata field {key} must be a string list")
    return tuple(value)


def _load_json(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise FileNotFoundError(f"v2 metadata not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"v2 metadata must be a JSON object: {path}")
    return cast(dict[str, object], payload)


def _bootstrap_dict(interval: object) -> dict[str, object]:
    return {
        key: getattr(interval, key)
        for key in ("mean", "lower_5pct", "median", "upper_95pct", "samples", "block_size")
    }


def _write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        frame.to_csv(temporary, index=False, date_format="%Y-%m-%d", lineterminator="\n")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _atomic_copy(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"v2 model artifact not found: {source}")
    temporary = destination.with_name(f".{destination.name}.tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
