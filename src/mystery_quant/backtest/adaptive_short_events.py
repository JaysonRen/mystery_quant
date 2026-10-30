"""Independent opening events; no shared portfolio or intraday fill assumptions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from math import isfinite
from typing import Any

from mystery_quant.strategies.adaptive_short import (
    AdaptiveIntent,
    effective_price,
    exit_flags,
    proxy_costs,
)
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session


def _opening(session: SurgeV2Session, code: str, side: str, bp: int) -> tuple[str, int | None]:
    opened = session.opens.get(code)
    if opened is None:
        return "opening_missing", None
    if opened.suspension_status == "blocked":
        return "suspended", None
    if opened.suspension_status != "clear" or opened.evidence_basis == "post_close_only":
        return "opening_unknown", None
    event = opened.event
    prices = event.open_cents, event.down_limit_cents, event.up_limit_cents
    if event.evidence_status != "known" or any(x is None or x <= 0 for x in prices):
        return "opening_unknown", None
    quote, lower, upper = prices
    assert quote is not None and lower is not None and upper is not None
    if lower >= upper or not lower <= quote <= upper:
        return "opening_unknown", None
    if side == "buy" and (event.risk_status_unknown or event.risk_status != "normal"):
        return "opening_unknown" if event.risk_status_unknown else "st_flagged", None
    if (side == "buy" and quote >= upper) or (side == "sell" and quote <= lower):
        return "price_limit_blocked", None
    price = effective_price(quote, bp, "buy" if side == "buy" else "sell")
    if not lower <= price <= upper:
        return "impact_outside_limit", None
    return "clear", price


def replay_event(
    intent: AdaptiveIntent,
    calendar: tuple[date, ...],
    session_for: Callable[[date], SurgeV2Session],
    close_signals: dict[date, tuple[float | None, str]],
    check_budget: Callable[[], None] = lambda: None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Replay sticky next-open exits, retaining unknown paths and adjusted labels."""
    row: dict[str, Any] = {
        **asdict(intent),
        "status": "right_censored",
        "bought": False,
        "entry_date": None,
        "exit_date": None,
        "trigger_date": None,
        "exit_reason": None,
        "entry_reason": None,
        "holding_sessions": None,
        "blocked_days": 0,
        "execution_unknown": False,
        "path_unknown": False,
        "entry_quote_cents": None,
        "exit_quote_cents": None,
        "entry_effective_cents": None,
        "exit_effective_cents": None,
        "entry_factor": None,
        "exit_factor": None,
        "factor_changed": None,
        "factor_window_missing": False,
        "cost_adjusted_proxy": None,
        "batch_proxy_contribution": None,
        "price_label_status": "unknown",
        "price_repair_label": None,
        "research_basis": "adjusted_price_proxy",
    }
    records: list[dict[str, Any]] = []
    offset = calendar.index(intent.signal_date) + 1
    pending = False
    factors: list[Decimal] = []
    entry_factor: Decimal | None = None
    label_missing = False
    for age, day in enumerate(calendar[offset:]):
        check_budget()
        session = session_for(day)
        bar = session.bars.get(intent.ts_code)
        factor = bar.adj_factor if bar else None
        if factor is None or not factor.is_finite() or factor <= 0:
            factor = None
            row["factor_window_missing"] = True
        else:
            factors.append(factor)
        record: dict[str, Any] = {
            "event_id": intent.event_id,
            "trade_date": day,
            "age": age,
            "opening_action": "none",
            "opening_evidence_as_of": f"{day}T09:30:00+08:00",
        }
        sold = False
        if age == 0 or pending:
            side = "buy" if age == 0 else "sell"
            reason, price = _opening(session, intent.ts_code, side, intent.cost_bp)
            record.update(opening_action=side, opening_reason=reason)
            if side == "buy":
                row["entry_reason"] = reason
                if price is None or price > intent.limit_cents:
                    row["status"] = (
                        "entry_unknown"
                        if reason in ("opening_missing", "opening_unknown")
                        else "not_bought"
                    )
                    if price is not None:
                        row["entry_reason"] = record["opening_reason"] = "above_frozen_limit"
                    records.append(record)
                    return row, records
                row.update(
                    bought=True,
                    entry_date=day,
                    entry_effective_cents=price,
                    entry_quote_cents=session.opens[intent.ts_code].event.open_cents,
                    entry_factor=str(factor) if factor is not None else None,
                )
                entry_factor = factor
                label_missing = factor is None
            elif price is None:
                row["blocked_days"] += 1
                row["execution_unknown"] |= reason in ("opening_missing", "opening_unknown")
            else:
                row.update(
                    exit_date=day,
                    exit_effective_cents=price,
                    exit_quote_cents=session.opens[intent.ts_code].event.open_cents,
                    exit_factor=str(factor) if factor is not None else None,
                    holding_sessions=age + 1,
                )
                label_missing |= factor is None
                sold = True
            record.update(price_cents=price, quantity=intent.quantity)
        if not sold:
            e3, state = close_signals.get(day, (None, "unknown"))
            e3 = e3 if e3 is not None and isfinite(e3) else None
            comparable = (
                Decimal(bar.close_cents) * factor / entry_factor
                if bar
                and bar.has_valid_prices
                and bar.close_cents is not None
                and factor is not None
                and entry_factor is not None
                else None
            )
            # 时间退出优先且不依赖收盘证据；此前影响首次退出的缺失不可消失。
            if (
                not pending
                and age < 3
                and (
                    comparable is None
                    or e3 is None
                    or (state == "unknown" and intent.variant != "ungated")
                )
            ):
                row["path_unknown"] = True
            flags = exit_flags(
                age,
                comparable,
                int(row["entry_effective_cents"]),
                intent.stop_ratio,
                e3,
                state,
                intent.variant,
            )
            record.update(
                bar_evidence_as_of=f"{day}T15:00:00+08:00",
                close_cents=bar.close_cents if bar else None,
                comparable_close_cents=str(comparable) if comparable is not None else None,
                adj_factor=str(factor) if factor is not None else None,
                close_e3=e3,
                close_market_state=state,
                exit_flags=list(flags),
            )
            if flags and not pending:
                pending = True
                row.update(trigger_date=day, exit_reason=flags[0])
        records.append(record)
        if sold:
            break
    row["factor_changed"] = (
        len(set(factors)) > 1 if not row["factor_window_missing"] and factors else None
    )
    if row["exit_date"] is not None:
        if label_missing:
            row["status"] = "label_unknown"
        elif row["path_unknown"]:
            row["status"] = "path_unknown"
        elif row["execution_unknown"]:
            row["status"] = "exit_unknown"
        else:
            row.update(
                proxy_costs(
                    row["entry_quote_cents"],
                    row["exit_quote_cents"],
                    Decimal(row["entry_factor"]),
                    Decimal(row["exit_factor"]),
                    row["entry_effective_cents"],
                    row["exit_effective_cents"],
                    intent.quantity,
                    row["entry_date"],
                    row["exit_date"],
                )
            )
            row["status"] = "proxy_computable"
    elif row["path_unknown"]:
        row["status"] = "path_unknown"
    elif row["execution_unknown"]:
        row["status"] = "exit_unknown"
    elif pending and row["blocked_days"]:
        row["status"] = "exit_blocked"
    return row, records
