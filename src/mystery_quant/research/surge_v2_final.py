"""Recoverable final evaluation of exactly one reviewed and frozen surge v2 recipe."""

from __future__ import annotations

import shutil
import time
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
from loguru import logger

from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_build import _verify_parent
from mystery_quant.dataset.surge_v2_final import (
    FINAL_END,
    FINAL_START,
    derive_surge_v2_final_month,
    read_surge_v2_final_month,
)
from mystery_quant.dataset.surge_v2_workflow import (
    _atomic_json,
    _digest,
    _month_bounds,
    _read_json,
    _source_identity,
    _verify_files,
)
from mystery_quant.model.surge_v2 import load_surge_v2_models
from mystery_quant.research.surge_v2_final_metrics import (
    assess_surge_v2_final_scenario,
    summarize_surge_v2_final,
)
from mystery_quant.research.surge_v2_freeze import _reviewed_selection
from mystery_quant.research.surge_v2_review import (
    _code_hashes as _review_code_hashes,
)
from mystery_quant.research.surge_v2_review import (
    _identity,
    _publish,
    _require,
    _run_path,
    _same,
    _verified_study,
)
from mystery_quant.research.surge_v2_study import (
    _account_task,
    _check_block,
    _emit,
    _install,
    _read,
    _records,
    _save_checkpoint,
)
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract
from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe, surge_v2_recipes
from mystery_quant.utils.progress import ProgressCallback


@dataclass(frozen=True)
class SurgeV2FinalResult:
    """Engineering completion and fixed historical-proxy verdict, never a recommendation."""

    research_id: str
    output_dir: Path
    research_verdict: str
    frozen_recipe_sha256: str
    coverage_status: str
    execution_status: str = "completed"
    recommendation_ready: bool = False


def _code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = (
        "research/surge_v2_final.py",
        "research/surge_v2_final_metrics.py",
        "research/surge_v2_freeze.py",
        "dataset/surge_v2_final.py",
    )
    return {
        **_review_code_hashes(),
        **{name: str(file_fingerprint(root / name)["sha256"]) for name in names},
    }


def _verified_freeze(
    repository: DataRepository,
    run: Path,
    research_id: str,
    frozen_sha: str,
    progress: ProgressCallback | None,
) -> tuple[dict[str, Any], dict[str, Any], tuple[date, ...], list[dict[str, Any]]]:
    stage = run / "freeze"
    manifest = _read_json(stage / "manifest.json")
    _require(
        manifest.get("execution_status") == "completed"
        and manifest.get("freeze_status") == "frozen"
        and manifest.get("research_id") == research_id
        and manifest.get("research_verdict") == "pending"
        and manifest.get("recommendation_ready") is False,
        "final requires a completed unique freeze, not no_candidate",
    )
    _require(
        isinstance(frozen_sha, str)
        and len(frozen_sha) == 64
        and all(value in "0123456789abcdef" for value in frozen_sha)
        and manifest.get("frozen_recipe_sha256") == frozen_sha
        and file_fingerprint(stage / "frozen_recipe.json")["sha256"] == frozen_sha,
        "final frozen SHA differs from file or manifest",
    )
    _verify_files(stage, manifest["outputs"])
    frozen = _read_json(stage / "frozen_recipe.json")
    study, _, _ = _verified_study(repository, run, research_id, progress)
    identity = _identity(run, study, {})
    selection, _ = _reviewed_selection(run, identity)
    for field in identity.keys() - {"code_hashes"}:
        _require(manifest.get(field) == identity[field], "freeze study parent identity differs")
        _require(frozen["parents"].get(field) == identity[field], "recipe study parent differs")
    review_hash = file_fingerprint(run / "review/study/manifest.json")["sha256"]
    _require(
        manifest.get("parent_manifest_sha256") == review_hash
        and manifest.get("review_manifest_sha256") == review_hash
        and frozen["parents"].get("review_manifest_sha256") == review_hash,
        "freeze review identity differs",
    )
    _same(frozen["contract"], SurgeV2Contract().to_dict(), "frozen contract differs")
    _same(frozen["selection"], selection, "frozen selection differs")
    _require(
        frozen["recipe_id"] == selection["proposed_candidate"]["recipe_id"]
        and frozen["research_id"] == research_id
        and frozen["evaluation_start"] == FINAL_START.isoformat()
        and frozen["evaluation_end"] == FINAL_END.isoformat(),
        "final recipe or dates differ from reviewed selection",
    )
    recipe = next((r for r in surge_v2_recipes() if r.recipe_id == frozen["base_rule_id"]), None)
    _require(recipe is not None, "final base rule is outside the frozen budget")
    assert recipe is not None
    _same(frozen["rule"], asdict(recipe), "frozen base rule parameters differ")
    _same(frozen["parameters"], frozen["contract"]["parameters"], "recipe policies differ")
    _require(
        frozen.get("research_verdict") == "pending" and frozen.get("recommendation_ready") is False,
        "frozen research flags differ",
    )
    splits = _read(run / "build/splits.csv")
    _same(
        frozen["final_fit_splits"],
        _records(splits.loc[splits.segment_id.eq("final_fit")]),
        "final-fit split identity differs",
    )
    model = frozen["strategy_kind"] == "model"
    _require(frozen["strategy_kind"] in ("rule", "model"), "invalid frozen strategy kind")
    if model:
        _require(
            any(
                row["recipe_id"] == frozen["recipe_id"]
                and row["replaces_rule"]
                and row["rule_recipe_id"] == frozen["base_rule_id"]
                for row in selection["models"]
            )
            and frozen["fit"]["status"] == "fitted",
            "frozen model does not match reviewed replacement",
        )
        _verify_files(stage, frozen["model_outputs"])
        _require(
            set(frozen["model_outputs"])
            == {"models/classifier.txt", "models/regressor.txt", "models/calibration.json"},
            "frozen pair is incomplete",
        )
    else:
        _require(
            frozen["recipe_id"] == recipe.recipe_id and not frozen["model_outputs"],
            "frozen rule has model weights or different identity",
        )
    calendar = repository.get_trading_dates(SurgeV2Contract().history_start, FINAL_END)
    saved = tuple(pd.to_datetime(pd.read_csv(run / "audit/calendar.csv").trade_date).dt.date)
    _require(
        calendar == saved and tuple(sorted(set(calendar))) == calendar,
        "final observed calendar differs from audit",
    )
    _, audited = _verify_parent(run, research_id)
    return manifest, frozen, calendar, audited


