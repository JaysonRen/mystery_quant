"""Frozen forward-observation artifacts for swing round2."""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.model.swing_backend import SwingModelError
from mystery_quant.selection.swing_contract import (
    swing_round2_contract_hash,
    swing_semantic_hashes,
)


def freeze_swing_observation(
    settings: Settings,
    *,
    policy_run_id: str,
) -> dict[str, object]:
    """Freeze model, dataset, thresholds, and semantic identities for observation."""
    root = resolve_project_path(settings.swing.output_root)
    expected_hash = swing_round2_contract_hash(settings)
    dataset_pointer = _read_json(root / "datasets" / expected_hash / "current.json")
    if dataset_pointer.get("contract_hash") != expected_hash:
        raise SwingModelError("round2 dataset pointer is required before observation freeze")
    dataset_path = _safe_relative_path(root, dataset_pointer.get("generation_path"))
    dataset_state = _read_json(dataset_path / "state.json")
    if (
        dataset_pointer.get("generation_id") != dataset_state.get("generation_id")
        or dataset_state.get("contract_hash") != expected_hash
    ):
        raise SwingModelError("round2 dataset state is incompatible with its pointer")
    model_pointer_path = root / "models" / "current.json"
    model_pointer = _read_json(model_pointer_path) if model_pointer_path.is_file() else {}
    model_path: Path | None = None
    if model_pointer:
        if (
            model_pointer.get("status") != "published"
            or model_pointer.get("contract_hash") != expected_hash
        ):
            raise SwingModelError("current round2 model pointer is not published")
        model_path = _safe_relative_path(root, model_pointer.get("model_path"))
        metadata = _read_json(model_path / "metadata.json")
        expected_semantic_hashes = swing_semantic_hashes(
            settings,
            data_identity={"source_snapshot_id": dataset_state.get("source_snapshot_id")},
        )
        if (
            metadata.get("contract_hash") != expected_hash
            or metadata.get("generation_id") != dataset_state.get("generation_id")
            or metadata.get("status") != "calibration_supported"
            or metadata.get("semantic_hashes") != expected_semantic_hashes
        ):
            raise SwingModelError("current round2 model is incompatible with the dataset")
    policy_type = "model" if model_pointer else "rule"
    observation_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ-observation")
    observation_root = root / "observations" / observation_id
    freeze_manifest = {
        "observation_id": observation_id,
        "policy_run_id": policy_run_id,
        "frozen_at": datetime.now(UTC).isoformat(),
        "contract_id": "swing_round2_20260921",
        "contract_hash": expected_hash,
        "policy_type": policy_type,
        "semantic_hashes": swing_semantic_hashes(
            settings,
            data_identity={"source_snapshot_id": dataset_state.get("source_snapshot_id")},
        ),
        "dataset_pointer": dataset_pointer,
        "model_pointer": model_pointer,
        "source_cutoff_date": dataset_state.get("source_end_date"),
        "model_file_sha256": _directory_sha256(model_path) if model_path is not None else None,
        "thresholds": {
            "probability_min": settings.swing.model.probability_min,
            "expected_net_return_min": settings.swing.model.expected_net_return_min,
            "calibration_q10_min": settings.swing.model.calibration_q10_min,
        },
        "as_of_rule": "first signal session strictly after frozen_at",
    }
    _write_json_atomic(observation_root / "freeze_manifest.json", freeze_manifest)
    (observation_root / "captures").mkdir(parents=True, exist_ok=True)
    _write_csv(
        observation_root / "manual_decisions.csv",
        [
            "signal_id",
            "decision_at",
            "accepted",
            "rejection_reason",
            "actual_buy_time",
            "actual_buy_price",
            "actual_quantity",
            "actual_sell_time",
            "actual_sell_price",
            "actual_fees",
        ],
        [],
    )
    return {"status": "frozen", "observation_id": observation_id, "root": observation_root}


def capture_swing_observation(
    settings: Settings,
    *,
    observation_id: str,
    as_of_date: date,
) -> dict[str, object]:
    """Record a machine capture before outcome fields are available."""
    root = resolve_project_path(settings.swing.output_root)
    observation_root = _observation_root(root, observation_id)
    manifest = _read_json(observation_root / "freeze_manifest.json")
    if manifest.get("contract_hash") != swing_round2_contract_hash(settings):
        raise SwingModelError("observation freeze contract is incompatible")
    frozen_at = _parse_datetime(manifest.get("frozen_at"))
    if frozen_at is None or as_of_date <= frozen_at.date():
        raise SwingModelError("observation capture must be after the freeze date")
    dataset_pointer = _read_json(
        root / "datasets" / str(manifest["contract_hash"]) / "current.json"
    )
    generation_path = _safe_relative_path(root, dataset_pointer.get("generation_path"))
    calendar_path = generation_path / "calendar.csv"
    calendar = pd.read_csv(calendar_path) if calendar_path.is_file() else pd.DataFrame()
    session_values = calendar.get("session_date")
    session_dates = (
        pd.to_datetime(session_values, errors="coerce").dt.date
        if isinstance(session_values, pd.Series)
        else pd.Series(dtype="object")
    )
    calendar_dates = {value for value in session_dates.dropna() if isinstance(value, date)}
    if as_of_date not in calendar_dates:
        raise SwingModelError("observation capture date is not in the observed dataset calendar")
    capture_path = observation_root / "captures" / f"{as_of_date.isoformat()}.json"
    if capture_path.exists():
        raise SwingModelError("observation capture already exists for this date")
    candidates: list[dict[str, object]] = []
    candidate_status = "unavailable"
    model_pointer = manifest.get("model_pointer")
    model_run_id = model_pointer.get("model_run_id") if isinstance(model_pointer, dict) else None
    if isinstance(model_run_id, str) and model_run_id:
        try:
            from mystery_quant.model.swing_workflow import predict_swing_model

            prediction = predict_swing_model(
                settings,
                model_run_id=model_run_id,
                as_of_date=as_of_date,
            )
            prediction_frame = pd.read_csv(prediction.output_path)
            candidates = [
                {str(key): value for key, value in row.items()}
                for row in prediction_frame.to_dict("records")
            ]
            candidate_status = prediction.status
        except (OSError, ValueError, SwingModelError):
            candidate_status = "unavailable"
    capture = {
        "observation_id": observation_id,
        "as_of_date": as_of_date,
        "captured_at": datetime.now(UTC).isoformat(),
        "source": "machine_proxy",
        "outcome_status": "pending",
        "candidate_status": candidate_status,
        "candidates": candidates,
    }
    _write_json_atomic(capture_path, capture)
    return {"status": "captured", "observation_id": observation_id, "path": capture_path}


