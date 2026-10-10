"""Frozen single-policy final evaluation, acceptance, identity and recovery counterexamples."""

from __future__ import annotations

import shutil
from dataclasses import asdict
from datetime import date

import pandas as pd
import pytest
from test_surge_v2_freeze import final_inputs
from test_surge_v2_inputs import FakeRepository, raw_frame
from test_surge_v2_inputs import cli_environment as cli_environment
from test_surge_v2_inputs import repository as repository
from test_surge_v2_models import annual_summary
from test_surge_v2_models import fake_lightgbm as fake_lightgbm
from test_surge_v2_models import fit_inputs as fit_inputs
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.dataset import surge_v2_final as dataset
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_workflow import _atomic_json, _read_json, _read_month
from mystery_quant.research import surge_v2_final as final
from mystery_quant.research.surge_v2_final_metrics import (
    assess_surge_v2_final_scenario,
    summarize_surge_v2_final,
)
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract, SurgeV2IdentityError
from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe
from mystery_quant.selection.surge_v2_selection import SEGMENTS


def final_days():
    days = tuple(pd.bdate_range("2026-03-11", "2026-09-10").date)
    holidays = {
        date(2026, 4, 6),
        date(2026, 5, 1),
        date(2026, 5, 4),
        date(2026, 5, 5),
        date(2026, 6, 19),
    }
    return tuple(day for day in days if day not in holidays)


@pytest.fixture
def final_environment(repository, tmp_path, monkeypatch):
    days = (*tuple(pd.bdate_range("2025-12-01", "2026-03-10").date), *final_days())
    frames = {}
    for name, frame in repository.frames.items():
        if frame.empty or name == "raw.stock_basic":
            frames[name] = frame.iloc[:0].copy()
        else:
            template = frame.loc[frame.trade_date.eq(repository.dates[0])].to_dict("records")
            frames[name] = raw_frame(
                name, [{**row, "trade_date": day} for day in days for row in template]
            )
    observations = {}
    for name, frame in repository.observations.items():
        template = frame.iloc[0].to_dict()
        observations[name] = pd.DataFrame(
            [{**template, "partition_date": day} for day in days], columns=frame.columns
        )
    repo = FakeRepository(tuple(days), frames, observations)
    # 一次明确的 H1 突破，之后价格保持平稳；期末另有信号验证删失。
    for signal in (date(2026, 3, 11), date(2026, 9, 9)):
        price = 12 if signal.month == 3 else 14
        daily = frames["raw.stock_daily"]
        mask = daily.ts_code.eq("000001.SZ") & daily.trade_date.eq(signal)
        daily.loc[mask, ["open", "high", "low", "close", "amount", "pct_chg"]] = [
            price - 2,
            price + 0.2,
            price - 2,
            price,
            100000,
            20,
        ]
        following = daily.ts_code.eq("000001.SZ") & daily.trade_date.gt(signal)
        daily.loc[following, ["open", "high", "low", "close", "pre_close", "amount", "pct_chg"]] = [
            price,
            price + 0.1,
            price - 0.2,
            price,
            price,
            60000,
            0,
        ]
        limits = frames["raw.stock_limit"]
        limits.loc[
            limits.ts_code.eq("000001.SZ") & limits.trade_date.ge(signal),
            ["up_limit", "down_limit"],
        ] = [price + 2, price - 2]
    audited = []
    for start, end in final._month_bounds(date(2026, 3, 1), dataset.FINAL_END):
        audited.extend(_read_month(repo, start, end, tuple(days))[2])
    run = tmp_path / "outputs/surge_peer_v2/test"
    for stage in ("audit", "build", "study", "review/study", "freeze"):
        (run / stage).mkdir(parents=True)
        _atomic_json(run / stage / "manifest.json", {"outputs": {}})
    _atomic_json(run / "audit/contract.json", SurgeV2Contract().to_dict())
    parent = {"contract_sha256": "contract", "source_root_sha256": "source"}
    frozen = {
        "recipe_id": "h1-a0-b0-s0",
        "base_rule_id": "h1-a0-b0-s0",
        "rule": asdict(SurgeV2Recipe("h1", 0, 0, 0)),
        "strategy_kind": "rule",
    }
    _atomic_json(run / "freeze/frozen_recipe.json", frozen)
    sha = file_fingerprint(run / "freeze/frozen_recipe.json")["sha256"]
    monkeypatch.setattr(
        final, "_verified_freeze", lambda *args: (parent, frozen, tuple(days), audited)
    )
    return repo, tmp_path, run, sha, parent, frozen


