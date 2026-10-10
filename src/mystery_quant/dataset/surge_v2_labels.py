"""Independent fee-inclusive events and separately timed sellable-window labels."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from datetime import date
from decimal import Decimal
from typing import Any

from mystery_quant.backtest.surge_v2_account import run_surge_v2_account
from mystery_quant.strategies.surge_v2_factor_policy import (
    STRICT_FACTOR_POLICY,
    factor_window_known,
)
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2AccountLimits,
    SurgeV2BarEvent,
    SurgeV2Intent,
    SurgeV2Session,
)


def replay_surge_v2_event(
    calendar: tuple[date, ...],
    intent: SurgeV2Intent,
    sessions: Iterable[SurgeV2Session],
    *,
    cost_bp: int,
    budget_cents: int = 1000000,
    risk_budget_cents: int | None = None,
    intraday_order: str = "stop_first",
    factor_policy: str = STRICT_FACTOR_POLICY,
) -> dict[str, Any]:
    """Replay an independent event and observe the original D2-D4 window after exit.

    Args:
        calendar: Market calendar truncated to this observation segment.
        intent: Signal-date frozen stop and target.
        sessions: Opening/bar stream beginning at D1, at most the segment cutoff.
        cost_bp: Frozen impact scenario.
        budget_cents: Independent inclusive buy budget; controls use the strategy budget.
        risk_budget_cents: Optional control's strategy-account planned risk cap.
        intraday_order: Fixed main or sensitivity order; never used for selection.
        factor_policy: Explicit factor evidence policy, shared with account execution.

    Returns:
        Explicit entry/exit states, cash flows, labels and each label's known date.
    """
    if budget_cents <= 0:
        raise ValueError("independent event budget must be positive")
    if intent.signal_date not in calendar:
        raise ValueError("signal is outside the event calendar")
    index = calendar.index(intent.signal_date)
    base: dict[str, Any] = {
        "signal_date": intent.signal_date,
        "event_key": f"{intent.signal_date}|{intent.ts_code}|{intent.stop_policy}|{cost_bp}",
        "ts_code": intent.ts_code,
        "stop_policy": intent.stop_policy,
        "cost_scenario": cost_bp,
        "budget_cents": budget_cents,
        "status": "pending",
        "entry_status": "pending",
        "exit_status": "pending",
        "entry_date": None,
        "exit_date": None,
        "quantity": None,
        "buy_cash_cents": None,
        "exit_cash_cents": None,
        "net_return": None,
        "net_return_known_date": None,
        "intraday_order_ambiguous": False,
        "intraday_order": intraday_order,
        "fee_basis": "fixed_research_assumption",
        "evidence_basis": "daily_proxy_assumption",
        "factor_policy": factor_policy,
        "factor_anchor": str(intent.signal_adj_factor)
        if intent.signal_adj_factor is not None
        else None,
        "entry_day_target_touch": None,
        "entry_day_target_touch_known_date": None,
        "sellable_window_target_touch": None,
        "sellable_window_target_touch_known_date": None,
        "target_before_stop_proxy": None,
        "target_before_stop_proxy_known_date": None,
        "next_day_close_limit": None,
        "next_day_close_limit_known_date": None,
    }
    if index + 1 >= len(calendar):
        return base
    d1 = calendar[index + 1]
    d4 = calendar[index + 4] if index + 4 < len(calendar) else None
    window: dict[date, SurgeV2BarEvent | None] = {}
    last_state: dict[str, Any] = {}
    all_days = calendar[index + 1 :]

    def observe() -> Iterator[SurgeV2Session]:
        for session in sessions:
            if session.session_date not in all_days:
                raise ValueError("event stream lies outside its market window")
            if calendar.index(session.session_date) <= index + 4:
                window[session.session_date] = session.bars.get(intent.ts_code)
            yield session
            # 已退出仍观察 D4；未买入不生成触价标签，记录拒绝后即可停止。
            if last_state.get("orders"):
                buys = [order for order in last_state["orders"] if order["side"] == "buy"]
                if buys and buys[0]["status"] != "eligible":
                    break
                if (
                    not last_state.get("positions")
                    and d4 is not None
                    and session.session_date >= d4
                ):
                    break

    def capture(state: dict[str, Any]) -> None:
        last_state.clear()
        last_state.update(state)

    limits = SurgeV2AccountLimits(
        budget_cents, 1, 1, Decimal(1), Decimal(1), Decimal(1), Decimal(1)
    )
    result = run_surge_v2_account(
        calendar,
        (intent,),
        observe(),
        limits=limits,
        cost_bp=cost_bp,
        segment_id="independent_event",
        intraday_order=intraday_order,
        checkpoint=capture,
        entry_risk_budget_cents=risk_budget_cents,
        factor_policy=factor_policy,
    )
    orders = [order for order in result.state.orders if order["side"] == "buy"]
    if not orders:
        return base
    buy_order = orders[0]
    if buy_order["status"] != "eligible":
        status = (
            "entry_unknown"
            if buy_order["status"] == "unknown"
            else (
                "insufficient_lot_budget"
                if buy_order["reason"] == "insufficient_lot_budget"
                else "not_bought"
            )
        )
        base.update(status=status, entry_status=status, reason=buy_order["reason"])
        return base
    position = (
        result.state.trades[0] if result.state.trades else result.state.positions[intent.ts_code]
    )
    base.update(
        {
            name: position.get(name)
            for name in (
                "entry_date",
                "exit_date",
                "quantity",
                "buy_cash_cents",
                "exit_cash_cents",
                "entry_price_cents",
                "exit_price_cents",
                "target_cents",
                "stop_cents",
                "net_return",
                "exit_reason",
                "intraday_order_ambiguous",
                "status",
                "factor_evidence_status",
            )
        }
    )
    base["entry_status"] = "bought_proxy"
    base["exit_status"] = base["status"]
    if base["status"] == "resolved_proxy":
        actual_exit = date.fromisoformat(position["exit_date"])
        # D4 未成熟时不提供可用于训练的政策净收益，即使已提前退出。
        base["net_return_known_date"] = max(d4, actual_exit) if d4 is not None else None
        if d4 is None:
            base["net_return"] = None
        base["target_before_stop_proxy"] = position["exit_reason"] in ("target_gap", "target_touch")
        base["target_before_stop_proxy_known_date"] = actual_exit
    target = position["target_cents"]
    entry_bar = window.get(d1)
    observation_days = calendar[index + 1 : index + 5]
    factor_known = dict(
        zip(
            observation_days,
            factor_window_known(
                intent.signal_adj_factor,
                [window.get(day) for day in observation_days],
                factor_policy,
            ),
            strict=True,
        )
    )
    baseline = factor_known.get(d1, False)
    if baseline and entry_bar is not None and entry_bar.has_valid_prices:
        assert entry_bar.high_cents is not None
        base["entry_day_target_touch"] = entry_bar.high_cents >= target
        base["entry_day_target_touch_known_date"] = d1
    observations = []
    for day in calendar[index + 2 : index + 5]:
        bar = window.get(day)
        known = (
            baseline
            and bar is not None
            and bar.has_valid_prices
            and bar.execution_status == "clear"
            and factor_known.get(day, False)
        )
        observations.append(
            (
                day,
                bar.high_cents >= target
                if known and bar is not None and bar.high_cents is not None
                else None,
            )
        )
    hits = [day for day, touch in observations if touch is True]
    if hits:
        base["sellable_window_target_touch"] = True
        base["sellable_window_target_touch_known_date"] = hits[0]
    elif len(observations) == 3 and all(touch is False for _, touch in observations):
        base["sellable_window_target_touch"] = False
        base["sellable_window_target_touch_known_date"] = d4
    d2 = calendar[index + 2] if index + 2 < len(calendar) else None
    next_bar = window.get(d2) if d2 is not None else None
    if (
        baseline
        and next_bar is not None
        and next_bar.has_valid_prices
        and d2 is not None
        and factor_known.get(d2, False)
        and next_bar.up_limit_cents is not None
    ):
        assert next_bar.close_cents is not None
        base["next_day_close_limit"] = next_bar.close_cents >= next_bar.up_limit_cents
        base["next_day_close_limit_known_date"] = d2
    base["event_key"] = f"{intent.signal_date}|{intent.ts_code}|{intent.stop_policy}|{cost_bp}"
    return base
