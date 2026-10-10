"""Policy-consistent labels for the ``short_swing_v1`` dataset."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise
from typing import Final, cast

import numpy as np
import pandas as pd

from mystery_quant.selection.swing_contract import (
    SWING_COST_POLICY_ID,
    SWING_EXIT_POLICY_ID,
)
from mystery_quant.selection.swing_events import build_swing_events
from mystery_quant.strategies.swing_policy import (
    BuyExecution,
    EntryPolicy,
    ExitPolicy,
    FeeSchedule,
    OpenEvent,
    SellExecution,
    close_exit_reason,
    opening_eligibility,
    prepare_buy,
    prepare_sell,
)


@dataclass(frozen=True)
class _CloseObservation:
    """Close evidence local to label reconstruction."""

    session_date: date
    ts_code: str
    close_cents: int | None
    adj_factor: object
    evidence_status: str


SWING_LABEL_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    "exit_policy_id",
    "cost_policy_id",
    "entry_date",
    "entry_status",
    "entry_reason_code",
    "entry_quantity",
    "entry_price_cents",
    "entry_total_cost_cents",
    "first_exit_decision_date",
    "planned_exit_date",
    "actual_exit_date",
    "nominal_h3_deadline",
    "classification_available_date",
    "return_available_date",
    "deadline_execution_status",
    "right_censored",
    "last_observed_date",
    "source_snapshot_id",
    "label_information_date",
    "label_available_at",
    "availability_assumption",
    "success_h3",
    "net_return",
    "fixed_h1_return",
    "fixed_h1_status",
    "fixed_h2_return",
    "fixed_h2_status",
    "fixed_h3_return",
    "fixed_h3_status",
    "window_hit_1pct",
    "actual_holding_nights",
    "delayed_exit_sessions",
    "corporate_action_proxy",
    "execution_uncertain",
    "classification_status",
    "return_status",
)

_KNOWN_EVIDENCE: Final[frozenset[str]] = frozenset(
    {"known", "observed", "confirmed", "complete", "available", "rows_observed", "empty_confirmed"}
)
_SUCCESSFUL_OBSERVATION_STATUSES: Final[frozenset[str]] = frozenset(
    {"rows_observed", "empty_confirmed"}
)


def build_swing_labels(
    signal_rows: pd.DataFrame,
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_suspend: pd.DataFrame,
    adj_factor: pd.DataFrame,
    calendar: Sequence[date],
    *,
    stock_st: pd.DataFrame | None = None,
    stock_st_observations: pd.DataFrame | None = None,
    stock_suspend_observations: pd.DataFrame | None = None,
    fees: FeeSchedule | None = None,
    entry_policy: EntryPolicy | None = None,
    exit_policy: ExitPolicy | None = None,
    entry_budget_cents: int = 1_000_000,
    lot_size: int = 100,
    as_of_date: date | None = None,
    source_snapshot_id: str | None = None,
) -> pd.DataFrame:
    """Build policy labels for signal keys using only supplied market events.

    Args:
        signal_rows: Rows keyed by ``signal_date`` and ``ts_code``.
        daily: Raw bars used for opening and closing events.
        stock_limit: Actual limits used by opening checks.
        stock_suspend: Suspension rows used for opening evidence.
        adj_factor: Adjustment factors used by gross returns and proxy fills.
        calendar: Complete, ordered market-session dates.
        stock_st: Historical ST rows.  An ST observation at an entry date blocks
            the buy; missing partition evidence remains unknown.
        stock_st_observations: Latest partition observations for ``stock_st``.
        stock_suspend_observations: Latest partition observations for suspension.
        as_of_date: Last event date available to the historical reconstruction.
            Defaults to the last supplied session.
        lot_size: Whole-share lot size used by the standard label budget.

    Returns:
        One row per signal key with three fixed-horizon diagnostics and the
        policy-based ``success_h3``/``net_return`` heads.
    """
    sessions = _validate_calendar(calendar)
    if entry_budget_cents < 0:
        raise ValueError("entry_budget_cents must be non-negative")
    if type(lot_size) is not int or lot_size <= 0:
        raise ValueError("lot_size must be a positive integer")
    if as_of_date is None:
        as_of_date = sessions[-1] if sessions else None
    if as_of_date is not None and sessions and as_of_date < sessions[0]:
        raise ValueError("as_of_date must not precede the calendar")
    if stock_st_observations is None and stock_st is not None:
        stock_st_observations = pd.DataFrame()

    signals = _prepare_signal_rows(signal_rows)
    if signals.empty:
        return _empty_labels()
    source = _EventSource(
        daily,
        stock_limit,
        stock_suspend,
        adj_factor,
        stock_st if stock_st is not None else pd.DataFrame(),
        stock_st_observations,
        stock_suspend_observations,
    )
    fee_schedule = fees or FeeSchedule()
    opening_policy = entry_policy or EntryPolicy()
    closing_policy = exit_policy or ExitPolicy()
    positions = {session: index for index, session in enumerate(sessions)}
    records = [
        _label_one(
            signal_date,
            ts_code,
            sessions,
            positions,
            source,
            fee_schedule,
            opening_policy,
            closing_policy,
            entry_budget_cents,
            lot_size,
            as_of_date,
            source_snapshot_id,
        )
        for signal_date, ts_code in signals.itertuples(index=False, name=None)
    ]
    return pd.DataFrame(records).reindex(columns=list(SWING_LABEL_COLUMNS))


attach_swing_labels = build_swing_labels


@dataclass(frozen=True)
class _EntryOutcome:
    entry_date: date | None
    status: str
    reason: str
    execution: BuyExecution | None
    factor: Decimal | None


@dataclass(frozen=True)
class _ExitOutcome:
    exit_date: date | None
    execution: SellExecution | None
    status: str
    reason: str
    first_decision_date: date | None
    first_planned_date: date | None
    deadline_status: str | None
    first_factor_changed: bool
    holding_nights: int | None
    delayed_sessions: int | None


class _EventSource:
    """Normalize raw frames into keyed opening and closing evidence."""

    def __init__(
        self,
        daily: pd.DataFrame,
        stock_limit: pd.DataFrame,
        stock_suspend: pd.DataFrame,
        adj_factor: pd.DataFrame,
        stock_st: pd.DataFrame,
        stock_st_observations: pd.DataFrame | None,
        stock_suspend_observations: pd.DataFrame | None,
        *,
        calendar: Sequence[date] | None = None,
        codes: Iterable[str] | None = None,
    ) -> None:
        self.events = build_swing_events(
            daily,
            stock_limit,
            stock_suspend,
            adj_factor,
            stock_st,
            stock_st_observations=stock_st_observations,
            stock_suspend_observations=stock_suspend_observations,
            calendar=calendar,
            codes=codes,
        )

    def opening(self, session: date, ts_code: str) -> tuple[OpenEvent | None, str, str]:
        return self.events.opening(session, ts_code)

    def closing(self, session: date, ts_code: str) -> _CloseObservation | None:
        event = self.events.closing(session, ts_code)
        if event is None:
            return None
        return _CloseObservation(
            session_date=session,
            ts_code=ts_code,
            close_cents=event.close_cents,
            adj_factor=event.adj_factor,
            evidence_status=event.evidence_status,
        )


@dataclass
class _StreamingPosition:
    """Mutable state for one entered signal during chronological label replay."""

    record: dict[str, object]
    signal_date: date
    ts_code: str
    entry_index: int
    entry: BuyExecution | None = None
    entry_factor: Decimal | None = None
    pending: bool = False
    first_decision_date: date | None = None
    first_planned_date: date | None = None
    planned_index: int | None = None
    deadline_status: str | None = None
    actual_status: str = "unknown"
    actual_reason: str = "information_risk"
    fixed: dict[int, tuple[object, str]] = field(default_factory=dict)
    completed_outcome: _ExitOutcome | None = None


class SwingLabelStream:
    """Build labels by replaying contiguous market-session batches.

    The stream keeps only waiting signals and positions whose exits are not yet
    resolved. Call advance with contiguous source batches and call finish once
    after the last session.
    """

    def __init__(
        self,
        calendar: Sequence[date],
        *,
        fees: FeeSchedule | None = None,
        entry_policy: EntryPolicy | None = None,
        exit_policy: ExitPolicy | None = None,
        entry_budget_cents: int = 1_000_000,
        lot_size: int = 100,
        as_of_date: date | None = None,
        source_snapshot_id: str | None = None,
        stock_st_observations: pd.DataFrame | None = None,
        stock_suspend_observations: pd.DataFrame | None = None,
    ) -> None:
        sessions = _validate_calendar(calendar)
        if entry_budget_cents < 0:
            raise ValueError("entry_budget_cents must be non-negative")
        if type(lot_size) is not int or lot_size <= 0:
            raise ValueError("lot_size must be a positive integer")
        if as_of_date is None:
            as_of_date = sessions[-1] if sessions else None
        if as_of_date is not None and sessions and as_of_date < sessions[0]:
            raise ValueError("as_of_date must not precede the calendar")
        self.sessions = sessions
        self.positions = {session: index for index, session in enumerate(sessions)}
        self.fees = fees or FeeSchedule()
        self.entry_policy = entry_policy or EntryPolicy()
        self.exit_policy = exit_policy or ExitPolicy()
        self.entry_budget_cents = entry_budget_cents
        self.lot_size = lot_size
        self.as_of_date = as_of_date
        self.source_snapshot_id = source_snapshot_id
        self.stock_st_observations = stock_st_observations
        self.stock_suspend_observations = stock_suspend_observations
        self._waiting: dict[date, list[_StreamingPosition]] = {}
        self._active: list[_StreamingPosition] = []
        self._last_processed_index = -1
        self._finished = False

    def advance(
        self,
        sessions: Sequence[date],
        signal_rows: pd.DataFrame,
        daily: pd.DataFrame,
        stock_limit: pd.DataFrame,
        stock_suspend: pd.DataFrame,
        adj_factor: pd.DataFrame,
        stock_st: pd.DataFrame | None = None,
    ) -> pd.DataFrame:
        """Consume one contiguous source batch and return completed labels."""
        if self._finished:
            raise ValueError("label stream is already finished")
        batch = _validate_calendar(sessions)
        if not batch:
            return _empty_labels()
        expected_start = self._last_processed_index + 1
        expected = self.sessions[expected_start : expected_start + len(batch)]
        if batch != expected:
            raise ValueError("label stream batches must be contiguous and ordered")
        signals = _prepare_signal_rows(signal_rows)
        signals_by_date = _signals_by_date(signals, set(batch))
        codes = set(signals["ts_code"].astype(str)) if not signals.empty else set()
        codes.update(position.ts_code for position in self._active)
        codes.update(position.ts_code for waiting in self._waiting.values() for position in waiting)
        source = _EventSource(
            daily,
            stock_limit,
            stock_suspend,
            adj_factor,
            stock_st if stock_st is not None else pd.DataFrame(),
            self.stock_st_observations,
            self.stock_suspend_observations,
            calendar=batch,
            codes=codes,
        )
        completed: list[dict[str, object]] = []
        for session in batch:
            session_index = self.positions[session]
            for ts_code in signals_by_date.get(session, ()):
                position = self._new_position(session, ts_code)
                if position is None:
                    continue
                if position.entry_index >= len(self.sessions) or not _available(
                    self.sessions[position.entry_index], self.as_of_date
                ):
                    completed.append(_not_mature_record(position.record))
                else:
                    entry_date = self.sessions[position.entry_index]
                    self._waiting.setdefault(entry_date, []).append(position)

            entered: list[_StreamingPosition] = []
            for position in self._waiting.pop(session, ()):
                self._activate(position, source, session)
                if position.entry is None or position.entry_factor is None:
                    completed.append(
                        _not_entered_record(
                            position.record,
                            str(position.record["entry_status"]),
                            str(position.record["entry_reason_code"]),
                        )
                    )
                else:
                    entered.append(position)

            remaining: list[_StreamingPosition] = []
            for position in [*self._active, *entered]:
                record = self._advance_position(position, session_index, source)
                if record is None:
                    remaining.append(position)
                else:
                    completed.append(record)
            self._active = remaining
        self._last_processed_index = expected_start + len(batch) - 1
        return _records_frame(completed)

    def finish(self) -> pd.DataFrame:
        """Finalize signals and positions at the configured last observation date."""
        if self._finished:
            raise ValueError("label stream is already finished")
        if self._last_processed_index != len(self.sessions) - 1:
            raise ValueError("label stream must consume the complete calendar before finish")
        completed: list[dict[str, object]] = []
        for positions in self._waiting.values():
            completed.extend(_not_mature_record(position.record) for position in positions)
        completed.extend(self._finish_position(position) for position in self._active)
        self._waiting.clear()
        self._active.clear()
        self._finished = True
        return _records_frame(completed)

    def _new_position(self, signal_date: date, ts_code: str) -> _StreamingPosition | None:
        signal_index = self.positions.get(signal_date)
        if signal_index is None:
            return None
        entry_index = signal_index + 1
        entry_date = _session_at(self.sessions, entry_index)
        deadline = _session_at(self.sessions, entry_index + 3)
        return _StreamingPosition(
            record=_base_record(
                signal_date,
                ts_code,
                entry_date,
                deadline,
                self.as_of_date,
                self.source_snapshot_id,
            ),
            signal_date=signal_date,
            ts_code=ts_code,
            entry_index=entry_index,
        )

    def _activate(self, position: _StreamingPosition, source: _EventSource, session: date) -> None:
        entry = _entry(
            source,
            session,
            position.ts_code,
            self.entry_budget_cents,
            self.fees,
            self.entry_policy,
            self.lot_size,
        )
        record = position.record
        record["entry_status"] = entry.status
        record["entry_reason_code"] = entry.reason
        record["entry_quantity"] = entry.execution.quantity if entry.execution else pd.NA
        record["entry_price_cents"] = entry.execution.price_cents if entry.execution else pd.NA
        record["entry_total_cost_cents"] = (
            entry.execution.total_cost_cents if entry.execution else pd.NA
        )
        position.entry = entry.execution
        position.entry_factor = entry.factor

    def _advance_position(
        self,
        position: _StreamingPosition,
        session_index: int,
        source: _EventSource,
    ) -> dict[str, object] | None:
        if position.entry is None or position.entry_factor is None:
            return _not_entered_record(
                position.record,
                str(position.record["entry_status"]),
                str(position.record["entry_reason_code"]),
            )
        if not _available(self.sessions[session_index], self.as_of_date):
            return None
        age = session_index - position.entry_index
        if age in (1, 2, 3):
            position.fixed[age] = _fixed_exit_at(
                source,
                self.sessions[session_index],
                position.ts_code,
                position.entry,
                position.entry_factor,
                self.fees,
                self.entry_policy,
            )
        if position.completed_outcome is not None:
            return self._apply_outcome(position, position.completed_outcome) if age >= 3 else None
        if position.pending:
            event, status, reason = source.opening(self.sessions[session_index], position.ts_code)
            if event is None:
                position.actual_status = status
                position.actual_reason = reason
            else:
                check = opening_eligibility(event, "sell", self.entry_policy)
                if not check.allowed:
                    position.actual_status = check.status
                    position.actual_reason = check.reason_code
                else:
                    execution = prepare_sell(
                        event,
                        position.entry.quantity,
                        position.entry_factor,
                        event.adj_factor,
                        self.fees,
                        self.entry_policy,
                    )
                    if execution is not None:
                        return self._complete_position(position, session_index, execution)
                    position.actual_status = "unknown"
                    position.actual_reason = "missing_adjustment_factor"
            if age == 3:
                position.deadline_status = position.actual_status
            return None
        close_event = source.closing(self.sessions[session_index], position.ts_code)
        gross = (
            _gross_return(close_event, position.entry, position.entry_factor)
            if close_event is not None
            else None
        )
        decision_reason = close_exit_reason(age, gross, self.exit_policy)
        if decision_reason is not None:
            position.pending = True
            position.first_decision_date = self.sessions[session_index]
            position.planned_index = session_index + 1
            position.first_planned_date = _session_at(self.sessions, session_index + 1)
            position.actual_status = (
                "unknown" if decision_reason == "information_risk" else "blocked"
            )
            position.actual_reason = decision_reason
        return None

    def _complete_position(
        self,
        position: _StreamingPosition,
        session_index: int,
        execution: SellExecution,
    ) -> dict[str, object] | None:
        position.actual_status = "complete"
        outcome = _ExitOutcome(
            self.sessions[session_index],
            execution,
            "complete",
            "",
            position.first_decision_date,
            position.first_planned_date,
            position.deadline_status,
            execution.corporate_action_proxy,
            session_index - position.entry_index,
            max(0, session_index - (position.planned_index or session_index)),
        )
        position.completed_outcome = outcome
        # 策略退出后仍须观察独立的 H1/H2/H3 标签，不能把成熟值写成未成熟。
        return (
            self._apply_outcome(position, outcome)
            if session_index - position.entry_index >= 3
            else None
        )

    def _finish_position(self, position: _StreamingPosition) -> dict[str, object]:
        if position.completed_outcome is not None:
            return self._apply_outcome(position, position.completed_outcome)
        if position.entry is None or position.entry_factor is None:
            return _not_entered_record(
                position.record,
                str(position.record["entry_status"]),
                str(position.record["entry_reason_code"]),
            )
        deadline = position.record["nominal_h3_deadline"]
        if (
            position.pending
            and position.deadline_status is None
            and isinstance(deadline, date)
            and _available(deadline, self.as_of_date)
        ):
            position.deadline_status = position.actual_status
        outcome = _ExitOutcome(
            None,
            None,
            position.actual_status,
            position.actual_reason,
            position.first_decision_date,
            position.first_planned_date,
            position.deadline_status,
            False,
            None,
            None,
        )
        return self._apply_outcome(position, outcome)

    def _apply_outcome(
        self,
        position: _StreamingPosition,
        actual: _ExitOutcome,
    ) -> dict[str, object]:
        if position.entry is None:
            raise RuntimeError("entered label position is missing its buy execution")
        entry = position.entry
        record = position.record
        for horizon in (1, 2, 3):
            value, status = position.fixed.get(horizon, (pd.NA, "not_mature"))
            record[f"fixed_h{horizon}_return"] = value
            record[f"fixed_h{horizon}_status"] = status
        record["window_hit_1pct"] = _window_hit(
            [position.fixed.get(horizon, (pd.NA, "not_mature")) for horizon in (1, 2, 3)]
        )
        record["first_exit_decision_date"] = actual.first_decision_date
        record["planned_exit_date"] = actual.first_planned_date
        record["actual_exit_date"] = actual.exit_date
        record["actual_holding_nights"] = actual.holding_nights
        record["delayed_exit_sessions"] = actual.delayed_sessions
        record["corporate_action_proxy"] = actual.first_factor_changed
        record["execution_uncertain"] = actual.status == "unknown"
        record["net_return"] = _net_return(actual.execution, entry)
        record["return_status"] = "complete" if actual.execution else actual.status
        deadline = cast(date | None, record["nominal_h3_deadline"])
        record["success_h3"] = _success_h3(actual, entry, deadline, self.as_of_date)
        record["classification_status"] = (
            "not_mature"
            if deadline is None or not _available(deadline, self.as_of_date)
            else _classification_status(actual, deadline)
        )
        classification_date = (
            deadline if deadline is not None and _available(deadline, self.as_of_date) else None
        )
        return_date = actual.exit_date if actual.execution is not None else None
        record["classification_available_date"] = classification_date
        record["return_available_date"] = return_date
        record["deadline_execution_status"] = _deadline_execution_status(actual, "entered")
        record["right_censored"] = bool(
            actual.execution is None and classification_date is not None
        )
        information_date = return_date or classification_date or actual.first_planned_date
        record["label_information_date"] = information_date
        record["label_available_at"] = information_date
        record["availability_assumption"] = "eod_reconstruction"
        return record


def _label_one(
    signal_date: date,
    ts_code: str,
    sessions: tuple[date, ...],
    positions: dict[date, int],
    source: _EventSource,
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
    exit_policy: ExitPolicy,
    budget_cents: int,
    lot_size: int,
    as_of_date: date | None,
    source_snapshot_id: str | None,
) -> dict[str, object]:
    signal_index = positions.get(signal_date)
    if signal_index is None:
        raise ValueError("signal date is not in the supplied calendar")
    entry_index = signal_index + 1
    entry_date = sessions[entry_index] if entry_index < len(sessions) else None
    nominal_deadline = _session_at(sessions, entry_index + 3)
    record = _base_record(
        signal_date,
        ts_code,
        entry_date,
        nominal_deadline,
        as_of_date,
        source_snapshot_id,
    )
    if entry_date is None or not _available(entry_date, as_of_date):
        return _not_mature_record(record)

    entry = _entry(
        source,
        entry_date,
        ts_code,
        budget_cents,
        fees,
        entry_policy,
        lot_size,
    )
    record["entry_status"] = entry.status
    record["entry_reason_code"] = entry.reason
    record["entry_quantity"] = entry.execution.quantity if entry.execution else pd.NA
    record["entry_price_cents"] = entry.execution.price_cents if entry.execution else pd.NA
    record["entry_total_cost_cents"] = (
        entry.execution.total_cost_cents if entry.execution else pd.NA
    )
    if entry.status != "entered" or entry.execution is None or entry.factor is None:
        return _not_entered_record(record, entry.status, entry.reason)

    fixed = {
        horizon: _fixed_exit(
            source,
            sessions,
            entry_index,
            horizon,
            ts_code,
            entry.execution,
            entry.factor,
            fees,
            entry_policy,
            as_of_date,
        )
        for horizon in (1, 2, 3)
    }
    for horizon, outcome in fixed.items():
        record[f"fixed_h{horizon}_return"] = outcome[0]
        record[f"fixed_h{horizon}_status"] = outcome[1]
    record["window_hit_1pct"] = _window_hit(tuple(fixed.values()))

    actual = _policy_exit(
        source,
        sessions,
        entry_index,
        ts_code,
        entry.execution,
        entry.factor,
        fees,
        entry_policy,
        exit_policy,
        as_of_date,
    )
    record["first_exit_decision_date"] = actual.first_decision_date
    record["planned_exit_date"] = actual.first_planned_date
    record["actual_exit_date"] = actual.exit_date
    record["actual_holding_nights"] = actual.holding_nights
    record["delayed_exit_sessions"] = actual.delayed_sessions
    record["corporate_action_proxy"] = actual.first_factor_changed
    record["execution_uncertain"] = actual.status == "unknown"
    record["net_return"] = _net_return(actual.execution, entry.execution)
    record["return_status"] = "complete" if actual.execution else actual.status
    record["success_h3"] = _success_h3(
        actual,
        entry.execution,
        nominal_deadline,
        as_of_date,
    )
    record["classification_status"] = (
        "not_mature"
        if nominal_deadline is None or not _available(nominal_deadline, as_of_date)
        else _classification_status(actual, nominal_deadline)
    )
    classification_date = (
        nominal_deadline
        if nominal_deadline is not None and _available(nominal_deadline, as_of_date)
        else None
    )
    return_date = actual.exit_date if actual.execution is not None else None
    record["classification_available_date"] = classification_date
    record["return_available_date"] = return_date
    record["deadline_execution_status"] = _deadline_execution_status(actual, entry.status)
    record["right_censored"] = bool(
        entry.status == "entered" and actual.execution is None and classification_date is not None
    )
    record["last_observed_date"] = as_of_date
    information_date = return_date or classification_date or actual.first_planned_date
    record["label_information_date"] = information_date
    record["label_available_at"] = information_date
    record["availability_assumption"] = "eod_reconstruction"
    return record


def _entry(
    source: _EventSource,
    entry_date: date,
    ts_code: str,
    budget_cents: int,
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
    lot_size: int,
) -> _EntryOutcome:
    event, status, reason = source.opening(entry_date, ts_code)
    if event is None:
        return _EntryOutcome(entry_date, status, reason, None, None)
    check = opening_eligibility(event, "buy", entry_policy)
    if not check.allowed:
        return _EntryOutcome(entry_date, check.status, check.reason_code, None, None)
    execution = prepare_buy(event, budget_cents, fees, lot_size, entry_policy)
    if execution is None:
        if event.adj_factor is None:
            return _EntryOutcome(entry_date, "unknown", "missing_adjustment_factor", None, None)
        return _EntryOutcome(entry_date, "not_entered", "insufficient_entry_budget", None, None)
    factor = _positive_decimal(event.adj_factor)
    if factor is None:
        return _EntryOutcome(entry_date, "unknown", "missing_adjustment_factor", None, None)
    return _EntryOutcome(entry_date, "entered", "entered", execution, factor)


def _fixed_exit(
    source: _EventSource,
    sessions: tuple[date, ...],
    entry_index: int,
    horizon: int,
    ts_code: str,
    entry: BuyExecution,
    entry_factor: Decimal,
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
    as_of_date: date | None,
) -> tuple[float | object, str]:
    exit_date = _session_at(sessions, entry_index + horizon)
    if exit_date is None or not _available(exit_date, as_of_date):
        return pd.NA, "not_mature"
    event, status, _reason = source.opening(exit_date, ts_code)
    if event is None:
        return pd.NA, status if status else "unknown"
    execution = prepare_sell(
        event,
        entry.quantity,
        entry_factor,
        event.adj_factor,
        fees,
        entry_policy,
    )
    if execution is None:
        check = opening_eligibility(event, "sell", entry_policy)
        return pd.NA, check.status if not check.allowed else "unknown"
    return _net_return(execution, entry), "complete"


def _fixed_exit_at(
    source: _EventSource,
    session: date,
    ts_code: str,
    entry: BuyExecution,
    entry_factor: Decimal,
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
) -> tuple[object, str]:
    """Evaluate one fixed-horizon exit from the current session event."""
    event, status, _reason = source.opening(session, ts_code)
    if event is None:
        return pd.NA, status
    execution = prepare_sell(
        event,
        entry.quantity,
        entry_factor,
        event.adj_factor,
        fees,
        entry_policy,
    )
    if execution is None:
        check = opening_eligibility(event, "sell", entry_policy)
        return pd.NA, check.status if not check.allowed else "unknown"
    return _net_return(execution, entry), "complete"


def _policy_exit(
    source: _EventSource,
    sessions: tuple[date, ...],
    entry_index: int,
    ts_code: str,
    entry: BuyExecution,
    entry_factor: Decimal,
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
    exit_policy: ExitPolicy,
    as_of_date: date | None,
) -> _ExitOutcome:
    first_decision: date | None = None
    first_planned: date | None = None
    pending = False
    planned_index: int | None = None
    deadline_status: str | None = None
    factor_changed = False
    actual_date: date | None = None
    actual_execution: SellExecution | None = None
    actual_status = "unknown"
    actual_reason = "information_risk"
    for session_index in range(entry_index, len(sessions)):
        session = sessions[session_index]
        if not _available(session, as_of_date):
            break
        if pending:
            event, status, open_reason = source.opening(session, ts_code)
            if event is None:
                actual_status = status
                actual_reason = open_reason
            else:
                check = opening_eligibility(event, "sell", entry_policy)
                if not check.allowed:
                    actual_status = check.status
                    actual_reason = check.reason_code
                else:
                    execution = prepare_sell(
                        event,
                        entry.quantity,
                        entry_factor,
                        event.adj_factor,
                        fees,
                        entry_policy,
                    )
                    if execution is not None:
                        actual_date = session
                        actual_execution = execution
                        actual_status = "complete"
                        factor_changed = execution.corporate_action_proxy
                        break
                    actual_status = "unknown"
                    actual_reason = "missing_adjustment_factor"
            if _is_deadline(session_index, entry_index):
                deadline_status = actual_status
        close_event = source.closing(session, ts_code)
        gross = _gross_return(close_event, entry, entry_factor) if close_event is not None else None
        if not pending:
            decision_reason: str | None = close_exit_reason(
                session_index - entry_index,
                gross,
                exit_policy,
            )
            if decision_reason is not None:
                pending = True
                first_decision = session
                planned_index = session_index + 1
                first_planned = _session_at(sessions, planned_index)
                actual_status = "unknown" if decision_reason == "information_risk" else "blocked"
                actual_reason = decision_reason
                if first_planned is None:
                    break

    nominal_deadline = _session_at(sessions, entry_index + 3)
    if (
        actual_execution is None
        and nominal_deadline is not None
        and _available(nominal_deadline, as_of_date)
        and deadline_status is None
        and pending
    ):
        deadline_status = actual_status
    planned_index = sessions.index(first_planned) if first_planned is not None else None
    holding_nights = None
    delayed = None
    if actual_date is not None:
        holding_nights = sessions.index(actual_date) - entry_index
        delayed = max(
            0, sessions.index(actual_date) - (planned_index or sessions.index(actual_date))
        )
    final_status = "complete" if actual_execution is not None else actual_status
    return _ExitOutcome(
        actual_date,
        actual_execution,
        final_status,
        actual_reason,
        first_decision,
        first_planned,
        deadline_status,
        factor_changed,
        holding_nights,
        delayed,
    )


def _gross_return(
    close_event: _CloseObservation,
    entry: BuyExecution,
    entry_factor: Decimal,
) -> float | None:
    if close_event.close_cents is None or close_event.close_cents <= 0:
        return None
    close_factor = _positive_decimal(close_event.adj_factor)
    if close_factor is None:
        return None
    numerator = Decimal(close_event.close_cents) * close_factor
    denominator = Decimal(entry.price_cents) * entry_factor
    return float(numerator / denominator - Decimal("1"))


def _net_return(execution: SellExecution | None, entry: BuyExecution) -> float | object:
    if execution is None:
        return pd.NA
    return execution.net_proceeds_cents / entry.total_cost_cents - 1.0


def _success_h3(
    actual: _ExitOutcome,
    entry: BuyExecution,
    deadline: date | None,
    as_of_date: date | None,
) -> int | object:
    if deadline is None or not _available(deadline, as_of_date):
        return pd.NA
    if actual.execution is not None and actual.exit_date is not None:
        if actual.exit_date <= deadline:
            return int(actual.execution.net_proceeds_cents > entry.total_cost_cents)
        return 0 if actual.deadline_status == "blocked" else pd.NA
    if actual.deadline_status == "blocked":
        return 0
    if actual.deadline_status == "unknown":
        return pd.NA
    if actual.status == "blocked" and actual.exit_date is None:
        return 0
    return pd.NA


def _classification_status(actual: _ExitOutcome, deadline: date | None) -> str:
    if actual.execution is not None and actual.exit_date is not None:
        return "complete" if deadline is not None and actual.exit_date <= deadline else "late_exit"
    if actual.status == "blocked":
        return "blocked_at_deadline"
    return "unknown_execution" if actual.status == "unknown" else "not_mature"


def _window_hit(values: Sequence[tuple[object, str]]) -> int | object:
    outcomes = list(values)
    statuses = [status for _, status in outcomes]
    returns = [value for value, status in outcomes if status == "complete" and value is not pd.NA]
    if any(float(cast(float, value)) >= 0.01 for value in returns):
        return 1
    if statuses and all(status == "complete" for status in statuses):
        return 0
    return pd.NA


def _base_record(
    signal_date: date,
    ts_code: str,
    entry_date: date | None,
    deadline: date | None,
    as_of_date: date | None,
    source_snapshot_id: str | None,
) -> dict[str, object]:
    return {
        "signal_date": signal_date,
        "ts_code": ts_code,
        "exit_policy_id": SWING_EXIT_POLICY_ID,
        "cost_policy_id": SWING_COST_POLICY_ID,
        "entry_date": entry_date,
        "entry_status": "not_mature",
        "entry_reason_code": "not_mature",
        "entry_quantity": pd.NA,
        "entry_price_cents": pd.NA,
        "entry_total_cost_cents": pd.NA,
        "first_exit_decision_date": pd.NA,
        "planned_exit_date": pd.NA,
        "actual_exit_date": pd.NA,
        "nominal_h3_deadline": deadline,
        "classification_available_date": pd.NA,
        "return_available_date": pd.NA,
        "deadline_execution_status": "unknown",
        "right_censored": False,
        "last_observed_date": as_of_date if as_of_date is not None else pd.NA,
        "source_snapshot_id": source_snapshot_id if source_snapshot_id is not None else pd.NA,
        "label_information_date": pd.NA,
        "label_available_at": pd.NA,
        "availability_assumption": "eod_reconstruction",
        "success_h3": pd.NA,
        "net_return": pd.NA,
        "fixed_h1_return": pd.NA,
        "fixed_h1_status": "not_mature",
        "fixed_h2_return": pd.NA,
        "fixed_h2_status": "not_mature",
        "fixed_h3_return": pd.NA,
        "fixed_h3_status": "not_mature",
        "window_hit_1pct": pd.NA,
        "actual_holding_nights": pd.NA,
        "delayed_exit_sessions": pd.NA,
        "corporate_action_proxy": False,
        "execution_uncertain": False,
        "classification_status": "not_mature",
        "return_status": "not_mature",
    }


def _not_mature_record(record: dict[str, object]) -> dict[str, object]:
    record["classification_status"] = "not_mature"
    record["return_status"] = "not_mature"
    return record


def _not_entered_record(record: dict[str, object], status: str, reason: str) -> dict[str, object]:
    record["entry_status"] = status if status else "unknown"
    record["entry_reason_code"] = reason or "unknown"
    record["classification_status"] = "not_entered" if status == "not_entered" else status
    record["return_status"] = "not_entered" if status != "unknown" else "unknown"
    record["execution_uncertain"] = status == "unknown"
    record["deadline_execution_status"] = (
        "blocked" if status in {"blocked", "not_entered"} else "unknown"
    )
    entry_date = record.get("entry_date")
    if isinstance(entry_date, date):
        record["label_information_date"] = entry_date
        record["label_available_at"] = entry_date
        record["availability_assumption"] = "eod_reconstruction"
    for horizon in (1, 2, 3):
        record[f"fixed_h{horizon}_status"] = record["entry_status"]
    return record


def _deadline_execution_status(actual: _ExitOutcome, entry_status: str) -> str:
    """Normalize the state observed at the fixed classification deadline."""
    if entry_status != "entered":
        return "blocked" if entry_status == "not_entered" else "unknown"
    if actual.deadline_status in {"complete", "blocked", "unknown"}:
        return actual.deadline_status
    if actual.execution is not None and actual.exit_date is not None:
        return "complete"
    return "unknown"


def _prepare_signal_rows(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"signal_date", "ts_code"}.issubset(frame.columns):
        return pd.DataFrame(columns=["signal_date", "ts_code"])
    result = frame.loc[:, ["signal_date", "ts_code"]].copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce").dt.date
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    return (
        result.dropna().drop_duplicates().sort_values(["signal_date", "ts_code"], kind="mergesort")
    )


def _signals_by_date(
    signals: pd.DataFrame,
    allowed_dates: set[date],
) -> dict[date, tuple[str, ...]]:
    if signals.empty:
        return {}
    result: dict[date, tuple[str, ...]] = {}
    for signal_date, group in signals.groupby("signal_date", sort=True):
        if isinstance(signal_date, date) and signal_date in allowed_dates:
            result[signal_date] = tuple(str(value) for value in group["ts_code"])
    return result


def _keyed_rows(
    frame: pd.DataFrame, values: tuple[str, ...]
) -> dict[tuple[date, str], dict[str, object]]:
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return {}
    columns = ["ts_code", "trade_date", *values]
    result = frame.reindex(columns=[column for column in columns if column in frame.columns]).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce").dt.date
    for column in values:
        if column not in result.columns:
            result[column] = np.nan
    result = result.dropna(subset=["ts_code", "trade_date"]).drop_duplicates(
        ["trade_date", "ts_code"]
    )
    keyed: dict[tuple[date, str], dict[str, object]] = {}
    for row in result.loc[:, ["trade_date", "ts_code", *values]].to_dict("records"):
        row_date = row.get("trade_date")
        code = row.get("ts_code")
        if isinstance(row_date, date) and isinstance(code, str):
            keyed[(row_date, code)] = {str(key): value for key, value in row.items()}
    return keyed


def _known_partition_dates(frame: pd.DataFrame | None) -> set[date]:
    if frame is None or not {"partition_date", "observation_status"}.issubset(frame.columns):
        return set()
    columns = ["partition_date", "observation_status"]
    for column in ("observed_at", "run_id"):
        if column in frame.columns:
            columns.append(column)
    result = frame.loc[:, columns].copy()
    result["partition_date"] = pd.to_datetime(result["partition_date"], errors="coerce").dt.date
    if "observed_at" in result.columns:
        result["observed_at"] = pd.to_datetime(result["observed_at"], errors="coerce")
    sort_columns = ["partition_date"]
    if "observed_at" in result.columns:
        sort_columns.append("observed_at")
    if "run_id" in result.columns:
        sort_columns.append("run_id")
    result = result.sort_values(
        sort_columns,
        na_position="first",
        kind="mergesort",
    ).drop_duplicates("partition_date", keep="last")
    selected_dates = result.loc[
        result["observation_status"]
        .astype("string")
        .str.lower()
        .isin(_SUCCESSFUL_OBSERVATION_STATUSES),
        "partition_date",
    ]
    return set(pd.to_datetime(selected_dates, errors="coerce").dt.date.dropna())


def _suspends_at_open(suspend_type: str | None, timing: str | None) -> bool | None:
    if suspend_type is None:
        return None
    normalized = suspend_type.strip().upper()
    if normalized == "R":
        return False
    if normalized != "S":
        return None
    if timing is None or not timing.strip():
        return True
    parsed: list[tuple[str, str]] = []
    for segment in timing.replace(" ", "").split(","):
        parts = segment.split("-")
        if len(parts) != 2 or not all(_valid_clock(part) for part in parts) or parts[0] >= parts[1]:
            return None
        parsed.append((parts[0], parts[1]))
    return any(start <= "09:30" < end for start, end in parsed)


def _valid_clock(value: str) -> bool:
    if len(value) != 5 or value[2] != ":":
        return False
    try:
        hour, minute = (int(part) for part in value.split(":"))
    except ValueError:
        return False
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _as_text(value: object) -> str | None:
    if value is None or value is pd.NA:
        return None
    if isinstance(value, (float, np.floating)) and np.isnan(value):
        return None
    return str(value)


def _positive_decimal(value: object) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError):
        return None
    return result if result.is_finite() and result > 0 else None


def _available(value: date, as_of_date: date | None) -> bool:
    return as_of_date is None or value <= as_of_date


def _session_at(sessions: tuple[date, ...], index: int) -> date | None:
    return sessions[index] if 0 <= index < len(sessions) else None


def _is_deadline(session_index: int, entry_index: int) -> bool:
    return session_index == entry_index + 3


def _validate_calendar(calendar: Sequence[date]) -> tuple[date, ...]:
    sessions = tuple(calendar)
    if any(not isinstance(value, date) for value in sessions):
        raise ValueError("calendar must contain dates")
    if any(left >= right for left, right in pairwise(sessions)):
        raise ValueError("calendar must be strictly increasing")
    return sessions


def _empty_labels() -> pd.DataFrame:
    return pd.DataFrame(columns=list(SWING_LABEL_COLUMNS))


def _records_frame(records: Sequence[dict[str, object]]) -> pd.DataFrame:
    if not records:
        return _empty_labels()
    return pd.DataFrame(records).reindex(columns=list(SWING_LABEL_COLUMNS))


__all__ = [
    "SWING_LABEL_COLUMNS",
    "SwingLabelStream",
    "attach_swing_labels",
    "build_swing_labels",
]
