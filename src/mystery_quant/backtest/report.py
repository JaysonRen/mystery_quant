"""Report-friendly views over a short-swing account replay."""

from __future__ import annotations

from datetime import date

from mystery_quant.backtest.context import (
    AccountRunResult,
    CashLedgerEntry,
    DailyNav,
    Fill,
    Order,
    Position,
)
from mystery_quant.backtest.metrics import account_metrics


def build_account_report(result: AccountRunResult) -> dict[str, object]:
    """Build an in-memory report; artifact writing remains outside P1 scope."""
    return {
        "status": "completed",
        "calendar": [session.isoformat() for session in result.calendar],
        "metrics": account_metrics(result).as_dict(),
        "nav": [_nav_record(snapshot) for snapshot in result.nav_history],
        "orders": [_order_record(order) for order in result.orders],
        "fills": [_fill_record(fill) for fill in result.fills],
        "cash_ledger": [_ledger_record(entry) for entry in result.cash_ledger],
        "open_positions": [
            _position_record(ts_code, position) for ts_code, position in result.positions.items()
        ],
        "stress": {
            "final_nav_cents": (
                result.nav_history[-1].stress_nav_cents
                if result.nav_history
                else result.state.initial_cash_cents
            ),
            "open_positions_are_not_forced_closed": True,
        },
    }


def build_report(result: AccountRunResult) -> dict[str, object]:
    """Compatibility alias for :func:`build_account_report`."""
    return build_account_report(result)


def _nav_record(snapshot: DailyNav) -> dict[str, object]:
    return {
        "session_date": snapshot.session_date.isoformat(),
        "cash_cents": snapshot.cash_cents,
        "nav_cents": snapshot.nav_cents,
        "known_position_value_cents": snapshot.known_position_value_cents,
        "gross_exposure_cents": snapshot.gross_exposure_cents,
        "open_position_count": snapshot.open_position_count,
        "stale_position_count": snapshot.stale_position_count,
        "unvalued_position_count": snapshot.unvalued_position_count,
        "stress_nav_cents": snapshot.stress_nav_cents,
        "nav_quality": snapshot.nav_quality,
    }


def _order_record(order: Order) -> dict[str, object]:
    return {
        "order_id": order.order_id,
        "ts_code": order.ts_code,
        "side": order.side,
        "signal_date": _date_string(order.signal_date),
        "decision_date": order.decision_date.isoformat(),
        "scheduled_execution_date": order.scheduled_execution_date.isoformat(),
        "actual_execution_date": _date_string(order.actual_execution_date),
        "quantity": order.quantity,
        "status": order.status,
        "reason_code": order.reason_code,
        "price_cents": order.price_cents,
        "attempt_count": order.attempt_count,
        "blocked_attempts": [
            {"date": attempt_date.isoformat(), "reason_code": reason}
            for attempt_date, reason in order.blocked_attempts
        ],
    }


def _fill_record(fill: Fill) -> dict[str, object]:
    return {
        "order_id": fill.order_id,
        "execution_date": fill.execution_date.isoformat(),
        "ts_code": fill.ts_code,
        "side": fill.side,
        "quantity": fill.quantity,
        "economic_quantity": str(fill.economic_quantity),
        "price_cents": fill.price_cents,
        "notional_cents": fill.notional_cents,
        "fees": dict(fill.fees),
        "cash_delta_cents": fill.cash_delta_cents,
        "corporate_action_proxy": fill.corporate_action_proxy,
    }


def _ledger_record(entry: CashLedgerEntry) -> dict[str, object]:
    return {
        "event_date": entry.event_date.isoformat(),
        "event_type": entry.event_type,
        "cash_delta_cents": entry.cash_delta_cents,
        "ts_code": entry.ts_code,
        "order_id": entry.order_id,
    }


def _position_record(ts_code: str, position: Position) -> dict[str, object]:
    return {
        "ts_code": ts_code,
        "signal_date": position.signal_date.isoformat(),
        "entry_date": position.entry_date.isoformat(),
        "raw_entry_quantity": position.raw_entry_quantity,
        "entry_price_cents": position.entry_price_cents,
        "entry_adj_factor": str(position.entry_adj_factor),
        "total_entry_cost_cents": position.total_entry_cost_cents,
        "last_mark_cents": position.last_mark_cents,
        "last_mark_date": _date_string(position.last_mark_date),
        "mark_quality": position.mark_quality,
        "pending_exit": position.pending_exit,
        "first_exit_reason": position.first_exit_reason,
        "planned_exit_date": _date_string(position.planned_exit_date),
        "corporate_action_proxy": position.corporate_action_proxy,
    }


def _date_string(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


__all__ = ["build_account_report", "build_report"]
