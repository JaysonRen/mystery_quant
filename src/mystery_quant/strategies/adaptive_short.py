"""Frozen close intents and historical, integer-valued opening cash policies."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Literal, cast

import pandas as pd

from mystery_quant.strategies.swing_policy import FeeSchedule, fee_breakdown

INITIAL_CENTS = 10_000_000


@dataclass(frozen=True)
class AdaptiveIntent:
    """Signal-close facts; future quotes and daily evidence cannot change this order."""

    event_id: str
    signal_date: date
    ts_code: str
    variant: str
    cost_bp: int
    rank: int
    limit_cents: int
    quantity: int
    stop_ratio: Decimal
    factor_anchor: Decimal

    def __post_init__(self) -> None:
        if (
            self.variant not in ("strategy", "liquidity", "ungated")
            or self.cost_bp not in (10, 25)
            or not 1 <= self.rank <= 10
            or self.limit_cents <= 0
            or self.quantity <= 0
            or self.quantity % 100
            or not self.stop_ratio.is_finite()
            or not Decimal("0.02") <= self.stop_ratio <= Decimal("0.06")
            or not self.factor_anchor.is_finite()
            or self.factor_anchor <= 0
        ):
            raise ValueError("invalid adaptive frozen intent")


def historical_fees(day: date) -> FeeSchedule:
    """Choose actual execution-date taxes without charging price impact twice."""
    return FeeSchedule(
        transfer_ppm=20 if day < date(2022, 4, 29) else 10,
        sell_stamp_ppm=1000 if day < date(2023, 8, 28) else 500,
        impact_ppm=0,
    )


def effective_price(price: int, bp: int, side: Literal["buy", "sell"]) -> int:
    """Round adverse execution towards the trader's loss, at whole cents."""
    if price <= 0 or bp not in (10, 25):
        raise ValueError("invalid adaptive execution price")
    value = Decimal(price) * (1 + Decimal(bp) / 10000 * (1 if side == "buy" else -1))
    return int(value.to_integral_value(rounding=ROUND_CEILING if side == "buy" else ROUND_FLOOR))


def cash_flow(
    price: int, quantity: int, side: Literal["buy", "sell"], day: date
) -> tuple[int, dict[str, int]]:
    """Return positive cash spent/received and individually rounded cash fees."""
    if price <= 0 or quantity <= 0 or quantity % 100:
        raise ValueError("invalid adaptive lot")
    fees = fee_breakdown(price * quantity, side, historical_fees(day))
    return price * quantity + (1 if side == "buy" else -1) * sum(fees.values()), fees


def proxy_costs(
    entry_quote: int,
    exit_quote: int,
    entry_factor: Decimal,
    exit_factor: Decimal,
    entry_effective: int,
    exit_effective: int,
    quantity: int,
    entry_day: date,
    exit_day: date,
) -> dict[str, Any]:
    """Calculate adjusted-price return minus costs, using cents consistently.

    Frozen quantity approximates costs across factor changes; this is not an
    actual share/cash settlement or a compounded account return.
    """
    if any(value <= 0 for value in (entry_quote, exit_quote, quantity)) or any(
        not value.is_finite() or value <= 0 for value in (entry_factor, exit_factor)
    ):
        raise ValueError("invalid proxy endpoints")
    if entry_effective < entry_quote or exit_effective > exit_quote:
        raise ValueError("proxy impact must be adverse")
    _, buy = cash_flow(entry_effective, quantity, "buy", entry_day)
    _, sell = cash_flow(exit_effective, quantity, "sell", exit_day)
    nominal = entry_quote * quantity
    gross = Decimal(exit_quote) * exit_factor / (Decimal(entry_quote) * entry_factor) - 1
    impact = ((entry_effective - entry_quote) + (exit_quote - exit_effective)) * quantity
    fees = sum(buy.values()) + sum(sell.values())
    net = gross - Decimal(impact + fees) / nominal
    return {
        "entry_notional_cents": nominal,
        "price_label_status": "known",
        "price_repair_label": float(gross),
        "impact_estimate_cents": impact,
        "cash_fee_estimate_cents": fees,
        "buy_fee_components": buy,
        "sell_fee_components": sell,
        "impact_ratio": float(Decimal(impact) / nominal),
        "cash_fee_ratio": float(Decimal(fees) / nominal),
        "cost_adjusted_proxy": float(net),
        "event_proxy_pnl_yuan": float(net * nominal / 100),
        "batch_proxy_contribution": float(net * nominal / INITIAL_CENTS),
    }


