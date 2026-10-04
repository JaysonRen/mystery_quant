"""Isolated parent-chain, study checkpoints, actual labels and CLI verification."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from io import StringIO

import pandas as pd
import pytest
from lightgbm.basic import LightGBMError
from loguru import logger
from test_surge_v2_build import build_environment as build_environment
from test_surge_v2_computation import DAYS, intent, session
from test_surge_v2_inputs import _REAL_MONTH_BOUNDS
from test_surge_v2_inputs import cli_environment as cli_environment
from test_surge_v2_inputs import repository as repository
from test_surge_v2_models import FakeBooster
from typer.testing import CliRunner

from mystery_quant.backtest.surge_v2_account import run_surge_v2_account
from mystery_quant.cli.main import app
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset import surge_v2_build as build
from mystery_quant.dataset import surge_v2_workflow as audit
from mystery_quant.model.surge_v2 import PARAMETERS, SurgeV2FitResult, SurgeV2Models
from mystery_quant.research import surge_v2_study as study
from mystery_quant.research.surge_v2_metrics import (
    label_surge_v2_account,
    summarize_surge_v2_account,
)
from mystery_quant.selection.surge_v2_contract import SurgeV2IdentityError
from mystery_quant.selection.surge_v2_rules import surge_v2_recipes
from mystery_quant.selection.surge_v2_selection import SEGMENTS
from mystery_quant.strategies.surge_v2_policy import SurgeV2AccountLimits


@pytest.fixture
def study_environment(build_environment, tmp_path, monkeypatch):
    repo = build_environment
    days = tuple(pd.bdate_range("2018-01-02", periods=len(repo.dates)).date)
    mapping = dict(zip(repo.dates, days, strict=True))
    for dataset, frame in repo.frames.items():
        column = get_table_schema(dataset).date_index_column
        frame[column] = frame[column].map(lambda day: mapping.get(day, day))
    for frame in repo.observations.values():
        frame["partition_date"] = frame.partition_date.map(mapping)
    repo.dates = days

    def months(start, end):
        return _REAL_MONTH_BOUNDS(days[0], days[-1])

    monkeypatch.setattr(audit, "_month_bounds", months)
    monkeypatch.setattr(build, "_month_bounds", months)
    monkeypatch.setattr(study, "SEGMENTS", ("2018",))
    audit.audit_surge_v2_inputs(repo, "test", project_root=tmp_path)
    build.build_surge_v2_dataset(repo, "test", project_root=tmp_path)
    return repo


def run(repo, root, **kwargs):
    return study.run_surge_v2_study(repo, "test", project_root=root, **kwargs)


def work(root):
    return root / "outputs/surge_peer_v2/test/.work/study"


def test_study_registers_all_rules_scenarios_and_no_ineligible_fit(
    study_environment, tmp_path, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("no qualified rule must cause zero training calls")

    monkeypatch.setattr(study, "fit_surge_v2_models", forbidden)
    result = run(study_environment, tmp_path)
    ledger = pd.read_csv(result.output_dir / "trial_ledger.csv")
    registrations = ledger.loc[ledger.kind.eq("rule_registration")]
    assert registrations.recipe_id.is_unique and len(registrations) == 24
    assert set(registrations.recipe_id) == {row.recipe_id for row in surge_v2_recipes()}
    accounts = ledger.loc[ledger.kind.eq("account")]
    assert len(accounts) == 96
    assert set(accounts.cost_scenario) == {10, 25}
    assert set(accounts.intraday_order) == {"stop_first", "target_first"}
    manifest = json.loads((result.output_dir / "manifest.json").read_text())
    selection = json.loads((result.output_dir / "selection.json").read_text())
    assert manifest["raw_read_cutoff"] == "2026-03-10"
    assert manifest["research_verdict"] == "pending" and not manifest["recommendation_ready"]
    assert selection["proposed_candidate"]["status"] == "no_candidate"
    assert all(end <= date(2026, 3, 10) for _, _, end in study_environment.calls)
    assert len(SEGMENTS) == 9
    with pytest.raises(SurgeV2IdentityError):
        run(study_environment, tmp_path)


def test_actual_account_labels_use_account_prices_budget_and_unknown_nav():
    sessions = [session(day, high=1081) for day in DAYS[1:]]
    outcome = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=25,
        segment_id="2020",
    )
    by_date = {value.session_date: value for value in sessions}
    labels = label_surge_v2_account(
        DAYS, outcome.state, (intent(),), lambda day, code: by_date[day]
    )
    row = labels.iloc[0]
    assert row.buy_budget_cents == 1_250_000
    assert row.target_cents > 1081  # Effective entry is 1003 cents, rather than raw 1000.
    assert not row.sellable_window_target_touch
    assert row.sellable_window_target_touch_known_date == DAYS[4]
    assert row.net_return_known_date == DAYS[4]
    empty = run_surge_v2_account(
        DAYS,
        (),
        [session(day) for day in DAYS],
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="2020",
    )
    empty_labels = label_surge_v2_account(DAYS, empty.state, (), lambda day, code: by_date[day])
    summary = summarize_surge_v2_account(
        empty.state, empty_labels, "r", "2020", 10, "stop_first", 5_000_000
    )
    assert summary["total_return"] == 0 and summary["nav_known"]
    json.dumps(summary, allow_nan=False)
    empty.state.daily_nav[1]["nav_cents"] = None
    assert (
        summarize_surge_v2_account(
            empty.state, empty_labels, "r", "2020", 10, "stop_first", 5_000_000
        )["total_return"]
        is None
    )


def test_actual_account_label_unknown_suspension_corporate_and_end_window():
    values = [session(day, high=1081) for day in DAYS[1:]]
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        values,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=25,
        segment_id="2020",
    )
    index = {item.session_date: item for item in values}
    bar = index[DAYS[2]].bars[intent().ts_code]
    index[DAYS[2]] = replace(
        index[DAYS[2]], bars={intent().ts_code: replace(bar, execution_status="unknown")}
    )
    labels = label_surge_v2_account(DAYS, result.state, (intent(),), lambda day, code: index[day])
    assert pd.isna(labels.iloc[0].sellable_window_target_touch)
    labels = label_surge_v2_account(
        DAYS[:3], result.state, (intent(),), lambda day, code: index[day]
    )
    assert pd.isna(labels.iloc[0].net_return) and pd.isna(labels.iloc[0].net_return_known_date)


@pytest.mark.parametrize("boundary", ["early_cash", "open_position", "controls"])
def test_account_checkpoint_resume_matches_continuous(
    study_environment, tmp_path, monkeypatch, boundary
):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])

    def interrupt(update):
        account_day = 2 if boundary == "early_cash" else len(study_environment.dates) - 3
        if (
            boundary != "controls"
            and update.task == "surge-v2-account"
            and update.completed == account_day
        ) or (boundary == "controls" and update.stage.endswith("-controls")):
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path, progress=interrupt)
    checkpoint = json.loads((work(tmp_path) / "checkpoint.json").read_text())
    assert not checkpoint["tasks"]
    saved = list((work(tmp_path) / "active").rglob("account.json"))
    assert saved
    if boundary == "open_position":
        assert json.loads(saved[0].read_text())["state"]["positions"]
    resumed = run(study_environment, tmp_path, resume=True)
    resumed_files = {
        str(path.relative_to(resumed.output_dir)): path.read_bytes()
        for path in resumed.output_dir.rglob("*.gz")
    }
    # A second isolated project has the same verified parent artifacts and source data.
    import shutil

    other = tmp_path / "continuous"
    shutil.copytree(
        tmp_path / "outputs/surge_peer_v2/test/audit", other / "outputs/surge_peer_v2/test/audit"
    )
    shutil.copytree(
        tmp_path / "outputs/surge_peer_v2/test/build", other / "outputs/surge_peer_v2/test/build"
    )
    full = run(study_environment, other)
    assert resumed_files == {
        str(path.relative_to(full.output_dir)): path.read_bytes()
        for path in full.output_dir.rglob("*.gz")
    }
    assert (resumed.output_dir / "selection.json").read_bytes() == (
        full.output_dir / "selection.json"
    ).read_bytes()


@pytest.mark.parametrize(
    "change", ["source", "parent", "code", "checkpoint", "calendar", "account"]
)
def test_study_identity_conflicts_reject_resume(study_environment, tmp_path, monkeypatch, change):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])

    def interrupt(update):
        if update.stage == "rule_accounts" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path, progress=interrupt)
    if change == "source":
        study_environment.frames["raw.stock_daily"].loc[0, "amount"] += 1
    elif change == "parent":
        path = tmp_path / "outputs/surge_peer_v2/test/build/splits.csv"
        path.write_bytes(path.read_bytes() + b"changed")
    elif change == "code":
        monkeypatch.setattr(study, "_code_hashes", lambda: {"changed": "code"})
    elif change == "calendar":
        study_environment.dates = study_environment.dates[:-1]
    elif change == "account":
        path = next((work(tmp_path) / "blocks").rglob("account.json"))
        path.write_bytes(path.read_bytes() + b"changed")
    else:
        path = work(tmp_path) / "checkpoint.json"
        value = json.loads(path.read_text())
        value["tasks"] = {}
        path.write_text(json.dumps(value))
    with pytest.raises(SurgeV2IdentityError):
        run(study_environment, tmp_path, resume=True)
    assert not (tmp_path / "outputs/surge_peer_v2/test/study/manifest.json").exists()


def test_half_study_block_not_counted_and_new_code_preserves_parent(
    study_environment, tmp_path, monkeypatch
):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])
    monkeypatch.setattr(build, "_code_hashes", lambda: {"future-build": "changed"})
    original = study._csv

    def interrupt(path, frame):
        if path.name == "labels.csv.gz":
            path.write_bytes(b"partial")
            raise KeyboardInterrupt
        original(path, frame)

    monkeypatch.setattr(study, "_csv", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path)
    assert not json.loads((work(tmp_path) / "checkpoint.json").read_text())["tasks"]
    monkeypatch.setattr(study, "_csv", original)
    assert run(study_environment, tmp_path, resume=True).execution_status == "completed"


@pytest.mark.parametrize(
    "error,code",
    [
        (ValueError("private-token"), 1),
        (SurgeV2IdentityError("private-token"), 2),
        (LightGBMError("private-token"), 1),
        (KeyboardInterrupt(), 130),
    ],
)
def test_study_cli_error_resource_cleanup(cli_environment, tmp_path, monkeypatch, error, code):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli_environment, "run_surge_v2_study", fail)
    path = tmp_path / "outputs/surge_peer_v2/cli/logs/study.log"
    result = CliRunner().invoke(
        app,
        [
            "research",
            "surge-v2",
            "study",
            "--research-id",
            "cli",
            "--log-file",
            str(path),
            "--no-progress",
        ],
    )
    assert result.exit_code == code
    assert "private-token" not in result.output + path.read_text()
    path.rename(path.with_suffix(".closed"))


def test_incomplete_fit_restarts_and_complete_fit_is_reused(
    study_environment, tmp_path, monkeypatch
):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])
    original_select = study.select_surge_v2_candidate

    def selected(rows):
        if rows and rows[0]["mechanism"] == "h1":
            return {
                "recipe_id": surge_v2_recipes()[0].recipe_id,
                "status": "selected",
                "reason": "",
            }
        return original_select(rows)

    monkeypatch.setattr(study, "select_surge_v2_candidate", selected)
    calls = []

    def interrupted(*args, **kwargs):
        calls.append("started")
        raise KeyboardInterrupt

    monkeypatch.setattr(study, "fit_surge_v2_models", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path)
    assert not json.loads((work(tmp_path) / "checkpoint.json").read_text())["fits"]

    def insufficient(*args, **kwargs):
        calls.append("restarted")
        return SurgeV2FitResult(
            "test-fit",
            "insufficient_evidence",
            "training_sample_shortfall",
            {},
            None,
            pd.DataFrame(),
        )

    monkeypatch.setattr(study, "fit_surge_v2_models", insufficient)

    def interrupt_after_fit(update):
        if update.stage == "h1-model-fits":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path, resume=True, progress=interrupt_after_fit)
    assert len(json.loads((work(tmp_path) / "checkpoint.json").read_text())["fits"]) == 1
    assert run(study_environment, tmp_path, resume=True).execution_status == "completed"
    assert calls == ["started", "restarted"]


def test_complete_native_pair_skips_training_and_replays_common_model_queue(
    study_environment, tmp_path, monkeypatch
):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])
    original_select = study.select_surge_v2_candidate

    def selected(rows):
        if rows and rows[0]["mechanism"] == "h1":
            return {
                "recipe_id": surge_v2_recipes()[0].recipe_id,
                "status": "selected",
                "reason": "",
            }
        return original_select(rows)

    monkeypatch.setattr(study, "select_surge_v2_candidate", selected)
    calls = []

    def fitted(features, *args, **kwargs):
        calls.append("fit")
        models = SurgeV2Models(
            FakeBooster("binary"),
            FakeBooster("regression"),
            {
                "intercept": 0,
                "delta": 0,
                "parameters": PARAMETERS,
                "rounds": 120,
                "feature_columns": list(
                    study.SurgeV2Contract().to_dict()["parameters"]["model"]["feature_columns"]
                ),
            },
        )
        return SurgeV2FitResult("fake-fit", "fitted", "", {}, models, models.predict(features))

    monkeypatch.setattr(study, "fit_surge_v2_models", fitted)

    def interrupt_after_pair(update):
        if update.stage == "h1-model-fits":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path, progress=interrupt_after_pair)
    pair = work(tmp_path) / "blocks/fits/h1-model/2018/models"
    assert (pair / "classifier.txt").exists() and (pair / "regressor.txt").exists()
    saved_pair = (pair / "classifier.txt").read_bytes()
    (pair / "classifier.txt").write_bytes(saved_pair + b"changed")
    with pytest.raises(SurgeV2IdentityError):
        run(study_environment, tmp_path, resume=True)
    (pair / "classifier.txt").write_bytes(saved_pair)
    result = run(study_environment, tmp_path, resume=True)
    assert calls == ["fit"]
    queues = list((result.output_dir / "accounts/h1-model/2018").rglob("candidates.csv.gz"))
    assert len(queues) == 4 and len({path.read_bytes() for path in queues}) == 1
    models = json.loads((result.output_dir / "selection.json").read_text())["models"]
    assert not models[0]["replaces_rule"]  # Fake fit does not invent eight-year evidence.


@pytest.mark.parametrize("change", ["source", "parent"])
def test_identity_change_during_publication_stops_completion(
    study_environment, tmp_path, monkeypatch, change
):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])

    def mutate(update):
        if update.stage == "publication" and update.completed == 0:
            if change == "source":
                study_environment.frames["raw.stock_daily"].loc[0, "close"] += 1
            else:
                path = tmp_path / "outputs/surge_peer_v2/test/build/splits.csv"
                path.write_bytes(path.read_bytes() + b"changed")

    with pytest.raises(SurgeV2IdentityError):
        run(study_environment, tmp_path, progress=mutate)
    assert not (tmp_path / "outputs/surge_peer_v2/test/study/manifest.json").exists()


def test_study_cli_success_progress_and_parameter_conflicts(cli_environment, tmp_path, monkeypatch):
    observed = []

    def completed(repository, research_id, **kwargs):
        observed.append(kwargs["progress"] is not None)
        return study.SurgeV2StudyResult(
            research_id,
            tmp_path / f"outputs/surge_peer_v2/{research_id}/study",
            "no_candidate",
            "gaps_recorded",
        )

    monkeypatch.setattr(cli_environment, "run_surge_v2_study", completed)
    for research_id, switch in [("on", []), ("off", ["--no-progress"])]:
        path = tmp_path / f"outputs/surge_peer_v2/{research_id}/logs/study.log"
        args = [
            "research",
            "surge-v2",
            "study",
            "--research-id",
            research_id,
            "--log-file",
            str(path),
            *switch,
        ]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0 and "research_verdict=pending" in result.output
        assert CliRunner().invoke(app, args).exit_code == 2
    assert observed == [True, False]
    for research_id, path in [
        ("../escape", tmp_path / "escape.log"),
        ("good", tmp_path / "outside.log"),
    ]:
        result = CliRunner().invoke(
            app,
            [
                "research",
                "surge-v2",
                "study",
                "--research-id",
                research_id,
                "--log-file",
                str(path),
            ],
        )
        assert result.exit_code == 2


def test_unknown_nav_summary_is_strict_json(tmp_path):
    result = run_surge_v2_account(
        DAYS,
        (),
        [session(day) for day in DAYS],
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="2020",
    )
    result.state.daily_nav[1]["nav_cents"] = None
    labels = label_surge_v2_account(DAYS, result.state, (), lambda day, code: session(day))
    summary = summarize_surge_v2_account(
        result.state, labels, "r", "2020", 10, "stop_first", 5_000_000
    )
    assert summary["nav_known"] is False
    assert summary["total_return"] is None and summary["max_drawdown"] is None
    json.dumps(summary, allow_nan=False)
    audit._atomic_json(tmp_path / "summary.json", summary)
    assert audit._read_json(tmp_path / "summary.json") == summary


def test_unknown_nav_account_install_and_resume(study_environment, tmp_path, monkeypatch):
    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])
    original = study.summarize_surge_v2_account

    def unknown_summary(state, *args):
        state.daily_nav[-1]["nav_cents"] = None
        return original(state, *args)

    monkeypatch.setattr(study, "summarize_surge_v2_account", unknown_summary)

    def interrupt(update):
        if update.stage == "rule_accounts" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(study_environment, tmp_path, progress=interrupt)
    checkpoint = audit._read_json(work(tmp_path) / "checkpoint.json")
    assert len(checkpoint["tasks"]) == 1
    result = run(study_environment, tmp_path, resume=True)
    for path in result.output_dir.glob("accounts/*/*/*/summary.json"):
        summary = audit._read_json(path)
        assert summary["nav_known"] is False and summary["total_return"] is None


@pytest.mark.parametrize(
    "winerror, failures, expected_calls",
    [(code, failures, calls) for code in (5, 32, 33) for failures, calls in ((2, 3), (9, 8))]
    + [(None, 1, 1), (87, 1, 1)],
)
def test_sharing_retry_is_bounded_and_preserves_old_files(
    tmp_path, monkeypatch, winerror, failures, expected_calls
):
    from mystery_quant.dataset import artifacts

    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"complete")
    target.write_bytes(b"old")
    real_replace = artifacts.os.replace
    calls = []
    sleeps = []

    def replace(source, target):
        calls.append(1)
        if len(calls) <= failures:
            error = PermissionError("sensitive contents")
            error.winerror = winerror
            raise error
        real_replace(source, target)

    monkeypatch.setattr(artifacts.os, "replace", replace)
    monkeypatch.setattr(artifacts.time, "sleep", sleeps.append)
    if failures >= expected_calls:
        with pytest.raises(PermissionError):
            artifacts.replace_with_sharing_retry(source, target)
        assert source.read_bytes() == b"complete" and target.read_bytes() == b"old"
    else:
        artifacts.replace_with_sharing_retry(source, target)
        assert target.read_bytes() == b"complete" and not source.exists()
    assert len(calls) == expected_calls
    assert sleeps == [0.1, 0.2, 0.4, 0.8, 1, 1, 1][: expected_calls - 1]


@pytest.mark.parametrize("directory", [False, True])
def test_replace_diagnostics_are_controlled_and_do_not_leak(tmp_path, monkeypatch, directory):
    from mystery_quant.dataset import artifacts

    monkeypatch.setattr(artifacts, "resolve_project_path", lambda path: tmp_path / path)
    output = tmp_path / "outputs/surge_peer_v2/test"
    output.mkdir(parents=True)
    source, target = output / "partial", output / ("published" if directory else "account.json")
    if directory:
        source.mkdir()
    else:
        source.write_bytes(b"complete")

    def denied(*args):
        error = PermissionError(13, "SECRET_TOKEN private contents")
        error.winerror = 5
        raise error

    monkeypatch.setattr(artifacts.os, "replace", denied)
    monkeypatch.setattr(artifacts.time, "sleep", lambda seconds: None)
    stream = StringIO()
    sink = logger.add(stream, format="{message}", backtrace=False, diagnose=False)
    try:
        with pytest.raises(PermissionError):
            artifacts.replace_with_sharing_retry(source, target)
        # 输出根之外的路径也不得进入诊断。
        with pytest.raises(PermissionError):
            artifacts.replace_with_sharing_retry(source, tmp_path / "SECRET_PATH")
    finally:
        logger.remove(sink)
    messages = stream.getvalue()
    operation = "directory_publish" if directory else "json_checkpoint_replace"
    assert f"operation={operation}" in messages
    assert f"output_path=surge_peer_v2/test/{target.name}" in messages
    assert "attempt=8 max_attempts=8 errno=13 winerror=5 retry=False" in messages
    assert "output_path=outside_outputs" in messages
    assert "SECRET" not in messages and str(tmp_path) not in messages


def test_account_checkpoint_replace_failure_resumes_last_committed_day(
    study_environment, tmp_path, monkeypatch
):
    from mystery_quant.dataset import artifacts

    monkeypatch.setattr(study, "surge_v2_recipes", lambda: surge_v2_recipes()[:1])
    monkeypatch.setattr(artifacts.time, "sleep", lambda seconds: None)
    real_replace = artifacts.os.replace

    def denied(source, target):
        if target.name == "account.json":
            payload = audit._read_json(source)
            if payload["state"]["next_calendar_index"] == 2:
                error = PermissionError(13, "private details")
                error.winerror = 5
                raise error
        real_replace(source, target)

    monkeypatch.setattr(artifacts.os, "replace", denied)
    with pytest.raises(PermissionError):
        run(study_environment, tmp_path)
    checkpoint = audit._read_json(work(tmp_path) / "checkpoint.json")
    assert checkpoint["tasks"] == {} and checkpoint["fits"] == {}
    saved = next((work(tmp_path) / "active").rglob("account.json"))
    assert audit._read_json(saved)["state"]["next_calendar_index"] == 1
    partial = next(saved.parent.glob("account.json.tmp-*"))
    assert audit._read_json(partial)["state"]["next_calendar_index"] == 2
    assert not (work(tmp_path) / "blocks").exists()

    monkeypatch.setattr(artifacts.os, "replace", real_replace)
    real_account = study.run_surge_v2_account
    restored_indices = []

    def record_resume(*args, **kwargs):
        state = kwargs.get("state")
        restored_indices.append(state.next_calendar_index if state is not None else 0)
        return real_account(*args, **kwargs)

    monkeypatch.setattr(study, "run_surge_v2_account", record_resume)
    result = run(study_environment, tmp_path, resume=True)
    assert restored_indices[0] == 1
    assert result.execution_status == "completed"
    assert partial.exists()


def test_study_csv_conditions_keep_boolean_and_missing_semantics(tmp_path):
    columns = (
        "ma5_prev_ge_ma20",
        "ma20_prev_ge_past",
        "pullback_above_ma20",
        "amount_ge_pullback",
    )
    path = tmp_path / "features.csv.gz"
    frame = pd.DataFrame({name: [True, False, None, True] for name in columns})
    frame["ts_code"] = ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"]
    frame["signal_date"] = "2018-01-02"
    frame.to_csv(path, index=False, compression="gzip")
    loaded = study._read(path)
    assert all(str(loaded[name].dtype) == "boolean" for name in columns)
    assert loaded[list(columns)].isna().sum().eq(1).all()
    condition = loaded[columns[0]].eq(True)
    for name in columns[1:]:
        condition &= loaded[name].eq(True)
    assert loaded.loc[condition, "ts_code"].tolist() == ["000001.SZ", "000004.SZ"]
    assert loaded.signal_date.eq(date(2018, 1, 2)).all()
    # 同一个读取入口还处理不含条件字段的其他表。
    plain = tmp_path / "candidates.csv.gz"
    frame[["ts_code", "signal_date"]].to_csv(plain, index=False, compression="gzip")
    assert study._read(plain).ts_code.tolist() == frame.ts_code.tolist()


def test_install_failure_does_not_register_half_block(tmp_path, monkeypatch):
    def blocked(source, target):
        raise PermissionError("private details")

    monkeypatch.setattr(study, "replace_with_sharing_retry", blocked)
    with pytest.raises(PermissionError):
        study._install(
            tmp_path / "study",
            "accounts/r/2018/10-stop_first",
            "identity",
            {"rows.csv.gz": pd.DataFrame({"value": [1]})},
            {"summary.json": {"nav_known": False}},
        )
    assert not (tmp_path / "study/blocks/accounts/r/2018/10-stop_first").exists()
    assert list((tmp_path / "study-partials").glob("*/block.json"))


def test_failure_details_do_not_read_messages_or_locals():
    from mystery_quant.cli.surge_v2_workflows import _failure_details

    error = PermissionError(13, "SECRET_TOKEN must not escape")
    error.winerror = 5
    details = _failure_details(error)
    assert details == ("external", 13, 5)
    assert "SECRET_TOKEN" not in str(details)
