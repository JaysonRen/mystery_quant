"""Event-driven replay for the short-swing economic value account."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from itertools import count, pairwise
from typing import Literal, cast

from mystery_quant.backtest.broker import prepare_buy, prepare_sell
from mystery_quant.backtest.context import (
    AccountLimits,
    AccountRunResult,
    AccountState,
    CandidateIntent,
    CashLedgerEntry,
    CloseEvent,
    DailyNav,
    Fill,
    Order,
    Position,
)
from mystery_quant.strategies.swing_policy import (
    EntryPolicy,
    ExitPolicy,
    FeeSchedule,
    OpenEvent,
    close_exit_reason,
    opening_eligibility,
)

_KNOWN_EVIDENCE = frozenset({"known", "observed", "confirmed", "complete", "available"})

OpenEventInput = (
    Iterable[OpenEvent] | Mapping[date, OpenEvent | Sequence[OpenEvent] | Mapping[str, OpenEvent]]
)
CloseEventInput = (
    Iterable[CloseEvent]
    | Mapping[date, CloseEvent | Sequence[CloseEvent] | Mapping[str, CloseEvent]]
)
CandidateInput = Iterable[CandidateIntent] | Mapping[date, Sequence[CandidateIntent]]


def run_account(
    calendar: Sequence[date],
    candidates: CandidateInput,
    open_events: OpenEventInput,
    close_events: CloseEventInput,
    *,
    limits: AccountLimits | None = None,
    fees: FeeSchedule | None = None,
    entry_policy: EntryPolicy | None = None,
    exit_policy: ExitPolicy | None = None,
) -> AccountRunResult:
    """Replay a frozen candidate stream through the conservative account policy.

    Args:
        calendar: Complete, strictly increasing market-session sequence.
        candidates: Candidate intents keyed by signal date or supplied as an iterable.
        open_events: Opening events keyed by session or supplied as an iterable.
        close_events: Closing valuation events keyed by session or supplied as an iterable.
        limits: Account and position limits. Defaults to the registered five万元 values.
        fees: Integer fee schedule. Defaults to the registered current-cost scenario.

    Returns:
        Account state, orders, fills, cash ledger, and daily NAV snapshots.

    Raises:
        ValueError: If the supplied calendar or event keys are invalid.
    """
    sessions = _validate_calendar(calendar)
    account_limits = limits or AccountLimits()
    fee_schedule = fees or FeeSchedule()
    opening_policy = entry_policy or EntryPolicy()
    closing_policy = exit_policy or ExitPolicy()
    state = AccountState.new(account_limits.initial_cash_cents)
    candidate_groups = _group_candidates(candidates)
    open_by_date = cast(
        Mapping[date, Mapping[str, OpenEvent]], _group_events(open_events, "session_date")
    )
    close_by_date = cast(
        Mapping[date, Mapping[str, CloseEvent]], _group_events(close_events, "session_date")
    )
    for event_mapping in (open_by_date, close_by_date):
        clear_cache = getattr(event_mapping, "clear_cache", None)
        if callable(clear_cache):
            clear_cache()
    _validate_event_dates(open_by_date, sessions, "open")
    _validate_event_dates(close_by_date, sessions, "close")
    order_numbers = count(1)

    for session_index, session_date in enumerate(sessions):
        state.daily_new_position_count = 0
        state.recently_sold.clear()
        nav_base = state.previous_close_nav_cents
        overnight_cash = state.cash_cents
        reserve = _fraction_cents(nav_base, account_limits.reserve_nav_fraction)
        new_buy_budget = max(0, overnight_cash - reserve)
        sell_proceeds = _process_pending_exits(
            state,
            session_date,
            session_index,
            sessions,
            open_by_date,
            fee_schedule,
            opening_policy,
            order_numbers,
        )
        if account_limits.recycle_same_open_proceeds:
            new_buy_budget += sell_proceeds
        _process_candidates(
            state,
            session_date,
            session_index,
            sessions,
            candidate_groups,
            open_by_date,
            account_limits,
            fee_schedule,
            nav_base,
            new_buy_budget,
            opening_policy,
            order_numbers,
        )
        _process_close(
            state,
            session_date,
            session_index,
            sessions,
            close_by_date,
            closing_policy,
            order_numbers,
        )

    return AccountRunResult(state, sessions)


def run_backtest(
    calendar: Sequence[date],
    candidates: CandidateInput,
    open_events: OpenEventInput,
    close_events: CloseEventInput,
    *,
    limits: AccountLimits | None = None,
    fees: FeeSchedule | None = None,
    entry_policy: EntryPolicy | None = None,
    exit_policy: ExitPolicy | None = None,
) -> AccountRunResult:
    """Compatibility alias for :func:`run_account`."""
    return run_account(
        calendar,
        candidates,
        open_events,
        close_events,
        limits=limits,
        fees=fees,
        entry_policy=entry_policy,
        exit_policy=exit_policy,
    )


def _process_pending_exits(
    state: AccountState,
    session_date: date,
    session_index: int,
    sessions: tuple[date, ...],
    open_by_date: Mapping[date, Mapping[str, OpenEvent]],
    fees: FeeSchedule,
    entry_policy: EntryPolicy,
    order_numbers: Iterator[int],
) -> int:
    """Attempt existing exit intentions before considering new entries."""
    proceeds = 0
    for ts_code in sorted(tuple(state.positions)):
        position = state.positions.get(ts_code)
        if position is None or not position.pending_exit:
            continue
        if position.planned_exit_date is None or position.planned_exit_date > session_date:
            continue
        order = _find_exit_order(state.orders, ts_code)
        if order is None:
            order = _new_order(
                order_numbers,
                ts_code=ts_code,
                side="sell",
                signal_date=position.signal_date,
                decision_date=position.entry_date,
                scheduled_execution_date=session_date,
                quantity=position.raw_entry_quantity,
            )
            state.orders.append(order)
        order.attempt_count += 1
        event = open_by_date.get(session_date, {}).get(ts_code)
        if event is None:
            _block_order(order, "unknown", "missing_open_event", session_date)
            _reschedule_exit(position, order, session_index, sessions)
            continue
        check = opening_eligibility(event, "sell", entry_policy)
        if not check.allowed:
            _block_order(order, check.status, check.reason_code, session_date)
            _reschedule_exit(position, order, session_index, sessions)
            continue
        execution = prepare_sell(
            event,
            position.raw_entry_quantity,
            position.entry_adj_factor,
            event.adj_factor,
            fees,
            entry_policy,
        )
        if execution is None:
            _block_order(order, "unknown", "missing_adjustment_factor", session_date)
            _reschedule_exit(position, order, session_index, sessions)
            continue
        order.status = "filled"
        order.actual_execution_date = session_date
        order.quantity = execution.raw_quantity
        order.price_cents = execution.price_cents
        order.reason_code = position.first_exit_reason
        state.cash_cents += execution.net_proceeds_cents
        state.fills.append(
            Fill(
                order_id=order.order_id,
                execution_date=session_date,
                ts_code=ts_code,
                side="sell",
                quantity=execution.raw_quantity,
                economic_quantity=execution.economic_quantity,
                price_cents=execution.price_cents,
                notional_cents=execution.notional_cents,
                fees=execution.fees,
                cash_delta_cents=execution.cash_delta_cents,
                corporate_action_proxy=(
                    position.corporate_action_proxy or execution.corporate_action_proxy
                ),
            )
        )
        state.cash_ledger.append(
            CashLedgerEntry(
                event_date=session_date,
                event_type="sell_fill",
                cash_delta_cents=execution.cash_delta_cents,
                ts_code=ts_code,
                order_id=order.order_id,
            )
        )
        proceeds += execution.net_proceeds_cents
        state.recently_sold.add(ts_code)
        del state.positions[ts_code]
    return proceeds


def _process_candidates(
    state: AccountState,
    session_date: date,
    session_index: int,
    sessions: tuple[date, ...],
    candidate_groups: dict[date, tuple[CandidateIntent, ...]],
    open_by_date: Mapping[date, Mapping[str, OpenEvent]],
    limits: AccountLimits,
    fees: FeeSchedule,
    nav_base: int,
    new_buy_budget: int,
    entry_policy: EntryPolicy,
    order_numbers: Iterator[int],
) -> None:
    """Try the prior session's frozen pool in rank order."""
    if session_index == 0:
        return
    signal_date = sessions[session_index - 1]
    candidates = candidate_groups.get(signal_date, ())[: limits.pool_size]
    spent = 0
    exposure_added = 0
    for candidate in candidates:
        order = _new_order(
            order_numbers,
            ts_code=candidate.ts_code,
            side="buy",
            signal_date=candidate.signal_date,
            decision_date=session_date,
            scheduled_execution_date=session_date,
        )
        state.orders.append(order)
        order.attempt_count += 1
        if state.daily_new_position_count >= limits.max_new_positions_per_day:
            _reject_order(order, "daily_new_position_limit", session_date)
            continue
        if len(state.positions) >= limits.max_positions:
            _reject_order(order, "maximum_positions", session_date)
            continue
        if candidate.ts_code in state.positions:
            _reject_order(order, "already_held", session_date)
            continue
        if candidate.ts_code in state.recently_sold:
            _reject_order(order, "recently_sold", session_date)
            continue
        event = open_by_date.get(session_date, {}).get(candidate.ts_code)
        if event is None:
            _block_order(order, "unknown", "missing_open_event", session_date)
            continue
        check = opening_eligibility(event, "buy", entry_policy)
        if not check.allowed:
            _block_order(order, check.status, check.reason_code, session_date)
            continue
        if not _positive_decimal(event.adj_factor):
            _block_order(order, "unknown", "missing_adjustment_factor", session_date)
            continue
        exposure_limit = _fraction_cents(nav_base, limits.max_entry_exposure_fraction)
        current_exposure = _position_exposure(state.positions)
        exposure_budget = exposure_limit - current_exposure - exposure_added
        per_position_nav = _fraction_cents(nav_base, limits.per_position_nav_fraction)
        budget = min(
            limits.per_position_cash_cap_cents,
            per_position_nav,
            max(0, new_buy_budget - spent),
            max(0, state.cash_cents),
            max(0, exposure_budget),
        )
        execution = prepare_buy(event, budget, fees, limits.lot_size, entry_policy)
        if execution is None:
            _reject_order(order, "insufficient_cash_or_exposure", session_date)
            continue
        order.status = "filled"
        order.actual_execution_date = session_date
        order.quantity = execution.quantity
        order.price_cents = execution.price_cents
        state.cash_cents -= execution.total_cost_cents
        state.cash_ledger.append(
            CashLedgerEntry(
                event_date=session_date,
                event_type="buy_fill",
                cash_delta_cents=execution.cash_delta_cents,
                ts_code=candidate.ts_code,
                order_id=order.order_id,
            )
        )
        state.fills.append(
            Fill(
                order_id=order.order_id,
                execution_date=session_date,
                ts_code=candidate.ts_code,
                side="buy",
                quantity=execution.quantity,
                economic_quantity=Decimal(execution.quantity),
                price_cents=execution.price_cents,
                notional_cents=execution.notional_cents,
                fees=execution.fees,
                cash_delta_cents=execution.cash_delta_cents,
            )
        )
        state.positions[candidate.ts_code] = Position(
            signal_date=candidate.signal_date,
            entry_date=session_date,
            entry_session_index=session_index,
            raw_entry_quantity=execution.quantity,
            entry_price_cents=execution.price_cents,
            entry_adj_factor=cast(Decimal, event.adj_factor),
            total_entry_cost_cents=execution.total_cost_cents,
        )
        state.daily_new_position_count += 1
        spent += execution.total_cost_cents
        exposure_added += execution.notional_cents


