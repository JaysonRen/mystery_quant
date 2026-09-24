"""Pure execution, fee, and close-exit policy for ``short_swing_v1``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from itertools import pairwise
from math import isfinite
from re import fullmatch
from typing import Literal, cast

Side = Literal["buy", "sell"]

_KNOWN_EVIDENCE = frozenset(
    {
        "known",
        "observed",
        "confirmed",
        "complete",
        "available",
        "rows_observed",
        "empty_confirmed",
    }
)
_UNKNOWN_WORDS = frozenset(
    {
        "unknown",
        "missing",
        "failed",
        "blocked",
        "unavailable",
        "unclassified",
        "unclear",
        "na",
        "n/a",
        "nan",
    }
)
_SAFE_RISK_VALUES = frozenset(
    {
        "normal",
        "clear",
        "safe",
        "not_st",
        "non_st",
        "false",
        "no",
        "n",
        "0",
    }
)
_RISK_PRESENT_VALUES = frozenset(
    {"st", "*st", "sst", "pt", "risk", "risky", "true", "yes", "y", "1"}
)
_FULL_DAY_TIMINGS = frozenset({"09:30-15:00", "09:30-11:30,13:00-15:00"})


@dataclass(frozen=True)
class EntryPolicy:
    """Opening-gap limits shared by labels, broker, and account replay."""

    gap_min: float = -0.02
    gap_max: float = 0.02

    def __post_init__(self) -> None:
        """Validate the configured opening interval."""
        if not all(isfinite(value) for value in (self.gap_min, self.gap_max)):
            raise ValueError("entry gap limits must be finite")
        if self.gap_min >= self.gap_max:
            raise ValueError("entry gap_min must be less than gap_max")


@dataclass(frozen=True)
class ExitPolicy:
    """Close-decision thresholds shared by labels and account replay."""

    close_stop_return: float = -0.025
    close_take_return: float = 0.04
    no_progress_after_one_night: float = 0.0
    maximum_planned_nights: int = 3
    mode: Literal["close_threshold", "fixed_horizon"] = "close_threshold"

    def __post_init__(self) -> None:
        """Validate the configured close policy."""
        returns = (
            self.close_stop_return,
            self.close_take_return,
            self.no_progress_after_one_night,
        )
        if not all(isfinite(value) for value in returns):
            raise ValueError("exit returns must be finite")
        if self.close_stop_return >= self.close_take_return:
            raise ValueError("exit stop must be below exit take")
        if type(self.maximum_planned_nights) is not int or self.maximum_planned_nights <= 0:
            raise ValueError("maximum_planned_nights must be positive")
        if self.mode not in ("close_threshold", "fixed_horizon"):
            raise ValueError("unsupported exit mode")

    @property
    def time_exit_age(self) -> int:
        """Return the close age that schedules the final planned-night exit."""
        return max(0, self.maximum_planned_nights - 1)


@dataclass(frozen=True, init=False)
class FeeSchedule:
    """Integer fee assumptions used by both labels and the account replay."""

    commission_ppm: int
    minimum_commission_cents: int
    transfer_ppm: int
    sell_stamp_ppm: int
    impact_ppm: int

    def __init__(
        self,
        commission_ppm: int = 300,
        minimum_commission_cents: int = 500,
        transfer_ppm: int = 10,
        sell_stamp_ppm: int = 500,
        impact_ppm: int = 1_000,
        *,
        impact_bps: int | None = None,
    ) -> None:
        """Create a fee schedule, accepting basis points as a convenience alias."""
        if impact_bps is not None:
            if impact_ppm != 1_000 and impact_ppm != impact_bps * 100:
                raise ValueError("impact_ppm and impact_bps disagree")
            impact_ppm = impact_bps * 100
        values = (
            commission_ppm,
            minimum_commission_cents,
            transfer_ppm,
            sell_stamp_ppm,
            impact_ppm,
        )
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError("fee settings must be non-negative integers")
        object.__setattr__(self, "commission_ppm", commission_ppm)
        object.__setattr__(self, "minimum_commission_cents", minimum_commission_cents)
        object.__setattr__(self, "transfer_ppm", transfer_ppm)
        object.__setattr__(self, "sell_stamp_ppm", sell_stamp_ppm)
        object.__setattr__(self, "impact_ppm", impact_ppm)

    @property
    def impact_bps(self) -> int:
        """Return the configured impact in basis points."""
        if self.impact_ppm % 100:
            raise ValueError("impact_ppm cannot be represented as whole basis points")
        return self.impact_ppm // 100


@dataclass(frozen=True, init=False)
class OpenEvent:
    """Information that is available at one market opening.

    The event intentionally contains no high, low, close, volume, or amount fields;
    this keeps opening decisions from accidentally consuming end-of-day information.
    """

    session_date: date
    ts_code: str
    open_cents: int | None
    pre_close_cents: int | None
    up_limit_cents: int | None
    down_limit_cents: int | None
    suspend_type: str | None
    suspend_timing: str | None
    risk_status: str | bool | int | None
    evidence_status: str
    risk_status_unknown: bool
    adj_factor: Decimal | None

    def __init__(
        self,
        session_date: date | None = None,
        ts_code: str | None = None,
        open_cents: int | None = None,
        pre_close_cents: int | None = None,
        up_limit_cents: int | None = None,
        down_limit_cents: int | None = None,
        *,
        suspend_type: str | None = None,
        suspend_timing: str | None = None,
        risk_status: str | bool | int | None = "normal",
        evidence_status: str = "known",
        risk_status_unknown: bool = False,
        adj_factor: object = 1,
        session: date | None = None,
        code: str | None = None,
        open: int | None = None,
        pre_close: int | None = None,
        up_limit: int | None = None,
        down_limit: int | None = None,
        suspension_type: str | None = None,
        suspension_timing: str | None = None,
        data_evidence_status: str | None = None,
    ) -> None:
        """Create an opening event using canonical names or concise field aliases."""
        resolved_date = session_date if session_date is not None else session
        resolved_code = ts_code if ts_code is not None else code
        if resolved_date is None or resolved_code is None:
            raise ValueError("opening event requires session_date and ts_code")
        if open_cents is None:
            open_cents = open
        if pre_close_cents is None:
            pre_close_cents = pre_close
        if up_limit_cents is None:
            up_limit_cents = up_limit
        if down_limit_cents is None:
            down_limit_cents = down_limit
        if suspend_type is None:
            suspend_type = suspension_type
        if suspend_timing is None:
            suspend_timing = suspension_timing
        if data_evidence_status is not None:
            evidence_status = data_evidence_status
        resolved_factor = _decimal_or_none(adj_factor)
        object.__setattr__(self, "session_date", resolved_date)
        object.__setattr__(self, "ts_code", resolved_code)
        object.__setattr__(self, "open_cents", open_cents)
        object.__setattr__(self, "pre_close_cents", pre_close_cents)
        object.__setattr__(self, "up_limit_cents", up_limit_cents)
        object.__setattr__(self, "down_limit_cents", down_limit_cents)
        object.__setattr__(self, "suspend_type", suspend_type)
        object.__setattr__(self, "suspend_timing", suspend_timing)
        object.__setattr__(self, "risk_status", risk_status)
        object.__setattr__(self, "evidence_status", evidence_status)
        object.__setattr__(self, "risk_status_unknown", risk_status_unknown)
        object.__setattr__(self, "adj_factor", resolved_factor)

    @property
    def session(self) -> date:
        """Return the opening session date."""
        return self.session_date

    @property
    def code(self) -> str:
        """Return the security code."""
        return self.ts_code

    @property
    def open(self) -> int | None:
        """Return the raw opening price in cents."""
        return self.open_cents

    @property
    def pre_close(self) -> int | None:
        """Return the raw reference close in cents."""
        return self.pre_close_cents

    @property
    def up_limit(self) -> int | None:
        """Return the actual upper limit in cents."""
        return self.up_limit_cents

    @property
    def down_limit(self) -> int | None:
        """Return the actual lower limit in cents."""
        return self.down_limit_cents

    @property
    def suspension_type(self) -> str | None:
        """Return the suspension event type."""
        return self.suspend_type

    @property
    def suspension_timing(self) -> str | None:
        """Return the suspension timing."""
        return self.suspend_timing

    @property
    def data_evidence_status(self) -> str:
        """Return the execution evidence status."""
        return self.evidence_status


@dataclass(frozen=True)
class ExecutionCheck:
    """Result of checking whether one opening event can be used."""

    side: Side
    allowed: bool
    status: Literal["eligible", "blocked", "unknown"]
    reason_code: str

    @property
    def eligible(self) -> bool:
        """Return whether the event is eligible for the requested side."""
        return self.allowed

    @property
    def is_eligible(self) -> bool:
        """Return whether the event is eligible for the requested side."""
        return self.allowed

    @property
    def reason(self) -> str:
        """Return the stable reason code."""
        return self.reason_code

    @property
    def is_known(self) -> bool:
        """Return whether the result is a confirmed block or eligibility decision."""
        return self.status != "unknown"


def rounded_rate(notional_cents: int, rate_ppm: int) -> int:
    """Return a non-negative half-up rounded fee in cents."""
    if type(notional_cents) is not int or notional_cents < 0:
        raise ValueError("notional must be a non-negative integer")
    if type(rate_ppm) is not int or rate_ppm < 0:
        raise ValueError("rate must be a non-negative integer")
    return (notional_cents * rate_ppm + 500_000) // 1_000_000


def fee_breakdown(
    notional_cents: int,
    side: Side,
    fees: FeeSchedule,
) -> dict[str, int]:
    """Return commission, transfer, stamp, and impact costs in cents."""
    if side not in ("buy", "sell"):
        raise ValueError("unsupported trade side")
    if type(notional_cents) is not int or notional_cents < 0:
        raise ValueError("notional must be a non-negative integer")
    if notional_cents == 0:
        return {"commission": 0, "transfer": 0, "stamp": 0, "impact": 0}
    return {
        "commission": max(
            fees.minimum_commission_cents,
            rounded_rate(notional_cents, fees.commission_ppm),
        ),
        "transfer": rounded_rate(notional_cents, fees.transfer_ppm),
        "stamp": (rounded_rate(notional_cents, fees.sell_stamp_ppm) if side == "sell" else 0),
        "impact": rounded_rate(notional_cents, fees.impact_ppm),
    }


def affordable_quantity(
    price_cents: int,
    budget_cents: int,
    fees: FeeSchedule,
    lot_size: int = 100,
) -> int:
    """Return the maximum whole-lot quantity whose full buy cost fits the budget."""
    if type(price_cents) is not int or price_cents <= 0:
        raise ValueError("price_cents must be a positive integer")
    if type(budget_cents) is not int or budget_cents < 0:
        raise ValueError("budget_cents must be a non-negative integer")
    if type(lot_size) is not int or lot_size <= 0:
        raise ValueError("lot_size must be a positive integer")
    low, high = 0, budget_cents // (price_cents * lot_size)
    while low < high:
        middle = (low + high + 1) // 2
        notional = middle * lot_size * price_cents
        total = notional + sum(fee_breakdown(notional, "buy", fees).values())
        if total <= budget_cents:
            low = middle
        else:
            high = middle - 1
    return low * lot_size


def opening_eligibility(
    event: OpenEvent,
    side: Side,
    policy: EntryPolicy | None = None,
) -> ExecutionCheck:
    """Check conservative next-open eligibility without using future daily fields."""
    if side not in ("buy", "sell"):
        raise ValueError("unsupported trade side")
    entry_policy = policy or EntryPolicy()
    evidence = _evidence_state(event.evidence_status)
    if evidence is not True:
        return _check(side, False, "unknown", "execution_evidence_unknown")
    required = (
        (event.open_cents, event.down_limit_cents)
        if side == "sell"
        else (
            event.open_cents,
            event.pre_close_cents,
            event.up_limit_cents,
            event.down_limit_cents,
        )
    )
    if not all(_positive_int(value) for value in required):
        return _check(side, False, "unknown", "missing_execution_price")

    suspension = _opening_suspension(event.suspend_type, event.suspend_timing)
    if suspension is None:
        return _check(side, False, "unknown", "suspension_status_unknown")
    if suspension:
        return _check(side, False, "blocked", "opening_suspension")

    open_cents = cast(int, event.open_cents)
    down_limit_cents = cast(int, event.down_limit_cents)
    if side == "sell":
        if open_cents <= down_limit_cents:
            return _check(side, False, "blocked", "sell_at_or_below_down_limit")
        return _check(side, True, "eligible", "eligible")

    risk_state = _risk_state(event.risk_status, event.risk_status_unknown)
    if risk_state is None:
        return _check(side, False, "unknown", "risk_status_unknown")
    if risk_state:
        return _check(side, False, "blocked", "risk_status_present")
    up_limit_cents = cast(int, event.up_limit_cents)
    pre_close_cents = cast(int, event.pre_close_cents)
    if open_cents <= down_limit_cents or open_cents >= up_limit_cents:
        return _check(side, False, "blocked", "opening_price_at_limit")
    gap_min = Decimal(str(entry_policy.gap_min))
    gap_max = Decimal(str(entry_policy.gap_max))
    open_ratio = Decimal(open_cents) / Decimal(pre_close_cents) - Decimal("1")
    if open_ratio < gap_min:
        return _check(side, False, "blocked", "opening_gap_below_minus_2pct")
    if open_ratio > gap_max:
        return _check(side, False, "blocked", "opening_gap_above_plus_2pct")
    return _check(side, True, "eligible", "eligible")


def next_session_date(session: date, calendar: tuple[date, ...]) -> date | None:
    """Return the next supplied market session without guessing holidays."""
    if any(left >= right for left, right in pairwise(calendar)):
        raise ValueError("calendar must be strictly increasing")
    try:
        position = calendar.index(session)
    except ValueError as exc:
        raise ValueError("session is not in the supplied calendar") from exc
    return calendar[position + 1] if position + 1 < len(calendar) else None


def close_exit_reason(
    age_sessions: int,
    gross_return: float | None,
    policy: ExitPolicy | None = None,
) -> str | None:
    """Return the first reason to schedule a sale at the next market open."""
    if type(age_sessions) is not int or age_sessions < 0:
        raise ValueError("position age must be a non-negative integer")
    exit_policy = policy or ExitPolicy()
    if exit_policy.mode == "fixed_horizon":
        return "time_exit" if age_sessions >= exit_policy.time_exit_age else None
    if age_sessions >= exit_policy.time_exit_age:
        return "time_exit"
    if gross_return is None or not isfinite(gross_return):
        return "information_risk"
    if gross_return <= exit_policy.close_stop_return:
        return "close_stop"
    if gross_return >= exit_policy.close_take_return:
        return "close_take"
    if age_sessions == 1 and gross_return <= exit_policy.no_progress_after_one_night:
        return "no_progress"
    return None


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
    entry_policy: EntryPolicy | None = None,
) -> BuyExecution | None:
    """Prepare a buy only when the opening event passes the common policy."""
    check = opening_eligibility(event, "buy", entry_policy)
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
    entry_policy: EntryPolicy | None = None,
) -> SellExecution | None:
    """Prepare a proxy sell while retaining the actual raw share quantity."""
    check = opening_eligibility(event, "sell", entry_policy)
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


def _check(
    side: Side,
    allowed: bool,
    status: Literal["eligible", "blocked", "unknown"],
    reason_code: str,
) -> ExecutionCheck:
    return ExecutionCheck(side, allowed, status, reason_code)


def _evidence_state(value: str | None) -> bool | None:
    if value is None:
        return None
    normalized = str(value).strip().lower()
    if normalized in _KNOWN_EVIDENCE:
        return True
    if normalized in _UNKNOWN_WORDS:
        return False
    return None


def _risk_state(value: object | None, unknown: bool) -> bool | None:
    if unknown:
        return None
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if type(value) is int:
        if value in (0, 1):
            return bool(value)
        return None
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if normalized in _SAFE_RISK_VALUES:
        return False
    if normalized in _UNKNOWN_WORDS:
        return None
    if normalized in _RISK_PRESENT_VALUES:
        return True
    return None


def _opening_suspension(suspend_type: str | None, timing: str | None) -> bool | None:
    if suspend_type is None:
        return False
    if not isinstance(suspend_type, str):
        return None
    if not suspend_type.strip():
        return False
    normalized_type = suspend_type.strip().upper()
    if normalized_type == "R":
        return False
    if normalized_type != "S":
        return None
    if timing is None:
        return True
    if not isinstance(timing, str):
        return None
    if not timing.strip():
        return True
    normalized_timing = timing.replace(" ", "")
    if normalized_timing in _FULL_DAY_TIMINGS:
        return True
    parsed: list[tuple[str, str]] = []
    for segment in normalized_timing.split(","):
        parsed_range = _parse_timing(segment)
        if parsed_range is None:
            return None
        parsed.append(parsed_range)
    return any(start <= "09:30" < end for start, end in parsed)


def opening_suspension_state(
    suspend_type: str | None,
    timing: str | None,
) -> bool | None:
    """Return whether a suspension record blocks the opening."""
    return _opening_suspension(suspend_type, timing)


def _parse_timing(value: str) -> tuple[str, str] | None:
    match = fullmatch(r"(\d{2}:\d{2})-(\d{2}:\d{2})", value)
    if match is None:
        return None
    start, end = match.groups()
    if not all(_valid_clock(value) for value in (start, end)):
        return None
    if start >= end:
        return None
    return start, end


def _valid_clock(value: str) -> bool:
    hour, minute = (int(part) for part in value.split(":"))
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _positive_int(value: int | None) -> bool:
    return type(value) is int and value > 0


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


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None:
        return None
    try:
        decimal_value = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return decimal_value if decimal_value.is_finite() else None


__all__ = [
    "BuyExecution",
    "EntryPolicy",
    "ExecutionCheck",
    "ExitPolicy",
    "FeeSchedule",
    "OpenEvent",
    "SellExecution",
    "Side",
    "affordable_quantity",
    "close_exit_reason",
    "fee_breakdown",
    "next_session_date",
    "opening_eligibility",
    "opening_suspension_state",
    "prepare_buy",
    "prepare_sell",
    "rounded_rate",
]
