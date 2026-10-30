"""Daily degradation, typed execution and nightly deadline acceptance."""

import os
import subprocess
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import ClassVar

import pandas as pd
import pytest
from test_capital_growth import CODE, FakeGrowthRepository, account_inputs, event, initial, ranked
from typer.testing import CliRunner

from mystery_quant.backtest.capital_growth import GrowthDayLedger, match_window
from mystery_quant.cli.main import app
from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.dataset.capital_growth_artifacts import read_json, verify, write_json
from mystery_quant.selection import capital_growth_daily as daily
from mystery_quant.selection.capital_growth_nightly import schedule_for
from mystery_quant.strategies.capital_growth import freeze_plan


@pytest.mark.parametrize(
    "clock,action",
    [
        ("2026-10-28T20:00:00+08:00", "wait_for_start"),
        ("2026-10-28T20:05:00+08:00", "run"),
        ("2026-10-29T00:01:00+08:00", "run"),
        ("2026-10-29T07:30:00+08:00", "request_safe_pause"),
        ("2026-10-29T07:40:00+08:00", "terminate_owned_heavy_process"),
        ("2026-10-29T07:55:00+08:00", "publish_failure_if_missing"),
        ("2026-10-29T08:30:00+08:00", "publish_failure_if_missing"),
    ],
)
def test_nightly_injected_clock(clock, action):
    now = datetime.fromisoformat(clock)
    schedule = schedule_for(now, CapitalGrowthSettings())
    assert schedule.run_date == date(2026, 10, 28)
    assert schedule.action(now) == action


def test_watch_daily_and_failure_page_are_immutable(tmp_path):
    repository = FakeGrowthRepository(codes=tuple(f"6000{i:02}.SH" for i in range(12)))
    day = repository.dates[-1]
    generated = datetime.fromisoformat(day.isoformat() + "T20:05:00+08:00")
    result = daily.run_daily(
        repository,
        Path(__file__).resolve().parents[1],
        tmp_path,
        day,
        now=generated,
        next_session=day + timedelta(days=1),
    )
    root = Path(result["output_dir"])
    verify(root)
    assert result["recommendation_mode"] == "watch_only" and result["actual_count"] == 10
    assert result["quantity_status"] == "unavailable"
    recommendations = pd.read_csv(root / "recommendations.csv")
    candidates = pd.read_csv(root / "candidates.csv")
    assert len(recommendations) == len(candidates) == 5
    assert not set(recommendations.ts_code) & set(candidates.ts_code)
    assert recommendations.expected_return.isna().all()
    first_hash = read_json(root / "manifest.json")
    failure = daily.publish_failure(tmp_path, day, "test_missing_data", now=generated)
    assert read_json(Path(failure["output_dir"]) / "status.json")["previous_report"] == str(root)
    assert read_json(root / "manifest.json") == first_hash


@pytest.mark.parametrize("pending", [False, True])
def test_calibrated_daily_actual_shares_and_pause(tmp_path, monkeypatch, pending):
    repo = FakeGrowthRepository(count=165, codes=(CODE,))
    day, target = repo.dates[-1], repo.dates[-1] + timedelta(days=1)
    account = tmp_path / "manual"
    account_inputs(account, day.isoformat())
    if pending:
        account_inputs(account, day.isoformat(), cash_available_yuan="49000")
        pd.DataFrame(
            [
                dict(
                    order_id="pending",
                    ts_code="600002.SH",
                    side="buy",
                    submitted_at=day.isoformat() + "T09:35:00+08:00",
                    limit_price_yuan="10",
                    remaining_quantity=100,
                    reserved_cash_yuan="1000",
                    status="pending_cancel",
                )
            ]
        ).to_csv(account / "orders.csv", index=False)

    class FixedModel:
        recipe_id, model_id = "trend_h5", "fixture-model"
        metadata: ClassVar[dict] = {
            "evaluation_start": next(
                d for d in repo.dates if (d.year, d.month) == (day.year, day.month)
            ).isoformat()
        }

        def predict(self, frame):
            result = frame[["signal_date", "ts_code"]].copy()
            result["expected_return"], result["q10_return"] = 0.1, -0.02
            result["calibration_count"], result["calibration_dates"] = 1000, 126
            result["model_id"] = self.model_id
            return result

    monkeypatch.setattr(
        daily, "load_recipe", lambda *args: {"recipe_id": "trend_h5", "sha256": "test"}
    )
    monkeypatch.setattr(daily, "load_model", lambda *args, **kwargs: FixedModel())
    write_json(tmp_path / "model/registration.json", {"recipe_sha256": "test"})
    result = daily.run_daily(
        repo,
        Path(__file__).resolve().parents[1],
        tmp_path,
        day,
        account_dir=account,
        recipe_path=Path("recipe"),
        model_path=tmp_path / "model",
        next_session=target,
        now=datetime.fromisoformat(day.isoformat() + "T20:05:00+08:00"),
    )
    assert result["recommendation_mode"] == "model_assisted"
    orders = pd.read_csv(Path(result["output_dir"]) / "order-plan.csv")
    assert orders.maximum_quantity.gt(0).any() == (not pending)
    assert orders.maximum_quantity.mod(100).eq(0).all()
    accepted = read_json(tmp_path / "accounts/manual/accepted/current.json")
    assert not accepted["positions"] and not accepted["fills"]
    FixedModel.metadata["evaluation_start"] = repo.dates[80].isoformat()
    expired = daily.run_daily(
        repo,
        Path(__file__).resolve().parents[1],
        tmp_path,
        day,
        account_dir=account,
        recipe_path=Path("recipe"),
        model_path=tmp_path / "model",
        next_session=target,
        now=datetime.fromisoformat(day.isoformat() + "T20:06:00+08:00"),
    )
    assert expired["model_status"] == "expired" and expired["quantity_status"] == "unavailable"


