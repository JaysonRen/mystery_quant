"""Target Shanghai and Shenzhen A-share universe predicates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

import pandas as pd

TARGET_STOCK_CODE_PATTERN: Final[str] = r"^((00|30)[0-9]{4}[.]SZ|(60|68)[0-9]{4}[.]SH)$"


@dataclass(frozen=True)
class StockUniverseFilterResult:
    """A filtered raw page and the number of excluded supplier rows."""

    frame: pd.DataFrame
    rows_filtered: int


def filter_target_stock_rows(frame: pd.DataFrame) -> StockUniverseFilterResult:
    """Keep only target Shanghai and Shenzhen A-share codes."""
    if "ts_code" not in frame.columns:
        return StockUniverseFilterResult(frame.copy(), 0)
    mask = frame["ts_code"].astype("string").str.fullmatch(TARGET_STOCK_CODE_PATTERN, na=False)
    filtered = frame.loc[mask].reset_index(drop=True)
    return StockUniverseFilterResult(filtered, len(frame.index) - len(filtered.index))
