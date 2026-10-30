"""Saved-ledger economics and the frozen unique-selection rule."""

from __future__ import annotations

import math
from datetime import date
from typing import Any, TypeGuard, cast

import numpy as np
import pandas as pd

from mystery_quant.selection.capital_growth_contract import CANDIDATES, CAPITALS, recipe_parts


def account_metrics(
    nav: pd.DataFrame,
    fills: pd.DataFrame,
    trades: pd.DataFrame,
    orders: pd.DataFrame,
    capital: int,
    expected_dates: tuple[date, ...],
    *,
    scope_complete: bool = True,
) -> dict[str, Any]:
    """Compute full-period measures only on a complete known daily path."""
    complete = (
        scope_complete
        and tuple(nav.session_date) == expected_dates
        and nav.nav_cents.notna().all()
        and nav.status.eq("known").all()
        and len(nav) > 1
    )
    days = (expected_dates[-1] - expected_dates[0]).days if len(expected_dates) > 1 else 0
    cagr = (
        (float(nav.nav_cents.iloc[-1]) / capital) ** (365.25 / days) - 1
        if complete and days
        else None
    )
    curve = nav.nav_cents.astype(float)
    high = curve.cummax().clip(lower=capital)
    drawdown = float((1 - curve / high).max()) if complete else None
    nominal = float(fills.notional_cents.sum()) if not fills.empty else 0
    average = float(curve.mean()) if complete else None
    _, windows = return_tables(nav, capital)
    doubling = {}
    for months in (12, 24):
        mature = (
            windows.loc[windows.months.eq(months) & windows.status.isin(("doubled", "not_doubled"))]
            if "months" in windows
            else windows
        )
        successes = int(mature.status.eq("doubled").sum()) if len(mature) else 0
        doubling.update(
            {
                f"doubling_{months}m_mature": len(mature),
                f"doubling_{months}m_successes": successes,
                f"doubling_{months}m_fraction": successes / len(mature) if len(mature) else None,
            }
        )
    prefix_known = (nav.nav_cents.notna() & nav.status.eq("known")).cummin()
    hit = nav.loc[prefix_known & nav.nav_cents.ge(2 * capital)]
    first = hit.session_date.iloc[0] if len(hit) else None
    return {
        "complete": complete,
        "scope_complete": scope_complete,
        "observed_start": expected_dates[0].isoformat() if expected_dates else None,
        "observed_end": expected_dates[-1].isoformat() if expected_dates else None,
        "calendar_basis": "raw_observed_market_dates",
        "expected_dates": len(expected_dates),
        "saved_dates": len(nav),
        "known_dates": int(nav.nav_cents.notna().sum()),
        "cagr": cagr,
        "maximum_drawdown": drawdown,
        "turnover": nominal / average if average else None,
        "annualized_turnover": nominal / average * 365.25 / days if average and days else None,
        "first_doubled_date": first.isoformat() if first else None,
        "first_doubled_days": (first - expected_dates[0]).days if first else None,
        "theoretical_doubling_years": math.log(2) / math.log1p(cagr)
        if cagr is not None and cagr > 0
        else None,
        **doubling,
        "ending_nav_cents": float(curve.iloc[-1])
        if len(curve) and pd.notna(curve.iloc[-1])
        else None,
        "cash_fraction": float((nav.cash_cents / nav.nav_cents).mean()) if complete else None,
        "fills": len(fills),
        "closed_trades": len(trades),
        "mean_holding_days": float(trades.holding_days.mean()) if len(trades) else None,
        "commission_cents": int(fills.commission.sum()) if len(fills) else 0,
        "transfer_cents": int(fills.transfer.sum()) if len(fills) else 0,
        "stamp_cents": int(fills.stamp.sum()) if len(fills) else 0,
        "orders": len(orders),
        "execution_unknown": int(orders.status.eq("execution_unknown").sum()),
        "exit_blocked": int(orders.status.eq("exit_blocked").sum()),
        "maximum_positions": int(nav.position_count.max()) if len(nav) else 0,
        "maximum_exposure": float((nav.market_value_cents / nav.nav_cents).max())
        if complete
        else None,
        "maximum_planned_risk_fraction": float((nav.risk_cents / nav.nav_cents).max())
        if complete and nav.risk_cents.notna().all()
        else None,
        "reason": "complete" if complete else "incomplete_path_or_period",
    }


def _finite(value: Any) -> TypeGuard[float]:
    return value is not None and pd.notna(value) and math.isfinite(float(value))


