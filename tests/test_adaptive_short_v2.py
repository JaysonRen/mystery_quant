"""V2 run states, content recovery and offline economic review scenarios."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from test_adaptive_short_probe import inputs as inputs

from mystery_quant.config import AdaptiveShortResources
from mystery_quant.research import adaptive_short_probe as workflow
from mystery_quant.research import adaptive_short_runtime as runtime
from mystery_quant.research.adaptive_short_saved_review import read_json, verify_files
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError


@pytest.fixture
def mini(inputs, monkeypatch):
    repository, root, _ = inputs
    repository.dates = tuple(day for day in repository.dates if day.isoformat() < "2018-02-10")
    for key, frame in repository.frames.items():
        repository.frames[key] = frame.loc[frame.trade_date.isin(repository.dates)].copy()
    for key, frame in repository.observations.items():
        repository.observations[key] = frame.loc[frame.partition_date.isin(repository.dates)].copy()
    monkeypatch.setattr(workflow, "YEARS", (2018,))
    return repository, root


def test_no_announcement_preflight_and_partial_years_do_not_block(mini):
    repository, root = mini
    result = workflow.run_adaptive_short(
        repository, "preflight", project_root=root, preflight_only=True
    )
    assert result["execution_status"] == "completed" and result["can_start_probe"]
    assert (
        "equity_evidence"
        not in read_json(root / "outputs/adaptive_short_v2/preflight/contract.json")["contract"]
    )
    assert all(call[0] != "raw.stock_daily_basic" for call in repository.calls)


def test_pause_resume_matches_uninterrupted_and_docs_do_not_invalidate(mini):
    repository, root = mini
    full = workflow.run_adaptive_short(repository, "full", project_root=root)
    assert full["execution_status"] == "completed"

    def stop_after_first(_):
        raise KeyboardInterrupt

    partial = workflow.run_adaptive_short(
        repository, "resumed", project_root=root, progress=stop_after_first
    )
    assert partial["execution_status"] == "interrupted" and partial["completed_months"] == 1
    (root / "README.md").write_text("changed explanation", "utf-8")
    unrelated = root / "src/mystery_quant/model/unused.py"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("UNUSED=2", "utf-8")
    completed = workflow.run_adaptive_short(repository, "resumed", project_root=root, resume=True)
    assert completed["execution_status"] == "completed"
    assert read_json(Path(full["output_dir"]) / "metrics.json") == read_json(
        Path(completed["output_dir"]) / "metrics.json"
    )
    assert completed["resources"]["elapsed_seconds"] >= partial["resources"]["elapsed_seconds"]
    verify_files(
        Path(completed["output_dir"]),
        read_json(Path(completed["output_dir"]) / "manifest.json")["files"],
    )
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(repository, "resumed", project_root=root)


@pytest.mark.parametrize("change", ["block", "code", "raw", "observation"])
def test_resume_rejects_corruption_and_changed_consumed_inputs(mini, monkeypatch, change):
    repository, root = mini
    hint = {"revision": 1}
    monkeypatch.setattr(repository, "get_source_identity", lambda: dict(hint), raising=False)
    result = workflow.run_adaptive_short(
        repository,
        "interrupted",
        project_root=root,
        progress=lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    assert result["execution_status"] == "interrupted"
    if change == "block":
        path = (
            root / "outputs/adaptive_short_v2/interrupted/.work/probe/blocks/2018-01/events.csv.gz"
        )
        path.write_bytes(b"corrupt")
    elif change == "code":
        (root / "src/mystery_quant/research/adaptive_short_probe.py").write_text(
            "VERSION=3", "utf-8"
        )
    elif change == "raw":
        repository.frames["raw.stock_daily"].loc[:, "pct_chg"] = 20
        hint["revision"] = 2
    else:
        repository.observations["raw.stock_st"].loc[:, "observation_status"] = "failed"
        hint["revision"] = 2
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(repository, "interrupted", project_root=root, resume=True)
    assert not (root / "outputs/adaptive_short_v2/interrupted/probe").exists()


def test_elapsed_and_output_only_warn_and_historical_rss_does_not_restop(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "tree_rss", lambda: 123)
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda _: SimpleNamespace(free=10**10))
    root = tmp_path / "run"
    path = root / ".work/probe-resources.json"
    runtime.atomic_json(path, {"elapsed_seconds": 8000, "peak_tree_rss_bytes": 4 * 1024**3})
    (root / "data.bin").write_bytes(b"12345")
    with runtime.StageBudget(root, "probe", 7200, output_bytes=1) as budget:
        assert budget.reason is None and budget.current == 123
        assert set(budget.warnings) == {"elapsed", "output"}
        budget.write_json(root / "small.json", {"ok": True})


@pytest.mark.parametrize("reason", ["rss", "disk"])
def test_current_resource_pressure_pauses_and_is_resumable(mini, monkeypatch, reason):
    repository, root = mini
    monkeypatch.setattr(runtime, "tree_rss", lambda: 3 * 1024**3 if reason == "rss" else 1)
    monkeypatch.setattr(
        runtime.shutil,
        "disk_usage",
        lambda _: SimpleNamespace(free=0 if reason == "disk" else 10**10),
    )
    result = workflow.run_adaptive_short(
        repository, "paused", project_root=root, preflight_only=True
    )
    assert result["execution_status"] == "paused" and result["reason"] == reason
    assert not (root / "outputs/adaptive_short_v2/paused/preflight").exists()
    monkeypatch.setattr(runtime, "tree_rss", lambda: 123)
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda _: SimpleNamespace(free=10**10))
    completed = workflow.run_adaptive_short(
        repository, "paused", project_root=root, preflight_only=True, resume=True
    )
    assert completed["execution_status"] == "completed"


def test_fixed_and_dynamic_outputs_are_distinct_modes(mini):
    repository, root = mini
    result = workflow.run_adaptive_short(
        repository, "fixed", project_root=root, research_mode="fixed_d1_d5"
    )
    metrics = read_json(Path(result["output_dir"]) / "metrics.json")
    assert not metrics["dynamic_exit_evaluated"] and metrics["research_mode"] == "fixed_d1_d5"
    assert metrics["research_conclusion"] in {
        "not_supported",
        "not_evaluable",
        "promising_in_proxy_scope",
    }
    assert "annualized_return" not in metrics and "nav" not in metrics


def test_research_resource_settings_are_validated():
    assert AdaptiveShortResources().warn_seconds == 7200
    with pytest.raises(ValueError):
        AdaptiveShortResources(pause_rss_bytes=0)


def test_month_retries_blocked_exit_beyond_initial_d5_window(mini, monkeypatch):
    repository, root = mini
    from datetime import date

    from test_adaptive_short_events import order

    original = workflow.month_features

    def fixed_close_signals(*args, **kwargs):
        features, raw, observations, sources = original(*args, **kwargs)
        if len(features):
            features["e3"] = -0.01
        return features, raw, observations, sources

    monkeypatch.setattr(workflow, "month_features", fixed_close_signals)
    signal = date(2018, 1, 31)
    intent = order(
        event_id="blocked",
        signal_date=signal,
        ts_code="000002.SZ",
        variant="ungated",
        limit_cents=5000,
    )
    monkeypatch.setattr(
        workflow, "freeze_intents", lambda candidates, bp: [intent] if bp == 10 else []
    )
    limits = repository.frames["raw.stock_limit"]
    limits.loc[
        limits.trade_date.eq(date(2018, 2, 7)) & limits.ts_code.eq(intent.ts_code), "down_limit"
    ] = 10
    directory = root / "outputs/month"
    with runtime.StageBudget(root / "outputs", "month") as budget:
        market, _ = workflow.read_market(
            repository, repository.dates, repository.dates[0], repository.dates[-1], budget.check
        )
        metadata = workflow._compute_month(
            repository, repository.dates, market, signal, signal, directory, budget, "dynamic_exit"
        )
    events = pd.read_csv(directory / "events.csv.gz")
    assert events.iloc[0].exit_date == "2018-02-08"
    assert events.iloc[0].status == "proxy_computable" and events.iloc[0].blocked_days == 1
    assert any(
        source.get("code") == intent.ts_code and source["start"] > "2017-01-01"
        for source in metadata["sources"]
    )


def test_repository_read_guard_excludes_writers_but_allows_queries(tmp_path):
    from mystery_quant.data.lock import LockError
    from mystery_quant.data.repository import DuckDBRepository
    from mystery_quant.data.storage import DuckDBStorage

    storage = DuckDBStorage(tmp_path / "temporary.duckdb")
    storage.initialize()
    repository = DuckDBRepository(storage)
    with repository.read_guard():
        assert repository.get_trading_dates() == ()
        with pytest.raises(LockError), storage.connect():
            pass


def test_missing_all_factors_produces_unknown_dates_not_cash_zeros(mini):
    repository, root = mini
    repository.frames["raw.stock_adj_factor"].loc[:, "adj_factor"] = float("nan")
    result = workflow.run_adaptive_short(repository, "missing-factors", project_root=root)
    metrics = read_json(Path(result["output_dir"]) / "metrics.json")
    assert (
        result["execution_status"] == "completed"
        and metrics["research_conclusion"] == "not_evaluable"
    )
    assert metrics["coverage"]["intents"] == 0
    base = metrics["cost_scenarios"]["10"]
    assert base["strategy"]["unknown_batch_dates"] == metrics["coverage"]["signal_dates"]
    assert base["matched"]["known_dates"] == 0


def test_code_identity_ignores_comments_and_docstrings(mini):
    _, root = mini
    before = workflow.code_identity(root)
    path = root / "src/mystery_quant/research/adaptive_short_probe.py"
    path.write_text('"""Changed explanation."""\nVERSION=2  # edited comment\n', "utf-8")
    assert workflow.code_identity(root) == before


def test_disk_write_failure_preserves_checkpoint_and_returns_pause(mini, monkeypatch):
    import errno

    repository, root = mini
    original = workflow._compute_month
    calls = []

    def fail_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "simulated disk exhausted")
        return original(*args, **kwargs)

    monkeypatch.setattr(workflow, "_compute_month", fail_second)
    result = workflow.run_adaptive_short(repository, "disk-write", project_root=root)
    assert result["execution_status"] == "paused" and result["reason"] == "disk_write_failed"
    assert result["completed_months"] == 1
    checkpoint = Path(result["output_dir"]) / "checkpoint.json"
    assert len(read_json(checkpoint)["blocks"]) == 1
    monkeypatch.setattr(workflow, "_compute_month", original)
    completed = workflow.run_adaptive_short(
        repository, "disk-write", project_root=root, resume=True
    )
    assert completed["execution_status"] == "completed"


def test_elapsed_warning_includes_preflight_stage(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "tree_rss", lambda: 123)
    root = tmp_path / "run"
    runtime.atomic_json(root / ".work/preflight-resources.json", {"elapsed_seconds": 4000})
    runtime.atomic_json(root / ".work/probe-resources.json", {"elapsed_seconds": 4000})
    with runtime.StageBudget(root, "probe") as budget:
        assert budget.reason is None and "elapsed" in budget.warnings
        assert budget.snapshot()["task_elapsed_seconds"] >= 8000
