"""Pure daily-bar labels for the frozen surge peer event study."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from typing import Any

import pandas as pd

from mystery_quant.selection.dataset_contract import price_to_cents
from mystery_quant.strategies.surge_policy import (
    SCENARIOS,
    Revision,
    SurgeLabelContract,
    board_thresholds,
    buy_quantity,
    cents,
    impacted_price,
    literal_impacted_price,
    net_trade,
    suspension_at_open,
)

_CANDIDATE_COLUMNS = ("signal_date", "ts_code", "rank", "signal_adj_factor")
_BAR_COLUMNS = (
    "session_date",
    "ts_code",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "up_limit",
    "down_limit",
    "adj_factor",
    "st_status",
    "suspend_status",
    "suspend_type",
    "suspend_timing",
)
_EVENT_COLUMNS = (
    "signal_date",
    "ts_code",
    "rank",
    "calculation_revision",
    "cost_scenario",
    "entry_date",
    "deadline_date",
    "entry_status",
    "exit_status",
    "exit_date",
    "exit_reason",
    "fill_kind",
    "quantity",
    "entry_price",
    "exit_price",
    "buy_cost",
    "sell_proceeds",
    "net_return",
    "intraday_order_ambiguous",
    "corporate_action_status",
    "entry_day_target_touch",
    "sellable_window_target_touch",
    "target_before_stop_proxy",
    "next_day_close_limit",
    "net_return_10bp",
    "net_return_25bp",
)


@dataclass(frozen=True)
class _Bar:
    session_date: date
    ts_code: str
    open: int | None
    high: int | None
    low: int | None
    close: int | None
    pre_close: int | None
    up_limit: int | None
    down_limit: int | None
    adj_factor: Decimal | None
    st_status: str
    suspend_status: str
    suspend_type: str | None
    suspend_timing: str | None


def _decimal(value: Any) -> Decimal | None:
    if value is None or bool(pd.isna(value)):
        return None
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result > 0 else None


def _optional_text(value: Any) -> str | None:
    return None if value is None or bool(pd.isna(value)) else str(value)


def _bar(row: Any) -> _Bar:
    return _Bar(
        session_date=row.session_date,
        ts_code=str(row.ts_code),
        open=price_to_cents(row.open),
        high=price_to_cents(row.high),
        low=price_to_cents(row.low),
        close=price_to_cents(row.close),
        pre_close=price_to_cents(row.pre_close),
        up_limit=price_to_cents(row.up_limit),
        down_limit=price_to_cents(row.down_limit),
        adj_factor=_decimal(row.adj_factor),
        st_status=str(row.st_status),
        suspend_status=str(row.suspend_status),
        suspend_type=_optional_text(row.suspend_type),
        suspend_timing=_optional_text(row.suspend_timing),
    )


def _entry_problem(bar: _Bar, revision: Revision) -> tuple[str, str] | None:
    prices = (bar.open, bar.pre_close, bar.up_limit, bar.down_limit)
    if any(value is None or value <= 0 for value in prices):
        return "entry_unknown", "entry_price_unknown"
    if bar.st_status not in ("marked", "not_marked"):
        return "entry_unknown", "st_status_unknown"
    if bar.st_status == "marked":
        return "not_bought", "st_marked"
    suspended = suspension_at_open(
        bar.suspend_status, bar.suspend_type, bar.suspend_timing, revision
    )
    if suspended is None:
        return "entry_unknown", "suspension_unknown"
    if suspended:
        return "not_bought", "entry_suspended"
    assert bar.open is not None and bar.pre_close is not None
    assert bar.up_limit is not None and bar.down_limit is not None
    if bar.open <= bar.down_limit or bar.open >= bar.up_limit:
        return "not_bought", "entry_at_limit"
    gap = Decimal(bar.open) / Decimal(bar.pre_close) - 1
    if not Decimal("-0.02") <= gap <= Decimal("0.02"):
        return "not_bought", "entry_gap_outside"
    return None


def _exit_problem(bar: _Bar, revision: Revision) -> tuple[str, str] | None:
    prices = (bar.open, bar.high, bar.low, bar.close)
    if any(value is None or value <= 0 for value in prices):
        return "exit_unknown", "exit_price_unknown"
    if bar.down_limit is None or bar.down_limit <= 0:
        return "exit_unknown", "down_limit_unknown"
    suspended = suspension_at_open(
        bar.suspend_status, bar.suspend_type, bar.suspend_timing, revision
    )
    if suspended is None:
        return "exit_unknown", "suspension_unknown"
    if suspended:
        return "exit_limit_blocked", "exit_suspended"
    if bar.suspend_status == "marked" and bar.suspend_type == "S":
        return "exit_unknown", "intraday_suspension"
    assert bar.open is not None and bar.down_limit is not None
    if bar.open <= bar.down_limit:
        return "exit_limit_blocked", "opening_down_limit"
    return None


def _touch_label(bars: Sequence[_Bar | None], target: Decimal | int) -> bool | None:
    for bar in bars:
        if bar is not None and bar.high is not None and bar.high >= target:
            return True
    if any(bar is None or bar.high is None for bar in bars):
        return None
    return False


def _event(
    signal_date: date,
    ts_code: str,
    rank: int,
    signal_factor: Decimal | None,
    days: Sequence[date],
    bars: dict[tuple[date, str], _Bar],
    scenario: int,
    contract: SurgeLabelContract,
) -> dict[str, Any]:
    entry_date = days[1] if len(days) > 1 else None
    deadline = days[4] if len(days) > 4 else None
    result: dict[str, Any] = dict.fromkeys(_EVENT_COLUMNS)
    result.update(
        signal_date=signal_date,
        ts_code=ts_code,
        rank=rank,
        calculation_revision=contract.revision,
        cost_scenario=f"{scenario}bp",
        entry_date=entry_date,
        deadline_date=deadline,
        entry_status="entry_unknown",
        exit_status="pending_label",
        intraday_order_ambiguous=False,
        corporate_action_status="unknown",
    )
    if entry_date is None:
        result["entry_status"] = "pending_label"
        return result
    entry = bars.get((entry_date, ts_code))
    if entry is None:
        result.update(exit_status="entry_unknown", exit_reason="entry_bar_missing")
        return result
    problem = _entry_problem(entry, contract.revision)
    if problem is not None:
        result.update(entry_status=problem[0], exit_status=problem[0], exit_reason=problem[1])
        return result
    assert entry.open is not None
    quantity = buy_quantity(entry.open, scenario, ts_code, contract.revision)
    if quantity == 0:
        result.update(
            entry_status="insufficient_lot_budget",
            exit_status="insufficient_lot_budget",
            exit_reason="insufficient_lot_budget",
        )
        return result
    entry_price = (
        literal_impacted_price(entry.open, scenario, "buy")
        if contract.revision == "literal"
        else impacted_price(entry.open, scenario, "buy")
    )
    target_ratio, stop_ratio, _, _ = board_thresholds(ts_code)
    target_raw = Decimal(entry_price) * (1 + target_ratio)
    stop_raw = Decimal(entry_price) * (1 - stop_ratio)
    target = target_raw if contract.revision == "literal" else cents(target_raw)
    stop = stop_raw if contract.revision == "literal" else cents(stop_raw)
    result.update(
        entry_status="bought_proxy",
        fill_kind="ohlc_proxy",
        quantity=quantity,
        entry_price=float(Decimal(entry_price) / 100),
        entry_day_target_touch=(entry.high >= target if entry.high is not None else None),
    )
    sellable = [bars.get((day, ts_code)) for day in days[2:5]]
    result["sellable_window_target_touch"] = (
        _touch_label(sellable, target) if len(sellable) == 3 else None
    )
    if len(days) > 2:
        second = bars.get((days[2], ts_code))
        if second is not None and second.close is not None and second.up_limit is not None:
            result["next_day_close_limit"] = second.close >= second.up_limit

    exit_bar: _Bar | None = None
    exit_price: Decimal | int | None = None
    visited: list[_Bar] = []
    for index in range(2, min(len(days), 5)):
        day = days[index]
        bar = bars.get((day, ts_code))
        if bar is None:
            result.update(exit_status="exit_unknown", exit_reason="exit_bar_missing")
            break
        visited.append(bar)
        problem = _exit_problem(bar, contract.revision)
        if problem is not None:
            result.update(exit_status=problem[0], exit_reason=problem[1])
            break
        assert bar.open is not None and bar.high is not None and bar.low is not None
        assert bar.close is not None and bar.down_limit is not None
        result["intraday_order_ambiguous"] = bool(
            stop < bar.open < target and bar.low <= stop and bar.high >= target
        )
        base: Decimal | int
        if bar.open <= stop:
            reason, base = "stop_gap", bar.open
        elif bar.open >= target:
            reason, base = "target_gap", bar.open
        elif bar.low <= stop:
            reason, base = "stop_touch", stop
        elif bar.high >= target:
            reason, base = "target_touch", target
        elif index == 4:
            if bar.close <= bar.down_limit:
                result.update(exit_status="exit_limit_blocked", exit_reason="d4_close_down_limit")
                break
            reason, base = "d4_close", bar.close
        else:
            continue
        exit_bar = bar
        exit_price = (
            literal_impacted_price(base, scenario, "sell")
            if contract.revision == "literal"
            else impacted_price(cents(Decimal(base)), scenario, "sell")
        )
        result.update(exit_status="resolved_proxy", exit_date=day, exit_reason=reason)
        break
    if exit_bar is None and result["exit_status"] == "pending_label" and len(days) >= 5:
        result.update(exit_status="right_censored", exit_reason="no_resolved_exit")

    factor_start = signal_factor if contract.revision == "literal" else entry.adj_factor
    factor_bars = (
        [entry, *[bars.get((day, ts_code)) for day in days[2:5]]]
        if contract.revision == "literal"
        else [entry, *visited]
    )
    factors = [bar.adj_factor if bar is not None else None for bar in factor_bars]
    if factor_start is None or any(factor is None for factor in factors):
        result["corporate_action_status"] = "unknown"
    elif any(factor != factor_start for factor in factors):
        result["corporate_action_status"] = "changed"
    else:
        result["corporate_action_status"] = "unchanged"
    if (
        result["corporate_action_status"] != "unchanged"
        and result["exit_status"] == "resolved_proxy"
    ):
        result.update(exit_status="corporate_action_unknown", exit_reason="factor_unresolved")
        for label in (
            "entry_day_target_touch",
            "sellable_window_target_touch",
            "target_before_stop_proxy",
            "next_day_close_limit",
        ):
            result[label] = None
        return result
    if exit_bar is None or exit_price is None:
        return result
    buy_cost, proceeds, net = net_trade(entry_price, exit_price, quantity, contract.revision)
    result.update(
        exit_price=float(Decimal(exit_price) / 100),
        buy_cost=float(Decimal(buy_cost) / 100),
        sell_proceeds=float(Decimal(proceeds) / 100),
        net_return=net,
        target_before_stop_proxy=result["exit_reason"] in ("target_gap", "target_touch"),
    )
    result[f"net_return_{scenario}bp"] = net
    return result


def build_surge_labels(
    frozen_candidates: pd.DataFrame,
    forward_bars: pd.DataFrame,
    calendar: Sequence[date],
    contract: SurgeLabelContract,
) -> pd.DataFrame:
    """Build one event per frozen signal and cost scenario from supplied daily bars.

    Args:
        frozen_candidates: Unique signal/date/code/rank rows with T adjustment factor.
        forward_bars: Daily price and explicit ST/suspension evidence by natural key.
        calendar: Observed market sessions, strictly ordered and unique.
        contract: Literal or engineering-revision calculation identity.

    Returns:
        Fixed-column scenario event frame; unresolved returns remain null.
    """
    if not set(_CANDIDATE_COLUMNS).issubset(frozen_candidates.columns):
        raise ValueError("frozen candidate columns are incomplete")
    if not set(_BAR_COLUMNS).issubset(forward_bars.columns):
        raise ValueError("forward bar columns are incomplete")
    if any(left >= right for left, right in pairwise(calendar)):
        raise ValueError("calendar must be strictly increasing")
    candidates = frozen_candidates.copy()
    candidates["signal_date"] = pd.to_datetime(candidates["signal_date"]).dt.date
    source = forward_bars.copy()
    source["session_date"] = pd.to_datetime(source["session_date"]).dt.date
    if candidates.duplicated(["signal_date", "ts_code"]).any():
        raise ValueError("duplicate frozen candidate")
    if source.duplicated(["session_date", "ts_code"]).any():
        raise ValueError("duplicate forward bar")
    bars = {
        (bar.session_date, bar.ts_code): bar
        for bar in (_bar(row) for row in source.itertuples(index=False))
    }
    positions = {day: index for index, day in enumerate(calendar)}
    results: list[dict[str, Any]] = []
    ordered = candidates.sort_values(["signal_date", "rank", "ts_code"])
    for row in ordered.itertuples(index=False):
        signal_date = pd.Timestamp(str(row.signal_date)).date()
        if signal_date not in positions:
            raise ValueError("signal is absent from observed market calendar")
        days = calendar[positions[signal_date] : positions[signal_date] + 5]
        for scenario in SCENARIOS:
            results.append(
                _event(
                    signal_date,
                    str(row.ts_code),
                    int(str(row.rank)),
                    _decimal(row.signal_adj_factor),
                    days,
                    bars,
                    scenario,
                    contract,
                )
            )
    return pd.DataFrame(results, columns=list(_EVENT_COLUMNS))
