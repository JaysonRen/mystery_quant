"""Narrow execution inputs after intents have been frozen from the full universe."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date

import pandas as pd

from mystery_quant.dataset.adaptive_short import make_sessions
from mystery_quant.strategies.adaptive_short import AdaptiveIntent
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session


def intent_sessions(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
    intents: Sequence[AdaptiveIntent],
    check: Callable[[], None],
) -> dict[date, SurgeV2Session]:
    """Keep only frozen codes and D1-D5 dates without compressing missing stock dates."""
    if not intents:
        return {}
    positions = {day: index for index, day in enumerate(calendar)}
    dates = {
        day
        for intent in intents
        for day in calendar[positions[intent.signal_date] + 1 : positions[intent.signal_date] + 6]
    }
    codes = {intent.ts_code for intent in intents}
    narrow = {}
    for name, frame in raw.items():
        check()
        narrow[name] = frame.loc[frame.trade_date.isin(dates) & frame.ts_code.isin(codes)].copy()
    # 观测仍覆盖原分区；没有个股行不能变成已知可交易事件。
    return make_sessions(narrow, observations, calendar)