def select_candidate(
    metrics: pd.DataFrame, candidates: tuple[str, ...] = CANDIDATES
) -> dict[str, Any]:
    """Apply known failures before unresolved evidence, with the fixed tie order."""
    lookup = {
        (r["recipe_id"], int(r["capital_cents"]), r["scenario"]): r
        for r in metrics.to_dict("records")
    }
    decisions, passing, unresolved = {}, [], []
    for candidate in candidates:
        route, h = recipe_parts(candidate)
        failed, missing = [], []
        base_values, drawdowns, turnovers = [], [], []
        for capital in CAPITALS:
            for scenario in ("base", "impact25"):
                row = lookup.get((candidate, capital, scenario), {})
                cagr, dd = row.get("cagr"), row.get("maximum_drawdown")
                if not _finite(cagr) or not _finite(dd):
                    missing.append(f"{capital}:{scenario}")
                if _finite(cagr) and cagr <= 0:
                    failed.append(f"{capital}:{scenario}:nonpositive_growth")
                if _finite(dd) and dd > 0.2:
                    failed.append(f"{capital}:{scenario}:drawdown")
                if scenario == "base":
                    baseline = lookup.get((f"liquidity_h{h}", capital, "base"), {}).get("cagr")
                    if not _finite(baseline):
                        missing.append(f"{capital}:liquidity")
                    elif _finite(cagr) and cagr <= baseline:
                        failed.append(f"{capital}:baseline")
                    base_values.append(float(cagr) if _finite(cagr) else math.nan)
                    drawdowns.append(float(dd) if _finite(dd) else math.nan)
                    turnovers.append(row.get("turnover"))
        decision = "not_supported" if failed else "not_evaluable" if missing else "eligible"
        decisions[candidate] = dict(decision=decision, failures=failed, missing=missing)
        if decision == "eligible":
            passing.append(
                (
                    -min(base_values),
                    max(drawdowns),
                    sum(v or 0 for v in turnovers),
                    ("trend", "ridge", "lgbm").index(route),
                    (5, 10, 20).index(h),
                    candidate,
                )
            )
        elif decision == "not_evaluable":
            unresolved.append(candidate)
    winner = min(passing)[-1] if passing else None
    decision = (
        "promising_in_proxy_scope" if winner else "not_evaluable" if unresolved else "not_supported"
    )
    challenge = "not_evaluable"
    if winner:
        values = [lookup[(winner, capital, "base")]["cagr"] for capital in CAPITALS]
        challenge = (
            "annualized_2y_target_met" if min(values) >= math.sqrt(2) - 1 else "target_not_met"
        )
    return dict(
        candidate=winner,
        economic_decision=decision,
        challenge_status=challenge,
        candidates=decisions,
        unresolved=unresolved,
        historical_contamination=True,
    )


def return_tables(nav: pd.DataFrame, capital: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Report all month/year and rolling doubling denominators, retaining right censoring."""
    frame = nav.set_index(pd.to_datetime(nav.session_date)).copy()
    periods = []
    previous = float(capital)
    for kind in ("month", "year"):
        previous = float(capital)
        grouping = cast(pd.DatetimeIndex, frame.index).to_period("M" if kind == "month" else "Y")
        for label, group in frame.groupby(grouping):
            known = group.nav_cents.notna().all() and group.status.eq("known").all()
            end = float(group.nav_cents.iloc[-1]) if known else math.nan
            periods.append(
                dict(
                    period=str(label),
                    kind=kind,
                    return_value=end / previous - 1 if known and math.isfinite(previous) else None,
                )
            )
            previous = end
    windows = []
    if frame.empty:
        return pd.DataFrame(periods), pd.DataFrame(columns=["start_date", "months", "status"])
    starts = frame.groupby(cast(pd.DatetimeIndex, frame.index).to_period("M")).tail(1)
    for raw_start, row in starts.iterrows():
        start = cast(pd.Timestamp, raw_start)
        for months in (12, 24):
            target = start + pd.DateOffset(months=months)
            subset = frame.loc[start:target]
            status, first = "right_censored", None
            if target <= frame.index[-1]:
                if subset.nav_cents.notna().all() and subset.status.eq("known").all():
                    hit = subset.loc[subset.nav_cents.ge(2 * row.nav_cents)]
                    first = hit.session_date.iloc[0] if not hit.empty else None
                    status = "doubled" if first else "not_doubled"
                else:
                    status = "not_evaluable"
            windows.append(
                dict(
                    start_date=start.date(),
                    months=months,
                    target_date=target.date(),
                    end_date=subset.session_date.iloc[-1],
                    first_doubled_date=first,
                    status=status,
                )
            )
    return pd.DataFrame(periods), pd.DataFrame(windows)


def paired_bootstrap(strategy: pd.DataFrame, control: pd.DataFrame) -> dict[str, Any]:
    """Describe paired 20-session moving-block uncertainty without an extra acceptance gate."""
    if (
        tuple(strategy.session_date) != tuple(control.session_date)
        or strategy.nav_cents.isna().any()
        or control.nav_cents.isna().any()
        or not strategy.status.eq("known").all()
        or not control.status.eq("known").all()
    ):
        return {"status": "not_evaluable", "reason": "incomplete_common_path"}
    a = strategy.nav_cents.to_numpy(dtype=float)
    b = control.nav_cents.to_numpy(dtype=float)
    changes = np.column_stack((a[1:] / a[:-1] - 1, b[1:] / b[:-1] - 1))
    if len(changes) < 20:
        return {"status": "not_evaluable", "reason": "fewer_than_20_returns"}
    rng = np.random.default_rng(20261028)
    estimates = []
    for _ in range(2000):
        starts = rng.integers(0, len(changes) - 19, size=math.ceil(len(changes) / 20))
        indices = (starts[:, None] + np.arange(20)[None, :]).ravel()[: len(changes)]
        paired = changes[indices]
        estimates.append(float((paired[:, 0] - paired[:, 1]).mean()))
    return dict(
        status="computed",
        samples=2000,
        block_sessions=20,
        common_dates=len(strategy),
        mean_daily_increment=float((changes[:, 0] - changes[:, 1]).mean()),
        lower=float(np.quantile(estimates, 0.025)),
        upper=float(np.quantile(estimates, 0.975)),
    )
