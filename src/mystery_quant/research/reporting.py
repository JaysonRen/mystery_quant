"""Event summaries and paired trading-date block uncertainty for fixed research."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mystery_quant.research.short_holding import summarize_returns


def summarize_events(events: pd.DataFrame) -> dict[str, float]:
    """Summarize completed events and retain conservative incomplete-event counts.

    Args:
        events: Execution evaluation with status, is_bought and net_return.

    Returns:
        Equal-event return statistics, execution counts, tail risk and the win
        fraction with all incomplete recommendations treated as non-hits.
    """
    summary = summarize_returns(events)
    returns = events["net_return"].dropna()
    mean_loss = summary["mean_loss"]
    summary.update(
        {
            "bought_count": float(events["is_bought"].sum()),
            "not_bought_count": float(events["status"].eq("not_bought").sum()),
            "execution_unknown_count": float(
                events["status"].isin(["unknown_entry", "unknown_exit"]).sum()
            ),
            "exit_blocked_count": float(events["status"].eq("exit_blocked").sum()),
            "conservative_win_rate": float((returns > 0).sum() / len(events))
            if len(events)
            else float("nan"),
            "median_return": float(returns.median()),
            "return_p05": float(returns.quantile(0.05)),
            "worst_return": float(returns.min()),
            "payoff_ratio": summary["mean_win"] / abs(mean_loss) if mean_loss < 0 else float("nan"),
            "repeated_security_events": float(len(events) - events["ts_code"].nunique()),
        }
    )
    return summary


def summarize_groups(events: pd.DataFrame) -> pd.DataFrame:
    """Report Top10, front five and back five by all dates, board, year and day.

    Args:
        events: Single method, horizon and friction scenario event rows.

    Returns:
        Long-form statistics; grouping never changes a recommendation or rank.
    """
    data = events.copy()
    data["board"] = np.select(
        [
            data["ts_code"].str.startswith("30").fillna(False).to_numpy(dtype=bool),
            data["ts_code"].str.startswith("68").fillna(False).to_numpy(dtype=bool),
        ],
        ["growth", "star"],
        default="main",
    )
    data["year"] = data["signal_date"].dt.year.astype("string")
    data["completed"] = data["net_return"].notna().astype(int)
    data["win"] = data["net_return"].gt(0).astype(int)
    data["positive_return"] = data["net_return"].where(data["net_return"].gt(0))
    data["negative_return"] = data["net_return"].where(data["net_return"].le(0))
    data["not_bought"] = data["status"].eq("not_bought").astype(int)
    data["execution_unknown"] = data["status"].isin(["unknown_entry", "unknown_exit"]).astype(int)
    data["exit_blocked"] = data["status"].eq("exit_blocked").astype(int)
    reports = []
    for group, mask in (
        ("top10", data["rank"].le(10)),
        ("front5", data["rank"].le(5)),
        ("back5", data["rank"].between(6, 10)),
    ):
        subset = data.loc[mask]
        reports.append(
            pd.DataFrame(
                [{"group": group, "dimension": "all", "value": "all", **summarize_events(subset)}]
            )
        )
        for dimension in (
            "board",
            "year",
            "signal_date",
            *(["period"] if "period" in data else []),
        ):
            grouped = subset.groupby(dimension, sort=True)
            metrics = grouped.agg(
                candidate_count=("net_return", "size"),
                completed_count=("completed", "sum"),
                wins=("win", "sum"),
                mean_return=("net_return", "mean"),
                median_return=("net_return", "median"),
                worst_return=("net_return", "min"),
                mean_win=("positive_return", "mean"),
                mean_loss=("negative_return", "mean"),
                bought_count=("is_bought", "sum"),
                not_bought_count=("not_bought", "sum"),
                execution_unknown_count=("execution_unknown", "sum"),
                exit_blocked_count=("exit_blocked", "sum"),
                securities=("ts_code", "nunique"),
            )
            metrics["return_p05"] = grouped["net_return"].quantile(0.05)
            metrics["unknown_count"] = metrics.candidate_count - metrics.completed_count
            metrics["completion_rate"] = metrics.completed_count / metrics.candidate_count
            metrics["win_rate"] = metrics.wins / metrics.completed_count.replace(0, np.nan)
            metrics["conservative_win_rate"] = metrics.wins / metrics.candidate_count
            metrics["payoff_ratio"] = metrics.mean_win / metrics.mean_loss.abs().replace(0, np.nan)
            metrics["repeated_security_events"] = metrics.candidate_count - metrics.securities
            metrics["group"], metrics["dimension"] = group, dimension
            metrics["value"] = metrics.index.astype(str)
            reports.append(metrics.drop(columns=["wins", "securities"]).reset_index(drop=True))
    return pd.concat(reports, ignore_index=True)


def paired_block_intervals(
    candidate: pd.DataFrame,
    reference: pd.DataFrame,
    trading_dates: pd.DatetimeIndex,
    seed: int = 20260915,
    samples: int = 1000,
    block_days: int = 5,
) -> dict[str, float | str]:
    """Estimate paired moving-block intervals without treating stocks as independent.

    Args:
        candidate: Fixed primary-horizon front-five events for a method.
        reference: Matching random-reference front-five events.
        trading_dates: Full market session axis restricted to the research window.
        seed: Fixed resampling seed.
        samples: Number of bootstrap replicates.
        block_days: Consecutive market sessions per moving block.

    Returns:
        Two-sided 95% intervals for daily mean net return, daily win-rate lift
        over random and conservative lift. Missing dates retain their calendar
        positions. No automatic acceptance decision or model promotion occurs.
    """
    if samples < 1 or block_days < 1:
        raise ValueError("bootstrap samples and block_days must be positive")

    def daily(frame: pd.DataFrame) -> pd.DataFrame:
        values = frame.assign(
            win=frame["is_win"].astype("Float64"),
            conservative_win=(frame["net_return"] > 0).astype(float),
        )
        return (
            values.groupby("signal_date")[["net_return", "win", "conservative_win"]]
            .mean()
            .reindex(trading_dates)
        )

    left, right = daily(candidate), daily(reference)
    values = pd.DataFrame(
        {
            "mean_return": left["net_return"],
            "win_rate_lift": left["win"] - right["win"],
            "conservative_win_rate_lift": left["conservative_win"] - right["conservative_win"],
        }
    ).to_numpy(dtype=float, na_value=np.nan)
    result: dict[str, float | str] = {
        "status": "insufficient_dates",
        "block_days": float(block_days),
    }
    if len(values) < block_days:
        return result
    rng = np.random.default_rng(seed)
    block_count = (len(values) + block_days - 1) // block_days
    starts = rng.integers(0, len(values) - block_days + 1, size=(samples, block_count))
    indices = (starts[:, :, None] + np.arange(block_days)).reshape(samples, -1)[:, : len(values)]
    draws = values[indices]
    counts = np.isfinite(draws).sum(axis=1)
    averages = np.divide(
        np.nansum(draws, axis=1), counts, out=np.full(counts.shape, np.nan), where=counts > 0
    )
    for index, name in enumerate(("mean_return", "win_rate_lift", "conservative_win_rate_lift")):
        valid = averages[:, index]
        valid = valid[np.isfinite(valid)]
        result[f"{name}_days"] = float(np.isfinite(values[:, index]).sum())
        result[f"{name}_lower"] = float(np.quantile(valid, 0.025)) if len(valid) else float("nan")
        result[f"{name}_upper"] = float(np.quantile(valid, 0.975)) if len(valid) else float("nan")
    result["status"] = (
        "estimated" if np.isfinite(values[:, 1]).sum() >= block_days else "insufficient_pairs"
    )
    return result
