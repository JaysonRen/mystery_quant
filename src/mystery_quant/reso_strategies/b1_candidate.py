"""Evaluate the reso_quant B1 price-structure candidate on raw daily bars."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd


def _rolling_by_symbol(frame: pd.DataFrame, column: str, window: int, kind: str) -> pd.Series:
    group = frame.groupby("ts_code", sort=False)[column]
    if kind == "mean":
        return group.transform(lambda values: values.rolling(window).mean())
    if kind == "min":
        return group.transform(lambda values: values.rolling(window).min())
    if kind == "max":
        return group.transform(lambda values: values.rolling(window).max())
    return group.transform(lambda values: values.rolling(window).median())


def _with_indicators(frame: pd.DataFrame) -> pd.DataFrame:
    group = frame.groupby("ts_code", sort=False)
    close = frame["close"]
    lowest = _rolling_by_symbol(frame, "low", 9, "min")
    highest = _rolling_by_symbol(frame, "high", 9, "max")
    rsv = ((close - lowest) / (highest - lowest).replace(0, np.nan) * 100).clip(0, 100)
    frame["k"] = rsv.groupby(frame["ts_code"]).transform(
        lambda values: values.ewm(alpha=1 / 3, adjust=False, ignore_na=True).mean()
    )
    frame["d"] = frame.groupby("ts_code", sort=False)["k"].transform(
        lambda values: values.ewm(alpha=1 / 3, adjust=False, ignore_na=True).mean()
    )
    frame["j"] = 3 * frame["k"] - 2 * frame["d"]
    frame["zxdq"] = group["close"].transform(
        lambda values: values.ewm(span=14, adjust=False).mean().ewm(span=28, adjust=False).mean()
    )
    frame["ma10"] = _rolling_by_symbol(frame, "close", 10, "mean")
    frame["ma20"] = _rolling_by_symbol(frame, "close", 20, "mean")
    frame["ma60"] = _rolling_by_symbol(frame, "close", 60, "mean")
    frame["zxdkx"] = (
        sum(_rolling_by_symbol(frame, "close", window, "mean") for window in (14, 28, 57, 114)) / 4
    )
    frame["previous_close"] = group["close"].shift()
    frame["prior_low60"] = group["low"].transform(lambda values: values.shift().rolling(60).min())
    frame["previous_j"] = group["j"].shift()
    frame["ret10"] = close / group["close"].shift(10) - 1
    frame["prior_amount20"] = group["amount"].transform(
        lambda values: values.shift().rolling(20).median()
    )
    frame["amount_ma20"] = _rolling_by_symbol(frame, "amount", 20, "mean")
    returns = close / frame["previous_close"] - 1
    frame["hv20"] = returns.groupby(frame["ts_code"]).transform(
        lambda values: values.rolling(20).std()
    ) * np.sqrt(252)
    return frame


def _j_quantile(frame: pd.DataFrame, as_of: date) -> pd.Series:
    last = frame.loc[frame["trade_date"].eq(as_of), ["ts_code", "j"]].set_index("ts_code")
    history = frame.groupby("ts_code", sort=False).tail(121)
    history = history.loc[history["trade_date"].lt(as_of)].copy()
    current = history["ts_code"].map(last["j"])
    history["less"] = history["j"].lt(current)
    history["equal"] = history["j"].eq(current)
    history["valid"] = history["j"].notna()
    counts = history.groupby("ts_code")[["less", "equal", "valid"]].sum()
    return ((counts["less"] + 0.5 * counts["equal"]) / 120).where(counts["valid"].eq(120))


def scan_b1_candidate(
    daily: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    regime: str,
    excluded_codes: set[str] | None = None,
    limit: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Select B1 trend, bottom and panic candidates using source P0/P1 rules.

    Args:
        daily: Repository raw stock_daily rows, including at least 140 sessions.
        sessions: Actual market sessions ending on the requested date.
        as_of: Exact research signal date.
        regime: Observed unified market state or ``unknown``.
        excluded_codes: Known ST, delisted or suspended symbols.
        limit: Raw price-limit rows on the signal date.

    Returns:
        Ranked research candidates; unknown or incomplete evidence yields no signal.
    """
    columns = ("trade_date", "ts_code", "strategy", "matched", "score", "signal_close", "state")
    if daily.empty or len(sessions) < 140 or sessions[-1] != as_of:
        return pd.DataFrame(columns=columns)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(sessions[-260:]) & ~frame["ts_code"].isin(excluded_codes or set())
    ].sort_values(["ts_code", "trade_date"])
    for column in ("open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame.empty:
        return pd.DataFrame(columns=columns)
    previous = frame.groupby("ts_code")["close"].shift()
    valid = (
        frame[["open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"]]
        .notna()
        .all(axis=1)
        & frame["close"].gt(0)
        & frame["pre_close"].gt(0)
        & (frame["pre_close"] - previous).abs().le(0.0100001).where(previous.notna(), True)
    )
    window = frame.loc[frame["trade_date"].isin(sessions[-140:])].copy()
    window["valid"] = valid.loc[window.index]
    complete = (
        window.groupby("ts_code")["trade_date"].nunique().eq(140)
        & window.groupby("ts_code")["valid"].all()
    )
    frame = frame.loc[frame["ts_code"].isin(complete[complete].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=columns)
    group = frame.groupby("ts_code", sort=False)
    rsv_range = group["high"].transform(lambda values: values.rolling(9).max()) - group[
        "low"
    ].transform(lambda values: values.rolling(9).min())
    recent_rsv = frame["trade_date"].isin(sessions[-121:])
    valid_rsv = rsv_range.loc[recent_rsv].gt(0).groupby(frame.loc[recent_rsv, "ts_code"]).all()
    frame = frame.loc[frame["ts_code"].isin(valid_rsv[valid_rsv].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=columns)
    frame = _with_indicators(frame)
    quantile = _j_quantile(frame, as_of)
    today = frame.loc[frame["trade_date"].eq(as_of)].copy()
    today["j_quantile"] = today["ts_code"].map(quantile)
    day_range = today["high"] - today["low"]
    today["close_position"] = (today["close"] - today["low"]) / day_range
    today["lower_shadow"] = (today[["open", "close"]].min(axis=1) - today["low"]) / day_range
    today["bias20"] = today["close"] / today["ma20"] - 1
    today["support_distance"] = (today["close"] / today["prior_low60"] - 1).abs()
    today["amount_ratio"] = today["amount"] / today["prior_amount20"]
    one_word = today[["open", "high", "low", "close"]].nunique(axis=1).eq(1)
    if limit is not None and not limit.empty:
        limits = limit.loc[:, ["ts_code", "up_limit", "down_limit"]].drop_duplicates("ts_code")
        today = today.merge(limits, on="ts_code", how="left")
        limit_price = today["close"].sub(
            pd.to_numeric(today["up_limit"], errors="coerce")
        ).abs().le(0.005) | today["close"].sub(
            pd.to_numeric(today["down_limit"], errors="coerce")
        ).abs().le(0.005)
        today = today.loc[~(one_word & (limit_price | today["up_limit"].isna()))].copy()
        day_range = today["high"] - today["low"]
    else:
        today = today.loc[~one_word].copy()
        day_range = today["high"] - today["low"]
    is_consistent = (
        ((today["close"] / today["pre_close"] - 1) * 100 - today["pct_chg"]).abs().le(0.1)
    )
    gates = (
        today["close"].between(2, 80)
        & today["vol"].gt(0)
        & today["amount"].gt(0)
        & today["prior_amount20"].gt(0)
        & today["amount_ma20"].ge(25000)
        & today["close"].mul(100).le(5000)
        & day_range.gt(0)
        & today["ma20"].gt(0)
        & today["ma60"].gt(0)
        & today["hv20"].notna()
        & today["j_quantile"].notna()
        & is_consistent
    )
    today = today.loc[gates].copy()
    if today.empty:
        return pd.DataFrame(columns=columns)
    j_threshold = {"risk_on": 20, "neutral": 12}.get(regime, 15)
    q_threshold = {"risk_on": 0.15, "neutral": 0.08}.get(regime, 0.10)
    trend = (
        (today["j"].lt(j_threshold) | today["j_quantile"].le(q_threshold))
        & today["close"].gt(today["zxdkx"])
        & today["zxdq"].gt(today["zxdkx"])
        & today["close"].gt(today["previous_close"])
        & today["j"].gt(today["previous_j"])
    )
    bottom = (
        today["ret10"].between(-0.22, 0.05)
        & today["bias20"].between(-0.18, 0.04)
        & today["low"].ge(today["prior_low60"])
        & today["close"].gt(today["previous_close"])
    )
    today = today.loc[trend | bottom].copy()
    if today.empty:
        return pd.DataFrame(columns=columns)
    trend, bottom = trend.loc[today.index], bottom.loc[today.index]
    is_panic = regime in {"risk_off", "panic"}
    today["strategy"] = np.where(trend, "B1_TREND_OVERSOLD", "B1_BOTTOM_REVERSAL")
    today["matched"] = today["strategy"].map(lambda name: [name])
    if is_panic:
        today.loc[bottom, "matched"] = today.loc[bottom, "matched"].map(
            lambda names: [*names, "B1_PANIC_REVERSAL_EXP"]
        )
    today["state"] = np.where(
        bottom & ~trend,
        "watch",
        "actionable_after_confirmation",
    )
    if is_panic or regime == "unknown":
        today["state"] = "watch"
    today["inverse_j_quantile"] = -today["j_quantile"]
    today["inverse_hv20"] = -today["hv20"]
    today["inverse_support_distance"] = -today["support_distance"]
    scores = []
    for strategy, subset in today.groupby("strategy", sort=False):
        features = (
            ("inverse_j_quantile", "close_position", "inverse_hv20")
            if strategy == "B1_TREND_OVERSOLD"
            else ("close_position", "lower_shadow", "inverse_support_distance")
        )
        subset = subset.replace([np.inf, -np.inf], np.nan).dropna(subset=list(features)).copy()
        if subset.empty:
            continue
        ranks = [
            pd.Series(0.5, index=subset.index)
            if len(subset) == 1
            else (subset[feature].rank(method="average") - 1) / (len(subset) - 1)
            for feature in features
        ]
        subset["score"] = pd.concat(ranks, axis=1).mean(axis=1).mul(100).round(4)
        scores.append(subset)
    if not scores:
        return pd.DataFrame(columns=columns)
    result = pd.concat(scores).rename(columns={"close": "signal_close"})
    return (
        result.loc[:, list(columns)]
        .sort_values(["score", "ts_code"], ascending=[False, True])
        .reset_index(drop=True)
    )
