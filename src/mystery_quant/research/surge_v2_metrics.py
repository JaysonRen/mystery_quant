"""Labels and annual metrics for actual shared-account transactions."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd

from mystery_quant.backtest.surge_v2_account import SurgeV2AccountState
from mystery_quant.strategies.surge_v2_factor_policy import (
    PRECISION_FACTOR_POLICY,
    STRICT_FACTOR_POLICY,
    factor_window_known,
)
from mystery_quant.strategies.surge_v2_policy import SurgeV2Intent, SurgeV2Session


def label_surge_v2_account(
    calendar: tuple[date, ...],
    state: SurgeV2AccountState,
    intents: tuple[SurgeV2Intent, ...],
    session_at: Callable[[date, str], SurgeV2Session],
) -> pd.DataFrame:
    """Observe actual trade thresholds through D4 independently of policy exit time."""
    frozen = {(intent.signal_date, intent.ts_code): intent for intent in intents}
    ordinal = {day: index for index, day in enumerate(calendar)}
    rows: list[dict[str, Any]] = []
    trades = sorted([*state.trades, *state.positions.values()], key=lambda row: row["trade_id"])
    if len({row["trade_id"] for row in trades}) != len(trades):
        raise ValueError("duplicate actual account trade identity")
    for trade in trades:
        day = date.fromisoformat(trade["signal_date"])
        code = trade["ts_code"]
        intent = frozen[(day, code)]
        if trade.get("factor_policy", STRICT_FACTOR_POLICY) != state.factor_policy:
            raise ValueError("account label factor policy differs")
        if state.factor_policy == PRECISION_FACTOR_POLICY:
            saved_anchor = trade.get("factor_anchor")
            actual_anchor = Decimal(str(saved_anchor)) if saved_anchor is not None else None
            if "factor_anchor" not in trade or actual_anchor != intent.signal_adj_factor:
                raise ValueError("account label frozen factor anchor differs")
        index = ordinal[day]
        window_days = calendar[index + 1 : index + 5]
        bars = {value: session_at(value, code).bars.get(code) for value in window_days}
        entry = bars.get(window_days[0]) if window_days else None
        factor_known = dict(
            zip(
                window_days,
                factor_window_known(
                    intent.signal_adj_factor,
                    [bars[day] for day in window_days],
                    state.factor_policy,
                ),
                strict=True,
            )
        )
        baseline = bool(window_days) and factor_known[window_days[0]]
        row = {
            **trade,
            "signal_date": day,
            "entry_status": "bought_proxy",
            "sellable_window_target_touch": None,
            "sellable_window_target_touch_known_date": None,
            "entry_day_target_touch": None,
            "entry_day_target_touch_known_date": None,
            "target_before_stop_proxy": None,
            "target_before_stop_proxy_known_date": None,
            "next_day_close_limit": None,
            "next_day_close_limit_known_date": None,
            "net_return_known_date": None,
            "fee_basis": "fixed_research_assumption",
            "evidence_basis": "daily_proxy_assumption",
        }
        if baseline and entry is not None and entry.has_valid_prices:
            assert entry.high_cents is not None
            row["entry_day_target_touch"] = entry.high_cents >= trade["target_cents"]
            row["entry_day_target_touch_known_date"] = window_days[0]
        observations = []
        for value in window_days[1:]:
            bar = bars[value]
            known = (
                baseline
                and bar is not None
                and bar.has_valid_prices
                and bar.execution_status == "clear"
                and factor_known[value]
            )
            touch = (
                bar.high_cents >= trade["target_cents"]
                if known and bar is not None and bar.high_cents is not None
                else None
            )
            observations.append((value, touch))
        hits = [value for value, touch in observations if touch is True]
        if hits:
            row["sellable_window_target_touch"] = True
            row["sellable_window_target_touch_known_date"] = hits[0]
        elif len(observations) == 3 and all(touch is False for _, touch in observations):
            row["sellable_window_target_touch"] = False
            row["sellable_window_target_touch_known_date"] = window_days[-1]
        next_bar = bars.get(window_days[1]) if len(window_days) >= 2 else None
        if (
            baseline
            and next_bar is not None
            and next_bar.has_valid_prices
            and factor_known[window_days[1]]
            and next_bar.up_limit_cents is not None
        ):
            assert next_bar.close_cents is not None
            row["next_day_close_limit"] = next_bar.close_cents >= next_bar.up_limit_cents
            row["next_day_close_limit_known_date"] = window_days[1]
        if trade["status"] == "resolved_proxy":
            exit_date = date.fromisoformat(trade["exit_date"])
            row["target_before_stop_proxy"] = trade["exit_reason"] in ("target_gap", "target_touch")
            row["target_before_stop_proxy_known_date"] = exit_date
            if len(window_days) == 4:
                row["net_return_known_date"] = max(window_days[-1], exit_date)
            else:
                row["net_return"] = None
        rows.append(row)
    columns = [
        "trade_id",
        "recipe_id",
        "segment_id",
        "signal_date",
        "entry_date",
        "ts_code",
        "cost_scenario",
        "entry_status",
        "status",
        "stop_policy",
        "buy_budget_cents",
        "risk_budget_cents",
        "sellable_window_target_touch",
        "net_return",
    ]
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=columns)


def summarize_surge_v2_account(
    state: SurgeV2AccountState,
    labels: pd.DataFrame,
    recipe_id: str,
    segment_id: str,
    cost_bp: int,
    intraday_order: str,
    initial_cash: int,
) -> dict[str, Any]:
    """Keep actual cash/NAV, known hit denominators and every uncertainty separate."""
    nav = pd.DataFrame(state.daily_nav)
    complete = bool(
        not nav.empty and nav.nav_cents.notna().all() and not state.corporate_cash_unknown
    )
    known = labels.sellable_window_target_touch.notna()
    return {
        "recipe_id": recipe_id,
        "segment_id": segment_id,
        "cost_scenario": cost_bp,
        "intraday_order": intraday_order,
        "nav_known": complete,
        "total_return": float(nav.nav_cents.iloc[-1] / initial_cash - 1) if complete else None,
        "max_drawdown": float(nav.drawdown.max()) if complete else None,
        "sessions": len(nav),
        "cash_cents": int(state.cash_cents),
        "bought": len(labels),
        "resolved": sum(row["status"] == "resolved_proxy" for row in state.trades),
        "terminal_positions": len(state.positions) + len(state.corporate_obligations),
        "touch_known": int(known.sum()),
        "touch_unknown": int((~known).sum()),
        "touch_hits": int(labels.sellable_window_target_touch.eq(True).sum()),
        "paused": bool(state.paused),
        "research_verdict": "pending",
    }
