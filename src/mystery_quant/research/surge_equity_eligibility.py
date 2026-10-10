"""Pure saved-trade registration diagnostics; never settle cash or shares."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

PublicationEvidence = Literal["first_publication_verified", "current_index_only", "unknown"]
RegistrationStatus = Literal[
    "event_cause_pending",
    "event_identity_missing",
    "record_date_missing",
    "saved_record_date_position_present",
    "saved_record_date_position_missing",
    "entered_after_record_date",
]


@dataclass(frozen=True)
class RegistrationEvent:
    """One issuer event with explicit source and publication evidence level."""

    ts_code: str
    ex_date: date
    record_date: date | None
    source_id: str | None
    publication_evidence: PublicationEvidence = "unknown"


@dataclass(frozen=True)
class RegistrationTrade:
    """One unresolved saved lot and its independently verified buy fill."""

    trade_id: str
    ts_code: str
    event_date: date
    entry_date: date
    quantity: int
    buy_date: date
    buy_quantity: int
    sell_fill_count: int = 0


@dataclass(frozen=True)
class RegistrationPosition:
    """Saved end-of-day position of a specific trade, not an account aggregate."""

    trade_id: str
    ts_code: str
    session_date: date
    quantity: int


@dataclass(frozen=True)
class RegistrationAssessment:
    """Evidence status only; no settlement, profitability or trading decision."""

    trade_id: str
    status: RegistrationStatus
    record_date: date | None
    source_id: str | None
    publication_evidence: PublicationEvidence
    record_quantity: int | None = None

    @property
    def settlement_verified(self) -> bool:
        """Registration evidence alone never verifies settlement."""
        return False


def assess_registration(
    trade: RegistrationTrade,
    events: Sequence[RegistrationEvent],
    positions: Sequence[RegistrationPosition],
) -> RegistrationAssessment:
    """Assess one saved unresolved lot without reading data or replaying execution.

    Args:
        trade: Saved lot with buy date/quantity independently read from fills.
        events: Issuer evidence; selection requires exact stock and event date.
        positions: Saved position history, possibly containing other lots.

    Returns:
        Explicit event, registration and publication evidence states. Presence
        means only that the saved proxy position exists on the record date.

    Raises:
        ValueError: Conflicting buys, quantities, lots, dates or duplicate evidence.
    """
    if (
        not trade.trade_id
        or not trade.ts_code
        or type(trade.quantity) is not int
        or trade.quantity <= 0
        or type(trade.buy_quantity) is not int
        or trade.buy_quantity != trade.quantity
        or trade.buy_date != trade.entry_date
        or trade.entry_date > trade.event_date
        or type(trade.sell_fill_count) is not int
        or trade.sell_fill_count != 0
    ):
        raise ValueError("saved unresolved trade and buy evidence conflict")
    own_history = [row for row in positions if row.trade_id == trade.trade_id]
    if any(
        row.ts_code != trade.ts_code
        or row.session_date < trade.entry_date
        or type(row.quantity) is not int
        or row.quantity <= 0
        for row in own_history
    ):
        raise ValueError("saved trade history identity or dates conflict")
    matches = [
        event
        for event in events
        if event.ts_code == trade.ts_code and event.ex_date == trade.event_date
    ]
    if len(matches) > 1:
        raise ValueError("duplicate issuer event evidence")
    if not matches:
        return RegistrationAssessment(trade.trade_id, "event_cause_pending", None, None, "unknown")
    event = matches[0]
    if event.publication_evidence not in (
        "first_publication_verified",
        "current_index_only",
        "unknown",
    ):
        raise ValueError("invalid publication evidence level")
    status: RegistrationStatus
    record_quantity = None
    if not event.source_id:
        status = "event_identity_missing"
    elif event.record_date is None:
        status = "record_date_missing"
    else:
        if event.record_date >= event.ex_date:
            raise ValueError("issuer record date does not precede ex date")
        snapshots = [row for row in own_history if row.session_date == event.record_date]
        if len(snapshots) > 1:
            raise ValueError("duplicate record date position evidence")
        if snapshots:
            record_quantity = snapshots[0].quantity
            if record_quantity != trade.quantity:
                raise ValueError("record date and unresolved position quantities conflict")
            status = "saved_record_date_position_present"
        elif trade.entry_date > event.record_date:
            status = "entered_after_record_date"
        else:
            status = "saved_record_date_position_missing"
    return RegistrationAssessment(
        trade.trade_id,
        status,
        event.record_date,
        event.source_id,
        event.publication_evidence,
        record_quantity,
    )
