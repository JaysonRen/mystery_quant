"""Review-before-freeze workflow and fixed final-fit counterexamples."""

from __future__ import annotations

import json
import shutil
from datetime import date

import numpy as np
import pandas as pd
import pytest
from test_surge_v2_build import build_environment as build_environment
from test_surge_v2_computation import DAYS, intent, session
from test_surge_v2_inputs import cli_environment as cli_environment
from test_surge_v2_inputs import repository as repository
from test_surge_v2_models import annual_summary
from test_surge_v2_models import fake_lightgbm as fake_lightgbm
from test_surge_v2_models import fit_inputs as fit_inputs
from test_surge_v2_study import study_environment as study_environment
from typer.testing import CliRunner

from mystery_quant.backtest.surge_v2_account import run_surge_v2_account
from mystery_quant.cli.main import app
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_workflow import _atomic_json, _read_json
from mystery_quant.model import surge_v2 as model
from mystery_quant.research import surge_v2_freeze as freeze
from mystery_quant.research import surge_v2_review as review
from mystery_quant.research import surge_v2_study as study
from mystery_quant.research.surge_v2_statistics import replay_surge_v2_controls
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract, SurgeV2IdentityError
from mystery_quant.selection.surge_v2_selection import assess_surge_v2_strategy
from mystery_quant.strategies.surge_v2_policy import SurgeV2AccountLimits


def final_inputs(inputs):
    features, events, candidates, splits = (frame.copy() for frame in inputs)
    splits["segment_id"] = "final_fit"
    mask = splits.role.eq("evaluation")
    splits.loc[mask, "role"] = "final_unconsumed"
    future = features.loc[features.signal_date.eq(date(2018, 1, 2))].copy()
    future["signal_date"] = date(2026, 3, 11)
    features = pd.concat([features, future], ignore_index=True)
    return features, events, candidates, splits


def test_final_fit_never_predicts_final_rows_and_future_labels_do_not_change_pair(
    fit_inputs, fake_lightgbm
):
    inputs = final_inputs(fit_inputs)
    result = model.fit_surge_v2_models(*inputs, "h1-a0-b0-s0", "final_fit")
    assert result.status == "fitted" and result.predictions.empty
    assert len(fake_lightgbm) == 2
    changed = tuple(frame.copy() for frame in inputs)
    features, events, candidates, splits = changed
    features.loc[features.signal_date.gt(date(2026, 3, 10)), list(model.FEATURE_COLUMNS)] = 999
    future = events.iloc[:10].copy()
    future["signal_date"] = date(2026, 3, 11)
    future["net_return"] = 999
    events = pd.concat([events, future], ignore_index=True)
    again = model.fit_surge_v2_models(
        features, events, candidates, splits, "h1-a0-b0-s0", "final_fit"
    )
    assert result.models.calibration == again.models.calibration
    for first, second in zip(fake_lightgbm[:2], fake_lightgbm[2:], strict=True):
        pd.testing.assert_frame_equal(first[1][0], second[1][0])
        np.testing.assert_array_equal(first[1][1]["label"], second[1][1]["label"])


def test_final_fit_actual_known_date_upper_bound(fit_inputs, fake_lightgbm):
    features, events, candidates, splits = final_inputs(fit_inputs)
    splits.loc[splits.role.eq("training"), "label_known_strictly_before"] = date(2026, 9, 10)
    events.loc[events.signal_date.lt(date(2017, 1, 1)), "net_return_known_date"] = date(2026, 3, 11)
    result = model.fit_surge_v2_models(
        features, events, candidates, splits, "h1-a0-b0-s0", "final_fit"
    )
    assert result.status == "insufficient_evidence" and not fake_lightgbm


