"""Past-only short relative drawdowns and main-board market conditions."""

from __future__ import annotations

import re
from datetime import date
from typing import cast

import numpy as np
import pandas as pd


def is_main(code: str) -> bool:
    """Recognize historical main-board codes without current stock metadata."""
    return re.fullmatch(r"00\d{4}\.SZ|60\d{4}\.SH", code) is not None


def market_daily(daily: pd.DataFrame, dates: tuple[date, ...]) -> pd.DataFrame:
    """Compute medians and breadth with zeros included in the finite denominator."""
    rows = daily.loc[daily.ts_code.map(is_main), ["trade_date", "pct_chg"]].copy()
    rows["return"] = pd.to_numeric(rows.pct_chg, errors="coerce") / 100
    rows.loc[~np.isfinite(rows["return"]), "return"] = np.nan
    grouped = rows.groupby("trade_date")["return"]
    result = pd.DataFrame(
        {
            "market_return": grouped.median(),
            "denominator": grouped.count(),
            "positive": grouped.apply(lambda x: int(x.gt(0).sum())),
            "invalid": grouped.size() - grouped.count(),
        }
    )
    result = result.reindex(pd.Index(dates, name="trade_date"))
    result["breadth"] = result.positive / result.denominator.replace(0, np.nan)
    return result.reset_index()


def market_features(market: pd.DataFrame) -> pd.DataFrame:
    """Accumulate a continuous market proxy; invalidate windows across unknown dates."""
    result = market.sort_values("trade_date").copy()
    valid = result.market_return.notna() & result.market_return.gt(-1)
    # 缺证日不制造价格变化，所有跨缺口的比较窗口另行置为未知。
    result["proxy"] = (1 + result.market_return.where(valid, 0)).cumprod()
    result["sma20"] = result.proxy.rolling(20, min_periods=20).mean()
    result["breadth5"] = result.breadth.rolling(5, min_periods=5).mean()
    known = valid.rolling(24, min_periods=24).sum().eq(24)
    result["market_e3"] = (result.proxy / result.proxy.shift(3) - 1).where(known)
    result["market_e20_prev"] = (result.proxy.shift(3) / result.proxy.shift(23) - 1).where(known)
    strong = result.proxy.gt(result.sma20) & result.breadth5.ge(0.55)
    weak = result.proxy.lt(result.sma20) & result.breadth5.le(0.45)
    result["state"] = np.select(
        [~known, strong, weak], ["unknown", "strong", "weak"], default="neutral"
    )
    return result


def build_features(
    raw: dict[str, pd.DataFrame],
    statuses: pd.DataFrame,
    calendar: tuple[date, ...],
    market: pd.DataFrame,
    start: date,
    end: date,
) -> pd.DataFrame:
    """Build narrow T-only features, retaining quality reasons for every observed stock."""
    daily = raw["raw.stock_daily"]
    daily = daily.loc[daily.ts_code.map(is_main)].copy()
    dates = tuple(day for day in calendar if raw["raw.stock_daily"].trade_date.min() <= day <= end)
    codes = sorted(daily.ts_code.unique())

    def wide(name: str, frame: pd.DataFrame = daily) -> pd.DataFrame:
        values = frame.pivot(index="trade_date", columns="ts_code", values=name)
        values = values.reindex(index=pd.Index(dates), columns=codes).apply(
            pd.to_numeric, errors="coerce"
        )
        return cast(pd.DataFrame, values.replace([np.inf, -np.inf], np.nan))

    factor = wide("adj_factor", raw["raw.stock_adj_factor"]).where(lambda x: x.gt(0))
    close, high, low, opened = (wide(name) for name in ("close", "high", "low", "open"))
    ok = low.gt(0) & high.ge(low) & opened.ge(low) & opened.le(high)
    ok &= close.ge(low) & close.le(high) & factor.notna()
    c, h, lo = (value.where(ok) * factor for value in (close, high, low))
    amount = wide("amount").where(lambda x: x.ge(0)) * 1000
    tr = pd.DataFrame(
        np.maximum.reduce(
            [
                (h - lo).to_numpy(),
                (h - c.shift(1)).abs().to_numpy(),
                (lo - c.shift(1)).abs().to_numpy(),
            ]
        ),
        index=c.index,
        columns=c.columns,
    )
    m = market.set_index("trade_date").reindex(dates)
    e3 = (c / c.shift(3) - 1).sub(m.market_e3, axis=0)
    e20 = (c.shift(3) / c.shift(23) - 1).sub(m.market_e20_prev, axis=0)
    fields = {
        "close_yuan": close,
        "signal_factor": factor,
        "window_valid": ok.rolling(61, min_periods=61).sum().eq(61),
        "amount_median20": amount.rolling(20, min_periods=20).median(),
        "liquidity_previous20": amount.shift(1).rolling(20, min_periods=20).median(),
        "e3": e3,
        "e20_prev": e20,
        "stop_ratio": (2 * tr.rolling(20, min_periods=20).mean() / c).clip(0.02, 0.06),
    }
    out = daily[["trade_date", "ts_code"]].rename(columns={"trade_date": "signal_date"})
    for name, frame in fields.items():
        indexed = cast(
            pd.Series,
            frame.rename_axis(index="signal_date", columns="ts_code").stack(future_stack=True),
        )
        out = out.join(indexed.rename(name), on=["signal_date", "ts_code"])
    states = statuses.rename(columns={"trade_date": "signal_date"})
    out = out.merge(states, on=["signal_date", "ts_code"], validate="one_to_one")
    out = out.merge(
        m[["state"]]
        .reset_index()
        .rename(columns={"index": "signal_date", "trade_date": "signal_date"}),
        on="signal_date",
        validate="many_to_one",
    )
    out["input_known"] = (
        out.window_valid
        & out[["e3", "e20_prev", "stop_ratio", "amount_median20", "liquidity_previous20"]]
        .notna()
        .all(axis=1)
        & out.st_status.ne("unknown")
        & out.suspension_status.ne("unknown")
        & out.state.ne("unknown")
    )
    out["qualified"] = (
        out.input_known
        & out.st_status.eq("clear")
        & out.suspension_status.eq("clear")
        & out.close_yuan.ge(3)
        & out.amount_median20.ge(50_000_000)
    )
    out["quality_reason"] = np.select(
        [~out.window_valid, ~out.input_known, ~out.qualified],
        ["history_gap", "input_unknown", "base_ineligible"],
        default="ready",
    )
    return out.loc[out.signal_date.between(start, end)].reset_index(drop=True)
