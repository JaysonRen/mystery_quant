"""Typed in-memory state used by the short-swing account replay."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Literal

from mystery_quant.strategies.swing_policy import OpenEvent

OrderSide = Literal["buy", "sell"]
OrderStatus = Literal["scheduled", "filled", "blocked", "unknown", "rejected"]
MarkQuality = Literal["current", "stale_valuation", "unknown"]


@dataclass(frozen=True)
class CandidateIntent:
    """A ranked candidate frozen after a signal-day close."""

    signal_date: date
    ts_code: str
    rank: int
    selector_id: str = "rule_trend_pullback_v1"
    score: float | None = None

    def __post_init__(self) -> None:
        """Validate the fields that determine candidate ordering."""
        if self.rank < 1:
            raise ValueError("candidate rank must be positive")
        if not self.ts_code.strip():
            raise ValueError("candidate ts_code must not be empty")


@dataclass(frozen=True, init=False)
class CloseEvent:
    """Information available at one market close for valuation and exit decisions."""

    session_date: date
    ts_code: str
    close_cents: int | None
    adj_factor: Decimal | None
    evidence_status: str

    def __init__(
        self,
        session_date: date | None = None,
        ts_code: str | None = None,
        close_cents: int | None = None,
        adj_factor: object = Decimal("1"),
        evidence_status: str = "known",
        *,
        session: date | None = None,
        date: date | None = None,
        code: str | None = None,
        close: int | None = None,
        data_evidence_status: str | None = None,
    ) -> None:
        """Create a close event using canonical names or concise aliases."""
        resolved_date = session_date if session_date is not None else session
        if resolved_date is None:
            resolved_date = date
        resolved_code = ts_code if ts_code is not None else code
        if resolved_date is None or resolved_code is None:
            raise ValueError("closing event requires session_date and ts_code")
        if close_cents is None:
            close_cents = close
        resolved_factor = _decimal_or_none(adj_factor)
        if data_evidence_status is not None:
            evidence_status = data_evidence_status
        object.__setattr__(self, "session_date", resolved_date)
        object.__setattr__(self, "ts_code", resolved_code)
        object.__setattr__(self, "close_cents", close_cents)
        object.__setattr__(self, "adj_factor", resolved_factor)
        object.__setattr__(self, "evidence_status", evidence_status)

    @property
    def date(self) -> date:
        """Return the close session date."""
        return self.session_date

    @property
    def code(self) -> str:
        """Return the security code."""
        return self.ts_code

    @property
    def close(self) -> int | None:
        """Return the raw close in cents."""
        return self.close_cents


@dataclass(frozen=True)
class AccountLimits:
    """Fixed cash, position, and entry limits for the five万元 account."""

    initial_cash_cents: int = 5_000_000
    max_positions: int = 4
    per_position_cash_cap_cents: int = 1_000_000
    per_position_nav_fraction: float = 0.20
    max_entry_exposure_fraction: float = 0.80
    reserve_nav_fraction: float = 0.20
    max_new_positions_per_day: int = 2
    pool_size: int = 5
    lot_size: int = 100
    recycle_same_open_proceeds: bool = False

    def __post_init__(self) -> None:
        """Reject negative cash limits and invalid fractional controls."""
        integer_values = (
            self.initial_cash_cents,
            self.max_positions,
            self.per_position_cash_cap_cents,
            self.max_new_positions_per_day,
            self.pool_size,
            self.lot_size,
        )
        if any(type(value) is not int or value <= 0 for value in integer_values):
            raise ValueError("account integer limits must be positive")
        fractions = (
            self.per_position_nav_fraction,
            self.max_entry_exposure_fraction,
            self.reserve_nav_fraction,
        )
        if any(not 0 <= value <= 1 for value in fractions):
            raise ValueError("account fractions must be in [0, 1]")


@dataclass
class Position:
    """One open economic position with raw shares kept separate from proxy units."""

    signal_date: date
    entry_date: date
    entry_session_index: int
    raw_entry_quantity: int
    entry_price_cents: int
    entry_adj_factor: Decimal
    total_entry_cost_cents: int
    last_mark_cents: int | None = None
    last_mark_adj_factor: Decimal | None = None
    last_mark_date: date | None = None
    mark_quality: MarkQuality = "unknown"
    pending_exit: bool = False
    first_exit_reason: str | None = None
    planned_exit_date: date | None = None
    corporate_action_proxy: bool = False

    @property
    def raw_quantity(self) -> int:
        """Return the actual recorded entry share count."""
        return self.raw_entry_quantity


@dataclass
class Order:
    """A candidate or exit order and its latest execution attempt."""

    order_id: str
    ts_code: str
    side: OrderSide
    signal_date: date | None
    decision_date: date
    scheduled_execution_date: date
    actual_execution_date: date | None = None
    quantity: int = 0
    status: OrderStatus = "scheduled"
    reason_code: str | None = None
    price_cents: int | None = None
    attempt_count: int = 0
    blocked_attempts: list[tuple[date, str]] = field(default_factory=list)

    @property
    def trade_date(self) -> date:
        """Return the scheduled date for compatibility with simple report consumers."""
        return self.scheduled_execution_date


@dataclass(frozen=True)
class Fill:
    """A confirmed proxy fill; ``quantity`` is always the raw share count."""

    order_id: str
    execution_date: date
    ts_code: str
    side: OrderSide
    quantity: int
    economic_quantity: Decimal
    price_cents: int
    notional_cents: int
    fees: dict[str, int]
    cash_delta_cents: int
    corporate_action_proxy: bool = False

    @property
    def raw_quantity(self) -> int:
        """Return the actual raw quantity recorded by the fill."""
        return self.quantity


@dataclass(frozen=True)
class CashLedgerEntry:
    """One cash movement, including fees through the signed delta."""

    event_date: date
    event_type: str
    cash_delta_cents: int
    ts_code: str | None = None
    order_id: str | None = None

    @property
    def timestamp_date(self) -> date:
        """Return the ledger event date."""
        return self.event_date


@dataclass(frozen=True)
class DailyNav:
    """End-of-day account valuation and data-quality state."""

    session_date: date
    cash_cents: int
    nav_cents: int
    known_position_value_cents: int
    gross_exposure_cents: int
    open_position_count: int
    stale_position_count: int
    unvalued_position_count: int
    stress_nav_cents: int
    nav_quality: MarkQuality

    @property
    def date(self) -> date:
        """Return the NAV session date."""
        return self.session_date


@dataclass
class AccountState:
    """Mutable account state owned by one replay run."""

    initial_cash_cents: int
    cash_cents: int
    previous_close_nav_cents: int
    positions: dict[str, Position] = field(default_factory=dict)
    orders: list[Order] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    cash_ledger: list[CashLedgerEntry] = field(default_factory=list)
    nav_history: list[DailyNav] = field(default_factory=list)
    daily_new_position_count: int = 0
    recently_sold: set[str] = field(default_factory=set)

    @classmethod
    def new(cls, initial_cash_cents: int) -> AccountState:
        """Create a fresh account with all cash available."""
        if initial_cash_cents <= 0:
            raise ValueError("initial cash must be positive")
        return cls(initial_cash_cents, initial_cash_cents, initial_cash_cents)


@dataclass(frozen=True)
class AccountRunResult:
    """Immutable view of the completed replay and its final state."""

    state: AccountState
    calendar: tuple[date, ...]

    @property
    def cash_cents(self) -> int:
        """Return final cash."""
        return self.state.cash_cents

    @property
    def positions(self) -> dict[str, Position]:
        """Return remaining positions."""
        return self.state.positions

    @property
    def orders(self) -> tuple[Order, ...]:
        """Return all candidate and exit orders."""
        return tuple(self.state.orders)

    @property
    def fills(self) -> tuple[Fill, ...]:
        """Return confirmed fills."""
        return tuple(self.state.fills)

    @property
    def cash_ledger(self) -> tuple[CashLedgerEntry, ...]:
        """Return all cash movements."""
        return tuple(self.state.cash_ledger)

    @property
    def nav_history(self) -> tuple[DailyNav, ...]:
        """Return end-of-day NAV snapshots."""
        return tuple(self.state.nav_history)

    @property
    def final_nav_cents(self) -> int:
        """Return final marked NAV or initial cash for an empty calendar."""
        if not self.state.nav_history:
            return self.state.previous_close_nav_cents
        return self.state.nav_history[-1].nav_cents

    @property
    def stale_valuation_count(self) -> int:
        """Return the number of positions retaining a stale valuation."""
        return sum(
            position.mark_quality == "stale_valuation" for position in self.state.positions.values()
        )

    @property
    def unvalued_position_count(self) -> int:
        """Return the number of positions without any usable valuation."""
        return sum(position.mark_quality == "unknown" for position in self.state.positions.values())


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return result if result.is_finite() else None


# These aliases make the account vocabulary easy to discover without duplicating types.
PortfolioLimits = AccountLimits
Candidate = CandidateIntent
NavSnapshot = DailyNav


__all__ = [
    "AccountLimits",
    "AccountRunResult",
    "AccountState",
    "Candidate",
    "CandidateIntent",
    "CashLedgerEntry",
    "CloseEvent",
    "DailyNav",
    "Fill",
    "NavSnapshot",
    "OpenEvent",
    "Order",
    "PortfolioLimits",
    "Position",
]
