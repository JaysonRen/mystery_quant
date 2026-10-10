"""Integer execution policy shared by v2 independent events and cash accounts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mystery_quant.strategies.swing_policy import FeeSchedule, OpenEvent, fee_breakdown


@dataclass(frozen=True)
class SurgeV2Intent:
    """Information frozen at signal close; no future entry or exit fields."""

    signal_date: date
    ts_code: str
    recipe_id: str
    rank: int
    stop_policy: str
    stop_ratio: float
    target_ratio: float
    signal_adj_factor: Decimal | None = None

    def __post_init__(self) -> None:
        if self.rank < 1 or self.stop_policy not in ("fixed", "atr"):
            raise ValueError("invalid frozen intent")
        if not 0 < self.stop_ratio < 1 or not 0 < self.target_ratio < 1:
            raise ValueError("invalid frozen thresholds")


@dataclass(frozen=True)
class SurgeV2OpenEvent:
    """Opening-only information with explicit historical evidence assumptions."""

    event: OpenEvent
    evidence_as_of: str
    evidence_basis: str = "daily_proxy_assumption"
    suspension_status: str = "clear"
    corporate_action_status: str = "clear"


@dataclass(frozen=True)
class SurgeV2BarEvent:
    """Daily information consumed after the opening decisions have completed."""

    session_date: date
    ts_code: str
    high_cents: int | None
    low_cents: int | None
    close_cents: int | None
    down_limit_cents: int | None
    up_limit_cents: int | None
    adj_factor: Decimal | None
    execution_status: str = "clear"
    evidence_as_of: str = "daily_close"
    evidence_basis: str = "daily_proxy_assumption"
    corporate_action_status: str = "unknown"
    reference_price_status: str = "unknown"

    @property
    def has_valid_prices(self) -> bool:
        """Require finite positive, consistent daily range for touch observations."""
        values = (self.high_cents, self.low_cents, self.close_cents)
        if any(type(value) is not int or value <= 0 for value in values):
            return False
        assert self.high_cents is not None and self.low_cents is not None
        assert self.close_cents is not None
        return self.low_cents <= self.close_cents <= self.high_cents


@dataclass(frozen=True)
class SurgeV2Session:
    """One market session, with opening and later bar maps kept separate."""

    session_date: date
    opens: dict[str, SurgeV2OpenEvent]
    bars: dict[str, SurgeV2BarEvent]


@dataclass(frozen=True)
class SurgeV2AccountLimits:
    """Explicit v2 cash and risk limits, independent of legacy AccountLimits defaults."""

    initial_cash_cents: int
    max_positions: int
    max_new_positions_per_day: int
    single_nav_ratio: Decimal
    total_nav_ratio: Decimal
    planned_risk_ratio: Decimal
    drawdown_pause: Decimal

    @classmethod
    def frozen(cls) -> SurgeV2AccountLimits:
        """Return the declared five万元, two-position research account."""
        return cls(
            5000000, 2, 1, Decimal("0.25"), Decimal("0.50"), Decimal("0.01"), Decimal("0.10")
        )

    def __post_init__(self) -> None:
        if self.initial_cash_cents <= 0 or self.max_positions <= 0:
            raise ValueError("account limits must be positive")
        if self.max_new_positions_per_day != 1:
            raise ValueError("v2 allows exactly one successful entry per session")
        if any(
            not 0 < value <= 1
            for value in (
                self.single_nav_ratio,
                self.total_nav_ratio,
                self.planned_risk_ratio,
                self.drawdown_pause,
            )
        ):
            raise ValueError("account ratios must lie in (0, 1]")


def round_cents(value: Decimal) -> int:
    """Round a nonnegative monetary value to cents using HALF_UP."""
    if not value.is_finite() or value < 0:
        raise ValueError("money must be finite and nonnegative")
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def raw_price_cents(value: object) -> int | None:
    """Convert a positive finite raw yuan price to integer cents, or unknown."""
    try:
        number = Decimal(str(value))
    except ArithmeticError:
        return None
    if not number.is_finite() or number <= 0:
        return None
    result = round_cents(number * 100)
    return result if result > 0 else None


def effective_price(price: int, cost_bp: int, side: Literal["buy", "sell"]) -> int:
    """Apply frozen price impact once, before computing cash fees."""
    if cost_bp not in (10, 25) or price <= 0:
        raise ValueError("invalid v2 price or cost scenario")
    return round_cents(
        Decimal(price) * (1 + Decimal(cost_bp) / 10000 * (1 if side == "buy" else -1))
    )


def cash_flow(
    price: int, quantity: int, side: Literal["buy", "sell"]
) -> tuple[int, dict[str, int]]:
    """Compute positive cash spent or received, retaining individually rounded fees."""
    if price <= 0 or quantity <= 0:
        raise ValueError("trade price and quantity must be positive")
    notional = price * quantity
    fees = fee_breakdown(notional, side, FeeSchedule(impact_ppm=0))
    return notional + (1 if side == "buy" else -1) * sum(fees.values()), fees


def maximum_quantity(
    ts_code: str, entry: int, stop: int, cost_bp: int, budget: int, risk_budget: int | None
) -> int:
    """Find the largest legal lot satisfying cash and fee-inclusive planned stop risk."""
    minimum, step = (200, 1) if ts_code.startswith("68") else (100, 100)
    if budget <= 0:
        return 0
    stop_effective = effective_price(stop, cost_bp, "sell")
    low, high = 0, max(0, (budget // entry - minimum) // step + 1)
    while low < high:
        mid = (low + high + 1) // 2
        quantity = minimum + (mid - 1) * step
        buy, _ = cash_flow(entry, quantity, "buy")
        sell, _ = cash_flow(stop_effective, quantity, "sell")
        if buy <= budget and (risk_budget is None or buy - sell <= risk_budget):
            low = mid
        else:
            high = mid - 1
    return minimum + (low - 1) * step if low else 0


def check_v2_open(event: SurgeV2OpenEvent | None, side: Literal["buy", "sell"]) -> tuple[str, str]:
    """Check opening fields only; known blocks and unknown evidence remain distinct."""
    if event is None:
        return "unknown", "opening_event_missing"
    e = event.event
    if event.evidence_basis == "post_close_only" or event.suspension_status == "unknown":
        return "unknown", "opening_evidence_unknown"
    if e.evidence_status != "known":
        return "unknown", "opening_evidence_unknown"
    if event.suspension_status == "blocked":
        return "blocked", "opening_suspended"
    if event.corporate_action_status != "clear":
        return "unknown", "corporate_action_unknown"
    required = (
        (e.open_cents, e.down_limit_cents)
        if side == "sell"
        else (e.open_cents, e.pre_close_cents, e.down_limit_cents, e.up_limit_cents)
    )
    if any(type(value) is not int or value <= 0 for value in required):
        return "unknown", "opening_price_missing"
    assert e.open_cents is not None and e.down_limit_cents is not None
    if e.open_cents <= e.down_limit_cents:
        return "blocked", "at_down_limit"
    if side == "sell":
        return "eligible", "eligible"
    if e.risk_status_unknown or e.risk_status is None:
        return "unknown", "st_unknown"
    if e.risk_status != "normal":
        return "blocked", "st_flagged"
    assert e.up_limit_cents is not None and e.pre_close_cents is not None
    if e.down_limit_cents >= e.up_limit_cents:
        return "unknown", "limits_inconsistent"
    if e.open_cents >= e.up_limit_cents:
        return "blocked", "at_up_limit"
    gap = Decimal(e.open_cents) / e.pre_close_cents - 1
    if not Decimal("-0.02") <= gap <= Decimal("0.02"):
        return "blocked", "gap_outside_frozen_bounds"
    return "eligible", "eligible"
