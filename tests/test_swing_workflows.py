"""Offline acceptance tests for the independent short-swing workflows."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest
from test_swing_p2 import _source_frames, _SwingRepository
from typer.testing import CliRunner

from mystery_quant.backtest.context import CandidateIntent
from mystery_quant.backtest.engine import _group_events, run_account
from mystery_quant.cli.main import app
from mystery_quant.cli.swing_workflows import _round2_settings
from mystery_quant.config import Settings
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.dataset.swing_workflow import SwingDatasetWorkflow
from mystery_quant.selection import swing_round2_research as swing_round2_research_module
from mystery_quant.selection import swing_workflow as swing_workflow_module
from mystery_quant.selection.swing_events import build_swing_events
from mystery_quant.selection.swing_workflow import (
    SwingWorkflowError,
    run_swing_prediction,
    run_swing_research,
)
from mystery_quant.strategies.swing import select_random_control, select_swing_candidates
from mystery_quant.utils.progress import ProgressUpdate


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
    research_help = runner.invoke(app, ["swing", "research", "--help"])
    assert research_help.exit_code == 0, research_help.output
    assert "--suite" in research_help.output
    assert "--progress" in research_help.output
    assert "--no-progress" in research_help.output
    train_help = runner.invoke(app, ["swing", "train", "--help"])
    assert train_help.exit_code == 0, train_help.output
    assert "--progress" in train_help.output
    assert "--no-progress" in train_help.output
    assert root_help.exit_code == 0, root_help.output


def test_round2_settings_freeze_registered_research_budget() -> None:
    settings = Settings(
        _env_file=None,
        swing={"research": {"random_control_seeds": 3, "bootstrap_samples": 30}},
    )

    round2_settings = _round2_settings(settings)

    assert round2_settings.swing.contract_id == "swing_round2_20260921"
    assert round2_settings.swing.research.random_control_seeds == 200
    assert round2_settings.swing.research.bootstrap_samples == 5_000


def test_round2_rule_suite_replays_only_fixed_rule_and_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = [date(2026, 1, 5) + timedelta(days=index) for index in range(8)]
    signal_start, signal_end, account_end = sessions[1], sessions[3], sessions[-1]
    root = tmp_path / "short_swing"
    generation = root / "generation"
    generation.mkdir(parents=True)
    feature_rows = pd.DataFrame(
        {
            "signal_date": sessions[1:4],
            "ts_code": ["600001.SH"] * 3,
            "eligibility_status": ["eligible"] * 3,
            "relative_return_20d": [0.1] * 3,
            "distance_ma5": [0.0] * 3,
            "close_location": [0.5] * 3,
            "volatility_20d": [0.02] * 3,
            "distance_ma20": [0.01] * 3,
            "ma20_slope_5d": [0.01] * 3,
            "return_20d": [0.03] * 3,
            "return_3d": [0.01] * 3,
            "atr14_pct": [0.02] * 3,
            "market_breadth_ma20": [0.5] * 3,
            "market_return_1d": [0.0] * 3,
            "log_median_amount20": [17.0] * 3,
        }
    )
    feature_rows.to_csv(generation / "features.csv", index=False)
    pd.DataFrame({"session_date": [value.isoformat() for value in sessions]}).to_csv(
        generation / "calendar.csv", index=False
    )
    state = {
        "generation_id": "synthetic-round2",
        "source_snapshot_id": "synthetic-source",
        "completed_signal_date": signal_end.isoformat(),
    }
    settings = Settings(
        _env_file=None,
        swing={
            "contract_id": "swing_round2_20260921",
            "output_root": root,
            "research": {"random_control_seeds": 200, "bootstrap_samples": 5_000},
        },
    )
    account_calls: list[int] = []
    progress: list[ProgressUpdate] = []
    original_run_account = swing_round2_research_module.run_account

    def track_account(*args: object, **kwargs: object) -> object:
        fees = kwargs["fees"]
        account_calls.append(fees.impact_bps)
        return original_run_account(*args, **kwargs)

    def reject_model_load(*args: object, **kwargs: object) -> None:
        del args, kwargs
        raise AssertionError("the rule-only suite must not inspect model artifacts")

    empty_candidates = pd.DataFrame(columns=["signal_date", "ts_code", "rank", "score"])
    monkeypatch.setattr(
        swing_round2_research_module,
        "_ROUND2_RULE_START_DATE",
        signal_start,
    )
    monkeypatch.setattr(swing_round2_research_module, "_ROUND2_RULE_END_DATE", signal_end)
    monkeypatch.setattr(
        swing_round2_research_module,
        "_ROUND2_RULE_ACCOUNT_END_DATE",
        account_end,
    )
    monkeypatch.setattr(
        swing_round2_research_module,
        "_load_generation",
        lambda _: (root, generation, state),
    )
    monkeypatch.setattr(
        swing_round2_research_module,
        "select_swing_candidates",
        lambda *args, **kwargs: empty_candidates.copy(),
    )
    monkeypatch.setattr(
        swing_round2_research_module,
        "_load_model_candidates",
        reject_model_load,
    )
    monkeypatch.setattr(swing_round2_research_module, "run_account", track_account)

    result = run_swing_research(
        object(),
        settings,
        start_date=signal_start,
        end_date=signal_end,
        suite="round2-rule",
        progress_callback=progress.append,
    )

    manifest = json.loads((result.output_path / "manifest.json").read_text(encoding="utf-8"))
    metrics = json.loads((result.output_path / "metrics.json").read_text(encoding="utf-8"))
    registry = pd.read_csv(result.output_path / "trial_registry.csv")
    nav = pd.read_csv(result.output_path / "nav.csv")
    candidate_intents = pd.read_csv(result.output_path / "candidate_intents.csv")
    assert result.trial_count == 201
    assert manifest["suite"] == "round2-rule"
    assert manifest["random_control_seed_count"] == 200
    assert manifest["account_end_date"] == account_end.isoformat()
    assert metrics["evaluation_kind"] == "round2_m2_fixed_rule_replay"
    assert metrics["evaluation"]["is_out_of_sample"] is False
    assert progress[-1].task == "swing-research-round2-rule"
    assert progress[-1].stage == "account-replay"
    assert progress[-1].completed == progress[-1].total == 201
    assert len(registry.loc[registry["trial_id"].str.startswith("random-")]) == 200
    assert len(nav.index) == 201 * len(sessions[1:])
    assert candidate_intents.empty
    assert account_calls.count(10) == 201
    assert account_calls.count(25) == 201
    assert account_calls.count(50) == 201


def test_round2_rule_feature_stream_matches_full_frame_random_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions = tuple(date(2026, 2, 2) + timedelta(days=index) for index in range(3))
    rows = [
        {
            "signal_date": session,
            "ts_code": f"60000{index}.SH",
            "eligibility_status": "eligible",
            "relative_return_20d": index / 10,
            "distance_ma5": 0.0,
            "close_location": 0.5,
            "volatility_20d": index / 100,
            "distance_ma20": 0.01,
            "ma20_slope_5d": 0.01,
            "return_20d": 0.02,
            "return_3d": 0.01,
            "atr14_pct": 0.02,
            "market_breadth_ma20": 0.5,
            "market_return_1d": 0.0,
            "log_median_amount20": 16.0 + index,
        }
        for session in sessions
        for index in range(1, 9)
    ]
    features = pd.DataFrame(rows).sort_values(["signal_date", "ts_code"], kind="mergesort")
    feature_path = tmp_path / "features.csv"
    features.to_csv(feature_path, index=False)
    settings = Settings(
        _env_file=None,
        memory={
            "reserve_mib": 64,
            "target_fraction": 1,
            "min_target_mib": 1,
            "max_target_mib": 1,
            "min_csv_rows": 2,
            "max_csv_rows": 2,
        },
    )

    def choose_two(frame: pd.DataFrame, **kwargs: object) -> pd.DataFrame:
        del kwargs
        selected = frame.sort_values(
            ["relative_return_20d", "ts_code"], ascending=[False, True], kind="mergesort"
        ).head(2)
        return selected.assign(
            rank=[1, 2],
            selector_id="synthetic_rule",
            score=selected["relative_return_20d"].to_numpy(),
        ).loc[:, ["signal_date", "ts_code", "rank", "selector_id", "score"]]

    monkeypatch.setattr(swing_round2_research_module, "select_swing_candidates", choose_two)
    trials, rule, streamed_rows, streamed_dates = (
        swing_round2_research_module._load_round2_rule_trials(
            feature_path,
            settings,
            sessions,
            progress_callback=None,
            task="test-round2-stream",
        )
    )
    expected_rule = pd.concat(
        [choose_two(day) for _, day in features.groupby("signal_date", sort=True)],
        ignore_index=True,
    )

    assert streamed_rows == len(features.index)
    assert streamed_dates == len(sessions)
    pd.testing.assert_frame_equal(rule, expected_rule, check_dtype=False)
    for seed in (0, 17, 199):
        expected = select_random_control(
            features,
            seed=seed,
            reference_candidates=expected_rule,
        )
        pd.testing.assert_frame_equal(
            trials[f"random-rule-{seed:03d}"][2],
            expected,
            check_dtype=False,
        )


def test_round2_market_event_store_is_chunked_and_equivalent(
    tmp_path: Path,
) -> None:
    sessions, frames = _source_frames(days=24)
    repository = _SwingRepository(sessions, frames)
    selected_sessions = tuple(sessions[4:17])
    codes = ["600001.SH", "600002.SH"]
    settings = Settings(
        _env_file=None,
        memory={
            "reserve_mib": 64,
            "target_fraction": 1,
            "min_target_mib": 1,
            "max_target_mib": 2,
            "max_session_batch": 3,
        },
        swing={"output_root": tmp_path / "short_swing", "batch_sessions": 3},
    )
    observations = repository.get_partition_observations(
        STOCK_ST_DATASET,
        selected_sessions[0],
        selected_sessions[-1],
    )
    suspend_observations = repository.get_partition_observations(
        STOCK_SUSPEND_DATASET,
        selected_sessions[0],
        selected_sessions[-1],
    )
    expected = build_swing_events(
        frames[STOCK_DAILY_DATASET],
        frames[STOCK_LIMIT_DATASET],
        frames[STOCK_SUSPEND_DATASET],
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_ST_DATASET],
        stock_st_observations=observations,
        stock_suspend_observations=suspend_observations,
        calendar=selected_sessions,
        codes=codes,
    )
    store = swing_round2_research_module._market_events(
        repository,
        settings,
        codes,
        selected_sessions,
        progress_callback=None,
        task="test-market-events",
    )
    try:
        assert store.event_count == len(expected.openings)
        assert len(repository.raw_calls) % 5 == 0
        for _, batch_start, batch_end in repository.raw_calls:
            assert sessions.index(batch_end) - sessions.index(batch_start) + 1 <= 3
        for key, expected_opening in expected.openings.items():
            assert store.open_events[key[0]][key[1]] == expected_opening
        for key, expected_closing in expected.closings.items():
            assert store.close_events[key[0]][key[1]] == expected_closing
        assert _group_events(store.open_events, "session_date") is store.open_events
        intents = [CandidateIntent(selected_sessions[0], codes[0], 1)]
        lazy_result = run_account(
            selected_sessions,
            intents,
            store.open_events,
            store.close_events,
        )
        eager_result = run_account(
            selected_sessions,
            intents,
            expected.open_events,
            expected.close_events,
        )
        assert lazy_result.nav_history == eager_result.nav_history
        assert lazy_result.orders == eager_result.orders
        assert lazy_result.fills == eager_result.fills
    finally:
        store.close()


def test_swing_dataset_semantics_match_across_batch_budgets(tmp_path: Path) -> None:
    sessions, frames = _source_frames(days=65)
    repository = _SwingRepository(sessions, frames)
    reference_features: pd.DataFrame | None = None
    reference_labels: pd.DataFrame | None = None
    reference_candidates: pd.DataFrame | None = None
    source_snapshots: set[str] = set()

    for batch_sessions in (1, 5, 20, 60, 200):
        output_root = tmp_path / f"batch-{batch_sessions}"
        settings = Settings(
            _env_file=None,
            memory={
                "reserve_mib": 64,
                "target_fraction": 1.0,
                "min_target_mib": 1,
                "max_target_mib": 256,
                "max_session_batch": batch_sessions,
            },
            swing={
                "contract_id": "swing_round2_20260921",
                "output_root": output_root,
                "first_signal_date": sessions[0],
                "batch_sessions": batch_sessions,
                "universe": {"minimum_observed_bars": 25},
            },
        )
        result = SwingDatasetWorkflow(repository, settings).build(
            fresh=True,
            start_date=sessions[-5],
            end_date=sessions[-1],
        )
        features = pd.read_csv(result.features_path)
        labels = pd.read_csv(result.labels_path)
        state = json.loads(result.state_path.read_text(encoding="utf-8"))
        candidates = select_swing_candidates(features)
        source_snapshots.add(str(state["source_snapshot_id"]))

        if reference_features is None:
            reference_features = features
            reference_labels = labels
            reference_candidates = candidates
            continue

        pd.testing.assert_frame_equal(
            features,
            reference_features,
            check_dtype=False,
            check_exact=False,
            rtol=1e-10,
            atol=1e-12,
        )
        pd.testing.assert_frame_equal(
            labels,
            reference_labels,
            check_dtype=False,
            check_exact=False,
            rtol=1e-10,
            atol=1e-12,
        )
        pd.testing.assert_frame_equal(
            candidates,
            reference_candidates,
            check_dtype=False,
            check_exact=False,
            rtol=1e-10,
            atol=1e-12,
        )

    assert len(source_snapshots) == 1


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
    progress: list[ProgressUpdate] = []

    result = run_swing_research(
        repository,
        settings,
        start_date=sessions[100],
        end_date=sessions[102],
        suite="core",
        progress_callback=progress.append,
    )

    assert result.status == "completed"
    assert result.decision == "insufficient_evidence"
    assert result.trial_count == 3
    replay_progress = [update for update in progress if update.stage == "account-replay"]
    assert replay_progress[-1].completed == replay_progress[-1].total == 3
    assert any(update.stage == "random-controls" for update in progress)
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