def acceptance_inputs():
    labels = pd.DataFrame(
        [
            {
                "status": "resolved_proxy",
                "entry_date": day,
                "net_return": 0.01,
                "net_return_known_date": day,
                "buy_cash_cents": 100000,
                "exit_cash_cents": 101000,
                "sellable_window_target_touch": index < 10,
            }
            for index, day in enumerate(pd.bdate_range("2026-03-12", periods=50).date)
        ]
    )
    summary = {
        "cost_scenario": 25,
        "intraday_order": "stop_first",
        "total_return": 0.01,
        "max_drawdown": 0.10,
        "nav_known": True,
        "terminal_positions": 0,
    }
    stats = {"paired_known_difference": 0.10, "adverse_interval": [0.001, 0.2], "entry_dates": 50}
    stats["paired_dates"] = [
        {
            "matching_incomplete": False,
            "known_difference": 0.1,
            "known_controls": 10,
            "possible_controls": 10,
        }
        for _ in range(50)
    ]
    return summary, labels, stats


@pytest.mark.parametrize(
    "change,verdict",
    [
        ("none", "historical_proxy_passed"),
        ("zero_return", "research_rejected"),
        ("drawdown", "research_rejected"),
        ("advantage", "research_rejected"),
        ("interval_zero", "insufficient_evidence"),
        ("interval_unknown", "insufficient_evidence"),
        ("nav_unknown", "insufficient_evidence"),
        ("rows", "insufficient_evidence"),
        ("dates", "insufficient_evidence"),
        ("hits", "insufficient_evidence"),
        ("maturity", "insufficient_evidence"),
        ("cash", "insufficient_evidence"),
        ("infinity", "insufficient_evidence"),
        ("input", "insufficient_evidence"),
    ],
)
def test_final_fixed_gate_boundaries_and_unknowns(change, verdict):
    summary, labels, stats = acceptance_inputs()
    if change == "zero_return":
        summary["total_return"] = 0
    elif change == "drawdown":
        summary["max_drawdown"] = 0.10001
    elif change == "advantage":
        stats["paired_known_difference"] = 0
    elif change == "interval_zero":
        stats["adverse_interval"] = [0, 0.2]
    elif change == "interval_unknown":
        stats["adverse_interval"] = None
    elif change == "nav_unknown":
        summary["nav_known"], summary["total_return"] = False, None
    elif change == "rows":
        labels = labels.iloc[:-1]
    elif change == "dates":
        labels["entry_date"] = labels.entry_date.iloc[0]
    elif change == "hits":
        labels.loc[0, "sellable_window_target_touch"] = False
    elif change == "maturity":
        labels.loc[49, "net_return_known_date"] = date(2026, 9, 11)
    elif change == "cash":
        labels.loc[49, "exit_cash_cents"] = 0
    elif change == "infinity":
        labels.loc[49, "net_return"] = float("inf")
    result = assess_surge_v2_final_scenario(
        summary, labels, stats, evidence_complete=change != "input"
    )
    assert result["research_verdict"] == verdict
    assert result["recommendation_ready"] is False


