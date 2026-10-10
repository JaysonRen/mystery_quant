"""Research-only monthly build with audited source boundaries and resumable blocks."""

from __future__ import annotations

import gzip
import io
import json
import os
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pandas as pd
from loguru import logger

from mystery_quant.config import resolve_project_path
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.dataset.surge_v2_events import build_surge_v2_execution_rows, execution_sessions
from mystery_quant.dataset.surge_v2_labels import replay_surge_v2_event
from mystery_quant.dataset.surge_v2_workflow import (
    _atomic_json,
    _digest,
    _month_bounds,
    _read_json,
    _read_month,
    _source_identity,
    _verify_files,
)
from mystery_quant.factors.surge_v2_features import build_surge_v2_features
from mystery_quant.selection.surge_v2_contract import (
    SurgeV2Contract,
    SurgeV2IdentityError,
    validate_research_id,
)
from mystery_quant.selection.surge_v2_rules import build_surge_v2_candidates, build_surge_v2_splits
from mystery_quant.strategies.surge_v2_policy import SurgeV2Intent, SurgeV2Session
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


@dataclass(frozen=True)
class SurgeV2BuildResult:
    """Published research dataset, without final-period labels or strategy verdict."""

    research_id: str
    output_dir: Path
    source_root_sha256: str
    execution_status: str = "completed"
    research_verdict: str = "pending"
    coverage_status: str = "parent_audit"


