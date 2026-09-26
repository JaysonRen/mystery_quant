"""Frozen four-session execution assumptions for surge research labels."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mystery_quant.strategies.swing_policy import (
    FeeSchedule,
    fee_breakdown,
    opening_suspension_state,
)

Revision = Literal["literal", "calculation_revision"]
SCENARIOS = (10, 25)
_BUDGET_CENTS = 1_000_000
_FEES = FeeSchedule(impact_ppm=0)


@dataclass(frozen=True)
class SurgeLabelContract:
    """Fixed event policy and an explicit calculation revision."""

    revision: Revision = "calculation_revision"

    def __post_init__(self) -> None:
        if self.revision not in ("literal", "calculation_revision"):
            raise ValueError("unsupported surge calculation revision")


def board_thresholds(ts_code: str) -> tuple[Decimal, Decimal, int, int]:
    """Return target, stop, minimum quantity and quantity step by board."""
    if ts_code.startswith("68") and ts_code.endswith(".SH"):
        return Decimal("0.12"), Decimal("0.06"), 200, 1
    if ts_code.startswith("30") and ts_code.endswith(".SZ"):
        return Decimal("0.12"), Decimal("0.06"), 100, 100
    if (ts_code.startswith("00") and ts_code.endswith(".SZ")) or (
        ts_code.startswith("60") and ts_code.endswith(".SH")
    ):
        return Decimal("0.08"), Decimal("0.04"), 100, 100
    raise ValueError("unsupported surge stock board")


def cents(value: Decimal) -> int:
    """Round a non-negative research price or amount to integer cents."""
    if not value.is_finite() or value < 0:
        raise ValueError("price or amount must be finite and non-negative")
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def impacted_price(open_cents: int, basis_points: int, side: Literal["buy", "sell"]) -> int:
    """Apply one side of impact to a price already represented in cents."""
    factor = Decimal(1) + (Decimal(basis_points) / 10_000) * (1 if side == "buy" else -1)
    return cents(Decimal(open_cents) * factor)


def literal_impacted_price(
    open_cents: Decimal | int, basis_points: int, side: Literal["buy", "sell"]
) -> Decimal:
    """Apply prototype impact without rounding a proxy fill to cents."""
    factor = Decimal(1) + (Decimal(basis_points) / 10_000) * (1 if side == "buy" else -1)
    return Decimal(open_cents) * factor


def buy_quantity(open_cents: int, basis_points: int, ts_code: str, revision: Revision) -> int:
    """Size an independent 10,000 yuan event under the selected revision."""
    _, _, minimum, step = board_thresholds(ts_code)
    if open_cents <= 0:
        return 0
    if revision == "literal":
        if step == 1:
            quantity = _BUDGET_CENTS // open_cents
        else:
            quantity = (_BUDGET_CENTS // (open_cents * step)) * step
        return quantity if quantity >= minimum else 0
    entry_cents = impacted_price(open_cents, basis_points, "buy")
    quantity = (_BUDGET_CENTS // (entry_cents * step)) * step
    while quantity >= minimum:
        notional = quantity * entry_cents
        fees = fee_breakdown(notional, "buy", _FEES)
        if notional + sum(fees.values()) <= _BUDGET_CENTS:
            return quantity
        quantity -= step
    return 0


def net_trade(
    entry_cents: Decimal | int,
    exit_cents: Decimal | int,
    quantity: int,
    revision: Revision,
) -> tuple[Decimal | int, Decimal | int, float]:
    """Calculate fee-inclusive proxy cash flow without charging impact twice."""
    if revision == "literal":
        buy = Decimal(quantity) * Decimal(entry_cents)
        sell = Decimal(quantity) * Decimal(exit_cents)
        buy_cost = buy + max(Decimal(500), Decimal("0.0003") * buy) + Decimal("0.00001") * buy
        proceeds = sell - max(Decimal(500), Decimal("0.0003") * sell) - Decimal("0.00051") * sell
        return buy_cost, proceeds, float(proceeds / buy_cost - 1)
    buy_int = quantity * cents(Decimal(entry_cents))
    sell_int = quantity * cents(Decimal(exit_cents))
    buy_cost_int = buy_int + sum(fee_breakdown(buy_int, "buy", _FEES).values())
    proceeds_int = sell_int - sum(fee_breakdown(sell_int, "sell", _FEES).values())
    return buy_cost_int, proceeds_int, float(Decimal(proceeds_int) / buy_cost_int - 1)


def suspension_at_open(
    status: str, suspend_type: str | None, suspend_timing: str | None, revision: Revision
) -> bool | None:
    """Resolve opening suspension from an observed partition and its record."""
    if status == "unknown":
        return None
    if status == "not_marked":
        return False
    if status != "marked":
        return None
    if revision == "literal":
        return True
    return opening_suspension_state(suspend_type, suspend_timing)