def test_completed_study_review_no_training_and_no_candidate_freeze(
    study_environment, tmp_path, monkeypatch
):
    monkeypatch.setattr(review, "SEGMENTS", ("2018",))
    monkeypatch.setattr(freeze, "_recompute_selection", review._recompute_selection)
    study.run_surge_v2_study(study_environment, "test", project_root=tmp_path)

    def forbidden(*args, **kwargs):
        pytest.fail("read-only review and no_candidate freeze must never fit or replay")

    monkeypatch.setattr(model.lightgbm, "train", forbidden)
    monkeypatch.setattr(study, "run_surge_v2_account", forbidden)
    result = review.review_surge_v2_study(study_environment, "test", project_root=tmp_path)
    verification = json.loads((result.output_dir / "verification.json").read_text())
    assert result.verification_passed, verification["findings"]
    assert verification["rule_count"] == 24 and verification["rule_account_count"] == 96
    source_run = tmp_path / "outputs/surge_peer_v2/test"
    variants = {}
    for name in ("no-review", "changed-review", "changed-source", "changed-parent", "half-review"):
        root = tmp_path / name
        destination = root / "outputs/surge_peer_v2/test"
        for stage in ("audit", "build", "study"):
            shutil.copytree(source_run / stage, destination / stage)
        if name == "changed-review":
            shutil.copytree(source_run / "review/study", destination / "review/study")
        variants[name] = (root, destination)
    with pytest.raises((SurgeV2IdentityError, OSError)):
        freeze.freeze_surge_v2_recipe(
            study_environment, "test", project_root=variants["no-review"][0]
        )
    path = variants["changed-review"][1] / "review/study/verification.json"
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(SurgeV2IdentityError):
        freeze.freeze_surge_v2_recipe(
            study_environment, "test", project_root=variants["changed-review"][0]
        )
    old = study_environment.frames["raw.stock_daily"].loc[0, "amount"]
    study_environment.frames["raw.stock_daily"].loc[0, "amount"] += 1
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_study(
            study_environment, "test", project_root=variants["changed-source"][0]
        )
    study_environment.frames["raw.stock_daily"].loc[0, "amount"] = old
    changed_parent = variants["changed-parent"][1] / "build/splits.csv"
    changed_parent.write_bytes(changed_parent.read_bytes() + b"changed")
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_study(
            study_environment, "test", project_root=variants["changed-parent"][0]
        )

    def interrupt(update):
        if update.stage == "review_accounts" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        review.review_surge_v2_study(
            study_environment, "test", project_root=variants["half-review"][0], progress=interrupt
        )
    assert not (variants["half-review"][1] / "review/study/manifest.json").exists()
    frozen = freeze.freeze_surge_v2_recipe(study_environment, "test", project_root=tmp_path)
    assert frozen.freeze_status == "no_candidate" and frozen.frozen_recipe_sha256 is None
    assert not (frozen.output_dir / "frozen_recipe.json").exists()
    manifest = json.loads((frozen.output_dir / "manifest.json").read_text())
    assert manifest["research_verdict"] == "pending" and not manifest["recommendation_ready"]
    assert all(end <= date(2026, 3, 10) for _, _, end in study_environment.calls)
    with pytest.raises(SurgeV2IdentityError):
        review.review_surge_v2_study(study_environment, "test", project_root=tmp_path)
    with pytest.raises(SurgeV2IdentityError):
        freeze.freeze_surge_v2_recipe(study_environment, "test", project_root=tmp_path)


