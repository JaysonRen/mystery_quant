"""Freeze exactly one reviewed surge v2 recipe, or publish an explicit stop decision."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

from loguru import logger

from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_workflow import _atomic_json, _read_json, _verify_files
from mystery_quant.model.surge_v2 import fit_surge_v2_models, save_surge_v2_models
from mystery_quant.research.surge_v2_review import (
    _code_hashes as _review_code_hashes,
)
from mystery_quant.research.surge_v2_review import (
    _identity,
    _publish,
    _recompute_selection,
    _require,
    _run_path,
    _same,
    _table,
    _verified_study,
)
from mystery_quant.research.surge_v2_study import _check_source, _emit, _fit_inputs, _read, _records
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract
from mystery_quant.selection.surge_v2_rules import surge_v2_recipes
from mystery_quant.utils.progress import ProgressCallback


@dataclass(frozen=True)
class SurgeV2FreezeResult:
    """Immutable recipe identity, or an engineering-complete no-candidate decision."""

    research_id: str
    output_dir: Path
    freeze_status: str
    frozen_recipe_sha256: str | None
    coverage_status: str
    execution_status: str = "completed"
    research_verdict: str = "pending"


def _code_hashes() -> dict[str, str]:
    return {
        **_review_code_hashes(),
        "research/surge_v2_freeze.py": str(file_fingerprint(Path(__file__))["sha256"]),
    }


def _reviewed_selection(
    run: Path, identity: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    review = _read_json(run / "review/study/manifest.json")
    verification = _read_json(run / "review/study/verification.json")
    _verify_files(run / "review/study", review["outputs"])
    _require(
        review.get("execution_status") == "completed"
        and review.get("verification_passed") is True
        and verification.get("verification_passed") is True
        and verification.get("findings") == []
        and verification.get("scope") == "study",
        "freeze requires passed study review",
    )
    for field in (
        "research_id",
        "contract_sha256",
        "source_root_sha256",
        "research_source_root_sha256",
        "study_manifest_sha256",
        "audit_manifest_sha256",
        "build_manifest_sha256",
        "calendar_sha256",
    ):
        _require(
            review.get(field) == identity[field] and verification.get(field) == identity[field],
            "freeze study review parent identity differs",
        )
    _require(
        review.get("parent_manifest_sha256") == identity["study_manifest_sha256"],
        "review parent manifest differs",
    )
    fits = {
        path.parent.relative_to(run / "study").as_posix(): _read_json(path)
        for path in (run / "study/fits").glob("*/*/fit.json")
    }
    selection = _recompute_selection(_table(run / "study/account_summary.csv"), fits)
    _same(verification["selection"], selection, "reviewed selection differs from saved evidence")
    _same(_read_json(run / "study/selection.json"), selection, "freeze selection differs")
    return selection, review


def freeze_surge_v2_recipe(
    repository: DataRepository,
    research_id: str,
    *,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2FreezeResult:
    """Freeze a reviewed winner using research-only inputs and the fixed final-fit split.

    Args:
        repository: Read-only repository for source and calendar verification.
        research_id: Completed and reviewed study identity.
        progress: Optional verification and per-round progress callback.
        project_root: Project root or isolated offline project.
        attempt_id: Optional invocation identity; incomplete fits are never resumed.

    Returns:
        Frozen recipe SHA, or no_candidate without a consumable recipe.
    """
    run = _run_path(research_id, project_root, "freeze")
    with SingleWriterLock(run / ".freeze.lock"):
        _require(not (run / "freeze").exists(), "completed freeze already exists")
        started = time.monotonic()
        manifest, calendar, sources = _verified_study(repository, run, research_id, progress)
        identity = _identity(run, manifest, _code_hashes())
        selection, _ = _reviewed_selection(run, identity)
        review_hash = file_fingerprint(run / "review/study/manifest.json")["sha256"]
        identity["review_manifest_sha256"] = review_hash
        temporary = run / ".work" / ("freeze-" + uuid4().hex)
        temporary.mkdir(parents=True)
        logger.info(
            "surge_v2 freeze_start research_id={} review_sha256={}", research_id, review_hash
        )
        proposed = selection["proposed_candidate"]
        selected = proposed["recipe_id"]
        status, sha = "no_candidate", None
        reason = proposed["reason"]
        attribution = (
            "insufficient_evidence"
            if proposed["status"] == "insufficient_evidence"
            or any(row["status"] == "insufficient_evidence" for row in selection["rules"])
            else "research_rejected"
        )
        contract = SurgeV2Contract()
        fit_record: dict[str, Any] | None = None
        if selected is not None:
            model = next(
                (
                    row
                    for row in selection["models"]
                    if row["recipe_id"] == selected and row["replaces_rule"]
                ),
                None,
            )
            base_id = model["rule_recipe_id"] if model is not None else selected
            recipe = next(row for row in surge_v2_recipes() if row.recipe_id == base_id)
            weight_hashes = {}
            splits = _read(run / "build/splits.csv")
            final_split = splits.loc[splits.segment_id.eq("final_fit")].copy()
            if model is not None:
                months = sorted({row["month"] for row in sources})
                inputs = _fit_inputs(run, months, base_id)
                _require(
                    all(
                        frame.empty or frame.signal_date.max() <= date(2026, 3, 10)
                        for frame in inputs
                    ),
                    "freeze model inputs escape research cutoff",
                )
                _emit(progress, "freeze_final_fit", 0, 1)
                fit = fit_surge_v2_models(*inputs, splits, base_id, "final_fit", progress=progress)
                fit_record = {
                    "fit_id": fit.fit_id,
                    "status": fit.status,
                    "reason": fit.reason,
                    "samples": fit.samples,
                }
                _atomic_json(temporary / "fit.json", fit_record)
                if fit.status == "fitted":
                    _require(fit.models is not None, "completed final fit has no model pair")
                    assert fit.models is not None
                    save_surge_v2_models(fit.models, temporary / "models")
                    weight_hashes = {
                        path.relative_to(temporary).as_posix(): file_fingerprint(path)
                        for path in sorted((temporary / "models").iterdir())
                    }
                else:
                    reason, attribution = fit.reason, "insufficient_evidence"
                    selected = None
                _emit(progress, "freeze_final_fit", 1, 1)
            if selected is not None:
                frozen = {
                    "research_id": research_id,
                    "recipe_id": selected,
                    "base_rule_id": base_id,
                    "strategy_kind": "model" if model is not None else "rule",
                    "rule": asdict(recipe),
                    "contract": contract.to_dict(),
                    "parameters": contract.to_dict()["parameters"],
                    "selection": selection,
                    "parents": identity,
                    "model_outputs": weight_hashes,
                    "fit": fit_record,
                    "final_fit_splits": _records(final_split),
                    "raw_read_cutoff": "2026-03-10",
                    "evaluation_start": "2026-03-11",
                    "evaluation_end": "2026-09-10",
                    "research_verdict": "pending",
                    "recommendation_ready": False,
                }
                _atomic_json(temporary / "frozen_recipe.json", frozen)
                sha = str(file_fingerprint(temporary / "frozen_recipe.json")["sha256"])
                status, reason, attribution = "frozen", "", "pending"
        decision = {
            "freeze_status": status,
            "recipe_id": selected,
            "frozen_recipe_sha256": sha,
            "reason": reason,
            "decision_attribution": attribution,
            "selection": selection,
            "fit": fit_record,
            "research_verdict": "pending",
            "recommendation_ready": False,
        }
        _atomic_json(temporary / "decision.json", decision)
        (temporary / "selection_audit.md").write_text(
            "# Surge v2 freeze\n\nFreeze status: "
            + status
            + "\n\nReason: "
            + reason
            + "\n\nDecision attribution: "
            + attribution
            + "\n\nResearch verdict: pending. Recommendation ready: false.\n",
            encoding="utf-8",
        )
        _emit(progress, "freeze_publication", 0, 1)
        current, _, _ = _verified_study(repository, run, research_id, progress)
        expected = _identity(run, current, _code_hashes())
        expected["review_manifest_sha256"] = file_fingerprint(run / "review/study/manifest.json")[
            "sha256"
        ]
        _require(expected == identity, "freeze identity changed during execution")
        _reviewed_selection(run, expected)
        _check_source(repository, calendar, sources, progress)
        for stage in ("audit", "build", "study"):
            _verify_files(run / stage, _read_json(run / stage / "manifest.json")["outputs"])
        _require(
            _identity(run, current, _code_hashes())
            == {key: value for key, value in identity.items() if key != "review_manifest_sha256"},
            "freeze identity changed before publication",
        )
        _require(
            file_fingerprint(run / "review/study/manifest.json")["sha256"] == review_hash,
            "study review changed before publication",
        )
        _reviewed_selection(run, identity)
        _publish(
            temporary,
            run / "freeze",
            identity,
            "recipe_freeze",
            started,
            {
                "parent_manifest": "review/study/manifest.json",
                "parent_manifest_sha256": review_hash,
                "coverage_status": manifest["coverage_status"],
                "freeze_status": status,
                "frozen_recipe_sha256": sha,
                "decision_attribution": attribution,
                "attempt_id": attempt_id or uuid4().hex,
                "evidence_level": "reviewed_research_freeze",
            },
        )
        _emit(progress, "freeze_publication", 1, 1)
        logger.info(
            "surge_v2 freeze_completed research_id={} status={} frozen_sha256={} elapsed={:.3f}",
            research_id,
            status,
            sha,
            time.monotonic() - started,
        )
        return SurgeV2FreezeResult(
            research_id, run / "freeze", status, sha, manifest["coverage_status"]
        )
