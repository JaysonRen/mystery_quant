"""Offline reconciliation tests using saved-artifact shaped synthetic inputs."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.research import surge_reporting
from mystery_quant.research.surge_diagnostics import (
    _labels,
    _paired,
    _ranked,
    _selection,
    _status,
    _summary,
    build_surge_diagnostics,
)
from mystery_quant.research.surge_reporting import build_surge_report
from mystery_quant.utils.progress import ProgressUpdate

OUTCOMES = (
    "resolved",
    "not_bought",
    "insufficient_lot_budget",
    "entry_unknown",
    "exit_unknown",
    "exit_blocked",
    "pending",
    "right_censored",
    "corporate_action_unknown",
    "label_missing",
    "unpaired_resolved",
    "other_status",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _saved(frame: pd.DataFrame, root: Path, relative: str) -> dict[str, object]:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(
        path,
        index=False,
        compression={"method": "gzip", "mtime": 0} if path.suffix == ".gz" else None,
    )
    return {"bytes": path.stat().st_size, "sha256": _sha(path), "rows": len(frame)}


def _run(tmp_path: Path, *, resolved: bool = True) -> Path:
    run = tmp_path / "saved-run"
    original = run / "original"
    revision = run / "revision"
    original.mkdir(parents=True)
    revision.mkdir()
    scripts = {}
    for name, prefix, records in (
        (
            "rule-probe",
            "total_summary",
            [
                {
                    "recipe": recipe,
                    "rank": rank,
                    "signals": 1,
                    "resolved": 1,
                    "mean_net_stress25_bps": -150.0,
                }
                for recipe in ("shape_only", "peer_diffusion")
                for rank in ("all", "top1")
            ],
        ),
        (
            "model-probe",
            "learning_test",
            [
                {
                    "recipe": recipe,
                    "top": top,
                    "policy": policy,
                    "signals": 1,
                    "resolved": 1,
                    "mean_net_stress25_bps": -120.0,
                }
                for recipe in ("own_and_market", "own_market_and_peers")
                for top in (1, 5)
                for policy in ("ungated_ranking", "calibrated_positive")
            ],
        ),
    ):
        path = original / f"{name}.log"
        path.write_text(
            "".join(f"{prefix} {json.dumps(record)}\n" for record in records), encoding="utf-8"
        )
        scripts[name] = {
            "exit_code": 0,
            "log_bytes": path.stat().st_size,
            "log_sha256": _sha(path),
        }
    original_manifest = {
        "mode": "original",
        "execution_status": "completed",
        "database_sha256": "synthetic-database",
        "continue_full_build": False,
        "recommendation_ready": False,
        "scripts": scripts,
    }
    (original / "manifest.json").write_text(json.dumps(original_manifest), encoding="utf-8")

    rule_events = pd.DataFrame(
        [
            {
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ" if recipe == "shape_only" else "300001.SZ",
                "recipe": recipe,
                "rank": 1,
                "cost_scenario": scenario,
                "outcome": "resolved" if recipe == "shape_only" else "exit_unknown",
                "net_return": -0.02 if recipe == "shape_only" else None,
            }
            for recipe in ("shape_only", "peer_diffusion")
            for scenario in ("10bp", "25bp")
        ]
    )
    monthly = []
    for recipe in ("shape_only", "peer_diffusion"):
        for rank_group in ("Top1", "Top5"):
            for scenario in ("10bp", "25bp"):
                counts = {f"{name}_count": 0 for name in OUTCOMES}
                counts[f"{'resolved' if recipe == 'shape_only' else 'exit_unknown'}_count"] = 1
                monthly.append(
                    {
                        "recipe": recipe,
                        "rank_group": rank_group,
                        "cost_scenario": scenario,
                        "signals": 1,
                        "mean_net_return": -0.02 if recipe == "shape_only" else None,
                        **counts,
                    }
                )
    predictions = pd.DataFrame(
        [
            {
                "recipe": recipe,
                "split": "test",
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ",
                "rank": 1,
                "positive_selected": True,
            }
            for recipe in ("own_and_market", "own_market_and_peers")
        ]
    )
    model_events = pd.DataFrame(
        [
            {
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ",
                "cost_scenario": "25bp",
                "exit_status": "resolved_proxy" if resolved else "exit_unknown",
                "net_return": -0.01 if resolved else None,
            }
        ]
    )
    model_evaluation = pd.DataFrame(
        [
            {
                "recipe": recipe,
                "rank_group": rank_group,
                "policy": policy,
                "signals": 1,
                "resolved_count": int(resolved),
                "unresolved_count": int(not resolved),
                "mean_net_return": -0.01 if resolved else None,
            }
            for recipe in ("own_and_market", "own_market_and_peers")
            for rank_group in ("Top1", "Top5")
            for policy in ("ungated_ranking", "calibrated_positive")
        ]
    )
    files = {}
    base = "months/2024-01"
    for relative, frame in (
        (f"{base}/rule_events.csv.gz", rule_events),
        (f"{base}/rule_metrics.csv.gz", pd.DataFrame(monthly)),
        (
            f"{base}/contract/input_status.csv",
            pd.DataFrame(
                [
                    {"signal_date": "2024-01-02", "ts_code": "000001.SZ", "input_status": "valid"},
                    {
                        "signal_date": "2024-01-02",
                        "ts_code": "300001.SZ",
                        "input_status": "invalid",
                    },
                ]
            ),
        ),
        ("predictions.csv.gz", predictions),
        ("model_events.csv.gz", model_events),
        ("model_evaluation.csv.gz", model_evaluation),
    ):
        files[relative.replace("/", "\\")] = _saved(frame, revision, relative)
    calibration = revision / "calibration.json"
    calibration.write_text(
        json.dumps(
            {
                "recipes": [
                    {"recipe": recipe, "status": "calibrated"}
                    for recipe in ("own_and_market", "own_market_and_peers")
                ]
            }
        ),
        encoding="utf-8",
    )
    files["calibration.json"] = {"bytes": calibration.stat().st_size, "sha256": _sha(calibration)}
    revision_manifest = {
        "mode": "revision",
        "execution_status": "completed",
        "calculation_revision": "calculation_revision",
        "database_sha256": "synthetic-database",
        "continue_full_build": False,
        "recommendation_ready": False,
        "months": {"2024-01": {}},
        "files": files,
    }
    (revision / "manifest.json").write_text(json.dumps(revision_manifest), encoding="utf-8")
    return run


def test_report_reconciles_saved_rows_and_preserves_stop(tmp_path: Path) -> None:
    run = _run(tmp_path)
    output = build_surge_report(run)
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["input_status_counts"] == {"invalid": 1, "valid": 1}
    assert metrics["continue_full_build"] is False
    assert metrics["recommendation_ready"] is False
    assert metrics["correction_diff_status"] == "unavailable_original_event_rows_not_saved"
    assert len(metrics["aggregate_comparison"]) == 12
    assert not (output / "correction_diff.csv.gz").exists()
    assert (output / "audit.md").is_file()
    assert "`input_status` 已接入任务 3" in (output / "audit.md").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError, match="already exists"):
        build_surge_report(run)


def test_report_rejects_changed_source_without_output(tmp_path: Path) -> None:
    run = _run(tmp_path)
    with (run / "revision" / "months" / "2024-01" / "rule_metrics.csv.gz").open("ab") as file:
        file.write(b"changed")
    with pytest.raises(ValueError, match="different size"):
        build_surge_report(run)
    assert not (run / "report").exists()


def test_report_keeps_zero_resolved_mean_null(tmp_path: Path) -> None:
    run = _run(tmp_path, resolved=False)
    output = build_surge_report(run)
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    row = next(
        item
        for item in metrics["model"]
        if item["board"] is None
        and item["rank_group"] == "Top1"
        and item["recipe"] == "own_and_market"
        and item["policy"] == "ungated_ranking"
    )
    assert row["signals"] == 1
    assert row["resolved_count"] == 0
    assert row["status_counts"] == {"exit_unknown": 1}
    assert row["mean_net_return"] is None


def test_report_rejects_incomplete_original_summary(tmp_path: Path) -> None:
    run = _run(tmp_path)
    log = run / "original" / "model-probe.log"
    log.write_text(
        "".join(log.read_text(encoding="utf-8").splitlines(keepends=True)[:-1]), encoding="utf-8"
    )
    manifest_path = run / "original" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["scripts"]["model-probe"]["log_bytes"] = log.stat().st_size
    manifest["scripts"]["model-probe"]["log_sha256"] = _sha(log)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="model summaries are incomplete"):
        build_surge_report(run)
    assert not (run / "report").exists()


def test_report_rejects_noncontiguous_frozen_rank(tmp_path: Path) -> None:
    run = _run(tmp_path)
    relative = "predictions.csv.gz"
    path = run / "revision" / relative
    predictions = pd.read_csv(path, dtype={"ts_code": str})
    predictions.loc[0, "rank"] = 2
    record = _saved(predictions, run / "revision", relative)
    manifest_path = run / "revision" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][relative] = record
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="ranks are not contiguous"):
        build_surge_report(run)
    assert not (run / "report").exists()


def _diagnostic_run(tmp_path: Path) -> Path:
    run = _run(tmp_path)
    revision = run / "revision"
    manifest_path = revision / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    base = "months/2024-01"
    rule_path = revision / base / "rule_events.csv.gz"
    rules = pd.read_csv(rule_path, dtype={"ts_code": str})
    rules["entry_status"] = "bought_proxy"
    rules["exit_status"] = rules["outcome"].map(
        {"resolved": "resolved_proxy", "exit_unknown": "exit_unknown"}
    )
    rules["quantity"] = 100
    rules["exit_date"] = "2024-01-04"
    rules["exit_reason"] = "target_touch"
    rules["pattern_tag"] = "box"
    rules["entry_day_target_touch"] = True
    rules["sellable_window_target_touch"] = None
    rules["target_before_stop_proxy"] = None
    rules["next_day_close_limit"] = False
    rules["intraday_order_ambiguous"] = False
    rules["calculation_revision"] = "calculation_revision"
    manifest["files"][f"{base}/rule_events.csv.gz"] = _saved(
        rules, revision, f"{base}/rule_events.csv.gz"
    )
    candidates = rules.drop_duplicates(["recipe", "signal_date", "ts_code"])[
        ["recipe", "signal_date", "ts_code", "rank", "calculation_revision"]
    ]
    manifest["files"][f"{base}/rule_candidates.csv.gz"] = _saved(
        candidates, revision, f"{base}/rule_candidates.csv.gz"
    )
    manifest["files"][f"{base}/rule_funnel.csv.gz"] = _saved(
        pd.DataFrame(
            [{"signal_date": "2024-01-02", "calculation_revision": "calculation_revision"}]
        ),
        revision,
        f"{base}/rule_funnel.csv.gz",
    )
    metrics_path = revision / base / "rule_metrics.csv.gz"
    monthly = pd.read_csv(metrics_path)
    monthly["calculation_revision"] = "calculation_revision"
    manifest["files"][f"{base}/rule_metrics.csv.gz"] = _saved(
        monthly, revision, f"{base}/rule_metrics.csv.gz"
    )
    predictions_path = revision / "predictions.csv.gz"
    predictions = pd.read_csv(predictions_path, dtype={"ts_code": str})
    predictions["raw_prediction"] = 0.0
    predictions["calibration_delta"] = 0.02
    predictions["score"] = 0.02
    calibration_predictions = predictions.copy()
    calibration_predictions["split"] = "calibration"
    calibration_predictions["signal_date"] = "2023-11-01"
    predictions = pd.concat([calibration_predictions, predictions], ignore_index=True)
    manifest["files"]["predictions.csv.gz"] = _saved(predictions, revision, "predictions.csv.gz")
    events = pd.read_csv(revision / "model_events.csv.gz", dtype={"ts_code": str})
    events["entry_status"] = "bought_proxy"
    events["quantity"] = 100
    events["exit_date"] = "2024-01-04"
    events["exit_reason"] = "stop_touch"
    events["entry_day_target_touch"] = False
    events["sellable_window_target_touch"] = None
    events["target_before_stop_proxy"] = False
    events["next_day_close_limit"] = None
    events["intraday_order_ambiguous"] = False
    events["calculation_revision"] = "calculation_revision"
    calibration_events = events.copy()
    calibration_events["signal_date"] = "2023-11-01"
    calibration_events["exit_date"] = "2023-11-03"
    calibration_events["net_return"] = 0.02
    low = pd.concat([events, calibration_events], ignore_index=True)
    low["cost_scenario"] = "10bp"
    events = pd.concat([events, calibration_events, low], ignore_index=True)
    manifest["files"]["model_events.csv.gz"] = _saved(events, revision, "model_events.csv.gz")
    calibration_path = revision / "calibration.json"
    calibration = json.loads(calibration_path.read_text(encoding="utf-8"))
    for record in calibration["recipes"]:
        record.update(
            calculation_revision="calculation_revision",
            calibration_delta=0.02,
            calibration_resolved_top5=1,
        )
    calibration_path.write_text(json.dumps(calibration), encoding="utf-8")
    manifest["files"]["calibration.json"] = {
        "bytes": calibration_path.stat().st_size,
        "sha256": _sha(calibration_path),
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    build_surge_report(run)
    return run


def test_diagnostics_reconcile_saved_run_and_reject_overwrite(tmp_path: Path) -> None:
    run = _diagnostic_run(tmp_path)
    output = build_surge_diagnostics(run, "diagnostic-one")
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["calibration_delta_verified"] is True
    assert metrics["continue_full_build"] is False
    assert metrics["recommendation_ready"] is False
    states = pd.read_csv(output / "execution_status.csv")
    assert len(states) == 40
    assert states.loc[states["resolved_count"].eq(0), "mean_net_return"].isna().all()
    assert states["not_bought_count"].eq(0).all()
    assert states["intraday_order_ambiguous_count"].eq(0).all()
    assert pd.read_csv(output / "concentration.csv")["study"].eq("rule").any()
    assert (output / "same_day_ablation.csv").exists()
    assert (output / "manifest.json").exists()
    with pytest.raises(FileExistsError, match="already exist"):
        build_surge_diagnostics(run, "diagnostic-one")


def test_diagnostic_cost_pair_keeps_unmatched_resolved_and_null_mean() -> None:
    frame = pd.DataFrame(
        [
            {
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ",
                "cost_scenario": "10bp",
                "status": "resolved",
                "net_return": 0.01,
                "quantity": 100,
                "exit_date": "2024-01-04",
                "exit_reason": "target_touch",
            },
            {
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ",
                "cost_scenario": "25bp",
                "status": "exit_unknown",
                "net_return": None,
                "quantity": 100,
                "exit_date": None,
                "exit_reason": "exit_bar_missing",
            },
        ]
    )
    row = _paired(frame, {}, ["signal_date", "ts_code"])
    assert row["common_resolved"] == 0
    assert row["only_10bp"] == 1
    assert row["mean_net_difference_25_minus_10"] is None


def test_diagnostic_unknown_labels_and_duplicate_rank() -> None:
    labels = _labels(
        pd.DataFrame(
            {
                name: [True, False, None]
                for name in (
                    "entry_day_target_touch",
                    "sellable_window_target_touch",
                    "target_before_stop_proxy",
                    "next_day_close_limit",
                )
            }
        ),
        {},
    )
    assert all(row["valid"] == 2 and row["unknown"] == 1 for row in labels)
    frame = pd.DataFrame(
        [
            {
                "recipe": "shape_only",
                "signal_date": "2024-01-02",
                "ts_code": "000001.SZ",
                "rank": 1,
            },
            {
                "recipe": "shape_only",
                "signal_date": "2024-01-02",
                "ts_code": "000002.SZ",
                "rank": 1,
            },
        ]
    )
    with pytest.raises(ValueError, match="duplicate"):
        _ranked(frame, ["recipe", "signal_date"], "rule")


def test_diagnostic_empty_and_missing_event_keep_unknown() -> None:
    columns = [
        "signal_date",
        "status",
        "net_return",
        "intraday_order_ambiguous",
        *(
            "entry_day_target_touch",
            "sellable_window_target_touch",
            "target_before_stop_proxy",
            "next_day_close_limit",
        ),
    ]
    empty = pd.DataFrame(columns=columns)
    assert _summary(empty, {})["mean_net_return"] is None
    assert _summary(empty, {})["resolved_count"] == 0
    assert all(row["valid"] == 0 for row in _labels(empty, {}))
    missing = pd.DataFrame(
        [
            {
                **dict.fromkeys(columns),
                "signal_date": "2024-01-02",
                "entry_status": None,
                "exit_status": None,
            }
        ]
    )
    missing["status"] = _status(missing)
    assert missing.loc[0, "status"] == "label_missing"
    assert _summary(missing, {})["label_missing_count"] == 1
    assert all(row["unknown"] == 1 and row["valid"] == 0 for row in _labels(missing, {}))


def test_diagnostic_positive_gate_does_not_backfill_rank() -> None:
    frame = pd.DataFrame(
        [
            {"rank": 1, "positive_selected": False, "ts_code": "000001.SZ"},
            {"rank": 2, "positive_selected": True, "ts_code": "000002.SZ"},
        ]
    )
    assert _selection(frame, "Top1", "calibrated_positive").empty


def test_diagnostic_rejects_duplicate_event_before_publish(tmp_path: Path) -> None:
    run = _diagnostic_run(tmp_path)
    revision = run / "revision"
    relative = "months/2024-01/rule_events.csv.gz"
    events = pd.read_csv(revision / relative, dtype={"ts_code": str})
    record = _saved(pd.concat([events, events.iloc[:1]], ignore_index=True), revision, relative)
    manifest_path = revision / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][relative] = record
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    report_path = run / "report" / "manifest.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["source_manifests"]["revision"] = _sha(manifest_path)
    report_path.write_text(json.dumps(report), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate surge rule event"):
        build_surge_diagnostics(run, "duplicate-event")
    assert not (run.parent / "diagnostics" / "duplicate-event").exists()


@pytest.mark.parametrize("diagnostic", [False, True])
def test_monitoring_preserves_results_and_completes_stages(
    tmp_path: Path, diagnostic: bool
) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    updates: list[ProgressUpdate] = []
    if diagnostic:
        plain = build_surge_diagnostics(_diagnostic_run(first), "plain")
        watched = build_surge_diagnostics(
            _diagnostic_run(second), "watched", progress=updates.append
        )
        plain_metrics = json.loads((plain / "metrics.json").read_text(encoding="utf-8"))
        watched_metrics = json.loads((watched / "metrics.json").read_text(encoding="utf-8"))
        plain_metrics.pop("run_id")
        watched_metrics.pop("run_id")
        assert plain_metrics == watched_metrics
        for path in plain.glob("*.csv"):
            assert path.read_bytes() == (watched / path.name).read_bytes()
    else:
        plain = build_surge_report(_run(first))
        watched = build_surge_report(_run(second), progress=updates.append)
        assert (plain / "metrics.json").read_bytes() == (watched / "metrics.json").read_bytes()
    assert {update.stage for update in updates} == {
        "source",
        "months",
        "model",
        "summary",
        "publish",
    }
    for stage in {update.stage for update in updates}:
        counts = [update.completed for update in updates if update.stage == stage]
        assert counts == sorted(counts)
        assert counts[0] == 0
        last = next(update for update in reversed(updates) if update.stage == stage)
        assert last.completed == last.total


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
@pytest.mark.parametrize("diagnostic", [False, True])
def test_write_failure_does_not_publish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: type[BaseException],
    diagnostic: bool,
) -> None:
    run = _diagnostic_run(tmp_path) if diagnostic else _run(tmp_path)
    destination = run.parent / "diagnostics" / "failed" if diagnostic else run / "report"
    original = Path.write_text
    updates: list[ProgressUpdate] = []

    def fail_audit(path: Path, data: str, *args: object, **kwargs: object) -> int:
        if path.name == "audit.md":
            raise failure("synthetic write failure")
        return original(path, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_audit)
    with pytest.raises(failure, match="synthetic"):
        if diagnostic:
            build_surge_diagnostics(run, "failed", progress=updates.append)
        else:
            build_surge_report(run, progress=updates.append)
    assert not destination.exists()
    assert not list(destination.parent.glob(".surge-*"))
    assert not any(update.stage == "publish" and update.completed == 1 for update in updates)


@pytest.mark.parametrize("failure", [None, ValueError, KeyboardInterrupt])
def test_cli_logging_and_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: type[BaseException] | None
) -> None:
    from mystery_quant import config
    from mystery_quant.cli import presentation

    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    log_file = tmp_path / "outputs" / "logs" / "test.log"
    monkeypatch.setattr(
        sys, "argv", ["surge", "--run-dir", "synthetic-run", "--log-file", str(log_file)]
    )
    closed: list[bool] = []

    class Reporter:
        def __call__(self, update: ProgressUpdate) -> None:
            pass

        def close(self) -> None:
            closed.append(True)

    def build(run_dir: Path, *, progress: object = None) -> Path:
        assert callable(progress)
        progress(ProgressUpdate("surge_reporting", "source", 0, 1, "items"))
        if failure is not None:
            raise failure("secret-test-marker")
        progress(ProgressUpdate("surge_reporting", "source", 1, 1, "items"))
        return run_dir / "report"

    monkeypatch.setattr(presentation, "WorkflowProgressReporter", Reporter)
    monkeypatch.setattr(surge_reporting, "build_surge_report", build)
    if failure is None:
        surge_reporting.main()
    else:
        with pytest.raises(SystemExit) as caught:
            surge_reporting.main()
        assert caught.value.code == (130 if failure is KeyboardInterrupt else 1)
    assert closed == [True]
    content = log_file.read_text(encoding="utf-8")
    assert "source" in content
    assert "secret-test-marker" not in content
    assert (
        "completed"
        if failure is None
        else "interrupted"
        if failure is KeyboardInterrupt
        else "failed"
    ) in content
    # Windows 下仍打开的日志不能删除，验证本次 sink 和流均已释放。
    log_file.unlink()


@pytest.mark.parametrize("outside", [False, True])
def test_cli_rejects_existing_or_outside_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside: bool
) -> None:
    from mystery_quant import config

    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    path = tmp_path / ("external.log" if outside else "outputs/existing.log")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("preserve", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["surge", "--run-dir", "unused", "--log-file", str(path)])
    with pytest.raises(SystemExit) as caught:
        surge_reporting.main()
    assert caught.value.code == 1
    assert path.read_text(encoding="utf-8") == "preserve"
