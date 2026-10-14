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
    cash_flow,
    effective_price,
    exit_flags,
)
from mystery_quant.strategies.surge_v2_factor_policy import (
    PRECISION_FACTOR_POLICY,
    assess_factor_evidence,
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
    """Replay one frozen event through legal next-open fills and sticky equity evidence.

    Opening actions precede the same date's bar evidence. An unknown discovered
    after a sale preserves its cash fill, but prevents a settled return claim.
    """
    row: dict[str, Any] = {
        **asdict(intent),
        "status": "right_censored",
        "bought": False,
        "entry_date": None,
        "exit_date": None,
        "net_cents": None,
        "net_return": None,
        "gross_cents": None,
        "impact_cents": None,
        "cash_fees_cents": None,
        "execution_evidence": "daily_open_proxy",
        "equity_evidence": "unknown",
        "trigger_date": None,
        "exit_reason": None,
        "holding_sessions": None,
        "blocked_days": 0,
        "execution_unknown": False,
        "equity_unknown": False,
    }
    records: list[dict[str, Any]] = []
    offset = calendar.index(intent.signal_date) + 1
    if offset >= len(calendar):
        return row, records
    buy_effective = buy_quote = spent = 0
    fee_total = impact_total = 0
    pending = False
    sold = False
    assumed_noise = False
    for age, day in enumerate(calendar[offset:]):
        check_budget()
        session = session_for(day)
        record: dict[str, Any] = {
            "event_id": intent.event_id,
            "trade_date": day,
            "opening_evidence_as_of": f"{day}T09:30:00+08:00",
            "age": age,
            "opening_action": "none",
        }
        side = "buy" if age == 0 else "sell" if pending and not sold else None
        if side:
            reason, price = _opening(session, intent.ts_code, side, intent.cost_bp)
            record.update(opening_action=side, opening_reason=reason)
            if side == "buy":
                if price is None or price > intent.limit_cents:
                    unknown = reason in ("opening_missing", "opening_unknown")
                    row["status"] = "execution_unknown" if unknown else "not_bought"
                    row["execution_unknown"] = unknown
                    record["opening_reason"] = reason if price is None else "above_frozen_limit"
                    records.append(record)
                    return row, records
                buy_effective = price
                opened = session.opens[intent.ts_code].event.open_cents
                assert opened is not None
                buy_quote = opened
                spent, fees = cash_flow(price, intent.quantity, "buy", day)
                fee_total += sum(fees.values())
                impact_total += (price - buy_quote) * intent.quantity
                row.update(
                    bought=True,
                    entry_date=day,
                    buy_cash_cents=spent,
                    cash_fees_cents=fee_total,
                    impact_cents=impact_total,
                )
                record.update(
                    price_cents=price,
                    base_price_cents=buy_quote,
                    quantity=intent.quantity,
                    cash_cents=spent,
                    **fees,
                )
            elif row["equity_unknown"]:
                record["opening_reason"] = "unresolved_share_obligation"
                row["blocked_days"] += 1
            elif price is None:
                row["blocked_days"] += 1
                row["execution_unknown"] |= reason in ("opening_missing", "opening_unknown")
            else:
                received, fees = cash_flow(price, intent.quantity, "sell", day)
                opened = session.opens[intent.ts_code].event.open_cents
                assert opened is not None
                fee_total += sum(fees.values())
                impact_total += (opened - price) * intent.quantity
                gross = (opened - buy_quote) * intent.quantity
                net = received - spent
                if gross - impact_total - fee_total != net:
                    raise ValueError("adaptive cash attribution does not reconcile")
                row.update(
                    exit_date=day,
                    exit_cash_cents=received,
                    cash_net_cents=net,
                    gross_cents=gross,
                    impact_cents=impact_total,
                    cash_fees_cents=fee_total,
                    holding_sessions=age + 1,
                )
                record.update(
                    price_cents=price,
                    base_price_cents=opened,
                    quantity=intent.quantity,
                    cash_cents=received,
                    **fees,
                )
                sold = True
        bar = session.bars.get(intent.ts_code)
        e3, state = close_signals.get(day, (None, "unknown"))
        record.update(
            bar_evidence_as_of=f"{day}T15:00:00+08:00",
            close_cents=bar.close_cents if bar else None,
            adj_factor=str(bar.adj_factor) if bar and bar.adj_factor is not None else None,
            close_e3=e3 if e3 is not None and isfinite(e3) else None,
            close_market_state=state,
            stop_close_threshold=str(Decimal(buy_effective) * (1 - intent.stop_ratio)),
        )
        evidence = assess_factor_evidence(intent.factor_anchor, bar, PRECISION_FACTOR_POLICY)
        assumed_noise |= evidence == "assumed_precision_noise"
        row["equity_unknown"] |= evidence == "unknown"
        record["factor_evidence"] = evidence
        record["corporate_action_status"] = bar.corporate_action_status if bar else "unknown"
        record["reference_price_status"] = bar.reference_price_status if bar else "unknown"
        if not sold:
            if (
                not pending
                and not row["equity_unknown"]
                and (
                    bar is None
                    or not bar.has_valid_prices
                    or e3 is None
                    or not isfinite(e3)
                    or (state == "unknown" and intent.variant != "ungated")
                )
            ):
                row["execution_unknown"] = True
                record["close_policy_unknown"] = True
            comparable = None
            if not row["equity_unknown"] and bar and bar.has_valid_prices:
                comparable = bar.close_cents
            flags = exit_flags(
                age,
                comparable,
                buy_effective,
                intent.stop_ratio,
                e3 if e3 is not None and isfinite(e3) else None,
                state,
                intent.variant,
            )
            record["exit_flags"] = list(flags)
            if flags and not pending:
                pending = True
                row.update(trigger_date=day, exit_reason=flags[0])
        records.append(record)
        if sold:
            break
    row["equity_evidence"] = (
        "unknown"
        if row["equity_unknown"]
        else ("assumed_precision_noise" if assumed_noise else "explicit_clear_factor_unchanged")
    )
    if row["execution_unknown"]:
        row["status"] = "execution_unknown"
    elif row["equity_unknown"]:
        row["status"] = "equity_unknown"
    elif sold:
        row.update(
            status="resolved",
            net_cents=row["cash_net_cents"],
            net_return=float(Decimal(row["cash_net_cents"]) / Decimal(spent)),
        )
    elif pending and row["blocked_days"]:
        row["status"] = "blocked_exit"
    return row, records