def test_final_sensitivity_and_exact_scenario_registry():
    summary, labels, stats = acceptance_inputs()
    scenarios = [
        assess_surge_v2_final_scenario(
            {**summary, "cost_scenario": cost, "intraday_order": order}, labels, stats
        )
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    ]
    assert summarize_surge_v2_final(scenarios)["research_verdict"] == "historical_proxy_passed"
    scenarios[-1]["research_verdict"] = "research_rejected"
    assert summarize_surge_v2_final(scenarios)["research_verdict"] == "insufficient_evidence"
    with pytest.raises(ValueError):
        summarize_surge_v2_final(scenarios[:-1])
    with pytest.raises(ValueError):
        summarize_surge_v2_final(scenarios + scenarios[:1])
    scenarios[-1]["research_verdict"] = "pending"
    with pytest.raises(ValueError):
        summarize_surge_v2_final(scenarios)


def test_final_calendar_127_days_d4_and_missing_session():
    days = final_days()
    assert len(days) == 127 and final._final_calendar_complete(days)
    assert days[days.index(date(2026, 9, 4)) + 4] == date(2026, 9, 10)
    assert not final._final_calendar_complete(days[:-1])
    assert not final._final_calendar_complete(())


def test_final_single_policy_four_accounts_tail_and_resume_equivalence(
    final_environment, monkeypatch
):
    repo, root, run, sha, _, _ = final_environment
    import mystery_quant.model.surge_v2 as model

    monkeypatch.setattr(model.lightgbm, "train", lambda *a, **k: pytest.fail("final cannot train"))
    result = final.run_surge_v2_final(repo, "test", sha, project_root=root)
    manifest = _read_json(result.output_dir / "manifest.json")
    assert result.research_verdict == "insufficient_evidence"
    assert manifest["raw_read_cutoff"] == "2026-09-10" and not manifest["recommendation_ready"]
    metrics = _read_json(result.output_dir / "metrics.json")
    assert metrics["observed_sessions"] == 127 and len(metrics["scenarios"]) == 4
    queue = pd.read_csv(result.output_dir / "months/2026-03/candidates.csv.gz")
    assert set(queue.recipe_id) == {"h1-a0-b0-s0"} and queue.signal_date.min() == "2026-03-11"
    block = result.output_dir / "accounts/h1-a0-b0-s0/final/25-stop_first"
    labels = pd.read_csv(block / "labels.csv.gz")
    assert labels.entry_date.iloc[0] == "2026-03-12"
    assert labels.loc[labels.signal_date.eq("2026-09-09"), "net_return"].isna().all()
    assert _read_json(block / "account.json")["positions"]
    assert max(end for _, _, end in repo.calls) <= dataset.FINAL_END
    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, resume=True)
    expected = result.output_dir
    saved = run / "continuous"
    shutil.move(expected, saved)
    shutil.rmtree(run / ".work/final")

    def interrupt(update):
        if update.stage == "final_accounts" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, progress=interrupt)
    assert not (expected / "manifest.json").exists() and not (run / ".final.lock").exists()
    resumed = final.run_surge_v2_final(repo, "test", sha, project_root=root, resume=True)
    for path in saved.rglob("*.gz"):
        assert path.read_bytes() == (resumed.output_dir / path.relative_to(saved)).read_bytes()
    assert (saved / "metrics.json").read_bytes() == (
        resumed.output_dir / "metrics.json"
    ).read_bytes()