def evaluate_swing_observation(
    settings: Settings,
    *,
    observation_id: str,
    as_of_date: date,
) -> dict[str, object]:
    """Summarize captures without replacing unresolved outcomes with losses."""
    root = resolve_project_path(settings.swing.output_root)
    observation_root = _observation_root(root, observation_id)
    manifest = _read_json(observation_root / "freeze_manifest.json")
    if manifest.get("contract_hash") != swing_round2_contract_hash(settings):
        raise SwingModelError("observation freeze contract is incompatible")
    captures = sorted((observation_root / "captures").glob("*.json"))
    forward_dates: set[date] = set()
    machine_completed = 0
    pending = 0
    for path in captures:
        value = _read_json(path)
        capture_date = _date_or_none(value.get("as_of_date"))
        if capture_date is not None and capture_date <= as_of_date:
            forward_dates.add(capture_date)
        if capture_date is None or capture_date > as_of_date:
            continue
        if value.get("outcome_status") == "completed":
            machine_completed += 1
        else:
            pending += 1
    manual_rows = _read_manual_decisions(observation_root / "manual_decisions.csv")
    manual_completed = _manual_completed_count(manual_rows, as_of_date)
    completed = machine_completed + manual_completed
    reasons: list[str] = []
    if len(forward_dates) < settings.swing.research.forward_minimum_sessions:
        reasons.append("insufficient_forward_sessions")
    if completed < settings.swing.research.forward_minimum_trades:
        reasons.append("insufficient_completed_exits")
    result = {
        "observation_id": observation_id,
        "evaluated_at": datetime.now(UTC).isoformat(),
        "as_of_date": as_of_date,
        "capture_count": len(captures),
        "forward_session_count": len(forward_dates),
        "completed_count": completed,
        "machine_proxy_completed_count": machine_completed,
        "manual_completed_count": manual_completed,
        "pending_count": pending,
        "manual_outcome_source": "manual_decisions.csv",
        "reasons": reasons,
        "status": "insufficient_evidence" if reasons else "evaluated",
    }
    _write_json_atomic(observation_root / "evaluation.json", result)
    return result


def _observation_root(root: Path, observation_id: str) -> Path:
    path = (root / "observations" / observation_id).resolve()
    if root.resolve() not in path.parents or not path.is_dir():
        raise SwingModelError("observation does not exist under swing output root")
    return path


def _safe_relative_path(root: Path, value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise SwingModelError("observation pointer path is missing")
    path = (root / value).resolve()
    if Path(value).is_absolute() or root.resolve() not in path.parents or not path.is_dir():
        raise SwingModelError("observation pointer path escapes output root")
    return path


def _directory_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    for child in sorted(path.rglob("*")):
        if child.is_file():
            digest.update(child.relative_to(path).as_posix().encode("utf-8"))
            digest.update(child.read_bytes())
    return digest.hexdigest()


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _date_or_none(value: object) -> date | None:
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _read_manual_decisions(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def _manual_completed_count(rows: list[dict[str, str]], as_of_date: date) -> int:
    count = 0
    for row in rows:
        decision_date = _date_or_none(row.get("decision_at"))
        exit_date = _date_or_none(row.get("actual_sell_time"))
        try:
            exit_price = float(row.get("actual_sell_price", ""))
        except (ValueError, TypeError):
            continue
        if (
            decision_date is not None
            and decision_date <= as_of_date
            and exit_date is not None
            and decision_date <= exit_date <= as_of_date
            and math.isfinite(exit_price)
            and exit_price > 0
        ):
            count += 1
    return count


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise SwingModelError(f"invalid observation artifact: {path.name}") from exc
    if not isinstance(value, dict):
        raise SwingModelError("observation JSON must be an object")
    return value


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with open(handle, "w", encoding="utf-8", newline="") as stream:
            json.dump(value, stream, ensure_ascii=True, indent=2, default=str)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


__all__ = [
    "capture_swing_observation",
    "evaluate_swing_observation",
    "freeze_swing_observation",
]
