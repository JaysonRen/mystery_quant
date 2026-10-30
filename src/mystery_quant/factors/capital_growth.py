"""Point-in-time vectorized features on the observed full-market calendar."""

from __future__ import annotations

from datetime import date
from typing import cast

import numpy as np
import pandas as pd

from mystery_quant.selection.capital_growth_contract import CORE, FEATURES, KEYS


def board(code: str) -> str:
    """Return the supported code-derived board, without current basic metadata."""
    return "chinext" if code.startswith("30") else "star" if code.startswith("68") else "main"


def build_features(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
    signal_dates: tuple[date, ...],
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Compute 48 ordered values, eligibility, market context and signal-only quotes.

    All rolling windows follow market dates, never compressing individual gaps.
    Raw inputs may contain a prefix; the caller must bound their end at the last signal.
    """
    daily = raw["raw.stock_daily"]
    codes = sorted(daily.ts_code.unique())
    index = pd.Index(calendar, name="signal_date")
    columns = pd.Index(codes, name="ts_code")

    def wide(dataset: str, name: str) -> pd.DataFrame:
        frame = raw[dataset]
        if name not in frame or frame.empty:
            return pd.DataFrame(np.nan, index=index, columns=columns)
        result = frame.pivot(index="trade_date", columns="ts_code", values=name)
        return result.reindex(index=index, columns=columns).astype(float)

    def positive(frame: pd.DataFrame) -> pd.DataFrame:
        return frame.where(np.isfinite(frame) & frame.gt(0))

    close = positive(wide("raw.stock_daily", "close"))
    factor = positive(wide("raw.stock_adj_factor", "adj_factor"))
    z = close * factor
    o = positive(wide("raw.stock_daily", "open"))
    hi = positive(wide("raw.stock_daily", "high"))
    lo = positive(wide("raw.stock_daily", "low"))
    pre = positive(wide("raw.stock_daily", "pre_close"))
    amount = positive(wide("raw.stock_daily", "amount")) * 1000
    adjacent = z / z.shift(1) - 1
    m = adjacent.median(axis=1)
    dispersion = adjacent.std(axis=1, ddof=0)
    ma60 = z.rolling(60).mean()
    breadth_denominator = ma60.notna().sum(axis=1)
    breadth_numerator = z.gt(ma60).sum(axis=1)
    breadth = breadth_numerator / breadth_denominator.where(breadth_denominator.gt(0))

    def compound(series: pd.Series, periods: int) -> pd.Series:
        return cast(pd.Series, np.expm1(np.log1p(series).rolling(periods).sum()))

    market = pd.DataFrame(
        {
            "market_return_20d": compound(m, 20),
            "market_return_60d": compound(m, 60),
            "market_breadth_60d": breadth,
            "market_volatility_20d": m.rolling(20).std(ddof=0),
            "market_dispersion_20d": dispersion.rolling(20).mean(),
            "breadth_numerator": breadth_numerator,
            "breadth_denominator": breadth_denominator,
            "missing_breadth": z.notna().sum(axis=1) - breadth_denominator,
            "return_count": adjacent.notna().sum(axis=1),
            "median_return": m,
        },
        index=index,
    )
    board_returns: dict[str, pd.Series] = {}
    for name in ("main", "chinext", "star"):
        members = [code for code in codes if board(code) == name]
        series = adjacent[members].median(axis=1)
        board_returns[name] = compound(series, 20)
        market[f"{name}_return_20d"] = board_returns[name]
        market[f"{name}_return_count"] = adjacent[members].notna().sum(axis=1)

    def broadcast(series: pd.Series) -> pd.DataFrame:
        return pd.DataFrame(
            np.repeat(series.to_numpy()[:, None], len(codes), axis=1),
            index=index,
            columns=columns,
        )

    values: dict[str, pd.DataFrame] = {}
    for k in (1, 5, 10, 20, 60, 120):
        values[f"return_{k}d"] = z / z.shift(k) - 1
    for k in (20, 60):
        values[f"relative_return_{k}d"] = values[f"return_{k}d"] - broadcast(compound(m, k))
        values[f"skip5_relative_{k}d"] = (
            z.shift(5) / z.shift(k) - 1 - broadcast(compound(m, k - 5).shift(5))
        )
    tr_parts = [
        hi * factor - lo * factor,
        (hi * factor - z.shift(1)).abs(),
        (lo * factor - z.shift(1)).abs(),
    ]
    tr = pd.DataFrame(
        np.maximum.reduce([frame.to_numpy() for frame in tr_parts]), index=index, columns=columns
    )
    atr = tr.rolling(20).mean()
    values.update(
        {
            "ma20_distance": z / z.rolling(20).mean() - 1,
            "ma60_distance": z / ma60 - 1,
            "high120_distance": z / z.rolling(120).max() - 1,
            "atr20_ratio": atr / z,
            "volatility_20d": adjacent.rolling(20).std(ddof=0),
            "downside_volatility_20d": cast(
                pd.DataFrame, np.sqrt(adjacent.clip(upper=0).pow(2).rolling(20).mean())
            ),
            "drawdown_20d": z / z.rolling(20).max() - 1,
            "open_gap_1d": o / pre - 1,
            "intraday_return_1d": close / o - 1,
            "close_location_1d": ((close - lo) / (hi - lo)).mask(hi.eq(lo), 0.5),
            "log_median_amount_20d": cast(pd.DataFrame, np.log1p(amount.rolling(20).median())),
            "amount_ratio_20d": amount / amount.shift(1).rolling(20).mean(),
            "illiquidity_20d": 1e8 * (adjacent.abs() / amount).rolling(20).mean(),
        }
    )
    basic = "raw.stock_daily_basic"
    for source, target, scale in (
        ("turnover_rate", "turnover_rate", 100),
        ("turnover_rate_f", "turnover_rate_free", 100),
        ("volume_ratio", "volume_ratio", 1),
        ("dv_ttm", "dividend_yield", 100),
    ):
        value = wide(basic, source)
        values[target] = value.where(value.ge(0)) / scale
    values["log_circ_mv"] = cast(pd.DataFrame, np.log1p(positive(wide(basic, "circ_mv")) * 10000))
    values["earnings_yield"] = 1 / positive(wide(basic, "pe_ttm"))
    values["book_yield"] = 1 / positive(wide(basic, "pb"))
    for name, prefix in (("is_chinext", "30"), ("is_star", "68")):
        values[name] = pd.DataFrame(
            np.repeat(
                np.array([int(c.startswith(prefix)) for c in codes])[None, :], len(index), axis=0
            ),
            index=index,
            columns=columns,
        )
    for name in FEATURES[32:36]:
        values[name] = broadcast(market[name])
    values["board_relative_20d"] = pd.DataFrame(
        {code: board_returns[board(code)] - market.market_return_20d for code in codes}, index=index
    )
    rsi = wide("raw.stock_factor_pro", "rsi_hfq_12")
    values["rsi_12"] = rsi.where(rsi.ge(0) & rsi.le(100)) / 100
    values["macd_scaled"] = wide("raw.stock_factor_pro", "macd_hfq") / positive(
        wide("raw.stock_factor_pro", "close_hfq")
    )
    turn_mean = values["turnover_rate"].shift(1).rolling(20).mean()
    values["turnover_acceleration_20d"] = values["turnover_rate"] / turn_mean.where(turn_mean.gt(0))
    missing = (
        ("turnover_rate", "turnover_rate_free", "volume_ratio", "turnover_acceleration_20d"),
        ("log_circ_mv",),
        ("earnings_yield",),
        ("book_yield",),
        ("dividend_yield",),
        ("rsi_12",),
        ("macd_scaled",),
        ("board_relative_20d",),
    )
    for name, sources in zip(FEATURES[40:], missing, strict=True):
        flags = [~np.isfinite(values[s]) for s in sources]
        values[name] = pd.DataFrame(
            np.logical_or.reduce(flags).astype(int), index=index, columns=columns
        )
    selected = index.isin(signal_dates)
    keys = pd.MultiIndex.from_product([index[selected], columns], names=KEYS)
    result = pd.DataFrame(
        {name: values[name].loc[selected].to_numpy().ravel() for name in FEATURES}, index=keys
    ).replace([np.inf, -np.inf], np.nan)
    # 以当日历史 raw 定义分母，而不是以最终存活股票定义股票池。
    present = close.loc[selected].to_numpy().ravel()
    original_keys = set(zip(daily.trade_date, daily.ts_code, strict=True))
    result = result.loc[[key in original_keys for key in keys]].reset_index()
    del present

    def flatten(frame: pd.DataFrame) -> pd.Series:
        series = pd.Series(frame.loc[selected].to_numpy().ravel(), index=keys)
        return series.reindex(result.set_index(list(KEYS)).index).reset_index(drop=True)

    signal = result[list(KEYS)].copy()
    for name, frame in (
        ("close", close),
        ("factor", factor),
        ("atr20", atr / factor),
        ("median_amount", amount.rolling(20).median()),
        ("amount", amount),
        ("ma20_distance", values["ma20_distance"]),
    ):
        signal[name] = flatten(frame).to_numpy()
    quality = result[list(KEYS)].copy()
    reasons: list[list[str]] = [[] for _ in range(len(result))]

    def exclude(mask: pd.Series, reason: str) -> None:
        for i in np.flatnonzero(mask.to_numpy()):
            reasons[i].append(reason)

    valid_ohlc = (
        o.notna()
        & hi.notna()
        & lo.notna()
        & hi.ge(lo)
        & hi.ge(o)
        & hi.ge(close)
        & lo.le(o)
        & lo.le(close)
        & factor.notna()
    )
    exclude(~flatten(valid_ohlc).astype(bool), "invalid_ohlc_factor")
    exclude(signal.close.lt(3), "price_below_3")
    exclude(flatten(z.rolling(121).count()).lt(121), "incomplete_121")
    exclude(
        signal.median_amount.lt(50_000_000)
        | signal.amount.lt(20_000_000)
        | signal.median_amount.isna()
        | signal.amount.isna(),
        "liquidity",
    )
    exclude(result[list(CORE)].isna().any(axis=1), "core_features_missing")
    for dataset, name in (
        ("raw.stock_st", "risk_status"),
        ("raw.stock_suspend", "suspension_status"),
    ):
        obs = observations[dataset]
        known = set(
            obs.loc[
                obs.observation_status.isin(("rows_observed", "empty_confirmed")), "partition_date"
            ]
        )
        risk_keys = set(zip(raw[dataset].trade_date, raw[dataset].ts_code, strict=True))
        states = [
            "flagged" if (d, c) in risk_keys else "clear" if d in known else "unknown"
            for d, c in zip(result.signal_date, result.ts_code, strict=True)
        ]
        quality[name] = states
        signal[name] = states
        exclude(quality[name].ne("clear"), name)
    up = positive(wide("raw.stock_limit", "up_limit"))
    down = positive(wide("raw.stock_limit", "down_limit"))
    exclude(~flatten(up.gt(down) & down.notna()).astype(bool), "limits_missing")
    quality["eligible"] = [not r for r in reasons]
    quality["reason"] = [";".join(r) for r in reasons]
    quality["missing_fields"] = (
        result[list(FEATURES)].isna().apply(lambda row: ";".join(row.index[row]), axis=1)
    )
    signal["eligible"] = quality.eligible
    signal["market_return_20d"] = result.market_return_20d
    signal["market_breadth_60d"] = result.market_breadth_60d
    return result, quality, market.loc[selected].reset_index(), signal
