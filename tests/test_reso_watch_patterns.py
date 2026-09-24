"""Offline S4/S5 watch-event tests."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from mystery_quant.reso_strategies.watch_patterns import confirm_squeeze, scan_watch_patterns


def _sample(kind: str) -> tuple[pd.DataFrame, pd.DataFrame, tuple[date, ...]]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(121))
    closes = [20.0] * 121
    if kind == "s4":
        closes[-5:] = [20.05] * 5
    else:
        closes[-5:] = [17.0] * 5
    rows = []
    for index, (session, close) in enumerate(zip(sessions, closes, strict=True)):
        previous = closes[index - 1] if index else close
        high, low, open_price = close + 0.4, close - 0.4, close - 0.1
        if kind == "s4" and index >= 116:
            high, low = close + 0.07, close - 0.1
        if kind == "s5" and index == 120:
            high, low, open_price = 17.3, 15.0, 16.5
        rows.append(
            {
                "trade_date": session,
                "ts_code": "000001.SZ",
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "amount": 32000
                if kind == "s4" and index >= 116
                else 60000
                if kind == "s5" and index == 120
                else 40000,
                "vol": 40000,
            }
        )
    limits = pd.DataFrame(
        {"ts_code": ["000001.SZ"], "trade_date": [sessions[-1]], "down_limit": [15.3]}
    )
    return pd.DataFrame(rows), limits, sessions


def test_s4_requires_disjoint_contraction_and_freezes_pressure() -> None:
    daily, limits, dates = _sample("s4")
    result = scan_watch_patterns(daily, limits, dates, dates[-1])
    assert result["event"].tolist() == ["squeeze_watch"]
    assert result["frozen_box_high"].iloc[0] == daily["high"].iloc[-21:-1].max()
    daily.loc[daily.index[-5:], "amount"] = 45000
    assert scan_watch_patterns(daily, limits, dates, dates[-1]).empty


def test_s4_uses_atr14_for_volatility_ceiling() -> None:
    daily, limits, dates = _sample("s4")
    daily.loc[daily.index[-14:-5], "high"] = daily.loc[daily.index[-14:-5], "close"] + 0.95
    daily.loc[daily.index[-14:-5], "low"] = daily.loc[daily.index[-14:-5], "close"] - 0.95
    assert scan_watch_patterns(daily, limits, dates, dates[-1]).empty


def test_s5_is_signal_day_repair_only() -> None:
    daily, limits, dates = _sample("s5")
    result = scan_watch_patterns(daily, limits, dates, dates[-1])
    assert result["event"].tolist() == ["signal_day_repair"]
    assert result["state"].tolist() == ["watch"]
    limits.loc[0, "down_limit"] = daily["close"].iloc[-1]
    assert scan_watch_patterns(daily, limits, dates, dates[-1]).empty


def test_s4_requires_next_session_close_and_volume_confirmation() -> None:
    daily, limits, dates = _sample("s4")
    watch = scan_watch_patterns(daily, limits, dates, dates[-1])
    next_date = dates[-1] + timedelta(days=1)
    next_bar = daily.iloc[[-1]].copy()
    next_bar["trade_date"] = next_date
    next_bar["pre_close"] = 20.05
    next_bar["open"] = 20.2
    next_bar["high"] = 20.7
    next_bar["low"] = 20.1
    next_bar["close"] = 20.5
    next_bar["amount"] = 65000
    extended = pd.concat([daily, next_bar], ignore_index=True)
    confirmed = confirm_squeeze(watch, extended, (*dates, next_date), next_date)
    assert confirmed["event"].tolist() == ["squeeze_confirmed"]
    assert confirmed["trade_date"].tolist() == [next_date]
    assert confirmed["signal_close"].tolist() == [20.5]
    next_bar["amount"] = 20000
    assert confirm_squeeze(
        watch, pd.concat([daily, next_bar], ignore_index=True), (*dates, next_date), next_date
    ).empty
