"""Evaluate the three frozen V3 price-structure candidates on raw daily bars."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

STRATEGY_PRIORITY = (
    "trend_breakout",
    "strong_pullback_recovery",
    "pre_breakout_accumulation",
)
RESULT_COLUMNS = ("trade_date", "ts_code", "strategy", "score", "signal_close", "entry_mode")


def scan_price_structures(
    daily: pd.DataFrame,
    trading_dates: tuple[date, ...],
    signal_date: date,
    excluded_codes: set[str] | None = None,
    *,
    keep_overlaps: bool = False,
) -> pd.DataFrame:
    """Rank source V3 candidates within each strategy and ordinary rule group.

    Args:
        daily: Raw stock_daily rows obtained from the repository.
        trading_dates: Observed market sessions through the signal date.
        signal_date: Requested close-of-day signal date.
        excluded_codes: Known ST or suspended stocks on the signal date.
        keep_overlaps: Keep separate strategy explanations for a portfolio scan.

    Returns:
        Research candidates with no inferred future price or execution status.
        Missing sessions and reference-price breaks exclude a symbol.
    """
    sessions = tuple(sorted(set(trading_dates)))
    if len(sessions) < 121 or sessions[-1] != signal_date or daily.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    sessions = sessions[-121:]
    daily = daily.copy()
    daily["trade_date"] = pd.to_datetime(daily["trade_date"]).dt.date
    frame = daily.loc[
        daily["trade_date"].isin(sessions) & ~daily["ts_code"].isin(excluded_codes or set())
    ].copy()
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = frame.sort_values(["ts_code", "trade_date"])
    for column in ("open", "high", "low", "close", "pre_close", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    group = frame.groupby("ts_code", sort=False)
    previous_close = group["close"].shift()
    # 每只股票的窗口必须覆盖相同的 121 个真实交易日，断点不能被原始价差掩盖
    is_valid = (
        frame[["open", "high", "low", "close", "pre_close", "amount"]].notna().all(axis=1)
        & (frame[["open", "high", "low", "close", "pre_close"]] > 0).all(axis=1)
        & (frame["amount"] >= 0)
        & (frame["high"] >= frame[["open", "close"]].max(axis=1))
        & (frame["low"] <= frame[["open", "close"]].min(axis=1))
    )
    frame["valid"] = is_valid & (
        previous_close.isna() | (frame["pre_close"] - previous_close).abs().le(0.01)
    )
    complete = group["trade_date"].nunique().eq(121) & group["valid"].all()
    frame = frame.loc[frame["ts_code"].isin(complete[complete].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    group = frame.groupby("ts_code", sort=False)
    close, high, low = (frame[name] for name in ("close", "high", "low"))
    previous_close = group["close"].shift()
    frame["ma10"] = group["close"].transform(lambda s: s.rolling(10).mean())
    frame["ma20"] = group["close"].transform(lambda s: s.rolling(20).mean())
    frame["ma60"] = group["close"].transform(lambda s: s.rolling(60).mean())
    frame["prior_high"] = group["high"].transform(lambda s: s.shift().rolling(20).max())
    frame["amount_prior20"] = group["amount"].transform(lambda s: s.shift().rolling(20).median())
    frame["amount_prev20"] = group["amount"].transform(lambda s: s.shift(5).rolling(20).median())
    frame["amount_last5"] = group["amount"].transform(lambda s: s.rolling(5).median())
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()], axis=1
    ).max(axis=1)
    frame["tr"] = true_range
    frame["atr20"] = group["tr"].transform(lambda s: s.shift().rolling(20).mean())
    current = frame.loc[frame["trade_date"].eq(signal_date)].copy()
    if current.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    current["previous_close"] = previous_close.loc[current.index]
    current["previous_ma10"] = group["ma10"].shift().loc[current.index]
    current["momentum5"] = (close / group["close"].shift(5) - 1).loc[current.index]
    current["momentum20"] = (close / group["close"].shift(20) - 1).loc[current.index]
    current["drawdown"] = current["close"] / current["prior_high"] - 1
    current["close_position"] = (current["close"] - current["low"]) / (
        current["high"] - current["low"]
    )
    current["amount_ratio"] = current["amount"] / current["amount_prior20"]
    current["contraction"] = current["amount_last5"] / current["amount_prev20"]
    current["breakout_atr"] = (current["close"] - current["prior_high"]) / current["atr20"]
    current["pullback_atr"] = (current["prior_high"] - current["close"]) / current["atr20"]
    current["reclaim_extension"] = (current["close"] - current["ma10"]) / current["atr20"]
    valid = (
        current["atr20"].gt(0)
        & current["amount_prior20"].gt(0)
        & current["amount_prev20"].gt(0)
        & current["high"].gt(current["low"])
        & current["ma60"].gt(0)
    )
    common = valid & current["ma20"].ge(current["ma60"])
    breakout = current.loc[
        common
        & current["ma20"].gt(current["ma60"])
        & current["momentum5"].le(0.20)
        & current["close"].gt(current["prior_high"])
        & current["amount_ratio"].ge(1)
        & current["close_position"].ge(0.60)
    ].copy()
    pullback = current.loc[
        common
        & current["close"].gt(current["ma60"])
        & current["drawdown"].between(-0.20, -0.03)
        & current["previous_close"].lt(current["previous_ma10"])
        & current["close"].ge(current["ma10"])
    ].copy()
    accumulation = current.loc[
        common
        & current["close"].lt(current["prior_high"])
        & current["drawdown"].between(-0.12, -0.015)
        & current["contraction"].ge(0.35)
        & current["contraction"].lt(1)
        & current["close_position"].ge(0.65)
    ].copy()
    candidates = []
    for name, subset, features in (
        ("trend_breakout", breakout, ("close_position", "momentum20", "breakout_atr")),
        (
            "strong_pullback_recovery",
            pullback,
            ("close_position", "pullback_atr", "reclaim_extension"),
        ),
        (
            "pre_breakout_accumulation",
            accumulation,
            ("pullback_atr", "close_position", "momentum20"),
        ),
    ):
        subset = subset.replace([np.inf, -np.inf], np.nan).dropna(subset=list(features)).copy()
        if subset.empty:
            continue
        inverse = {"breakout_atr", "pullback_atr", "reclaim_extension"}
        scores = [
            pd.Series(0.5, index=subset.index)
            if len(subset) == 1
            else (subset[column] * (-1 if column in inverse else 1))
            .rank(method="average")
            .sub(1)
            .div(len(subset) - 1)
            for column in features
        ]
        subset["score"] = pd.concat(scores, axis=1).mean(axis=1).mul(100).round(4)
        subset["strategy"] = name
        subset["entry_mode"] = (
            "next_next_day_open" if name == "pre_breakout_accumulation" else "next_day_open"
        )
        candidates.append(subset)
    if not candidates:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    result = pd.concat(candidates, ignore_index=True).rename(columns={"close": "signal_close"})
    result["priority"] = result["strategy"].map(
        {name: index for index, name in enumerate(STRATEGY_PRIORITY)}
    )
    result = result.sort_values(["priority", "score", "ts_code"], ascending=[True, False, True])
    if not keep_overlaps:
        result = result.drop_duplicates("ts_code")
    result = result.sort_values(["score", "ts_code"], ascending=[False, True])
    return result.loc[:, list(RESULT_COLUMNS)].reset_index(drop=True)
