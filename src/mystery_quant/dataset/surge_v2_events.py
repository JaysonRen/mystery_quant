"""Translate audited raw frames to separate opening and daily-bar event streams."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal
from typing import Any, cast

import pandas as pd

from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2BarEvent,
    SurgeV2OpenEvent,
    SurgeV2Session,
    raw_price_cents,
)
from mystery_quant.strategies.swing_policy import OpenEvent, opening_suspension_state


def _factor(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except ArithmeticError:
        return None
    return result if result.is_finite() and result > 0 else None


def _text(value: Any) -> str | None:
    return None if pd.isna(value) else str(value)


def build_surge_v2_execution_rows(
    raw: dict[str, pd.DataFrame], observations: dict[str, pd.DataFrame], start: date, end: date
) -> pd.DataFrame:
    """Build narrow execution inputs without using daily fields in opening eligibility."""
    daily = raw["raw.stock_daily"].loc[raw["raw.stock_daily"].trade_date.between(start, end)].copy()
    daily = daily.merge(raw["raw.stock_adj_factor"], on=["trade_date", "ts_code"], how="left")
    limits = raw["raw.stock_limit"].drop(columns="pre_close")
    daily = daily.merge(limits, on=["trade_date", "ts_code"], how="left")
    keyed: dict[str, dict[tuple[date, str], list[dict[str, Any]]]] = {}
    known: dict[str, set[date]] = {}
    for dataset in ("raw.stock_st", "raw.stock_suspend"):
        keyed[dataset] = {}
        for row in raw[dataset].to_dict(orient="records"):
            keyed[dataset].setdefault((row["trade_date"], row["ts_code"]), []).append(
                cast(dict[str, Any], row)
            )
        obs = observations[dataset]
        known[dataset] = set(
            obs.loc[
                obs.observation_status.isin(["rows_observed", "empty_confirmed"]), "partition_date"
            ]
        )
    output = []
    for row in daily.to_dict(orient="records"):
        day, code = row["trade_date"], row["ts_code"]
        st_rows = keyed["raw.stock_st"].get((day, code), [])
        st = "flagged" if st_rows else "clear" if day in known["raw.stock_st"] else "unknown"
        suspend = keyed["raw.stock_suspend"].get((day, code), [])
        opening = "unknown"
        intraday = "unknown"
        if suspend:
            flags = [
                opening_suspension_state(
                    _text(record["suspend_type"]), _text(record["suspend_timing"])
                )
                for record in suspend
            ]
            opening = "blocked" if True in flags else "unknown" if None in flags else "clear"
            types = [_text(record["suspend_type"]) for record in suspend]
            intraday = "blocked" if "S" in types else "clear" if set(types) == {"R"} else "unknown"
        elif day in known["raw.stock_suspend"]:
            opening = intraday = "clear"
        output.append(
            {
                "trade_date": day,
                "ts_code": code,
                **{
                    f"{name}_cents": raw_price_cents(row[name])
                    for name in (
                        "open",
                        "pre_close",
                        "high",
                        "low",
                        "close",
                        "up_limit",
                        "down_limit",
                    )
                },
                "adj_factor": str(_factor(row["adj_factor"]))
                if _factor(row["adj_factor"])
                else None,
                "st_status": st,
                "opening_suspension_status": opening,
                "intraday_execution_status": intraday,
                "open_evidence_as_of": f"{day}T09:30:00+08:00",
                "bar_evidence_as_of": f"{day}T15:00:00+08:00",
                "evidence_basis": "daily_proxy_assumption",
            }
        )
    return pd.DataFrame(
        output,
        columns=[
            "trade_date",
            "ts_code",
            "open_cents",
            "pre_close_cents",
            "high_cents",
            "low_cents",
            "close_cents",
            "up_limit_cents",
            "down_limit_cents",
            "adj_factor",
            "st_status",
            "opening_suspension_status",
            "intraday_execution_status",
            "open_evidence_as_of",
            "bar_evidence_as_of",
            "evidence_basis",
        ],
    ).sort_values(["trade_date", "ts_code"])


def execution_sessions(
    frames: Iterable[pd.DataFrame],
    calendar: tuple[date, ...],
    codes: set[str] | None = None,
    *,
    known_corporate_events: frozenset[tuple[date, str]] | None = None,
) -> Iterator[SurgeV2Session]:
    """Stream sidecars; explicit event evidence is separate from opening decisions.

    Args:
        frames: Sorted execution sidecars, retaining original factors and prices.
        calendar: Observed market sessions used to verify consecutive close evidence.
        codes: Optional subset of stocks.
        known_corporate_events: Explicit event identities; None means no event audit.

    Yields:
        Separate opening and bar evidence; no close fields enter opening decisions.
    """
    ordinal = {day: index for index, day in enumerate(calendar)}

    def rows() -> Iterator[dict[str, Any]]:
        previous: tuple[date, str] | None = None
        prior_closes: dict[str, tuple[date, int | None]] = {}
        for frame in frames:
            if codes is not None:
                frame = frame.loc[frame.ts_code.isin(codes)]
            for row in frame.to_dict(orient="records"):
                row["trade_date"] = pd.Timestamp(row["trade_date"]).date()
                key = row["trade_date"], str(row["ts_code"])
                if previous is not None and key <= previous:
                    raise ValueError("execution sidecars must be unique and sorted")
                previous = key
                previous_close = prior_closes.get(key[1])
                reference = row["pre_close_cents"]
                row["reference_price_status"] = "unknown"
                if (
                    previous_close is not None
                    and previous_close[0] in ordinal
                    and key[0] in ordinal
                    and ordinal[key[0]] == ordinal[previous_close[0]] + 1
                    and previous_close[1] is not None
                    and not pd.isna(reference)
                    and int(reference) > 0
                ):
                    row["reference_price_status"] = (
                        "unchanged" if int(reference) == previous_close[1] else "changed"
                    )
                close = row["close_cents"]
                prior_closes[key[1]] = (
                    key[0],
                    None if pd.isna(close) or int(close) <= 0 else int(close),
                )
                row["corporate_action_status"] = (
                    "unknown"
                    if known_corporate_events is None
                    else "present"
                    if key in known_corporate_events
                    else "clear"
                )
                yield cast(dict[str, Any], row)

    iterator = rows()
    current = next(iterator, None)
    for day in calendar:
        opens, bars = {}, {}
        while current is not None and current["trade_date"] < day:
            current = next(iterator, None)
        while current is not None and current["trade_date"] == day:
            row = current
            code = str(row["ts_code"])

            def price(name: str, row: dict[str, Any] = row) -> int | None:
                value = row[name + "_cents"]
                return None if pd.isna(value) else int(value)

            opened = OpenEvent(
                day,
                code,
                price("open"),
                price("pre_close"),
                price("up_limit"),
                price("down_limit"),
                risk_status="normal"
                if row["st_status"] == "clear"
                else "flagged"
                if row["st_status"] == "flagged"
                else None,
                risk_status_unknown=row["st_status"] == "unknown",
                adj_factor=None,
            )
            opens[code] = SurgeV2OpenEvent(
                opened,
                str(row["open_evidence_as_of"]),
                str(row["evidence_basis"]),
                str(row["opening_suspension_status"]),
            )
            bars[code] = SurgeV2BarEvent(
                day,
                code,
                price("high"),
                price("low"),
                price("close"),
                price("down_limit"),
                price("up_limit"),
                _factor(row["adj_factor"]),
                str(row["intraday_execution_status"]),
                str(row["bar_evidence_as_of"]),
                str(row["evidence_basis"]),
                str(row["corporate_action_status"]),
                str(row["reference_price_status"]),
            )
            current = next(iterator, None)
        yield SurgeV2Session(day, opens, bars)