def quantity_at_close(
    limit: int, stop_ratio: Decimal, bp: int, day: date, cash: int, notional_cap: int, risk_cap: int
) -> int:
    """Find the largest 100-share lot under T-known cash, notional and net stop risk."""
    if not Decimal(0) < stop_ratio < Decimal(1) or limit <= 0:
        raise ValueError("invalid frozen risk")
    stop = int((Decimal(limit) * (1 - stop_ratio)).to_integral_value(rounding=ROUND_FLOOR))
    stop = effective_price(stop, bp, "sell")
    lo, hi = 0, max(0, min(cash, notional_cap) // (100 * limit))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        buy, _ = cash_flow(limit, mid * 100, "buy", day)
        sell, _ = cash_flow(stop, mid * 100, "sell", day)
        if buy <= cash and buy - sell <= risk_cap:
            lo = mid
        else:
            hi = mid - 1
    return lo * 100


def exit_flags(
    age: int,
    close: int | Decimal | None,
    entry: int,
    stop: Decimal,
    e3: float | None,
    state: str,
    variant: str,
) -> tuple[str, ...]:
    """Make next-open exit decisions from current close evidence only; D1 age is 0."""
    flags = []
    if age >= 3:
        flags.append("time_d5_open")
    if close is not None and Decimal(close) <= Decimal(entry) * (1 - stop):
        flags.append("close_stop")
    if state == "weak" and variant != "ungated":
        flags.append("market_weak")
    if e3 is not None and e3 >= 0:
        flags.append("relative_repair")
    return tuple(flags)


def freeze_intents(candidates: pd.DataFrame, bp: int) -> list[AdaptiveIntent]:
    """Allocate independent N0 batches before seeing any next-day opening quote."""
    result = []
    for (day, variant), frame in candidates.groupby(["signal_date", "variant"], sort=True):
        day = cast(date, day)
        state = str(frame.iloc[0].state)
        ratio = (
            Decimal("0.8")
            if variant == "ungated" and state != "unknown"
            else {
                "strong": Decimal("0.8"),
                "neutral": Decimal("0.4"),
                "weak": Decimal(0),
                "unknown": Decimal(0),
            }[state]
        )
        cash, exposure, count = INITIAL_CENTS, 0, 0
        for row in frame.sort_values("rank").itertuples():
            if count >= 2:
                break
            limit = int(
                (Decimal(str(row.close_yuan)) * 101).to_integral_value(rounding=ROUND_FLOOR)
            )
            stop = Decimal(str(row.stop_ratio))
            cap = min(INITIAL_CENTS // 5, int(INITIAL_CENTS * ratio) - exposure)
            quantity = quantity_at_close(limit, stop, bp, day, cash, cap, INITIAL_CENTS // 200)
            if not quantity:
                continue
            intent = AdaptiveIntent(
                f"{day.isoformat()}-{row.ts_code}-{variant}-{bp}",
                day,
                str(row.ts_code),
                str(variant),
                bp,
                int(str(row.rank)),
                limit,
                quantity,
                stop,
                Decimal(str(row.signal_factor)),
            )
            result.append(intent)
            spent, _ = cash_flow(limit, quantity, "buy", day)
            cash -= spent
            exposure += limit * quantity
            count += 1
    return result