def test_nightly_bootstrap_does_not_open_database_or_provider(tmp_path, monkeypatch):
    from mystery_quant.cli import capital_growth_workflows as cli

    monkeypatch.setattr(cli, "_paths", lambda: (tmp_path, tmp_path))

    def forbidden():
        raise AssertionError("bootstrap must not open repository")

    monkeypatch.setattr(cli, "_repository", forbidden)
    result = CliRunner().invoke(
        app,
        [
            "capital-growth",
            "nightly-info",
            "--bootstrap",
            "--result-file",
            str(tmp_path / "info.json"),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "schedule" in read_json(tmp_path / "info.json")


def test_phase_cash_and_limit_down_exit_retry():
    state = initial()
    day = date(2024, 1, 3)
    plan = freeze_plan(state, ranked(), date(2024, 1, 2), day, "base")
    ledger = GrowthDayLedger()
    match_window(state, plan, {CODE: event()}, "base", 1, ledger, day, "open")
    position = state.positions[CODE]
    state.exit_queue[CODE] = ["horizon"]
    state.cash_cents = 0
    second = "600002.SH"
    alternate = {**plan.buys[0], "ts_code": second}
    later = day + timedelta(days=1)
    sell_and_buy = replace(plan, execution_date=later, buys=(alternate,), exits={CODE: ["horizon"]})
    events = {CODE: event(later), second: replace(event(later), ts_code=second)}
    ledger = GrowthDayLedger()
    match_window(state, sell_and_buy, events, "base", 2, ledger, later, "open")
    assert CODE not in state.positions and second not in state.positions
    match_window(state, sell_and_buy, events, "base", 2, ledger, later, "close")
    assert second in state.positions
    assert state.positions[second].entry_quantity <= position.entry_quantity


def test_cli_interfaces_reject_economic_overrides():
    runner = CliRunner()
    assert runner.invoke(app, ["research", "capital-growth", "study", "--help"]).exit_code == 0
    assert runner.invoke(app, ["capital-growth", "daily", "--help"]).exit_code == 0
    assert (
        runner.invoke(app, ["research", "capital-growth", "study", "--capital", "50000"]).exit_code
        == 2
    )


@pytest.mark.skipif(os.name != "nt", reason="Windows supervisor contract")
def test_powershell_watchdog_only_stops_registered_process(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts/capital-growth-nightly.ps1"

    def quote(value):
        return "'" + str(value).replace("'", "''") + "'"

    program = r"""
$ErrorActionPreference = 'Stop'
$errors = $null
$tokens = $null
$parser = [System.Management.Automation.Language.Parser]
$ast = $parser::ParseFile(SCRIPT_PATH, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Supervisor syntax invalid' }
$functions = $ast.FindAll({param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst]
}, $true)
foreach ($function in $functions) { Invoke-Expression $function.Extent.Text }
$RunDirectory = RUN_PATH
$utf8 = [System.Text.UTF8Encoding]::new($false)
$stamp = [datetime]'2026-10-28T12:00:00Z'
$script:calls = 0
function Get-Process {
    param($Id, $ErrorAction)
    return [pscustomobject]@{Id=123; StartTime=$stamp}
}
function taskkill { $script:calls += 1 }
$child = @{pid=123; started_utc=$stamp.ToUniversalTime().ToString('o')
    heavy=$true; run_directory='other'}
Save-State (Join-Path $RunDirectory 'child.json') $child
Stop-OwnedHeavy
if ($script:calls -ne 0) { throw 'Stopped unrelated run' }
$child.run_directory = $RunDirectory
$child.started_utc = $stamp.AddSeconds(1).ToUniversalTime().ToString('o')
Save-State (Join-Path $RunDirectory 'child.json') $child
Stop-OwnedHeavy
if ($script:calls -ne 0) { throw 'Stopped reused PID' }
$child.started_utc = $stamp.ToUniversalTime().ToString('o')
Save-State (Join-Path $RunDirectory 'child.json') $child
Stop-OwnedHeavy
if ($script:calls -ne 1) { throw 'Did not stop registered process' }
$child.heavy = $false
Save-State (Join-Path $RunDirectory 'child.json') $child
Stop-OwnedHeavy
if ($script:calls -ne 1) { throw 'Stopped publication process' }
Write-Output 'ownership checks passed'
""".replace("SCRIPT_PATH", quote(script)).replace("RUN_PATH", quote(tmp_path))
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", program],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
