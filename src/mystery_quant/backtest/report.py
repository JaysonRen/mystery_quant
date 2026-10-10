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
        "diagnostics": _account_diagnostics(result),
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


def _account_diagnostics(result: AccountRunResult) -> dict[str, object]:
    """Expose path-level diagnostics without forcing liquidation or guessing marks."""
    returns: list[float] = []
    exposures: list[float] = []
    previous_nav = result.state.initial_cash_cents
    previous_known = True
    for snapshot in result.nav_history:
        current_known = snapshot.nav_quality == "current"
        if current_known and previous_known and previous_nav > 0:
            returns.append(snapshot.nav_cents / previous_nav - 1.0)
        if current_known and snapshot.nav_cents > 0:
            exposures.append(snapshot.gross_exposure_cents / snapshot.nav_cents)
        previous_nav = snapshot.nav_cents
        previous_known = current_known
    years: dict[int, list[int]] = {}
    unknown_years: set[int] = set()
    previous_nav = result.state.initial_cash_cents
    previous_known = True
    for snapshot in result.nav_history:
        if snapshot.nav_quality != "current" or not previous_known:
            unknown_years.add(snapshot.session_date.year)
        years.setdefault(snapshot.session_date.year, [previous_nav]).append(snapshot.nav_cents)
        previous_nav = snapshot.nav_cents
        previous_known = snapshot.nav_quality == "current"
    yearly_returns = {
        str(year): values[-1] / values[0] - 1.0 if year not in unknown_years else None
        for year, values in sorted(years.items())
        if values[0] > 0
    }
    proxy_count = sum(fill.corporate_action_proxy for fill in result.fills)
    return {
        "max_single_day_loss": min(returns) if returns else None,
        "mean_exposure_fraction": sum(exposures) / len(exposures) if exposures else None,
        "exposure_q10": _quantile(exposures, 0.1),
        "exposure_q90": _quantile(exposures, 0.9),
        "corporate_action_proxy_ratio": (proxy_count / len(result.fills) if result.fills else None),
        "unknown_valuation_days": sum(
            snapshot.unvalued_position_count > 0 for snapshot in result.nav_history
        ),
        "yearly_nav_return": yearly_returns,
        "open_positions_preserved": bool(result.positions),
    }


def _date_string(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _quantile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = probability * (len(ordered) - 1)
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


__all__ = ["build_account_report", "build_report"]
