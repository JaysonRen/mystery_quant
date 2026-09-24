"""Evaluate the source S3 second-wave box on point-in-time raw observations."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

RESULT_COLUMNS = (
    "trade_date",
    "ts_code",
    "strategy",
    "event",
    "score",
    "signal_close",
    "state",
    "box_start",
    "box_end",
    "box_high",
)


def _box_candidate(history: pd.DataFrame, limits: pd.DataFrame) -> dict[str, object] | None:
    prices = history.reset_index(drop=True)
    if len(prices) != 121 or prices["trade_date"].nunique() != 121:
        return None
    previous = prices["close"].shift()
    valid = (
        prices[["open", "high", "low", "close", "pre_close", "amount", "vol"]].notna().all(axis=1)
        & prices["low"].gt(0)
        & prices["high"].ge(prices[["open", "close"]].max(axis=1))
        & prices["low"].le(prices[["open", "close"]].min(axis=1))
        & (prices["pre_close"] - previous).abs().le(0.01).where(previous.notna(), True)
    )
    if not valid.all():
        return None
    today = prices.iloc[-1]
    day_range = float(today["high"] - today["low"])
    if day_range <= 0 or float(today["vol"]) <= 0:
        return None
    amount_prior20 = float(prices["amount"].iloc[-21:-1].median())
    if amount_prior20 < 30000:
        return None
    true_range = pd.concat(
        [
            prices["high"] - prices["low"],
            (prices["high"] - prices["close"].shift()).abs(),
            (prices["low"] - prices["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr20 = float(true_range.iloc[-21:-1].mean())
    if atr20 <= 0:
        return None
    box = None
    for length in range(12, 7, -1):
        window = prices.iloc[-length - 1 : -1]
        upper, lower = float(window["high"].max()), float(window["low"].min())
        if lower > 0 and upper / lower - 1 <= 0.18:
            box = (window, upper, lower)
            break
    if box is None:
        return None
    window, upper, lower = box
    start = len(prices) - len(window) - 1
    wave = prices.iloc[start - 20 : start]
    baseline = float(prices["close"].iloc[start - 21])
    if len(wave) != 20 or baseline <= 0:
        return None
    wave_limits = wave[["trade_date", "close"]].merge(
        limits[["trade_date", "up_limit"]], on="trade_date", how="left", validate="one_to_one"
    )
    up_prices = pd.to_numeric(wave_limits["up_limit"], errors="coerce")
    limit_hits = wave_limits["close"].sub(up_prices).abs().le(0.005)
    if (
        not limit_hits.any()
        or float(wave["high"].max()) / baseline - 1 < 0.20
        or float(wave["high"].max()) <= float(wave["close"].iloc[0])
    ):
        return None
    last_hit = int(np.flatnonzero(limit_hits.to_numpy())[-1])
    if len(prices) - (start - 20 + last_hit) - 1 > 15:
        return None
    position = float((today["close"] - today["low"]) / day_range)
    upper_shadow = float((today["high"] - max(today["open"], today["close"])) / day_range)
    if position <= 0 or upper_shadow > 0.45:
        return None
    recent = prices.iloc[-5:]
    recent_range = (recent["high"] - recent["low"]).replace(0, np.nan)
    upper_flags = (
        (recent["high"] - recent[["open", "close"]].max(axis=1)) / recent_range >= 0.35
    ) & ((recent["close"] - recent["low"]) / recent_range < 0.55)
    if upper_flags.sum() >= 2:
        return None
    box_range = (window["high"] - window["low"]).replace(0, np.nan)
    bearish = (
        window["close"].lt(window["open"])
        & (window["close"] / window["pre_close"] - 1).le(-0.04)
        & window["amount"].ge(amount_prior20 * 1.5)
        & ((window["close"] - window["low"]) / box_range).lt(0.35)
    )
    if bearish.astype(int).rolling(2).sum().ge(2).any():
        return None
    distance = float(today["close"] / upper - 1)
    amount_ratio = float(today["amount"] / amount_prior20)
    prior5 = float(prices["amount"].iloc[-6:-1].median() / amount_prior20)
    event = None
    if -0.03 <= distance < 0 and float(today["close"]) >= (upper + lower) / 2 and prior5 < 1:
        event = "box_top_lurk"
    elif (
        0.005 <= distance <= 0.03
        and 1.2 <= amount_ratio <= 2.5
        and float(today["close"]) > float(today["open"])
        and upper_shadow <= 0.30
    ):
        event = "breakout_confirm"
    if event is None:
        return None
    return {
        "trade_date": today["trade_date"],
        "ts_code": today["ts_code"],
        "strategy": "S3_leader_second_wave",
        "event": event,
        "signal_close": float(today["close"]),
        "state": "watch" if event == "box_top_lurk" else "research_candidate",
        "box_start": window["trade_date"].iloc[0],
        "box_end": window["trade_date"].iloc[-1],
        "box_high": upper,
        "inverse_box_width_atr": -(upper - lower) / atr20,
        "close_position": position,
        "inverse_box_distance": -abs(distance),
    }


def scan_leader_wave(
    daily: pd.DataFrame,
    limits: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    excluded_codes: set[str] | None = None,
) -> pd.DataFrame:
    """Rank distinct S3 box-top observation and confirmed-breakout events.

    Args:
        daily: Raw repository daily bars.
        limits: Raw registered price-limit observations through ``as_of``.
        sessions: Observed market dates ending with ``as_of``.
        as_of: Signal date.
        excluded_codes: Known ST, delisted and suspended symbols.

    Returns:
        S3 candidates with frozen box identity and separate mode rankings.
    """
    if daily.empty or limits.empty or len(sessions) < 121 or sessions[-1] != as_of:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(sessions[-121:]) & ~frame["ts_code"].isin(excluded_codes or set())
    ].sort_values(["ts_code", "trade_date"])
    for column in ("open", "high", "low", "close", "pre_close", "vol", "amount"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    limits = limits.copy()
    limits["trade_date"] = pd.to_datetime(limits["trade_date"]).dt.date
    limit_groups = {code: data for code, data in limits.groupby("ts_code", sort=False)}
    candidates = []
    for code, history in frame.groupby("ts_code", sort=False):
        if code not in limit_groups:
            continue
        candidate = _box_candidate(history, limit_groups[code])
        if candidate is not None:
            candidates.append(candidate)
    if not candidates:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    result = pd.DataFrame(candidates)
    for _, subset in result.groupby("event", sort=False):
        rank = [
            pd.Series(0.5, index=subset.index)
            if len(subset) == 1
            else (subset[feature].rank(method="average") - 1) / (len(subset) - 1)
            for feature in ("inverse_box_width_atr", "close_position", "inverse_box_distance")
        ]
        result.loc[subset.index, "score"] = pd.concat(rank, axis=1).mean(axis=1).mul(100).round(4)
    return (
        result.loc[:, list(RESULT_COLUMNS)]
        .sort_values(["event", "score", "ts_code"], ascending=[True, False, True])
        .reset_index(drop=True)
    )
