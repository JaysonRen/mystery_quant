"""Offline protection tests for CLI registration and public options."""

from __future__ import annotations

from typer.testing import CliRunner

from mystery_quant.cli.main import app


def test_raw_only_commands_are_registered() -> None:
    runner = CliRunner()
    for command in ("sync-daily-all", "rebuild-raw", "govern-stock-universe", "check-readiness"):
        result = runner.invoke(app, ["data", command, "--help"])
        assert result.exit_code == 0, result.stdout


def test_dataset_and_model_contract_options_are_registered() -> None:
    runner = CliRunner()
    checks = (
        (["dataset", "build", "--help"], "Usage: root dataset build"),
        (["dataset", "build-v2", "--help"], "Usage: root dataset build-v2"),
        (["model", "train", "--help"], "--full"),
        (["model", "predict", "--help"], "Usage: root model predict"),
        (["model", "promote-v2", "--help"], "Usage: root model promote-v2"),
    )

    for arguments, expected_text in checks:
        result = runner.invoke(app, arguments)
        assert result.exit_code == 0, result.stdout
        assert expected_text in result.stdout
