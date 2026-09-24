"""Offline B1 candidate tests using synthetic repository raw frames."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pandas as pd
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.data.repository import DataRepository
from mystery_quant.notify.dingtalk import NotificationResult
from mystery_quant.reso_strategies.b1_candidate import _j_quantile, scan_b1_candidate
from mystery_quant.reso_strategies.regime import classify_market
from mystery_quant.reso_strategies.workflow import run_b1_candidate_scan


def _sample_bars() -> tuple[pd.DataFrame, tuple[date, ...], pd.DataFrame]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=offset) for offset in range(150))
    closes = [20.0] * 139 + [18.0] * 10 + [18.2]
    rows = []
    limits = []
    for index, (session, close) in enumerate(zip(sessions, closes, strict=True)):
        previous = closes[index - 1] if index else close
        rows.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "open": close - 0.1,
                "high": close + 0.3,
                "low": close - 0.3,
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "amount": 30000.0,
                "vol": 30000.0,
            }
        )
        limits.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "up_limit": round(previous * 1.1, 2),
                "down_limit": round(previous * 0.9, 2),
            }
        )
    return pd.DataFrame(rows), sessions, pd.DataFrame(limits)


def test_b1_bottom_candidate_and_missing_history() -> None:
    daily, sessions, limits = _sample_bars()
    result = scan_b1_candidate(daily, sessions, sessions[-1], "neutral", limit=limits.tail(1))
    assert result["strategy"].tolist() == ["B1_BOTTOM_REVERSAL"]
    assert result["score"].tolist() == [50.0]
    assert result["state"].tolist() == ["watch"]
    assert scan_b1_candidate(daily.drop(20), sessions, sessions[-1], "neutral").empty
    daily.loc[100, "pre_close"] = 15.0
    assert scan_b1_candidate(daily, sessions, sessions[-1], "neutral").empty


def test_b1_invalid_rsv_window_does_not_carry_an_old_j_value() -> None:
    daily, sessions, _ = _sample_bars()
    for index in range(100, 109):
        daily.loc[index, ["open", "high", "low"]] = daily.loc[index, "close"]
    assert scan_b1_candidate(daily, sessions, sessions[-1], "neutral").empty


def test_b1_j_quantile_uses_prior_120_only() -> None:
    _, sessions, _ = _sample_bars()
    frame = pd.DataFrame(
        {
            "ts_code": ["000001.SZ"] * 121,
            "trade_date": sessions[-121:],
            "j": [0.0] + [2.0] * 119 + [1.0],
        }
    )
    assert _j_quantile(frame, sessions[-1]).loc["000001.SZ"] == 1 / 120


def test_b1_panic_is_only_attached_to_bottom_candidate() -> None:
    daily, sessions, limits = _sample_bars()
    result = scan_b1_candidate(daily, sessions, sessions[-1], "panic", limit=limits.tail(1))
    assert result["matched"].iloc[0] == ["B1_BOTTOM_REVERSAL", "B1_PANIC_REVERSAL_EXP"]
    assert result["state"].iloc[0] == "watch"


def test_regime_requires_limit_observations() -> None:
    daily, _, limits = _sample_bars()
    assert classify_market(daily, limits) == classify_market(daily, limits.tail(65))
    assert classify_market(daily, limits) != "unknown"
    assert classify_market(daily, limits.iloc[0:0]) == "unknown"


def test_b1_workflow_writes_zero_candidate_without_network(tmp_path: Path) -> None:
    daily, sessions, limits = _sample_bars()

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw_tail(self, dataset: str, _before: date, _rows_per_symbol: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame({"ts_code": ["000001.SZ"], "name": ["Normal"]})

        def get_raw(
            self, dataset: str, _start: date, _end: date, ts_code: str | None = None
        ) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_limit":
                return limits
            if dataset == "raw.stock_st":
                return pd.DataFrame({"ts_code": ["000001.SZ"]})
            return pd.DataFrame(columns=["ts_code"])

    path = run_b1_candidate_scan(cast(DataRepository, FakeRepository()), sessions[-1], tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["mode"] == "manual_review_only"
    assert report["candidates"] == []


def test_b1_cli_only_sends_on_request(tmp_path: Path) -> None:
    report = tmp_path / "b1.json"
    report.write_text('{"candidates": []}', encoding="utf-8")
    with (
        patch("mystery_quant.cli.reso_workflows.run_b1_candidate_scan", return_value=report),
        patch(
            "mystery_quant.cli.reso_workflows.send_markdown",
            return_value=NotificationResult(True),
        ) as send,
    ):
        result = CliRunner().invoke(app, ["reso", "b1", "--asof", "2026-05-30"])
        assert result.exit_code == 0, result.output
        send.assert_not_called()
        result = CliRunner().invoke(app, ["reso", "b1", "--asof", "2026-05-30", "--notify"])
        assert result.exit_code == 0, result.output
        send.assert_called_once()
