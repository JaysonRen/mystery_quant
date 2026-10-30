"""Offline runtime migration, bounded caches and exit semantics; no local research mutation."""

from copy import deepcopy
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import typer
from test_capital_growth import CODE, FakeGrowthRepository
from test_capital_growth_research import NumericalTrainingData
from typer.testing import CliRunner

from mystery_quant.cli import capital_growth_workflows as cli
from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.dataset.capital_growth_artifacts import (
    file_hash,
    read_json,
    seal,
    verify,
    write_csv,
    write_json,
)
from mystery_quant.model import capital_growth as models
from mystery_quant.research import capital_growth as workflow
from mystery_quant.research import capital_growth_compat as compat
from mystery_quant.research import capital_growth_runtime as resources
from mystery_quant.selection.capital_growth_contract import FEATURES, KEYS, GrowthError, digest
from mystery_quant.strategies.capital_growth import rank_candidates, reference_quantities


@pytest.mark.parametrize(
    "outcome,code",
    [
        ("completed", 0),
        ("paused", 75),
        ("interrupted", 130),
        ("failed", 1),
        (resources.GrowthPaused("rss"), 75),
        (KeyboardInterrupt(), 130),
        (GrowthError("identity"), 2),
        (RuntimeError("engineering"), 1),
        (typer.Exit(75), 75),
        (typer.Exit(0), 0),
    ],
)
def test_cli_exit_codes_never_misreport_controlled_exit(tmp_path, monkeypatch, outcome, code):
    monkeypatch.setattr(cli, "_paths", lambda: (tmp_path, tmp_path))
    app = typer.Typer()

    @app.command()
    def command():
        def action():
            if isinstance(outcome, BaseException):
                raise outcome
            return dict(execution_status=outcome, reason="rss", last_complete_day="2022-08-31")

        cli._invoke(action, tmp_path / "run.log")

    result = CliRunner().invoke(app)
    assert result.exit_code == code, result.output
    log = (tmp_path / "run.log").read_text("utf-8")
    assert ("engineering_failure" in log) == (type(outcome) is RuntimeError)
    assert "type=Exit" not in log
    if outcome == "paused":
        assert "reason=rss" in result.output and "last_complete_day=2022-08-31" in result.output


@pytest.mark.parametrize("reason", ["rss", "disk", "nightly_heavy_stop"])
def test_pause_records_specific_resource_and_model_boundary(tmp_path, monkeypatch, reason):
    settings = CapitalGrowthSettings(pause_rss_bytes=100, pause_disk_free_bytes=100)
    monkeypatch.setattr(resources, "tree_rss", lambda: 101 if reason == "rss" else 99)
    monkeypatch.setattr(
        resources.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(free=99 if reason == "disk" else 101),
    )
    if reason == "nightly_heavy_stop":
        pause = tmp_path / "pause"
        pause.touch()
        monkeypatch.setenv("MQ_GROWTH_PAUSE_FILE", str(pause))
    runtime = resources.GrowthRuntime(tmp_path, settings)
    runtime.set_context(
        month="2022-09",
        model_recipe="lgbm_h10",
        model_head="quantile",
        last_complete_day="2022-08-31",
    )
    with pytest.raises(resources.GrowthPaused, match=reason), runtime.phase("fit"):
        runtime.check()
    status = runtime.result("paused", reason)
    assert status["reason"] == reason and status["last_complete_day"] == "2022-08-31"
    assert status["model_head"] == "quantile"
    assert read_json(tmp_path / "performance.json")["timings"]["fit"]["calls"] == 1
    assert CapitalGrowthSettings().pause_rss_bytes == 6 * 1024**3
    assert CapitalGrowthSettings().training_cache_bytes == 1024**3


