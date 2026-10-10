"""Independent daily-bar account executor with frozen overnight cash budgets."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

import pandas as pd

from mystery_quant.strategies.surge_v2_factor_policy import (
    PRECISION_FACTOR_POLICY,
    STRICT_FACTOR_POLICY,
    assess_factor_evidence,
    validate_factor_policy,
)
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2AccountLimits,
    SurgeV2BarEvent,
    SurgeV2Intent,
    SurgeV2OpenEvent,
    SurgeV2Session,
    cash_flow,
    check_v2_open,
    effective_price,
    maximum_quantity,
    round_cents,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


@dataclass
class SurgeV2AccountState:
    """Complete checkpoint state; all records use JSON-compatible primitive values."""

    identity: str
    cash_cents: int
    prior_nav_cents: int | None
    peak_cents: int
    next_calendar_index: int = 0
    paused: bool = False
    corporate_cash_unknown: bool = False
    overnight_budget_cents: int = 0
    positions: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: list[dict[str, Any]] = field(default_factory=list)
    fills: list[dict[str, Any]] = field(default_factory=list)
    cash_ledger: list[dict[str, Any]] = field(default_factory=list)
    position_history: list[dict[str, Any]] = field(default_factory=list)
    daily_nav: list[dict[str, Any]] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    corporate_obligations: list[dict[str, Any]] = field(default_factory=list)
    factor_policy: str = STRICT_FACTOR_POLICY

    def to_dict(self) -> dict[str, Any]:
        """Return a deep checkpoint copy including all cash and pending obligations."""
        value = asdict(self)
        value["state_sha256"] = hashlib.sha256(
            json.dumps(value, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SurgeV2AccountState:
        """Restore and validate a serialized state before a resumed replay."""
        payload = {key: item for key, item in value.items() if key != "state_sha256"}
        checksum = hashlib.sha256(
            json.dumps(payload, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        if value.get("state_sha256") != checksum:
            raise ValueError("checkpoint state content identity differs")
        result = cls(**payload)
        validate_factor_policy(result.factor_policy)
        for row in [*result.positions.values(), *result.trades, *result.position_history]:
            if row.get("factor_policy", STRICT_FACTOR_POLICY) != result.factor_policy:
                raise ValueError("checkpoint trade factor policy differs")
            if result.factor_policy == PRECISION_FACTOR_POLICY and "factor_anchor" not in row:
                raise ValueError("checkpoint precision factor anchor missing")
        if result.cash_cents < 0 or result.next_calendar_index < 0:
            raise ValueError("invalid account checkpoint cash or calendar index")
        # 流水守恒校验不依赖 checkpoint 自称的余额。
        if result.cash_ledger and result.cash_ledger[-1]["cash_after_cents"] != result.cash_cents:
            raise ValueError("checkpoint cash differs from ledger")
        for previous, current in zip(result.cash_ledger, result.cash_ledger[1:], strict=False):
            if previous["cash_after_cents"] != current["cash_before_cents"]:
                raise ValueError("checkpoint ledger is discontinuous")
        for row in result.cash_ledger:
            if row["cash_before_cents"] + row["delta_cents"] != row["cash_after_cents"]:
                raise ValueError("checkpoint ledger cash flow differs")
        return result


@dataclass(frozen=True)
class SurgeV2AccountResult:
    """Cash replay state and separate order, cash, position, NAV and trade tables."""

    state: SurgeV2AccountState

    def tables(self) -> dict[str, pd.DataFrame]:
        """Return independent output frames without modifying replay state."""
        return {
            name: pd.DataFrame(getattr(self.state, name))
            for name in (
                "orders",
                "fills",
                "cash_ledger",
                "position_history",
                "daily_nav",
                "trades",
                "corporate_obligations",
            )
        }


def _identity(
    calendar: tuple[date, ...],
    intents: tuple[SurgeV2Intent, ...],
    limits: SurgeV2AccountLimits,
    cost_bp: int,
    segment_id: str,
    intraday_order: str,
    factor_policy: str,
) -> str:
    value = {
        "calendar": calendar,
        "intents": [asdict(intent) for intent in intents],
        "limits": asdict(limits),
        "cost_bp": cost_bp,
        "segment_id": segment_id,
        "intraday_order": intraday_order,
        "factor_policy": factor_policy,
    }
    return hashlib.sha256(
        json.dumps(value, default=str, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()


def _open_exit(
    position: dict[str, Any], opened: SurgeV2OpenEvent | None, age: int
) -> tuple[int | None, str, str]:
    if age <= 1:
        return None, "", ""
    status, reason = check_v2_open(opened, "sell")
    if status != "eligible":
        return None, "exit_unknown" if status == "unknown" else "exit_blocked", reason
    assert opened is not None and opened.event.open_cents is not None
    price = opened.event.open_cents
    if position["pending_exit"]:
        return price, "resolved_proxy", "delayed_open"
    if price <= position["stop_cents"]:
        return price, "resolved_proxy", "stop_gap"
    if price >= position["target_cents"]:
        return price, "resolved_proxy", "target_gap"
    return None, "", ""


def _bar_exit(
    position: dict[str, Any], bar: SurgeV2BarEvent | None, age: int, intraday_order: str
) -> tuple[int | None, str, str, bool]:
    if age <= 1 or age > 4:
        return None, "", "", False
    if bar is None or not bar.has_valid_prices:
        return None, "exit_unknown", "daily_bar_unknown", False
    if bar.execution_status != "clear":
        state = "exit_blocked" if bar.execution_status == "blocked" else "exit_unknown"
        return None, state, "intraday_execution_" + bar.execution_status, False
    assert bar.low_cents is not None and bar.high_cents is not None
    target_hit = bar.high_cents >= position["target_cents"]
    stop_hit = bar.low_cents <= position["stop_cents"]
    ambiguous = target_hit and stop_hit
    price, reason = None, ""
    if stop_hit and (not target_hit or intraday_order == "stop_first"):
        price, reason = position["stop_cents"], "stop_touch"
    elif target_hit:
        price, reason = position["target_cents"], "target_touch"
    elif age >= 4:
        price, reason = bar.close_cents, "time_d4_close"
    if price is None:
        return None, "", "", ambiguous
    if bar.down_limit_cents is None:
        return None, "exit_unknown", "down_limit_unknown", ambiguous
    if price <= bar.down_limit_cents:
        return None, "exit_blocked", "sell_at_or_below_down_limit", ambiguous
    return price, "resolved_proxy", reason, ambiguous


def _factor_unknown(position: dict[str, Any], bar: SurgeV2BarEvent | None) -> bool:
    policy = str(position.get("factor_policy", STRICT_FACTOR_POLICY))
    value = (
        position.get("factor_anchor")
        if policy == PRECISION_FACTOR_POLICY
        else position["last_factor"]
    )
    anchor = Decimal(str(value)) if value is not None else None
    return assess_factor_evidence(anchor, bar, policy) == "unknown"


def _record_cash(
    state: SurgeV2AccountState, delta: int, day: date, trade_id: str, phase: str, scenario: int
) -> None:
    before = state.cash_cents
    state.cash_cents += delta
    if state.cash_cents < 0:
        raise ValueError("account cash conservation failed")
    state.cash_ledger.append(
        {
            "trade_date": day.isoformat(),
            "trade_id": trade_id,
            "phase": phase,
            "cost_scenario": scenario,
            "cash_before_cents": before,
            "delta_cents": delta,
            "cash_after_cents": state.cash_cents,
        }
    )


def _sell(
    state: SurgeV2AccountState,
    code: str,
    price: int,
    day: date,
    status: str,
    reason: str,
    phase: str,
    cost_bp: int,
) -> dict[str, Any]:
    position = state.positions.pop(code)
    effective = effective_price(price, cost_bp, "sell")
    proceeds, fees = cash_flow(effective, position["quantity"], "sell")
    trade_id = position["trade_id"]
    _record_cash(state, proceeds, day, trade_id, phase, cost_bp)
    state.fills.append(
        {
            "trade_id": trade_id,
            "order_id": trade_id + "-sell",
            "recipe_id": position["recipe_id"],
            "segment_id": position["segment_id"],
            "trade_date": day.isoformat(),
            "ts_code": code,
            "side": "sell",
            "quantity": position["quantity"],
            "effective_price_cents": effective,
            "base_price_cents": price,
            "cost_scenario": cost_bp,
            "phase": phase,
            **fees,
        }
    )
    state.orders.append(
        {
            "order_id": trade_id + "-sell",
            "trade_id": trade_id,
            "trade_date": day.isoformat(),
            "ts_code": code,
            "side": "sell",
            "status": status,
            "reason": reason,
            "phase": phase,
        }
    )
    position.update(
        {
            "exit_date": day.isoformat(),
            "exit_cash_cents": proceeds,
            "exit_price_cents": effective,
            "status": status,
            "exit_reason": reason,
            "net_return": proceeds / position["buy_cash_cents"] - 1,
        }
    )
    state.trades.append(position)
    return position


def run_surge_v2_account(
    calendar: tuple[date, ...],
    intents: tuple[SurgeV2Intent, ...],
    sessions: Iterable[SurgeV2Session],
    *,
    limits: SurgeV2AccountLimits,
    cost_bp: int,
    segment_id: str,
    intraday_order: str = "stop_first",
    state: SurgeV2AccountState | None = None,
    progress: ProgressCallback | None = None,
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
    entry_risk_budget_cents: int | None = None,
    factor_policy: str = STRICT_FACTOR_POLICY,
) -> SurgeV2AccountResult:
    """Replay opening decisions then bars, preserving unresolved positions and cash.

    Args:
        calendar: Full observed sessions, including history required to locate D1.
        intents: Frozen Top5 intentions for one recipe, within the account segment.
        sessions: Ordered segment sessions; resumed streams start at the saved index.
        limits: Explicit v2 position, cash and risk limits.
        cost_bp: Frozen 10bp or 25bp price-impact scenario.
        segment_id: Identity of this independently funded account segment.
        intraday_order: Main stop_first, or fixed target_first sensitivity.
        state: Optional complete state from a content-verified checkpoint.
        progress: Optional daily completion callback.
        checkpoint: Optional callable receiving complete state after each session.
        entry_risk_budget_cents: Exact risk cap for independent matched control events.
        factor_policy: Explicit execution policy; strict is the historical default.

    Returns:
        All orders, fills and cash records, with unresolved terminal positions retained.
    """
    validate_factor_policy(factor_policy)
    if cost_bp not in (10, 25) or intraday_order not in ("stop_first", "target_first"):
        raise ValueError("invalid frozen account scenario")
    if tuple(sorted(set(calendar))) != calendar:
        raise ValueError("account calendar must be unique and ordered")
    if entry_risk_budget_cents is not None and entry_risk_budget_cents < 0:
        raise ValueError("negative entry risk budget")
    identity = _identity(
        calendar,
        intents,
        limits,
        cost_bp,
        segment_id,
        intraday_order + str(entry_risk_budget_cents),
        factor_policy,
    )
    if state is None:
        state = SurgeV2AccountState(
            identity,
            limits.initial_cash_cents,
            limits.initial_cash_cents,
            limits.initial_cash_cents,
            factor_policy=factor_policy,
        )
    elif state.identity != identity or state.factor_policy != factor_policy:
        raise ValueError("account checkpoint identity differs")
    index = {day: i for i, day in enumerate(calendar)}
    queues: dict[date, list[SurgeV2Intent]] = {}
    recipe_ids = {intent.recipe_id for intent in intents}
    if len(recipe_ids) > 1:
        raise ValueError("one account may consume only one recipe")
    unique: set[tuple[date, str]] = set()
    for intent in intents:
        key = intent.signal_date, intent.ts_code
        if key in unique or intent.signal_date not in index or intent.rank > 5:
            raise ValueError("account intentions must be unique frozen Top5")
        unique.add(key)
        next_index = index[intent.signal_date] + 1
        if next_index < len(calendar):
            queues.setdefault(calendar[next_index], []).append(intent)
    for queue in queues.values():
        queue.sort(key=lambda intent: (intent.rank, intent.ts_code))
        if len({intent.rank for intent in queue}) != len(queue):
            raise ValueError("frozen queue ranks must be unique")
    for session in sessions:
        day = session.session_date
        if day not in index or index[day] < state.next_calendar_index:
            raise ValueError("replay sessions must advance without duplicates")
        if state.daily_nav and index[day] != state.next_calendar_index:
            raise ValueError("replay cannot skip a market session")
        for code, event in session.opens.items():
            if event.event.session_date != day or event.event.ts_code != code:
                raise ValueError("opening event session identity differs")
        for code, daily_bar in session.bars.items():
            if daily_bar.session_date != day or daily_bar.ts_code != code:
                raise ValueError("bar session identity differs")
        # 即使先卖后买，预算在处理任何当天卖出前冻结。
        overnight = state.cash_cents
        state.overnight_budget_cents = overnight
        prior_marks = {code: pos["last_mark_cents"] for code, pos in state.positions.items()}
        sold_today: list[dict[str, Any]] = []
        opening_problem: set[str] = set()
        for code in list(state.positions):
            position = state.positions[code]
            age = index[day] - position["signal_index"]
            if position["corporate_action_unknown"]:
                position["status"] = "corporate_action_unknown"
                continue
            price, status, reason = _open_exit(position, session.opens.get(code), age)
            if price is not None:
                sold_today.append(_sell(state, code, price, day, status, reason, "open", cost_bp))
            elif status:
                opening_problem.add(code)
                position["status"], position["last_exit_problem"] = status, reason
                if age >= 4:
                    position["pending_exit"] = True
        for intent in queues.get(day, []):
            status, reason = check_v2_open(session.opens.get(intent.ts_code), "buy")
            budget = 0
            risk = 0
            quantity = 0
            prior_nav = state.prior_nav_cents
            exposure = sum(
                pos["quantity"] * prior_marks.get(code, 0)
                for code, pos in state.positions.items()
                if prior_marks.get(code) is not None
            )
            if intent.ts_code in state.positions:
                status, reason = "blocked", "already_held"
            elif len(state.positions) + len(state.corporate_obligations) >= limits.max_positions:
                status, reason = "blocked", "position_limit"
            elif state.paused or state.corporate_cash_unknown:
                status, reason = "blocked", "account_paused_or_equity_unknown"
            elif prior_nav is None or prior_nav <= 0:
                status, reason = "unknown", "prior_nav_unknown"
            if status == "eligible":
                assert prior_nav is not None
                budget = min(
                    overnight,
                    int(Decimal(prior_nav) * limits.single_nav_ratio),
                    int(Decimal(prior_nav) * limits.total_nav_ratio) - exposure,
                )
                risk = (
                    entry_risk_budget_cents
                    if entry_risk_budget_cents is not None
                    else int(Decimal(prior_nav) * limits.planned_risk_ratio)
                )
                opened = session.opens[intent.ts_code]
                assert opened.event.open_cents is not None
                entry = effective_price(opened.event.open_cents, cost_bp, "buy")
                stop = round_cents(Decimal(entry) * (1 - Decimal(str(intent.stop_ratio))))
                target = round_cents(Decimal(entry) * (1 + Decimal(str(intent.target_ratio))))
                quantity = maximum_quantity(intent.ts_code, entry, stop, cost_bp, budget, risk)
                if quantity == 0:
                    status, reason = "blocked", "insufficient_lot_budget"
            trade_id = (
                f"{segment_id}|{cost_bp}|{intent.recipe_id}|{intent.signal_date}|{intent.ts_code}"
            )
            state.orders.append(
                {
                    "order_id": trade_id + "-buy",
                    "trade_id": trade_id,
                    "recipe_id": intent.recipe_id,
                    "segment_id": segment_id,
                    "cost_scenario": cost_bp,
                    "trade_date": day.isoformat(),
                    "signal_date": intent.signal_date.isoformat(),
                    "ts_code": intent.ts_code,
                    "rank": intent.rank,
                    "side": "buy",
                    "status": status,
                    "reason": reason,
                    "budget_cents": budget,
                    "risk_budget_cents": risk,
                    "overnight_budget_cents": overnight,
                }
            )
            if status != "eligible":
                continue
            buy, fees = cash_flow(entry, quantity, "buy")
            overnight -= buy
            state.overnight_budget_cents = overnight
            _record_cash(state, -buy, day, trade_id, "open", cost_bp)
            state.fills.append(
                {
                    "trade_id": trade_id,
                    "order_id": trade_id + "-buy",
                    "recipe_id": intent.recipe_id,
                    "segment_id": segment_id,
                    "cost_scenario": cost_bp,
                    "trade_date": day.isoformat(),
                    "ts_code": intent.ts_code,
                    "side": "buy",
                    "quantity": quantity,
                    "effective_price_cents": entry,
                    "base_price_cents": opened.event.open_cents,
                    "phase": "open",
                    **fees,
                }
            )
            state.positions[intent.ts_code] = {
                "trade_id": trade_id,
                "recipe_id": intent.recipe_id,
                "segment_id": segment_id,
                "ts_code": intent.ts_code,
                "signal_date": intent.signal_date.isoformat(),
                "entry_date": day.isoformat(),
                "signal_index": index[intent.signal_date],
                "cost_scenario": cost_bp,
                "quantity": quantity,
                "entry_price_cents": entry,
                "stop_policy": intent.stop_policy,
                "buy_cash_cents": buy,
                "stop_cents": stop,
                "target_cents": target,
                "buy_budget_cents": budget,
                "risk_budget_cents": risk,
                "last_factor": str(intent.signal_adj_factor)
                if intent.signal_adj_factor is not None
                else None,
                "factor_policy": factor_policy,
                "factor_anchor": str(intent.signal_adj_factor)
                if intent.signal_adj_factor is not None
                else None,
                "factor_evidence_status": "unchanged",
                "last_mark_cents": entry,
                "mark_quality": "unknown",
                "pending_exit": False,
                "corporate_action_unknown": False,
                "status": "right_censored",
                "intraday_order_ambiguous": False,
                "net_return": None,
            }
            break
        for code in list(state.positions):
            position = state.positions[code]
            bar = session.bars.get(code)
            age = index[day] - position["signal_index"]
            anchor = (
                position["factor_anchor"]
                if factor_policy == PRECISION_FACTOR_POLICY
                else position["last_factor"]
            )
            position["factor_evidence_status"] = assess_factor_evidence(
                Decimal(anchor) if anchor is not None else None, bar, factor_policy
            )
            if _factor_unknown(position, bar):
                position["corporate_action_unknown"] = True
                position["status"] = "corporate_action_unknown"
            if bar is not None and bar.adj_factor is not None:
                position["last_factor"] = str(bar.adj_factor)
            if not position["corporate_action_unknown"] and code not in opening_problem:
                price, status, reason, ambiguous = _bar_exit(position, bar, age, intraday_order)
                position["intraday_order_ambiguous"] |= ambiguous
                if price is not None:
                    _sell(state, code, price, day, status, reason, "bar", cost_bp)
                    continue
                if status:
                    position["status"], position["last_exit_problem"] = status, reason
                    if age >= 4 or reason == "sell_at_or_below_down_limit":
                        position["pending_exit"] = True
            if bar is not None and bar.close_cents is not None and bar.close_cents > 0:
                position["last_mark_cents"] = bar.close_cents
                position["mark_quality"] = "current"
            else:
                position["mark_quality"] = (
                    "stale_valuation" if position["last_mark_cents"] else "unknown"
                )
            if position["corporate_action_unknown"]:
                position["mark_quality"] = "unknown"
            state.position_history.append(
                {
                    **position,
                    "trade_date": day.isoformat(),
                    "unrealized_cash_return": (
                        position["quantity"]
                        * position["last_mark_cents"]
                        / position["buy_cash_cents"]
                        - 1
                    )
                    if position["mark_quality"] == "current"
                    else None,
                }
            )
        # 开盘卖出后盘后发现权益变化：保留成交事实，但现金权益与收益不能称为已解决。
        for sold in sold_today:
            anchor = (
                sold["factor_anchor"]
                if factor_policy == PRECISION_FACTOR_POLICY
                else sold["last_factor"]
            )
            sold["factor_evidence_status"] = assess_factor_evidence(
                Decimal(anchor) if anchor is not None else None,
                session.bars.get(sold["ts_code"]),
                factor_policy,
            )
            if _factor_unknown(sold, session.bars.get(sold["ts_code"])):
                sold["corporate_action_unknown"] = True
                sold["status"], sold["net_return"] = "corporate_action_unknown", None
                state.corporate_cash_unknown = True
                obligation = {
                    **sold,
                    "trade_date": day.isoformat(),
                    "mark_quality": "unknown",
                    "reason": "unverified_open_sale_equity_obligation",
                }
                state.corporate_obligations.append(obligation)
                state.position_history.append(obligation)
        displayed = state.cash_cents + sum(
            pos["quantity"] * pos["last_mark_cents"]
            for pos in state.positions.values()
            if pos["last_mark_cents"] is not None
        )
        known = not state.corporate_cash_unknown and all(
            pos["mark_quality"] == "current" for pos in state.positions.values()
        )
        nav = displayed if known else None
        drawdown = None
        if nav is not None:
            state.peak_cents = max(state.peak_cents, nav)
            drawdown_decimal = Decimal(state.peak_cents - nav) / state.peak_cents
            drawdown = float(drawdown_decimal)
            if drawdown_decimal >= limits.drawdown_pause:
                state.paused = True
        state.prior_nav_cents = nav
        state.daily_nav.append(
            {
                "trade_date": day.isoformat(),
                "segment_id": segment_id,
                "cost_scenario": cost_bp,
                "cash_cents": state.cash_cents,
                "nav_cents": nav,
                "displayed_nav_cents": displayed,
                "peak_cents": state.peak_cents,
                "drawdown": drawdown,
                "paused": state.paused,
                "positions": len(state.positions) + len(state.corporate_obligations),
                "overnight_unspent_cents": state.overnight_budget_cents,
                "mark_quality": "current" if known else "unknown",
            }
        )
        state.next_calendar_index = index[day] + 1
        if checkpoint is not None:
            checkpoint(state.to_dict())
        if progress is not None:
            progress(
                ProgressUpdate(
                    "surge-v2-account",
                    "sessions",
                    index[day] + 1,
                    len(calendar),
                    "session",
                    day.isoformat(),
                )
            )
    return SurgeV2AccountResult(state)
