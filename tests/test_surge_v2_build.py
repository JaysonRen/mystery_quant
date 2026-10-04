"""Isolated audit-to-build publication, identity and CLI regression tests."""

from __future__ import annotations

import json
from datetime import date

import pandas as pd
import pytest
from test_surge_v2_inputs import cli_environment as cli_environment
from test_surge_v2_inputs import repository as repository
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset import surge_v2_build as build
from mystery_quant.dataset import surge_v2_workflow as audit
from mystery_quant.selection.surge_v2_contract import SurgeV2IdentityError


@pytest.fixture
def build_environment(repository, monkeypatch):
    monkeypatch.setattr(build, "_month_bounds", audit._month_bounds)
    days = repository.dates
    daily = repository.frames["raw.stock_daily"]
    signal = days[-5]
    mask = daily.ts_code.eq("000001.SZ") & daily.trade_date.eq(signal)
    daily.loc[mask, ["close", "high", "low", "open", "amount", "pct_chg"]] = [
        12,
        12.2,
        10,
        10,
        100000,
        20,
    ]
    mask = daily.ts_code.eq("000001.SZ") & daily.trade_date.gt(signal)
    daily.loc[mask, ["open", "high", "low", "close", "pre_close", "amount", "pct_chg"]] = [
        12,
        12.1,
        11.8,
        12,
        12,
        60000,
        0,
    ]
    limits = repository.frames["raw.stock_limit"]
    limits.loc[
        limits.ts_code.eq("000001.SZ") & limits.trade_date.ge(signal), ["up_limit", "down_limit"]
    ] = [14, 10]
    return repository


def audited(repository, root, research_id="test"):
    return audit.audit_surge_v2_inputs(repository, research_id, project_root=root)


def test_build_publishes_features_quality_all_recipes_labels_splits_and_parent(
    build_environment, tmp_path
):
    parent = audited(build_environment, tmp_path)
    result = build.build_surge_v2_dataset(build_environment, "test", project_root=tmp_path)
    manifest = json.loads((result.output_dir / "manifest.json").read_text())
    assert manifest["raw_read_cutoff"] == "2026-03-10"
    assert manifest["research_verdict"] == "pending" and not manifest["recommendation_ready"]
    assert manifest["source_root_sha256"] == parent.source_root_sha256
    month = result.output_dir / "months/2016-04"
    features = pd.read_csv(month / "features.csv.gz")
    quality = pd.read_csv(month / "quality.csv.gz")
    candidates = pd.read_csv(month / "candidates.csv.gz")
    events = pd.read_csv(month / "events.csv.gz")
    assert len(features) == len(quality)
    assert "name_status" in quality
    assert candidates.recipe_id.nunique() == 24
    assert set(events.cost_scenario) == {10, 25}
    assert events.entry_status.eq("bought_proxy").all()
    assert events.net_return.notna().all()
    assert events.event_key.is_unique
    assert (result.output_dir / "splits.csv").exists()
    assert all(end <= date(2026, 3, 10) for _, _, end in build_environment.calls)
    with pytest.raises(SurgeV2IdentityError):
        build.build_surge_v2_dataset(build_environment, "test", project_root=tmp_path)


def test_interrupted_build_resume_business_artifacts_match_continuous(build_environment, tmp_path):
    audited(build_environment, tmp_path, "continuous")
    full = build.build_surge_v2_dataset(build_environment, "continuous", project_root=tmp_path)
    audited(build_environment, tmp_path, "resumed")

    def interrupt(update):
        if update.stage == "features" and update.completed == 2:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        build.build_surge_v2_dataset(
            build_environment, "resumed", project_root=tmp_path, progress=interrupt
        )
    run = tmp_path / "outputs/surge_peer_v2/resumed"
    assert not (run / "build/manifest.json").exists()
    checkpoint = json.loads((run / ".work/build/checkpoint.json").read_text())
    assert len(checkpoint["blocks"]) == 2
    resumed = build.build_surge_v2_dataset(
        build_environment, "resumed", project_root=tmp_path, resume=True
    )
    for path in full.output_dir.rglob("*.gz"):
        assert (
            path.read_bytes()
            == (resumed.output_dir / path.relative_to(full.output_dir)).read_bytes()
        )
    assert (full.output_dir / "splits.csv").read_bytes() == (
        resumed.output_dir / "splits.csv"
    ).read_bytes()


