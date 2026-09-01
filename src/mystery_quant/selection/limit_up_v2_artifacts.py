"""Atomic file operations used by the v2 runtime and training flows."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import cast

import pandas as pd


def load_json(path: Path) -> dict[str, object]:
    """Read one required JSON object artifact."""
    if not path.is_file():
        raise FileNotFoundError(f"v2 metadata not found: {path}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"v2 metadata must be a JSON object: {path}")
    return cast(dict[str, object], payload)


def write_csv(
    frame: pd.DataFrame,
    path: Path,
    *,
    date_format: str | None = None,
) -> None:
    """Write and atomically install one v2 CSV artifact."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        frame.to_csv(
            temporary,
            index=False,
            date_format=date_format,
            lineterminator="\n",
        )
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def atomic_copy(source: Path, destination: Path) -> Path:
    """Copy one existing artifact and atomically install the destination."""
    temporary = destination.with_name(f".{destination.name}.tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return destination


def merge_shadow_rows(path: Path, rows: pd.DataFrame) -> None:
    """Replace one model/date partition in a forward shadow CSV."""
    prepared = rows.copy()
    prepared["signal_date"] = pd.to_datetime(prepared["signal_date"]).dt.strftime("%Y-%m-%d")
    if path.is_file():
        existing = pd.read_csv(path, dtype={"ts_code": "string"})
        existing["signal_date"] = pd.to_datetime(existing["signal_date"]).dt.strftime("%Y-%m-%d")
        keys = prepared.loc[:, ["signal_date", "model_kind"]].drop_duplicates()
        existing = existing.merge(
            keys.assign(_replace=1),
            on=["signal_date", "model_kind"],
            how="left",
        )
        existing = existing.loc[existing["_replace"].isna()].drop(columns="_replace")
        prepared = pd.concat([existing, prepared], ignore_index=True)
    prepared = prepared.sort_values(
        ["signal_date", "model_kind", "rank"],
        kind="mergesort",
    )
    write_csv(prepared, path, date_format="%Y-%m-%d")
