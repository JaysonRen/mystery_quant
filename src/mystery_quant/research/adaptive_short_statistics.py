"""Fixed date-block diagnostics and conservative decisions for independent batches."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import numpy as np
import pandas as pd

from mystery_quant.selection.adaptive_short_contract import INITIAL_CENTS, VARIANTS, YEARS


def interval(daily: pd.DataFrame, value: str, count: str | None = None) -> list[float] | None:
    """Resample 20-session blocks within each non-contiguous year, without splitting dates."""
    rng = np.random.Generator(np.random.PCG64(20261013))
    numerator = np.zeros(2000)
    denominator = np.zeros(2000)
    for year in YEARS:
        frame = daily.loc[daily.signal_date.map(lambda day: day.year).eq(year)]
        n = len(frame)
        if not n:
            continue
        if n < 20:
            return None
        starts = rng.integers(0, n - 19, size=(2000, (n + 19) // 20))
        indices = (starts[:, :, None] + np.arange(20)).reshape(2000, -1)[:, :n]
        values = frame[value].to_numpy(dtype=float)[indices]
        weights = frame[count].to_numpy(dtype=float)[indices] if count else np.ones_like(values)
        valid = np.isfinite(values)
        numerator += np.where(valid, values, 0).sum(axis=1)
        denominator += np.where(valid, weights, 0).sum(axis=1)
    means = numerator[denominator > 0] / denominator[denominator > 0]
    return [float(x) for x in np.quantile(means, [0.025, 0.975])] if len(means) else None


def summarize(
    events: pd.DataFrame, dates: tuple[date, ...], unknown_dates: set[date]
) -> dict[str, Any]:
    """Retain real zeros and unknown dates while reporting each cost independently."""
    scenarios: dict[str, Any] = {}
    date_batches: list[dict[str, Any]] = []
    for bp in (10, 25):
        stock: dict[str, Any] = {}
        batch: dict[str, dict[date, float | None]] = {}
        for variant in VARIANTS:
            rows = events.loc[events.cost_bp.eq(bp) & events.variant.eq(variant)]
            known = rows.loc[rows.status.eq("resolved")]
            values: dict[date, float | None] = {
                day: None if day in unknown_dates else 0.0 for day in dates
            }
            daily = pd.DataFrame({"signal_date": dates, "return_sum": 0.0, "count": 0.0})
            for day, group in rows.groupby("signal_date"):
                unresolved = ~group.status.isin(["resolved", "not_bought"])
                values[cast(date, day)] = (
                    None
                    if unresolved.any() or day in unknown_dates
                    else (float(group.net_cents.fillna(0).sum()) / INITIAL_CENTS)
                )
            for day, group in known.groupby("signal_date"):
                mask = daily.signal_date.eq(day)
                daily.loc[mask, "return_sum"] = float(group.net_return.sum())
                daily.loc[mask, "count"] = len(group)
            batch[variant] = values
            date_batches.extend(
                {
                    "signal_date": day.isoformat(),
                    "variant": variant,
                    "cost_bp": bp,
                    "batch_return_on_initial_cash": value,
                }
                for day, value in values.items()
            )
            entry_dates = known.entry_date.nunique()
            stock[variant] = {
                "intents": len(rows),
                "resolved": len(known),
                "entry_dates": entry_dates,
                "status_counts": rows.status.value_counts().to_dict(),
                "event_net_mean": float(known.net_return.mean()) if len(known) else None,
                "event_net_mean_interval": interval(daily, "return_sum", "count"),
                "interval_scope": "known_subset",
                "unknown_batch_dates": sum(value is None for value in values.values()),
                "gross_cents": int(known.gross_cents.sum()),
                "impact_cents": int(known.impact_cents.sum()),
                "cash_fees_cents": int(known.cash_fees_cents.sum()),
                "net_cents": int(known.net_cents.sum()),
                "entry_cash_cents": int(known.buy_cash_cents.sum()),
                "signal_date_participation": int(
                    rows.loc[rows.bought.eq(True), "signal_date"].nunique()
                ),
                "participation_denominator_dates": len(dates),
                "mean_holding_sessions_known": float(known.holding_sessions.mean())
                if len(known)
                else None,
                "blocked_events": int(rows.blocked_days.gt(0).sum()),
                "annual_known_subset": {
                    str(year): {
                        "resolved": len(group),
                        "event_net_mean": float(group.net_return.mean()),
                        "net_cents": int(group.net_cents.sum()),
                    }
                    for year, group in known.groupby(known.signal_date.map(lambda day: day.year))
                },
                "signal_state_known_subset": {
                    str(state): {
                        "resolved": len(group),
                        "event_net_mean": float(group.net_return.mean()),
                        "net_cents": int(group.net_cents.sum()),
                    }
                    for state, group in known.groupby("signal_state")
                }
                if "signal_state" in known.columns
                else {},
                "entry_date_known_subset": {
                    cast(date, day).isoformat(): {
                        "resolved": len(group),
                        "event_net_mean": float(group.net_return.mean()),
                        "net_cents": int(group.net_cents.sum()),
                    }
                    for day, group in known.groupby("entry_date")
                },
            }
        deltas = []
        for day in dates:
            primary_value, control_value = batch["strategy"][day], batch["liquidity"][day]
            deltas.append(
                None
                if primary_value is None or control_value is None
                else primary_value - control_value
            )
        paired = pd.DataFrame(
            {
                "signal_date": dates,
                "delta": deltas,
            }
        )
        stock["matched"] = {
            "event_net_mean_difference": (
                stock["strategy"]["event_net_mean"] - stock["liquidity"]["event_net_mean"]
                if stock["strategy"]["event_net_mean"] is not None
                and stock["liquidity"]["event_net_mean"] is not None
                else None
            ),
            "date_excess_mean": float(paired.delta.mean()) if paired.delta.notna().any() else None,
            "interval": interval(paired, "delta"),
            "known_dates": int(paired.delta.notna().sum()),
            "all_dates": len(dates),
            "scope": "complete" if paired.delta.notna().all() else "known_subset",
        }
        scenarios[str(bp)] = stock
    base = scenarios["10"]
    primary = base["strategy"]
    if primary["unknown_batch_dates"] or base["matched"]["scope"] != "complete":
        conclusion = "input_limited"
    elif primary["resolved"] < 100 or primary["entry_dates"] < 30:
        conclusion = "insufficient_evidence"
    elif primary["event_net_mean"] <= 0 or base["matched"]["date_excess_mean"] <= 0:
        conclusion = "economic_failure"
    else:
        conclusion = "continue_observation"
    return {
        "cost_scenarios": scenarios,
        "cash_return": 0.0,
        "unknown_bounds": "not_available",
        "research_conclusion": conclusion,
        "recommendation_ready": False,
        "history_seen_before": True,
        "continuous_account_implemented": False,
        "date_batches": date_batches,
    }
