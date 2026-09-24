"""Replay the source B1 direct scanner as an isolated historical baseline."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from mystery_quant.reso_strategies.b1_candidate import _with_indicators

RESULT_COLUMNS = (
    "trade_date",
    "ts_code",
    "strategy",
    "score",
    "signal_close",
    "j_value",
    "j_quantile",
    "weekly_bullish",
    "max_volume_bullish",
    "state",
)


def _legacy_score(
    frame: pd.DataFrame, breadth: float, j_threshold: float, q_threshold: float
) -> pd.Series:
    j_depth = ((j_threshold - frame["j"]) / max(j_threshold, 1)).clip(0, 1)
    base = 18 + 22 * j_depth + np.where(frame["j"].le(j_threshold * 0.5), 4, 0)
    q_depth = ((q_threshold - frame["j_quantile"]) / max(q_threshold, 0.01)).clip(0, 1)
    base += np.where(frame["j_quantile"].le(q_threshold), 6 + 6 * q_depth, 0)
    score = pd.Series(base, index=frame.index).clip(upper=45)
    score += np.select([frame["vcr"].lt(0.7), frame["vcr"].lt(0.9)], [8, 4], default=0)
    score += np.select([frame["bvs"].gt(1.5), frame["bvs"].gt(1.15)], [10, 5], default=0)
    score += np.where(frame["vpd"].lt(0), 7, 0)
    score += np.select(
        [frame["hv20"].lt(0.4), frame["hv20"].lt(0.5), frame["hv20"].lt(0.6)],
        [10, 6, 3],
        default=0,
    )
    score += 5 if breadth > 0.50 else 3 if breadth > 0.35 else 0
    return pd.Series(score.clip(upper=100).round(4), index=frame.index)


def scan_b1_legacy(
    daily: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    regime: str,
    breadth: float,
    excluded_codes: set[str] | None = None,
    basic: pd.DataFrame | None = None,
    limits: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Score historical B1 direct signals without persisting source SQLite rows.

    Args:
        daily: Repository raw daily bars, including the 260-session warmup.
        sessions: Observed trading sessions through the signal date.
        as_of: Signal date.
        regime: Reconstructed market state.
        breadth: Signal-day observed advancing breadth.
        excluded_codes: Known ST, delisted or suspended symbols.
        basic: Point-in-time stock basic snapshot for listing dates.
        limits: Signal-day registered up and down limit prices.

    Returns:
        Historical baseline scores; no new trade or recommendation is created.
    """
    if (
        daily.empty
        or len(sessions) < 140
        or sessions[-1] != as_of
        or regime in {"risk_off", "panic", "unknown"}
        or breadth < 0.25
        or limits is None
        or limits.empty
    ):
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(sessions[-260:]) & ~frame["ts_code"].isin(excluded_codes or set())
    ].sort_values(["ts_code", "trade_date"])
    for column in ("open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    previous = frame.groupby("ts_code")["close"].shift()
    valid = (
        frame[["open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"]]
        .notna()
        .all(axis=1)
        & frame["low"].gt(0)
        & frame["high"].ge(frame[["open", "close"]].max(axis=1))
        & frame["low"].le(frame[["open", "close"]].min(axis=1))
        & (frame["pre_close"] - previous).abs().le(0.01).where(previous.notna(), True)
    )
    recent = frame.loc[frame["trade_date"].isin(sessions[-140:])]
    complete = (
        recent.groupby("ts_code")["trade_date"].nunique().eq(140)
        & valid.loc[recent.index].groupby(recent["ts_code"]).all()
    )
    frame = frame.loc[frame["ts_code"].isin(complete[complete].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = _with_indicators(frame)
    group = frame.groupby("ts_code", sort=False)
    frame["average_amount43"] = group["amount"].transform(lambda s: s.rolling(43).mean())
    vol = frame["vol"].replace(0, np.nan)
    frame["vcr"] = group["vol"].transform(lambda s: s.rolling(5).mean()) / group["vol"].transform(
        lambda s: s.rolling(20).mean()
    )
    frame["bvs"] = vol / group["vol"].transform(lambda s: s.rolling(20).mean())
    volume_change = vol / group["vol"].shift(5) - 1
    frame["vpd"] = (frame["close"] / group["close"].shift(5) - 1) / volume_change.where(
        volume_change.abs().gt(0.02)
    )
    j_history = group.tail(120).loc[:, ["ts_code", "j"]]
    latest_j = frame.loc[frame["trade_date"].eq(as_of), ["ts_code", "j"]].set_index("ts_code")
    quantile = (
        j_history.assign(below=lambda data: data["j"].le(data["ts_code"].map(latest_j["j"])))
        .groupby("ts_code")["below"]
        .mean()
    )
    today = frame.loc[frame["trade_date"].eq(as_of)].copy()
    today["j_quantile"] = today["ts_code"].map(quantile)
    today = today.loc[
        today["close"].between(5, 80)
        & today["vol"].gt(0)
        & today["amount"].gt(0)
        & today["average_amount43"].ge(50000)
        & today["hv20"].le(0.75)
    ].copy()
    if basic is not None and not basic.empty:
        listings = basic.loc[:, ["ts_code", "list_date"]].drop_duplicates("ts_code")
        listed = today["ts_code"].map(listings.set_index("ts_code")["list_date"])
        listed = pd.to_datetime(listed, errors="coerce")
        today = today.loc[listed.isna() | (pd.Timestamp(as_of) - listed).ge(timedelta(days=60))]
    limits = limits.loc[:, ["ts_code", "up_limit", "down_limit"]].drop_duplicates("ts_code")
    today = today.merge(limits, on="ts_code", how="left")
    today = today.loc[
        today["up_limit"].notna()
        & today["down_limit"].notna()
        & today["close"].sub(pd.to_numeric(today["up_limit"])).abs().gt(0.005)
        & today["close"].sub(pd.to_numeric(today["down_limit"])).abs().gt(0.005)
    ].copy()
    if today.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    j_threshold, q_threshold = (20.0, 0.15) if regime == "risk_on" else (12.0, 0.08)
    strict = today["close"].gt(today["zxdkx"]) & today["zxdq"].gt(today["zxdkx"])
    relaxed = today["close"].ge(today["zxdkx"] * 0.97) & today["zxdq"].ge(today["zxdkx"] * 0.985)
    today = today.loc[
        (today["j"].lt(j_threshold) | today["j_quantile"].le(q_threshold)) & (strict | relaxed)
    ].copy()
    if today.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    today["weekly_bullish"] = False
    today["max_volume_bullish"] = False
    for code, history in frame.loc[frame["ts_code"].isin(today["ts_code"])].groupby("ts_code"):
        weekly = (
            history.set_index(pd.to_datetime(history["trade_date"]))["close"]
            .resample("W-FRI")
            .last()
            .dropna()
        )
        if len(history) >= 100 and len(weekly) >= 20:
            averages = [weekly.rolling(length).mean().iloc[-1] for length in (5, 10, 20)]
            today.loc[today["ts_code"].eq(code), "weekly_bullish"] = bool(
                averages[0] > averages[1] > averages[2]
            )
        recent_vol = history.tail(43)
        peak = recent_vol.loc[recent_vol["vol"].idxmax()]
        today.loc[today["ts_code"].eq(code), "max_volume_bullish"] = bool(
            peak["close"] >= peak["open"]
        )
    today["score"] = _legacy_score(today, breadth, j_threshold, q_threshold)
    today = today.loc[today["score"].ge(50)].copy()
    today["strategy"] = "B1_TREND_OVERSOLD"
    today["state"] = "historical_baseline_only"
    return (
        today.rename(columns={"close": "signal_close", "j": "j_value"})
        .loc[:, list(RESULT_COLUMNS)]
        .sort_values(["score", "ts_code"], ascending=[False, True])
        .reset_index(drop=True)
    )
