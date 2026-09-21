"""Acceptance reporting tests for short-swing research."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from mystery_quant.backtest.context import CandidateIntent, CloseEvent
from mystery_quant.backtest.engine import run_account
from mystery_quant.config import Settings
from mystery_quant.selection.swing_reporting import (
    build_research_evaluation,
    capture_account_evidence,
)
from mystery_quant.strategies.swing_policy import OpenEvent


def _sessions(count: int) -> tuple[date, ...]:
    start = date(2026, 1, 5)
    return tuple(start + timedelta(days=offset) for offset in range(count))


def _negative_account():
    calendar = _sessions(60)
    code = "000001.SZ"
    account = run_account(
        calendar,
        [CandidateIntent(signal_date=calendar[0], ts_code=code, rank=1)],
        [
            OpenEvent(
                session_date=calendar[1],
                ts_code=code,
                open_cents=1_000,
                pre_close_cents=1_000,
                up_limit_cents=1_100,
                down_limit_cents=900,
                evidence_status="known",
                adj_factor=Decimal("1"),
            ),
            OpenEvent(
                session_date=calendar[2],
                ts_code=code,
                open_cents=900,
                pre_close_cents=900,
                up_limit_cents=990,
                down_limit_cents=810,
                evidence_status="known",
                adj_factor=Decimal("1"),
            ),
        ],
        [
            CloseEvent(
                session_date=calendar[1],
                ts_code=code,
                close_cents=900,
                adj_factor=Decimal("1"),
                evidence_status="known",
            )
        ],
    )
    return account


def test_negative_rule_is_rejected_and_bootstrap_is_deterministic() -> None:
    account = _negative_account()
    settings = Settings(
        _env_file=None,
        swing={
            "research": {
                "minimum_oof_sessions": 1,
                "minimum_oof_trades": 1,
                "bootstrap_samples": 40,
            }
        },
    ).swing.research

    first = build_research_evaluation(
        {"rule": capture_account_evidence(account)},
        {25: {"rule": capture_account_evidence(account)}},
        settings,
    )
    second = build_research_evaluation(
        {"rule": capture_account_evidence(account)},
        {25: {"rule": capture_account_evidence(account)}},
        settings,
    )

    assert first["decision"] == "research_rejected"
    assert "rule_not_net_profitable" in first["reasons"]
    assert "stress_25bp_not_net_profitable" in first["reasons"]
    assert first["comparisons"] == second["comparisons"]
    bootstrap = first["comparisons"]["rule_vs_cash"]["bootstrap"]
    assert bootstrap["10"]["status"] == "computed"
    assert bootstrap["20"]["status"] == "computed"
    assert bootstrap["40"]["status"] == "computed"
