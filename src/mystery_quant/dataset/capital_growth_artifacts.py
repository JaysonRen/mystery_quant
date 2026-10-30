"""Finite UTF-8 artifacts, immutable manifests and exact account checkpoints."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import os
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from mystery_quant.dataset.artifacts import replace_with_sharing_retry
from mystery_quant.selection.capital_growth_contract import (
    GrowthAccountState,
    GrowthError,
    GrowthPosition,
)


def clean(value: Any) -> Any:
    """Convert missing values and exact units to portable JSON primitives."""
    if is_dataclass(value) and not isinstance(value, type):
        return clean(asdict(value))
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (Decimal, Path)):
        return str(value)
    if isinstance(value, np.generic):
        return clean(value.item())
    if value is pd.NA or (isinstance(value, float) and math.isnan(value)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        raise GrowthError("nonfinite artifact value")
    return value


def read_json(path: Path) -> dict[str, Any]:
    """Read a finite JSON object; reject nonstandard constants."""

    def reject(value: str) -> Any:
        raise GrowthError("nonfinite JSON constant")

    result = json.loads(path.read_text("utf-8"), parse_constant=reject)
    if not isinstance(result, dict):
        raise GrowthError("JSON object required")
    return result


def write_json(path: Path, value: Any) -> None:
    """Atomically replace a complete finite JSON file."""
    write_text(path, json.dumps(clean(value), ensure_ascii=False, sort_keys=True, allow_nan=False))


def write_text(path: Path, value: str) -> None:
    """Keep prior formal files intact if a Windows replacement fails."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(value)
        stream.flush()
        os.fsync(stream.fileno())
    replace_with_sharing_retry(temporary, path)


def write_csv(path: Path, frame: pd.DataFrame) -> None:
    """Persist authoritative CSV without rounding feature floats."""
    numeric = frame.select_dtypes(include="number")
    if np.isinf(numeric.to_numpy(dtype=float, na_value=np.nan)).any():
        raise GrowthError("infinite CSV value")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    with temporary.open("wb") as binary:
        if path.name.endswith(".gz"):
            with (
                gzip.GzipFile(filename="", fileobj=binary, mode="wb", mtime=0) as zipped,
                io.TextIOWrapper(zipped, encoding="utf-8", newline="") as stream,
            ):
                frame.to_csv(stream, index=False, lineterminator="\n")
        else:
            binary.write(frame.to_csv(index=False, lineterminator="\n").encode("utf-8"))
        binary.flush()
        os.fsync(binary.fileno())
    replace_with_sharing_retry(temporary, path)


def read_csv(path: Path) -> pd.DataFrame:
    """Read identifier strings and ISO dates without lossy type inference."""
    types: dict[str, type] = {"ts_code": str, "units": str, "entry_factor": str, "stop_scaled": str}
    if path.name in ("positions.csv.gz", "fills.csv.gz"):
        types.update(factor=str, quantity=str)
    frame = pd.read_csv(path, dtype=types, low_memory=False)
    for name in frame.columns:
        if name.endswith("_date") and name not in ("calibration_dates",):
            frame[name] = pd.to_datetime(frame[name], errors="raise").dt.date
    return frame


def file_hash(path: Path) -> str:
    """Hash a file using bounded memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def seal(root: Path) -> dict[str, Any]:
    """Install a manifest after all other files have completed."""
    files = {
        p.relative_to(root).as_posix(): {"bytes": p.stat().st_size, "sha256": file_hash(p)}
        for p in sorted(root.rglob("*"))
        if p.is_file() and p != root / "manifest.json" and not p.name.endswith(".tmp")
    }
    payload = {"files": files}
    write_json(root / "manifest.json", payload)
    return payload


def verify(root: Path) -> dict[str, Any]:
    """Validate every listed artifact and reject path traversal or unlisted files."""
    manifest = read_json(root / "manifest.json")
    actual = {
        p.relative_to(root).as_posix()
        for p in root.rglob("*")
        if p.is_file() and p != root / "manifest.json"
    }
    if actual != set(manifest["files"]):
        raise GrowthError("artifact inventory mismatch")
    for relative, expected in manifest["files"].items():
        path = root / relative
        if not path.resolve().is_relative_to(root.resolve()):
            raise GrowthError("artifact path escapes output")
        if path.stat().st_size != expected["bytes"] or file_hash(path) != expected["sha256"]:
            raise GrowthError("artifact content mismatch")
    return manifest


def restore_state(value: dict[str, Any]) -> GrowthAccountState:
    """Restore Decimal units and original column-independent account state."""
    value = dict(value)
    positions = {}
    for code, item in value.pop("positions", {}).items():
        row = dict(item)
        for key in ("units", "entry_factor", "stop_scaled", "last_factor"):
            row[key] = Decimal(row[key]) if row.get(key) is not None else None
        row["entry_date"] = date.fromisoformat(row["entry_date"])
        positions[code] = GrowthPosition(**row)
    return GrowthAccountState(**value, positions=positions)
