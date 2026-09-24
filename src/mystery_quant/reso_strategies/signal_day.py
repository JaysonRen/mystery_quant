"""Evaluate source S1, S2 and S7 signal-day patterns from repository raw bars."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

RESULT_COLUMNS = ("trade_date", "ts_code", "strategy", "score", "signal_close", "state")


def _rank(subset: pd.DataFrame, features: tuple[str, ...]) -> pd.Series:
    ranks = [
        pd.Series(0.5, index=subset.index)
        if len(subset) == 1
        else (subset[feature].rank(method="average") - 1) / (len(subset) - 1)
        for feature in features
    ]
    return pd.concat(ranks, axis=1).mean(axis=1).mul(100).round(4)


def scan_signal_day(
    daily: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    excluded_codes: set[str] | None = None,
) -> pd.DataFrame:
    """Return distinct source S1, S2 and S7 research candidates.

    Args:
        daily: Raw OHLCV and reference prices from the repository.
        sessions: Observed market sessions ending on ``as_of``.
        as_of: Signal date; only information through this close is used.
        excluded_codes: Known ST, delisted and suspended symbols.

    Returns:
        Per-strategy candidate rows, including separate overlaps for audit.
    """
    if daily.empty or len(sessions) < 121 or sessions[-1] != as_of:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    dates = sessions[-121:]
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(dates) & ~frame["ts_code"].isin(excluded_codes or set())
    ].sort_values(["ts_code", "trade_date"])
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    group = frame.groupby("ts_code", sort=False)
    for column in ("open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    previous = group["close"].shift()
    valid = (
        frame[["open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"]]
        .notna()
        .all(axis=1)
        & frame["low"].gt(0)
        & frame["high"].ge(frame[["open", "close"]].max(axis=1))
        & frame["low"].le(frame[["open", "close"]].min(axis=1))
        & frame["vol"].ge(0)
        & (frame["pre_close"] - previous).abs().le(0.01).where(previous.notna(), True)
    )
    complete = group["trade_date"].nunique().eq(121) & valid.groupby(frame["ts_code"]).all()
    frame = frame.loc[frame["ts_code"].isin(complete[complete].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    group = frame.groupby("ts_code", sort=False)
    close, high, low = (frame[name] for name in ("close", "high", "low"))
    for window in (5, 10, 20, 60):
        frame[f"ma{window}"] = group["close"].transform(
            lambda s, length=window: s.rolling(length).mean()
        )
    for window in (20, 60):
        frame[f"prior_high{window}"] = group["high"].transform(
            lambda s, length=window: s.shift().rolling(length).max()
        )
    frame["prior_amount20"] = group["amount"].transform(lambda s: s.shift().rolling(20).mean())
    frame["amount_ma20"] = group["amount"].transform(lambda s: s.rolling(20).mean())
    previous = group["close"].shift()
    tr = pd.concat([high - low, (high - previous).abs(), (low - previous).abs()], axis=1).max(
        axis=1
    )
    frame["tr"] = tr
    frame["atr20_prev"] = frame.groupby("ts_code")["tr"].transform(
        lambda s: s.shift().rolling(20).mean()
    )
    low5 = group["low"].transform(lambda s: s.rolling(5).min())
    max_close5 = group["close"].transform(lambda s: s.rolling(5).max())
    dk5 = ((close - low5) / (max_close5 - low5).replace(0, np.nan) * 100).clip(0, 100)
    frame["dk5"] = dk5
    frame["dk5_low"] = ((low - low5) / (max_close5 - low5).replace(0, np.nan) * 100).clip(0, 100)
    low30 = group["low"].transform(lambda s: s.rolling(30).min())
    max_close30 = group["close"].transform(lambda s: s.rolling(30).max())
    frame["dk30"] = ((close - low30) / (max_close30 - low30).replace(0, np.nan) * 100).clip(0, 100)
    frame["dk5_drop3"] = frame.groupby("ts_code")["dk5"].shift(3) - dk5
    today = frame.loc[frame["trade_date"].eq(as_of)].copy()
    group = frame.groupby("ts_code", sort=False)
    today["previous_close"] = group["close"].shift().loc[today.index]
    today["previous_ma10"] = group["ma10"].shift().loc[today.index]
    today["ma20_slope5"] = (frame["ma20"] - group["ma20"].shift(5)).loc[today.index]
    for window in (3, 5, 20, 60):
        today[f"ret{window}"] = (close / group["close"].shift(window) - 1).loc[today.index]
    today["rps20"] = today["ret20"].rank(pct=True).mul(100)
    today["rps60"] = today["ret60"].rank(pct=True).mul(100)
    today["max_ret20"] = (
        (frame["pct_chg"] / 100)
        .groupby(frame["ts_code"])
        .transform(lambda s: s.rolling(20).max())
        .loc[today.index]
    )
    spread = today["high"] - today["low"]
    today["close_position"] = (today["close"] - today["low"]) / spread
    today["lower_shadow"] = (today[["open", "close"]].min(axis=1) - today["low"]) / spread
    today["upper_shadow"] = (today["high"] - today[["open", "close"]].max(axis=1)) / spread
    today["amount_ratio"] = today["amount"] / today["prior_amount20"]
    today["drawdown"] = today["close"] / today["prior_high20"] - 1
    today["pullback_atr"] = (today["prior_high20"] - today["close"]) / today["atr20_prev"]
    today["reclaim_extension"] = (today["close"] - today["ma10"]) / today["atr20_prev"]
    today["breakout_atr"] = (today["close"] - today["prior_high20"]) / today["atr20_prev"]
    common = (
        spread.gt(0)
        & today["atr20_prev"].gt(0)
        & today["prior_amount20"].gt(0)
        & today["amount_ma20"].ge(30000)
        & today["vol"].gt(0)
        & today["ret60"].notna()
    )
    s1 = today.loc[
        common
        & today["ma5"].gt(today["ma10"])
        & today["ma10"].gt(today["ma20"])
        & today["close"].gt(today["ma20"])
        & today["close"].ge(today["prior_high60"] * 0.97)
        & today["close"].gt(today["prior_high20"])
        & today["rps20"].ge(80)
        & today["rps60"].ge(70)
        & today["amount_ratio"].ge(1.15)
        & today["close_position"].ge(0.60)
        & today["upper_shadow"].le(0.45)
        & today["ret3"].le(0.18)
        & today["ret5"].le(0.28)
    ].copy()
    s2 = today.loc[
        common
        & today["close"].gt(today["ma60"] * 0.97)
        & today["ma20"].gt(today["ma60"])
        & today["ma20_slope5"].gt(0)
        & today["rps60"].ge(65)
        & today["max_ret20"].ge(0.12)
        & today["drawdown"].between(-0.12, -0.03)
        & today["previous_close"].lt(today["previous_ma10"])
        & today["close"].ge(today["ma10"])
        & today["upper_shadow"].le(0.45)
        & ~(today["amount_ratio"].gt(2.8) & today["close"].lt(today["open"]))
    ].copy()
    volume_ceiling = np.where(today["close"].ge(today["open"]), 2.2, 1.8)
    s7 = today.loc[
        common
        & today["close"].ge(today["ma20"] * 0.96)
        & today["ma20"].ge(today["ma60"] * 0.98)
        & (today["ret60"].ge(0) | today["rps60"].ge(60))
        & today["dk30"].ge(50)
        & (today["dk5"].le(20) | (today["dk5_low"].le(20) & today["dk5"].le(35)))
        & (today["dk5_drop3"].ge(35) | today["ret5"].between(-0.15, -0.03))
        & today["lower_shadow"].ge(0.20)
        & today["close_position"].ge(0.70)
        & today["amount_ratio"].le(pd.Series(volume_ceiling, index=today.index))
        & today["drawdown"].ge(-0.18)
        & today["upper_shadow"].le(0.50)
    ].copy()
    matches = []
    for name, subset, features in (
        (
            "S1_breakout_acceleration",
            s1,
            ("close_position", "momentum20", "inverse_breakout_atr"),
        ),
        (
            "S2_strong_pullback",
            s2,
            ("close_position", "inverse_pullback_atr", "inverse_reclaim_extension"),
        ),
        (
            "S7_wash_single_needle_20",
            s7,
            ("close_position", "lower_shadow", "inverse_pullback_atr"),
        ),
    ):
        if subset.empty:
            continue
        subset["momentum20"] = subset["ret20"]
        subset["inverse_breakout_atr"] = -subset["breakout_atr"]
        subset["inverse_pullback_atr"] = -subset["pullback_atr"]
        subset["inverse_reclaim_extension"] = -subset["reclaim_extension"]
        subset = subset.replace([np.inf, -np.inf], np.nan).dropna(subset=list(features))
        if subset.empty:
            continue
        subset["score"] = _rank(subset, features)
        subset["strategy"] = name
        subset["state"] = "watch" if name == "S1_breakout_acceleration" else "research_candidate"
        matches.append(subset)
    if not matches:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    return (
        pd.concat(matches)
        .rename(columns={"close": "signal_close"})
        .loc[:, list(RESULT_COLUMNS)]
        .sort_values(["strategy", "score", "ts_code"], ascending=[True, False, True])
        .reset_index(drop=True)
    )
