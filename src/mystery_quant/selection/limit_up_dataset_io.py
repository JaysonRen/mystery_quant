"""Atomic CSV input/output for the canonical v1 dataset."""

from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import TextIO
from uuid import uuid4

import pandas as pd

from mystery_quant.selection.limit_up_dataset_contract import (
    DATASET_COLUMNS,
    validate_dataset_frame,
)


def write_atomic_dataset_csv(frame: pd.DataFrame, output_path: Path) -> None:
    """Write a validated dataset CSV and atomically install it."""
    prepared = validate_dataset_frame(frame)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid4().hex}.tmp")
    try:
        write_dataset_csv(prepared, temporary)
        validate_dataset_csv_header(temporary)
        os.replace(temporary, output_path)
    except (OSError, ValueError):
        temporary.unlink(missing_ok=True)
        raise


def write_dataset_csv(frame: pd.DataFrame, output_path: Path) -> None:
    """Write one already validated dataset frame with the shared wire format."""
    with output_path.open("w", encoding="utf-8", newline="") as stream:
        write_dataset_csv_stream(frame, stream, include_header=True)


def write_dataset_csv_stream(
    frame: pd.DataFrame,
    stream: TextIO,
    *,
    include_header: bool,
) -> None:
    """Write dataset rows to an existing text stream using the shared format."""
    frame.to_csv(
        stream,
        index=False,
        header=include_header,
        na_rep="",
        date_format="%Y-%m-%d",
        float_format="%.8g",
        lineterminator="\n",
    )


def validate_dataset_csv_header(path: Path) -> None:
    """Raise when a dataset CSV does not expose the registered columns."""
    with path.open("r", encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        try:
            header = tuple(next(reader))
        except StopIteration as exc:
            raise ValueError("dataset CSV is empty") from exc
    if header != DATASET_COLUMNS:
        raise ValueError("dataset CSV header does not match the feature registry")
