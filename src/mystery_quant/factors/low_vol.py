"""Past-only adjacent market-date volatility and liquidity qualification."""

from datetime import date

import numpy as np
import pandas as pd


def qualifications(
    daily: pd.DataFrame,
    factors: pd.DataFrame,
    suspensions: pd.DataFrame,
    status: pd.DataFrame,
    calendar: tuple[date, ...],
    day: date,
) -> pd.DataFrame:
    """Estimate 126 returns from 127 dates, never bridging missing stock rows."""
    window = tuple(value for value in calendar if value <= day)[-127:]
    positions = {value: i for i, value in enumerate(window)}
    frame = daily.loc[
        daily.trade_date.isin(window), ["trade_date", "ts_code", "close", "amount"]
    ].copy()
    frame = frame.loc[frame.ts_code.str.fullmatch(r"(?:00\d{4}\.SZ|60\d{4}\.SH)")]
    frame = frame.merge(
        factors[["trade_date", "ts_code", "adj_factor"]],
        how="left",
        on=["trade_date", "ts_code"],
        validate="one_to_one",
    )
    frame = frame.sort_values(["ts_code", "trade_date"])
    for column in ("close", "amount", "adj_factor"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame.loc[~np.isfinite(frame[column]) | frame[column].le(0), column] = np.nan
    blocked = suspensions.loc[suspensions.suspend_type.astype(str).str.upper().eq("S")]
    blocked_keys = set(zip(blocked.trade_date, blocked.ts_code, strict=True))
    frame["suspended"] = [
        (d, c) in blocked_keys for d, c in zip(frame.trade_date, frame.ts_code, strict=True)
    ]
    frame["position"] = frame.trade_date.map(positions)
    frame["adjusted"] = frame.close * frame.adj_factor
    prior = frame.groupby("ts_code")[["position", "adjusted"]].shift(1)
    frame["return"] = (frame.adjusted / prior.adjusted - 1).where(
        frame.position.sub(prior.position).eq(1) & frame.amount.notna() & ~frame.suspended
    )
    frame.loc[~np.isfinite(frame["return"]), "return"] = np.nan
    moments = frame.groupby("ts_code")["return"].agg(valid_returns="count", volatility="std")
    moments.loc[~np.isfinite(moments.volatility), "volatility"] = np.nan
    liquid = frame.loc[frame.trade_date.isin(window[-20:])].copy()
    liquid.loc[liquid.suspended, "amount"] = np.nan
    amounts = liquid.groupby("ts_code").amount.agg(
        amount_observations="count", amount_median="median"
    )
    current = frame.loc[frame.trade_date.eq(day), ["trade_date", "ts_code", "close", "adj_factor"]]
    result = (
        current.merge(moments, on="ts_code")
        .merge(amounts, on="ts_code")
        .merge(status, on=["trade_date", "ts_code"], how="left", validate="one_to_one")
        .rename(columns={"trade_date": "signal_date"})
    )
    result["amount_median_yuan"] = result.amount_median * 1000
    result["missing_returns"] = 126 - result.valid_returns
    result["quality_reason"] = np.select(
        [
            result.st_status.eq("flagged"),
            result.suspension_status.eq("blocked"),
            ~result.st_status.eq("clear") | ~result.suspension_status.eq("clear"),
            result.close.isna() | result.adj_factor.isna(),
            result.close.lt(3),
            result.amount_observations.lt(15),
            result.amount_median_yuan.lt(50_000_000),
            result.valid_returns.lt(100),
            result.volatility.isna() | result.volatility.le(0),
        ],
        [
            "st",
            "suspended",
            "status_unknown",
            "price_factor_unknown",
            "price_below_min",
            "amount_insufficient",
            "illiquid",
            "history_insufficient",
            "nonpositive_volatility",
        ],
        default="qualified",
    )
    result["qualified"] = result.quality_reason.eq("qualified")
    for variant, column, ascending in (
        ("low_vol", "volatility", True),
        ("liquidity", "amount_median_yuan", False),
    ):
        ranked = result.loc[result.qualified].sort_values(
            [column, "ts_code"], ascending=[ascending, True]
        )
        result[variant + "_rank"] = pd.Series(range(1, len(ranked) + 1), index=ranked.index)
    return result.sort_values("ts_code").reset_index(drop=True)