def _process_close(
    state: AccountState,
    session_date: date,
    session_index: int,
    sessions: tuple[date, ...],
    close_by_date: Mapping[date, Mapping[str, CloseEvent]],
    exit_policy: ExitPolicy,
    order_numbers: Iterator[int],
) -> None:
    """Mark positions, preserve stale valuations, and schedule first exit intents."""
    events = close_by_date.get(session_date, {})
    for ts_code, position in tuple(sorted(state.positions.items())):
        event = events.get(ts_code)
        is_current = _close_is_current(event)
        if is_current and event is not None:
            factor = _decimal(event.adj_factor)
            position.last_mark_cents = event.close_cents
            position.last_mark_adj_factor = factor
            position.last_mark_date = session_date
            position.mark_quality = "current"
            if factor != position.entry_adj_factor:
                position.corporate_action_proxy = True
        elif position.last_mark_cents is None:
            position.mark_quality = "unknown"
        else:
            position.mark_quality = "stale_valuation"

        if position.pending_exit:
            continue
        age = session_index - position.entry_session_index
        gross_return = _gross_return(position, event) if is_current and event is not None else None
        reason = close_exit_reason(age, gross_return, exit_policy)
        if reason is None:
            continue
        position.pending_exit = True
        position.first_exit_reason = reason
        position.planned_exit_date = _next_date(session_index, sessions)
        if position.planned_exit_date is not None:
            state.orders.append(
                _new_order(
                    order_numbers,
                    ts_code=ts_code,
                    side="sell",
                    signal_date=position.signal_date,
                    decision_date=session_date,
                    scheduled_execution_date=position.planned_exit_date,
                    quantity=position.raw_entry_quantity,
                )
            )

    nav = _build_nav(state, session_date)
    state.nav_history.append(nav)
    state.previous_close_nav_cents = nav.nav_cents


