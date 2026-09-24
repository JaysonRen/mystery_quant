"""Reconstruct the historical V2 candidate inputs for the frozen scorer."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from mystery_quant.reso_strategies.b1_candidate import _with_indicators
from mystery_quant.reso_strategies.legacy_v2_scoring import compute_scores

RESULT_COLUMNS = (
    "trade_date",
    "ts_code",
    "strategy",
    "matched",
    "score",
    "setup_score",
    "risk_score",
    "confidence_score",
    "signal_close",
    "source_state",
    "state",
)


def _clip(value: pd.Series) -> pd.Series:
    return value.clip(lower=0, upper=100)


def scan_v2_legacy(
    daily: pd.DataFrame,
    sessions: tuple[date, ...],
    as_of: date,
    regime: str,
    excluded_codes: set[str] | None = None,
    basic: pd.DataFrame | None = None,
    limits: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Replay V2 trend/bottom/panic matching with frozen v2_shadow_001 scores.

    Args:
        daily: Raw daily bars obtained through data.repository.
        sessions: Observed market dates through the signal date.
        as_of: Exact research signal date.
        regime: Reconstructed market state from raw observations.
        excluded_codes: Known ST, delisted or suspended symbols.
        basic: Point-in-time stock-basic snapshot, when observed.
        limits: Raw signal-day price-limit rows.

    Returns:
        Source V2 baseline rows marked as historical only.
    """
    if daily.empty or len(sessions) < 140 or sessions[-1] != as_of:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    frame = daily.copy()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    frame = frame.loc[
        frame["trade_date"].isin(sessions[-260:]) & ~frame["ts_code"].isin(excluded_codes or set())
    ].sort_values(["ts_code", "trade_date"])
    if frame.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    for column in ("open", "high", "low", "close", "pre_close", "vol", "amount", "pct_chg"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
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
    frame["ret5"] = frame["close"] / group["close"].shift(5) - 1
    frame["ret60"] = frame["close"] / group["close"].shift(60) - 1
    frame["amount_ratio"] = frame["amount"] / frame["amount_ma20"]
    today = frame.loc[frame["trade_date"].eq(as_of)].copy()
    if today.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    today["bias20"] = today["close"] / today["ma20"] - 1
    today["close_position"] = (today["close"] - today["low"]) / (today["high"] - today["low"])
    today["lower_shadow"] = (today[["open", "close"]].min(axis=1) - today["low"]) / (
        today["high"] - today["low"]
    )
    low60 = group["low"].transform(lambda s: s.rolling(60).min())
    today["low60"] = low60.loc[today.index]
    history = group.tail(120).loc[:, ["ts_code", "j"]]
    current = today.set_index("ts_code")["j"]
    quantile = (
        history.assign(below=history["j"].le(history["ts_code"].map(current)))
        .groupby("ts_code")["below"]
        .mean()
    )
    today["j_quantile"] = today["ts_code"].map(quantile)
    gates = (
        today["close"].between(2, 80)
        & today["vol"].gt(0)
        & today["amount"].gt(0)
        & today["amount_ma20"].ge(25000)
        & today["close"].mul(100).le(6000)
        & today["high"].gt(today["low"])
        & today["ma60"].gt(0)
        & today["low60"].gt(0)
        & today["hv20"].notna()
        & today["j"].notna()
        & ((today["close"] / today["pre_close"] - 1) * 100 - today["pct_chg"]).abs().le(0.1)
    )
    today = today.loc[gates].copy()
    if today.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    if limits is not None and not limits.empty:
        today = today.merge(
            limits.loc[:, ["ts_code", "up_limit", "down_limit"]].drop_duplicates("ts_code"),
            on="ts_code",
            how="left",
        )
        one_word = today[["open", "high", "low", "close"]].nunique(axis=1).eq(1)
        today = today.loc[
            ~(
                one_word
                & (
                    today["up_limit"].isna()
                    | today["close"].sub(pd.to_numeric(today["up_limit"])).abs().le(0.005)
                    | today["close"].sub(pd.to_numeric(today["down_limit"])).abs().le(0.005)
                )
            )
        ].copy()
    else:
        today = today.loc[today[["open", "high", "low", "close"]].nunique(axis=1).gt(1)].copy()
    if basic is not None and not basic.empty:
        industry = basic.drop_duplicates("ts_code").set_index("ts_code").get("industry")
        today["industry"] = today["ts_code"].map(industry) if industry is not None else ""
    else:
        today["industry"] = ""
    if today.empty:
        return pd.DataFrame(columns=RESULT_COLUMNS)
    repair = _clip(today["close_position"] * 60 + today["lower_shadow"] * 40)
    oversold = _clip((35 - today["j"]) * 1.8 + np.where(today["j_quantile"].le(0.20), 20, 0))
    trend_structure = _clip(
        50 + (today["close"] / today["ma60"] - 1) * 180 + (today["ma20"] / today["ma60"] - 1) * 220
    )
    today["trend_setup"] = _clip(oversold * 0.45 + trend_structure * 0.35 + repair * 0.20)
    exhaustion = _clip(
        70 - (today["ret5"].clip(upper=0) + 0.06).abs() * 250 - (today["j"] - 30).clip(lower=0)
    )
    support = _clip(100 - (today["close"] / today["low60"] - 1 - 0.05).clip(lower=0) * 400)
    volume = _clip(80 - (today["amount_ratio"] - 0.9).abs() * 70)
    today["bottom_setup"] = _clip(
        exhaustion * 0.35 + support * 0.25 + repair * 0.25 + volume * 0.15
    )
    rows = []
    for item in today.to_dict(orient="records"):
        trend = item["trend_setup"] >= 45
        bottom = (
            item["bottom_setup"] >= 45
            and -0.22 <= item["ret10"] <= 0.05
            and -0.18 <= item["bias20"] <= 0.04
        )
        panic = regime in {"panic", "risk_off"} and item["bottom_setup"] >= 60
        matched = [
            name
            for name, is_match in (
                ("B1_TREND_OVERSOLD", trend),
                ("B1_BOTTOM_REVERSAL", bottom),
                ("B1_PANIC_REVERSAL_EXP", panic),
            )
            if is_match
        ] or ["B1_TREND_OVERSOLD"]
        primary = "B1_TREND_OVERSOLD"
        if bottom and item["bottom_setup"] > item["trend_setup"]:
            primary = "B1_BOTTOM_REVERSAL"
        elif panic and item["bottom_setup"] >= 65:
            primary = "B1_PANIC_REVERSAL_EXP"
        features = {
            "close": item["close"],
            "high": item["high"],
            "low": item["low"],
            "open": item["open"],
            "ma20": item["ma20"],
            "ma60": item["ma60"],
            "low60": item["low60"],
            "ret5": item["ret5"],
            "ret10": item["ret10"],
            "ret60": item["ret60"],
            "bias20": item["bias20"],
            "kdj_j": item["j"],
            "j_quantile": item["j_quantile"],
            "close_position": item["close_position"],
            "lower_shadow": item["lower_shadow"],
            "amount_ma20": item["amount_ma20"],
            "amount_ratio": item["amount_ratio"],
            "hv20": item["hv20"],
            "trend_setup": item["trend_setup"],
            "bottom_setup": item["bottom_setup"],
            "industry": item["industry"] if pd.notna(item["industry"]) else "",
        }
        scores = compute_scores(
            features,
            model_version="v2_shadow_001",
            strategy_type="trend" if primary == "B1_TREND_OVERSOLD" else "reversal",
            regime_name={
                "risk_on": "bull",
                "neutral": "sideways",
                "risk_off": "bear",
                "panic": "extreme",
            }.get(regime, "sideways"),
            stop_price=min(item["low"] * 0.985, item["close"] * 0.95),
            price_quality="official",
        )
        source_state = (
            "actionable"
            if scores.setup_score >= 70 and regime not in {"risk_off", "panic", "unknown"}
            else "watch"
            if scores.setup_score >= 55
            else "research_fallback"
        )
        if primary == "B1_PANIC_REVERSAL_EXP":
            source_state = "watch"
        rows.append(
            {
                "trade_date": as_of,
                "ts_code": item["ts_code"],
                "strategy": primary,
                "matched": matched,
                "score": scores.ranking_utility,
                "setup_score": scores.setup_score,
                "risk_score": scores.risk_score,
                "confidence_score": scores.confidence_score,
                "signal_close": item["close"],
                "source_state": source_state,
                "state": "historical_baseline_only",
            }
        )
    return (
        pd.DataFrame(rows, columns=RESULT_COLUMNS)
        .sort_values(["score", "ts_code"], ascending=[False, True])
        .reset_index(drop=True)
    )
