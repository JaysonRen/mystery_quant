"""Bounded raw consumption and separated signal, label and execution paths."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, cast

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.adaptive_short import read_raw
from mystery_quant.factors.capital_growth import build_features
from mystery_quant.selection.capital_growth_contract import (
    HORIZONS,
    SOURCE_FIELDS,
    GrowthError,
    GrowthWindowEvent,
)


def cents(value: Any) -> int | None:
    """Convert a positive finite yuan price to cents."""
    if pd.isna(value):
        return None
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        return None
    return int((number * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def month_dates(calendar: tuple[date, ...], month: str) -> tuple[date, ...]:
    """Return dates from one ISO month."""
    return tuple(d for d in calendar if d.isoformat().startswith(month))


class GrowthInputs:
    """Reuse one bounded signal/endpoint month, never a full historical wide table."""

    def __init__(
        self,
        repository: DataRepository,
        calendar: tuple[date, ...],
        cutoff: date,
        check: Callable[[], None] = lambda: None,
    ) -> None:
        self.repository, self.calendar, self.cutoff, self.check = (
            repository,
            calendar,
            cutoff,
            check,
        )
        self.sources: list[dict[str, Any]] = []
        self.execution_cache: (
            tuple[str, dict[str, pd.DataFrame], dict[str, pd.DataFrame]] | None
        ) = None

    def _read(
        self,
        start: date,
        end: date,
        fields: dict[str, tuple[str, ...]],
        code: str | None = None,
    ) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
        if end > self.cutoff or start > end:
            raise GrowthError("input exceeds frozen stage cutoff")
        raw, obs, sources = read_raw(
            self.repository,
            start,
            end,
            self.check,
            code,
            source_fields=fields,
            project_fields=True,
        )
        self.sources.extend(sources)
        return {k: v[list(fields[k])].copy() for k, v in raw.items()}, obs

    def signals(
        self,
        days: tuple[date, ...],
    ) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Read only up to the final signal; include 121 preceding market observations."""
        if not days:
            raise GrowthError("empty signal block")
        lo = max(0, self.calendar.index(days[0]) - 121)
        window = tuple(d for d in self.calendar[lo:] if d <= days[-1])
        raw, obs = self._read(window[0], days[-1], SOURCE_FIELDS)
        self.check()
        return build_features(raw, obs, window, days)

    def labels(self, keys: pd.DataFrame, horizons: tuple[int, ...] = HORIZONS) -> pd.DataFrame:
        """Build endpoint-only price targets without changing signal eligibility."""
        columns = [
            "signal_date",
            "ts_code",
            "horizon",
            "entry_date",
            "exit_date",
            "price_return",
            "label_known_date",
            "label_status",
            "entry_open",
            "entry_factor",
            "exit_open",
            "exit_factor",
        ]
        if keys.empty:
            return pd.DataFrame(columns=columns)
        indices = {d: i for i, d in enumerate(self.calendar)}
        start = keys.signal_date.min()
        end_index = min(
            len(self.calendar) - 1, indices[cast(date, keys.signal_date.max())] + max(horizons) + 1
        )
        fields = {
            "raw.stock_daily": ("ts_code", "trade_date", "open"),
            "raw.stock_adj_factor": SOURCE_FIELDS["raw.stock_adj_factor"],
        }
        raw, _ = self._read(start, self.calendar[end_index], fields)
        endpoints = (
            raw["raw.stock_daily"]
            .merge(
                raw["raw.stock_adj_factor"],
                on=["ts_code", "trade_date"],
                how="outer",
                validate="one_to_one",
            )
            .set_index(["trade_date", "ts_code"])
        )
        lookup = endpoints.to_dict("index")
        rows = []
        for row in keys.itertuples():
            i = indices[cast(date, row.signal_date)]
            for h in horizons:
                e = self.calendar[i + 1] if i + 1 < len(self.calendar) else None
                x = self.calendar[i + h + 1] if i + h + 1 < len(self.calendar) else None
                entry, exit_row = lookup.get((e, row.ts_code), {}), lookup.get((x, row.ts_code), {})
                eo, ef, xo, xf = (
                    entry.get("open"),
                    entry.get("adj_factor"),
                    exit_row.get("open"),
                    exit_row.get("adj_factor"),
                )
                good = all(v is not None and pd.notna(v) and float(v) > 0 for v in (eo, ef, xo, xf))
                rows.append(
                    [
                        row.signal_date,
                        row.ts_code,
                        h,
                        e,
                        x,
                        float(cast(float, xo))
                        * float(cast(float, xf))
                        / (float(cast(float, eo)) * float(cast(float, ef)))
                        - 1
                        if good
                        else None,
                        x,
                        "known" if good else "right_censored" if x is None else "unknown",
                        eo,
                        ef,
                        xo,
                        xf,
                    ]
                )
        return pd.DataFrame(rows, columns=columns)

    def events(
        self,
        day: date,
        codes: set[str],
        phase: Literal["open", "close"],
    ) -> dict[str, GrowthWindowEvent]:
        """Build narrow typed endpoints for frozen alternatives and actual holdings."""
        name = day.strftime("%Y-%m")
        if self.execution_cache is None or self.execution_cache[0] != name:
            days = month_dates(self.calendar, name)
            fields = {
                k: SOURCE_FIELDS[k]
                for k in (
                    "raw.stock_daily",
                    "raw.stock_adj_factor",
                    "raw.stock_limit",
                    "raw.stock_st",
                    "raw.stock_suspend",
                )
            }
            raw, obs = self._read(days[0], days[-1], fields)
            self.execution_cache = name, raw, obs
        _, raw, obs = self.execution_cache
        slices = {
            k: frame.loc[frame.trade_date.eq(day) & frame.ts_code.isin(codes)]
            for k, frame in raw.items()
        }
        dictionaries = {
            k: frame.set_index("ts_code").to_dict("index")
            for k, frame in slices.items()
            if k != "raw.stock_suspend"
        }
        known = {
            k: bool(
                frame.loc[frame.partition_date.eq(day), "observation_status"]
                .isin(("rows_observed", "empty_confirmed"))
                .any()
            )
            for k, frame in obs.items()
        }
        result = {}
        for code in sorted(codes):
            daily = dictionaries["raw.stock_daily"].get(code, {})
            limit = dictionaries["raw.stock_limit"].get(code, {})
            factor = dictionaries["raw.stock_adj_factor"].get(code, {}).get("adj_factor")
            suspension = slices["raw.stock_suspend"]
            suspension = suspension.loc[suspension.ts_code.eq(code)]
            state = suspension_state(suspension, phase, known["raw.stock_suspend"])
            risk = (
                "flagged"
                if code in dictionaries["raw.stock_st"]
                else "clear"
                if known["raw.stock_st"]
                else "unknown"
            )
            factor_value = Decimal(str(factor)) if factor is not None and pd.notna(factor) else None
            result[code] = GrowthWindowEvent(
                day,
                phase,
                code,
                cents(daily.get(phase)),
                cents(limit.get("pre_close")) or cents(daily.get("pre_close")),
                cents(limit.get("up_limit")),
                cents(limit.get("down_limit")),
                state,
                risk,
                factor_value if factor_value and factor_value > 0 else None,
            )
        return result

    def holding_stop(self, code: str, entry: date, cost_cents: int, as_of: date) -> Decimal | None:
        """Reconstruct only a real holding's historical ATR stop; never change real shares."""
        if entry not in self.calendar or as_of not in self.calendar or cost_cents <= 0:
            return None
        i = self.calendar.index(entry)
        window = tuple(d for d in self.calendar[max(0, i - 21) :] if d <= as_of)
        fields = {k: SOURCE_FIELDS[k] for k in ("raw.stock_daily", "raw.stock_adj_factor")}
        raw, _ = self._read(window[0], as_of, fields, code)
        frame = raw["raw.stock_daily"].merge(
            raw["raw.stock_adj_factor"], on=["trade_date", "ts_code"], validate="one_to_one"
        )
        frame = frame.set_index("trade_date").reindex(window)
        f = frame.adj_factor.astype(float)
        close = frame.close.astype(float) * f
        high, low = frame.high.astype(float) * f, frame.low.astype(float) * f
        tr = pd.concat(
            (high - low, (high - close.shift()).abs(), (low - close.shift()).abs()), axis=1
        ).max(axis=1, skipna=False)
        atr = tr.rolling(20).mean()
        if i == 0 or self.calendar[i - 1] not in frame.index:
            return None
        previous = self.calendar[i - 1]
        ratio = atr.loc[previous] / close.loc[previous]
        if pd.isna(ratio) or pd.isna(f.loc[entry]) or frame.loc[entry:as_of, "close"].isna().any():
            return None
        distance = min(0.12, max(0.05, 2.5 * float(ratio)))
        initial = Decimal(cost_cents) * Decimal(str(f.loc[entry])) * (1 - Decimal(str(distance)))
        tightened = ((close - 2.5 * atr).loc[entry:as_of] * 100).max()
        return max(initial, Decimal(str(tightened))) if pd.notna(tightened) else initial


def suspension_state(frame: pd.DataFrame, phase: str, observed: bool) -> str:
    """Interpret explicit suspension intervals; an unspecified time remains unknown."""
    if frame.empty:
        return "clear" if observed else "unknown"
    states = []
    for row in frame.itertuples():
        kind = str(row.suspend_type).upper()
        if kind == "R":
            states.append("clear")
            continue
        if kind != "S":
            states.append("unknown")
            continue
        timing = str(row.suspend_timing).strip()
        if timing in ("全天", "全日", "09:30-15:00", "09:25-15:00"):
            states.append("blocked")
            continue
        intervals = re.findall(r"(\d{2}:\d{2})\s*[-~至]\s*(\d{2}:\d{2})", timing)
        if not intervals:
            states.append("unknown")
        else:
            target = "09:30" if phase == "open" else "15:00"
            states.append("blocked" if any(lo <= target <= hi for lo, hi in intervals) else "clear")
    return "blocked" if "blocked" in states else "unknown" if "unknown" in states else "clear"