def _build_nav(state: AccountState, session_date: date) -> DailyNav:
    """Build a NAV snapshot while retaining the last mark for stale positions."""
    position_values = [
        (_position_value(position), position) for position in state.positions.values()
    ]
    marked_value = sum(value for value, _ in position_values)
    stale_count = sum(position.mark_quality == "stale_valuation" for _, position in position_values)
    unknown_count = sum(position.mark_quality == "unknown" for _, position in position_values)
    stress_value = sum(
        value for value, position in position_values if position.mark_quality == "current"
    )
    if unknown_count:
        quality = "unknown"
    elif stale_count:
        quality = "stale_valuation"
    else:
        quality = "current"
    return DailyNav(
        session_date=session_date,
        cash_cents=state.cash_cents,
        nav_cents=state.cash_cents + marked_value,
        known_position_value_cents=marked_value,
        gross_exposure_cents=marked_value,
        open_position_count=len(state.positions),
        stale_position_count=stale_count,
        unvalued_position_count=unknown_count,
        stress_nav_cents=state.cash_cents + stress_value,
        nav_quality=cast(Literal["current", "stale_valuation", "unknown"], quality),
    )


def _group_candidates(candidates: CandidateInput) -> dict[date, tuple[CandidateIntent, ...]]:
    """Normalize candidate input into stable rank/code order."""
    if isinstance(candidates, Mapping):
        values = [candidate for group in candidates.values() for candidate in group]
    else:
        values = list(candidates)
    grouped: dict[date, list[CandidateIntent]] = {}
    for candidate in values:
        grouped.setdefault(candidate.signal_date, []).append(candidate)
    return {
        key: tuple(sorted(value, key=lambda item: (item.rank, item.ts_code)))
        for key, value in grouped.items()
    }


