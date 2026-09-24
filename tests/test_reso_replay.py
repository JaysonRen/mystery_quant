"""Offline next-open replay tests with explicit missing-data states."""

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
from mystery_quant.selection.reso_replay import replay_candidate_pool


def _replay(
    tmp_path: Path,
    *,
    entry_open: float = 10.0,
    exit_blocked: bool = False,
    missing_st: bool = False,
    entry_reference: float = 10.0,
) -> dict:
    as_of = date(2026, 5, 5)
    sessions = tuple(as_of + timedelta(days=index) for index in range(5))
    plan = {
        "ts_code": "000001.SZ",
        "strategy": "trend_breakout",
        "entry_low": 9.8,
        "entry_high": 10.2,
        "invalid_price": 9.8,
        "stop_price": 9.5,
        "quantity_cap": 100,
    }
    (tmp_path / f"candidate_pool_{as_of}.json").write_text(
        json.dumps(
            {"as_of": str(as_of), "strategy_version": "reso_candidate_pool_p1", "plan": [plan]}
        ),
        encoding="utf-8",
    )
    daily = pd.DataFrame(
        {
            "ts_code": ["000001.SZ"] * 5,
            "trade_date": sessions,
            "open": [10.0, entry_open, 10.0, 10.0, 9.0 if exit_blocked else 10.5],
            "close": [10.0] * 5,
            "pre_close": [10.0, entry_reference, 10.0, 10.0, 10.0],
            "vol": [1000] * 5,
        }
    )
    limits = pd.DataFrame(
        {
            "ts_code": ["000001.SZ"] * 5,
            "trade_date": sessions,
            "up_limit": [11.0] * 5,
            "down_limit": [9.0] * 5,
        }
    )

    class Repository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily.copy()
            if dataset == "raw.stock_limit":
                return limits.copy()
            return pd.DataFrame(columns=["trade_date", "ts_code"])

        def get_partition_observations(
            self, dataset: str, _start: date, _end: date
        ) -> pd.DataFrame:
            if dataset == "raw.stock_st" and missing_st:
                return pd.DataFrame(columns=["partition_date", "observation_status"])
            return pd.DataFrame(
                {"partition_date": sessions, "observation_status": ["rows_observed"] * 5}
            )

    destination = replay_candidate_pool(
        cast(DataRepository, Repository()), as_of, sessions[-1], tmp_path
    )
    return json.loads(destination.read_text(encoding="utf-8"))


def test_replay_closes_at_third_sellable_open_with_costs(tmp_path: Path) -> None:
    report = _replay(tmp_path)
    trade = report["trades"][0]
    assert trade["status"] == "filled_closed"
    assert trade["exit_date"] == "2026-05-09"
    assert 0 < trade["net_return"] < 0.05
    assert report["mode"] == "diagnostic_only_open_proxy"


def test_replay_keeps_unfilled_and_blocked_exit_separate(tmp_path: Path) -> None:
    assert _replay(tmp_path, entry_open=10.3)["trades"][0]["status"] == "not_filled"
    blocked = _replay(tmp_path, exit_blocked=True)["trades"][0]
    assert blocked["status"] == "blocked_exit"
    assert blocked["net_return"] is None


def test_replay_does_not_infer_no_st_from_missing_observation(tmp_path: Path) -> None:
    trade = _replay(tmp_path, missing_st=True)["trades"][0]
    assert trade["status"] == "unknown_data"
    assert trade["entry_date"] is None


def test_replay_keeps_entry_reference_break_out_of_return(tmp_path: Path) -> None:
    trade = _replay(tmp_path, entry_reference=9.5)["trades"][0]
    assert trade["status"] == "unknown_corporate_action"
    assert trade["net_return"] is None


def test_replay_cli_uses_explicit_dates_without_notification(tmp_path: Path) -> None:
    with (
        patch(
            "mystery_quant.cli.reso_workflows.replay_candidate_pool",
            return_value=tmp_path / "report.json",
        ) as replay,
        patch("mystery_quant.cli.reso_workflows.send_markdown") as notify,
    ):
        result = CliRunner().invoke(
            app, ["reso", "replay", "--asof", "2026-05-05", "--through", "2026-05-09"]
        )
    assert result.exit_code == 0, result.output
    assert replay.call_args.args[1:3] == (date(2026, 5, 5), date(2026, 5, 9))
    notify.assert_not_called()
