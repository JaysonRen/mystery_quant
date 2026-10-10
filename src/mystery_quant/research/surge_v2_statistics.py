"""Frozen matching and entry-date block statistics, without research orchestration."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from datetime import date
from decimal import Decimal
from typing import Any, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.dataset.surge_v2_labels import replay_surge_v2_event
from mystery_quant.strategies.surge_v2_factor_policy import (
    STRICT_FACTOR_POLICY,
    validate_factor_policy,
)
from mystery_quant.strategies.surge_v2_policy import SurgeV2Intent, SurgeV2Session


def freeze_surge_v2_controls(features: pd.DataFrame, top5: pd.DataFrame) -> pd.DataFrame:
    """Freeze at most ten controls per strategy candidate using only T information."""
    features, top5 = features.copy(), top5.copy()
    features["signal_date"] = pd.to_datetime(features.signal_date).dt.date
    top5["signal_date"] = pd.to_datetime(top5.signal_date).dt.date
    columns = [
        "signal_date",
        "recipe_id",
        "strategy_ts_code",
        "control_ts_code",
        "board",
        "liquidity_bin",
        "volatility_bin",
        "matching_hash",
        "matching_status",
        "control_atr20_ratio",
        "control_adj_factor",
    ]
    rows: list[dict[str, Any]] = []
    if "is_top5" in top5:
        top5 = top5.loc[top5.is_top5.eq(True)]
    eligible = features.loc[features.rule_eligible].copy()
    fields = ["amount_median20", "sigma20"]
    eligible[fields] = eligible[fields].apply(pd.to_numeric, errors="raise")
    finite = pd.DataFrame(np.isfinite(eligible[fields].to_numpy(dtype=float)), index=eligible.index)
    eligible = eligible.loc[finite.all(axis=1)]
    for _, group in eligible.groupby(["signal_date", "board"], sort=True):
        n = len(group)
        for field, name in (("amount_median20", "liquidity_bin"), ("sigma20", "volatility_bin")):
            ordered = group.sort_values([field, "ts_code"])
            eligible.loc[ordered.index, name] = np.floor(5 * np.arange(n) / n).astype(int)
    feature_lookup = {
        (row["signal_date"], row["ts_code"]): row for row in eligible.to_dict(orient="records")
    }
    for (day, recipe_id), queue in top5.groupby(["signal_date", "recipe_id"], sort=True):
        excluded = set(queue.ts_code.dropna())
        signal_day = pd.Timestamp(str(day)).date()
        day_pool = eligible.loc[
            eligible.signal_date.eq(signal_day) & ~eligible.ts_code.isin(excluded)
        ]
        for strategy in queue.loc[queue.ts_code.notna()].to_dict(orient="records"):
            code = strategy["ts_code"]
            if (signal_day, code) not in feature_lookup:
                rows.append(
                    {
                        "signal_date": day,
                        "recipe_id": recipe_id,
                        "strategy_ts_code": code,
                        "matching_status": "matching_missing",
                    }
                )
                continue
            anchor = feature_lookup[(signal_day, code)]
            pool = day_pool.loc[
                day_pool.board.eq(anchor["board"])
                & day_pool.liquidity_bin.eq(anchor["liquidity_bin"])
                & day_pool.volatility_bin.eq(anchor["volatility_bin"])
            ].copy()
            pool["matching_hash"] = pool.ts_code.map(
                lambda control, day=day, code=code: hashlib.sha256(
                    f"20261001|{day}|{code}|{control}".encode()
                ).hexdigest()
            )
            pool = pool.sort_values(["matching_hash", "ts_code"]).head(10)
            if pool.empty:
                rows.append(
                    {
                        "signal_date": day,
                        "recipe_id": recipe_id,
                        "strategy_ts_code": code,
                        "matching_status": "matching_missing",
                    }
                )
            for control in pool.to_dict(orient="records"):
                rows.append(
                    {
                        "signal_date": day,
                        "recipe_id": recipe_id,
                        "strategy_ts_code": code,
                        "control_ts_code": control["ts_code"],
                        "board": control["board"],
                        "liquidity_bin": control["liquidity_bin"],
                        "volatility_bin": control["volatility_bin"],
                        "matching_hash": control["matching_hash"],
                        "matching_status": "matched",
                        "control_atr20_ratio": control["atr20_ratio"],
                        "control_adj_factor": control.get("signal_adj_factor"),
                    }
                )
    return pd.DataFrame(rows, columns=columns)


def replay_surge_v2_controls(
    calendar: tuple[date, ...],
    strategy_trades: pd.DataFrame,
    frozen: pd.DataFrame,
    session_factory: Callable[[str, date], Iterable[SurgeV2Session]],
    *,
    intraday_order: str = "stop_first",
) -> pd.DataFrame:
    """Replay controls independently only for strategy trades that actually bought."""
    policies = {
        str(trade.get("factor_policy", STRICT_FACTOR_POLICY))
        for trade in strategy_trades.to_dict(orient="records")
    }
    for policy in policies:
        validate_factor_policy(policy)
    if len(policies) > 1:
        raise ValueError("control strategy factor policies differ")
    frozen = frozen.copy()
    frozen["signal_date"] = pd.to_datetime(frozen.signal_date).dt.date
    rows = []
    for trade in strategy_trades.to_dict(orient="records"):
        if not trade.get("entry_date"):
            continue
        day = pd.Timestamp(trade["signal_date"]).date()
        controls = frozen.loc[
            frozen.signal_date.eq(day)
            & frozen.recipe_id.eq(trade["recipe_id"])
            & frozen.strategy_ts_code.eq(trade["ts_code"])
        ]
        for control in controls.to_dict(orient="records"):
            if control["matching_status"] != "matched":
                rows.append(
                    {
                        **control,
                        "entry_date": trade["entry_date"],
                        "cost_scenario": trade["cost_scenario"],
                        "status": "matching_missing",
                        "sellable_window_target_touch": None,
                    }
                )
                continue
            code = control["control_ts_code"]
            fixed = 0.04 if control["board"] == "main" else 0.06
            stop_policy = trade["stop_policy"]
            stop = (
                fixed
                if stop_policy == "fixed"
                else float(np.clip(1.5 * control["control_atr20_ratio"], 0.02, fixed))
            )
            intent = SurgeV2Intent(
                day,
                code,
                "matched-control",
                1,
                stop_policy,
                stop,
                0.08 if control["board"] == "main" else 0.12,
                Decimal(str(control["control_adj_factor"]))
                if pd.notna(control["control_adj_factor"])
                else None,
            )
            result = replay_surge_v2_event(
                calendar,
                intent,
                session_factory(code, day),
                cost_bp=int(trade["cost_scenario"]),
                budget_cents=int(trade["buy_budget_cents"]),
                risk_budget_cents=int(trade["risk_budget_cents"]),
                intraday_order=intraday_order,
                factor_policy=str(trade.get("factor_policy", STRICT_FACTOR_POLICY)),
            )
            rows.append(
                {
                    **control,
                    **cast(dict[Any, Any], result),
                    "strategy_entry_date": trade["entry_date"],
                    "strategy_ts_code": trade["ts_code"],
                }
            )
    return pd.DataFrame(rows)


def _block_interval(values: NDArray[np.float64]) -> list[float] | None:
    n = len(values)
    if n < 5 or np.isfinite(values).sum() < 5:
        return None
    generator = np.random.Generator(np.random.PCG64(20261001))
    starts = generator.integers(0, n - 4, size=(2000, (n + 4) // 5))
    indices = (starts[:, :, None] + np.arange(5)).reshape(2000, -1)[:, :n]
    samples = values[indices]
    counts = np.isfinite(samples).sum(axis=1)
    means = np.nansum(samples, axis=1)[counts > 0] / counts[counts > 0]
    return [float(value) for value in np.quantile(means, [0.025, 0.975], method="linear")]


def surge_v2_matched_statistics(strategy: pd.DataFrame, controls: pd.DataFrame) -> dict[str, Any]:
    """Report pooled denominators, date pairs and conservative unknown-label bounds."""
    if strategy.empty:
        return {
            "status": "insufficient_evidence",
            "entry_dates": 0,
            "known_interval": None,
            "adverse_interval": None,
            "paired_dates": [],
        }
    strategy, controls = strategy.copy(), controls.copy()
    for frame in (strategy, controls):
        for field in ("signal_date", "entry_date"):
            if field in frame:
                frame[field] = pd.to_datetime(frame[field]).dt.date
    if strategy.entry_date.isna().any() or strategy.entry_date.duplicated().any():
        raise ValueError("statistics require at most one actual strategy entry per date")
    if strategy.cost_scenario.nunique() != 1:
        raise ValueError("cost scenarios must be evaluated independently")
    if "recipe_id" in strategy and strategy.recipe_id.nunique() != 1:
        raise ValueError("recipes must be evaluated independently")
    if "recipe_id" in strategy and "recipe_id" in controls:
        controls = controls.loc[controls.recipe_id.eq(strategy.recipe_id.iloc[0])]
    paired = []
    raw_strategy_known = raw_strategy_hits = raw_control_known = raw_control_hits = 0
    for trade in strategy.sort_values("entry_date").to_dict(orient="records"):
        day = trade["entry_date"]
        signal = trade["signal_date"]
        matching = (
            controls.loc[
                controls.strategy_ts_code.eq(trade["ts_code"])
                & controls.signal_date.eq(signal)
                & controls.cost_scenario.eq(trade["cost_scenario"])
            ]
            if not controls.empty
            else pd.DataFrame()
        )
        touch = trade.get("sellable_window_target_touch")
        strategy_known = pd.notna(touch)
        raw_strategy_known += int(strategy_known)
        raw_strategy_hits += int(bool(touch)) if strategy_known else 0
        known_controls: list[bool] = []
        possible_controls: list[bool] = []
        missing = matching.empty
        for control in matching.to_dict(orient="records"):
            status = control.get("entry_status", control.get("status"))
            if status in ("not_bought", "insufficient_lot_budget"):
                continue
            label = control.get("sellable_window_target_touch")
            if status == "bought_proxy" and pd.notna(label):
                known_controls.append(bool(label))
                possible_controls.append(bool(label))
            else:
                possible_controls.append(True)
                missing = True
        raw_control_known += len(known_controls)
        raw_control_hits += sum(known_controls)
        lower = float(bool(touch)) if strategy_known else 0.0
        upper = float(np.mean(possible_controls)) if possible_controls else 1.0
        missing |= not possible_controls
        known_delta = (
            float(bool(touch)) - float(np.mean(known_controls))
            if (strategy_known and known_controls)
            else None
        )
        paired.append(
            {
                "entry_date": str(day),
                "strategy_lower": lower,
                "control_upper": upper,
                "adverse_difference": lower - upper,
                "known_difference": known_delta,
                "matching_incomplete": missing,
                "known_controls": len(known_controls),
                "possible_controls": len(possible_controls),
            }
        )
    adverse = np.array([row["adverse_difference"] for row in paired], dtype=float)
    known = np.array(
        [
            row["known_difference"] if row["known_difference"] is not None else np.nan
            for row in paired
        ],
        dtype=float,
    )
    return {
        "status": "computed" if len(adverse) >= 5 else "insufficient_evidence",
        "entry_dates": len(paired),
        "known_paired_dates": int(np.isfinite(known).sum()),
        "strategy_known_denominator": raw_strategy_known,
        "strategy_known_hits": raw_strategy_hits,
        "control_known_denominator": raw_control_known,
        "control_known_hits": raw_control_hits,
        "strategy_known_rate": raw_strategy_hits / raw_strategy_known
        if raw_strategy_known
        else None,
        "control_known_rate": raw_control_hits / raw_control_known if raw_control_known else None,
        "paired_known_difference": float(np.nanmean(known)) if np.isfinite(known).any() else None,
        "adverse_difference": float(adverse.mean()) if len(adverse) else None,
        "known_interval": _block_interval(known),
        "adverse_interval": _block_interval(adverse),
        "paired_dates": paired,
        "seed": 20261001,
        "block_entry_dates": 5,
        "resamples": 2000,
        "evidence_basis": "historical_proxy_comparison",
    }
