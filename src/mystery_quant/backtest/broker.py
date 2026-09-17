"""Pure broker calculations for conservative next-open proxy fills."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import cast

from mystery_quant.strategies.swing_policy import (
    ExecutionCheck,
    FeeSchedule,
    OpenEvent,
    Side,
    affordable_quantity,
    fee_breakdown,
    opening_eligibility,
)


@dataclass(frozen=True)
class BuyExecution:
    """A confirmed whole-lot buy with total cash cost."""

    quantity: int
    price_cents: int
    notional_cents: int
    fees: dict[str, int]
    total_cost_cents: int

    @property
    def cash_delta_cents(self) -> int:
        """Return the signed cash movement for the buy."""
        return -self.total_cost_cents


@dataclass(frozen=True)
class SellExecution:
    """A confirmed sell retaining raw shares and economic proxy units separately."""

    raw_quantity: int
    economic_quantity: Decimal
    price_cents: int
    notional_cents: int
    fees: dict[str, int]
    net_proceeds_cents: int
    corporate_action_proxy: bool

    @property
    def quantity(self) -> int:
        """Return raw shares, never the potentially fractional proxy quantity."""
        return self.raw_quantity

    @property
    def cash_delta_cents(self) -> int:
        """Return the signed cash movement for the sell."""
        return self.net_proceeds_cents


def prepare_buy(
    event: OpenEvent,
    budget_cents: int,
    fees: FeeSchedule,
    lot_size: int = 100,
) -> BuyExecution | None:
    """Prepare a buy only when the opening event passes the common policy."""
    check = opening_eligibility(event, "buy")
    if not check.allowed:
        return None
    if _positive_factor(event.adj_factor) is None:
        return None
    price_cents = cast(int, event.open_cents)
    quantity = affordable_quantity(price_cents, budget_cents, fees, lot_size)
    if quantity == 0:
        return None
    notional = quantity * price_cents
    breakdown = fee_breakdown(notional, "buy", fees)
    return BuyExecution(
        quantity,
        price_cents,
        notional,
        breakdown,
        notional + sum(breakdown.values()),
    )


def prepare_sell(
    event: OpenEvent,
    raw_quantity: int,
    entry_adj_factor: Decimal | None,
    current_adj_factor: Decimal | None,
    fees: FeeSchedule,
) -> SellExecution | None:
    """Prepare a proxy sell while retaining the actual raw share quantity."""
    check = opening_eligibility(event, "sell")
    if not check.allowed:
        return None
    if type(raw_quantity) is not int or raw_quantity <= 0:
        return None
    entry_factor = _positive_factor(entry_adj_factor)
    current_factor = _positive_factor(current_adj_factor)
    if entry_factor is None or current_factor is None:
        return None
    economic_quantity = Decimal(raw_quantity) * current_factor / entry_factor
    price_cents = cast(int, event.open_cents)
    notional = _round_decimal(economic_quantity * price_cents)
    breakdown = fee_breakdown(notional, "sell", fees)
    return SellExecution(
        raw_quantity=raw_quantity,
        economic_quantity=economic_quantity,
        price_cents=price_cents,
        notional_cents=notional,
        fees=breakdown,
        net_proceeds_cents=notional - sum(breakdown.values()),
        corporate_action_proxy=current_factor != entry_factor,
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


def _round_decimal(value: Decimal) -> int:
    """Round a positive decimal notional to integer cents."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _positive_factor(value: object) -> Decimal | None:
    """Normalize a finite positive adjustment factor for proxy arithmetic."""
    if value is None:
        return None
    try:
        factor = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return factor if factor.is_finite() and factor > 0 else None


__all__ = [
    "BuyExecution",
    "SellExecution",
    "check_open",
    "execute_buy",
    "execute_sell",
    "prepare_buy",
    "prepare_sell",
]