@pytest.mark.parametrize("stage", ["freeze", "review"])
@pytest.mark.parametrize(
    "error,code",
    [
        (ValueError("private-token"), 1),
        (SurgeV2IdentityError("private-token"), 2),
        (KeyboardInterrupt(), 130),
    ],
)
def test_review_freeze_cli_exit_cleanup_redaction(
    cli_environment, tmp_path, monkeypatch, stage, error, code
):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        cli_environment,
        "freeze_surge_v2_recipe" if stage == "freeze" else "review_surge_v2_study",
        fail,
    )
    path = tmp_path / f"outputs/surge_peer_v2/cli/logs/{stage}.log"
    args = [
        "research",
        "surge-v2",
        stage,
        "--research-id",
        "cli",
        "--log-file",
        str(path),
        "--no-progress",
    ]
    if stage == "review":
        args += ["--scope", "study"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == code
    assert "private-token" not in result.output + path.read_text()
    path.rename(path.with_suffix(".closed"))


def test_review_unknown_scope_and_resume_are_not_registered():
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
    assert CliRunner().invoke(app, args).exit_code == 2
    assert CliRunner().invoke(app, ["research", "surge-v2", "freeze", "--resume"]).exit_code == 2


@pytest.fixture
def freeze_shell(tmp_path, monkeypatch, fit_inputs):
    run = tmp_path / "outputs/surge_peer_v2/test"
    for stage in ("audit", "build", "study", "review/study"):
        (run / stage).mkdir(parents=True)
        _atomic_json(run / stage / "manifest.json", {"synthetic": stage, "outputs": {}})
    _atomic_json(run / "audit/contract.json", SurgeV2Contract().to_dict())
    manifest = {
        "research_id": "test",
        "contract_sha256": "contract",
        "source_root_sha256": "source",
        "research_source_root_sha256": "research",
        "calendar": [],
        "coverage_status": "gaps_recorded",
    }
    monkeypatch.setattr(freeze, "_verified_study", lambda *args: (manifest, (), []))
    monkeypatch.setattr(freeze, "_check_source", lambda *args: None)
    rule = assess_surge_v2_strategy(annual_summary(), "h1-a0-b0-s0", "h1")
    selection = {
        "proposed_candidate": {"recipe_id": rule["recipe_id"], "status": "selected", "reason": ""},
        "models": [],
        "rules": [rule],
    }
    monkeypatch.setattr(freeze, "_reviewed_selection", lambda *args: (selection, {}))
    features, events, candidates, splits = final_inputs(fit_inputs)
    features = features.loc[features.signal_date.le(date(2026, 3, 10))]
    (run / "build/splits.csv").write_text(splits.to_csv(index=False), encoding="utf-8")
    monkeypatch.setattr(freeze, "_fit_inputs", lambda *args: (features, events, candidates))
    return tmp_path, run, manifest, selection


def test_rule_freeze_contains_contract_parents_and_stable_sha(freeze_shell):
    root, run, _, _ = freeze_shell
    result = freeze.freeze_surge_v2_recipe(object(), "test", project_root=root)
    recipe = _read_json(run / "freeze/frozen_recipe.json")
    assert recipe["recipe_id"] == "h1-a0-b0-s0" and recipe["strategy_kind"] == "rule"
    assert len(recipe["parameters"]["model"]["feature_columns"]) == 24
    assert recipe["model_outputs"] == {} and recipe["fit"] is None
    assert (
        file_fingerprint(run / "freeze/frozen_recipe.json")["sha256"] == result.frozen_recipe_sha256
    )
    assert (
        _read_json(run / "freeze/manifest.json")["frozen_recipe_sha256"]
        == result.frozen_recipe_sha256
    )


@pytest.mark.parametrize("outcome", ["fitted", "shortfall", "interrupted"])
def test_model_freeze_refits_one_pair_and_never_falls_back(
    freeze_shell, fake_lightgbm, monkeypatch, outcome
):
    root, run, _, selection = freeze_shell
    selection["proposed_candidate"]["recipe_id"] = "h1-model"
    selection["models"] = [
        {"recipe_id": "h1-model", "replaces_rule": True, "rule_recipe_id": "h1-a0-b0-s0"}
    ]
    original = freeze.fit_surge_v2_models
    calls = []

    def fitted(*args, **kwargs):
        calls.append(args[-1])
        if outcome == "interrupted" and len(calls) == 1:
            raise KeyboardInterrupt
        if outcome == "shortfall":
            return model.SurgeV2FitResult(
                "test",
                "insufficient_evidence",
                "training_sample_shortfall",
                {},
                None,
                pd.DataFrame(),
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(freeze, "fit_surge_v2_models", fitted)
    if outcome == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            freeze.freeze_surge_v2_recipe(object(), "test", project_root=root)
        assert not (run / "freeze/manifest.json").exists()
    result = freeze.freeze_surge_v2_recipe(object(), "test", project_root=root)
    assert calls == (["final_fit", "final_fit"] if outcome == "interrupted" else ["final_fit"])
    if outcome == "shortfall":
        assert result.freeze_status == "no_candidate" and not fake_lightgbm
        assert not (run / "freeze/frozen_recipe.json").exists()
        assert (
            _read_json(run / "freeze/decision.json")["decision_attribution"]
            == "insufficient_evidence"
        )
    else:
        assert result.freeze_status == "frozen" and len(fake_lightgbm) == 2
        recipe = _read_json(run / "freeze/frozen_recipe.json")
        assert recipe["base_rule_id"] == "h1-a0-b0-s0" and recipe["recipe_id"] == "h1-model"
        assert set(recipe["model_outputs"]) == {
            "models/classifier.txt",
            "models/regressor.txt",
            "models/calibration.json",
        }


@pytest.mark.parametrize("change", ["code", "parent"])
def test_freeze_publication_identity_change_blocks_completion(freeze_shell, monkeypatch, change):
    root, run, manifest, _ = freeze_shell

    def mutate(update):
        if update.stage == "freeze_publication" and update.completed == 0:
            if change == "parent":
                manifest["source_root_sha256"] = "changed"
            else:
                monkeypatch.setattr(freeze, "_code_hashes", lambda: {"changed": "code"})

    with pytest.raises(SurgeV2IdentityError):
        freeze.freeze_surge_v2_recipe(object(), "test", project_root=root, progress=mutate)
    assert not (run / "freeze/manifest.json").exists()


@pytest.mark.parametrize(
    "change", ["fees", "cash", "risk", "overnight", "D1", "nav", "pause", "scenario", "lot"]
)
def test_review_account_invariants_are_independent_of_sidecar_hashes(change):
    state = run_surge_v2_account(
        DAYS,
        (intent(),),
        [session(day) for day in DAYS],
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=25,
        segment_id="2020",
    ).state
    review._account_checks(state, DAYS, intent().recipe_id, "2020", 25)
    if change == "fees":
        state.fills[0]["commission"] += 1
    elif change == "cash":
        state.cash_ledger[0]["cash_before_cents"] += 1
    elif change == "risk":
        state.orders[0]["risk_budget_cents"] = 1_000_000
    elif change == "overnight":
        state.orders[0]["overnight_budget_cents"] += 1
    elif change == "D1":
        state.trades[0]["entry_date"] = state.trades[0]["exit_date"]
    elif change == "nav":
        state.daily_nav[-1]["nav_cents"] += 1
    elif change == "pause":
        state.daily_nav[-1]["paused"] = True
    elif change == "scenario":
        state.fills[0]["cost_scenario"] = 10
    else:
        state.fills[0]["quantity"] += 1
    with pytest.raises(SurgeV2IdentityError):
        review._account_checks(state, DAYS, intent().recipe_id, "2020", 25)


def test_review_native_pair_calibration_sample_funnel_and_predictions(fit_inputs, tmp_path):
    result = model.fit_surge_v2_models(*fit_inputs, "h1-a0-b0-s0", "2018")
    assert result.models is not None
    model.save_surge_v2_models(result.models, tmp_path / "models")
    study._csv(tmp_path / "predictions.csv.gz", result.predictions)
    fit = {
        "status": result.status,
        "reason": result.reason,
        "fit_id": result.fit_id,
        "samples": result.samples,
    }
    review._verify_fit(tmp_path, fit, fit_inputs[:3], fit_inputs[3], "h1-a0-b0-s0", "2018")
    path = tmp_path / "models/calibration.json"
    original = path.read_bytes()
    changed = _read_json(path)
    changed["delta"] += 0.01
    _atomic_json(path, changed)
    with pytest.raises(SurgeV2IdentityError):
        review._verify_fit(tmp_path, fit, fit_inputs[:3], fit_inputs[3], "h1-a0-b0-s0", "2018")
    path.write_bytes(original)
    native = tmp_path / "models/classifier.txt"
    native.write_text(native.read_text().replace("[learning_rate: 0.03]", "[learning_rate: 0.04]"))
    with pytest.raises(SurgeV2IdentityError):
        review._verify_fit(tmp_path, fit, fit_inputs[:3], fit_inputs[3], "h1-a0-b0-s0", "2018")


@pytest.mark.parametrize(
    "change",
    ["none", "budget", "label", "member", "unbought", "unbought_labels", "blocked", "unknown"],
)
def test_review_controls_budget_own_atr_labels_and_pool(change):
    code = "000002.SZ"
    trades = pd.DataFrame(
        [
            {
                "signal_date": DAYS[0],
                "entry_date": DAYS[1],
                "ts_code": intent().ts_code,
                "recipe_id": "h1",
                "cost_scenario": 25,
                "stop_policy": "atr",
                "buy_budget_cents": 500000,
                "risk_budget_cents": 20000,
            }
        ]
    )
    matching = pd.DataFrame(
        [
            {
                "signal_date": DAYS[0],
                "recipe_id": "h1",
                "strategy_ts_code": intent().ts_code,
                "control_ts_code": code,
                "board": "main",
                "matching_status": "matched",
                "control_atr20_ratio": 0.01,
                "control_adj_factor": 1,
            }
        ]
    )
    sessions = {day: session(day, code) for day in DAYS[1:]}
    if change in ("blocked", "unknown"):
        sessions[DAYS[1]] = session(DAYS[1], code, opening=change)
    controls = replay_surge_v2_controls(
        DAYS, trades, matching, lambda code, day: list(sessions.values())
    )
    controls["recipe_id"], controls["segment_id"], controls["intraday_order"] = (
        "h1",
        "2020",
        "stop_first",
    )
    if change == "budget":
        controls.loc[0, "budget_cents"] += 1
    elif change == "label":
        controls.loc[0, "sellable_window_target_touch"] = True
    elif change == "member":
        controls.loc[0, "control_ts_code"] = "other"
    elif change == "unbought":
        controls.loc[0, "entry_status"] = "not_bought"
    elif change == "unbought_labels":
        controls = controls.astype(object)
        controls.loc[0, "entry_status"] = "not_bought"
        controls.loc[
            0,
            [
                "net_return",
                "sellable_window_target_touch",
                "entry_day_target_touch",
                "target_before_stop_proxy",
                "next_day_close_limit",
            ],
        ] = None
    if change in ("none", "blocked", "unknown"):
        review._verify_controls(
            trades, matching, controls, 25, "2020", "h1", "stop_first", DAYS, sessions
        )
    else:
        with pytest.raises(SurgeV2IdentityError):
            review._verify_controls(
                trades, matching, controls, 25, "2020", "h1", "stop_first", DAYS, sessions
            )


@pytest.mark.parametrize("change", ["none", "base_price", "phase", "reason", "missing_fill"])
def test_review_saved_exits_obey_frozen_daily_policy(change):
    sessions = {day: session(day) for day in DAYS}
    state = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions.values(),
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=25,
        segment_id="2020",
    ).state
    fill = next(row for row in state.fills if row["side"] == "sell")
    if change == "base_price":
        fill["base_price_cents"] += 1
    elif change == "phase":
        fill["phase"] = "open"
    elif change == "reason":
        state.trades[0]["exit_reason"] = "target_touch"
    elif change == "missing_fill":
        state.fills.remove(fill)
    if change == "none":
        review._exit_checks(state, DAYS, sessions, 25, "stop_first")
    else:
        with pytest.raises(SurgeV2IdentityError):
            review._exit_checks(state, DAYS, sessions, 25, "stop_first")


@pytest.mark.parametrize("stage", ["review", "freeze"])
@pytest.mark.parametrize("conflict", ["id", "outside", "log", "destination"])
def test_review_freeze_cli_conflicts_never_invoke_workflow(
    cli_environment, tmp_path, monkeypatch, stage, conflict
):
    def forbidden(*args, **kwargs):
        pytest.fail("conflicting CLI identity must stop before workflow")

    monkeypatch.setattr(
        cli_environment,
        "review_surge_v2_study" if stage == "review" else "freeze_surge_v2_recipe",
        forbidden,
    )
    run = tmp_path / "outputs/surge_peer_v2/cli"
    path = run / "logs/test.log"
    research_id = "../escape" if conflict == "id" else "cli"
    if conflict == "outside":
        path = tmp_path / "elsewhere.log"
    elif conflict == "log":
        path.parent.mkdir(parents=True)
        path.write_text("keep")
    elif conflict == "destination":
        (run / ("review/study" if stage == "review" else "freeze")).mkdir(parents=True)
    args = ["research", "surge-v2", stage, "--research-id", research_id, "--log-file", str(path)]
    if stage == "review":
        args += ["--scope", "study"]
    assert CliRunner().invoke(app, args).exit_code == 2
    assert path.read_text() == "keep" if conflict == "log" else not path.exists()


def test_review_enforces_full_864_rule_account_budget_before_reading_blocks(monkeypatch, tmp_path):
    assert len(review.SEGMENTS) == 9
    registrations = [
        {
            "kind": "rule_registration",
            "trial_id": "register/" + recipe.recipe_id,
            "recipe_id": recipe.recipe_id,
        }
        for recipe in review.surge_v2_recipes()
    ]
    accounts = [
        {
            "kind": "account",
            "trial_id": f"accounts/{recipe.recipe_id}/{segment}/{cost}-{order}",
            "recipe_id": recipe.recipe_id,
        }
        for recipe in review.surge_v2_recipes()
        for segment in review.SEGMENTS
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    ]
    assert len(accounts) == 864
    ledger = pd.DataFrame(registrations + accounts[:-1])
    ledger["parent_manifest_sha256"] = "parent"
    ledger["code_sha256"] = review._digest({})
    monkeypatch.setattr(review, "_table", lambda path: ledger)
    with pytest.raises(SurgeV2IdentityError, match="budget is incomplete"):
        review._inspect_study(
            tmp_path, {"parent_manifest_sha256": "parent", "code_hashes": {}}, (), None
        )


@pytest.mark.parametrize("change", ["code", "artifact"])
def test_freeze_detects_changes_during_last_source_validation(freeze_shell, monkeypatch, change):
    root, run, _, _ = freeze_shell
    artifact = run / "study/evidence.json"
    artifact.write_text("original")
    study_manifest = _read_json(run / "study/manifest.json")
    study_manifest["outputs"] = {"evidence.json": file_fingerprint(artifact)}
    _atomic_json(run / "study/manifest.json", study_manifest)

    def mutate(*args):
        if change == "code":
            monkeypatch.setattr(freeze, "_code_hashes", lambda: {"changed": "code"})
        else:
            artifact.write_text("changed")

    monkeypatch.setattr(freeze, "_check_source", mutate)
    with pytest.raises(SurgeV2IdentityError):
        freeze.freeze_surge_v2_recipe(object(), "test", project_root=root)
    assert not (run / "freeze/manifest.json").exists()
