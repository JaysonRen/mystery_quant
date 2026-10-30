"""Independent monthly low-volatility event diagnosis and atomic recovery."""

from __future__ import annotations

import errno
from contextlib import nullcontext, suppress
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

from mystery_quant.backtest.low_vol import EVENT_COLUMNS, replay_event
from mystery_quant.config import AdaptiveShortResources
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.dataset.low_vol import ExecutionCache, WindowCache
from mystery_quant.research.adaptive_short_runtime import (
    AdaptiveBudgetExceeded,
    StageBudget,
    atomic_json,
)
from mystery_quant.research.adaptive_short_saved_review import read_json, verify_files
from mystery_quant.research.low_vol_statistics import report_text, summarize, validate_events
from mystery_quant.research.provenance import code_identity, verify_sources
from mystery_quant.selection.adaptive_short_contract import (
    AdaptiveIdentityError,
    digest,
    validate_id,
)
from mystery_quant.selection.low_vol_contract import CUTOFF, YEARS, frozen_contract
from mystery_quant.strategies.low_vol import LowVolIntent, freeze_intents
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


def _consumed(work: Path) -> list[dict[str, Any]]:
    path = work / "checkpoint.json"
    if path.exists():
        return [
            source for block in read_json(path)["blocks"].values() for source in block["sources"]
        ]
    path = work / "consumed-sources.json"
    return read_json(path)["sources"] if path.exists() else []


def _selection(
    cache: WindowCache, month: str, calendar: tuple[date, ...]
) -> tuple[pd.DataFrame, list[dict[str, Any]], dict[str, Any]]:
    dates = [day for day in calendar if day.strftime("%Y-%m") == month]
    day = dates[-1] if dates else None
    quality, sources, known = cache.read(day) if day else (pd.DataFrame(), [], False)
    if len(quality):
        known &= not quality.quality_reason.isin(("status_unknown", "price_factor_unknown")).any()
    metadata = {
        "month": month,
        "year": int(month[:4]),
        "signal_date": day.isoformat() if day else None,
        "selection_known": bool(known),
        "historical_mainboard_rows": len(quality),
        "qualification_counts": quality.quality_reason.value_counts().to_dict()
        if len(quality)
        else {},
        "qualified": int(quality.qualified.sum()) if len(quality) else 0,
        "selected_each_variant": min(20, int(quality.qualified.sum())) if len(quality) else 0,
    }
    return quality, sources, metadata


def _preflight(
    repository: DataRepository, calendar: tuple[date, ...], work: Path, budget: StageBudget
) -> dict[str, Any]:
    cache = WindowCache(repository, calendar, budget.check)
    samples, sources = [], []
    for year in YEARS:
        _, consumed, meta = _selection(cache, f"{year}-01", calendar)
        samples.append(meta)
        sources.extend(consumed)
    budget.write_json(
        work / "inputs.json",
        {"scope": "January_signal_samples_not_full_coverage", "samples": samples},
    )
    budget.write_json(work / "consumed-sources.json", {"sources": sources})
    ready = any(sample["qualified"] for sample in samples)
    return {
        "research_conclusion": "preflight_ready" if ready else "input_limited",
        "can_start_probe": ready,
        "samples": samples,
    }


def _compute_month(
    repository: DataRepository,
    calendar: tuple[date, ...],
    cache: WindowCache,
    month: str,
    directory: Path,
    budget: StageBudget,
) -> dict[str, Any]:
    quality, sources, metadata = _selection(cache, month, calendar)
    intents = freeze_intents(quality) if len(quality) else []
    execution = ExecutionCache(repository, calendar, CUTOFF, budget.check)
    events, records = [], []
    for intent in intents:

        def session_for(day: date, code: str = intent.ts_code) -> SurgeV2Session:
            return execution.session(code, day)

        row, attempts = replay_event(
            intent,
            calendar,
            session_for,
            budget.check,
        )
        events.append(row)
        records.extend(attempts)
    directory.mkdir(parents=True)
    budget.write_csv(
        directory / "quality.csv.gz",
        quality
        if len(quality)
        else pd.DataFrame(columns=["signal_date", "ts_code", "quality_reason"]),
    )
    budget.write_csv(
        directory / "intents.csv.gz",
        pd.DataFrame(
            [asdict(intent) for intent in intents], columns=list(LowVolIntent.__dataclass_fields__)
        ),
    )
    budget.write_csv(directory / "events.csv.gz", pd.DataFrame(events, columns=EVENT_COLUMNS))
    budget.write_csv(
        directory / "execution.csv.gz",
        pd.DataFrame(
            records,
            columns=[
                "event_id",
                "trade_date",
                "side",
                "reason",
                "price_cents",
                "quantity",
                "evidence_as_of",
            ],
        ),
    )
    return {"sources": sources + execution.sources, "metadata": metadata, "events": len(events)}


