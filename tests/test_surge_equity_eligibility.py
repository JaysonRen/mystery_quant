"""Registration-date counterexamples using only immutable synthetic evidence."""

from dataclasses import replace
from datetime import date

import pytest

from mystery_quant.research.surge_equity_eligibility import (
    RegistrationEvent,
    RegistrationPosition,
    RegistrationTrade,
    assess_registration,
)

RECORD = date(2020, 5, 5)
EX = date(2020, 5, 6)
TRADE = RegistrationTrade("lot-a", "000001.SZ", EX, date(2020, 5, 4), 100, date(2020, 5, 4), 100)
EVENT = RegistrationEvent("000001.SZ", EX, RECORD, "notice-sha256", "current_index_only")
POSITION = RegistrationPosition("lot-a", "000001.SZ", RECORD, 100)


@pytest.mark.parametrize("entry", [date(2020, 5, 4), RECORD])
def test_saved_record_position_for_entry_before_or_on_record_date(entry):
    trade = replace(TRADE, entry_date=entry, buy_date=entry)
    result = assess_registration(trade, [EVENT], [POSITION])
    assert result.status == "saved_record_date_position_present"
    assert result.record_quantity == 100
    assert result.publication_evidence == "current_index_only"
    assert not result.settlement_verified


def test_entry_after_record_date_does_not_inherit_other_lot():
    trade = replace(TRADE, entry_date=EX, buy_date=EX)
    old_lot = replace(POSITION, trade_id="other-lot")
    result = assess_registration(trade, [EVENT], [old_lot])
    assert result.status == "entered_after_record_date"
    assert result.record_quantity is None
    assert not result.settlement_verified


def test_missing_record_history_is_unknown_for_preexisting_lot():
    result = assess_registration(TRADE, [EVENT], [])
    assert result.status == "saved_record_date_position_missing"


@pytest.mark.parametrize(
    "event", [replace(EVENT, ts_code="000002.SZ"), replace(EVENT, ex_date=RECORD)]
)
def test_mismatched_stock_or_ex_date_does_not_supply_evidence(event):
    result = assess_registration(TRADE, [event], [POSITION])
    assert result.status == "event_cause_pending"
    assert result.source_id is None


def test_unknown_event_cause_stays_pending():
    assert assess_registration(TRADE, [], [POSITION]).status == "event_cause_pending"


@pytest.mark.parametrize(
    "publication", ["unknown", "current_index_only", "first_publication_verified"]
)
def test_publication_level_is_separate_from_saved_position_presence(publication):
    result = assess_registration(
        TRADE, [replace(EVENT, publication_evidence=publication)], [POSITION]
    )
    assert result.status == "saved_record_date_position_present"
    assert result.publication_evidence == publication
    assert not result.settlement_verified


@pytest.mark.parametrize(
    ("event", "status"),
    [
        (replace(EVENT, source_id=None), "event_identity_missing"),
        (replace(EVENT, record_date=None), "record_date_missing"),
    ],
)
def test_missing_notice_identity_or_record_date_remains_explicit(event, status):
    assert assess_registration(TRADE, [event], [POSITION]).status == status


@pytest.mark.parametrize(
    "trade",
    [
        replace(TRADE, buy_quantity=200),
        replace(TRADE, buy_date=RECORD),
        replace(TRADE, sell_fill_count=1),
        replace(TRADE, quantity=True),
        replace(TRADE, quantity=0),
        replace(TRADE, entry_date=date(2020, 5, 7)),
    ],
)
def test_conflicting_trade_evidence_stops_assessment(trade):
    with pytest.raises(ValueError, match="trade and buy evidence conflict"):
        assess_registration(trade, [EVENT], [POSITION])


def test_duplicate_events_stop_assessment_even_when_identical():
    with pytest.raises(ValueError, match="duplicate issuer event"):
        assess_registration(TRADE, [EVENT, EVENT], [POSITION])


def test_duplicate_record_snapshots_stop_assessment():
    with pytest.raises(ValueError, match="duplicate record date"):
        assess_registration(TRADE, [EVENT], [POSITION, POSITION])


def test_record_quantity_conflict_stops_assessment():
    with pytest.raises(ValueError, match="quantities conflict"):
        assess_registration(TRADE, [EVENT], [replace(POSITION, quantity=200)])


@pytest.mark.parametrize(
    "position",
    [replace(POSITION, ts_code="000002.SZ"), replace(POSITION, session_date=date(2020, 5, 3))],
)
def test_same_trade_history_identity_or_date_conflicts_stop_assessment(position):
    with pytest.raises(ValueError, match="history identity or dates conflict"):
        assess_registration(TRADE, [EVENT], [position])


def test_invalid_event_date_order_stops_assessment():
    with pytest.raises(ValueError, match="record date does not precede"):
        assess_registration(TRADE, [replace(EVENT, record_date=EX)], [POSITION])
