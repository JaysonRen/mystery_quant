"""Offline protection tests for CLI registration and public options."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

import mystery_quant.cli.model_workflows as model_cli
import mystery_quant.cli.platform_workflows as platform_cli
from mystery_quant.cli.main import app
from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataError
from mystery_quant.model.contract import ModelTrainResult
from mystery_quant.platform_workflow import PlatformRunResult, PlatformWorkflowError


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

    for command in ("prepare-cache", "train", "predict"):
        result = runner.invoke(app, ["model", command, "--help"])
        assert result.exit_code == 0, result.stdout
    for command in ("freeze", "capture", "evaluate"):
        result = runner.invoke(app, ["model", "observe", command, "--help"])
        assert result.exit_code == 0, result.stdout
    cache_help = _plain(runner.invoke(app, ["model", "prepare-cache", "--help"]).stdout)
    assert "--progress" in cache_help
    assert "--no-progress" in cache_help
    assert "--include-folds" in cache_help
    train_help = _plain(runner.invoke(app, ["model", "train", "--help"]).stdout)
    assert "--optimize" in train_help
    assert "--progress" in train_help
    assert "--no-progress" in train_help


def test_model_train_passes_optimization_and_progress_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    captured: dict[str, object] = {}

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured
            captured["progress_callback"] = kwargs.get("progress_callback")

        def train(self, **kwargs: object) -> object:
            captured.update(kwargs)
            raise DataError("stop after capture")

    monkeypatch.setattr(model_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(model_cli, "LimitUpModelTrainer", StubWorkflow)

    result = CliRunner().invoke(
        app,
        ["model", "train", "--optimize", "--no-progress"],
    )

    assert result.exit_code == 1
    assert captured == {
        "progress_callback": None,
        "optimize": True,
        "show_progress": False,
    }


def test_model_prepare_cache_passes_progress_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    captured: dict[str, object] = {}

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured
            captured["progress_callback"] = kwargs.get("progress_callback")

        def prepare_cache(self, **kwargs: object) -> object:
            captured.update(kwargs)
            raise DataError("stop after capture")

    monkeypatch.setattr(model_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(model_cli, "LimitUpModelTrainer", StubWorkflow)

    result = CliRunner().invoke(
        app,
        ["model", "prepare-cache", "--no-progress"],
    )

    assert result.exit_code == 1
    assert captured == {
        "progress_callback": None,
        "show_progress": False,
        "include_folds": False,
    }


def test_model_train_prints_final_validation_and_promotion_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    model_metrics = {
        "trading_days": 60,
        "precision_at_1": 0.03,
        "precision_at_3": 0.04,
        "precision_at_10": 0.06,
        "top50_recall": 0.05,
        "ndcg_at_10": 0.26,
        "ndcg_at_50": 0.17,
        "opening_gate_precision_at_10": 0.11,
        "ineligible_sealed_top10_ratio": 0.08,
        "growth_board_top50_recall": 0.04,
    }
    optimization = {
        "outer": {
            "current_run_id": "current-run",
            "candidate_run_id": "candidate-run",
            "current_validation": {"model": model_metrics},
            "candidate_validation": {"model": model_metrics},
        },
        "promotion": {
            "accepted": False,
            "bootstrap_lower_bound": -0.01,
            "deltas": {
                "opening_gate_precision_at_10": 0.0,
                "precision_at_10": 0.0,
                "top50_recall": 0.0,
                "ndcg_at_50": 0.0,
                "ineligible_sealed_top10_ratio": 0.0,
                "growth_board_top50_recall": 0.0,
            },
            "reasons": ["opening_gate_bootstrap_lower_bound_positive"],
        },
    }

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured, kwargs

        def train(self, **kwargs: object) -> ModelTrainResult:
            del kwargs
            return ModelTrainResult(
                "optimized_rejected",
                "candidate-run",
                tmp_path / "model.txt",
                tmp_path / "metadata.json",
                tmp_path / "validation.json",
                (date(2024, 1, 1),),
                (date(2024, 1, 2),),
                {"model": model_metrics},
                "one_price_feature",
                "current-run",
                tmp_path / "report.json",
                optimization,
            )

    monkeypatch.setattr(model_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(model_cli, "LimitUpModelTrainer", StubWorkflow)

    result = CliRunner().invoke(
        app,
        ["model", "train", "--optimize", "--no-progress"],
    )

    assert result.exit_code == 0, result.stdout
    assert "model-validation trading_days=60" in result.stdout
    assert "ndcg10=0.260000 ndcg50=0.170000 opening_gate_p10=0.110000" in result.stdout
    assert "ineligible_sealed_top10=0.080000 growth_top50_recall=0.040000" in result.stdout
    assert "current_run_id=current-run candidate_run_id=candidate-run" in result.stdout
    assert "bootstrap_lower_bound=-0.010000" in result.stdout
    assert "reasons=opening_gate_bootstrap_lower_bound_positive" in result.stdout


@pytest.mark.parametrize("action", ("prepare-cache", "train", "predict"))
def test_model_failure_is_redacted(
    action: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured, kwargs

        def prepare_cache(self, **kwargs: object) -> object:
            del kwargs
            raise DataError("sensitive model detail")

        def train(self, **kwargs: object) -> object:
            del kwargs
            raise DataError("sensitive model detail")

        def predict(self) -> object:
            raise DataError("sensitive model detail")

    workflow_name = (
        "LimitUpModelTrainer" if action in ("train", "prepare-cache") else "LimitUpModelPredictor"
    )
    monkeypatch.setattr(model_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(model_cli, workflow_name, StubWorkflow)

    result = CliRunner().invoke(app, ["model", action])

    assert result.exit_code == 1
    assert f"model-{action} status=failed error_type=DataError" in result.output
    assert "sensitive model detail" not in result.output


def test_platform_run_renders_success_and_passes_public_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    captured: dict[str, object] = {}

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            captured["interval"] = configured.request_interval_seconds
            captured["model_progress"] = callable(kwargs.get("model_progress_callback"))
            captured["show_progress"] = kwargs.get("show_progress")

        def run(self, **kwargs: object) -> PlatformRunResult:
            captured["preflight"] = kwargs["preflight"]
            return PlatformRunResult(
                "succeeded",
                date(2024, 1, 5),
                "incremental",
                date(2024, 1, 5),
                missing_partitions=0,
                dataset_mode="incremental",
                model_mode="predicted",
                model_run_id="model-run",
                prediction_candidates=50,
            )

    monkeypatch.setattr(platform_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(platform_cli, "DailyPlatformWorkflow", StubWorkflow)

    result = CliRunner().invoke(
        app,
        ["run", "--request-interval", "0.75", "--no-preflight"],
    )

    assert result.exit_code == 0, result.stdout
    assert captured == {
        "interval": 0.75,
        "model_progress": True,
        "show_progress": True,
        "preflight": False,
    }
    assert "platform-run status=succeeded" in result.stdout
    assert "data_mode=incremental" in result.stdout
    assert "target_date=2024-01-05" in result.stdout
    assert "dataset_mode=incremental" in result.stdout
    assert "model_mode=predicted" in result.stdout
    assert "model_run_id=model-run" in result.stdout
    assert "prediction_candidates=50" in result.stdout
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
    assert "failed_stage=data" in result.output
    assert "error_type=DataError" in result.output
    assert "sensitive provider detail" not in result.output


def test_platform_run_prints_existing_validation_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    metrics = {
        "trading_days": 60,
        "precision_at_1": 0.06,
        "precision_at_3": 0.05,
        "precision_at_10": 0.07,
        "top50_recall": 0.08,
        "ndcg_at_10": 0.23,
        "ndcg_at_50": 0.18,
        "opening_gate_precision_at_10": 0.13,
    }

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured, kwargs

        def run(self, **kwargs: object) -> PlatformRunResult:
            del kwargs
            return PlatformRunResult(
                "succeeded",
                date(2024, 1, 6),
                "incremental",
                date(2024, 1, 5),
                dataset_mode="incremental",
                model_mode="skipped_unchanged",
                model_run_id="model-run",
                model_validation={"model": metrics},
            )

    monkeypatch.setattr(platform_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(platform_cli, "DailyPlatformWorkflow", StubWorkflow)

    result = CliRunner().invoke(app, ["run", "--no-preflight"])

    assert result.exit_code == 0
    assert "model_mode=skipped_unchanged" in result.output
    assert "model-validation trading_days=60" in result.output
    assert "p10=0.070000" in result.output
    assert "opening_gate_p10=0.130000" in result.output


def test_platform_run_reports_a_redacted_downstream_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")

    class StubWorkflow:
        def __init__(self, configured: Settings, **kwargs: object) -> None:
            del configured, kwargs

        def run(self, **kwargs: object) -> PlatformRunResult:
            del kwargs
            completed = PlatformRunResult(
                "succeeded",
                date(2024, 1, 6),
                "incremental",
                date(2024, 1, 5),
                dataset_mode="incremental",
            )
            try:
                raise DataError("sensitive model detail")
            except DataError as exc:
                raise PlatformWorkflowError("model", completed) from exc

    monkeypatch.setattr(platform_cli, "get_settings", lambda: settings)
    monkeypatch.setattr(platform_cli, "DailyPlatformWorkflow", StubWorkflow)

    result = CliRunner().invoke(app, ["run", "--no-preflight"])

    assert result.exit_code == 1
    assert "data_mode=incremental" in result.output
    assert "dataset_mode=incremental" in result.output
    assert "failed_stage=model" in result.output
    assert "error_type=DataError" in result.output
    assert "sensitive model detail" not in result.output
