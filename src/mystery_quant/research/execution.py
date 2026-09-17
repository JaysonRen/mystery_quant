"""Conservative fixed-horizon execution proxies for short-holding events."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from mystery_quant.research.short_holding import (
    _normalize_keys,
    _require_columns,
    evaluate_open_to_close,
)


def evaluate_short_holding(
    candidates: pd.DataFrame,
    prices: pd.DataFrame,
    holding_days: int = 2,
    cost_rate: float = 0.003,
    entry_premium: float = 0.0,
    trading_dates: pd.DatetimeIndex | None = None,
) -> pd.DataFrame:
    """Evaluate execution proxies with explicit suspension coverage and adjustment.

    Args:
        candidates: Fixed signal_date/security/rank observations; ranks never refill.
        prices: Daily prices plus adj_factor, up_limit, down_limit and nullable
            is_full_day_suspended. False requires confirmed event-source coverage;
            absent event rows alone must not be interpreted as False.
        holding_days: Sessions after the entry session, from one to three.
        cost_rate: Approximate total friction; each side uses cost_rate/3 fees and
            cost_rate/6 slippage, matching the fixed research sensitivity recipe.
        entry_premium: Additional purchase-price premium over the opening quote.
        trading_dates: Optional explicit market calendar retained despite missing prices.

    Returns:
        Event rows with scheduled dates, status, adjusted book return and completed
        net return. Missing execution evidence stays unknown, and blocked events
        remain in the output without deferred exits. No portfolio is simulated.

    Raises:
        ValueError: Invalid parameters, required keys or duplicate price keys.
    """
    if not math.isfinite(entry_premium) or entry_premium < 0:
        raise ValueError("entry_premium must be finite and nonnegative")
    out = evaluate_open_to_close(candidates, prices, holding_days, cost_rate, trading_dates)
    _require_columns(prices, {"trade_date", "ts_code"})
    fields = ["adj_factor", "up_limit", "down_limit", "is_full_day_suspended"]
    data = _normalize_keys(prices.reindex(columns=["trade_date", "ts_code", *fields]), "trade_date")
    for prefix, date_column in (("buy", "buy_date"), ("exit", "exit_date")):
        values = data.rename(
            columns={"trade_date": date_column, **{field: f"{prefix}_{field}" for field in fields}}
        )
        out = out.merge(values, on=["ts_code", date_column], how="left", validate="many_to_one")
        for field in fields[:-1]:
            column = f"{prefix}_{field}"
            out[column] = pd.to_numeric(out[column], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
        column = f"{prefix}_is_full_day_suspended"
        out[column] = (
            out[column]
            .astype("string")
            .str.lower()
            .map(
                {
                    "true": True,
                    "false": False,
                    "1": True,
                    "0": False,
                    "1.0": True,
                    "0.0": False,
                }
            )
            .astype("boolean")
        )
    buy_suspended = out["buy_is_full_day_suspended"]
    exit_suspended = out["exit_is_full_day_suspended"]
    buy_known = (out["buy_open"] > 0) & (out["buy_up_limit"] > 0) & buy_suspended.notna()
    buy_blocked = buy_suspended.fillna(False) | (
        (out["buy_open"] > 0)
        & (out["buy_up_limit"] > 0)
        & (out["buy_open"] * (1 + entry_premium) >= out["buy_up_limit"])
    )
    bought = buy_known & ~buy_blocked
    exit_blocked = exit_suspended.fillna(False) | (
        (out["exit_close"] > 0)
        & (out["exit_down_limit"] > 0)
        & (out["exit_close"] <= out["exit_down_limit"])
    )
    exit_known = (out["exit_close"] > 0) & (out["exit_down_limit"] > 0) & exit_suspended.notna()
    comparable = (
        (out["buy_open"] > 0)
        & (out["exit_close"] > 0)
        & (out["buy_adj_factor"] > 0)
        & (out["exit_adj_factor"] > 0)
    )
    ratio = (
        (
            out["exit_close"]
            * out["exit_adj_factor"]
            / (out["buy_open"] * (1 + entry_premium) * out["buy_adj_factor"])
        )
        .where(comparable)
        .replace([np.inf, -np.inf], np.nan)
    )
    net = net_after_costs(ratio, cost_rate)
    out["status"] = "unknown_entry"
    out.loc[buy_blocked, "status"] = "not_bought"
    out.loc[bought, "status"] = "unknown_exit"
    out.loc[bought & exit_known & net.notna(), "status"] = "completed"
    out.loc[bought & exit_blocked, "status"] = "exit_blocked"
    out["is_bought"] = bought
    out["gross_return"] = (ratio - 1).where(bought)
    out["book_net_return"] = net.where(bought)
    out["net_return"] = net.where(out["status"].eq("completed"))
    out["is_win"] = (out["net_return"] > 0).astype("boolean").where(out["net_return"].notna())
    return out


def net_after_costs(ratio: pd.Series, cost_rate: float) -> pd.Series:
    """Apply the fixed per-side fee/slippage recipe to adjusted gross price ratios.

    Args:
        ratio: Exit-adjusted value divided by entry-adjusted value.
        cost_rate: Approximate total friction, finite and in [0, 1).

    Returns:
        Net return proxy with unknown ratios preserved.
    """
    if not math.isfinite(cost_rate) or not 0 <= cost_rate < 1:
        raise ValueError("cost_rate must be finite and in [0, 1)")
    fee, slippage = cost_rate / 3, cost_rate / 6
    return ratio * (1 - slippage) * (1 - fee) / ((1 + slippage) * (1 + fee)) - 1