@pytest.mark.parametrize(
    "change",
    ["source", "observation", "code", "parent", "checkpoint", "block", "calendar", "frozen"],
)
def test_final_resume_identity_conflicts_reject_publication(final_environment, monkeypatch, change):
    repo, root, run, sha, _, frozen = final_environment

    def interrupt(update):
        if update.stage == "final_months" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, progress=interrupt)
    if change == "source":
        frame = repo.frames["raw.stock_daily"]
        frame.loc[frame.trade_date.eq(date(2026, 3, 11)), "amount"] += 1
    elif change == "observation":
        frame = repo.observations["raw.stock_daily"]
        frame.loc[frame.partition_date.eq(date(2026, 3, 11)), "run_id"] = "changed"
    elif change == "code":
        monkeypatch.setattr(final, "_code_hashes", lambda: {"changed": "code"})
    elif change == "parent":
        _atomic_json(run / "freeze/manifest.json", {"changed": True})
    elif change == "checkpoint":
        path = run / ".work/final/checkpoint.json"
        payload = _read_json(path)
        payload["blocks"] = {}
        _atomic_json(path, payload)
    elif change == "block":
        path = run / ".work/final/blocks/months/2026-03/features.csv.gz"
        path.write_bytes(path.read_bytes() + b"changed")
    elif change == "calendar":
        repo.dates = repo.dates[:-1]
        monkeypatch.setattr(
            final,
            "_verified_freeze",
            lambda *args: (
                {"contract_sha256": "contract", "source_root_sha256": "source"},
                frozen,
                repo.dates,
                [],
            ),
        )
    elif change == "frozen":
        sha = "f" * 64
    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, resume=True)
    assert not (run / "final/manifest.json").exists()


def test_final_cli_progress_switch_preserves_business_outputs_and_reports_verdict(
    final_environment, cli_environment, monkeypatch
):
    repo, _, run, sha, _, _ = final_environment
    monkeypatch.setattr(cli_environment, "DuckDBRepository", lambda storage: repo)

    def invoke(name, enabled):
        log = run / "logs" / (name + ".log")
        args = [
            "research",
            "surge-v2",
            "final",
            "--research-id",
            "test",
            "--frozen-sha256",
            sha,
            "--log-file",
            str(log),
        ]
        if not enabled:
            args += ["--no-progress"]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        assert "research_verdict=insufficient_evidence" in result.output
        log.rename(log.with_suffix(".closed"))

    invoke("enabled", True)
    saved = run / "progress-on"
    shutil.move(run / "final", saved)
    shutil.rmtree(run / ".work/final")
    invoke("disabled", False)
    for path in saved.rglob("*.gz"):
        assert path.read_bytes() == (run / "final" / path.relative_to(saved)).read_bytes()
    assert (saved / "metrics.json").read_bytes() == (run / "final/metrics.json").read_bytes()


def test_final_half_block_is_not_counted_and_is_rebuilt(final_environment, monkeypatch):
    repo, root, run, sha, _, _ = final_environment
    original = final._install

    def interrupt(work, key, *args):
        partial = work.parent / "study-partials/half-final"
        partial.mkdir(parents=True)
        (partial / "features.csv.gz").write_bytes(b"half")
        raise KeyboardInterrupt

    monkeypatch.setattr(final, "_install", interrupt)
    with pytest.raises(KeyboardInterrupt):
        final.run_surge_v2_final(repo, "test", sha, project_root=root)
    checkpoint = _read_json(run / ".work/final/checkpoint.json")
    assert checkpoint["blocks"] == {} and checkpoint["sources"] == {}
    assert not (run / "final/manifest.json").exists()
    monkeypatch.setattr(final, "_install", original)
    result = final.run_surge_v2_final(repo, "test", sha, project_root=root, resume=True)
    assert result.execution_status == "completed"
    assert not any(
        "half-final" in name for name in _read_json(result.output_dir / "manifest.json")["outputs"]
    )


def test_final_month_reads_61_market_day_prefix_and_never_crosses_cutoff(final_environment):
    repo, _, _, _, _, _ = final_environment
    audited = _read_month(repo, date(2026, 9, 1), date(2026, 9, 10), repo.dates)[2]
    repo.calls.clear()
    dataset.read_surge_v2_final_month(
        repo, date(2026, 9, 1), date(2026, 9, 10), repo.dates, audited
    )
    prior = tuple(day for day in repo.dates if day < date(2026, 9, 1))[-61:]
    assert len(prior) == 61
    assert all(start == prior[0] and end == date(2026, 9, 10) for _, start, end in repo.calls)
    with pytest.raises(ValueError):
        dataset.read_surge_v2_final_month(
            repo, date(2026, 9, 1), date(2026, 9, 11), repo.dates, audited
        )


