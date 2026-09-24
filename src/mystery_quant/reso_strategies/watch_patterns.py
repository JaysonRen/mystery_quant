"""Evaluate source S4 squeeze and S5 signal-day repair as watch events."""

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
    "frozen_box_high",
)


def scan_watch_patterns(
    daily: pd.DataFrame,
    limits: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    excluded_codes: set[str] | None = None,
) -> pd.DataFrame:
    """Rank S4 and S5 observations without inventing next-day confirmations.

    Args:
        daily: Repository raw stock_daily bars.
        limits: Point-in-time stock_limit observations for the signal date.
        sessions: Observed sessions ending at ``as_of``.
        as_of: Signal-day close.
        excluded_codes: Known ST, delisted and suspended symbols.

    Returns:
        Separate watch-only events with their observed signal-day scores.
    """
    if daily.empty or len(sessions) < 121 or sessions[-1] != as_of:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(sessions[-121:]) & ~frame["ts_code"].isin(excluded_codes or set())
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
        & (frame["pre_close"] - previous).abs().le(0.01).where(previous.notna(), True)
    )
    complete = group["trade_date"].nunique().eq(121) & valid.groupby(frame["ts_code"]).all()
    frame = frame.loc[frame["ts_code"].isin(complete[complete].index)].copy()
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    group = frame.groupby("ts_code", sort=False)
    close, high, low = (frame[name] for name in ("close", "high", "low"))
    frame["ma20"] = group["close"].transform(lambda s: s.rolling(20).mean())
    frame["ma60"] = group["close"].transform(lambda s: s.rolling(60).mean())
    tr = pd.concat([high - low, (high - previous).abs(), (low - previous).abs()], axis=1).max(
        axis=1
    )
    frame["tr_pct"] = tr / frame["pre_close"]
    frame["atr20_prev"] = tr.groupby(frame["ts_code"]).transform(
        lambda s: s.shift().rolling(20).mean()
    )
    frame["atr14"] = tr.groupby(frame["ts_code"]).transform(lambda s: s.rolling(14).mean())
    frame["tr_recent5"] = frame.groupby("ts_code")["tr_pct"].transform(
        lambda s: s.rolling(5).mean()
    )
    frame["tr_prior20"] = frame.groupby("ts_code")["tr_pct"].transform(
        lambda s: s.shift(5).rolling(20).mean()
    )
    frame["amount_recent5"] = group["amount"].transform(lambda s: s.rolling(5).median())
    frame["amount_prior20"] = group["amount"].transform(lambda s: s.shift(5).rolling(20).median())
    frame["amount_ma20"] = group["amount"].transform(lambda s: s.rolling(20).mean())
    frame["prior_high20"] = group["high"].transform(lambda s: s.shift().rolling(20).max())
    frame["prior_low20"] = group["low"].transform(lambda s: s.shift().rolling(20).min())
    frame["low60"] = group["low"].transform(lambda s: s.rolling(60).min())
    today = frame.loc[frame["trade_date"].eq(as_of)].copy()
    today["ma20_slope5"] = (frame["ma20"] - group["ma20"].shift(5)).loc[today.index]
    today["ret5"] = (close / group["close"].shift(5) - 1).loc[today.index]
    today["ret20"] = (close / group["close"].shift(20) - 1).loc[today.index]
    spread = today["high"] - today["low"]
    today["close_position"] = (today["close"] - today["low"]) / spread
    today["lower_shadow"] = (today[["open", "close"]].min(axis=1) - today["low"]) / spread
    today["upper_shadow"] = (today["high"] - today[["open", "close"]].max(axis=1)) / spread
    today["bias20"] = today["close"] / today["ma20"] - 1
    today["amount_ratio"] = (
        today["amount"]
        / group["amount"].transform(lambda s: s.shift().rolling(20).median()).loc[today.index]
    )
    if not limits.empty:
        signal_limits = limits.copy()
        signal_limits["trade_date"] = pd.to_datetime(signal_limits["trade_date"]).dt.date
        signal_limits = signal_limits.loc[
            signal_limits["trade_date"].eq(as_of), ["ts_code", "down_limit"]
        ].drop_duplicates("ts_code")
        today = today.join(signal_limits.set_index("ts_code"), on="ts_code")
    else:
        today["down_limit"] = np.nan
    down_price = pd.to_numeric(today["down_limit"], errors="coerce")
    common = (
        spread.gt(0)
        & today["vol"].gt(0)
        & today["amount_ma20"].ge(30000)
        & today["amount_ratio"].gt(0)
        & today["atr20_prev"].gt(0)
    )
    s4 = today.loc[
        common
        & (today["prior_high20"] / today["prior_low20"] - 1).le(0.18)
        & today["tr_recent5"].lt(today["tr_prior20"])
        & today["amount_recent5"].lt(today["amount_prior20"])
        & today["close"].ge(today["ma20"] * 0.97)
        & today["ma20_slope5"].ge(0)
        & today["close"].ge(today["ma60"] * 0.95)
        & today["upper_shadow"].le(0.45)
        & (today["atr14"] / today["close"]).le(0.06)
    ].copy()
    s5 = today.loc[
        common
        & today["ret5"].le(-0.10)
        & today["bias20"].le(-0.10)
        & today["lower_shadow"].ge(0.35)
        & today["close_position"].ge(0.55)
        & today["amount_ratio"].ge(1.2)
        & (today["close"].gt(down_price) | down_price.isna())
        & (today["close"].ge(today["low60"] * 1.02) | today["lower_shadow"].ge(0.25))
    ].copy()
    matches = []
    for name, subset, features in (
        (
            "S4_volatility_squeeze",
            s4,
            ("inverse_box_width_atr", "close_position", "momentum20"),
        ),
        ("S5_panic_reversal", s5, ("close_position", "lower_shadow")),
    ):
        if subset.empty:
            continue
        subset["inverse_box_width_atr"] = (
            -(subset["prior_high20"] - subset["prior_low20"]) / subset["atr20_prev"]
        )
        subset["momentum20"] = subset["ret20"]
        subset = subset.replace([np.inf, -np.inf], np.nan).dropna(subset=list(features))
        if subset.empty:
            continue
        ranks = [
            pd.Series(0.5, index=subset.index)
            if len(subset) == 1
            else (subset[feature].rank(method="average") - 1) / (len(subset) - 1)
            for feature in features
        ]
        subset["score"] = pd.concat(ranks, axis=1).mean(axis=1).mul(100).round(4)
        subset["strategy"] = name
        subset["event"] = (
            "squeeze_watch" if name == "S4_volatility_squeeze" else "signal_day_repair"
        )
        subset["state"] = "watch"
        subset["frozen_box_high"] = (
            subset["prior_high20"] if name == "S4_volatility_squeeze" else np.nan
        )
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