def _training_blocks(root):
    calendar = tuple(pd.bdate_range("2016-01-04", periods=1050).date)
    data = NumericalTrainingData(calendar)
    frames = [next(data.frames(calendar[:1005], h, calendar[-1])) for h in (5, 10, 20)]
    features = frames[0][[*KEYS, *FEATURES]]
    quality = features[list(KEYS)].copy()
    quality["eligible"] = ~((quality.ts_code == "600002.SH") & (quality.index % 7 == 0))
    labels = pd.concat(
        [
            frame[[*KEYS, "price_return", "label_known_date"]].assign(horizon=h)
            for frame, h in zip(frames, (5, 10, 20), strict=True)
        ],
        ignore_index=True,
    )
    for month, selected in features.groupby(
        features.signal_date.map(lambda d: d.strftime("%Y-%m"))
    ):
        directory = root / month / "input"
        days = selected.signal_date.unique()
        write_csv(directory / "features.csv.gz", selected)
        write_csv(directory / "quality.csv.gz", quality.loc[quality.signal_date.isin(days)])
        write_csv(directory / "labels.csv.gz", labels.loc[labels.signal_date.isin(days)])
        seal(directory)
    return calendar


@pytest.mark.parametrize("recipe", ["trend_h5", "ridge_h10", "lgbm_h20"])
def test_numeric_cache_preserves_features_labels_models_and_predictions(tmp_path, recipe):
    calendar = _training_blocks(tmp_path / "blocks")
    plain = models.GrowthTrainingData(tmp_path / "blocks", cache_bytes=0)
    cached = models.GrowthTrainingData(tmp_path / "blocks", cache_root=tmp_path / "cache")
    try:
        for h in (5, 10, 20):
            left = list(plain.frames(calendar[800:950], h, calendar[940]))
            right = list(cached.frames(calendar[800:950], h, calendar[940]))
            for a, b in zip(left, right, strict=True):
                pd.testing.assert_frame_equal(a, b, check_dtype=False)
        a = models.fit_month(plain, calendar, calendar[1000], recipe, tmp_path / "old", "same")
        b = models.fit_month(cached, calendar, calendar[1000], recipe, tmp_path / "new", "same")
        assert a.model_id == b.model_id
        assert a.preprocessing == b.preprocessing and a.coefficients == b.coefficients
        samples = next(plain.frames((calendar[1001],), 5, calendar[-1]))[[*KEYS, *FEATURES]]
        pd.testing.assert_frame_equal(
            a.predict(samples), b.predict(samples), rtol=1e-12, atol=1e-12
        )
    finally:
        cached.close()


def test_numeric_cache_eviction_corruption_and_source_invalidation(tmp_path):
    calendar = _training_blocks(tmp_path / "blocks")
    counts = {}
    cached = models.GrowthTrainingData(
        tmp_path / "blocks", cache_root=tmp_path / "cache", cache_bytes=40_000
    )
    cached.cache.count = lambda name, n: counts.update({name: counts.get(name, 0) + n})
    try:
        for month in ("2016-01", "2016-02", "2016-03"):
            days = tuple(d for d in calendar if d.strftime("%Y-%m") == month)
            list(cached.frames(days, 5, calendar[-1]))
            assert cached.cache.bytes <= 40_000
            assert (
                sum(p.stat().st_size for p in (tmp_path / "cache").rglob("*") if p.is_file())
                <= 40_000
            )
        assert counts["cache_disk_evictions"] > 0
        days = tuple(d for d in calendar if d.strftime("%Y-%m") == "2016-03")
        cached.close()
        path = tmp_path / "cache/2016-03/features.npy"
        path.write_bytes(b"damaged")
        list(cached.frames(days, 5, calendar[-1]))
        assert counts["cache_builds"] == 4
        cached.close()
        source = tmp_path / "blocks/2016-03/input/features.csv.gz"
        original = source.read_bytes()
        source.write_bytes(b"damaged authority")
        with pytest.raises(GrowthError):
            list(cached.frames(days, 5, calendar[-1]))
        source.write_bytes(original)
        verify(source.parent)
        np.save(path, np.zeros((1, 48), dtype="float32"), allow_pickle=False)
        seal(path.parent)
        list(cached.frames(days, 5, calendar[-1]))
        assert counts["cache_builds"] == 5
    finally:
        cached.close()