def test_final_account_day_interrupt_resumes_without_repeating_completed_cash_flow(
    final_environment,
):
    repo, root, run, sha, _, _ = final_environment
    seen = []

    def interrupt(update):
        if update.unit == "session" and update.completed == 3:
            seen.append(update)
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, progress=interrupt)
    assert seen
    path = next((run / ".work/final/active").rglob("account.json"))
    saved = _read_json(path)
    assert saved["state"]["next_calendar_index"] == 3
    previous_fills = saved["state"]["fills"]
    result = final.run_surge_v2_final(repo, "test", sha, project_root=root, resume=True)
    block = result.output_dir / path.parent.relative_to(run / ".work/final/active")
    restored = _read_json(block / "account.json")
    assert restored["next_calendar_index"] == 127
    assert restored["fills"][: len(previous_fills)] == previous_fills


@pytest.mark.parametrize("status", ["no_candidate", "sha", "file"])
def test_final_checks_freeze_before_any_final_read(tmp_path, repository, status):
    run = tmp_path / "outputs/surge_peer_v2/test/freeze"
    run.mkdir(parents=True)
    _atomic_json(run / "frozen_recipe.json", {})
    sha = file_fingerprint(run / "frozen_recipe.json")["sha256"]
    _atomic_json(
        run / "manifest.json",
        {
            "research_id": "test",
            "execution_status": "completed",
            "freeze_status": "no_candidate" if status == "no_candidate" else "frozen",
            "frozen_recipe_sha256": sha,
            "research_verdict": "pending",
            "recommendation_ready": False,
        },
    )
    if status == "sha":
        sha = "f" * 64
    if status == "file":
        (run / "frozen_recipe.json").write_text("changed")
    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repository, "test", sha, project_root=tmp_path)
    assert not repository.calls


@pytest.mark.parametrize(
    "error,exit_code",
    [
        (ValueError("private-token"), 1),
        (SurgeV2IdentityError("private-token"), 2),
        (KeyboardInterrupt(), 130),
    ],
)
def test_final_cli_exit_redaction_cleanup(cli_environment, tmp_path, monkeypatch, error, exit_code):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli_environment, "run_surge_v2_final", fail)
    path = tmp_path / "outputs/surge_peer_v2/cli/logs/final.log"
    result = CliRunner().invoke(
        app,
        [
            "research",
            "surge-v2",
            "final",
            "--research-id",
            "cli",
            "--frozen-sha256",
            "a" * 64,
            "--log-file",
            str(path),
            "--no-progress",
        ],
    )
    assert result.exit_code == exit_code and "private-token" not in result.output + path.read_text()
    path.rename(path.with_suffix(".closed"))


def test_final_model_only_predicts_frozen_pair_and_weights_remain_identical(
    final_environment, fit_inputs, fake_lightgbm, monkeypatch
):
    from mystery_quant.model import surge_v2 as model

    repo, root, run, sha, _, frozen = final_environment
    pair = model.fit_surge_v2_models(*final_inputs(fit_inputs), "h1-a0-b0-s0", "final_fit")
    assert pair.models is not None
    model.save_surge_v2_models(pair.models, run / "freeze/models")
    before = {path.name: path.read_bytes() for path in (run / "freeze/models").iterdir()}
    frozen.update(
        strategy_kind="model",
        recipe_id="h1-model",
        fit={"fit_id": pair.fit_id, "samples": pair.samples},
    )
    monkeypatch.setattr(model.lightgbm, "train", lambda *a, **k: pytest.fail("final cannot fit"))
    result = final.run_surge_v2_final(repo, "test", sha, project_root=root)
    assert len(fake_lightgbm) == 2
    assert {path.name: path.read_bytes() for path in (run / "freeze/models").iterdir()} == before
    for month in ("2026-03", "2026-09"):
        predictions = pd.read_csv(result.output_dir / "months" / month / "predictions.csv.gz")
        assert not predictions.empty
        assert predictions.signal_date.min() >= "2026-03-11"
        queue = pd.read_csv(result.output_dir / "months" / month / "candidates.csv.gz")
        assert set(queue.recipe_id) == {"h1-model"}
        assert queue.loc[queue.queue_status.eq("candidate"), "score"].gt(0).all()