def _load_block(directory: Path, block: dict[str, Any]) -> pd.DataFrame:
    verify_files(directory, block["files"])
    events = pd.read_csv(directory / "events.csv.gz", float_precision="round_trip")
    intents = pd.read_csv(directory / "intents.csv.gz", float_precision="round_trip")
    columns = list(LowVolIntent.__dataclass_fields__)
    if len(events) != block["events"] or not events[columns].equals(intents[columns]):
        raise AdaptiveIdentityError("low-vol month event/intent mismatch")
    if len(events) != block["metadata"]["selected_each_variant"] * 4:
        raise AdaptiveIdentityError("low-vol selected slot denominator mismatch")
    return events


def _probe(
    repository: DataRepository,
    calendar: tuple[date, ...],
    work: Path,
    identity: dict[str, Any],
    budget: StageBudget,
    progress: ProgressCallback | None,
) -> dict[str, Any]:
    checkpoint = work / "checkpoint.json"
    state = read_json(checkpoint) if checkpoint.exists() else {"identity": identity, "blocks": {}}
    if state["identity"] != identity:
        raise AdaptiveIdentityError("low-vol computation identity changed")
    if budget.prior + 0.001 < state.get("resources", {}).get("elapsed_seconds", 0):
        raise AdaptiveIdentityError("low-vol resource history missing or reduced")
    for name, block in state["blocks"].items():
        _load_block(work / "blocks" / name, block)
    cache = WindowCache(repository, calendar, budget.check)
    months = [f"{year}-{month:02}" for year in YEARS for month in range(1, 13)]
    for index, month in enumerate(months):
        if month not in state["blocks"]:
            partial = work / ("partial-" + month + "-" + uuid4().hex)
            block = _compute_month(repository, calendar, cache, month, partial, budget)
            destination = work / "blocks" / month
            destination.parent.mkdir(exist_ok=True)
            if destination.exists():
                replace_with_sharing_retry(
                    destination, work / ("orphan-" + month + "-" + uuid4().hex)
                )
            replace_with_sharing_retry(partial, destination)
            block["files"] = {p.name: file_fingerprint(p) for p in destination.iterdir()}
            state["blocks"][month] = block
            state["resources"] = budget.snapshot()
            budget.write_json(checkpoint, state)
        if progress:
            progress(
                ProgressUpdate(
                    "low-vol-v1", "fixed_t21_open", index + 1, len(months), "month", month
                )
            )
    frames, metadata = [], []
    for month, block in sorted(state["blocks"].items()):
        budget.check()
        frames.append(_load_block(work / "blocks" / month, block))
        metadata.append(block["metadata"])
    events = pd.concat(frames, ignore_index=True)
    validate_events(events)
    metrics, batches = summarize(events, metadata)
    budget.write_csv(work / "date-batches.csv.gz", batches)
    budget.write_json(work / "metrics.json", metrics)
    budget.write_json(
        work / "consumed-sources.json",
        {"sources": _consumed(work), "raw_revalidated_at_publish": False},
    )
    return {
        "research_conclusion": metrics["research_conclusion"],
        "coverage": metrics["coverage"],
        "months": len(months),
    }


def _publish(
    work: Path, destination: Path, decision: dict[str, Any], budget: StageBudget
) -> dict[str, Any]:
    decision.update(
        execution_status="completed",
        research_mode="fixed_t21_open",
        research_basis="adjusted_price_proxy",
        contract_version="low_vol_v1",
        resources=budget.snapshot(),
    )
    budget.write_json(work / "decision.json", decision)
    metrics = work / "metrics.json"
    content = (
        report_text(read_json(metrics))
        if metrics.exists()
        else "# 低波动 V1 预检\n\n四个一月末信号抽样; 完整覆盖与经济结论尚未评价。"
        "详情见 decision.json 和 inputs.json。\n"
    )
    (work / "report.md").write_text(content, "utf-8")
    manifest = {}
    for path in work.rglob("*"):
        if path.is_file() and path.name != "manifest.json":
            budget.check()
            manifest[path.relative_to(work).as_posix()] = file_fingerprint(path)
    budget.write_json(work / "manifest.json", {"files": manifest})
    budget.check()
    replace_with_sharing_retry(work, destination)
    return {**decision, "output_dir": str(destination)}