@pytest.mark.parametrize(
    "change", ["source", "code", "parent", "contract", "checkpoint", "calendar"]
)
def test_resume_rejects_changed_identity_without_publication(
    build_environment, tmp_path, monkeypatch, change
):
    audited(build_environment, tmp_path)

    def interrupt(update):
        if update.stage == "features" and update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        build.build_surge_v2_dataset(
            build_environment, "test", project_root=tmp_path, progress=interrupt
        )
    run = tmp_path / "outputs/surge_peer_v2/test"
    if change == "source":
        build_environment.frames["raw.stock_daily"].loc[0, "amount"] += 1
    elif change == "code":
        monkeypatch.setattr(build, "_code_hashes", lambda: {"altered": "code"})
    elif change == "parent":
        path = run / "audit/manifest.json"
        value = json.loads(path.read_text())
        value["attempt_id"] = "changed"
        path.write_text(json.dumps(value))
    elif change == "calendar":
        build_environment.dates = build_environment.dates[:-1]
    elif change == "contract":
        path = run / "audit/contract.json"
        value = json.loads(path.read_text())
        value["seed"] = 0
        path.write_text(json.dumps(value))
    else:
        path = run / ".work/build/months/2016-01/features.csv.gz"
        path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises(SurgeV2IdentityError):
        build.build_surge_v2_dataset(build_environment, "test", project_root=tmp_path, resume=True)
    assert not (run / "build/manifest.json").exists()


def test_parent_artifact_mutation_during_publication_is_rejected(build_environment, tmp_path):
    audited(build_environment, tmp_path)
    run = tmp_path / "outputs/surge_peer_v2/test"

    def mutate(update):
        if update.stage == "publication" and update.completed == 0:
            path = run / "audit/coverage.csv"
            path.write_bytes(path.read_bytes() + b"changed")

    with pytest.raises(SurgeV2IdentityError):
        build.build_surge_v2_dataset(
            build_environment, "test", project_root=tmp_path, progress=mutate
        )
    assert not (run / "build/manifest.json").exists()


def test_cutoff_identity_uses_audited_research_prefix_not_final_raw(repository):
    day = date(2026, 3, 10)
    # 直接比较同一读数块的研究前缀，不查询/构造任何真实数据库。
    _, _, hashes = audit._read_month(
        repository, date(2016, 4, 1), date(2016, 4, 15), repository.dates
    )
    expected = [dict(row) for row in hashes]
    for row in expected:
        row["content_sha256"] = "final-period-changed"
        row["observation_sha256"] = "final-period-changed"
    build._check_sources(hashes, expected, day)
    expected[0]["research_content_sha256"] = "changed"
    with pytest.raises(SurgeV2IdentityError, match="cutoff"):
        build._check_sources(hashes, expected, day)


def test_actual_research_cutoff_read_truncation_and_future_perturbation(
    build_environment, tmp_path, monkeypatch
):
    repo = build_environment
    new_days = tuple(pd.bdate_range("2025-12-01", periods=len(repo.dates)).date)
    mapping = dict(zip(repo.dates, new_days, strict=True))
    for dataset, frame in repo.frames.items():
        column = get_table_schema(dataset).date_index_column
        frame[column] = frame[column].map(lambda day: mapping.get(day, day))
    for frame in repo.observations.values():
        frame["partition_date"] = frame.partition_date.map(mapping)
    repo.dates = new_days
    from test_surge_v2_inputs import _REAL_MONTH_BOUNDS

    def months(start, end):
        return _REAL_MONTH_BOUNDS(date(2025, 12, 1), min(end, date(2026, 3, 31)))

    monkeypatch.setattr(audit, "_month_bounds", months)
    monkeypatch.setattr(build, "_month_bounds", months)
    audited(repo, tmp_path)
    daily = repo.frames["raw.stock_daily"]
    daily.loc[daily.trade_date.gt(date(2026, 3, 10)), "close"] = 999
    repo.calls.clear()
    result = build.build_surge_v2_dataset(repo, "test", project_root=tmp_path)
    assert all(end <= date(2026, 3, 10) for _, _, end in repo.calls)
    features = pd.read_csv(result.output_dir / "months/2026-03/features.csv.gz")
    assert features.signal_date.max() == "2026-03-10"
    events = pd.read_csv(result.output_dir / "months/2026-03/events.csv.gz")
    assert not events.empty
    assert events.net_return.isna().all()


