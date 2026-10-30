"""Continuous proxy account replay using the same frozen window matcher as tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

import pandas as pd

from mystery_quant.selection.capital_growth_contract import (
    GrowthAccountState,
    GrowthPlan,
    GrowthPosition,
    GrowthWindowEvent,
)
from mystery_quant.strategies.capital_growth import (
    effective_price,
    fees,
    position_risk,
    quantity_for_budget,
    round_money,
    roundtrip_cost,
    valid_number,
)

TABLE_COLUMNS = {
    "orders": (
        "session_date",
        "phase",
        "signal_date",
        "ts_code",
        "side",
        "rank",
        "maximum_quantity",
        "status",
        "reason",
        "reasons",
        "quote_cents",
        "effective_cents",
        "reference_cents",
        "up_limit_cents",
        "down_limit_cents",
        "suspension_status",
        "risk_status",
        "factor",
        "limit_cents",
    ),
    "fills": (
        "fill_id",
        "session_date",
        "phase",
        "signal_date",
        "ts_code",
        "side",
        "quantity",
        "units",
        "factor",
        "price_cents",
        "notional_cents",
        "commission",
        "transfer",
        "stamp",
        "impact",
        "cash_delta",
    ),
    "cash-ledger": ("fill_id", "session_date", "before", "delta", "after"),
    "positions": (
        "session_date",
        "ts_code",
        "units",
        "entry_quantity",
        "entry_factor",
        "entry_date",
        "factor",
        "close_cents",
        "value_cents",
        "stop_scaled",
        "age",
    ),
    "daily-nav": (
        "session_date",
        "cash_cents",
        "market_value_cents",
        "nav_cents",
        "high_water_cents",
        "drawdown",
        "status",
        "paused",
        "position_count",
        "risk_cents",
        "exposure_cap",
    ),
    "trades": (
        "session_date",
        "ts_code",
        "entry_date",
        "holding_days",
        "entry_cost_cents",
        "proceeds_cents",
        "profit_cents",
        "reasons",
    ),
}


@dataclass
class GrowthDayLedger:
    """One safe day boundary, including actual endpoint evidence and cash identities."""

    rows: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {name: [] for name in TABLE_COLUMNS}
    )
    bought: set[str] = field(default_factory=set)
    sold: set[str] = field(default_factory=set)

    def frames(self) -> dict[str, pd.DataFrame]:
        """Return stable schemas even for an all-cash day."""
        return {
            name: pd.DataFrame(rows, columns=TABLE_COLUMNS[name])
            for name, rows in self.rows.items()
        }


def _constraint(
    event: GrowthWindowEvent | None, side: str, scenario: str
) -> tuple[str, int | None]:
    if event is None:
        return "execution_unknown", None
    if event.suspension_status == "blocked":
        return "blocked", None
    if side == "buy" and event.risk_status == "flagged":
        return "risk_flagged", None
    if (
        event.suspension_status != "clear"
        or event.risk_status == "unknown"
        or event.quote_cents is None
        or event.reference_cents is None
        or event.up_limit_cents is None
        or event.down_limit_cents is None
        or event.factor is None
        or event.factor <= 0
    ):
        return "execution_unknown", None
    quote = event.quote_cents
    price = effective_price(quote, side, scenario)
    if not event.down_limit_cents <= price <= event.up_limit_cents:
        return "impact_outside_limits", price
    if not event.down_limit_cents <= quote <= event.up_limit_cents:
        return "quote_outside_limits", price
    if side == "buy" and quote >= event.up_limit_cents:
        return "limit_up_blocked", price
    if side == "sell" and quote <= event.down_limit_cents:
        return "limit_down_blocked", price
    return "filled", price


def match_window(
    state: GrowthAccountState,
    plan: GrowthPlan | None,
    events: dict[str, GrowthWindowEvent],
    scenario: str,
    session_index: int,
    ledger: GrowthDayLedger,
    day: date,
    phase: str,
) -> None:
    """Match one endpoint without reusing same-phase sell proceeds for purchases."""
    if state.path_unknown:
        return
    if scenario == "close_only" and phase == "open":
        return
    event: GrowthWindowEvent | None
    available = state.cash_cents
    exits = {**(plan.exits if plan else {}), **state.exit_queue}

    def order(
        code: str,
        side: str,
        status: str,
        reason: str,
        price: int | None,
        maximum: int,
        rank: int | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        event = events.get(code)
        row = {
            "session_date": day,
            "phase": phase,
            "signal_date": plan.signal_date if plan else None,
            "ts_code": code,
            "side": side,
            "rank": rank,
            "maximum_quantity": maximum,
            "status": status,
            "reason": reason,
            "reasons": ";".join(exits.get(code, [])),
            "effective_cents": price,
            "limit_cents": limit,
        }
        for name in (
            "quote_cents",
            "reference_cents",
            "up_limit_cents",
            "down_limit_cents",
            "suspension_status",
            "risk_status",
            "factor",
        ):
            row[name] = getattr(event, name) if event else None
        ledger.rows["orders"].append(row)
        return row

    def unknown(code: str) -> None:
        state.path_unknown = True
        state.unknown_reason = f"execution_unknown:{day.isoformat()}:{phase}:{code}"

    def fill(
        code: str,
        side: str,
        quantity: Decimal,
        units: Decimal,
        price: int,
        factor: Decimal,
        reasons: list[str],
    ) -> int:
        notional = round_money(quantity * price)
        costs = fees(notional, side, day, scenario)
        delta = -notional - sum(costs.values()) if side == "buy" else notional - sum(costs.values())
        fill_id = f"{day.isoformat()}-{phase}-{side}-{code}"
        before = state.cash_cents
        state.cash_cents += delta
        state.processed_fill_ids.append(fill_id)
        ledger.rows["fills"].append(
            {
                "fill_id": fill_id,
                "session_date": day,
                "phase": phase,
                "signal_date": plan.signal_date if plan else None,
                "ts_code": code,
                "side": side,
                "quantity": str(quantity),
                "units": str(units),
                "factor": str(factor),
                "price_cents": price,
                "notional_cents": notional,
                **costs,
                "cash_delta": delta,
            }
        )
        ledger.rows["cash-ledger"].append(
            {
                "fill_id": fill_id,
                "session_date": day,
                "before": before,
                "delta": delta,
                "after": state.cash_cents,
            }
        )
        if side == "sell":
            position = state.positions[code]
            ledger.rows["trades"].append(
                {
                    "session_date": day,
                    "ts_code": code,
                    "entry_date": position.entry_date,
                    "holding_days": session_index - position.entry_index,
                    "entry_cost_cents": position.entry_cost_cents,
                    "proceeds_cents": delta,
                    "profit_cents": delta - position.entry_cost_cents,
                    "reasons": ";".join(reasons),
                }
            )
        return delta

    for code, reasons in sorted(exits.items()):
        if code not in state.positions:
            continue
        position = state.positions[code]
        if position.entry_index >= session_index:
            order(code, "sell", "exit_blocked", "t_plus_one", None, position.entry_quantity)
            continue
        result, price = _constraint(events.get(code), "sell", scenario)
        status = (
            "filled"
            if result == "filled"
            else "execution_unknown"
            if result == "execution_unknown"
            else "exit_blocked"
        )
        order(code, "sell", status, result, price, position.entry_quantity)
        if result == "execution_unknown":
            unknown(code)
            return
        if result != "filled" or price is None:
            state.exit_queue[code] = reasons
            continue
        event = events[code]
        assert event.factor is not None
        fill(
            code,
            "sell",
            position.units * event.factor,
            position.units,
            price,
            event.factor,
            reasons,
        )
        del state.positions[code]
        state.exit_queue.pop(code, None)
        ledger.sold.add(code)
    if plan is None or plan.execution_date != day or plan.nav_cents is None or state.paused:
        return
    for row in plan.buys:
        code = str(row["ts_code"])
        if code in state.positions or code in ledger.sold or len(ledger.bought) >= 2:
            continue
        if len(state.positions) >= 5:
            break
        event = events.get(code)
        # 已知价格条件不满足就没有发单；无关缺证不应制造未知成交。
        if event and event.quote_cents is not None and event.reference_cents is not None:
            lower = int(
                (Decimal(event.reference_cents) * Decimal("0.97")).to_integral_value(ROUND_CEILING)
            )
            upper = min(
                int(row["limit_cents"]),
                int(
                    (Decimal(event.reference_cents) * Decimal("1.02")).to_integral_value(
                        ROUND_FLOOR
                    )
                ),
            )
            if not lower <= event.quote_cents <= upper:
                order(
                    code,
                    "buy",
                    "not_submitted",
                    "price_condition",
                    None,
                    int(row["reference_quantity"]),
                    int(row["rank"]),
                    int(row["limit_cents"]),
                )
                continue
        result, price = _constraint(event, "buy", scenario)
        if result == "filled" and event and price is not None and event.reference_cents:
            lower = int(
                (Decimal(event.reference_cents) * Decimal("0.97")).to_integral_value(ROUND_CEILING)
            )
            upper = min(int(row["limit_cents"]), (event.reference_cents * 102) // 100)
            if not lower <= price <= upper:
                result = "impact_outside_condition"
        status = (
            "filled"
            if result == "filled"
            else "execution_unknown"
            if result == "execution_unknown"
            else "not_filled"
        )
        recorded = order(
            code,
            "buy",
            status,
            result,
            price,
            int(row["reference_quantity"]),
            int(row["rank"]),
            int(row["limit_cents"]),
        )
        if result == "execution_unknown":
            unknown(code)
            return
        if result != "filled" or price is None or event is None or event.factor is None:
            continue
        risks = [position_risk(p, day, scenario) for p in state.positions.values()]
        if any(r is None for r in risks):
            recorded.update(status="not_submitted", reason="risk_unknown")
            continue
        risk_budget = max(0, int(plan.nav_cents * 0.04) - sum(r or 0 for r in risks))
        exposure = sum(
            round_money(
                p.units
                * (p.last_factor or p.entry_factor)
                * (p.last_close_cents or p.entry_price_cents)
            )
            for p in state.positions.values()
        )
        cash_budget = min(available, max(0, int(plan.nav_cents * plan.exposure_cap) - exposure))
        q = quantity_for_budget(
            code,
            price,
            plan.nav_cents,
            cash_budget,
            risk_budget,
            float(row["stop_distance"]),
            day,
            scenario,
            maximum=int(row["reference_quantity"]),
        )
        cost = roundtrip_cost(q, event.quote_cents or price, day, scenario)
        edge = float(row["expected_return"]) - cost
        score = edge - 0.25 * max(0, -float(row["q10_return"]))
        if q == 0 or not valid_number(score) or edge <= 0 or score <= 0:
            recorded.update(status="not_submitted", reason="budget_or_net_edge")
            continue
        units = Decimal(q) / event.factor
        delta = fill(code, "buy", Decimal(q), units, price, event.factor, [])
        available += delta
        state.positions[code] = GrowthPosition(
            code,
            units,
            q,
            event.factor,
            price,
            day,
            session_index,
            Decimal(price) * event.factor * (1 - Decimal(str(row["stop_distance"]))),
            float(row["stop_distance"]),
            int(row["horizon"]),
            -delta,
            last_factor=event.factor,
            last_close_cents=price,
        )
        ledger.bought.add(code)


def mark_close(
    state: GrowthAccountState,
    quotes: pd.DataFrame,
    day: date,
    session_index: int,
    ledger: GrowthDayLedger,
    scenario: str,
) -> None:
    """Mark actual holdings without forward filling; tighten stops only on known inputs."""
    lookup = quotes.set_index("ts_code").to_dict("index") if not quotes.empty else {}
    total = 0
    known = not state.path_unknown
    for code, position in state.positions.items():
        row = lookup.get(code, {})
        close, factor = row.get("close"), row.get("factor")
        position.age = session_index - position.entry_index + 1
        value = None
        if valid_number(close) and valid_number(factor) and close > 0 and factor > 0:
            position.last_close_cents = round_money(Decimal(str(close)) * 100)
            position.last_factor = Decimal(str(factor))
            value = round_money(position.units * position.last_factor * position.last_close_cents)
            total += value
            if valid_number(row.get("atr20")):
                stop = (
                    Decimal(position.last_close_cents) * position.last_factor
                    - Decimal("2.5") * Decimal(str(row["atr20"])) * 100 * position.last_factor
                )
                position.stop_scaled = max(position.stop_scaled, stop)
        else:
            position.last_close_cents = None
            position.last_factor = None
            known = False
        ledger.rows["positions"].append(
            {
                "session_date": day,
                "ts_code": code,
                "units": str(position.units),
                "entry_quantity": position.entry_quantity,
                "entry_factor": str(position.entry_factor),
                "entry_date": position.entry_date,
                "factor": str(position.last_factor) if position.last_factor is not None else None,
                "close_cents": position.last_close_cents,
                "value_cents": value,
                "stop_scaled": str(position.stop_scaled),
                "age": position.age,
            }
        )
    nav = state.cash_cents + total if known else None
    state.last_nav_cents = nav
    if nav is None:
        state.nav_gap = True
    else:
        state.high_water_cents = max(state.high_water_cents, nav)
        if nav <= state.high_water_cents * 0.85:
            state.paused = True
    risks = [position_risk(p, day, scenario) for p in state.positions.values()]
    state.next_index = session_index + 1
    ledger.rows["daily-nav"].append(
        {
            "session_date": day,
            "cash_cents": state.cash_cents,
            "market_value_cents": total if known else None,
            "nav_cents": nav,
            "high_water_cents": state.high_water_cents,
            "drawdown": 1 - nav / state.high_water_cents if nav is not None else None,
            "status": "path_unknown"
            if state.path_unknown
            else "known"
            if known
            else "valuation_unknown",
            "paused": state.paused,
            "position_count": len(state.positions),
            "risk_cents": None if any(r is None for r in risks) else sum(r or 0 for r in risks),
            "exposure_cap": state.last_exposure_cap,
        }
    )