def run_low_vol(
    repository: DataRepository,
    research_id: str,
    *,
    project_root: Path,
    preflight_only: bool = False,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    resources: AdaptiveShortResources | None = None,
) -> dict[str, Any]:
    """Run the independent frozen low-volatility experiment without overwriting results."""
    validate_id(research_id)
    root = project_root / "outputs/low_vol_v1" / research_id
    stage = "preflight" if preflight_only else "probe"
    work, destination = root / ".work" / stage, root / stage
    if resume and not work.exists():
        raise AdaptiveIdentityError(
            "no low-vol V1 workspace to resume; other studies cannot resume in place"
        )
    guard = getattr(repository, "read_guard", nullcontext)
    with SingleWriterLock(root / "research.lock"), guard():
        if destination.exists() or (work.exists() and not resume):
            raise AdaptiveIdentityError(
                "completed stage refuses overwrite or incomplete stage requires resume"
            )
        if resume and not (root / ".work" / f"{stage}-resources.json").is_file():
            raise AdaptiveIdentityError("resume resource history missing")
        work.mkdir(parents=True, exist_ok=True)
        settings = resources or AdaptiveShortResources()
        budget = StageBudget(
            root,
            stage,
            settings.warn_seconds,
            output_bytes=settings.warn_output_bytes,
            rss_bytes=settings.pause_rss_bytes,
            disk_free_bytes=settings.pause_disk_free_bytes,
        )
        try:
            with budget:
                calendar = repository.get_trading_dates(end_date=CUTOFF)
                if tuple(sorted(set(calendar))) != calendar:
                    raise ValueError("adaptive calendar unordered or duplicated")
                contract = frozen_contract()
                identity = {
                    "contract": digest(contract),
                    "code": code_identity(project_root, "mystery_quant.research.low_vol_probe"),
                    "calendar": digest([d.isoformat() for d in calendar]),
                    "mode": "fixed_t21_open",
                }
                get_hint = getattr(repository, "get_source_identity", lambda: None)
                hint = get_hint()
                frozen = root / "contract.json"
                changes = []
                if frozen.exists():
                    previous = read_json(frozen)
                    if previous["identity"] != identity:
                        raise AdaptiveIdentityError("low-vol V1 computation identity changed")
                    if previous["source_metadata_hint"] != hint:
                        sources = _consumed(work)
                        prior = root / "preflight/consumed-sources.json"
                        if prior.exists():
                            sources += read_json(prior)["sources"]
                        verify_sources(repository, sources, budget)
                        changes.append(
                            {
                                "scope": "previous_consumed_slices",
                                "slices": len(sources),
                                "unchanged": True,
                            }
                        )
                budget.write_json(
                    frozen,
                    {"contract": contract, "identity": identity, "source_metadata_hint": hint},
                )
                if preflight_only:
                    decision = _preflight(repository, calendar, work, budget)
                else:
                    # 预检是可选的快速检查, 不作为零缺失或样本数放行闸门。
                    decision = _probe(repository, calendar, work, identity, budget, progress)
                if (
                    code_identity(project_root, "mystery_quant.research.low_vol_probe")
                    != identity["code"]
                ):
                    raise AdaptiveIdentityError("computation code changed during run")
                end_hint = get_hint()
                if end_hint != hint:
                    sources = _consumed(work)
                    verify_sources(repository, sources, budget)
                    if get_hint() != end_hint:
                        raise AdaptiveBudgetExceeded("source_changed_during_verification")
                    changes.append(
                        {
                            "scope": "current_consumed_slices",
                            "slices": len(sources),
                            "unchanged": True,
                        }
                    )
                    budget.write_json(
                        frozen,
                        {
                            "contract": contract,
                            "identity": identity,
                            "source_metadata_hint": end_hint,
                        },
                    )
                decision["source_change_checks"] = changes
                return _publish(work, destination, decision, budget)
        except (KeyboardInterrupt, AdaptiveBudgetExceeded, OSError) as exc:
            if (
                isinstance(exc, OSError)
                and exc.errno not in (errno.ENOSPC, errno.EDQUOT)
                and getattr(exc, "winerror", None) not in (39, 112)
            ):
                with suppress(OSError):
                    atomic_json(
                        work / "failure.json",
                        {
                            "execution_status": "failed",
                            "completed_output_published": False,
                        },
                    )
                raise
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "paused"
            state_path = work / "checkpoint.json"
            blocks = len(read_json(state_path)["blocks"]) if state_path.exists() else 0
            decision = {
                "execution_status": status,
                "research_basis": "adjusted_price_proxy",
                "research_mode": "fixed_t21_open",
                "research_conclusion": "not_evaluated",
                "reason": "disk_write_failed"
                if isinstance(exc, OSError)
                else str(exc)
                if isinstance(exc, AdaptiveBudgetExceeded)
                else "manual_interrupt",
                "completed_months": blocks,
                "resources": budget.snapshot(),
            }
            with suppress(OSError):
                atomic_json(work / "decision.json", decision)
            return {**decision, "output_dir": str(work)}
        except (ValueError, TypeError, KeyError, RuntimeError):
            with suppress(OSError):
                atomic_json(
                    work / "failure.json",
                    {"execution_status": "failed", "completed_output_published": False},
                )
            raise
