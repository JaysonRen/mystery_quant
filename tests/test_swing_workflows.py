"""Offline acceptance tests for the independent short-swing workflows."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from test_swing_p2 import _source_frames, _SwingRepository
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.config import Settings
from mystery_quant.dataset.swing_workflow import SwingDatasetWorkflow
from mystery_quant.selection import swing_workflow as swing_workflow_module
from mystery_quant.selection.swing_workflow import (
    SwingWorkflowError,
    run_swing_prediction,
    run_swing_research,
)


def _built_settings(
    tmp_path: Path, *, random_seeds: int = 2
) -> tuple[Settings, list[date], _SwingRepository]:
    sessions, frames = _source_frames()
    settings = Settings(
        _env_file=None,
        swing={
            "output_root": tmp_path / "short_swing",
            "first_signal_date": sessions[0],
            "research": {"random_control_seeds": random_seeds},
        },
    )
    repository = _SwingRepository(sessions, frames)
    SwingDatasetWorkflow(repository, settings).build(fresh=True)
    return settings, sessions, repository


def test_swing_cli_is_independent_and_old_run_remains_registered() -> None:
    runner = CliRunner()

    swing_help = runner.invoke(app, ["swing", "--help"])
    root_help = runner.invoke(app, ["run", "--help"])

    assert swing_help.exit_code == 0, swing_help.output
    assert "build" in swing_help.output
    assert "research" in swing_help.output
    assert "predict" in swing_help.output
    assert root_help.exit_code == 0, root_help.output


def test_swing_prediction_publishes_a_manual_review_result(tmp_path: Path) -> None:
    settings, sessions, _ = _built_settings(tmp_path)

    result = run_swing_prediction(settings, as_of_date=sessions[0])

    assert result.status == "no_candidates"
    decision = json.loads(result.decision_path.read_text(encoding="utf-8"))
    assert decision["candidate_count"] == 0
    assert decision["execution_mode"] == "manual_review_only"
    assert decision["contract_id"] == "short_swing_v1"
    assert decision["replay"] is True
    assert (result.output_path / "manifest.json").exists()
    prediction_pointer = json.loads(
        (settings.swing.output_root / "predictions" / "current.json").read_text(encoding="utf-8")
    )
    assert prediction_pointer["output_path"].endswith(
        str(result.output_path.relative_to(settings.swing.output_root))
    )
    candidates = pd.read_csv(result.output_path / "candidates.csv")
    assert list(candidates.columns)[0:4] == [
        "signal_date",
        "generated_at",
        "expected_entry_date",
        "entry_date_status",
    ]


def test_swing_prediction_rejects_stale_dates_without_writing_output(tmp_path: Path) -> None:
    settings, sessions, _ = _built_settings(tmp_path)

    with pytest.raises(SwingWorkflowError, match="newer than the dataset"):
        run_swing_prediction(settings, as_of_date=sessions[-1].replace(year=2030))

    assert not (settings.swing.output_root / "predictions").exists()


def test_swing_prediction_rejects_contract_hash_mismatch(tmp_path: Path) -> None:
    settings, sessions, _ = _built_settings(tmp_path)
    pointer_path = settings.swing.output_root / "current.json"
    pointer = json.loads(pointer_path.read_text(encoding="utf-8"))
    pointer["contract_hash"] = "mismatch"
    pointer_path.write_text(json.dumps(pointer), encoding="utf-8")

    with pytest.raises(SwingWorkflowError, match="contract hash"):
        run_swing_prediction(settings, as_of_date=sessions[0])

    assert not (settings.swing.output_root / "predictions").exists()


def test_swing_research_publishes_rule_and_fixed_random_trials(tmp_path: Path) -> None:
    settings, sessions, repository = _built_settings(tmp_path, random_seeds=2)

    result = run_swing_research(
        repository,
        settings,
        start_date=sessions[100],
        end_date=sessions[102],
        suite="core",
    )

    assert result.status == "completed"
    assert result.decision == "insufficient_evidence"
    assert result.trial_count == 3
    manifest = json.loads((result.output_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["model_status"] == "deferred_p3"
    assert manifest["research_decision"] == "insufficient_evidence"
    assert manifest["random_control_seed_count"] == 2
    metrics = json.loads((result.output_path / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["evaluation"]["decision"] == "insufficient_evidence"
    assert "25" in metrics["evaluation"]["cost_stress"]
    assert "40" in metrics["evaluation"]["comparisons"]["rule_vs_cash"]["bootstrap"]
    research_pointer = json.loads(
        (settings.swing.output_root / "research" / "current.json").read_text(encoding="utf-8")
    )
    assert research_pointer["experiment_id"] == result.experiment_id
    assert research_pointer["research_decision"] == "insufficient_evidence"
    registry = pd.read_csv(result.output_path / "trial_registry.csv")
    assert registry["trial_id"].tolist() == ["rule", "random-000", "random-001"]
    assert (result.output_path / "candidate_intents.csv").exists()
    assert (result.output_path / "orders.csv").exists()
    assert (result.output_path / "fills.csv").exists()
    assert (result.output_path / "trades.csv").exists()
    assert (result.output_path / "nav.csv").exists()


def test_swing_research_failure_does_not_create_a_partial_generation(tmp_path: Path) -> None:
    settings, sessions, repository = _built_settings(tmp_path, random_seeds=1)

    with pytest.raises(SwingWorkflowError, match="exceeds the dataset"):
        run_swing_research(
            repository,
            settings,
            start_date=sessions[100],
            end_date=sessions[-1].replace(year=2030),
        )

    research_root = settings.swing.output_root / "research"
    assert not research_root.exists()


def test_swing_research_keeps_previous_pointer_when_publish_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, sessions, repository = _built_settings(tmp_path, random_seeds=1)
    first = run_swing_research(
        repository,
        settings,
        start_date=sessions[100],
        end_date=sessions[102],
    )
    pointer_path = settings.swing.output_root / "research" / "current.json"
    previous_pointer = pointer_path.read_bytes()

    def fail_publish(path: Path, value: object) -> None:
        del path, value
        raise OSError("synthetic pointer failure")

    monkeypatch.setattr(swing_workflow_module, "_write_json_atomic", fail_publish)
    with pytest.raises(OSError, match="synthetic pointer failure"):
        run_swing_research(
            repository,
            settings,
            start_date=sessions[100],
            end_date=sessions[102],
        )

    assert first.output_path.exists()
    assert pointer_path.read_bytes() == previous_pointer
