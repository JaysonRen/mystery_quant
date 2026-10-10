"""Evaluate fixed daily Top10 rankings against future open/close prices."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd


def _normalize_keys(frame: pd.DataFrame, date_column: str) -> pd.DataFrame:
    data = frame.copy()
    data[date_column] = pd.to_datetime(
        data[date_column].astype("string"), format="mixed", errors="coerce"
    ).dt.normalize()
    data["ts_code"] = data["ts_code"].astype("string").str.strip().replace("", pd.NA)
    data = data.dropna(subset=[date_column, "ts_code"])
    if data.duplicated([date_column, "ts_code"]).any():
        raise ValueError("duplicate date/security keys")
    return data


def _require_columns(frame: pd.DataFrame, columns: set[str]) -> None:
    missing = columns.difference(frame.columns)
    if missing:
        raise ValueError(f"missing columns: {sorted(missing)}")


def select_daily_top10(frame: pd.DataFrame, score: str) -> pd.DataFrame:
    """Select up to ten distinct securities per signal date, without price filtering.

    Args:
        frame: Signal-date observations with security codes and point-in-time scores.
        score: Numeric ranking column available at the signal-date close.

    Returns:
        A copy sorted by descending score and ascending security code, with ranks.
        Invalid keys and nonfinite scores are omitted; short groups stay short.

    Raises:
        ValueError: Required columns are missing or normalized keys are duplicated.
    """
    if score in {"signal_date", "ts_code", "rank"}:
        raise ValueError("score must be a separate numeric column")
    _require_columns(frame, {"signal_date", "ts_code", score})
    data = _normalize_keys(frame, "signal_date")
    data[score] = pd.to_numeric(data[score], errors="coerce").replace([np.inf, -np.inf], np.nan)
    return (
        data.dropna(subset=[score])
        .sort_values(["signal_date", score, "ts_code"], ascending=[True, False, True])
        .groupby("signal_date", sort=False, group_keys=False)
        .head(10)
        .assign(rank=lambda rows: rows.groupby("signal_date", sort=False).cumcount() + 1)
        .reset_index(drop=True)
    )


def evaluate_open_to_close(
    candidates: pd.DataFrame,
    prices: pd.DataFrame,
    holding_days: int = 1,
    cost_rate: float = 0.003,
    trading_dates: pd.DatetimeIndex | None = None,
) -> pd.DataFrame:
    """Measure T+1 open to T+1+N close returns on a shared trading-date axis.

    Args:
        candidates: Fixed selections containing signal_date, ts_code and rank.
        prices: Unique trade_date/security rows with open and close in consistent
            price units. The union of dates must cover the market trading calendar.
        holding_days: Sessions after entry, one to three; 1 exits at T+2 close.
        cost_rate: Total round-trip cost deducted from gross return, default 0.003.
        trading_dates: Explicit market calendar; otherwise use price date union.

    Returns:
        Candidate keys/ranks, scheduled entry/exit dates, prices, gross/net returns
        and nullable win indicators. Missing prices remain unknown without refill
        or deferred entry/exit. This is a price-return study, not a fill simulation.

    Raises:
        ValueError: Parameters, required columns or unique keys are invalid.
    """
    if type(holding_days) is not int or holding_days not in (1, 2, 3):
        raise ValueError("holding_days must be 1, 2, or 3")
    if not math.isfinite(cost_rate) or not 0 <= cost_rate < 1:
        raise ValueError("cost_rate must be finite and in [0, 1)")
    _require_columns(candidates, {"signal_date", "ts_code", "rank"})
    _require_columns(prices, {"trade_date", "ts_code"})
    if trading_dates is not None and (
        trading_dates.hasnans
        or trading_dates.has_duplicates
        or not trading_dates.is_monotonic_increasing
    ):
        raise ValueError("calendar dates must be valid, unique and increasing")
    data = _normalize_keys(
        prices.reindex(columns=["trade_date", "ts_code", "open", "close"]), "trade_date"
    )
    signal = _normalize_keys(candidates[["signal_date", "ts_code", "rank"]], "signal_date")
    calendar = pd.DataFrame(
        {
            "signal_date": pd.Series(
                sorted(data["trade_date"].unique()) if trading_dates is None else trading_dates,
                dtype="datetime64[ns]",
            )
        }
    )
    calendar["buy_date"] = calendar["signal_date"].shift(-1)
    calendar["exit_date"] = calendar["signal_date"].shift(-(1 + holding_days))
    out = signal.merge(calendar, on="signal_date", how="left", validate="many_to_one")
    # 全市场日期轴避免停牌或缺行情把 T+1 错移到个股下一条记录
    for date_column, price_column, target in (
        ("buy_date", "open", "buy_open"),
        ("exit_date", "close", "exit_close"),
    ):
        values = data[["ts_code", "trade_date", price_column]].rename(
            columns={"trade_date": date_column, price_column: target}
        )
        out = out.merge(values, on=["ts_code", date_column], how="left", validate="many_to_one")
        out[target] = pd.to_numeric(out[target], errors="coerce").replace([np.inf, -np.inf], np.nan)
    valid = (out["buy_open"] > 0) & (out["exit_close"] > 0)
    out["gross_return"] = (out["exit_close"] / out["buy_open"] - 1).where(valid)
    out["gross_return"] = out["gross_return"].replace([np.inf, -np.inf], np.nan)
    out["net_return"] = out["gross_return"] - cost_rate
    out["is_win"] = (out["net_return"] > 0).astype("boolean").where(out["net_return"].notna())
    return out


def summarize_returns(result: pd.DataFrame) -> dict[str, float]:
    """Summarize equally weighted completed observations, keeping unknowns separate.

    Args:
        result: Evaluation rows containing net_return.

    Returns:
        Counts, completion rate, win rate and mean returns; unavailable means are
        NaN. Zero returns count as non-wins. No portfolio compounding is implied.
    """
    returns = (
        pd.to_numeric(result["net_return"], errors="coerce")
        .replace([np.inf, -np.inf], np.nan)
        .dropna()
    )
    wins = returns[returns > 0]
    losses = returns[returns <= 0]
    return {
        "candidate_count": float(len(result)),
        "completed_count": float(len(returns)),
        "unknown_count": float(len(result) - len(returns)),
        "completion_rate": float(len(returns) / len(result)) if len(result) else 0.0,
        "win_rate": float((returns > 0).mean()) if not returns.empty else float("nan"),
        "mean_return": float(returns.mean()),
        "mean_win": float(wins.mean()),
        "mean_loss": float(losses.mean()),
    }