@pytest.mark.parametrize(
    "error,code",
    [
        (ValueError("private-token"), 1),
        (SurgeV2IdentityError("private-token"), 2),
        (KeyboardInterrupt(), 130),
    ],
)
def test_build_cli_exit_cleanup_and_redaction(cli_environment, tmp_path, monkeypatch, error, code):
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(cli_environment, "build_surge_v2_dataset", fail)
    path = tmp_path / "outputs/surge_peer_v2/cli/logs/build.log"
    args = [
        "research",
        "surge-v2",
        "build",
        "--research-id",
        "cli",
        "--log-file",
        str(path),
        "--no-progress",
    ]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == code
    assert "private-token" not in result.output + path.read_text()
    path.rename(path.with_suffix(".closed"))


def test_build_cli_success_progress_equivalence_and_path_conflicts(
    build_environment, cli_environment, tmp_path, monkeypatch
):
    monkeypatch.setattr(cli_environment, "DuckDBRepository", lambda storage: build_environment)
    for research_id, switch in [("on", []), ("off", ["--no-progress"])]:
        audited(build_environment, tmp_path, research_id)
        args = [
            "research",
            "surge-v2",
            "build",
            "--research-id",
            research_id,
            "--log-file",
            str(tmp_path / f"outputs/surge_peer_v2/{research_id}/logs/build.log"),
            *switch,
        ]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
        assert "research_verdict=pending" in result.output
        assert CliRunner().invoke(app, args).exit_code == 2
    root = tmp_path / "outputs/surge_peer_v2"
    assert (root / "on/build/months/2016-04/events.csv.gz").read_bytes() == (
        root / "off/build/months/2016-04/events.csv.gz"
    ).read_bytes()
    invalid = [
        "research",
        "surge-v2",
        "build",
        "--research-id",
        "../escape",
        "--log-file",
        str(tmp_path / "escape.log"),
    ]
    assert CliRunner().invoke(app, invalid).exit_code == 2


def test_new_build_code_does_not_require_repeating_historical_audit(
    build_environment, tmp_path, monkeypatch
):
    audited(build_environment, tmp_path)
    monkeypatch.setattr(audit, "_code_identity", lambda: {"new-stage": "different"})
    result = build.build_surge_v2_dataset(build_environment, "test", project_root=tmp_path)
    assert result.execution_status == "completed"


def test_half_block_is_not_counted_and_source_mutation_stops_publication(
    build_environment, tmp_path, monkeypatch
):
    audited(build_environment, tmp_path)
    original = build._csv

    def interrupt(path, frame):
        if path.name == "candidates.csv.gz":
            path.write_bytes(b"partial")
            raise KeyboardInterrupt
        original(path, frame)

    monkeypatch.setattr(build, "_csv", interrupt)
    with pytest.raises(KeyboardInterrupt):
        build.build_surge_v2_dataset(build_environment, "test", project_root=tmp_path)
    run = tmp_path / "outputs/surge_peer_v2/test"
    checkpoint = json.loads((run / ".work/build/checkpoint.json").read_text())
    assert checkpoint["blocks"] == {}
    assert not (run / "build/manifest.json").exists()
    monkeypatch.setattr(build, "_csv", original)

    def mutate(update):
        if update.stage == "features" and update.completed == 4:
            build_environment.frames["raw.stock_daily"].loc[0, "amount"] += 1

    with pytest.raises(SurgeV2IdentityError, match="source"):
        build.build_surge_v2_dataset(
            build_environment, "test", project_root=tmp_path, resume=True, progress=mutate
        )
    assert not (run / "build/manifest.json").exists()