def confirm_squeeze(
    previous_watch: pd.DataFrame,
    daily: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    excluded_codes: set[str] | None = None,
) -> pd.DataFrame:
    """Confirm yesterday's frozen S4 box using only today's closing evidence.

    Args:
        previous_watch: S4 observations frozen at the preceding session close.
        daily: Repository raw bars ending at ``as_of``.
        sessions: Observed trading sessions ending at ``as_of``.
        as_of: Confirmation session.
        excluded_codes: Known unavailable symbols on the confirmation date.

    Returns:
        Confirmed S4 research signals dated on their actual confirmation day.
    """
    if previous_watch.empty or len(sessions) < 2 or sessions[-1] != as_of:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    watch = previous_watch.loc[
        previous_watch["strategy"].eq("S4_volatility_squeeze")
        & pd.to_datetime(previous_watch["trade_date"]).dt.date.eq(sessions[-2])
        & ~previous_watch["ts_code"].isin(excluded_codes or set())
    ].copy()
    if watch.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    bars = daily.loc[daily["ts_code"].isin(watch["ts_code"])].copy()
    bars["trade_date"] = pd.to_datetime(bars["trade_date"]).dt.date
    bars = bars.sort_values(["ts_code", "trade_date"])
    bars["amount"] = pd.to_numeric(bars["amount"], errors="coerce")
    bars["close"] = pd.to_numeric(bars["close"], errors="coerce")
    group = bars.groupby("ts_code", sort=False)
    bars["prior_amount20"] = group["amount"].transform(
        lambda values: values.shift().rolling(20).median()
    )
    bars["ma20"] = group["close"].transform(lambda values: values.rolling(20).mean())
    today = bars.loc[bars["trade_date"].eq(as_of)].drop_duplicates("ts_code")
    confirmed = watch.merge(
        today[["ts_code", "close", "amount", "vol", "prior_amount20", "ma20"]],
        on="ts_code",
        how="inner",
    )
    for column in ("frozen_box_high", "vol"):
        confirmed[column] = pd.to_numeric(confirmed[column], errors="coerce")
    confirmed = confirmed.loc[
        confirmed["close"].gt(confirmed["frozen_box_high"])
        & confirmed["close"].gt(confirmed["ma20"])
        & confirmed["amount"].gt(confirmed["prior_amount20"])
        & confirmed["vol"].gt(0)
    ].copy()
    confirmed["trade_date"] = as_of
    confirmed["signal_close"] = confirmed["close"]
    confirmed["event"] = "squeeze_confirmed"
    confirmed["state"] = "research_candidate"
    return confirmed.loc[:, list(RESULT_COLUMNS)].reset_index(drop=True)
