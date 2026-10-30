"""Frozen ranking, integer sizing, portfolio risk and overnight exit policy."""

from __future__ import annotations

import math
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from functools import lru_cache
from typing import Any, TypeGuard

import pandas as pd

from mystery_quant.selection.capital_growth_contract import (
    SLIPPAGE,
    GrowthAccountState,
    GrowthPlan,
    GrowthPosition,
    digest,
)
from mystery_quant.strategies.swing_policy import FeeSchedule, fee_breakdown


def round_money(value: Decimal) -> int:
    """Round a simulated cash amount to cents exactly once."""
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def effective_price(quote: int, side: str, scenario: str) -> int:
    """Apply one directional cent-rounded slippage, outside the fee schedule."""
    sign = 1 if side == "buy" else -1
    return int(
        (Decimal(quote) * (1 + Decimal(sign * SLIPPAGE[scenario]) / 1_000_000)).quantize(
            Decimal(1), rounding=ROUND_CEILING if sign == 1 else ROUND_FLOOR
        )
    )


@lru_cache(maxsize=8)
def _fee_schedule(commission: int, transfer: int, stamp: int) -> FeeSchedule:
    """Share immutable rate configurations without retaining individual transaction amounts."""
    return FeeSchedule(
        commission_ppm=commission,
        minimum_commission_cents=500,
        transfer_ppm=transfer,
        sell_stamp_ppm=stamp,
        impact_ppm=0,
    )


def fees(notional: int, side: str, day: date, scenario: str = "base") -> dict[str, int]:
    """Use the shared amount-based fees with explicit historical rates and zero impact."""
    schedule = _fee_schedule(
        300 if scenario == "commission3" else 100,
        20 if day < date(2022, 4, 29) else 10,
        1000 if day < date(2023, 8, 28) else 500,
    )
    if side not in ("buy", "sell"):
        raise ValueError("invalid side")
    return fee_breakdown(notional, "buy" if side == "buy" else "sell", schedule)


def cash_amount(notional: int, side: str, day: date, scenario: str) -> int:
    """Return positive buy cost or sell proceeds."""
    cost = sum(fees(notional, side, day, scenario).values())
    return notional + cost if side == "buy" else notional - cost


def valid_number(value: Any) -> TypeGuard[int | float | Decimal]:
    """Check a numeric estimate without treating missing values as zero."""
    return value is not None and pd.notna(value) and math.isfinite(float(value))


def stop_distance(atr_ratio: float) -> float:
    """Freeze the initial ATR loss distance."""
    return min(0.12, max(0.05, 2.5 * atr_ratio))


