"""Fixed D1/D5 adjusted-price diagnostics; no cash or share settlement claims."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Any

from mystery_quant.backtest.adaptive_short_events import _opening
from mystery_quant.strategies.adaptive_short import AdaptiveIntent, proxy_costs
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session


def diagnostic_event(
    intent: AdaptiveIntent,
    calendar: tuple[date, ...],
    sessions: Mapping[date, SurgeV2Session],
    *,
    calendar_positions: Mapping[date, int] | None = None,
) -> dict[str, Any]:
    """Keep hypothetical price labels separate from observable opening constraints.

    Frozen shares only scale estimated trading costs. An adjusted price ratio
    never settles dividends, transferred shares or account tax liabilities.
    """
    offset = (
        calendar_positions[intent.signal_date]
        if calendar_positions is not None
        else calendar.index(intent.signal_date)
    )
    row: dict[str, Any] = {
        **asdict(intent),
        "entry_date": None,
        "exit_date": None,
        "status": "right_censored",
        "entry_reason": None,
        "exit_reason": None,
        "price_label_status": "unknown",
        "price_repair_label": None,
        "entry_quote_cents": None,
        "exit_quote_cents": None,
        "entry_factor": None,
        "exit_factor": None,
        "entry_effective_cents": None,
        "exit_effective_cents": None,
        "entry_notional_cents": None,
        "impact_estimate_cents": None,
        "cash_fee_estimate_cents": None,
        "impact_ratio": None,
        "cash_fee_ratio": None,
        "cost_adjusted_proxy": None,
        "batch_proxy_contribution": None,
        "factor_changed": None,
        "factor_window_missing": True,
        "evidence_kind": "adjusted_open_label_with_estimated_costs",
    }
    if offset + 1 >= len(calendar):
        return row
    entry_day = calendar[offset + 1]
    row["entry_date"] = entry_day
    if offset + 5 >= len(calendar):
        return row
    exit_day = calendar[offset + 5]
    row["exit_date"] = exit_day
    days = calendar[offset + 1 : offset + 6]
    factors: list[Decimal] = []
    for day in days:
        session = sessions.get(day)
        bar = session.bars.get(intent.ts_code) if session else None
        factor = bar.adj_factor if bar else None
        if factor is not None and factor.is_finite() and factor > 0:
            factors.append(factor)
    row["factor_window_missing"] = len(factors) != len(days)
    row["factor_changed"] = len(set(factors)) > 1 if len(factors) == len(days) else None
    entry = sessions.get(entry_day, SurgeV2Session(entry_day, {}, {}))
    exit_session = sessions.get(exit_day, SurgeV2Session(exit_day, {}, {}))
    for name, session in (("entry", entry), ("exit", exit_session)):
        opened = session.opens.get(intent.ts_code)
        bar = session.bars.get(intent.ts_code)
        factor = bar.adj_factor if bar else None
        if opened and opened.event.open_cents and opened.event.open_cents > 0:
            row[name + "_quote_cents"] = opened.event.open_cents
        if factor is not None and factor.is_finite() and factor > 0:
            row[name + "_factor"] = str(factor)
    endpoints = (entry, exit_session)
    label_known = all(
        session.opens.get(intent.ts_code) is not None
        and session.opens[intent.ts_code].suspension_status == "clear"
        and session.opens[intent.ts_code].event.evidence_status == "known"
        and session.bars.get(intent.ts_code) is not None
        and session.bars[intent.ts_code].has_valid_prices
        for session in endpoints
    ) and all(
        row[key] is not None
        for key in ("entry_quote_cents", "exit_quote_cents", "entry_factor", "exit_factor")
    )
    adjusted = Decimal(0)
    if label_known:
        adjusted = (
            Decimal(row["exit_quote_cents"])
            * Decimal(row["exit_factor"])
            / (Decimal(row["entry_quote_cents"]) * Decimal(row["entry_factor"]))
        ) - 1
        row.update(price_label_status="known", price_repair_label=float(adjusted))
    entry_reason, entry_price = _opening(entry, intent.ts_code, "buy", intent.cost_bp)
    row["entry_reason"] = entry_reason
    if entry_price is None:
        row["status"] = (
            "entry_unknown"
            if entry_reason in ("opening_unknown", "opening_missing")
            else "not_bought"
        )
        return row
    if entry_price > intent.limit_cents:
        row.update(status="not_bought", entry_reason="above_frozen_limit")
        return row
    exit_reason, exit_price = _opening(exit_session, intent.ts_code, "sell", intent.cost_bp)
    row.update(entry_effective_cents=entry_price, exit_reason=exit_reason)
    if exit_price is None:
        row["status"] = (
            "exit_unknown"
            if exit_reason in ("opening_unknown", "opening_missing")
            else "exit_blocked"
        )
        return row
    row["exit_effective_cents"] = exit_price
    if not label_known:
        row["status"] = "label_unknown"
        return row
    row.update(
        proxy_costs(
            int(row["entry_quote_cents"]),
            int(row["exit_quote_cents"]),
            Decimal(row["entry_factor"]),
            Decimal(row["exit_factor"]),
            entry_price,
            exit_price,
            intent.quantity,
            entry_day,
            exit_day,
        )
    )
    row["status"] = "proxy_computable"
    return row
