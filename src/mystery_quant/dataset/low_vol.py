"""Rolling price windows and stock-narrowed execution reads through repository."""

from collections.abc import Callable
from datetime import date
from typing import Any

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.adaptive_short import make_sessions, month_bounds, read_raw, status_rows
from mystery_quant.factors.low_vol import qualifications
from mystery_quant.selection.adaptive_short_contract import SOURCE_FIELDS
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session

WINDOW_FIELDS = {
    "raw.stock_daily": ("ts_code", "trade_date", "close", "amount"),
    "raw.stock_adj_factor": SOURCE_FIELDS["raw.stock_adj_factor"],
    "raw.stock_suspend": SOURCE_FIELDS["raw.stock_suspend"],
}


class WindowCache:
    """Keep only months overlapping the current 127-date signal window."""

    def __init__(
        self, repository: DataRepository, calendar: tuple[date, ...], check: Callable[[], None]
    ):
        self.repository, self.calendar, self.check = repository, calendar, check
        self.cache: dict[str, Any] = {}

    def read(self, day: date) -> tuple[pd.DataFrame, list[dict[str, Any]], bool]:
        window = tuple(value for value in self.calendar if value <= day)[-127:]
        months = sorted({value.strftime("%Y-%m") for value in window})
        self.cache = {key: value for key, value in self.cache.items() if key in months}
        for name in months:
            self.check()
            if name not in self.cache:
                lo, hi = month_bounds(date.fromisoformat(name + "-01"), day)
                raw, observations, sources = read_raw(
                    self.repository, max(lo, window[0]), hi, self.check, source_fields=WINDOW_FIELDS
                )
                self.cache[name] = (
                    {key: frame[list(WINDOW_FIELDS[key])] for key, frame in raw.items()},
                    observations,
                    sources,
                )
        raw = {
            name: pd.concat([self.cache[m][0][name] for m in months], ignore_index=True)
            for name in WINDOW_FIELDS
        }
        state_fields = {name: SOURCE_FIELDS[name] for name in ("raw.stock_st", "raw.stock_suspend")}
        states, obs, state_sources = read_raw(
            self.repository, day, day, self.check, source_fields=state_fields
        )
        current = raw["raw.stock_daily"].loc[raw["raw.stock_daily"].trade_date.eq(day)]
        status = status_rows(current, states, obs)
        result = qualifications(
            raw["raw.stock_daily"],
            raw["raw.stock_adj_factor"],
            raw["raw.stock_suspend"],
            status,
            self.calendar,
            day,
        )
        sources = [source for month in months for source in self.cache[month][2]] + state_sources
        daily_obs = self.cache[months[-1]][1]["raw.stock_daily"]
        known_universe = (
            bool(
                daily_obs.loc[daily_obs.partition_date.eq(day), "observation_status"]
                .eq("rows_observed")
                .any()
            )
            and len(current) > 0
        )
        return result, sources, known_universe


class ExecutionCache:
    """At most eight stock-month session maps, including delayed exits after T+21."""

    def __init__(
        self,
        repository: DataRepository,
        calendar: tuple[date, ...],
        cutoff: date,
        check: Callable[[], None],
    ):
        self.repository, self.calendar, self.cutoff, self.check = (
            repository,
            calendar,
            cutoff,
            check,
        )
        self.cache: dict[tuple[str, str], dict[date, SurgeV2Session]] = {}
        self.sources: list[dict[str, Any]] = []

    def session(self, code: str, day: date) -> SurgeV2Session:
        key = (code, day.strftime("%Y-%m"))
        if key not in self.cache:
            lo, hi = month_bounds(day, self.cutoff)
            raw, obs, sources = read_raw(self.repository, lo, hi, self.check, code)
            self.cache[key] = make_sessions(raw, obs, self.calendar)
            self.sources.extend(sources)
            if len(self.cache) > 8:
                self.cache.pop(next(iter(self.cache)))
        return self.cache[key].get(day, SurgeV2Session(day, {}, {}))