@pytest.mark.parametrize("change", ["source", "code", "parent", "weight"])
def test_final_publication_changes_leave_no_completed_manifest(
    final_environment, monkeypatch, change
):
    repo, root, run, sha, _, _ = final_environment

    def mutate(update):
        if update.stage != "final_publication" or update.completed != 0:
            return
        if change == "source":
            repo.frames["raw.stock_daily"].loc[
                repo.frames["raw.stock_daily"].trade_date.eq(date(2026, 9, 9)), "amount"
            ] += 1
        elif change == "code":
            monkeypatch.setattr(final, "_code_hashes", lambda: {"changed": "code"})
        elif change == "parent":
            _atomic_json(run / "freeze/manifest.json", {"outputs": {}, "changed": True})
        else:
            path = run / "freeze/frozen_recipe.json"
            fingerprint = file_fingerprint(path)
            _atomic_json(
                run / "freeze/manifest.json", {"outputs": {"frozen_recipe.json": fingerprint}}
            )
            path.write_text("changed")

    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repo, "test", sha, project_root=root, progress=mutate)
    assert not (run / "final/manifest.json").exists()


def test_final_empty_account_zero_return_is_insufficient():
    summary, labels, _ = acceptance_inputs()
    summary["total_return"] = 0
    result = assess_surge_v2_final_scenario(summary, labels.iloc[:0], {})
    assert result["account"]["total_return"] == 0
    assert result["denominators"]["actual_bought"] == 0
    assert result["research_verdict"] == "insufficient_evidence"


def test_final_unknown_controls_cannot_prove_rejection_from_known_subset():
    summary, labels, stats = acceptance_inputs()
    stats["paired_known_difference"] = -0.1
    stats["paired_dates"][0]["matching_incomplete"] = True
    assert (
        assess_surge_v2_final_scenario(summary, labels, stats)["research_verdict"]
        == "insufficient_evidence"
    )


@pytest.mark.parametrize("conflict", ["id", "outside", "log", "destination", "sha"])
def test_final_cli_parameter_conflicts_stop_before_workflow(
    cli_environment, tmp_path, monkeypatch, conflict
):
    monkeypatch.setattr(
        cli_environment,
        "run_surge_v2_final",
        lambda *a, **k: pytest.fail("conflict must stop before workflow"),
    )
    run = tmp_path / "outputs/surge_peer_v2/cli"
    path = run / "logs/final.log"
    if conflict == "outside":
        path = tmp_path / "outside.log"
    if conflict == "log":
        path.parent.mkdir(parents=True)
        path.write_text("keep")
    if conflict == "destination":
        (run / "final").mkdir(parents=True)
    args = [
        "research",
        "surge-v2",
        "final",
        "--research-id",
        "../escape" if conflict == "id" else "cli",
        "--frozen-sha256",
        "bad" if conflict == "sha" else "a" * 64,
        "--log-file",
        str(path),
    ]
    assert CliRunner().invoke(app, args).exit_code == 2
    if conflict == "log":
        assert path.read_text() == "keep"
    else:
        assert not path.exists()


