"""Offline archived V3 identity mapping tests."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pandas as pd
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.data.repository import DataRepository
from mystery_quant.reso_strategies.v3_compatibility import map_v3_compatibility
from mystery_quant.reso_strategies.workflow import run_v3_compatibility_scan


def test_compatibility_requires_distinct_observations_and_peer_coverage() -> None:
    as_of = date(2026, 5, 5)
    breakout = pd.DataFrame(
        [{"trade_date": as_of, "ts_code": "000001.SZ", "strategy": "trend_breakout", "score": 60}]
    )
    b1 = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000002.SZ",
                "strategy": "B1_BOTTOM_REVERSAL",
                "score": 50,
            }
        ]
    )
    s2 = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000003.SZ",
                "strategy": "S2_strong_pullback",
                "score": 55,
            }
        ]
    )
    s3 = pd.DataFrame(
        [
            {
                "trade_date": as_of,
                "ts_code": "000004.SZ",
                "strategy": "S3_leader_second_wave",
                "event": "box_top_lurk",
                "score": 45,
            },
            {
                "trade_date": as_of,
                "ts_code": "000005.SZ",
                "strategy": "S3_leader_second_wave",
                "event": "breakout_confirm",
                "score": 65,
            },
        ]
    )
    daily = pd.DataFrame(
        {
            "trade_date": [as_of] * 5,
            "ts_code": [f"00000{code}.SZ" for code in range(1, 6)],
            "pct_chg": [1.0, 1.0, 1.0, -1.0, 1.0],
        }
    )
    basic = pd.DataFrame({"ts_code": daily["ts_code"], "industry": ["sector"] * 5})
    report = map_v3_compatibility(breakout, b1, s2, s3, daily, basic, as_of)
    assert set(report["legacy_strategy"]) == {
        "leader_second_wave",
        "strong_divergence_reflow",
        "sector_resonance_breakout",
        "oversold_repair",
    }
    assert report.loc[report["ts_code"].eq("000004.SZ"), "source_event"].tolist() == [
        "box_top_lurk"
    ]
    assert (
        report.loc[
            report["legacy_strategy"].eq("sector_resonance_breakout"), "sector_breadth"
        ].iloc[0]
        == 0.75
    )
    assert (
        "sector_resonance_breakout"
        not in map_v3_compatibility(breakout, b1, s2, s3, daily, basic.iloc[:3], as_of)[
            "legacy_strategy"
        ].tolist()
    )
    assert (
        "sector_resonance_breakout"
        not in map_v3_compatibility(breakout, b1, s2, s3, daily, pd.DataFrame(), as_of)[
            "legacy_strategy"
        ].tolist()
    )


def test_compatibility_workflow_keeps_empty_research_report(tmp_path: Path) -> None:
    as_of = date(2026, 5, 5)

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return (as_of,)

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return pd.DataFrame(columns=["ts_code", "trade_date", "pct_chg"])
            if dataset == "raw.stock_limit":
                return pd.DataFrame(columns=["ts_code", "trade_date", "up_limit", "down_limit"])
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame(columns=["ts_code", "name", "industry"])

    path = run_v3_compatibility_scan(cast(DataRepository, FakeRepository()), as_of, tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["mode"] == "historical_compatibility_only"
    assert len(report["legacy_codes"]) == 4
    assert report["candidates"] == []


def test_compatibility_cli_does_not_send_notification(tmp_path: Path) -> None:
    path = tmp_path / "v3.json"
    with (
        patch("mystery_quant.cli.reso_workflows.run_v3_compatibility_scan", return_value=path),
        patch("mystery_quant.cli.reso_workflows.send_markdown") as send,
    ):
        result = CliRunner().invoke(app, ["reso", "v3-compat", "--asof", "2026-05-05"])
    assert result.exit_code == 0, result.output
    send.assert_not_called()
