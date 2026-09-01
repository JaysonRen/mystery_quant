"""Prediction CSV export for ranked limit-up selections."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Final
from uuid import uuid4

import pandas as pd

from mystery_quant.selection.rank import RANK_COLUMN

PREDICTION_COLUMNS: Final[tuple[str, ...]] = (
    RANK_COLUMN,
    "ts_code",
    "model_score",
    "ranking_score",
    "probability",
    "is_actionable",
    "action_rank",
    "suggested_amount_cny",
    "suggested_shares",
)


def write_top_k_prediction(frame: pd.DataFrame, path: Path) -> int:
    """Atomically write rank, code, and score rows to CSV.

    Args:
        frame: Ranked prediction rows that include the prediction columns.
        path: Destination CSV path. Parent directories are created.

    Returns:
        Number of written rows, including zero for an empty selection.

    Raises:
        ValueError: If a required prediction column is missing.
        OSError: If the file cannot be written or replaced.
    """
    missing = [column for column in PREDICTION_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"prediction frame is missing columns: {missing}")
    path.parent.mkdir(parents=True, exist_ok=True)
    exported = frame.loc[:, list(PREDICTION_COLUMNS)]
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        exported.to_csv(
            temporary,
            index=False,
            float_format="%.8g",
            lineterminator="\n",
        )
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return len(exported.index)