def _final_calendar_complete(calendar: tuple[date, ...]) -> bool:
    days = tuple(day for day in calendar if FINAL_START <= day <= FINAL_END)
    return (
        len(days) == 127
        and days[0] == FINAL_START
        and days[-1] == FINAL_END
        and date(2026, 3, 12) in days
        and date(2026, 9, 4) in days
        and days.index(FINAL_END) - days.index(date(2026, 9, 4)) == 4
    )


def _load_checkpoint(work: Path, identity: dict[str, Any], resume: bool) -> dict[str, Any]:
    _require(work.exists() == resume, "unfinished final requires explicit resume")
    if resume:
        checkpoint = _read_json(work / "checkpoint.json")
        checksum = checkpoint.pop("content_sha256", None)
        _require(
            checksum == _digest(checkpoint) and checkpoint["identity"] == identity,
            "final checkpoint or identity changed",
        )
        _require(isinstance(checkpoint["blocks"], dict), "invalid final checkpoint blocks")
        return checkpoint
    work.mkdir(parents=True)
    checkpoint = {
        "identity": identity,
        "blocks": {},
        "sources": {},
        "started_at": datetime.now(UTC).isoformat(),
    }
    _save_checkpoint(work / "checkpoint.json", checkpoint)
    return checkpoint


