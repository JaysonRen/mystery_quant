"""Synthetic V2 frozen-scorer and historical-scan checks."""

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
from mystery_quant.reso_strategies.legacy_v2_scoring import (
    compute_scores,
    validate_version_integrity,
)
from mystery_quant.reso_strategies.v2_legacy import scan_v2_legacy
from mystery_quant.reso_strategies.workflow import run_v2_legacy_scan


def test_source_v2_registered_scorer_keeps_uncertainty() -> None:
    assert validate_version_integrity("v2_shadow_001")
    features = {
        "close": 18.2,
        "open": 18.0,
        "high": 18.5,
        "low": 17.9,
        "ma20": 18.0,
        "ma60": 19.0,
        "low60": 17.0,
        "ret5": -0.06,
        "kdj_j": 10.0,
        "j_quantile": 0.08,
        "close_position": 0.5,
        "lower_shadow": 0.2,
        "amount_ratio": 1.0,
        "hv20": 0.25,
        "industry": "",
    }
    result = compute_scores(features, strategy_type="reversal", price_quality="official")
    assert result.confidence_score < 100
    assert result.uncertainty_penalty > 0


def test_v2_replay_keeps_historical_result_separate_from_live_signals() -> None:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(150))
    closes = [20.0] * 139 + [18.0] * 10 + [18.2]
    rows = []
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
                "amount": 30000,
                "vol": 30000,
            }
        )
    limits = pd.DataFrame({"ts_code": ["000001.SZ"], "up_limit": [20], "down_limit": [16]})
    result = scan_v2_legacy(pd.DataFrame(rows), sessions, sessions[-1], "neutral", limits=limits)
    assert len(result) == 1
    assert result["state"].tolist() == ["historical_baseline_only"]
    assert result["strategy"].iloc[0] in result["matched"].iloc[0]
    assert result["setup_score"].iloc[0] >= 0
    assert result["score"].iloc[0] >= 0
    assert scan_v2_legacy(
        pd.DataFrame(rows).drop(index=10), sessions, sessions[-1], "neutral"
    ).empty


def test_v2_workflow_writes_empty_historical_report(tmp_path: Path) -> None:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(150))

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return pd.DataFrame(
                    columns=["ts_code", "trade_date", "close", "pct_chg", "amount", "vol"]
                )
            if dataset == "raw.stock_limit":
                return pd.DataFrame(columns=["ts_code", "trade_date", "up_limit", "down_limit"])
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame(columns=["ts_code", "name", "industry"])

    path = run_v2_legacy_scan(cast(DataRepository, FakeRepository()), sessions[-1], tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["strategy_version"] == "v2_shadow_001"
    assert report["mode"] == "historical_baseline_only"
    assert report["candidates"] == []


def test_v2_cli_does_not_notify_without_explicit_flag(tmp_path: Path) -> None:
    path = tmp_path / "v2.json"
    path.write_text('{"candidates": []}', encoding="utf-8")
    with (
        patch("mystery_quant.cli.reso_workflows.run_v2_legacy_scan", return_value=path),
        patch("mystery_quant.cli.reso_workflows.send_markdown") as send,
    ):
        result = CliRunner().invoke(app, ["reso", "v2-legacy", "--asof", "2026-05-30"])
    assert result.exit_code == 0, result.output
    send.assert_not_called()
