"""Fixed, untuned ranking references for the short-holding study."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mystery_quant.research.short_holding import (
    _normalize_keys,
    _require_columns,
    select_daily_top10,
)


def select_research_rules(frame: pd.DataFrame, seed: int = 20260915) -> dict[str, pd.DataFrame]:
    """Select Top10 for three frozen rules and a reproducible random reference.

    Args:
        frame: Caller-defined historical universe with signal_date, ts_code,
            turnover_rate_free and limit_up_count_10d, all known at signal close.
        seed: Fixed random-reference seed; rows are canonicalized before drawing.

    Returns:
        Four selections. Missing factor values rank last; ties use security code.
        No thresholds, windows or weights are selected using future returns.

    Raises:
        ValueError: Required columns are absent or normalized keys duplicate.
    """
    factors = ["turnover_rate_free", "limit_up_count_10d"]
    _require_columns(frame, {"signal_date", "ts_code", *factors})
    data = _normalize_keys(frame, "signal_date").sort_values(["signal_date", "ts_code"])
    numeric = data[factors].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
    # 缺失因子的百分位固定在末尾，不能用未来表现补选
    percentiles = numeric.groupby(data["signal_date"]).rank(method="average", pct=True).fillna(0)
    scores = {
        "turnover_rate_free": percentiles["turnover_rate_free"],
        "limit_up_count_10d": percentiles["limit_up_count_10d"],
        "equal_rank": percentiles.mean(axis=1).where(numeric.notna().all(axis=1), 0),
        "random": pd.Series(np.random.default_rng(seed).random(len(data)), index=data.index),
    }
    return {
        method: select_daily_top10(data.assign(score=score), "score")
        for method, score in scores.items()
    }
