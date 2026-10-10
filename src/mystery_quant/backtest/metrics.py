"""Pure account metrics for the short-swing replay."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from mystery_quant.backtest.context import AccountRunResult


@dataclass(frozen=True)
class AccountMetrics:
    """NAV, execution, and data-quality metrics for one account replay."""

    start_nav_cents: int
    final_nav_cents: int
    stress_final_nav_cents: int
    total_return: float | None
    cagr: float | None
    max_drawdown: float | None
    daily_return_count: int
    account_destroyed: bool
    filled_order_count: int
    blocked_order_count: int
    unknown_order_count: int
    rejected_order_count: int
    closed_position_count: int
    open_position_count: int
    stale_position_count: int
    unvalued_position_count: int
    delayed_exit_count: int

    def as_dict(self) -> dict[str, object]:
        """Return a report-friendly metric mapping."""
        return {
            "start_nav_cents": self.start_nav_cents,
            "final_nav_cents": self.final_nav_cents,
            "stress_final_nav_cents": self.stress_final_nav_cents,
            "total_return": self.total_return,
            "cagr": self.cagr,
            "max_drawdown": self.max_drawdown,
            "daily_return_count": self.daily_return_count,
            "account_destroyed": self.account_destroyed,
            "filled_order_count": self.filled_order_count,
            "blocked_order_count": self.blocked_order_count,
            "unknown_order_count": self.unknown_order_count,
            "rejected_order_count": self.rejected_order_count,
            "closed_position_count": self.closed_position_count,
            "open_position_count": self.open_position_count,
            "stale_position_count": self.stale_position_count,
            "unvalued_position_count": self.unvalued_position_count,
            "delayed_exit_count": self.delayed_exit_count,
        }


def account_metrics(result: AccountRunResult) -> AccountMetrics:
    """Calculate metrics from the account's complete NAV and event history."""
    snapshots = result.nav_history
    nav_known = all(snapshot.nav_quality == "current" for snapshot in snapshots)
    start_nav = result.state.initial_cash_cents
    final_snapshot = snapshots[-1] if snapshots else None
    final_nav = final_snapshot.nav_cents if final_snapshot is not None else start_nav
    stress_final_nav = final_snapshot.stress_nav_cents if final_snapshot is not None else start_nav
    account_destroyed = False
    daily_return_count = 0
    previous_nav = start_nav
    previous_known = True
    ratios_open = True
    drawdown: float | None = None
    peak_nav = start_nav
    for snapshot in snapshots:
        nav = snapshot.nav_cents
        if snapshot.nav_quality != "current":
            previous_known = False
            previous_nav = nav
            continue
        if nav <= 0:
            account_destroyed = True
            ratios_open = False
        elif ratios_open and previous_known and previous_nav > 0:
            daily_return_count += 1
        if peak_nav > 0:
            current_drawdown = nav / peak_nav - 1
            drawdown = current_drawdown if drawdown is None else min(drawdown, current_drawdown)
            peak_nav = max(peak_nav, nav)
        previous_nav = nav
        previous_known = True

    total_return = (
        _ratio(final_nav, start_nav)
        if nav_known and final_nav > 0 and not account_destroyed
        else None
    )
    if not nav_known:
        drawdown = None
    cagr = None
    if total_return is not None and snapshots:
        cagr = (final_nav / start_nav) ** (252 / len(snapshots)) - 1
        if not isfinite(cagr):
            cagr = None

    filled_order_count = sum(order.status == "filled" for order in result.orders)
    blocked_order_count = sum(order.status == "blocked" for order in result.orders)
    unknown_order_count = sum(order.status == "unknown" for order in result.orders)
    rejected_order_count = sum(order.status == "rejected" for order in result.orders)
    delayed_exit_count = sum(
        bool(order.blocked_attempts) for order in result.orders if order.side == "sell"
    )
    return AccountMetrics(
        start_nav_cents=start_nav,
        final_nav_cents=final_nav,
        stress_final_nav_cents=stress_final_nav,
        total_return=total_return,
        cagr=cagr,
        max_drawdown=drawdown,
        daily_return_count=daily_return_count,
        account_destroyed=account_destroyed,
        filled_order_count=filled_order_count,
        blocked_order_count=blocked_order_count,
        unknown_order_count=unknown_order_count,
        rejected_order_count=rejected_order_count,
        closed_position_count=sum(fill.side == "sell" for fill in result.fills),
        open_position_count=len(result.positions),
        stale_position_count=sum(
            position.mark_quality == "stale_valuation" for position in result.positions.values()
        ),
        unvalued_position_count=sum(
            position.mark_quality == "unknown" for position in result.positions.values()
        ),
        delayed_exit_count=delayed_exit_count,
    )


def calculate_metrics(result: AccountRunResult) -> dict[str, object]:
    """Return account metrics as a report-friendly mapping."""
    return account_metrics(result).as_dict()


def _ratio(value: int, denominator: int) -> float:
    result = value / denominator - 1
    return result if isfinite(result) else float("nan")


__all__ = ["AccountMetrics", "account_metrics", "calculate_metrics"]
