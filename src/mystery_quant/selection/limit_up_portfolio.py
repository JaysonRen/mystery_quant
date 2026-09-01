"""Single executable Top3 portfolio accounting for calibration and audit."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
import pandas as pd

from mystery_quant.selection.rank import rank_top_k


@dataclass(frozen=True)
class ExecutionCosts:
    """Fee schedule used by both historical accounting and daily sizing."""

    buy_commission_rate: float = 0.0003
    sell_commission_rate: float = 0.0003
    min_commission_cny: float = 5.0
    sell_stamp_tax_rate: float = 0.001
    transfer_fee_rate: float = 0.00001


DEFAULT_EXECUTION_COSTS = ExecutionCosts()
ExecutionMode = Literal["staggered_slots"]
STAGGERED_SLOTS: Final[ExecutionMode] = "staggered_slots"


@dataclass(frozen=True)
class PortfolioMetrics:
    """Fee-adjusted sequential account outcome for one selection policy."""

    threshold: float | None
    terminal_equity: float
    trade_count: int
    win_rate: float
    mean_net_return: float
    loss_quantile_05: float
    idle_day_rate: float
    period_return: float = 0.0
    annualized_return: float = 0.0
    max_drawdown: float = 0.0
    mean_unused_cash_rate: float = 1.0
    candidate_signal_days: int = 0
    opened_signal_days: int = 0
    blocked_capacity_signal_days: int = 0
    blocked_cash_signal_days: int = 0
    mean_slot_budget_cny: float = 0.0

    def as_dict(self) -> dict[str, float | int | None]:
        """Return JSON-serializable portfolio evidence."""
        return {
            "threshold": self.threshold,
            "terminal_equity": self.terminal_equity,
            "trade_count": self.trade_count,
            "win_rate": self.win_rate,
            "mean_net_return": self.mean_net_return,
            "loss_quantile_05": self.loss_quantile_05,
            "idle_day_rate": self.idle_day_rate,
            "period_return": self.period_return,
            "annualized_return": self.annualized_return,
            "max_drawdown": self.max_drawdown,
            "mean_unused_cash_rate": self.mean_unused_cash_rate,
            "mean_invested_cash_rate": 1.0 - self.mean_unused_cash_rate,
            "candidate_signal_days": self.candidate_signal_days,
            "opened_signal_days": self.opened_signal_days,
            "blocked_capacity_signal_days": self.blocked_capacity_signal_days,
            "blocked_cash_signal_days": self.blocked_cash_signal_days,
            "mean_slot_budget_cny": self.mean_slot_budget_cny,
        }


def select_probability_threshold(
    frame: pd.DataFrame,
    *,
    max_positions: int,
    initial_capital: float,
    costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS,
    execution_mode: ExecutionMode = STAGGERED_SLOTS,
    min_trade_count: int = 12,
    max_idle_day_rate: float = 0.75,
    min_loss_quantile_05: float = -0.12,
) -> PortfolioMetrics:
    """Choose a constrained finite probability threshold on calibration rows only."""
    if "probability" not in frame.columns:
        raise ValueError("portfolio frame missing columns: ['probability']")
    probabilities = pd.to_numeric(frame["probability"], errors="coerce")
    finite = probabilities[np.isfinite(probabilities)]
    if finite.empty:
        return _empty_metrics(None, initial_capital)
    candidates = np.unique(
        np.quantile(finite.to_numpy(dtype=np.float64), np.linspace(0.50, 0.995, 24))
    )
    best = _empty_metrics(None, initial_capital)
    for value in candidates:
        metrics = simulate_portfolio(
            frame,
            threshold=float(value),
            max_positions=max_positions,
            initial_capital=initial_capital,
            costs=costs,
            execution_mode=execution_mode,
        )
        if (
            metrics.trade_count >= min_trade_count
            and metrics.idle_day_rate <= max_idle_day_rate
            and metrics.loss_quantile_05 >= min_loss_quantile_05
            and metrics.terminal_equity > best.terminal_equity
        ):
            best = metrics
    return best


def simulate_portfolio(
    frame: pd.DataFrame,
    *,
    threshold: float | None,
    max_positions: int,
    initial_capital: float,
    costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS,
    execution_mode: ExecutionMode = STAGGERED_SLOTS,
) -> PortfolioMetrics:
    """Execute one daily candidate with three staggered capital slots."""
    if max_positions <= 0 or initial_capital <= 0:
        raise ValueError("max_positions and initial_capital must be positive")
    if execution_mode != STAGGERED_SLOTS:
        raise ValueError("unsupported portfolio execution mode")
    required = {
        "signal_date",
        "ts_code",
        "probability",
        "entry_date",
        "entry_price",
        "exit_price",
        "exit_date",
    }
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"portfolio frame missing columns: {sorted(missing)}")
    candidates = frame.copy()
    candidates["signal_date"] = pd.to_datetime(candidates["signal_date"], errors="coerce")
    candidates["entry_date"] = pd.to_datetime(candidates["entry_date"], errors="coerce")
    candidates["exit_date"] = pd.to_datetime(candidates["exit_date"], errors="coerce")
    for column in ("probability", "entry_price", "exit_price"):
        candidates[column] = pd.to_numeric(candidates[column], errors="coerce")
    candidates = candidates.loc[
        candidates["signal_date"].notna()
        & candidates["entry_date"].notna()
        & candidates["exit_date"].notna()
        & candidates["probability"].notna()
        & candidates["entry_price"].gt(0)
        & candidates["exit_price"].gt(0)
    ]
    entry_dates = tuple(sorted(pd.unique(candidates["entry_date"])))
    if threshold is not None:
        candidates = candidates.loc[candidates["probability"].ge(threshold)]
    if candidates.empty:
        return _empty_metrics(threshold, initial_capital)
    ranked = rank_top_k(candidates, score_column="probability", k=1)
    dates = sorted(pd.unique(pd.concat([pd.Series(entry_dates), ranked["exit_date"]])))
    cash = float(initial_capital)
    positions: list[dict[str, float | pd.Timestamp]] = []
    returns: list[float] = []
    equity_history: list[float] = [cash]
    unused_cash_rates: list[float] = []
    idle_days = 0
    opened_signal_days = 0
    blocked_capacity_signal_days = 0
    blocked_cash_signal_days = 0
    slot_budgets: list[float] = []
    for event_date in dates:
        released = [item for item in positions if item["exit_date"] <= event_date]
        positions = [item for item in positions if item["exit_date"] > event_date]
        for position in released:
            proceeds = _sell_proceeds(
                float(position["shares"]), float(position["exit_price"]), costs
            )
            cash += proceeds
            returns.append(proceeds / float(position["buy_cost"]) - 1.0)
        slots = max_positions - len(positions)
        choices = ranked.loc[ranked["entry_date"].eq(event_date)]
        opened = 0
        if not choices.empty and slots == 0:
            blocked_capacity_signal_days += 1
        elif not choices.empty:
            equity = cash + sum(float(item["buy_cost"]) for item in positions)
            budget = min(cash, equity / max_positions)
            slot_budgets.append(budget)
            entry_price = float(choices.iloc[0]["entry_price"])
            shares, buy_cost = _board_lot_order(budget, entry_price, costs)
            if shares <= 0 or buy_cost > cash + 1e-8:
                blocked_cash_signal_days += 1
            else:
                cash -= buy_cost
                positions.append(
                    {
                        "exit_date": pd.Timestamp(choices.iloc[0]["exit_date"]),
                        "shares": shares,
                        "exit_price": float(choices.iloc[0]["exit_price"]),
                        "buy_cost": buy_cost,
                    }
                )
                opened = 1
                opened_signal_days += 1
        if event_date in entry_dates and not positions and opened == 0:
            idle_days += 1
        equity = cash + sum(float(item["buy_cost"]) for item in positions)
        equity_history.append(equity)
        if event_date in entry_dates:
            unused_cash_rates.append(cash / equity if equity > 0 else 0.0)
    for position in positions:
        proceeds = _sell_proceeds(float(position["shares"]), float(position["exit_price"]), costs)
        cash += proceeds
        returns.append(proceeds / float(position["buy_cost"]) - 1.0)
        equity_history.append(cash)
    if not returns:
        return PortfolioMetrics(
            threshold,
            cash,
            0,
            0.0,
            0.0,
            0.0,
            idle_days / len(entry_dates),
            0.0,
            0.0,
            0.0,
            float(np.mean(unused_cash_rates)) if unused_cash_rates else 1.0,
            len(entry_dates),
            opened_signal_days,
            blocked_capacity_signal_days,
            blocked_cash_signal_days,
            float(np.mean(slot_budgets)) if slot_budgets else 0.0,
        )
    values = np.asarray(returns, dtype=np.float64)
    equity_values = np.asarray(equity_history, dtype=np.float64)
    drawdowns = equity_values / np.maximum.accumulate(equity_values) - 1.0
    first_date = pd.Timestamp(dates[0])
    last_date = max(pd.Timestamp(value) for value in ranked["exit_date"])
    years = max((last_date - first_date).days / 365.25, 1.0 / 252.0)
    period_return = cash / initial_capital - 1.0
    return PortfolioMetrics(
        threshold,
        cash,
        len(returns),
        float(np.mean(values > 0)),
        float(np.mean(values)),
        float(np.quantile(values, 0.05)),
        idle_days / len(entry_dates),
        period_return,
        (1.0 + period_return) ** (1.0 / years) - 1.0,
        float(np.min(drawdowns)),
        float(np.mean(unused_cash_rates)) if unused_cash_rates else 1.0,
        len(entry_dates),
        opened_signal_days,
        blocked_capacity_signal_days,
        blocked_cash_signal_days,
        float(np.mean(slot_budgets)) if slot_budgets else 0.0,
    )


def allocate_daily_positions(
    frame: pd.DataFrame,
    *,
    threshold: float | None,
    max_positions: int,
    available_cash: float,
    open_positions: int,
    reference_price_column: str,
    costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS,
    account_capital_cny: float | None = None,
    execution_mode: ExecutionMode = STAGGERED_SLOTS,
) -> pd.DataFrame:
    """Mark one staggered-slot order from the daily top-k review list."""
    result = frame.copy()
    result["is_actionable"] = False
    result["action_rank"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
    result["suggested_amount_cny"] = 0.0
    result["suggested_shares"] = 0
    if execution_mode != STAGGERED_SLOTS:
        raise ValueError("unsupported portfolio execution mode")
    slots = max(max_positions - open_positions, 0)
    if threshold is None or slots == 0 or available_cash <= 0:
        return result
    selected = result.loc[result["probability"].ge(threshold)].head(1).copy()
    if selected.empty:
        return result
    total_capital = available_cash if account_capital_cny is None else account_capital_cny
    budget = min(available_cash, total_capital / max_positions)
    for rank, (index, row) in enumerate(selected.iterrows(), start=1):
        price = pd.to_numeric(pd.Series([row[reference_price_column]]), errors="coerce").iloc[0]
        if not np.isfinite(price) or price <= 0:
            continue
        shares, buy_cost = _board_lot_order(budget, float(price), costs)
        if shares <= 0:
            continue
        result.at[index, "is_actionable"] = True
        result.at[index, "action_rank"] = rank
        result.at[index, "suggested_amount_cny"] = buy_cost
        result.at[index, "suggested_shares"] = int(shares)
    return result


def _board_lot_order(budget: float, price: float, costs: ExecutionCosts) -> tuple[float, float]:
    shares = int(budget // (price * 100.0)) * 100
    while shares > 0:
        gross = shares * price
        cost = gross + max(gross * costs.buy_commission_rate, costs.min_commission_cny)
        cost += gross * costs.transfer_fee_rate
        if cost <= budget + 1e-8:
            return float(shares), float(cost)
        shares -= 100
    return 0.0, 0.0


def _sell_proceeds(shares: float, price: float, costs: ExecutionCosts) -> float:
    gross = shares * price
    commission = max(gross * costs.sell_commission_rate, costs.min_commission_cny)
    taxes = gross * (costs.sell_stamp_tax_rate + costs.transfer_fee_rate)
    return gross - commission - taxes


def _empty_metrics(threshold: float | None, initial_capital: float) -> PortfolioMetrics:
    return PortfolioMetrics(threshold, initial_capital, 0, 0.0, 0.0, 0.0, 1.0)
