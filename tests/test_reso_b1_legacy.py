"""Synthetic B1 direct-scanner historical-baseline checks."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import cast

import pandas as pd

from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.b1_legacy import _legacy_score, scan_b1_legacy
from mystery_quant.reso_strategies.workflow import run_b1_legacy_scan


def test_historical_b1_keeps_source_weighted_score() -> None:
    factors = pd.DataFrame(
        {
            "j": [2.0],
            "j_quantile": [0.02],
            "vcr": [0.6],
            "bvs": [1.6],
            "vpd": [-0.1],
            "hv20": [0.3],
        }
    )
    assert _legacy_score(factors, 0.51, 12.0, 0.08).iloc[0] == 85.0


def test_historical_b1_does_not_guess_missing_price_limits() -> None:
    dates = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(140))
    assert scan_b1_legacy(
        pd.DataFrame({"ts_code": ["000001.SZ"], "trade_date": [dates[-1]]}),
        dates,
        dates[-1],
        "neutral",
        0.5,
        limits=pd.DataFrame(),
    ).empty


def test_b1_legacy_workflow_saves_zero_result_without_provider(tmp_path: Path) -> None:
    dates = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(140))
    flat = pd.DataFrame(
        {
            "trade_date": dates,
            "ts_code": ["000001.SZ"] * 140,
            "pct_chg": [0.0] * 140,
            "vol": [10000.0] * 140,
        }
    )
    daily = pd.concat(
        [
            flat,
            flat.assign(ts_code="000002.SZ", pct_chg=1.0),
            flat.assign(ts_code="000003.SZ", pct_chg=1.0, vol=0.0),
        ],
        ignore_index=True,
    )

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return dates

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_limit":
                return pd.DataFrame(columns=["ts_code", "trade_date", "up_limit", "down_limit"])
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame(columns=["ts_code", "name", "list_date"])

    path = run_b1_legacy_scan(cast(DataRepository, FakeRepository()), dates[-1], tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["mode"] == "historical_baseline_only"
    assert report["market_regime"] == "unknown"
    assert report["breadth"] == 0.5
    assert report["candidates"] == []


def test_b1_direct_scanner_preserves_legacy_baseline_identity() -> None:
    dates = tuple(date(2025, 1, 1) + timedelta(days=index) for index in range(260))
    closes = [10 + index * 0.08 for index in range(250)] + [
        30 - index * 0.25 for index in range(10)
    ]
    rows = []
    for index, (session, close) in enumerate(zip(dates, closes, strict=True)):
        previous = closes[index - 1] if index else close
        rows.append(
            {
                "trade_date": session,
                "ts_code": "000001.SZ",
                "open": close - 0.1,
                "high": close + 0.3,
                "low": close - 0.3,
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "amount": 60000,
                "vol": 60000,
            }
        )
    daily = pd.DataFrame(rows)
    limits = pd.DataFrame({"ts_code": ["000001.SZ"], "up_limit": [31.0], "down_limit": [25.0]})
    basic = pd.DataFrame({"ts_code": ["000001.SZ"], "list_date": [date(2024, 1, 1)]})
    result = scan_b1_legacy(daily, dates, dates[-1], "neutral", 0.5, basic=basic, limits=limits)
    assert result["strategy"].tolist() == ["B1_TREND_OVERSOLD"]
    assert result["state"].tolist() == ["historical_baseline_only"]
    assert result["score"].iloc[0] >= 50