def _csv(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # gzip mtime 固定，重做/恢复不能因压缩头时间不同产生内容身份差异。
    with path.open("wb") as file:
        with (
            gzip.GzipFile(fileobj=file, mode="wb", filename="", mtime=0) as compressed,
            io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text,
        ):
            frame.to_csv(text, index=False, lineterminator="\n")
        file.flush()
        os.fsync(file.fileno())


def _code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = [
        "dataset/surge_v2_build.py",
        "dataset/surge_v2_events.py",
        "dataset/surge_v2_labels.py",
        "dataset/surge_v2_workflow.py",
        "dataset/artifacts.py",
        "factors/surge_v2_features.py",
        "factors/surge_v2_quality.py",
        "selection/surge_v2_contract.py",
        "strategies/surge_v2_factor_policy.py",
        "selection/surge_v2_spec.py",
        "selection/surge_v2_rules.py",
        "strategies/surge_v2_policy.py",
        "strategies/swing_policy.py",
        "backtest/surge_v2_account.py",
        "research/surge_v2_statistics.py",
        "cli/surge_v2_workflows.py",
        "data/repository.py",
        "data/repository_queries.py",
        "data/schemas.py",
        "constants.py",
    ]
    return {name: str(file_fingerprint(root / name)["sha256"]) for name in names}


def _progress(
    callback: ProgressCallback | None,
    stage: str,
    completed: int,
    total: int,
    detail: str = "",
    unit: str = "month",
) -> None:
    if callback is not None:
        callback(ProgressUpdate("surge-v2-build", stage, completed, total, unit, detail))


def _verify_parent(run: Path, research_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    audit = run / "audit"
    manifest = _read_json(audit / "manifest.json")
    if (
        manifest.get("research_id") != research_id
        or manifest.get("contract_id") != "surge_peer_v2"
        or manifest.get("cutoff") != "2026-09-10"
        or manifest.get("execution_status") != "completed"
    ):
        raise SurgeV2IdentityError("build requires a completed matching audit")
    for name in manifest["outputs"]:
        if not (audit / name).resolve().is_relative_to(audit.resolve()):
            raise SurgeV2IdentityError("audit output path escapes its stage")
    _verify_files(audit, manifest["outputs"])
    if str(file_fingerprint(audit / "contract.json")["sha256"]) != manifest["contract_sha256"]:
        raise SurgeV2IdentityError("audit contract file identity differs")
    SurgeV2Contract.from_dict(_read_json(audit / "contract.json"))
    hashes = pd.read_csv(audit / "source_hashes.csv", dtype={"dataset": str, "month": str})
    rows = cast(list[dict[str, Any]], hashes.to_dict(orient="records"))
    for row in rows:
        row["fields"], row["keys"] = json.loads(row["fields"]), json.loads(row["keys"])
    if _digest(rows) != manifest["source_root_sha256"]:
        raise SurgeV2IdentityError("audit source root differs from consumed block list")
    return manifest, rows


def _run_contract(run: Path) -> SurgeV2Contract:
    """Load the exact audit contract after callers verify its registered identity."""
    return SurgeV2Contract.from_dict(_read_json(run / "audit/contract.json"))


def _check_sources(hashes: list[dict[str, Any]], audited: list[dict[str, Any]], end: date) -> None:
    expected = {(row["dataset"], row["month"]): row for row in audited}
    for row in hashes:
        parent = expected.get((row["dataset"], row["month"]))
        if parent is None:
            raise SurgeV2IdentityError("research source block absent from audit")
        for field in ("fields", "keys"):
            if parent[field] != row[field]:
                raise SurgeV2IdentityError("research source fields differ from audit")
        if end == date(2026, 3, 10):
            # 三月完整摘要无法证明截断内容；必须消费 audit 独立保存的研究前缀摘要。
            for field in ("research_content_sha256", "research_observation_sha256"):
                if parent.get(field) != row[field]:
                    raise SurgeV2IdentityError("research cutoff source identity changed or missing")
        elif any(parent[field] != row[field] for field in ("content_sha256", "observation_sha256")):
            raise SurgeV2IdentityError("research source identity changed")


def _install_block(
    work: Path, name: str, frames: dict[str, pd.DataFrame], metadata: dict[str, Any]
) -> dict[str, Any]:
    temporary = work.parent / "build-partials" / (name.replace("/", "-") + "-" + uuid4().hex)
    temporary.mkdir(parents=True)
    for filename, frame in frames.items():
        _csv(temporary / filename, frame)
    metadata = {
        **metadata,
        "files": {path.name: file_fingerprint(path) for path in temporary.iterdir()},
    }
    _atomic_json(temporary / "block.json", metadata)
    destination = work / name
    if destination.exists():
        orphan = _read_json(destination / "block.json")
        if orphan != metadata:
            raise SurgeV2IdentityError("unregistered build block conflicts")
        _verify_files(destination, orphan["files"])
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        replace_with_sharing_retry(temporary, destination)
    metadata["files"]["block.json"] = file_fingerprint(destination / "block.json")
    return metadata


def _verify_block(directory: Path, metadata: dict[str, Any]) -> None:
    stored = _read_json(directory / "block.json")
    expected = {
        **metadata,
        "files": {name: value for name, value in metadata["files"].items() if name != "block.json"},
    }
    if stored != expected:
        raise SurgeV2IdentityError("build checkpoint metadata differs from full block")
    _verify_files(directory, metadata["files"])


def build_surge_v2_dataset(
    repository: DataRepository,
    research_id: str,
    *,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2BuildResult:
    """Publish bounded research features, candidates and independent event labels.

    Args:
        repository: Read-only registered raw interface.
        research_id: Existing completed audit's run identity.
        resume: Validate and reuse full blocks of an unfinished build.
        progress: Optional callback, including candidate/event work units.
        project_root: Project directory, or temporary project for offline tests.
        attempt_id: CLI invocation identity used in stage logs.

    Returns:
        Research-only build result; no account selection, fitting or final evaluation.
    """
    validate_research_id(research_id)
    root = (project_root or resolve_project_path(Path("."))).resolve()
    run = root / "outputs" / "surge_peer_v2" / research_id
    if not run.resolve().is_relative_to(root / "outputs") or not (
        run / ".work"
    ).resolve().is_relative_to(run.resolve()):
        raise SurgeV2IdentityError("build path escapes this run")
    with SingleWriterLock(run / ".build.lock"):
        return _build(repository, research_id, run, resume, progress, attempt_id or uuid4().hex)


def _build(
    repository: DataRepository,
    research_id: str,
    run: Path,
    resume: bool,
    progress: ProgressCallback | None,
    attempt_id: str,
) -> SurgeV2BuildResult:
    started = time.monotonic()
    destination, work = run / "build", run / ".work" / "build"
    if destination.exists() or work.exists() != resume:
        raise SurgeV2IdentityError("build destination already completed or resume mode conflicts")
    parent, audited = _verify_parent(run, research_id)
    contract = _run_contract(run)
    calendar = repository.get_trading_dates(contract.history_start, contract.research_cutoff)
    audit_calendar = pd.read_csv(run / "audit/calendar.csv")
    saved_calendar = tuple(pd.to_datetime(audit_calendar.trade_date).dt.date)
    if calendar != tuple(day for day in saved_calendar if day <= contract.research_cutoff):
        raise SurgeV2IdentityError("research calendar differs from audit")
    if tuple(sorted(set(calendar))) != calendar:
        raise SurgeV2IdentityError("research calendar is not unique and ordered")
    parent_hash = str(file_fingerprint(run / "audit/manifest.json")["sha256"])
    identity = {
        "research_id": research_id,
        "revision": "dataset_execution_v1",
        "contract_sha256": parent["contract_sha256"],
        "source_root_sha256": parent["source_root_sha256"],
        "parent_sha256": parent_hash,
        "calendar": [day.isoformat() for day in calendar],
        "code_hashes": _code_hashes(),
    }
    if resume:
        checkpoint = _read_json(work / "checkpoint.json")
        if checkpoint["identity"] != identity:
            raise SurgeV2IdentityError("build checkpoint identity changed")
    else:
        work.mkdir(parents=True)
        checkpoint = {
            "identity": identity,
            "blocks": {},
            "events": {},
            "started_at": datetime.now(UTC).isoformat(),
        }
        _atomic_json(work / "checkpoint.json", checkpoint)
    bounds = _month_bounds(contract.history_start, contract.research_cutoff)
    before = _source_identity(repository)
    for field in ("kind", "path"):
        if parent["source_identity_after"].get(field) != before.get(field):
            raise SurgeV2IdentityError("build source location differs from audit")
    expected_months = {start.isoformat()[:7] for start, _ in bounds}
    if (
        not isinstance(checkpoint.get("blocks"), dict)
        or not isinstance(checkpoint.get("events"), dict)
        or set(checkpoint["blocks"]) - expected_months
        or set(checkpoint["events"]) - set(checkpoint["blocks"])
    ):
        raise SurgeV2IdentityError("build checkpoint block set conflicts")
    logger.info(
        "surge_v2 build_start research_id={} attempt_id={} parent_sha256={} "
        "source_root_sha256={} source_kind={}",
        research_id,
        attempt_id,
        parent_hash,
        parent["source_root_sha256"],
        before.get("kind"),
    )
    _progress(progress, "features", 0, len(bounds))
    for count, (start, end) in enumerate(bounds, 1):
        month_started = time.monotonic()
        month = start.isoformat()[:7]
        raw, observations, hashes = _read_month(repository, start, end, calendar)
        _check_sources(hashes, audited, end)
        if month in checkpoint["blocks"]:
            previous = checkpoint["blocks"][month]
            if previous["sources"] != hashes:
                raise SurgeV2IdentityError("build checkpoint sources changed")
            _verify_block(work / "months" / month, previous)
        else:
            features = build_surge_v2_features(raw, observations, calendar, start, end)
            days = tuple(day for day in calendar if start <= day <= end)
            candidates = build_surge_v2_candidates(features.features, days)
            # 保存事件键引用，不按配方重复计算相同独立交易政策。
            candidates["event_key_prefix"] = (
                candidates.signal_date.astype(str)
                + "|"
                + candidates.ts_code.astype(str)
                + "|"
                + candidates.stop_policy
            ).where(candidates.ts_code.notna())
            execution = build_surge_v2_execution_rows(raw, observations, start, end)
            checkpoint["blocks"][month] = _install_block(
                work,
                "months/" + month,
                {
                    "features.csv.gz": features.features,
                    "quality.csv.gz": features.quality,
                    "candidates.csv.gz": candidates,
                    "execution.csv.gz": execution,
                },
                {"sources": hashes, "identity_sha256": _digest(identity)},
            )
            _atomic_json(work / "checkpoint.json", checkpoint)
        _progress(progress, "features", count, len(bounds), month)
        logger.info(
            "surge_v2 features_completed research_id={} month={} elapsed={:.3f}",
            research_id,
            month,
            time.monotonic() - month_started,
        )
    # 首轮事件实现按信号月限内存，后续路径只读窄 CSV，不再查询数据库。
    # 月份任务可独立恢复；未完成事件月从头重放，避免半事件被当作已解决。
    for count, (start, _end) in enumerate(bounds, 1):
        month_started = time.monotonic()
        month = start.isoformat()[:7]
        if month in checkpoint["events"]:
            _verify_block(work / "labels" / month, checkpoint["events"][month])
            _progress(progress, "event_months", count, len(bounds), month)
            continue
        feature_frame = pd.read_csv(work / "months" / month / "features.csv.gz")
        feature_lookup = {
            (pd.Timestamp(row["signal_date"]).date(), row["ts_code"]): row
            for row in feature_frame.to_dict(orient="records")
        }
        candidates = pd.read_csv(work / "months" / month / "candidates.csv.gz")
        candidates = candidates.loc[candidates.queue_status.eq("candidate")].drop_duplicates(
            ["signal_date", "ts_code", "stop_policy"]
        )
        observation_end = min(date(start.year, 12, 31), contract.research_cutoff)
        event_calendar = tuple(day for day in calendar if day <= observation_end)
        month_days = tuple(day for day in event_calendar if day >= start)
        future_months = [s.isoformat()[:7] for s, _ in bounds if start <= s <= observation_end]

        def frames(months: list[str] = future_months) -> Iterator[pd.DataFrame]:
            for event_month in months:
                yield pd.read_csv(
                    work / "months" / event_month / "execution.csv.gz", dtype={"ts_code": str}
                )

        # 每个信号月共享最多一个年度的窄事件；不持有全历史 raw，也不逐事件重复磁盘读取。
        shared_sessions = (
            dict(
                (session.session_date, session)
                for session in execution_sessions(
                    frames(),
                    month_days,
                    set(candidates.ts_code),
                    known_corporate_events=contract.known_corporate_events,
                )
            )
            if not candidates.empty
            else {}
        )
        records = []
        total = len(candidates) * 2
        _progress(progress, "events-" + month, 0, total, unit="event")
        for event_index, row in enumerate(candidates.to_dict(orient="records")):
            signal = pd.Timestamp(row["signal_date"]).date()
            code = str(row["ts_code"])
            factor = feature_lookup[(signal, code)]["signal_adj_factor"]
            intent = SurgeV2Intent(
                signal,
                code,
                "independent",
                1,
                row["stop_policy"],
                float(row["stop_ratio"]),
                float(row["target_ratio"]),
                Decimal(str(factor)) if pd.notna(factor) else None,
            )
            # 信号年的标签不跨年度评价段；初始历史同样保留年底删失。
            session_days = tuple(day for day in event_calendar if day > signal)
            for scenario_index, cost_bp in enumerate((10, 25), 1):
                sessions = (
                    SurgeV2Session(
                        day,
                        {code: shared_sessions[day].opens[code]}
                        if code in shared_sessions[day].opens
                        else {},
                        {code: shared_sessions[day].bars[code]}
                        if code in shared_sessions[day].bars
                        else {},
                    )
                    for day in session_days
                )
                event = replay_surge_v2_event(
                    event_calendar,
                    intent,
                    sessions,
                    cost_bp=cost_bp,
                    factor_policy=contract.factor_policy,
                )
                event.update(
                    contract_id=contract.contract_id,
                    revision="dataset_execution_v1",
                    source_root_sha256=parent["source_root_sha256"],
                )
                records.append(event)
                _progress(
                    progress,
                    "events-" + month,
                    event_index * 2 + scenario_index,
                    total,
                    unit="event",
                )
        event_columns = (
            list(records[0])
            if records
            else [
                "signal_date",
                "ts_code",
                "stop_policy",
                "cost_scenario",
                "status",
                "net_return",
                "net_return_known_date",
                "sellable_window_target_touch",
                "sellable_window_target_touch_known_date",
            ]
        )
        # 联合列顺序固定：缺少下一交易日的事件也保留完整的统一 CSV schema。
        all_columns = sorted(set(event_columns).union(*(set(record) for record in records)))
        events = pd.DataFrame(records).reindex(columns=all_columns)
        checkpoint["events"][month] = _install_block(
            work,
            "labels/" + month,
            {"events.csv.gz": events},
            {"identity_sha256": _digest(identity), "events": len(events)},
        )
        _atomic_json(work / "checkpoint.json", checkpoint)
        _progress(progress, "event_months", count, len(bounds), month)
        logger.info(
            "surge_v2 events_completed research_id={} month={} rows={} elapsed={:.3f}",
            research_id,
            month,
            len(events),
            time.monotonic() - month_started,
        )
    after = _source_identity(repository)
    if before != after or before.get("kind") != "duckdb":
        for count, (start, end) in enumerate(bounds, 1):
            _, _, hashes = _read_month(repository, start, end, calendar)
            _check_sources(hashes, audited, end)
            _progress(progress, "source_verification", count, len(bounds), start.isoformat()[:7])
        if after != _source_identity(repository):
            raise SurgeV2IdentityError("research source changed during verification")
    if (
        _code_hashes() != identity["code_hashes"]
        or str(file_fingerprint(run / "audit/manifest.json")["sha256"]) != parent_hash
        or repository.get_trading_dates(contract.history_start, contract.research_cutoff)
        != calendar
    ):
        raise SurgeV2IdentityError("build parent code or calendar changed")
    _progress(progress, "publication", 0, 1)
    publication = work.parent / ("build-publication-" + uuid4().hex)
    publication.mkdir()
    for month in sorted(checkpoint["blocks"]):
        block = work / "months" / month
        _verify_block(block, checkpoint["blocks"][month])
        shutil.copytree(block, publication / "months" / month)
        labels = work / "labels" / month
        _verify_block(labels, checkpoint["events"][month])
        shutil.copyfile(labels / "events.csv.gz", publication / "months" / month / "events.csv.gz")
    splits = build_surge_v2_splits(saved_calendar)
    splits.to_csv(publication / "splits.csv", index=False, lineterminator="\n")
    # 父 audit 自带最终日历，但 build 不生成最终特征/标签，也不读取最终 raw。
    files = {
        str(path.relative_to(publication)).replace("\\", "/"): file_fingerprint(path)
        for path in sorted(publication.rglob("*"))
        if path.is_file()
    }
    _verify_files(publication, files)
    latest_parent, _ = _verify_parent(run, research_id)
    if latest_parent != parent:
        raise SurgeV2IdentityError("audit parent changed during build publication")
    latest = _source_identity(repository)
    if latest != after:
        for start, end in bounds:
            _, _, hashes = _read_month(repository, start, end, calendar)
            _check_sources(hashes, audited, end)
        if latest != _source_identity(repository):
            raise SurgeV2IdentityError("research source changed during publication verification")
    if (
        _code_hashes() != identity["code_hashes"]
        or str(file_fingerprint(run / "audit/manifest.json")["sha256"]) != parent_hash
        or repository.get_trading_dates(contract.history_start, contract.research_cutoff)
        != calendar
    ):
        raise SurgeV2IdentityError("build identity changed during publication")
    _atomic_json(
        publication / "manifest.json",
        {
            "research_id": research_id,
            "contract_id": contract.contract_id,
            "revision": contract.revision,
            "engineering_revision": "dataset_execution_v1",
            "cutoff": contract.cutoff.isoformat(),
            "raw_read_cutoff": contract.research_cutoff.isoformat(),
            "contract_sha256": parent["contract_sha256"],
            "source_root_sha256": parent["source_root_sha256"],
            "research_source_root_sha256": _digest(
                sorted(
                    (
                        row
                        for month in sorted(checkpoint["blocks"])
                        for row in checkpoint["blocks"][month]["sources"]
                    ),
                    key=lambda row: (row["dataset"], row["month"]),
                )
            ),
            "code_hashes": identity["code_hashes"],
            "parent_manifest": "audit/manifest.json",
            "parent_manifest_sha256": parent_hash,
            "started_at": checkpoint["started_at"],
            "completed_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": time.monotonic() - started,
            "execution_status": "completed",
            "evidence_level": "offline_capable_research_dataset",
            "research_verdict": "pending",
            "recommendation_ready": False,
            "is_independent_out_of_sample": False,
            "attempt_id": attempt_id,
            "source_identity_before": before,
            "source_identity_after": latest,
            "coverage_status": parent["coverage_status"],
            "outputs": files,
        },
    )
    replace_with_sharing_retry(publication, destination)
    _progress(progress, "publication", 1, 1)
    logger.info(
        "surge_v2 build_completed research_id={} attempt_id={} output={} elapsed={:.3f}",
        research_id,
        attempt_id,
        destination,
        time.monotonic() - started,
    )
    return SurgeV2BuildResult(
        research_id,
        destination,
        parent["source_root_sha256"],
        coverage_status=parent["coverage_status"],
    )
