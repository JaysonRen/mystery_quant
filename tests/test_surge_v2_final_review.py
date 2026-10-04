"""Saved final evidence review, semantic tampering, immutable parents and CLI isolation."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
from datetime import date

import pandas as pd
import pytest
from test_surge_v2_computation import mechanism_rows
from test_surge_v2_final import final_environment as final_environment
from test_surge_v2_final import final_environment as make_final_environment
from test_surge_v2_final import real_frozen_chain as real_frozen_chain
from test_surge_v2_freeze import final_inputs
from test_surge_v2_inputs import cli_environment as cli_environment
from test_surge_v2_inputs import repository as make_repository
from test_surge_v2_inputs import repository as repository
from test_surge_v2_models import fake_lightgbm as fake_lightgbm
from test_surge_v2_models import fit_inputs as fit_inputs
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_workflow import _atomic_json, _read_json
from mystery_quant.research import surge_v2_final as final
from mystery_quant.research import surge_v2_final_review as review
from mystery_quant.selection.surge_v2_contract import SurgeV2IdentityError
from mystery_quant.selection.surge_v2_rules import build_surge_v2_candidates, surge_v2_recipes


@pytest.fixture(scope="module")
def completed_final(tmp_path_factory):
    # 完整 final 计算只在临时合成项目执行一次；父链替身范围明确隔离。
    with pytest.MonkeyPatch.context() as patch:
        repository = make_repository.__wrapped__(patch)
        env = make_final_environment.__wrapped__(
            repository, tmp_path_factory.mktemp("final-review"), patch
        )
        repo, root, run, sha, parent, frozen = env
        audited = final._verified_freeze(None, None, None, None, None)[3]
        final.run_surge_v2_final(repo, "test", sha, project_root=root)
    return repo, root, run, sha, parent, frozen, audited


@pytest.fixture
def review_environment(completed_final, tmp_path, monkeypatch):
    repo, _, original, sha, parent, frozen, audited = completed_final
    run = tmp_path / "outputs/surge_peer_v2/test"
    shutil.copytree(original, run, ignore=shutil.ignore_patterns(".work", "logs"))
    repo = copy.deepcopy(repo)
    monkeypatch.setattr(
        review, "_verified_freeze", lambda *args: (parent, frozen, repo.dates, audited)
    )
    return repo, tmp_path, run, sha


def fingerprints(run):
    return {
        path.relative_to(run).as_posix(): file_fingerprint(path)
        for path in run.rglob("*")
        if path.is_file() and ".work" not in path.parts
    }


def resign(run, relative):
    """Keep transport hashes valid to test a semantic discrepancy, not file corruption."""
    root = run / "final"
    manifest = _read_json(root / "manifest.json")
    manifest["outputs"][relative] = file_fingerprint(root / relative)
    if relative.startswith(("months/", "accounts/")):
        block_key = relative.rsplit("/", 1)[0]
        block = _read_json(root / block_key / "block.json")
        block["files"][relative.rsplit("/", 1)[1]] = manifest["outputs"][relative]
        _atomic_json(root / block_key / "block.json", block)
        manifest["outputs"][block_key + "/block.json"] = file_fingerprint(
            root / block_key / "block.json"
        )
    _atomic_json(root / "manifest.json", manifest)


def test_final_review_reads_saved_evidence_without_predict_train_or_replay(
    review_environment, monkeypatch
):
    from mystery_quant.backtest import surge_v2_account as account
    from mystery_quant.dataset import surge_v2_final as dataset
    from mystery_quant.model import surge_v2 as model
    from mystery_quant.research import surge_v2_statistics as statistics

    repo, root, run, _ = review_environment
    before = fingerprints(run)

    def forbidden(*args, **kwargs):
        pytest.fail("read-only review cannot fit, predict, derive or replay")

    monkeypatch.setattr(model.lightgbm, "train", forbidden)
    monkeypatch.setattr(model.SurgeV2Models, "predict", forbidden)
    monkeypatch.setattr(account, "run_surge_v2_account", forbidden)
    monkeypatch.setattr(statistics, "replay_surge_v2_controls", forbidden)
    monkeypatch.setattr(dataset, "derive_surge_v2_final_month", forbidden)
    result = review.review_surge_v2_final(repo, "test", project_root=root)
    verification = _read_json(result.output_dir / "verification.json")
    assert verification["findings"] == []
    assert result.verification_passed
    assert result.research_verdict == "insufficient_evidence"
    assert verification["account_count"] == 4 and verification["month_count"] == 7
    assert verification["recommendation_ready"] is False
    assert {name: fingerprints(run)[name] for name in before} == before
    assert _read_json(result.output_dir / "metrics.json") == _read_json(run / "final/metrics.json")
    pairs = pd.read_csv(result.output_dir / "cost_pairs.csv")
    assert pairs.pair_status.eq("common").all()
    assert pairs.net_return_10.isna().any()
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_final(repo, "test", project_root=root)


@pytest.mark.parametrize(
    "change",
    ["cash", "nav", "summary", "statistics", "labels", "candidate", "metrics", "queue", "date"],
)
def test_final_review_semantic_discrepancy_publishes_failed_verification(
    review_environment, change
):
    repo, root, run, _ = review_environment
    block = "accounts/h1-a0-b0-s0/final/25-stop_first/"
    if change in ("cash", "nav"):
        relative = block + "account.json"
        value = _read_json(run / "final" / relative)
        if change == "cash":
            value["cash_cents"] += 1
        else:
            value["daily_nav"][0]["nav_cents"] += 1
        payload = {key: item for key, item in value.items() if key != "state_sha256"}
        value["state_sha256"] = hashlib.sha256(
            json.dumps(payload, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        _atomic_json(run / "final" / relative, value)
    elif change in ("summary", "statistics", "metrics"):
        relative = "metrics.json" if change == "metrics" else block + change + ".json"
        value = _read_json(run / "final" / relative)
        if change == "summary":
            value["total_return"] = 99
        elif change == "statistics":
            value["paired_known_difference"] = 99
        else:
            value["research_verdict"] = "historical_proxy_passed"
        _atomic_json(run / "final" / relative, value)
    else:
        relative = (
            block + "labels.csv.gz" if change == "labels" else "months/2026-03/candidates.csv.gz"
        )
        frame = pd.read_csv(run / "final" / relative)
        if change == "labels":
            frame.loc[0, "sellable_window_target_touch"] = True
        elif change == "candidate":
            frame.loc[frame.queue_status.eq("candidate"), "score"] = 99
        elif change == "queue":
            frame.loc[frame.queue_status.eq("candidate"), "rank"] = 7
        else:
            frame.loc[0, "signal_date"] = "2026-03-10"
        frame.to_csv(run / "final" / relative, index=False)
    resign(run, relative)
    result = review.review_surge_v2_final(repo, "test", project_root=root)
    assert not result.verification_passed
    assert result.research_verdict == "pending"
    value = _read_json(result.output_dir / "verification.json")
    assert value["findings"] and not value["verification_passed"]


@pytest.mark.parametrize(
    "change",
    [
        "file",
        "block",
        "parent",
        "source",
        "observation",
        "calendar",
        "sha",
        "task",
        "state_checksum",
    ],
)
def test_final_review_identity_conflicts_never_publish(review_environment, change):
    repo, root, run, _ = review_environment
    if change in ("file", "block", "parent"):
        path = (
            run
            / {
                "file": "final/metrics.json",
                "block": "final/months/2026-03/block.json",
                "parent": "build/manifest.json",
            }[change]
        )
        path.write_text(path.read_text() + " ", encoding="utf-8")
    elif change == "source":
        repo.frames["raw.stock_daily"].loc[
            repo.frames["raw.stock_daily"].trade_date.eq(date(2026, 5, 6)), "close"
        ] = 99
    elif change == "observation":
        observed = repo.observations["raw.stock_st"]
        observed.loc[observed.partition_date.eq(date(2026, 5, 6)), "observation_status"] = "changed"
    elif change == "state_checksum":
        relative = "accounts/h1-a0-b0-s0/final/25-stop_first/account.json"
        value = _read_json(run / "final" / relative)
        value["cash_cents"] += 1
        _atomic_json(run / "final" / relative, value)
        resign(run, relative)
    elif change in ("calendar", "sha", "task"):
        path = run / "final/manifest.json"
        manifest = _read_json(path)
        if change == "calendar":
            manifest["calendar"] = []
        elif change == "sha":
            manifest["frozen_recipe_sha256"] = "0" * 64
        else:
            del manifest["outputs"]["accounts/h1-a0-b0-s0/final/10-stop_first/block.json"]
        _atomic_json(path, manifest)
    with pytest.raises((SurgeV2IdentityError, ValueError)):
        review.review_surge_v2_final(repo, "test", project_root=root)
    assert not (run / "review/final/manifest.json").exists()


@pytest.mark.parametrize("change", ["code", "parent", "source"])
def test_final_review_revalidates_before_publication(review_environment, monkeypatch, change):
    repo, root, run, _ = review_environment

    def mutate(update):
        if update.stage != "final_review_publication" or update.completed:
            return
        if change == "code":
            monkeypatch.setattr(review, "_code_hashes", lambda: {"changed": "code"})
        elif change == "parent":
            path = run / "freeze/manifest.json"
            path.write_text(path.read_text() + " ", encoding="utf-8")
        else:
            repo.frames["raw.stock_daily"].loc[:, "close"] = 99

    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_final(repo, "test", project_root=root, progress=mutate)
    assert not (run / "review/final").exists()


def test_final_cost_pairs_preserve_unique_trades_and_unknown_returns():
    a = pd.DataFrame(
        [
            {
                "signal_date": "2026-03-11",
                "ts_code": "a",
                "quantity": 100,
                "status": "resolved_proxy",
                "net_return": 0.1,
            },
            {
                "signal_date": "2026-03-12",
                "ts_code": "b",
                "quantity": 100,
                "status": "unknown",
                "net_return": None,
            },
        ]
    )
    b = pd.DataFrame(
        [
            {
                "signal_date": "2026-03-11",
                "ts_code": "a",
                "quantity": 200,
                "status": "resolved_proxy",
                "net_return": 0.08,
            },
            {
                "signal_date": "2026-03-13",
                "ts_code": "c",
                "quantity": 100,
                "status": "resolved_proxy",
                "net_return": 0.2,
            },
        ]
    )
    pairs = review._cost_pairs(
        {
            (cost, order): a if cost == 10 else b
            for cost in (10, 25)
            for order in ("stop_first", "target_first")
        }
    )
    assert set(pairs.pair_status) == {"common", "only_10", "only_25"}
    assert pairs.loc[pairs.pair_status.eq("common"), "return_difference_25_minus_10"].iloc[
        0
    ] == pytest.approx(-0.02)
    assert pairs.loc[pairs.pair_status.ne("common"), "return_difference_25_minus_10"].isna().all()


@pytest.mark.parametrize(
    "failure,code",
    [
        (None, 0),
        (ValueError("private-token"), 1),
        (SurgeV2IdentityError("private-token"), 2),
        (KeyboardInterrupt(), 130),
        (False, 1),
    ],
)
def test_final_review_cli_exit_cleanup_and_redaction(
    cli_environment, tmp_path, monkeypatch, failure, code
):
    cli = cli_environment
    path = tmp_path / "outputs/surge_peer_v2/test/logs/review.log"
    monkeypatch.setattr(
        cli, "DuckDBStorage", type("Storage", (), {"from_settings": staticmethod(lambda _: None)})
    )
    monkeypatch.setattr(cli, "DuckDBRepository", lambda _: object())

    def run(*args, **kwargs):
        if isinstance(failure, BaseException):
            raise failure
        return review.SurgeV2ReviewResult(
            "test",
            path.parent.parent / "review/final",
            failure is None,
            "gaps_recorded",
            research_verdict="insufficient_evidence",
        )

    monkeypatch.setattr(cli, "review_surge_v2_final", run)
    result = CliRunner().invoke(
        app,
        [
            "research",
            "surge-v2",
            "review",
            "--scope",
            "final",
            "--research-id",
            "test",
            "--log-file",
            str(path),
            "--no-progress",
        ],
    )
    assert result.exit_code == code
    assert "private-token" not in result.output + path.read_text()
    if code == 0:
        assert "insufficient_evidence" in result.output
    path.rename(path.with_suffix(".closed"))


def test_final_review_cli_rejects_resume_and_unknown_scope():
    runner = CliRunner()
    args = [
        "research",
        "surge-v2",
        "review",
        "--research-id",
        "x",
        "--scope",
        "unknown",
        "--log-file",
        "x.log",
    ]
    assert runner.invoke(app, args).exit_code == 2
    assert runner.invoke(app, [*args, "--resume"]).exit_code == 2


def test_final_review_model_saved_calibration_and_rank_without_prediction(
    completed_final, tmp_path, monkeypatch, fit_inputs, fake_lightgbm
):
    from mystery_quant.model import surge_v2 as model

    repo, _, original, _, parent, rule, audited = completed_final
    repo = copy.deepcopy(repo)
    run = tmp_path / "outputs/surge_peer_v2/test"
    shutil.copytree(original, run, ignore=shutil.ignore_patterns(".work", "final", "logs"))
    pair = model.fit_surge_v2_models(*final_inputs(fit_inputs), rule["recipe_id"], "final_fit")
    assert pair.models is not None
    model.save_surge_v2_models(pair.models, run / "freeze/models")
    frozen = {
        **rule,
        "strategy_kind": "model",
        "recipe_id": "h1-model",
        "fit": {"fit_id": pair.fit_id, "samples": pair.samples},
    }
    _atomic_json(run / "freeze/frozen_recipe.json", frozen)
    sha = file_fingerprint(run / "freeze/frozen_recipe.json")["sha256"]
    parent_files = {
        path.relative_to(run / "freeze").as_posix(): file_fingerprint(path)
        for path in (run / "freeze/models").iterdir()
    }
    _atomic_json(run / "freeze/manifest.json", {"outputs": parent_files})

    def stub(*args):
        return parent, frozen, repo.dates, audited

    monkeypatch.setattr(final, "_verified_freeze", stub)
    monkeypatch.setattr(review, "_verified_freeze", stub)
    final.run_surge_v2_final(repo, "test", sha, project_root=tmp_path)
    before = fingerprints(run)
    monkeypatch.setattr(
        model.SurgeV2Models, "predict", lambda *a: pytest.fail("review cannot predict")
    )
    monkeypatch.setattr(
        model, "load_surge_v2_models", lambda *a: pytest.fail("review only needs weight identity")
    )
    result = review.review_surge_v2_final(repo, "test", project_root=tmp_path)
    assert result.verification_passed
    assert len(fake_lightgbm) == 2
    assert {name: fingerprints(run)[name] for name in before} == before
    # 在另一临时项目中仅改变保存概率，保留运输身份，必须登记业务失败。
    other = tmp_path / "tampered"
    other_run = other / "outputs/surge_peer_v2/test"
    shutil.copytree(run, other_run, ignore=shutil.ignore_patterns(".work", "review"))
    shutil.copytree(run / "review/study", other_run / "review/study")
    relative = "months/2026-03/predictions.csv.gz"
    predictions = pd.read_csv(other_run / "final" / relative)
    predictions.loc[0, "calibrated_probability"] = 0.99
    predictions.to_csv(other_run / "final" / relative, index=False)
    resign(other_run, relative)
    bad = review.review_surge_v2_final(repo, "test", project_root=other)
    assert not bad.verification_passed
    # 权重字节变化则属身份损坏，不发布完成复核。
    weights = tmp_path / "weights"
    weights_run = weights / "outputs/surge_peer_v2/test"
    shutil.copytree(run, weights_run, ignore=shutil.ignore_patterns(".work", "review"))
    shutil.copytree(run / "review/study", weights_run / "review/study")
    path = weights_run / "freeze/models/classifier.txt"
    path.write_text(path.read_text() + " ", encoding="utf-8")
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_final(repo, "test", project_root=weights)
    assert not (weights_run / "review/final").exists()


def test_final_review_real_audit_build_freeze_final_chain(real_frozen_chain, monkeypatch):
    from mystery_quant.backtest import surge_v2_account as account
    from mystery_quant.model import surge_v2 as model

    repo, root, run, sha = real_frozen_chain
    final.run_surge_v2_final(repo, "test", sha, project_root=root)
    before = fingerprints(run)
    monkeypatch.setattr(model.lightgbm, "train", lambda *a, **k: pytest.fail("no training"))
    monkeypatch.setattr(
        model.SurgeV2Models, "predict", lambda *a, **k: pytest.fail("no predicting")
    )
    monkeypatch.setattr(account, "run_surge_v2_account", lambda *a, **k: pytest.fail("no replay"))
    result = review.review_surge_v2_final(repo, "test", project_root=root)
    assert result.verification_passed
    assert {name: fingerprints(run)[name] for name in before} == before
    assert set(_read_json(result.output_dir / "verification.json")["parents"]) == {
        "audit",
        "build",
        "study",
        "review/study",
        "freeze",
        "final",
    }


@pytest.mark.parametrize("recipe", surge_v2_recipes(), ids=lambda recipe: recipe.recipe_id)
def test_final_review_frozen_qualification_checks_all_base_recipes_without_new_queues(recipe):
    days = (date(2026, 3, 11), date(2026, 3, 12))
    features = mechanism_rows(day=days[0])
    features["excess_r5"] = [0.03, 0.08, 0.07, 0.06, 0.05, 0.04, 0.02]
    features["r1"] = [0.02, 0.05, 0.04, 0.06, 0.03, 0.07, 0.01]
    features["close_position"] = [0.71, 0.77, 0.75, 0.79, 0.82, 0.88, 0.73]
    queue = build_surge_v2_candidates(features, days, recipe=recipe)
    frozen = {
        "rule": {"mechanism": recipe.mechanism, "a": recipe.a, "b": recipe.b, "s": recipe.s},
        "recipe_id": recipe.recipe_id,
    }
    review._queue_checks(features, queue, days, frozen, None, None)
    queue.loc[queue.queue_status.eq("candidate"), "rank"] = 9
    with pytest.raises(SurgeV2IdentityError):
        review._queue_checks(features, queue, days, frozen, None, None)


def test_final_review_progress_modes_and_interrupt_preserve_saved_parents(review_environment):
    repo, root, run, _ = review_environment
    before = fingerprints(run)

    def interrupt(update):
        if update.stage == "final_review_publication" and update.completed == 0:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        review.review_surge_v2_final(repo, "test", project_root=root, progress=interrupt)
    assert not (run / "review/final").exists()
    assert not (run / ".review-final.lock").exists()
    updates = []
    result = review.review_surge_v2_final(repo, "test", project_root=root, progress=updates.append)
    assert result.verification_passed and updates[-1].completed == 1
    other_root = root / "progress-disabled"
    other = other_root / "outputs/surge_peer_v2/test"
    shutil.copytree(run, other, ignore=shutil.ignore_patterns(".work", "review"))
    shutil.copytree(run / "review/study", other / "review/study")
    disabled = review.review_surge_v2_final(repo, "test", project_root=other_root)
    for name in ("metrics.json", "cost_pairs.csv", "audit.md"):
        assert (disabled.output_dir / name).read_bytes() == (result.output_dir / name).read_bytes()
    assert {name: fingerprints(run)[name] for name in before} == before


@pytest.mark.parametrize("empty_inputs", [False, True])
def test_final_review_zero_qualified_samples_and_empty_inputs_preserve_empty_dates(empty_inputs):
    from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe

    days = (date(2026, 3, 11), date(2026, 3, 12))
    features = mechanism_rows(day=days[0])
    features["rule_eligible"] = False
    if empty_inputs:
        features = features.iloc[:0]
    recipe = SurgeV2Recipe("h1", 0, 0, 0)
    queue = build_surge_v2_candidates(features, days, recipe=recipe)
    frozen = {"rule": {"mechanism": "h1", "a": 0, "b": 0, "s": 0}, "recipe_id": recipe.recipe_id}
    review._queue_checks(features, queue, days, frozen, None, None)
    assert set(queue.signal_date) == set(days) and not queue.is_top5.any()


def test_final_review_nonpositive_model_scores_keep_empty_queue():
    from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe
    from mystery_quant.selection.surge_v2_selection import build_surge_v2_model_candidates

    days = (date(2026, 3, 11), date(2026, 3, 12))
    features = mechanism_rows(day=days[0])
    recipe = SurgeV2Recipe("h1", 0, 0, 0)
    rule = build_surge_v2_candidates(features, days, recipe=recipe)
    predictions = features[["signal_date", "ts_code"]].copy()
    predictions["raw_probability"] = predictions["calibrated_probability"] = 0.5
    predictions["raw_prediction"] = predictions["score"] = 0.0
    queue = build_surge_v2_model_candidates(rule, predictions, days, "h1-model")
    frozen = {"rule": {"mechanism": "h1", "a": 0, "b": 0, "s": 0}, "recipe_id": "h1-model"}
    review._queue_checks(features, queue, days, frozen, predictions, {"intercept": 0, "delta": 0})
    assert len(queue) == 2 and queue.queue_status.eq("queue_empty").all()


@pytest.mark.parametrize("conflict", ["id", "outside_log", "existing_log", "completed"])
def test_final_review_cli_conflicts_stop_before_repository(
    cli_environment, tmp_path, monkeypatch, conflict
):
    cli = cli_environment
    run = tmp_path / "outputs/surge_peer_v2/test"
    path = run / "logs/review.log"
    research_id = "test"
    if conflict == "id":
        research_id = "../test"
    elif conflict == "outside_log":
        path = tmp_path / "outside.log"
    elif conflict == "existing_log":
        path.parent.mkdir(parents=True)
        path.write_text("original", encoding="utf-8")
    else:
        (run / "review/final").mkdir(parents=True)
    monkeypatch.setattr(
        cli, "get_settings", lambda: pytest.fail("conflict must stop before repository")
    )
    result = CliRunner().invoke(
        app,
        [
            "research",
            "surge-v2",
            "review",
            "--research-id",
            research_id,
            "--scope",
            "final",
            "--log-file",
            str(path),
            "--no-progress",
        ],
    )
    assert result.exit_code == 2
    if conflict == "existing_log":
        assert path.read_text() == "original"


def test_final_review_work_symlink_escape_never_writes_outside_run(review_environment):
    repo, root, run, _ = review_environment
    outside = root / "outside"
    outside.mkdir()
    try:
        (run / ".work").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("platform does not permit temporary directory symlinks")
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_final(repo, "test", project_root=root)
    assert not list(outside.iterdir()) and not (run / "review/final").exists()
