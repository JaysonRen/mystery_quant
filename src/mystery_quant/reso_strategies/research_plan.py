"""Build non-executable next-open research plans from consolidated candidates."""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation

import pandas as pd

from mystery_quant.strategies.swing_policy import FeeSchedule, affordable_quantity, fee_breakdown

PLAN_COLUMNS = (
    "trade_date",
    "ts_code",
    "strategy",
    "matched",
    "entry_low",
    "entry_high",
    "invalid_price",
    "stop_price",
    "quantity_cap",
    "reserved_cash",
    "entry_session",
    "exit_policy",
)


def _tick(price: Decimal, mode: str) -> int:
    rounded = price.quantize(
        Decimal("0.01"), rounding=ROUND_CEILING if mode == "up" else ROUND_FLOOR
    )
    return int(rounded * 100)


def build_research_plan(
    selected: pd.DataFrame,
    *,
    capital_cents: int = 5_000_000,
    fees: FeeSchedule | None = None,
) -> pd.DataFrame:
    """Reserve bounded research cash and quantities without asserting execution.

    Args:
        selected: One-symbol-per-row research candidates from the unified pool.
        capital_cents: Hypothetical initial cash, independent of real positions.
        fees: Shared integer buy fee and slippage assumptions.

    Returns:
        Whole-lot next-open plans; unavailable cash creates no fabricated plan.
    """
    if selected.empty:
        return pd.DataFrame(columns=PLAN_COLUMNS)
    schedule = fees or FeeSchedule(impact_ppm=2_000)
    available = int(capital_cents * 0.9)
    max_single = int(capital_cents * 0.12)
    max_risk = int(capital_cents * 0.01)
    rows = []
    for item in selected.head(5).to_dict(orient="records"):
        try:
            close = Decimal(str(item["signal_close"]))
        except (InvalidOperation, ValueError):
            continue
        if not close.is_finite() or close <= 0:
            continue
        entry_low = _tick(close * Decimal("0.98"), "up")
        entry_high = _tick(close * Decimal("1.02"), "down")
        invalid = _tick(close * Decimal("0.98"), "down")
        stop = _tick(close * Decimal("0.95"), "down")
        risk_per_share = entry_high - stop
        if entry_high < entry_low or entry_high <= invalid or risk_per_share <= 0:
            continue
        value_qty = max_single // (entry_high * 100) * 100
        risk_qty = max_risk // (risk_per_share * 100) * 100
        cash_qty = affordable_quantity(entry_high, available, schedule, 100)
        quantity = min(value_qty, risk_qty, cash_qty)
        if quantity < 100:
            continue
        notional = quantity * entry_high
        buy_fees = sum(fee_breakdown(notional, "buy", schedule).values())
        reserved = notional + buy_fees
        available -= reserved
        rows.append(
            {
                "trade_date": item["trade_date"],
                "ts_code": item["ts_code"],
                "strategy": item["strategy"],
                "matched": item["matched"],
                "entry_low": entry_low / 100,
                "entry_high": entry_high / 100,
                "invalid_price": invalid / 100,
                "stop_price": stop / 100,
                "quantity_cap": quantity,
                "reserved_cash": reserved / 100,
                "entry_session": "next_observed_trading_session_open_only",
                "exit_policy": "third_sellable_session_open_after_entry",
            }
        )
    return pd.DataFrame(rows, columns=PLAN_COLUMNS)