@pytest.fixture
def real_frozen_chain(final_environment, monkeypatch):
    """Real audit/build/freeze identities around explicitly synthetic study/review evidence."""
    from mystery_quant.dataset import surge_v2_build as build
    from mystery_quant.dataset import surge_v2_workflow as audit
    from mystery_quant.research import surge_v2_freeze as freeze
    from mystery_quant.research import surge_v2_review as review

    repo, root, run, _, _, _ = final_environment
    monkeypatch.undo()
    # 撤销的是 fixture 的边界和父链替身；此处仅清理临时项目中的合成骨架。
    for stage in ("audit", "build", "study", "review", "freeze"):
        shutil.rmtree(run / stage)
    real_bounds = final._month_bounds
    monkeypatch.setattr(
        audit, "_month_bounds", lambda start, end: real_bounds(date(2025, 12, 1), end)
    )
    monkeypatch.setattr(
        build, "_month_bounds", lambda start, end: real_bounds(date(2025, 12, 1), end)
    )
    audit.audit_surge_v2_inputs(repo, "test", project_root=root)
    build.build_surge_v2_dataset(repo, "test", project_root=root)
    study_dir = run / "study"
    study_dir.mkdir()
    summaries = annual_summary()
    summaries.to_csv(study_dir / "account_summary.csv", index=False)
    fits = {f"fits/h1-model/{segment}": {"status": "insufficient_evidence"} for segment in SEGMENTS}
    for key, value in fits.items():
        (study_dir / key).mkdir(parents=True)
        _atomic_json(study_dir / key / "fit.json", value)
    selection = review._recompute_selection(summaries, fits)
    assert selection["proposed_candidate"]["recipe_id"] == "h1-a0-b0-s0"
    _atomic_json(study_dir / "selection.json", selection)
    parent = _read_json(run / "build/manifest.json")
    study_manifest = {
        "research_id": "test",
        "execution_status": "completed",
        "raw_read_cutoff": "2026-03-10",
        "contract_sha256": parent["contract_sha256"],
        "source_root_sha256": parent["source_root_sha256"],
        "research_source_root_sha256": parent["research_source_root_sha256"],
        "parent_manifest_sha256": file_fingerprint(run / "build/manifest.json")["sha256"],
        "calendar": [day.isoformat() for day in repo.dates if day <= date(2026, 3, 10)],
        "source_identity_after": {"kind": "injected_repository"},
        "research_verdict": "pending",
        "recommendation_ready": False,
        "coverage_status": parent["coverage_status"],
        "outputs": {
            path.relative_to(study_dir).as_posix(): file_fingerprint(path)
            for path in study_dir.rglob("*")
            if path.is_file()
        },
    }
    _atomic_json(study_dir / "manifest.json", study_manifest)
    identity = review._identity(run, study_manifest, {})
    review_dir = run / "review/study"
    review_dir.mkdir(parents=True)
    verification = {
        **identity,
        "verification_passed": True,
        "findings": [],
        "scope": "study",
        "selection": selection,
    }
    _atomic_json(review_dir / "verification.json", verification)
    _atomic_json(
        review_dir / "manifest.json",
        {
            **identity,
            "execution_status": "completed",
            "verification_passed": True,
            "parent_manifest_sha256": identity["study_manifest_sha256"],
            "outputs": {"verification.json": file_fingerprint(review_dir / "verification.json")},
        },
    )
    frozen = freeze.freeze_surge_v2_recipe(repo, "test", project_root=root)
    assert frozen.freeze_status == "frozen"
    return repo, root, run, frozen.frozen_recipe_sha256


