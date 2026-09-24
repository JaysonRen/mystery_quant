"""Offline S3 box and previous-wave event tests."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import cast

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.leader_wave import scan_leader_wave
from mystery_quant.reso_strategies.workflow import run_box_and_watch_scan


def _sample_breakout(is_breakout: bool) -> tuple[pd.DataFrame, pd.DataFrame, tuple[date, ...]]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(121))
    closes = (
        [10.0] * 88 + [12.0] * 18 + [13.2, 12.5] + [12.5] * 12 + [12.75 if is_breakout else 12.5]
    )
    rows, limits = [], []
    for index, (session, close) in enumerate(zip(sessions, closes, strict=True)):
        previous = closes[index - 1] if index else close
        high, low = close + 0.07, close - 0.15
        if index == 106:
            high = 13.2
        if index == 120 and is_breakout:
            high, low = 12.85, 12.4
        rows.append(
            {
                "trade_date": session,
                "ts_code": "000001.SZ",
                "open": 12.6 if index == 120 and is_breakout else close - 0.1,
                "high": high,
                "low": low,
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "vol": 40000,
                "amount": 53000
                if index == 120 and is_breakout
                else 35000
                if index < 115
                else 30000,
            }
        )
        limits.append(
            {
                "trade_date": session,
                "ts_code": "000001.SZ",
                "up_limit": 13.2 if index == 106 else previous * 1.1,
            }
        )
    return pd.DataFrame(rows), pd.DataFrame(limits), sessions


def test_s3_keeps_box_lurk_and_breakout_as_distinct_events() -> None:
    for is_breakout, event in ((False, "box_top_lurk"), (True, "breakout_confirm")):
        daily, limits, sessions = _sample_breakout(is_breakout)
        result = scan_leader_wave(daily, limits, sessions, sessions[-1])
        assert result["event"].tolist() == [event]
        assert result["box_start"].iloc[0] == sessions[-13]
        assert result["box_end"].iloc[0] == sessions[-2]
        assert scan_leader_wave(daily, limits.iloc[0:0], sessions, sessions[-1]).empty
        limits.loc[limits["trade_date"].eq(sessions[106]), "up_limit"] = 15.0
        assert scan_leader_wave(daily, limits, sessions, sessions[-1]).empty


def test_box_and_watch_report_uses_repository_dates(tmp_path: Path) -> None:
    daily, limits, sessions = _sample_breakout(False)
    limits["down_limit"] = 8.0

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_limit":
                return limits
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame({"ts_code": ["000001.SZ"], "name": ["Normal"]})

    path = run_box_and_watch_scan(cast(DataRepository, FakeRepository()), sessions[-1], tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["mode"] == "manual_review_only"
    box = next(row for row in report["candidates"] if row["strategy"] == "S3_leader_second_wave")
    assert box["box_start"] == sessions[-13].isoformat()
    assert box["event"] == "box_top_lurk"
    assert box["frozen_box_high"] is None
