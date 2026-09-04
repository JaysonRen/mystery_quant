"""Offline protection tests for CLI registration and public options."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

import mystery_quant.cli.platform_workflows as platform_cli
from mystery_quant.cli.main import app
from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.platform_workflow import PlatformRunResult


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_raw_only_commands_are_registered() -> None:
    runner = CliRunner()
    for command in ("sync-daily-all", "rebuild-raw", "govern-stock-universe", "check-readiness"):
        result = runner.invoke(app, ["data", command, "--help"])
        assert result.exit_code == 0, result.stdout


def test_platform_run_command_is_registered() -> None:
    runner = CliRunner()

    result = runner.invoke(app, ["run", "--help"])

    assert result.exit_code == 0, result.stdout
    output = _plain(result.stdout)
    assert "Usage: root run" in output
    assert "--request-interval" in output
    assert "--preflight" in output


def test_root_help_exposes_independent_dataset_and_model_commands() -> None:
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0, result.stdout
    output = _plain(result.stdout)
    assert " run " in output
    assert " data " in output
    assert " dataset " in output
    assert " model " in output


def test_model_commands_are_registered() -> None:
    runner = CliRunner()

    for command in ("train", "predict"):
        result = runner.invoke(app, ["model", command, "--help"])
        assert result.exit_code == 0, result.stdout


def test_platform_run_renders_success_and_passes_public_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    captured: dict[str, object] = {}

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            captured["interval"] = configured.request_interval_seconds

        def run(self, **kwargs: object) -> PlatformRunResult:
            captured["preflight"] = kwargs["preflight"]
            return PlatformRunResult(
                "succeeded",
                date(2024, 1, 5),
                "incremental",
                date(2024, 1, 5),
                missing_partitions=0,
            )

    monkeypatch.setattr(platform_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(platform_cli, "DailyPlatformWorkflow", StubWorkflow)

    result = CliRunner().invoke(
        app,
        ["run", "--request-interval", "0.75", "--no-preflight"],
    )

    assert result.exit_code == 0, result.stdout
    assert captured == {"interval": 0.75, "preflight": False}
    assert "platform-run status=succeeded" in result.stdout
    assert "data_mode=incremental" in result.stdout
    assert "target_date=2024-01-05" in result.stdout
    assert "error_type=none" in result.stdout


def test_platform_run_returns_nonzero_with_redacted_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            pass

        def run(self, **kwargs: object) -> PlatformRunResult:
            raise DataError("sensitive provider detail")

    monkeypatch.setattr(platform_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(platform_cli, "DailyPlatformWorkflow", StubWorkflow)

    result = CliRunner().invoke(app, ["run", "--no-preflight"])

    assert result.exit_code == 1
    assert "platform-run status=failed" in result.output
    assert "data_mode=unknown" in result.output
    assert "target_date=none" in result.output
    assert "error_type=DataError" in result.output
    assert "sensitive provider detail" not in result.output