def _group_events(
    events: OpenEventInput | CloseEventInput,
    date_attribute: str,
) -> Mapping[date, Mapping[str, OpenEvent | CloseEvent]]:
    """Normalize event lists or date-keyed event mappings."""
    if isinstance(events, Mapping) and getattr(events, "_round2_grouped_events", False):
        return cast(Mapping[date, Mapping[str, OpenEvent | CloseEvent]], events)
    values: list[OpenEvent | CloseEvent] = []
    if isinstance(events, Mapping):
        for group in events.values():
            if isinstance(group, Mapping):
                values.extend(group.values())
            elif isinstance(group, (OpenEvent, CloseEvent)):
                values.append(group)
            else:
                values.extend(group)
    else:
        values.extend(events)
    grouped: dict[date, dict[str, OpenEvent | CloseEvent]] = {}
    for event in values:
        event_date = getattr(event, date_attribute)
        code = event.ts_code
        day = grouped.setdefault(event_date, {})
        if code in day:
            raise ValueError(f"duplicate event: date={event_date} ts_code={code}")
        day[code] = event
    return grouped


def _validate_calendar(calendar: Sequence[date]) -> tuple[date, ...]:
    sessions = tuple(calendar)
    if any(not isinstance(value, date) for value in sessions):
        raise ValueError("calendar must contain dates")
    if any(left >= right for left, right in pairwise(sessions)):
        raise ValueError("calendar must be strictly increasing")
    return sessions


