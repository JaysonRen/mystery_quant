"""Bounded, point-in-time price features for the independent surge v2 contract."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from mystery_quant.factors.surge_v2_quality import monthly_quality

FEATURE_COLUMNS = (
    "r1",
    "r3",
    "r5",
    "r20",
    "excess_r5",
    "excess_r20",
    "atr20_ratio",
    "sigma20",
    "close_position",
    "body_ratio",
    "upper_wick_ratio",
    "ma5_distance",
    "ma20_distance",
    "high20_distance",
    "high60_distance",
    "amount_ratio20",
    "pullback_amount_ratio",
    "turnover_rate",
    "log_circ_mv",
    "market_r1",
    "board_r1",
    "board_r3_prev",
    "board_breadth",
    "r20_prev",
)


@dataclass(frozen=True)
class SurgeV2FeatureResult:
    """Feature rows and separate input/qualification reasons."""

    features: pd.DataFrame
    quality: pd.DataFrame


def board_for_code(code: str) -> str | None:
    """Classify supported historical codes without consulting current stock basic."""
    if code.startswith(("00", "60")):
        return "main"
    if code.startswith("30"):
        return "growth"
    if code.startswith("68"):
        return "star"
    return None


def build_surge_v2_features(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
    start: date,
    end: date,
) -> SurgeV2FeatureResult:
    """Calculate the frozen features using only signal-date and earlier values.

    Args:
        raw: Monthly registered frames with at most 61 prior market sessions.
        observations: Latest partition observations for the supplied frames.
        calendar: Observed market calendar; missing stock bars are not compressed.
        start: First output signal date.
        end: Last output signal date.

    Returns:
        Fixed 24 model features, mechanism inputs, public qualification and quality.
    """
    quality, _ = monthly_quality(raw, observations, calendar, start, end)
    daily = raw["raw.stock_daily"].copy()
    if daily.empty:
        columns = [
            "signal_date",
            "ts_code",
            "board",
            *FEATURE_COLUMNS,
            "rule_eligible",
            "feature_status",
            "amount_median20",
        ]
        return SurgeV2FeatureResult(pd.DataFrame(columns=columns), quality)
    dates = tuple(day for day in calendar if daily.trade_date.min() <= day <= end)
    codes = sorted(daily.ts_code.unique())

    def wide(field: str, frame: pd.DataFrame = daily) -> pd.DataFrame:
        result = frame.pivot(index="trade_date", columns="ts_code", values=field)
        cleaned = (
            result.reindex(index=pd.Index(dates), columns=codes)
            .apply(pd.to_numeric, errors="coerce")
            .astype(float)
            .replace([np.inf, -np.inf], np.nan)
        )
        return pd.DataFrame(cleaned)

    factor = wide("adj_factor", raw["raw.stock_adj_factor"])
    factor = factor.where(factor.gt(0))
    close, high, low, opened = (wide(field) for field in ("close", "high", "low", "open"))
    ohlc_ok = (
        low.gt(0) & high.ge(low) & opened.ge(low) & opened.le(high) & close.ge(low) & close.le(high)
    )
    # raw*当日因子后计算比例；缩放量除 T 因子，等价于每个信号的 T 基准。
    c, h, lo, o = (prices.where(ohlc_ok) * factor for prices in (close, high, low, opened))
    amount = wide("amount").where(lambda values: values.ge(0)) * 1000
    r1 = wide("pct_chg") / 100
    fields: dict[str, pd.DataFrame] = {"r1": r1}
    for k in (3, 5, 20):
        fields[f"r{k}"] = c / c.shift(k) - 1
    fields["r20_prev"] = c.shift(1) / c.shift(21) - 1
    returns = c / c.shift(1) - 1
    fields["sigma20"] = returns.rolling(20, min_periods=20).std(ddof=0)
    tr_values = np.stack(
        [(h - lo).to_numpy(), (h - c.shift(1)).abs().to_numpy(), (lo - c.shift(1)).abs().to_numpy()]
    )
    tr = pd.DataFrame(np.max(tr_values, axis=0), index=c.index, columns=c.columns)
    atr = tr.rolling(20, min_periods=20).mean()
    fields["atr20_ratio"] = atr / c
    spread = h - lo
    flat = spread.eq(0) & c.eq(o) & c.eq(h)
    for name, numerator, flat_value in (
        ("close_position", c - lo, 0.5),
        ("body_ratio", c - o, 0.0),
        (
            "upper_wick_ratio",
            h - pd.DataFrame(np.maximum(c, o), index=c.index, columns=c.columns),
            0.0,
        ),
    ):
        fields[name] = (numerator / spread).where(spread.ne(0)).mask(flat, flat_value)
    ma5 = c.rolling(5, min_periods=5).mean()
    ma20 = c.rolling(20, min_periods=20).mean()
    fields["ma5_distance"] = c / ma5 - 1
    fields["ma20_distance"] = c / ma20 - 1
    for k in (20, 60):
        fields[f"high{k}_distance"] = c / h.shift(1).rolling(k, min_periods=k).max() - 1
    fields["amount_ratio20"] = amount / amount.shift(1).rolling(20, min_periods=20).median()
    fields["pullback_amount_ratio"] = (
        amount.shift(1).rolling(3, min_periods=3).median()
        / amount.shift(4).rolling(20, min_periods=20).median()
    )
    basic = raw["raw.stock_daily_basic"]
    turnover = wide("turnover_rate", basic)
    circ = wide("circ_mv", basic)
    fields["turnover_rate"] = turnover.where(turnover.ge(0)) / 100
    fields["log_circ_mv"] = pd.DataFrame(np.log1p(circ.where(circ.gt(0)) * 10000))
    market = r1.median(axis=1, skipna=True)
    fields["market_r1"] = pd.DataFrame({code: market for code in codes})
    boards = {code: board_for_code(code) for code in codes}
    board_r1 = pd.DataFrame(index=c.index, columns=c.columns, dtype=float)
    breadth = board_r1.copy()
    for board in ("main", "growth", "star"):
        members = [code for code in codes if boards[code] == board]
        if not members:
            continue
        values = r1[members]
        median = values.median(axis=1, skipna=True)
        positive_fraction = values.gt(0).sum(axis=1) / values.notna().sum(axis=1).replace(0, np.nan)
        for code in members:
            board_r1[code] = median
            breadth[code] = positive_fraction
    fields["board_r1"] = board_r1
    fields["board_breadth"] = breadth
    fields["board_r3_prev"] = (1 + board_r1.shift(1)).rolling(3, min_periods=3).apply(
        np.prod, raw=True
    ) - 1
    for k in (5, 20):
        proxy = (1 + board_r1).rolling(k, min_periods=k).apply(np.prod, raw=True) - 1
        fields[f"excess_r{k}"] = fields[f"r{k}"] - proxy
    fields.update(
        {
            "signal_adj_factor": factor,
            "atr20_yuan": atr / factor,
            "close_yuan": close,
            "amount_yuan": amount,
            "amount_median20": amount.rolling(20, min_periods=20).median(),
            "ma5_prev_ge_ma20": (ma5.shift(1) >= ma20.shift(1)).where(
                ma5.shift(1).notna() & ma20.shift(1).notna()
            ),
            "ma20_prev_ge_past": (ma20.shift(1) >= ma20.shift(6)).where(
                ma20.shift(1).notna() & ma20.shift(6).notna()
            ),
            "pullback_r3": c.shift(1) / c.shift(4) - 1,
            "pullback_above_ma20": (
                (c.shift(1) >= ma20.shift(1))
                & (c.shift(2) >= ma20.shift(2))
                & (c.shift(3) >= ma20.shift(3))
            ).where(ma20.shift(3).notna()),
            "breakout_prev_high": c / h.shift(1) - 1,
            "breakout_high3": c / h.shift(1).rolling(3, min_periods=3).max() - 1,
            "amount_ge_pullback": (amount >= amount.shift(1).rolling(3).median()).where(
                amount.shift(1).rolling(3).median().notna()
            ),
        }
    )
    grid = pd.MultiIndex.from_product([dates, codes], names=["signal_date", "ts_code"])
    frame = pd.DataFrame(
        {name: values.to_numpy().reshape(-1) for name, values in fields.items()}, index=grid
    ).reset_index()
    # daily 缺行不创建股票池资格，但窗口仍通过市场日 reindex 保留缺口。
    rows = daily[["trade_date", "ts_code"]].rename(columns={"trade_date": "signal_date"})
    frame = rows.merge(frame, on=["signal_date", "ts_code"], validate="one_to_one")
    frame = frame.loc[frame.signal_date.between(start, end)].copy()
    q = quality.rename(columns={"trade_date": "signal_date"})
    frame = frame.merge(
        q[
            [
                "signal_date",
                "ts_code",
                "input_status",
                "feature_status",
                "st_status",
                "suspend_status",
                "reason",
            ]
        ],
        on=["signal_date", "ts_code"],
        validate="one_to_one",
    )
    frame["board"] = frame.ts_code.map(boards)
    limits = raw["raw.stock_limit"][["trade_date", "ts_code", "up_limit"]].rename(
        columns={"trade_date": "signal_date"}
    )
    frame = frame.merge(limits, on=["signal_date", "ts_code"], how="left")
    close_cents = np.floor(frame.close_yuan * 100 + 0.5)
    up_cents = np.floor(pd.to_numeric(frame.up_limit, errors="coerce") * 100 + 0.5)
    frame["rule_eligible"] = (
        frame.input_status.eq("valid")
        & frame.feature_status.eq("ready")
        & frame.st_status.eq("clear")
        & frame.suspend_status.eq("clear")
        & frame.close_yuan.ge(3)
        & frame.amount_median20.ge(50000000)
        & frame.amount_yuan.ge(20000000)
        & close_cents.lt(up_cents)
        & frame.board.notna()
    )
    for mask, reason in (
        (frame.close_yuan.lt(3), "close_below_min"),
        (
            frame.amount_median20.lt(50000000) | frame.amount_median20.isna(),
            "liquidity_window_insufficient",
        ),
        (frame.amount_yuan.lt(20000000), "today_amount_below_min"),
        (~close_cents.lt(up_cents), "close_limit_unknown_or_blocked"),
    ):
        frame.loc[mask, "reason"] += ";" + reason
    frame["reason"] = frame.reason.str.strip(";")
    frame = frame.replace([np.inf, -np.inf], np.nan).drop(columns="up_limit")
    missing_core = (
        frame[[name for name in FEATURE_COLUMNS if name not in ("turnover_rate", "log_circ_mv")]]
        .isna()
        .any(axis=1)
    )
    frame.loc[missing_core, "feature_status"] = "unknown"
    frame.loc[missing_core, "rule_eligible"] = False
    frame.loc[missing_core, "reason"] += ";core_feature_unknown"
    frame["reason"] = frame.reason.str.strip(";")
    quality = q.drop(columns=["reason", "feature_status"]).merge(
        frame[["signal_date", "ts_code", "rule_eligible", "feature_status", "reason"]],
        on=["signal_date", "ts_code"],
        validate="one_to_one",
    )
    first = ["signal_date", "ts_code", "board", *FEATURE_COLUMNS]
    frame = frame[first + [name for name in frame.columns if name not in first]]
    return SurgeV2FeatureResult(frame.sort_values(["signal_date", "ts_code"]), quality)
