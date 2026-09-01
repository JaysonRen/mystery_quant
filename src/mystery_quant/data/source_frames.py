"""Normalize supplier frames according to the registered raw schema."""

from __future__ import annotations

import pandas as pd

from mystery_quant.data.schemas import TableSchema


def normalize_source_frame(frame: pd.DataFrame, schema: TableSchema) -> pd.DataFrame:
    """Keep registered source fields and coerce nullable dates and numbers.

    Business filtering is intentionally outside this function so raw storage
    remains source-faithful and the fetcher can be reused by offline tests.
    """
    result = pd.DataFrame(index=frame.index)
    for column in schema.source_columns:
        if column in frame.columns:
            result[column] = frame[column].copy()
        else:
            result[column] = pd.Series(pd.NA, index=frame.index, dtype="object")
    if "ts_code" in result:
        result["ts_code"] = result["ts_code"].astype("string").str.strip()
    for column in schema.date_columns:
        result[column] = pd.to_datetime(result[column], errors="coerce", format="mixed").dt.date
    for column in schema.numeric_columns:
        result[column] = pd.to_numeric(result[column], errors="coerce")
    return result.loc[:, list(schema.source_columns)].reset_index(drop=True)
