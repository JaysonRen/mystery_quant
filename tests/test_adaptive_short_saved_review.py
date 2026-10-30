"""Saved-event review catches corruption without requiring live source access."""

import json
from pathlib import Path

import pandas as pd
import pytest
from test_adaptive_short_events import DAYS, order
from test_adaptive_short_mechanism import event
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.research.adaptive_short_saved_review import read_json, run_saved_review
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError


@pytest.fixture
def saved(tmp_path):
    source = tmp_path / "outputs/old-run"
    work = source / ".work/diagnostic"
    folder = work / "blocks" / DAYS[0].strftime("%Y-%m")
    folder.mkdir(parents=True)
    rows = []
    for bp in (10, 25):
        for variant in ("strategy", "liquidity", "ungated"):
            row = event(intent=order(event_id=f"{variant}-{bp}", variant=variant, cost_bp=bp))
            row["signal_state"] = "neutral"
            rows.append(row)
    frame = pd.DataFrame(rows)
    for name in ("events", "intents", "labels", "execution-constraints", "cost-proxies"):
        frame.to_csv(folder / f"{name}.csv.gz", index=False)
    pd.DataFrame({"trade_date": DAYS}).to_csv(work / "market-cache.csv.gz", index=False)
    state = {
        "market": {
            "files": {"market-cache.csv.gz": file_fingerprint(work / "market-cache.csv.gz")}
        },
        "blocks": {
            folder.name: {
                "files": {path.name: file_fingerprint(path) for path in folder.iterdir()},
                "events": len(rows),
                "signal_dates": [DAYS[0].isoformat()],
                "unknown_dates": [],
            }
        },
    }
    (work / "checkpoint.json").write_text(json.dumps(state), "utf-8")
    (work / "source-verification.json").write_text(
        json.dumps({"verified": 116, "total": 377}), "utf-8"
    )
    return tmp_path, source, work, folder


def test_saved_review_recomputes_negative_result_preserves_source_and_discloses_scope(saved):
    root, source, _, _ = saved
    before = {path: file_fingerprint(path) for path in source.rglob("*") if path.is_file()}
    result = run_saved_review(source, "review", project_root=root)
    assert (
        result["execution_status"] == "completed"
        and result["research_conclusion"] == "not_supported"
    )
    output = Path(result["output_dir"])
    sources = read_json(output / "sources.json")
    assert sources["legacy_sources_verified"] == 116 and sources["legacy_sources_total"] == 377
    assert not sources["raw_revalidated_this_review"]
    assert {path: file_fingerprint(path) for path in before} == before
    report = (output / "report.md").read_text("utf-8")
    assert "当前可评价范围不支持扩大研究" in report and "实际结清" in report
    with pytest.raises(AdaptiveIdentityError):
        run_saved_review(source, "review", project_root=root)


@pytest.mark.parametrize("change", ["hash", "missing", "cross_file", "fee", "date", "duplicate"])
def test_saved_review_rejects_bad_artifacts_without_publishing(saved, change):
    root, source, work, folder = saved
    path = folder / "events.csv.gz"
    if change == "hash":
        path.write_bytes(b"bad")
    elif change == "missing":
        path.unlink()
    else:
        frame = pd.read_csv(path)
        if change == "cross_file":
            frame.loc[0, "quantity"] += 100
        elif change == "fee":
            frame.loc[0, "cash_fee_estimate_cents"] += 1
        elif change == "date":
            frame.loc[0, "exit_date"] = frame.loc[0, "entry_date"]
        else:
            frame.loc[1, "event_id"] = frame.loc[0, "event_id"]
        frame.to_csv(path, index=False)
        state = read_json(work / "checkpoint.json")
        state["blocks"][folder.name]["files"][path.name] = file_fingerprint(path)
        if change != "cross_file":
            for other in folder.iterdir():
                frame.to_csv(other, index=False)
                state["blocks"][folder.name]["files"][other.name] = file_fingerprint(other)
        (work / "checkpoint.json").write_text(json.dumps(state), "utf-8")
    with pytest.raises(AdaptiveIdentityError):
        run_saved_review(source, "broken", project_root=root)
    assert not (root / "outputs/adaptive_short_v2/broken/review").exists()


def test_review_cli_does_not_construct_settings_repository_or_supplier(saved, monkeypatch):
    root, source, _, _ = saved
    from mystery_quant.cli import adaptive_short_workflows as cli

    def forbidden(*args, **kwargs):
        raise AssertionError("external data access forbidden")

    monkeypatch.setattr(cli, "get_settings", forbidden)
    monkeypatch.setattr(cli, "DuckDBRepository", forbidden)
    monkeypatch.setattr(
        cli, "resolve_project_path", lambda path: path if path.is_absolute() else root / path
    )
    result = CliRunner().invoke(
        app,
        [
            "research",
            "adaptive-short",
            "review-saved",
            "--source-run",
            str(source),
            "--research-id",
            "cli-review",
        ],
    )
    assert result.exit_code == 0 and "not_supported" in result.stdout
