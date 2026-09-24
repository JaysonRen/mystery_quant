"""Reconstruct source market-state inputs from registered raw observations."""

from __future__ import annotations

import numpy as np
import pandas as pd


def classify_market(daily: pd.DataFrame, limit: pd.DataFrame) -> str:
    """Replay the source unified market-state thresholds without database writes.

    Args:
        daily: Repository raw daily bars for at least 65 observed market sessions.
        limit: Registered raw daily price limits over the same period.

    Returns:
        risk_on, neutral, risk_off, panic or unknown if required evidence is absent.
    """
    if daily.empty or limit.empty:
        return "unknown"
    frame = daily.loc[:, ["ts_code", "trade_date", "close", "pct_chg", "amount", "vol"]].copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    recent_dates = sorted(frame["trade_date"].dropna().unique())[-65:]
    frame = frame.loc[frame["trade_date"].isin(recent_dates)].copy()
    frame = frame.sort_values(["ts_code", "trade_date"])
    for column in ("close", "pct_chg", "amount", "vol"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.loc[frame["vol"].gt(0) & frame["close"].gt(0) & frame["pct_chg"].notna()]
    group = frame.groupby("ts_code", sort=False)["close"]
    frame["ma20_prior"] = group.transform(lambda values: values.shift().rolling(20).mean())
    market = frame.groupby("trade_date").agg(
        total=("pct_chg", "count"),
        up=("pct_chg", lambda values: int(values.gt(0).sum())),
        down=("pct_chg", lambda values: int(values.lt(0).sum())),
        median=("pct_chg", "median"),
        average=("pct_chg", "mean"),
        amount=("amount", "sum"),
    )
    above = frame.assign(above=frame["close"].gt(frame["ma20_prior"]))
    market["above20"] = above.groupby("trade_date")["above"].sum() / market["total"]
    market["up_ratio"] = market["up"] / market["total"].replace(0, np.nan)
    market["amount_ratio"] = market["amount"] / market["amount"].rolling(20).mean()
    limits = limit.loc[:, ["ts_code", "trade_date", "up_limit", "down_limit"]].copy()
    limits["trade_date"] = pd.to_datetime(limits["trade_date"]).dt.date
    prices = frame.merge(limits, on=["ts_code", "trade_date"], how="left")
    up_limit = pd.to_numeric(prices["up_limit"], errors="coerce")
    down_limit = pd.to_numeric(prices["down_limit"], errors="coerce")
    prices["limit_up"] = prices["close"].sub(up_limit).abs().le(0.005)
    prices["limit_down"] = prices["close"].sub(down_limit).abs().le(0.005)
    counts = prices.groupby("trade_date")[["limit_up", "limit_down"]].sum()
    market = market.join(counts).sort_index()
    if len(market) < 60 or market.iloc[-2:]["total"].le(0).any():
        return "unknown"
    # 原始涨跌停分区没有任何观测时，不能把缺失解释成零次涨跌停
    if not set(market.index[59:]).issubset(set(limits["trade_date"])):
        return "unknown"
    state = "neutral"
    previous_candidate = "neutral"
    for row in market.iloc[59:].to_dict(orient="records"):
        up_ratio = float(row["up_ratio"])
        median = float(row["median"])
        amount_ratio = float(row["amount_ratio"])
        limit_up = float(row["limit_up"])
        limit_down = float(row["limit_down"])
        above20 = float(row["above20"])
        if pd.isna(median) or pd.isna(up_ratio) or pd.isna(amount_ratio):
            return "unknown"
        panic = sum((up_ratio < 0.30, median < -1.50, limit_down >= 80)) >= 2
        risk_on = (
            sum(
                (
                    up_ratio >= 0.58,
                    median >= 0.50,
                    amount_ratio >= 1.05,
                    limit_up >= 50,
                    above20 >= 0.55,
                )
            )
            >= 3
        )
        risk_off = (
            sum(
                (
                    up_ratio < 0.42,
                    median < -0.60,
                    limit_down >= 30,
                    above20 < 0.45,
                )
            )
            >= 2
        )
        candidate = (
            "panic" if panic else "risk_on" if risk_on else "risk_off" if risk_off else "neutral"
        )
        if candidate in ("panic", state, previous_candidate):
            state = candidate
        previous_candidate = candidate
    return state