def test_reference_quantities_cannot_cross_nav_scenario_or_quote_identity():
    frame = pd.DataFrame(
        dict(
            ts_code=["688001.SH", "600001.SH"],
            close=[10.02, 11.11],
            atr20_ratio=[0.02, 0.04],
            eligible=[True, True],
            expected_return=[0.1, 0.05],
            q10_return=[-0.1, -0.02],
        )
    )
    day = date(2022, 4, 28)
    reference = reference_quantities(frame, 5_000_000, day, "base")
    pd.testing.assert_frame_equal(
        rank_candidates(frame, 5_000_000, day, "base"),
        rank_candidates(frame, 5_000_000, day, "base", reference=reference),
    )
    for nav, scenario, quotes in (
        (10_000_000, "base", frame),
        (5_000_000, "impact25", frame),
        (5_000_000, "base", frame.assign(close=[10.03, 11.11])),
    ):
        with pytest.raises(ValueError):
            rank_candidates(quotes, nav, day, scenario, reference=reference)


def test_zero_eligible_cache_and_oversized_month_do_not_retain_files(tmp_path):
    directory = tmp_path / "blocks/2020-01/input"
    features = pd.DataFrame(
        [dict(signal_date=date(2020, 1, 2), ts_code=CODE, **dict.fromkeys(FEATURES, 0.0))]
    )
    write_csv(directory / "features.csv.gz", features)
    write_csv(directory / "quality.csv.gz", features[list(KEYS)].assign(eligible=False))
    write_csv(
        directory / "labels.csv.gz",
        pd.DataFrame(columns=[*KEYS, "horizon", "price_return", "label_known_date"]),
    )
    seal(directory)
    cached = models.GrowthTrainingData(
        tmp_path / "blocks", cache_root=tmp_path / "cache", cache_bytes=1
    )
    try:
        frames = list(cached.frames((date(2020, 1, 2),), 5, date(2020, 2, 1)))
        assert frames[0].empty and cached.cache.bytes == 0
        assert not list((tmp_path / "cache").iterdir())
    finally:
        cached.close()


def test_interrupted_numeric_cache_build_restarts_without_partial_files(tmp_path):
    calendar = _training_blocks(tmp_path / "blocks")

    def check():
        if list((tmp_path / "cache").glob(".building-*/features.npy")):
            raise resources.GrowthPaused("injected cache interruption")

    cached = models.GrowthTrainingData(tmp_path / "blocks", cache_root=tmp_path / "cache")
    cached.cache.check = check
    days = calendar[:10]
    with pytest.raises(resources.GrowthPaused):
        list(cached.frames(days, 5, calendar[-1]))
    assert not list((tmp_path / "cache").iterdir())
    cached.cache.check = lambda: None
    try:
        assert sum(len(f) for f in cached.frames(days, 5, calendar[-1])) > 0
    finally:
        cached.close()


def test_registered_study_cli_forwards_explicit_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_paths", lambda: (tmp_path, tmp_path))
    monkeypatch.setattr(cli, "_repository", lambda: object())
    captured = {}

    def study(*args, **kwargs):
        captured.update(kwargs)
        return {"execution_status": "completed"}

    monkeypatch.setattr(cli, "run_study", study)
    app, research = typer.Typer(), typer.Typer()
    app.add_typer(research, name="research")
    cli.register_capital_growth_commands(app, research)
    result = CliRunner().invoke(
        app,
        [
            "research",
            "capital-growth",
            "study",
            "--research-id",
            "offline",
            "--resume",
            "--upgrade-runtime",
        ],
    )
    assert result.exit_code == 0, result.output
    assert captured["resume"] and captured["upgrade_runtime"]


def test_unknown_legacy_and_upgrade_without_resume_are_rejected(tmp_path):
    identity = {
        "code": {"src/synthetic.py": "unknown"},
        "stage": "compare",
        "contract": {},
        "calendar": [],
        "parent": None,
    }
    write_json(tmp_path / "identity.json", identity)
    with pytest.raises(GrowthError):
        compat.runtime_identity(tmp_path, identity, False, True)
    with pytest.raises(GrowthError, match="not compatible"):
        compat.runtime_identity(
            tmp_path, {**identity, "code": {"src/synthetic.py": "new"}}, True, True
        )