def _validate_event_dates(
    events: Mapping[date, Mapping[str, OpenEvent | CloseEvent]],
    sessions: tuple[date, ...],
    event_type: str,
) -> None:
    """Reject market events that cannot be replayed on the supplied calendar."""
    calendar_dates = set(sessions)
    unexpected = sorted(set(events) - calendar_dates)
    if unexpected:
        raise ValueError(f"{event_type} event date is outside calendar: {unexpected[0]}")


def _new_order(
    order_numbers: Iterator[int],
    *,
    ts_code: str,
    side: Literal["buy", "sell"],
    signal_date: date | None,
    decision_date: date,
    scheduled_execution_date: date,
    quantity: int = 0,
) -> Order:
    number = next(order_numbers)
    return Order(
        order_id=f"{side}-{scheduled_execution_date.isoformat()}-{ts_code}-{number:06d}",
        ts_code=ts_code,
        side=side,
        signal_date=signal_date,
        decision_date=decision_date,
        scheduled_execution_date=scheduled_execution_date,
        quantity=quantity,
    )


def _find_exit_order(orders: list[Order], ts_code: str) -> Order | None:
    for order in reversed(orders):
        if (
            order.ts_code == ts_code
            and order.side == "sell"
            and order.actual_execution_date is None
        ):
            return order
    return None


def _block_order(order: Order, status: str, reason: str, session_date: date) -> None:
    order.status = "unknown" if status == "unknown" else "blocked"
    order.reason_code = reason
    order.actual_execution_date = None
    order.price_cents = None
    order.scheduled_execution_date = session_date
    order.blocked_attempts.append((session_date, reason))


def _reject_order(order: Order, reason: str, session_date: date) -> None:
    order.status = "rejected"
    order.reason_code = reason
    order.actual_execution_date = None
    order.scheduled_execution_date = session_date


def _reschedule_exit(
    position: Position,
    order: Order,
    session_index: int,
    sessions: tuple[date, ...],
) -> None:
    next_date = _next_date(session_index, sessions)
    position.planned_exit_date = next_date
    if next_date is not None:
        order.scheduled_execution_date = next_date


def _close_is_current(event: CloseEvent | None) -> bool:
    if event is None or not _evidence_is_known(event.evidence_status):
        return False
    return (
        event.close_cents is not None
        and event.close_cents > 0
        and _positive_decimal(event.adj_factor)
    )


def _gross_return(position: Position, event: CloseEvent) -> float:
    close_cents = cast(int, event.close_cents)
    numerator = Decimal(close_cents) * _decimal(event.adj_factor)
    denominator = Decimal(position.entry_price_cents) * position.entry_adj_factor
    return float(numerator / denominator - Decimal("1"))


def _position_value(position: Position) -> int:
    if position.last_mark_cents is None or position.last_mark_adj_factor is None:
        return 0
    quantity = Decimal(position.raw_entry_quantity) * position.last_mark_adj_factor
    quantity /= position.entry_adj_factor
    return int((quantity * position.last_mark_cents).quantize(Decimal("1"), rounding=ROUND_FLOOR))


def _position_exposure(positions: Mapping[str, Position]) -> int:
    return sum(_position_value(position) for position in positions.values())


def _fraction_cents(value: int, fraction: float) -> int:
    return int(
        (Decimal(value) * Decimal(str(fraction))).quantize(Decimal("1"), rounding=ROUND_FLOOR)
    )


def _next_date(session_index: int, sessions: tuple[date, ...]) -> date | None:
    return sessions[session_index + 1] if session_index + 1 < len(sessions) else None


def _evidence_is_known(value: object | None) -> bool:
    return isinstance(value, str) and value.strip().lower() in _KNOWN_EVIDENCE


def _decimal(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except (ArithmeticError, TypeError, ValueError) as exc:
        raise ValueError("adjustment factor must be numeric") from exc
    if not result.is_finite():
        raise ValueError("adjustment factor must be finite")
    return result


def _positive_decimal(value: object) -> bool:
    try:
        return _decimal(value) > 0
    except ValueError:
        return False


__all__ = ["run_account", "run_backtest"]
