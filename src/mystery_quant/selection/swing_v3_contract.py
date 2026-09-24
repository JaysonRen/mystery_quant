"""Frozen plan and source identities for the independent swing economic study."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import date
from pathlib import Path

import pandas as pd

from mystery_quant.config import SwingV3Settings

_V3_CODE = (
    "selection/swing_v3_contract.py",
    "selection/swing_v3_workflow.py",
    "selection/swing_v3_pilot.py",
    "selection/swing_audit.py",
    "factors/swing_v3_features.py",
    "model/swing_v3.py",
    "research/swing_v3_evidence.py",
    "strategies/swing.py",
    "strategies/swing_policy.py",
    "cli/swing_v3_workflows.py",
)


def locate_generation(output_root: Path, generation_id: str) -> Path:
    """Find exactly one completed generation under the existing dataset contracts."""
    if not generation_id or any(char in generation_id for char in "/\\."):
        raise ValueError("invalid generation id")
    matches = list((output_root / "datasets").glob(f"*/generations/{generation_id}"))
    if len(matches) != 1:
        raise ValueError("generation must identify exactly one local dataset")
    generation = matches[0]
    manifest = json.loads((generation / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "completed" or manifest.get("generation_id") != generation_id:
        raise ValueError("generation is not completed or has a mismatched identity")
    return generation


def create_v3_plan(
    settings: SwingV3Settings, swing_root: Path, generation_id: str, cutoff: date
) -> Path:
    """Freeze actual market sessions and input identity without reading large CSVs."""
    generation = locate_generation(swing_root, generation_id)
    manifest = json.loads((generation / "manifest.json").read_text(encoding="utf-8"))
    calendar_file = generation / manifest["calendar_path"]
    calendar = pd.read_csv(calendar_file, usecols=["session_date"], dtype=str)[
        "session_date"
    ].tolist()
    if len(calendar) != len(set(calendar)) or calendar != sorted(calendar):
        raise ValueError("generation calendar must be ordered and unique")
    if cutoff.isoformat() not in calendar:
        raise ValueError("cutoff is absent from the observed generation calendar")
    signal_sessions = [day for day in calendar if day <= cutoff.isoformat()]
    required = (
        settings.model.fit_sessions
        + settings.model.calibration_a_sessions
        + settings.model.calibration_b_sessions
        + settings.model.evaluation_sessions
        + 3 * settings.model.gap_sessions
        + (settings.model.evaluation_folds - 1) * settings.model.evaluation_sessions
    )
    if len(signal_sessions) < required:
        raise ValueError("insufficient market sessions for frozen three-fold plan")
    start = len(signal_sessions) - required
    folds = []
    for offset in range(settings.model.evaluation_folds):
        base = start + offset * settings.model.evaluation_sessions
        cursor = base
        windows = {}
        for name, length in (
            ("fit", settings.model.fit_sessions),
            ("calibration_a", settings.model.calibration_a_sessions),
            ("calibration_b", settings.model.calibration_b_sessions),
            ("evaluation", settings.model.evaluation_sessions),
        ):
            windows[name] = {
                "start": signal_sessions[cursor],
                "end": signal_sessions[cursor + length - 1],
                "start_index": cursor,
                "end_index_exclusive": cursor + length,
            }
            cursor += length + (settings.model.gap_sessions if name != "evaluation" else 0)
        windows["model_age_sessions"] = (
            windows["evaluation"]["start_index"] - windows["fit"]["end_index_exclusive"] + 1
        )
        folds.append(windows)
    source = {
        "generation_id": generation_id,
        "source_snapshot_id": json.loads(
            (generation / "state.json").read_text(encoding="utf-8")
        ).get("source_snapshot_id"),
        "contract_hash": manifest["contract_hash"],
        "source_fingerprints": manifest.get("source_fingerprints", {}),
        "calendar_hash": hashlib.sha256(calendar_file.read_bytes()).hexdigest(),
        "source_consumed_partitions_hash": hashlib.sha256(
            json.dumps(manifest.get("source_fingerprints", {}), sort_keys=True).encode()
        ).hexdigest(),
    }
    code_hasher = hashlib.sha256()
    source_root = Path(__file__).resolve().parents[1]
    for name in _V3_CODE:
        file = source_root / name
        code_hasher.update(name.encode("utf-8"))
        code_hasher.update(file.read_bytes())
    economic = settings.model_dump(mode="json", exclude={"resources", "output_root", "enabled"})
    identity = {
        "contract_id": settings.contract_id,
        "source": source,
        "economic": economic,
        "cutoff": cutoff.isoformat(),
        "code_content_hash": code_hasher.hexdigest(),
    }
    plan_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]
    target = swing_root / "v3" / "plans" / plan_id / "plan.json"
    if target.exists():
        if json.loads(target.read_text(encoding="utf-8"))["identity"] != identity:
            raise ValueError("existing plan identity mismatch")
        return target
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    diff = subprocess.run(
        ["git", "diff", "--binary", "--", "src/mystery_quant"],
        capture_output=True,
        check=True,
    ).stdout
    payload = {
        "plan_id": plan_id,
        "identity": identity,
        "generation_path": str(generation.resolve()),
        "calendar_quality": "observed_calendar_only",
        "calendar_end": calendar[-1],
        "folds": folds,
        "code_commit": commit,
        "worktree_diff_hash": hashlib.sha256(diff).hexdigest(),
        "resource_budget": settings.resources.model_dump(mode="json"),
        "source_read_bytes_estimate": sum(
            (generation / manifest[key]).stat().st_size
            for key in ("features_path", "labels_path")
            if key in manifest
        ),
        "execution_status": "completed",
        "research_decision": "not_evaluated",
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)
    return target
