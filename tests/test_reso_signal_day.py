"""Offline signal-day strategy checks using synthetic raw OHLCV."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import cast

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.signal_day import scan_signal_day
from mystery_quant.reso_strategies.workflow import run_signal_day_scan


def _bars(kind: str) -> tuple[pd.DataFrame, tuple[date, ...]]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=day) for day in range(121))
    closes = [10 + index * 0.09 for index in range(121)]
    if kind == "s1":
        closes[-1] = closes[-2] + 0.5
    elif kind == "s2":
        closes[-20:] = [21.0] * 20
        closes[-17] = 23.5
        closes[-2:] = [19.0, 21.4]
    elif kind == "s7":
        closes[-20:] = [21.2] * 20
        closes[-4] = 24.0
        closes[-5] = 22.0
        closes[-1] = 21.0
    rows = []
    for index, (session, close) in enumerate(zip(sessions, closes, strict=True)):
        previous = closes[index - 1] if index else close
        open_price = close - 0.15
        low, high = close - 0.3, close + 0.15
        if kind == "s7" and index == 120:
            low, high, open_price = 19.4, 21.1, 20.3
        rows.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "amount": 60000.0 if kind == "s1" and index == 120 else 40000.0,
                "vol": 40000.0,
            }
        )
    return pd.DataFrame(rows), sessions


def test_s1_s2_s7_keep_separate_strategy_identity() -> None:
    for kind, expected in (
        ("s1", "S1_breakout_acceleration"),
        ("s2", "S2_strong_pullback"),
        ("s7", "S7_wash_single_needle_20"),
    ):
        daily, dates = _bars(kind)
        result = scan_signal_day(daily, dates, dates[-1])
        assert expected in result["strategy"].tolist(), (kind, result)
        assert scan_signal_day(daily.drop(index=42), dates, dates[-1]).empty


def test_signal_day_reads_registered_raw_and_writes_empty_snapshot(tmp_path: Path) -> None:
    daily, dates = _bars("s1")

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return dates

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_st":
                return pd.DataFrame({"ts_code": ["000001.SZ"]})
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame({"ts_code": ["000001.SZ"], "name": ["Normal"]})

    path = run_signal_day_scan(cast(DataRepository, FakeRepository()), dates[-1], tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["strategy_version"] == "s1_s2_s7_p1"
    assert report["candidates"] == []
