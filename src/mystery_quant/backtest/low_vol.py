"""Fixed T+21 opening exit with sticky execution uncertainty and daily retries."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from decimal import Decimal
from typing import Any

from mystery_quant.backtest.adaptive_short_events import _opening
from mystery_quant.strategies.adaptive_short import proxy_costs
from mystery_quant.strategies.low_vol import LowVolIntent
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session

KNOWN_CASH = ("unaffordable", "not_bought")
STATUSES = (
    *KNOWN_CASH,
    "proxy_computable",
    "entry_unknown",
    "exit_unknown",
    "label_unknown",
    "right_censored",
    "exit_unresolved",
)
EVENT_COLUMNS = (
    *LowVolIntent.__dataclass_fields__,
    "status",
    "bought",
    "entry_date",
    "planned_exit_date",
    "exit_date",
    "entry_reason",
    "exit_reason",
    "blocked_days",
    "unknown_exit_days",
    "holding_open_intervals",
    "exit_delay_sessions",
    "entry_quote_cents",
    "exit_quote_cents",
    "entry_effective_cents",
    "exit_effective_cents",
    "entry_factor",
    "exit_factor",
    "endpoint_factor_changed",
    "price_repair_label",
    "cash_fee_ratio",
    "impact_ratio",
    "cost_adjusted_proxy",
    "entry_notional_cents",
    "cash_fee_estimate_cents",
    "impact_estimate_cents",
    "buy_fee_components",
    "sell_fee_components",
    "event_proxy_pnl_yuan",
    "batch_proxy_contribution",
)


def replay_event(
    intent: LowVolIntent,
    calendar: tuple[date, ...],
    session_for: Callable[[date], SurgeV2Session],
    check: Callable[[], None] = lambda: None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Intervening closes never trigger exits; unknown attempted exits stay unknown."""
    row: dict[str, Any] = {column: None for column in EVENT_COLUMNS}
    offset = calendar.index(intent.signal_date)
    row.update(
        asdict(intent),
        status="right_censored",
        bought=False,
        blocked_days=0,
        unknown_exit_days=0,
        planned_exit_date=calendar[offset + 21] if offset + 21 < len(calendar) else None,
    )
    records: list[dict[str, Any]] = []
    if intent.quantity == 0:
        row["status"] = "unaffordable"
        return row, records
    if offset + 1 >= len(calendar):
        return row, records
    attempts = [offset + 1, *range(offset + 21, len(calendar))]
    for index in attempts:
        check()
        day = calendar[index]
        side = "buy" if index == offset + 1 else "sell"
        session = session_for(day)
        reason, price = _opening(session, intent.ts_code, side, intent.cost_bp)
        if side == "buy" and price is not None and price > intent.limit_cents:
            reason, price = "above_frozen_limit", None
        records.append(
            {
                "event_id": intent.event_id,
                "trade_date": day,
                "side": side,
                "reason": reason,
                "price_cents": price,
                "quantity": intent.quantity,
                "evidence_as_of": f"{day}T09:30:00+08:00",
            }
        )
        unknown = reason in ("opening_missing", "opening_unknown")
        if side == "buy":
            row["entry_reason"] = reason
            if price is None:
                row["status"] = "entry_unknown" if unknown else "not_bought"
                return row, records
            prefix = "entry"
            row["bought"] = True
        else:
            row["exit_reason"] = reason
            if price is None:
                row["unknown_exit_days" if unknown else "blocked_days"] += 1
                continue
            prefix = "exit"
            row.update(
                holding_open_intervals=index - offset - 1, exit_delay_sessions=index - offset - 21
            )
        bar = session.bars.get(intent.ts_code)
        factor = bar.adj_factor if bar else None
        if factor is not None and (not factor.is_finite() or factor <= 0):
            factor = None
        row.update(
            {
                prefix + "_date": day,
                prefix + "_effective_cents": price,
                prefix + "_quote_cents": session.opens[intent.ts_code].event.open_cents,
                prefix + "_factor": str(factor) if factor is not None else None,
            }
        )
        if side == "sell":
            break
    if row["unknown_exit_days"]:
        row["status"] = "exit_unknown"
    elif row["exit_date"] is None:
        row["status"] = "exit_unresolved" if row["blocked_days"] else "right_censored"
    elif row["entry_factor"] is None or row["exit_factor"] is None:
        row["status"] = "label_unknown"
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
        row.update(
            status="proxy_computable",
            endpoint_factor_changed=Decimal(row["entry_factor"]) != Decimal(row["exit_factor"]),
        )
    return row, records
