"""Pure v2 daily ranking frame construction."""

from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_v2_metrics import stable_top_k_indices


def top10_frame(
    daily: pd.DataFrame,
    codes: NDArray[np.bytes_],
    scores: NDArray[np.float64],
    model_kind: str,
) -> pd.DataFrame:
    """Build the fixed-size v2 Top10 result for one signal date."""
    selected = stable_top_k_indices(scores, codes)
    result = daily.iloc[selected].loc[:, ["signal_date", "ts_code", "signal_close"]].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"]).dt.strftime("%Y-%m-%d")
    result.insert(2, "rank", np.arange(1, 11, dtype=np.int8))
    result["rank_score"] = scores[selected]
    result["score_type"] = "within_day_percentile_rank"
    result["model_kind"] = model_kind
    return result
