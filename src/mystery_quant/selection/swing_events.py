"""Point-in-time event normalization for the short-swing workflows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Final

import pandas as pd

from mystery_quant.backtest.context import CloseEvent
from mystery_quant.selection.dataset_contract import price_to_cents
from mystery_quant.strategies.swing_policy import (
    OpenEvent,
    opening_suspension_state,
)

EventKey: Final[type[tuple[date, str]]] = tuple[date, str]
_SUCCESSFUL_OBSERVATIONS: Final[frozenset[str]] = frozenset({"rows_observed", "empty_confirmed"})


@dataclass(frozen=True)
class SwingEvents:
    """Immutable opening and closing events derived from raw frames."""

    openings: Mapping[tuple[date, str], OpenEvent]
    closings: Mapping[tuple[date, str], CloseEvent]
    suspension_states: Mapping[tuple[date, str], bool | None]
    known_suspension_dates: frozenset[date]
    known_risk_dates: frozenset[date]

    def __post_init__(self) -> None:
        """Freeze mappings so consumers cannot alter the event source."""
        object.__setattr__(self, "openings", MappingProxyType(dict(self.openings)))
        object.__setattr__(self, "closings", MappingProxyType(dict(self.closings)))
        object.__setattr__(
            self,
            "suspension_states",
            MappingProxyType(dict(self.suspension_states)),
        )

    def opening(
        self,
        session_date: date,
        ts_code: str,
    ) -> tuple[OpenEvent | None, str, str]:
        """Return one opening event and its missing-evidence status."""
        event = self.openings.get((session_date, ts_code))
        if event is not None:
            return event, "", ""
        if self.suspension_states.get((session_date, ts_code)) is True:
            return None, "blocked", "opening_suspension"
        return None, "unknown", "missing_open_event"

    def closing(self, session_date: date, ts_code: str) -> CloseEvent | None:
        """Return the close event for one natural key, if observed."""
        return self.closings.get((session_date, ts_code))

    @property
    def open_events(self) -> tuple[OpenEvent, ...]:
        """Return opening events in deterministic natural-key order."""
        return tuple(self.openings[key] for key in sorted(self.openings))

    @property
    def close_events(self) -> tuple[CloseEvent, ...]:
        """Return closing events in deterministic natural-key order."""
        return tuple(self.closings[key] for key in sorted(self.closings))


def build_swing_events(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_suspend: pd.DataFrame,
    adj_factor: pd.DataFrame,
    stock_st: pd.DataFrame | None = None,
    *,
    stock_st_observations: pd.DataFrame | None = None,
    stock_suspend_observations: pd.DataFrame | None = None,
    calendar: Sequence[date] | None = None,
    codes: Iterable[str] | None = None,
) -> SwingEvents:
    """Normalize supplied raw frames into typed, point-in-time events.

    The function has no repository or database dependency.  Missing partition
    observations remain unknown, while an explicit successful empty partition
    is treated as known absence of a suspension or risk row.
    """
    calendar_set = set(calendar) if calendar is not None else None
    code_set = {str(code).strip() for code in codes} if codes is not None else None
    daily_rows = _keyed_rows(daily, ("open", "close", "pre_close"), calendar_set, code_set)
    limit_rows = _keyed_rows(
        stock_limit,
        ("pre_close", "up_limit", "down_limit"),
        calendar_set,
        code_set,
    )
    factor_rows = _keyed_rows(adj_factor, ("adj_factor",), calendar_set, code_set)
    suspension_rows = _suspension_rows(stock_suspend, calendar_set, code_set)
    risk_keys = _key_set(
        stock_st if stock_st is not None else pd.DataFrame(),
        calendar_set,
        code_set,
    )
    known_suspension_dates = _successful_observation_dates(stock_suspend_observations)
    known_risk_dates = _successful_observation_dates(stock_st_observations)

    suspension_states = {
        key: _aggregate_suspension(rows)
        for key, rows in suspension_rows.items()
        if (calendar_set is None or key[0] in calendar_set)
        and (code_set is None or key[1] in code_set)
    }
    openings: dict[tuple[date, str], OpenEvent] = {}
    closings: dict[tuple[date, str], CloseEvent] = {}
    for key, daily_row in daily_rows.items():
        session_date, ts_code = key
        limit_row = limit_rows.get(key, {})
        factor_row = factor_rows.get(key, {})
        suspension_state = suspension_states.get(
            key,
            False if session_date in known_suspension_dates else None,
        )
        if suspension_state is True:
            suspend_type, suspend_timing = "S", "09:30-15:00"
        elif suspension_state is False:
            suspend_type, suspend_timing = "R", None
        else:
            suspend_type, suspend_timing = "UNKNOWN", None
        risk_present = key in risk_keys
        risk_known = risk_present or session_date in known_risk_dates
        pre_close = price_to_cents(limit_row.get("pre_close"))
        if pre_close is None:
            pre_close = price_to_cents(daily_row.get("pre_close"))
        openings[key] = OpenEvent(
            session_date=session_date,
            ts_code=ts_code,
            open_cents=price_to_cents(daily_row.get("open")),
            pre_close_cents=pre_close,
            up_limit_cents=price_to_cents(limit_row.get("up_limit")),
            down_limit_cents=price_to_cents(limit_row.get("down_limit")),
            suspend_type=suspend_type,
            suspend_timing=suspend_timing,
            risk_status="ST" if risk_present else ("normal" if risk_known else None),
            evidence_status=("known" if suspension_state is not None else "unknown"),
            risk_status_unknown=not risk_known,
            adj_factor=factor_row.get("adj_factor"),
        )
        closings[key] = CloseEvent(
            session_date=session_date,
            ts_code=ts_code,
            close_cents=price_to_cents(daily_row.get("close")),
            adj_factor=factor_row.get("adj_factor"),
            evidence_status="known",
        )
    return SwingEvents(
        openings=openings,
        closings=closings,
        suspension_states=suspension_states,
        known_suspension_dates=frozenset(known_suspension_dates),
        known_risk_dates=frozenset(known_risk_dates),
    )


def _keyed_rows(
    frame: pd.DataFrame,
    value_columns: tuple[str, ...],
    calendar: set[date] | None = None,
    codes: set[str] | None = None,
) -> dict[tuple[date, str], dict[str, object]]:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return {}
    columns = ["ts_code", "trade_date", *value_columns]
    result = frame.reindex(columns=[column for column in columns if column in frame.columns]).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce").dt.date
    if calendar is not None:
        result = result.loc[result["trade_date"].isin(calendar)]
    if codes is not None:
        result = result.loc[result["ts_code"].isin(codes)]
    for column in value_columns:
        if column not in result.columns:
            result[column] = pd.NA
    result = result.dropna(subset=["ts_code", "trade_date"])
    result = result.astype({column: "string" for column in value_columns})
    result = result.sort_values(
        ["trade_date", "ts_code", *value_columns],
        kind="mergesort",
        na_position="first",
    )
    result = result.drop_duplicates(["trade_date", "ts_code"], keep="last")
    return {
        (row["trade_date"], str(row["ts_code"])): {str(key): value for key, value in row.items()}
        for row in result.loc[:, ["trade_date", "ts_code", *value_columns]].to_dict("records")
        if isinstance(row["trade_date"], date) and isinstance(row["ts_code"], str)
    }


def _key_set(
    frame: pd.DataFrame,
    calendar: set[date] | None = None,
    codes: set[str] | None = None,
) -> set[tuple[date, str]]:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return set()
    values = frame.loc[:, ["ts_code", "trade_date"]].copy()
    values["ts_code"] = values["ts_code"].astype("string").str.strip()
    values["trade_date"] = pd.to_datetime(values["trade_date"], errors="coerce").dt.date
    if calendar is not None:
        values = values.loc[values["trade_date"].isin(calendar)]
    if codes is not None:
        values = values.loc[values["ts_code"].isin(codes)]
    return {
        (row["trade_date"], str(row["ts_code"]))
        for row in values.dropna().to_dict("records")
        if isinstance(row["trade_date"], date) and isinstance(row["ts_code"], str)
    }


def _suspension_rows(
    frame: pd.DataFrame,
    calendar: set[date] | None = None,
    codes: set[str] | None = None,
) -> dict[tuple[date, str], list[dict[str, object]]]:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return {}
    columns = [
        column
        for column in ("ts_code", "trade_date", "suspend_type", "suspend_timing")
        if column in frame.columns
    ]
    values = frame.reindex(columns=columns).copy()
    values["ts_code"] = values["ts_code"].astype("string").str.strip()
    values["trade_date"] = pd.to_datetime(values["trade_date"], errors="coerce").dt.date
    if calendar is not None:
        values = values.loc[values["trade_date"].isin(calendar)]
    if codes is not None:
        values = values.loc[values["ts_code"].isin(codes)]
    for column in ("suspend_type", "suspend_timing"):
        if column not in values.columns:
            values[column] = pd.NA
    grouped: dict[tuple[date, str], list[dict[str, object]]] = {}
    for row in values.dropna(subset=["ts_code", "trade_date"]).to_dict("records"):
        normalized = {str(key): value for key, value in row.items()}
        key = (normalized["trade_date"], str(normalized["ts_code"]))
        grouped.setdefault(key, []).append(normalized)
    return grouped


def _aggregate_suspension(rows: Sequence[Mapping[str, object]]) -> bool | None:
    decisions: list[bool | None] = []
    for row in rows:
        suspend_type = _text(row.get("suspend_type"))
        timing = _text(row.get("suspend_timing"))
        if suspend_type is None:
            decisions.append(None)
        else:
            decisions.append(opening_suspension_state(suspend_type, timing))
    if not decisions or any(value is None for value in decisions):
        return None
    return decisions[0] if all(value == decisions[0] for value in decisions) else None


def _successful_observation_dates(frame: pd.DataFrame | None) -> set[date]:
    if frame is None or not {"partition_date", "observation_status"}.issubset(frame.columns):
        return set()
    values = frame.loc[
        frame["observation_status"].astype("string").str.lower().isin(_SUCCESSFUL_OBSERVATIONS),
        "partition_date",
    ]
    parsed = pd.to_datetime(values, errors="coerce").dt.date
    return set(parsed.dropna())


def _text(value: object) -> str | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    return str(value).strip() or None


__all__ = ["SwingEvents", "build_swing_events"]