def run_surge_v2_final(
    repository: DataRepository,
    research_id: str,
    frozen_sha256: str,
    *,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2FinalResult:
    """Evaluate only the frozen policy, with source checks and exact account recovery.

    Args:
        repository: Read-only registered raw interface.
        research_id: Completed audit/build/study/review/freeze research identity.
        frozen_sha256: Exact lowercase SHA in freeze manifest and frozen recipe file.
        resume: Recover an unfinished identical run; completed final cannot be replaced.
        progress: Optional UI-independent progress callback.
        project_root: Project directory or isolated temporary offline root.
        attempt_id: Optional exclusive-log invocation identity.

    Returns:
        Engineering-complete final result, including rejected or insufficient research.
    """
    run = _run_path(research_id, project_root, "final")
    with SingleWriterLock(run / ".final.lock"):
        return _final(repository, run, research_id, frozen_sha256, resume, progress, attempt_id)


def _final(
    repository: DataRepository,
    run: Path,
    research_id: str,
    frozen_sha: str,
    resume: bool,
    progress: ProgressCallback | None,
    attempt_id: str | None,
) -> SurgeV2FinalResult:
    started = time.monotonic()
    _require(not (run / "final").exists(), "completed final already exists")
    for name in (".work/final", ".work/final/blocks", ".work/final/active", ".work/study-partials"):
        _require(
            (run / name).resolve().is_relative_to(run.resolve()),
            "final checkpoint or partial directory escapes run",
        )
    parent, frozen, calendar, audited = _verified_freeze(
        repository, run, research_id, frozen_sha, progress
    )
    before = _source_identity(repository)
    identity = {
        "research_id": research_id,
        "contract_sha256": parent["contract_sha256"],
        "source_root_sha256": parent["source_root_sha256"],
        "frozen_recipe_sha256": frozen_sha,
        "parent_manifest_sha256": file_fingerprint(run / "freeze/manifest.json")["sha256"],
        "parents": {
            stage: file_fingerprint(run / stage / "manifest.json")
            for stage in ("audit", "build", "study", "review/study", "freeze")
        },
        "calendar": [day.isoformat() for day in calendar],
        "code_hashes": _code_hashes(),
        "engineering_revision": "final_evaluation_v1",
    }
    digest = _digest(identity)
    work = run / ".work/final"
    checkpoint = _load_checkpoint(work, identity, resume)
    recipe = SurgeV2Recipe(**frozen["rule"])
    models = (
        load_surge_v2_models(run / "freeze/models") if frozen["strategy_kind"] == "model" else None
    )
    if models is not None:
        _require(
            models.calibration["segment_id"] == "final_fit"
            and models.calibration["recipe_id"] == recipe.recipe_id
            and date.fromisoformat(models.calibration["training_end"]) <= date(2026, 3, 10)
            and date.fromisoformat(models.calibration["calibration_end"]) <= date(2026, 3, 10),
            "frozen model final-fit identity differs",
        )
        _require(
            models.calibration["fit_id"] == frozen["fit"]["fit_id"],
            "frozen model fit identity differs",
        )
        _same(
            models.calibration["samples"],
            frozen["fit"]["samples"],
            "frozen model sample funnel differs",
        )
    days = tuple(day for day in calendar if FINAL_START <= day <= FINAL_END)
    bounds = _month_bounds(date(2026, 3, 1), FINAL_END)
    month_keys = {"months/" + start.isoformat()[:7] for start, _ in bounds}
    account_keys = {
        f"accounts/{frozen['recipe_id']}/final/{cost}-{order}"
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    }
    _require(
        set(checkpoint["blocks"]).issubset(month_keys | account_keys),
        "final checkpoint has unexpected policy or task",
    )
    _require(
        set(checkpoint["sources"]) == set(checkpoint["blocks"]) & month_keys,
        "final checkpoint source registry differs",
    )
    logger.info(
        "surge_v2 final_start research_id={} frozen_sha256={} source_root_sha256={}",
        research_id,
        frozen_sha,
        identity["source_root_sha256"],
    )
    for count, (start, end) in enumerate(bounds, 1):
        key = "months/" + start.isoformat()[:7]
        _require(
            (work / "blocks" / key).resolve().is_relative_to(work.resolve()),
            "final month checkpoint path escapes work",
        )
        raw, observations, hashes = read_surge_v2_final_month(
            repository, start, end, calendar, audited
        )
        if key in checkpoint["blocks"]:
            _require(checkpoint["sources"][key] == hashes, "final checkpoint source changed")
            _check_block(work / "blocks" / key, checkpoint["blocks"][key], digest)
        else:
            frames = derive_surge_v2_final_month(
                raw, observations, calendar, start, end, recipe, frozen["recipe_id"], models
            )
            checkpoint["blocks"][key] = _install(work, key, digest, frames, {})
            checkpoint["sources"][key] = hashes
            _save_checkpoint(work / "checkpoint.json", checkpoint)
        _emit(progress, "final_months", count, len(bounds), "month", key)
        logger.info(
            "surge_v2 final_month_complete month={} elapsed={:.3f}", key, time.monotonic() - started
        )

    def collect(name: str) -> pd.DataFrame:
        return pd.concat(
            [_read(work / "blocks" / key / name) for key in sorted(month_keys)], ignore_index=True
        )

    features, queue, execution, quality = (
        collect(name)
        for name in ("features.csv.gz", "candidates.csv.gz", "execution.csv.gz", "quality.csv.gz")
    )
    _require(set(queue.recipe_id) == {frozen["recipe_id"]}, "final queue includes another policy")
    # 名称及模型辅助列不改变规则资格；必要输入未知会使最终结果不可判定。
    input_complete = _final_calendar_complete(calendar) and (
        quality.empty
        or bool(
            quality.input_status.eq("valid").all()
            and quality.feature_status.eq("ready").all()
            and not quality.st_status.eq("unknown").any()
            and not quality.suspend_status.eq("unknown").any()
        )
    )
    scenarios = []
    for count, key in enumerate(sorted(account_keys), 1):
        _require(
            (work / "blocks" / key).resolve().is_relative_to(work.resolve()),
            "final account checkpoint path escapes work",
        )
        cost_str, order = key.rsplit("/", 1)[1].split("-", 1)
        cost = int(cost_str)
        if key in checkpoint["blocks"]:
            _check_block(work / "blocks" / key, checkpoint["blocks"][key], digest)
        else:
            checkpoint["blocks"][key] = _account_task(
                work,
                key,
                digest,
                days,
                features,
                queue,
                execution,
                frozen["recipe_id"],
                "final",
                cost,
                order,
                progress,
            )
            _save_checkpoint(work / "checkpoint.json", checkpoint)
        block = work / "blocks" / key
        summary, stats, labels = (
            _read_json(block / "summary.json"),
            _read_json(block / "statistics.json"),
            _read(block / "labels.csv.gz"),
        )
        scenarios.append(
            assess_surge_v2_final_scenario(summary, labels, stats, evidence_complete=input_complete)
        )
        _emit(progress, "final_accounts", count, 4)
    metrics = summarize_surge_v2_final(scenarios)
    metrics.update(
        research_id=research_id,
        recipe_id=frozen["recipe_id"],
        frozen_recipe_sha256=frozen_sha,
        calendar_complete=_final_calendar_complete(calendar),
        evaluation_start=FINAL_START.isoformat(),
        evaluation_end=FINAL_END.isoformat(),
        expected_sessions=127,
        observed_sessions=len(days),
    )
    publication = work / ("publication-" + uuid4().hex)
    publication.mkdir()
    for key, metadata in checkpoint["blocks"].items():
        _check_block(work / "blocks" / key, metadata, digest)
        shutil.copytree(work / "blocks" / key, publication / key)
    _atomic_json(publication / "metrics.json", metrics)
    _atomic_json(publication / "source_hashes.json", checkpoint["sources"])
    _atomic_json(publication / "frozen_identity.json", identity)
    (publication / "audit.md").write_text(
        "# Surge v2 final historical proxy\n\nRecipe: "
        + frozen["recipe_id"]
        + "\n\nFrozen SHA: "
        + frozen_sha
        + "\n\nResearch verdict: "
        + metrics["research_verdict"]
        + "\n\nRecommendation ready: false. Final read-only review remains pending.\n"
        + "\n".join(
            f"- {row['cost_scenario']}bp {row['intraday_order']}: "
            f"{row['research_verdict']} ({row['reason']})"
            for row in scenarios
        ),
        encoding="utf-8",
    )
    _emit(progress, "final_publication", 0, 1)
    verification_source = _source_identity(repository)
    current, current_recipe, current_calendar, current_audited = _verified_freeze(
        repository, run, research_id, frozen_sha, progress
    )
    _require(
        current == parent and current_recipe == frozen and current_calendar == calendar,
        "final parent or calendar changed before publication",
    )
    for start, end in bounds:
        _, _, hashes = read_surge_v2_final_month(repository, start, end, calendar, current_audited)
        _require(
            hashes == checkpoint["sources"]["months/" + start.isoformat()[:7]],
            "final source changed during execution",
        )
    _require(_code_hashes() == identity["code_hashes"], "final code changed before publication")
    for stage, fingerprint in identity["parents"].items():
        _require(
            file_fingerprint(run / stage / "manifest.json") == fingerprint,
            "final parent manifest changed before publication",
        )
        _verify_files(run / stage, _read_json(run / stage / "manifest.json")["outputs"])
    for key, metadata in checkpoint["blocks"].items():
        _check_block(work / "blocks" / key, metadata, digest)
        _check_block(publication / key, metadata, digest)
    after = _source_identity(repository)
    _require(after == verification_source, "final source changed during publication checks")
    _require(
        all(before.get(field) == after.get(field) for field in ("kind", "path")),
        "final source location changed",
    )
    coverage = "complete" if input_complete else "gaps_recorded"
    _publish(
        publication,
        run / "final",
        identity,
        "final_evaluation",
        started,
        {
            "parent_manifest": "freeze/manifest.json",
            "coverage_status": coverage,
            "raw_read_cutoff": FINAL_END.isoformat(),
            "research_verdict": metrics["research_verdict"],
            "attempt_id": attempt_id or uuid4().hex,
            "started_at": checkpoint["started_at"],
            "source_identity_before": before,
            "source_identity_after": after,
            "is_independent_out_of_sample": False,
            "final_review_status": "pending",
            "evidence_level": "frozen_historical_daily_proxy",
        },
    )
    _emit(progress, "final_publication", 1, 1)
    logger.info(
        "surge_v2 final_completed research_id={} verdict={} elapsed={:.3f}",
        research_id,
        metrics["research_verdict"],
        time.monotonic() - started,
    )
    return SurgeV2FinalResult(
        research_id, run / "final", metrics["research_verdict"], frozen_sha, coverage
    )
