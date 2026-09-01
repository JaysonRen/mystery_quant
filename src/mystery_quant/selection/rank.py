"""Per-date score ranking for limit-up selection."""

from __future__ import annotations

import pandas as pd

RANK_COLUMN = "rank"


def rank_top_k(
    frame: pd.DataFrame,
    *,
    score_column: str,
    k: int,
    date_column: str = "signal_date",
    code_column: str = "ts_code",
) -> pd.DataFrame:
    """Return the top-k rows per date by score descending, code ascending.

    Args:
        frame: Rows that already contain dates, codes, and scores.
        score_column: Model score column used for ranking.
        k: Maximum number of rows retained for each date.
        date_column: Signal-date column used as the ranking group.
        code_column: Stable tie-break column.

    Returns:
        The selected rows with a 1-based ``rank`` column inserted first.
        An empty input returns an empty frame with ``rank`` added.

    Raises:
        ValueError: If ``k`` is not positive or a required column is missing.
    """
    if k <= 0:
        raise ValueError("k must be positive")
    required = (date_column, code_column, score_column)
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"ranking frame is missing columns: {missing}")
    if frame.empty:
        result = frame.copy()
        result.insert(0, RANK_COLUMN, pd.Series(dtype="int64"))
        return result.reset_index(drop=True)
    ordered = frame.sort_values(
        [date_column, score_column, code_column],
        ascending=[True, False, True],
        kind="mergesort",
    )
    top = ordered.groupby(date_column, sort=False, group_keys=False).head(k).copy()
    top.insert(0, RANK_COLUMN, top.groupby(date_column, sort=False).cumcount() + 1)
    return top.reset_index(drop=True)
