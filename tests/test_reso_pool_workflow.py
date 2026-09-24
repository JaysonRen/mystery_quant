"""Offline repository-backed candidate-pool workflow checks."""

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
from mystery_quant.reso_strategies.pool_workflow import _limit_rule_groups, run_candidate_pool
from mystery_quant.reso_strategies.price_structure import scan_price_structures


def _repository(has_daily: bool) -> tuple[object, date]:
    sessions = tuple(date(2026, 1, 1) + timedelta(days=index) for index in range(121))
    closes = [10 + index * 0.09 for index in range(121)]
    closes[-1] = closes[-2] + 0.5
    rows, limits = [], []
    for index, (session, close) in enumerate(zip(sessions, closes, strict=True)):
        previous = closes[index - 1] if index else close
        rows.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "open": close - 0.1,
                "high": close + (0.1 if index == 120 else 0.3),
                "low": close - (0.4 if index == 120 else 0.3),
                "close": close,
                "pre_close": previous,
                "pct_chg": (close / previous - 1) * 100,
                "amount": 60000 if index == 120 else 40000,
                "vol": 40000,
            }
        )
        limits.append(
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "up_limit": previous * 1.1,
                "down_limit": previous * 0.9,
            }
        )
    daily = pd.DataFrame(rows)

    class FakeRepository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily if has_daily else daily.iloc[0:0]
            if dataset == "raw.stock_limit":
                return pd.DataFrame(limits)
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, dataset: str, _before: date, _count: int) -> pd.DataFrame:
            assert dataset == "raw.stock_basic"
            return pd.DataFrame({"ts_code": ["000001.SZ"], "name": ["Normal"]})

    return FakeRepository(), sessions[-1]


def test_pool_workflow_keeps_missing_data_as_a_snapshot(tmp_path: Path) -> None:
    repository, as_of = _repository(False)
    path = run_candidate_pool(cast(DataRepository, repository), as_of, tmp_path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["status"] == "blocked_data"
    assert report["candidates"] == []
    assert report["plan"] == []


def test_pool_workflow_keeps_one_distinct_research_plan(tmp_path: Path) -> None:
    repository, as_of = _repository(True)
    with patch(
        "mystery_quant.reso_strategies.pool_workflow.scan_price_structures",
        wraps=scan_price_structures,
    ) as scan:
        path = run_candidate_pool(cast(DataRepository, repository), as_of, tmp_path)
    assert scan.call_args.kwargs["keep_overlaps"] is True
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["status"] == "research_plan_ready"
    assert len(report["candidates"]) == 1
    assert report["plan"][0]["ts_code"] == "000001.SZ"
    assert report["plan"][0]["quantity_cap"] >= 100


def test_pool_cli_sends_only_after_explicit_request(tmp_path: Path) -> None:
    path = tmp_path / "pool.json"
    path.write_text(
        json.dumps(
            {
                "candidates": [
                    {
                        "ts_code": "000001.SZ",
                        "strategy": "trend_breakout",
                        "score": 80,
                        "group_rank": 0.5,
                    }
                ],
                "status": "research_plan_ready",
            }
        ),
        encoding="utf-8",
    )
    with (
        patch("mystery_quant.cli.reso_workflows.run_candidate_pool", return_value=path),
        patch(
            "mystery_quant.cli.reso_workflows.send_markdown",
            return_value=NotificationResult(True),
        ) as send,
    ):
        result = CliRunner().invoke(app, ["reso", "pool", "--asof", "2026-05-05"])
        assert result.exit_code == 0, result.output
        send.assert_not_called()
        result = CliRunner().invoke(app, ["reso", "pool", "--asof", "2026-05-05", "--notify"])
        assert result.exit_code == 0, result.output
        assert "(50.00)" in send.call_args.args[-1]
        send.assert_called_once()


def test_rule_group_requires_observed_limit_price() -> None:
    as_of = date(2026, 5, 5)
    daily = pd.DataFrame(
        {"ts_code": ["000001.SZ", "300001.SZ"], "trade_date": [as_of, as_of], "pre_close": [10, 10]}
    )
    limits = pd.DataFrame({"ts_code": ["000001.SZ"], "up_limit": [11.0]})
    groups = _limit_rule_groups(limits, daily, as_of)
    assert groups.to_dict() == {"000001.SZ": "10pct", "300001.SZ": "unknown"}


def test_pool_limits_scan_universe_without_narrowing_market_regime(tmp_path: Path) -> None:
    as_of = date(2026, 5, 5)
    sessions = tuple(as_of - timedelta(days=120 - index) for index in range(121))
    codes = [f"{index:06d}.SZ" for index in range(1501)]
    daily = pd.DataFrame(
        {
            "ts_code": codes,
            "trade_date": [as_of] * len(codes),
            "pre_close": [10.0] * len(codes),
            "amount": list(range(1, 1502)),
        }
    )

    class Repository:
        def get_trading_dates(self, _start: date, _end: date) -> tuple[date, ...]:
            return sessions

        def get_raw(self, dataset: str, _start: date, _end: date) -> pd.DataFrame:
            if dataset == "raw.stock_daily":
                return daily
            if dataset == "raw.stock_limit":
                return pd.DataFrame(
                    {
                        "ts_code": codes,
                        "trade_date": [as_of] * len(codes),
                        "up_limit": [11.0] * len(codes),
                    }
                )
            return pd.DataFrame(columns=["ts_code"])

        def get_raw_tail(self, _dataset: str, _before: date, _count: int) -> pd.DataFrame:
            return pd.DataFrame({"ts_code": codes, "name": ["Normal"] * len(codes)})

    empty = pd.DataFrame()
    with (
        patch(
            "mystery_quant.reso_strategies.pool_workflow.classify_market", return_value="neutral"
        ) as market,
        patch(
            "mystery_quant.reso_strategies.pool_workflow.scan_price_structures", return_value=empty
        ) as scan,
        patch("mystery_quant.reso_strategies.pool_workflow.scan_b1_candidate", return_value=empty),
        patch("mystery_quant.reso_strategies.pool_workflow.scan_signal_day", return_value=empty),
        patch("mystery_quant.reso_strategies.pool_workflow.scan_leader_wave", return_value=empty),
        patch(
            "mystery_quant.reso_strategies.pool_workflow.scan_watch_patterns", return_value=empty
        ),
    ):
        path = run_candidate_pool(cast(DataRepository, Repository()), as_of, tmp_path)
    assert len(market.call_args.args[0]) == 1501
    assert scan.call_args.args[0]["ts_code"].nunique() == 1500
    assert "000000.SZ" not in set(scan.call_args.args[0]["ts_code"])
    assert json.loads(path.read_text(encoding="utf-8"))["universe_size"] == 1500