def test_final_consumes_real_audit_build_freeze_parent_chain(real_frozen_chain, monkeypatch):
    from mystery_quant.model import surge_v2 as model

    repo, root, run, sha = real_frozen_chain
    before = (run / "freeze/frozen_recipe.json").read_bytes()
    monkeypatch.setattr(model.lightgbm, "train", lambda *a, **k: pytest.fail("final cannot train"))
    repo.calls.clear()
    result = final.run_surge_v2_final(repo, "test", sha, project_root=root)
    assert (
        result.execution_status == "completed"
        and result.research_verdict == "insufficient_evidence"
    )
    assert (run / "freeze/frozen_recipe.json").read_bytes() == before
    assert (
        _read_json(result.output_dir / "manifest.json")["parent_manifest_sha256"]
        == file_fingerprint(run / "freeze/manifest.json")["sha256"]
    )
    assert any(end == date(2026, 9, 10) for _, _, end in repo.calls)


@pytest.mark.parametrize(
    "change", ["review", "research_source", "final_source", "calendar", "split", "contract"]
)
def test_final_real_parent_and_source_conflicts(real_frozen_chain, change):
    repo, root, run, sha = real_frozen_chain
    if change == "review":
        path = run / "review/study/verification.json"
        path.write_bytes(path.read_bytes() + b"changed")
    elif change in ("research_source", "final_source"):
        day = date(2026, 3, 10) if change == "research_source" else date(2026, 3, 11)
        frame = repo.frames["raw.stock_daily"]
        frame.loc[frame.trade_date.eq(day), "amount"] += 1
    elif change == "calendar":
        repo.dates = repo.dates[:-1]
    elif change == "split":
        path = run / "build/splits.csv"
        path.write_bytes(path.read_bytes() + b"changed")
    elif change == "contract":
        path = run / "audit/contract.json"
        path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repo, "test", sha, project_root=root)
    assert not (run / "final/manifest.json").exists()


def test_final_symlink_checkpoint_escape_never_writes_outside_run(final_environment):
    repo, root, run, sha, _, _ = final_environment
    outside = root / "outside"
    outside.mkdir()
    (run / ".work").mkdir()
    try:
        (run / ".work/final").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable in this Windows test environment")
    with pytest.raises(SurgeV2IdentityError):
        final.run_surge_v2_final(repo, "test", sha, project_root=root)
    assert not tuple(outside.iterdir())


def test_final_last_signal_without_next_session_cannot_create_order_or_return(final_environment):
    from mystery_quant.backtest.surge_v2_account import run_surge_v2_account
    from mystery_quant.dataset.surge_v2_events import execution_sessions
    from mystery_quant.research.surge_v2_study import _intents
    from mystery_quant.strategies.surge_v2_policy import SurgeV2AccountLimits

    repo, _, _, _, _, _ = final_environment
    raw, observations, _ = _read_month(repo, date(2026, 9, 1), dataset.FINAL_END, repo.dates)
    daily = raw["raw.stock_daily"]
    mask = daily.trade_date.eq(dataset.FINAL_END) & daily.ts_code.eq("000001.SZ")
    daily.loc[mask, ["open", "high", "low", "close", "amount", "pct_chg"]] = [
        14,
        16.2,
        14,
        16,
        100000,
        20,
    ]
    limits = raw["raw.stock_limit"]
    limits.loc[
        limits.trade_date.eq(dataset.FINAL_END) & limits.ts_code.eq("000001.SZ"), "up_limit"
    ] = 20
    frames = dataset.derive_surge_v2_final_month(
        raw,
        observations,
        repo.dates,
        dataset.FINAL_END,
        dataset.FINAL_END,
        SurgeV2Recipe("h1", 0, 0, 0),
        "h1-a0-b0-s0",
    )
    intents = _intents(frames["candidates.csv.gz"], frames["features.csv.gz"])
    assert len(intents) == 1
    account = run_surge_v2_account(
        (dataset.FINAL_END,),
        intents,
        execution_sessions([frames["execution.csv.gz"]], (dataset.FINAL_END,), {"000001.SZ"}),
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=25,
        segment_id="final",
    )
    assert not account.state.orders and not account.state.trades and not account.state.positions
    assert (
        account.state.cash_cents == 5_000_000
        and account.state.daily_nav[0]["nav_cents"] == 5_000_000
    )
