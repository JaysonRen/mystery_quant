"""Pure broker calculations for conservative next-open proxy fills."""

from __future__ import annotations

from decimal import Decimal
from typing import cast

from mystery_quant.strategies.swing_policy import (
    BuyExecution,
    ExecutionCheck,
    FeeSchedule,
    OpenEvent,
    SellExecution,
    Side,
    opening_eligibility,
    prepare_buy,
    prepare_sell,
)


def execute_buy(
    event: OpenEvent,
    budget_cents: int,
    fees: FeeSchedule,
    lot_size: int = 100,
) -> BuyExecution | None:
    """Alias for :func:`prepare_buy`."""
    return prepare_buy(event, budget_cents, fees, lot_size)


def execute_sell(
    event: OpenEvent,
    raw_quantity: int,
    entry_adj_factor: Decimal | None,
    current_adj_factor: Decimal | None,
    fees: FeeSchedule,
) -> SellExecution | None:
    """Alias for :func:`prepare_sell`."""
    return prepare_sell(event, raw_quantity, entry_adj_factor, current_adj_factor, fees)


def check_open(event: OpenEvent, side: str) -> ExecutionCheck:
    """Expose the shared opening policy at the broker boundary."""
    if side not in ("buy", "sell"):
        raise ValueError("unsupported trade side")
    return opening_eligibility(event, cast(Side, side))


__all__ = [
    "BuyExecution",
    "SellExecution",
    "check_open",
    "execute_buy",
    "execute_sell",
    "prepare_buy",
    "prepare_sell",
]