def test_upgrade_reuses_sealed_models_and_days_then_normal_resume_and_review(tmp_path, monkeypatch):
    repo = FakeGrowthRepository(count=1047, start="2016-01-04", codes=(CODE,))
    project, output = Path(__file__).resolve().parents[1], tmp_path / "outputs"
    old_code = {**workflow.computation_identity(project), "src/synthetic_epoch.py": "old"}
    new_code = {**old_code, "src/synthetic_epoch.py": "new"}
    monkeypatch.setattr(compat, "LEGACY_CODE_DIGEST", digest(old_code))
    monkeypatch.setattr(compat, "LEGACY_MODEL_IMPLEMENTATION", "legacy-test")
    monkeypatch.setattr(models, "LEGACY_MODEL_IMPLEMENTATION", "legacy-test")
    monkeypatch.setattr(workflow, "computation_identity", lambda project: old_code)
    implementation = models.implementation_identity
    monkeypatch.setattr(models, "implementation_identity", lambda: "legacy-test")
    fit = workflow.fit_month
    fitted = []

    def fit_rules(data, calendar, first, recipe, directory, identity):
        if recipe.startswith(("ridge", "lgbm")):
            raise models.GrowthFitUnavailable("synthetic numeric fold unavailable")
        fitted.append(recipe)
        return fit(data, calendar, first, recipe, directory, identity)

    monkeypatch.setattr(workflow, "fit_month", fit_rules)
    original_seal = workflow.seal
    pause_count = 0

    def pause_at_complete_day(directory):
        nonlocal pause_count
        original_seal(directory)
        if directory.parent.name == "days" and pause_count < 2:
            pause_count += 1
            raise resources.GrowthPaused("injected")

    monkeypatch.setattr(workflow, "seal", pause_at_complete_day)
    assert (
        workflow.run_study(repo, project, output, "upgrade", progress=False)["execution_status"]
        == "paused"
    )
    root = output / "research/upgrade/.work/compare"
    first_day = sorted((root / "days").iterdir())[0]
    originals = {
        p: file_hash(p)
        for p in [
            root / "identity.json",
            first_day / "payload.json",
            *(root / "models").glob("*/*/manifest.json"),
        ]
    }
    initial_fits = list(fitted)
    monkeypatch.setattr(workflow, "computation_identity", lambda project: new_code)
    monkeypatch.setattr(models, "implementation_identity", implementation)
    with pytest.raises(GrowthError, match="explicit"):
        workflow.run_study(repo, project, output, "upgrade", resume=True, progress=False)
    result = workflow.run_study(
        repo, project, output, "upgrade", resume=True, upgrade_runtime=True, progress=False
    )
    assert result["execution_status"] == "paused"
    assert all(file_hash(p) == sha for p, sha in originals.items())
    assert fitted == initial_fits
    record = read_json(root / "runtime-upgrade.json")
    assert record["last_complete_day"] == first_day.name and len(record["retained_models"]) == 6
    result = workflow.run_study(repo, project, output, "upgrade", resume=True, progress=False)
    assert result["execution_status"] == "completed"
    assert workflow.review_study(project, output, "upgrade", "compare")["passed"]
    formal = output / "research/upgrade/compare"
    current = {**read_json(formal / "identity.json"), "code": new_code}
    bad = deepcopy(current)
    bad["calendar"] = []
    with pytest.raises(GrowthError):
        compat.runtime_identity(formal, bad, True, True)
    bad = deepcopy(current)
    bad["code"]["dependency:numpy"] = "wrong"
    with pytest.raises(GrowthError, match="dependency"):
        compat.runtime_identity(formal, bad, True, True)
    record["prefix_last_payload_sha256"] = "wrong"
    write_json(formal / "runtime-upgrade.json", record)
    with pytest.raises(GrowthError, match="record"):
        compat.runtime_identity(formal, current, True, False)
