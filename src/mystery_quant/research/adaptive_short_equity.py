"""Bounded four-security evidence capture; never a coverage or settlement pass."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mystery_quant.data.equity_evidence import (
    SAMPLE_CODES,
    build_diagnostics,
    response_packet,
)
from mystery_quant.data.exceptions import DataConfigurationError, SyncError
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.schemas import DIVIDEND_EVIDENCE_SCHEMA
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.research.adaptive_short_probe import code_identity
from mystery_quant.research.adaptive_short_runtime import (
    AdaptiveBudgetExceeded,
    StageBudget,
    atomic_json,
)
from mystery_quant.selection.adaptive_short_contract import (
    EQUITY_DOCS,
    AdaptiveIdentityError,
    digest,
    load_registered_evidence,
    validate_id,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


def equity_request(project_root: Path, evidence_id: str, provider: str) -> dict[str, Any]:
    """Freeze the supplement, fields, fixed samples, legacy register and source code."""
    validate_id(evidence_id)
    legacy = load_registered_evidence(project_root).to_dict()
    contract = {
        "contract_id": "adaptive_short_equity_v1",
        "revision": 1,
        "evidence_id": evidence_id,
        "source": "tushare.dividend",
        "provider": provider,
        "codes": list(SAMPLE_CODES),
        "fields": list(DIVIDEND_EVIDENCE_SCHEMA.source_columns),
        "request_parameters": ["ts_code", "fields"],
        "seconds": 900,
        "max_calls": 12,
        "attempts_per_code": 3,
        "output_bytes": 100 * 1024**2,
        "timeout_seconds": 30,
        "response_limit": 2000,
        "retry_categories": ["transport", "rate_limit"],
        "retry_delays_seconds": [1, 2],
        "usage": "posthoc_execution_audit_only_no_absence_or_settlement_proof",
        "documents": {
            name: file_fingerprint(project_root / name)["sha256"] for name in EQUITY_DOCS
        },
        "legacy_identity": digest(legacy),
    }
    return {
        "contract": contract,
        "identity": {"contract": digest(contract), "code": code_identity(project_root)},
        "legacy": legacy,
    }


def _read(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text("utf-8")))


def _save_state(work: Path, state: dict[str, Any], budget: StageBudget) -> None:
    budget.write_json(work / "checkpoint.json", {"state": state, "sha256": digest(state)})


def _verify_state(work: Path, state: dict[str, Any]) -> None:
    calls = state["calls"]
    if (
        len(calls) > 12
        or any(row["code"] not in SAMPLE_CODES for row in calls)
        or any(sum(row["code"] == code for row in calls) > 3 for code in SAMPLE_CODES)
    ):
        raise AdaptiveIdentityError("invalid equity request counters")
    for code, expected in state["responses"].items():
        path = work / "responses" / (code + ".json")
        if code not in SAMPLE_CODES or not path.is_file() or file_fingerprint(path) != expected:
            raise AdaptiveIdentityError("equity response changed")


def _collect(
    work: Path,
    state: dict[str, Any],
    budget: StageBudget,
    fetcher: TushareFetcher,
    progress: ProgressCallback | None,
) -> None:
    for index, code in enumerate(SAMPLE_CODES):
        if code in state["done"]:
            continue
        if state.get("stop_reason"):
            break
        attempts = sum(call["code"] == code for call in state["calls"])
        while attempts < 3 and len(state["calls"]) < 12:
            budget.check()
            # 先落盘调用额度；中断中的请求仍计入尝试次数。
            attempts += 1
            call = {
                "code": code,
                "attempt": attempts,
                "status": "in_flight",
                "started_at": datetime.now(UTC).isoformat(),
            }
            state["calls"].append(call)
            _save_state(work, state, budget)
            try:
                frame = fetcher.fetch_dividend_evidence(code)
            except SyncError as exc:
                category = exc.provider_error_category or "unknown"
                call.update(status="supplier_failed", category=category)
                if category == "permission":
                    state["stop_reason"] = "permission_denied"
                retry = category in ("transport", "rate_limit") and attempts < 3
                if not retry or state.get("stop_reason"):
                    state["done"].append(code)
                _save_state(work, state, budget)
                if not retry or state.get("stop_reason"):
                    break
                time.sleep(attempts)
                continue
            packet = response_packet(frame, code, datetime.now(UTC).isoformat())
            path = work / "responses" / (code + ".json")
            budget.write_json(path, packet)
            state["responses"][code] = file_fingerprint(path)
            call["status"] = "success"
            state["done"].append(code)
            _save_state(work, state, budget)
            break
        if code not in state["done"] and not state.get("stop_reason"):
            state["done"].append(code)
            _save_state(work, state, budget)
        if progress:
            progress(
                ProgressUpdate("adaptive-short-equity", "sample", index + 1, 4, "stocks", code)
            )


def _publish(
    work: Path,
    destination: Path,
    request: dict[str, Any],
    state: dict[str, Any],
    budget: StageBudget,
    conclusion: str,
    verify_identity: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    decision = {
        "execution_status": "completed",
        "research_conclusion": conclusion,
        "can_start_probe": False,
        "recommendation_ready": False,
        "stop_reason": state.get("stop_reason", "dividend_coverage_incomplete"),
        "supplier_calls": len(state["calls"]),
        "successful_stocks": len(state["responses"]),
        "real_supplier_acceptance": "requires_independent_saved_artifact_review",
    }
    # 预留 64 KiB 保存停止摘要；触限后不发布大型派生表，保留原始响应与检查点。
    if conclusion == "budget_exceeded":
        atomic_json(work / "decision.json", decision)
        atomic_json(work.parent / "sample-stop.json", {**decision, "resources": budget.snapshot()})
        return {**decision, "output_dir": str(work)}
    responses = {code: _read(work / "responses" / (code + ".json")) for code in state["responses"]}
    diagnostics = build_diagnostics(responses, request["legacy"]["present"], state["calls"])
    for name, payload in diagnostics.items():
        budget.write_json(work / (name + ".json"), payload)
    budget.write_json(
        work / "query-attempts.json",
        {"calls": state["calls"], "stop_reason": state.get("stop_reason")},
    )
    budget.write_json(work / "decision.json", decision)
    budget.write_json(work / "resources.json", budget.snapshot())
    _verify_state(work, state)
    files = {
        path.relative_to(work).as_posix(): file_fingerprint(path)
        for path in sorted(work.rglob("*"))
        if path.is_file() and path.name != "manifest.json"
    }
    budget.write_json(
        work / "manifest.json",
        {
            "format": "adaptive_short_equity_v1",
            "identity": request["identity"],
            "files": files,
        },
    )
    budget.check()
    verify_identity()
    replace_with_sharing_retry(work, destination)
    return {**decision, "output_dir": str(destination)}


def run_equity_sample(
    evidence_id: str,
    *,
    project_root: Path,
    fetcher_factory: Callable[[], TushareFetcher],
    provider: str,
    resume: bool = False,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Capture a resumable sample without touching DuckDB or changing research gates."""
    validate_id(evidence_id)
    root = project_root / "outputs" / "adaptive_short_equity" / evidence_id
    root.mkdir(parents=True, exist_ok=True)
    work, destination = root / ".work" / "sample", root / "sample"
    with SingleWriterLock(root / "evidence.lock"):
        if destination.exists() or (root / ".work" / "sample-stop.json").exists():
            raise AdaptiveIdentityError("completed equity sample refuses overwrite")
        if work.exists() != resume:
            raise AdaptiveIdentityError("equity checkpoint requires matching resume option")
        if resume and not (root / ".work" / "sample-resources.json").is_file():
            raise AdaptiveIdentityError("equity resource history missing")
        work.mkdir(parents=True, exist_ok=True)
        state: dict[str, Any] = {"calls": [], "responses": {}, "done": []}
        request: dict[str, Any] = {}
        budget = StageBudget(root, "sample", 900, output_bytes=100 * 1024**2)
        try:
            with budget:
                request = equity_request(project_root, evidence_id, provider)
                handoff = root / "handoff" / "frozen-request.json"
                if handoff.exists() and _read(handoff) != request:
                    raise AdaptiveIdentityError("equity frozen handoff changed")
                if resume:
                    if _read(work / "request.json") != request:
                        raise AdaptiveIdentityError("equity source or contract changed")
                    checkpoint = _read(work / "checkpoint.json")
                    state = checkpoint["state"]
                    if digest(state) != checkpoint["sha256"]:
                        raise AdaptiveIdentityError("equity checkpoint changed")
                    _verify_state(work, state)
                    # 中断中未登记的响应保留为原件，只能用剩余额度重试，不默认为已校验。
                    for path in (work / "responses").glob("*.json"):
                        if path.stem not in state["responses"]:
                            count = sum(row["code"] == path.stem for row in state["calls"])
                            orphan = work / "interrupted-responses" / f"{path.stem}-{count}.json"
                            orphan.parent.mkdir(parents=True, exist_ok=True)
                            if orphan.exists():
                                raise AdaptiveIdentityError(
                                    "unresolved interrupted response collision"
                                )
                            replace_with_sharing_retry(path, orphan)
                else:
                    budget.write_json(work / "request.json", request)
                    _save_state(work, state, budget)
                try:
                    fetcher = fetcher_factory()
                except DataConfigurationError:
                    state["stop_reason"] = "provider_configuration_unavailable"
                    _save_state(work, state, budget)
                else:
                    _collect(work, state, budget, fetcher, progress)

                def verify_identity() -> None:
                    if request != equity_request(project_root, evidence_id, provider):
                        raise AdaptiveIdentityError("equity source changed during sample")
                    budget.check()

                return _publish(
                    work, destination, request, state, budget, "input_limited", verify_identity
                )
        except (KeyboardInterrupt, AdaptiveBudgetExceeded) as exc:
            if budget.failure:
                raise OSError("equity resource monitor failed") from None
            if not budget.reason and not isinstance(exc, AdaptiveBudgetExceeded):
                atomic_json(
                    root / ".work" / "sample-interruption.json",
                    {
                        "execution_status": "interrupted",
                        "resources": budget.snapshot(),
                    },
                )
                raise
            state["stop_reason"] = budget.reason or "budget_limit"
            checkpoint_path = work / "checkpoint.json"
            if not state["calls"] and checkpoint_path.is_file():
                saved = _read(checkpoint_path)
                if digest(saved["state"]) != saved["sha256"]:
                    raise AdaptiveIdentityError("equity checkpoint changed") from None
                state = saved["state"]
                state["stop_reason"] = budget.reason or "budget_limit"
            return _publish(work, destination, request, state, budget, "budget_exceeded")
