"""Offline tests for the independent reso V3 raw-data research port."""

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
from mystery_quant.reso_strategies.price_structure import scan_price_structures
from mystery_quant.reso_strategies.workflow import run_price_structure_scan


def _bars() -> tuple[pd.DataFrame, tuple[date, ...]]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=offset) for offset in range(121))
    rows = [
        {
            "ts_code": "000001.SZ",
            "trade_date": session,
            "open": 10.0,
            "high": 10.5,
            "low": 9.5,
            "close": 10.0,
            "pre_close": 10.0,
            "amount": 10000.0,
        }
        for session in sessions
    ]
    rows[-1].update(open=10.8, high=11.3, low=10.8, close=11.2, amount=20000.0)
    return pd.DataFrame(rows), sessions


def test_breakout_and_missing_session_or_reference_break() -> None:
    daily, sessions = _bars()
    result = scan_price_structures(daily, sessions, sessions[-1])
    assert result["strategy"].tolist() == ["trend_breakout"]
    assert result["score"].tolist() == [50.0]
    assert result["entry_mode"].tolist() == ["next_day_open"]
    assert scan_price_structures(daily.iloc[1:], sessions, sessions[-1]).empty
    daily.loc[105, "pre_close"] = 9.0
    assert scan_price_structures(daily, sessions, sessions[-1]).empty


def test_workflow_reads_repository_and_keeps_zero_candidate_report(tmp_path: Path) -> None:
    daily, sessions = _bars()

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(
            self, dataset: str, _start: date, _end: date, ts_code: str | None = None
        ) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_st":
                return pd.DataFrame({"ts_code": ["000001.SZ"]})
            return pd.DataFrame(columns=["ts_code"])

    report_path = run_price_structure_scan(
        cast(DataRepository, FakeRepository()), sessions[-1], tmp_path
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["mode"] == "manual_review_only"
    assert report["candidates"] == []


def test_cli_delivery_requires_explicit_notify(tmp_path: Path) -> None:
    report = tmp_path / "scan.json"
    report.write_text('{"candidates": []}', encoding="utf-8")
    with (
        patch("mystery_quant.cli.reso_workflows.run_price_structure_scan", return_value=report),
        patch(
            "mystery_quant.cli.reso_workflows.send_markdown",
            return_value=NotificationResult(True),
        ) as send,
    ):
        result = CliRunner().invoke(app, ["reso", "scan", "--asof", "2026-05-01"])
        assert result.exit_code == 0, result.output
        send.assert_not_called()
        result = CliRunner().invoke(app, ["reso", "scan", "--asof", "2026-05-01", "--notify"])
        assert result.exit_code == 0, result.output
        assert "仅供人工复核" in send.call_args.args[3]
