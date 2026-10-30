"""One explicit, audited runtime migration; never a general identity override."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from mystery_quant.dataset.capital_growth_artifacts import file_hash, read_json, verify, write_json
from mystery_quant.model.capital_growth import (
    LEGACY_MODEL_IMPLEMENTATION,
    PARAMETERS,
    implementation_identity,
    monthly_split,
)
from mystery_quant.selection.capital_growth_contract import TZ, GrowthError, digest

LEGACY_CODE_DIGEST = "b3bd22c71e25737b0e1137dc7f7dd1ac2a755575e831d2a44e96c7f7aaae6e3b"


def runtime_identity(
    root: Path, current: dict[str, Any], resume: bool, upgrade: bool
) -> tuple[dict[str, Any], dict[str, Any] | None, bool]:
    """Keep the original run identity and require exact registered source/target epochs."""
    if upgrade and (not resume or current["stage"] != "compare"):
        raise GrowthError("runtime upgrade requires an unfinished compare resume")
    if not resume:
        return current, None, False
    saved = read_json(root / "identity.json")
    if saved == current:
        if upgrade:
            raise GrowthError("runtime upgrade is only available for the registered old runtime")
        return saved, None, False
    if {k: v for k, v in saved.items() if k != "code"} != {
        k: v for k, v in current.items() if k != "code"
    } or digest(saved["code"]) != LEGACY_CODE_DIGEST:
        raise GrowthError("stage computation identity changed; runtime upgrade is not compatible")

    def dependencies(code: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in code.items() if "/" not in k}

    if dependencies(saved["code"]) != dependencies(current["code"]):
        raise GrowthError("runtime upgrade dependency identity changed")
    path = root / "runtime-upgrade.json"
    if path.exists():
        record = read_json(path)
        body = {k: v for k, v in record.items() if k != "sha256"}
        if (
            record.get("sha256") != digest(body)
            or record.get("revision") != 1
            or record.get("original_identity") != digest(saved)
            or record.get("from_code") != saved["code"]
            or record.get("to_code") != current["code"]
            or record.get("legacy_model_implementation") != LEGACY_MODEL_IMPLEMENTATION
        ):
            raise GrowthError("runtime upgrade record or target identity mismatch")
        return saved, record, False
    if not upgrade:
        raise GrowthError("stage computation identity changed; use explicit --upgrade-runtime")
    return saved, None, True


def validate_model(
    path: Path,
    identity: dict[str, Any],
    record: dict[str, Any] | None,
    *,
    pending_upgrade: bool = False,
) -> tuple[str, ...]:
    """Accept an old model only if its exact package was retained at the upgrade boundary."""
    package = read_json(path / "model.json")
    metadata = package["metadata"]
    first = date.fromisoformat(metadata["evaluation_start"])
    calendar = tuple(date.fromisoformat(d) for d in identity["calendar"])
    expected_split = {
        k: [d.isoformat() for d in days] for k, days in monthly_split(calendar, first).items()
    }
    route = path.name.split("_h")[0]
    if (
        metadata["input_identity"] != digest(identity)
        or metadata["contract"] != identity["contract"]
        or metadata["recipe_id"] != path.name
        or metadata["evaluation_start"][:7] != path.parent.name
        or metadata["split"] != expected_split
        or metadata["parameters"]
        != (PARAMETERS if route == "lgbm" else {"alpha": 1} if route == "ridge" else {})
        or metadata["num_boost_round"] != (300 if route == "lgbm" else 0)
        or metadata["seed"] != 20261028
        or package["head_hashes"]
        != [file_hash(path / f"head-{i}.txt") for i in range(2 if route == "lgbm" else 0)]
        or any(metadata["dependencies"][p] != version(p) for p in ("numpy", "pandas", "lightgbm"))
        or package["model_id"]
        != digest(
            {
                k: package[k]
                for k in ("metadata", "preprocessing", "coefficients", "calibration", "head_hashes")
            }
        )[:32]
    ):
        raise GrowthError("retained model identity mismatch")
    implementation = metadata["implementation_identity"]
    key = path.parent.name + "/" + path.name
    if implementation == LEGACY_MODEL_IMPLEMENTATION:
        if not pending_upgrade and (
            record is None
            or record["retained_models"].get(key) != file_hash(path / "manifest.json")
        ):
            raise GrowthError("old model was not registered at the runtime upgrade boundary")
        return (LEGACY_MODEL_IMPLEMENTATION,)
    if pending_upgrade or implementation != implementation_identity():
        raise GrowthError("unregistered model implementation identity")
    if record and key in record["retained_models"]:
        raise GrowthError("retained legacy model was replaced")
    return ()


def publish_upgrade(
    root: Path,
    identity: dict[str, Any],
    current: dict[str, Any],
    completed: set[Any],
    previous_hash: str | None,
    check: Callable[[], None],
) -> dict[str, Any]:
    """Publish only after inputs, sources, full day chain and every retained model verify."""
    retained = {}
    for path in sorted((root / "models").glob("*/*/model.json")):
        check()
        verify(path.parent)
        validate_model(path.parent, identity, None, pending_upgrade=True)
        retained[path.parent.parent.name + "/" + path.parent.name] = file_hash(
            path.parent / "manifest.json"
        )
    record = dict(
        revision=1,
        original_identity=digest(identity),
        from_code=identity["code"],
        to_code=current["code"],
        legacy_model_implementation=LEGACY_MODEL_IMPLEMENTATION,
        last_complete_day=max(completed).isoformat() if completed else None,
        prefix_last_payload_sha256=previous_hash,
        retained_models=retained,
        retained_inputs={
            p.parent.parent.name: file_hash(p)
            for p in sorted((root / "blocks").glob("*/input/manifest.json"))
        },
        retained_unavailable={
            p.relative_to(root / "models").as_posix(): file_hash(p)
            for p in sorted((root / "models").glob("*/*-unavailable.json"))
        },
        created_at=datetime.now(TZ),
        reuse_scope="sealed input months, complete day prefix, listed model packages",
    )
    # Hash the same portable representation that is persisted, including ISO time.
    record["created_at"] = record["created_at"].isoformat()
    record["sha256"] = digest(record)
    write_json(root / "runtime-upgrade.json", record)
    return record


def validate_retained(root: Path, record: dict[str, Any], check: Callable[[], None]) -> None:
    """Bind original input manifests, unavailable folds and all retained model packages."""
    for month, expected in record["retained_inputs"].items():
        check()
        path = root / "blocks" / month / "input/manifest.json"
        if (
            not path.resolve().is_relative_to((root / "blocks").resolve())
            or file_hash(path) != expected
        ):
            raise GrowthError("runtime upgrade retained input changed")
    for relative, expected in record["retained_unavailable"].items():
        path = root / "models" / relative
        if (
            not path.resolve().is_relative_to((root / "models").resolve())
            or file_hash(path) != expected
        ):
            raise GrowthError("runtime upgrade unavailable fold changed")
    identity = read_json(root / "identity.json")
    for key, expected in record["retained_models"].items():
        check()
        path = root / "models" / key
        if not path.resolve().is_relative_to((root / "models").resolve()):
            raise GrowthError("runtime upgrade model path invalid")
        verify(path)
        if file_hash(path / "manifest.json") != expected:
            raise GrowthError("runtime upgrade retained model changed")
        validate_model(path, identity, record)


def validate_day_epoch(
    payload: dict[str, Any],
    record: dict[str, Any] | None,
    current_code: dict[str, Any],
    payload_hash: str,
) -> None:
    """A sealed old prefix cannot silently acquire new-runtime days or lose its boundary."""
    if record is None:
        return
    boundary = record["last_complete_day"]
    day = payload["session_date"]
    if boundary is not None and day <= boundary:
        if "runtime_code" in payload:
            raise GrowthError("runtime upgrade prefix epoch mismatch")
        if day == boundary and payload_hash != record["prefix_last_payload_sha256"]:
            raise GrowthError("runtime upgrade prefix hash mismatch")
    elif payload.get("runtime_code") != digest(current_code):
        raise GrowthError("runtime upgrade continuation epoch mismatch")