def quantity_for_budget(
    code: str,
    price: int,
    nav: int,
    cash: int,
    risk: int,
    distance: float,
    day: date,
    scenario: str = "base",
    maximum: int | None = None,
) -> int:
    """Find maximum legal quantity satisfying cash, notional and planned-loss limits."""
    if min(price, nav, cash, risk) <= 0:
        return 0
    step, minimum = (1, 200) if code.startswith("68") else (100, 100)
    upper = min(cash // price, nav // (4 * price))
    if maximum is not None:
        upper = min(upper, maximum)
    stop = int((Decimal(price) * (1 - Decimal(str(distance)))).to_integral_value(ROUND_FLOOR))
    sell = effective_price(stop, "sell", scenario)

    def allowed(q: int) -> bool:
        buy = cash_amount(q * price, "buy", day, scenario)
        loss = buy - cash_amount(q * sell, "sell", day, scenario)
        return buy <= cash and loss <= min(nav // 100, risk)

    lo, hi = 0, upper // step
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if allowed(mid * step):
            lo = mid
        else:
            hi = mid - 1
    quantity = lo * step
    return quantity if quantity >= minimum else 0


def roundtrip_cost(q: int, close: int, day: date, scenario: str) -> float:
    """Estimate reference costs using both slipped endpoints and actual amount fees."""
    if q <= 0 or close <= 0:
        return math.nan
    buy = cash_amount(q * effective_price(close, "buy", scenario), "buy", day, scenario)
    sell = cash_amount(q * effective_price(close, "sell", scenario), "sell", day, scenario)
    return (buy - sell) / (q * close)


def reference_quantities(frame: pd.DataFrame, nav: int, day: date, scenario: str) -> pd.DataFrame:
    """Size the common dated quotes independently of model forecasts or actual account cash."""
    rows = []
    for code, quote, atr, eligible in zip(
        frame.ts_code,
        frame.get("close", pd.Series(None, index=frame.index)),
        frame.get("atr20_ratio", pd.Series(None, index=frame.index)),
        frame.get("eligible", pd.Series(False, index=frame.index)),
        strict=True,
    ):
        close = round_money(Decimal(str(quote)) * 100) if valid_number(quote) else 0
        distance = stop_distance(float(atr)) if valid_number(atr) else 0.12
        limit = (close * 102) // 100
        q = (
            quantity_for_budget(code, limit, nav, nav, nav // 100, distance, day, scenario)
            if bool(eligible)
            else 0
        )
        cost = roundtrip_cost(q, close, day, scenario)
        rows.append(
            dict(
                ts_code=code,
                reference_quantity=q,
                reference_cost=cost,
                limit_cents=limit,
                close_cents=close,
                stop_distance=distance,
            )
        )
    result = pd.DataFrame(
        rows,
        columns=[
            "ts_code",
            "reference_quantity",
            "reference_cost",
            "limit_cents",
            "close_cents",
            "stop_distance",
        ],
    )
    result.attrs["budget_identity"] = (nav, day, scenario)
    result.attrs["quotes"] = (
        frame.reindex(columns=["ts_code", "close", "atr20_ratio", "eligible"])
        .reset_index(drop=True)
        .copy()
    )
    return result


def rank_candidates(
    frame: pd.DataFrame,
    nav: int,
    day: date,
    scenario: str,
    *,
    reference: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Rank forecasts using exactly matching quote, account NAV and fee scenario inputs."""
    if frame.empty:
        return pd.DataFrame(
            columns=[
                *frame.columns,
                "reference_quantity",
                "reference_cost",
                "net_edge",
                "score",
                "rank",
                "limit_cents",
                "close_cents",
                "stop_distance",
            ]
        )
    reference = (
        reference if reference is not None else reference_quantities(frame, nav, day, scenario)
    )
    if reference.attrs.get("budget_identity") != (nav, day, scenario) or tuple(
        reference.ts_code
    ) != tuple(frame.ts_code):
        raise ValueError("reference quantity input identity mismatch")
    if not reference.attrs["quotes"].equals(
        frame.reindex(columns=["ts_code", "close", "atr20_ratio", "eligible"]).reset_index(
            drop=True
        )
    ):
        raise ValueError("reference quantity quotes changed")
    result = frame.reset_index(drop=True).copy()
    result["reference_quantity"] = reference.reference_quantity.to_numpy()
    result["reference_cost"] = reference.reference_cost.to_numpy()
    expected = pd.to_numeric(
        result.get("expected_return", pd.Series(float("nan"), index=result.index)), errors="coerce"
    )
    downside = pd.to_numeric(
        result.get("q10_return", pd.Series(float("nan"), index=result.index)), errors="coerce"
    )
    result["net_edge"] = expected - result.reference_cost
    result.loc[~expected.map(valid_number), "net_edge"] = math.nan
    result["score"] = result.net_edge - 0.25 * (-downside).clip(lower=0)
    result.loc[~downside.map(valid_number), "score"] = math.nan
    for name in ("limit_cents", "close_cents", "stop_distance"):
        result[name] = reference[name].to_numpy()
    result["rank"] = pd.Series(pd.NA, index=result.index, dtype="Int64")
    good = result.reference_quantity.gt(0) & result.score.notna()
    order = result.loc[good].sort_values(["score", "ts_code"], ascending=[False, True]).index
    result.loc[order, "rank"] = range(1, len(order) + 1)
    return result.sort_values(["rank", "ts_code"], na_position="last").reset_index(drop=True)


def market_state(frame: pd.DataFrame) -> tuple[str, float]:
    """Resolve weak before strong, preserving unknown market evidence."""
    if frame.empty:
        return "unknown", 0
    breadth, ret = frame.iloc[0].get("market_breadth_60d"), frame.iloc[0].get("market_return_20d")
    if not valid_number(breadth) or not valid_number(ret):
        return "unknown", 0
    if breadth < 0.4 or ret < -0.05:
        return "weak", 0
    return ("strong", 0.95) if breadth >= 0.55 and ret > 0 else ("neutral", 0.5)


def position_risk(position: GrowthPosition, day: date, scenario: str) -> int | None:
    """Estimate remaining liquidation risk from current value and tightened stop."""
    if not position.risk_known or position.last_factor is None or position.last_close_cents is None:
        return None
    quantity = position.units * position.last_factor
    value = round_money(quantity * position.last_close_cents)
    stop = int((position.stop_scaled / position.last_factor).to_integral_value(ROUND_FLOOR))
    proceeds = cash_amount(
        round_money(quantity * effective_price(stop, "sell", scenario)), "sell", day, scenario
    )
    return max(0, value - proceeds)


def freeze_plan(
    state: GrowthAccountState,
    ranked: pd.DataFrame,
    day: date,
    target: date | None,
    scenario: str,
    *,
    ranking_complete: bool = True,
) -> GrowthPlan:
    """Freeze plans after a close, with all exit reasons and persistent risk state."""
    market, base_cap = market_state(ranked)
    nav = state.last_nav_cents
    dd = 1 - nav / state.high_water_cents if nav is not None and state.high_water_cents else None
    if dd is not None and dd >= 0.15:
        state.paused = True
    coefficient = (
        0
        if state.paused
        else 0.5
        if dd is not None and dd >= 0.12
        else (0.75 if dd is not None and dd >= 0.08 else 1)
    )
    cap = base_cap * coefficient
    top = set(ranked.loc[ranked["rank"].le(10).fillna(False), "ts_code"])
    lookup = ranked.loc[ranked.ts_code.isin(state.positions)].set_index("ts_code").to_dict("index")
    exits = {code: list(reasons) for code, reasons in state.exit_queue.items()}
    risks: dict[str, int | None] = {}
    values: dict[str, int] = {}
    for code, position in state.positions.items():
        row = lookup.get(code, {})
        reasons = exits.setdefault(code, [])
        if state.paused:
            reasons.append("risk_pause")
        if row.get("risk_status") == "flagged":
            reasons.append("risk_status")
        if market == "weak":
            reasons.append("weak_market")
        if (
            position.last_factor is not None
            and position.last_close_cents is not None
            and position.last_close_cents * position.last_factor <= position.stop_scaled
        ):
            reasons.append("stop")
        if ranking_complete:
            position.rank_misses = 0 if code in top else position.rank_misses + 1
        held_edge = None
        if valid_number(row.get("expected_return")) and position.last_close_cents:
            quantity = position.units * (position.last_factor or position.entry_factor)
            nominal = round_money(quantity * position.last_close_cents)
            sell = cash_amount(
                round_money(
                    quantity * effective_price(position.last_close_cents, "sell", scenario)
                ),
                "sell",
                day,
                scenario,
            )
            held_edge = float(row["expected_return"]) - (nominal - sell) / nominal
        if position.age >= 2 * position.horizon:
            reasons.append("maximum_horizon")
        elif position.age >= position.horizon and not (
            code in top
            and held_edge is not None
            and held_edge > 0
            and valid_number(row.get("ma20_distance"))
            and row["ma20_distance"] > 0
        ):
            reasons.append("horizon")
        if held_edge is not None and held_edge <= 0:
            reasons.append("expected_return")
        if position.rank_misses >= 2:
            reasons.append("ranking")
        risks[code] = position_risk(position, day, scenario)
        if position.last_factor is not None and position.last_close_cents is not None:
            values[code] = round_money(
                position.units * position.last_factor * position.last_close_cents
            )
    state.risk_unknown = any(value is None for value in risks.values())
    if nav is not None:
        expected_value = sum(values.get(c, 0) for c in state.positions if not exits.get(c))
        expected_risk = sum(risks.get(c) or 0 for c in state.positions if not exits.get(c))
        ordered = sorted(
            state.positions,
            key=lambda c: (
                float(lookup[c]["score"])
                if c in lookup and valid_number(lookup[c].get("score"))
                else -math.inf,
                c,
            ),
        )
        for code in ordered:
            exposure_reduction = cap < state.last_exposure_cap and expected_value > nav * cap
            if not exposure_reduction and expected_risk <= nav * 0.04:
                break
            if exits.get(code):
                continue
            exits[code] = ["exposure_reduction" if exposure_reduction else "portfolio_risk"]
            expected_value -= values.get(code, 0)
            expected_risk -= risks.get(code) or 0
    priority = {
        name: i
        for i, name in enumerate(
            (
                "risk_pause",
                "risk_status",
                "weak_market",
                "exposure_reduction",
                "portfolio_risk",
                "stop",
                "maximum_horizon",
                "horizon",
                "expected_return",
                "ranking",
            )
        )
    }
    exits = {c: sorted(set(r), key=lambda name: priority[name]) for c, r in exits.items() if r}
    state.exit_queue = exits
    state.last_exposure_cap = cap
    can_buy = (
        nav is not None
        and not state.paused
        and not state.path_unknown
        and not state.risk_unknown
        and market not in ("weak", "unknown")
        and ranking_complete
        and target is not None
    )
    buys = []
    if can_buy:
        for row in ranked.loc[ranked["rank"].le(10).fillna(False)].to_dict("records"):
            if row["ts_code"] in state.positions or row["net_edge"] <= 0 or row["score"] <= 0:
                continue
            buys.append(
                {
                    key: row[key]
                    for key in (
                        "ts_code",
                        "rank",
                        "reference_quantity",
                        "limit_cents",
                        "expected_return",
                        "q10_return",
                        "stop_distance",
                        "horizon",
                        "model_id",
                    )
                }
            )
    risk = None if state.risk_unknown else sum(v or 0 for v in risks.values())
    identity = digest(
        {
            "cash": state.cash_cents,
            "positions": sorted(state.positions),
            "nav": nav,
            "paused": state.paused,
        }
    )
    return GrowthPlan(
        day,
        target,
        identity,
        market,
        dd,
        cap,
        state.cash_cents,
        nav,
        risk,
        ranking_complete,
        tuple(buys),
        exits,
    )
