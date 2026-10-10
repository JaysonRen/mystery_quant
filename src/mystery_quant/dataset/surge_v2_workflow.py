"""Read-only monthly surge v2 input audit with content-verified checkpoints."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.config import resolve_project_path
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.artifacts import (
    file_fingerprint,
    replace_with_sharing_retry,
    write_frame,
    write_json,
)
from mystery_quant.dataset.surge_v2_quality import monthly_quality
from mystery_quant.selection.surge_v2_contract import (
    SOURCE_FIELDS,
    SurgeV2Contract,
    SurgeV2IdentityError,
    validate_research_id,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_OBSERVATIONS = "meta.dataset_partition_observation"


@dataclass(frozen=True)
class SurgeV2AuditResult:
    """Published engineering audit, distinct from input and strategy acceptance."""

    research_id: str
    output_dir: Path
    source_root_sha256: str
    coverage_status: str
    execution_status: str = "completed"
    research_verdict: str = "pending"


def canonical_value(value: Any) -> Any:
    """Encode date and scalar raw values with explicit null for non-finite numbers."""
    if value is None or bool(pd.isna(value)):
        return None
    if isinstance(value, (datetime, date, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _json_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def source_frame_hash(frame: pd.DataFrame, fields: tuple[str, ...], keys: tuple[str, ...]) -> str:
    """Hash consumed columns as canonical UTF-8 JSON lines in stable key order."""
    digest = hashlib.sha256()
    for row in (
        frame.sort_values(list(keys), kind="stable")
        .loc[:, list(fields)]
        .itertuples(index=False, name=None)
    ):
        digest.update(_json_bytes([canonical_value(value) for value in row]))
        digest.update(b"\n")
    return digest.hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SurgeV2IdentityError("audit identity cannot be read") from exc
    if not isinstance(value, dict):
        raise SurgeV2IdentityError("audit identity is not an object")
    return value


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    temporary = path.with_name(path.name + ".tmp-" + uuid4().hex)
    write_json(temporary, value)
    replace_with_sharing_retry(temporary, path)


def _code_identity() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = (
        "selection/surge_v2_contract.py",
        "strategies/surge_v2_factor_policy.py",
        "strategies/surge_v2_policy.py",
        "selection/surge_v2_spec.py",
        "dataset/surge_v2_workflow.py",
        "dataset/surge_v2_quality.py",
        "factors/surge_v2_quality.py",
        "dataset/artifacts.py",
        "data/repository.py",
        "data/repository_queries.py",
        "data/schemas.py",
        "data/storage.py",
        "data/sql.py",
        "data/lock.py",
        "utils/progress.py",
        "cli/surge_v2_workflows.py",
        "cli/presentation.py",
        "config.py",
        "constants.py",
    )
    return {name: str(file_fingerprint(root / name)["sha256"]) for name in names}


def _source_identity(repository: DataRepository) -> dict[str, Any]:
    method = getattr(repository, "get_source_identity", None)
    if method is None:
        return {"kind": "injected_repository"}
    identity = method()
    if not isinstance(identity, dict):
        raise ValueError("source identity is not an object")
    return identity


def _validated(dataset: str, frame: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    schema = get_table_schema(dataset)
    if tuple(frame.columns) != schema.column_names:
        raise ValueError("raw schema differs from registry")
    frame = frame.copy()
    keys = list(schema.key_columns)
    if frame[keys].isna().any().any() or frame.duplicated(keys).any():
        raise ValueError("raw keys are missing or duplicated")
    for key in keys:
        if frame[key].astype("string").str.strip().eq("").any():
            raise ValueError("raw key is empty")
    date_column = schema.date_index_column
    assert date_column is not None
    dates = pd.to_datetime(frame[date_column], errors="coerce")
    if dates.isna().any():
        raise ValueError("raw date key is invalid")
    frame[date_column] = dates.dt.date
    if not frame[date_column].between(start, end).all() or frame.duplicated(keys).any():
        raise ValueError("raw date bounds or normalized keys differ")
    return frame


def _read_month(
    repository: DataRepository, start: date, end: date, calendar: tuple[date, ...]
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], list[dict[str, Any]]]:
    prior = tuple(day for day in calendar if day < start)[-61:]
    source_start = prior[0] if prior else start
    raw: dict[str, pd.DataFrame] = {}
    observations: dict[str, pd.DataFrame] = {}
    hashes: list[dict[str, Any]] = []
    for dataset, fields in SOURCE_FIELDS:
        logger.info("surge_v2 source_read month={} dataset={}", start.isoformat()[:7], dataset)
        frame = _validated(
            dataset, repository.get_raw(dataset, source_start, end), source_start, end
        )
        raw[dataset] = frame
        audit = repository.get_partition_observations(dataset, source_start, end).copy()
        schema = get_table_schema(_OBSERVATIONS)
        if tuple(audit.columns) != schema.column_names:
            raise ValueError("partition observation schema differs")
        audit["partition_date"] = pd.to_datetime(audit["partition_date"], errors="coerce").dt.date
        if (
            audit[["dataset", "partition_date", "run_id"]].isna().any().any()
            or audit.duplicated(["dataset", "partition_date"]).any()
            or not audit["dataset"].eq(dataset).all()
            or not audit["partition_date"].between(source_start, end).all()
        ):
            raise ValueError("latest partition observation keys or bounds differ")
        observations[dataset] = audit
        date_column = get_table_schema(dataset).date_index_column
        assert date_column is not None
        monthly = frame.loc[frame[date_column].between(start, end)]
        monthly_obs = audit.loc[audit["partition_date"].between(start, end)]
        hashes.append(
            {
                "dataset": dataset,
                "month": start.isoformat()[:7],
                "start": start.isoformat(),
                "end": end.isoformat(),
                "fields": list(fields),
                "keys": list(get_table_schema(dataset).key_columns),
                "rows": len(monthly),
                "observation_rows": len(monthly_obs),
                "content_sha256": source_frame_hash(
                    monthly, fields, get_table_schema(dataset).key_columns
                ),
                "observation_sha256": source_frame_hash(
                    monthly_obs, schema.column_names, ("dataset", "partition_date", "run_id")
                ),
                "research_content_sha256": source_frame_hash(
                    monthly.loc[monthly[date_column].le(date(2026, 3, 10))],
                    fields,
                    get_table_schema(dataset).key_columns,
                ),
                "research_observation_sha256": source_frame_hash(
                    monthly_obs.loc[monthly_obs.partition_date.le(date(2026, 3, 10))],
                    schema.column_names,
                    ("dataset", "partition_date", "run_id"),
                ),
            }
        )
    return raw, observations, hashes


def _month_bounds(start: date, end: date) -> list[tuple[date, date]]:
    result = []
    first = start
    while first <= end:
        next_month = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
        result.append((first, min(next_month - timedelta(days=1), end)))
        first = next_month
    return result


def _emit(
    progress: ProgressCallback | None, stage: str, completed: int, total: int, detail: str = ""
) -> None:
    if progress is not None:
        progress(ProgressUpdate("surge-v2-audit", stage, completed, total, "month", detail))


def _verify_files(directory: Path, metadata: dict[str, Any]) -> None:
    for name, identity in metadata.items():
        path = directory / name
        if (
            not path.resolve().is_relative_to(directory.resolve())
            or not path.is_file()
            or file_fingerprint(path) != identity
        ):
            raise SurgeV2IdentityError("audit checkpoint content changed")


def _write_csv(path: Path, frame: pd.DataFrame) -> None:
    write_frame(path, frame, tuple(str(column) for column in frame.columns))


def audit_surge_v2_inputs(
    repository: DataRepository,
    research_id: str,
    cutoff: date = date(2026, 9, 10),
    *,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
    contract: SurgeV2Contract | None = None,
) -> SurgeV2AuditResult:
    """Audit fixed historical inputs and publish a content-identified report.

    Args:
        repository: Read-only registered input interface.
        research_id: Unique identifier consisting of ASCII letters, digits, '_' or '-'.
        cutoff: Must equal the first-round contract cutoff.
        resume: Verify and reuse complete blocks of this unfinished run.
        progress: Optional UI-independent callback.
        project_root: Project directory; temporary project directory in offline tests.
        attempt_id: Optional caller's log attempt identity.
        contract: Explicit frozen contract; defaults to the historical strict policy.

    Returns:
        Completed engineering audit with separate coverage status.

    Raises:
        SurgeV2IdentityError: Parameters, destination, or checkpoints conflict.
        ValueError: Raw keys or registered schemas are invalid.
    """
    validate_research_id(research_id)
    contract = contract or SurgeV2Contract()
    contract.to_dict()
    if cutoff != contract.cutoff:
        raise SurgeV2IdentityError("cutoff differs from the frozen contract")
    root = (project_root or resolve_project_path(Path("."))).resolve()
    run = root / "outputs" / "surge_peer_v2" / research_id
    # 路径解析检查也覆盖现有符号链接，禁止派生文件逃逸 outputs。
    if not run.resolve().is_relative_to(root / "outputs"):
        raise SurgeV2IdentityError("audit destination escapes project outputs")
    if not (run / ".work").resolve().is_relative_to(run.resolve()):
        raise SurgeV2IdentityError("audit checkpoint destination escapes this run")
    run.mkdir(parents=True, exist_ok=True)
    with SingleWriterLock(run / ".audit.lock"):
        return _audit(
            repository, research_id, contract, run, resume, progress, attempt_id or uuid4().hex
        )


def _audit(
    repository: DataRepository,
    research_id: str,
    contract: SurgeV2Contract,
    run: Path,
    resume: bool,
    progress: ProgressCallback | None,
    attempt_id: str,
) -> SurgeV2AuditResult:
    started = time.monotonic()
    destination = run / "audit"
    work = run / ".work" / "audit"
    if destination.exists():
        raise SurgeV2IdentityError("completed audit destination already exists")
    if work.exists() != resume:
        raise SurgeV2IdentityError("unfinished audit requires explicit resume")
    calendar = repository.get_trading_dates(contract.history_start, contract.cutoff)
    if tuple(sorted(set(calendar))) != calendar or any(
        not contract.history_start <= day <= contract.cutoff for day in calendar
    ):
        raise ValueError("observed market calendar is invalid")
    identity: dict[str, Any] = {
        "research_id": research_id,
        "contract": contract.to_dict(),
        "code_hashes": _code_identity(),
        "calendar": [day.isoformat() for day in calendar],
    }
    before = _source_identity(repository)
    checkpoint: dict[str, Any]
    if resume:
        checkpoint = _read_json(work / "checkpoint.json")
        if checkpoint.get("identity") != identity:
            raise SurgeV2IdentityError("audit contract code or calendar changed")
        for field in ("kind", "path"):
            if checkpoint.get("source_identity", {}).get(field) != before.get(field):
                raise SurgeV2IdentityError("audit source location changed")
    else:
        work.mkdir(parents=True)
        checkpoint = {
            "identity": identity,
            "started_at": datetime.now(UTC).isoformat(),
            "source_identity": before,
            "blocks": {},
        }
        _atomic_json(work / "checkpoint.json", checkpoint)
    blocks = checkpoint.get("blocks")
    if not isinstance(blocks, dict):
        raise SurgeV2IdentityError("audit blocks are invalid")
    bounds = _month_bounds(contract.history_start, contract.cutoff)
    expected_months = {start.isoformat()[:7] for start, _ in bounds}
    if not set(blocks).issubset(expected_months):
        raise SurgeV2IdentityError("checkpoint month lies outside contract")
    logger.info(
        "surge_v2 audit_start research_id={} attempt_id={} contract_sha256={}",
        research_id,
        attempt_id,
        _digest(identity["contract"]),
    )
    completed = 0
    _emit(progress, "months", completed, len(bounds), "reading sources")
    for start, end in bounds:
        month = start.isoformat()[:7]
        raw, observations, hashes = _read_month(repository, start, end, calendar)
        block = work / "months" / month
        if month in blocks:
            previous = blocks[month]
            if previous.get("sources") != hashes:
                raise SurgeV2IdentityError("audit consumed source changed")
            _verify_files(block, previous["files"])
        else:
            quality, coverage = monthly_quality(raw, observations, calendar, start, end)
            temporary = work.parent / "audit-partials" / (month + ".tmp-" + uuid4().hex)
            temporary.mkdir(parents=True)
            _write_csv(temporary / "quality.csv", quality)
            _write_csv(temporary / "coverage.csv", coverage)
            funnel = (
                quality.groupby(
                    ["input_status", "feature_status", "st_status", "suspend_status"],
                    dropna=False,
                )
                .size()
                .rename("rows")
                .reset_index()
            )
            _write_csv(temporary / "funnel.csv", funnel)
            files = {path.name: file_fingerprint(path) for path in sorted(temporary.iterdir())}
            metadata: dict[str, Any] = {
                "sources": hashes,
                "files": files,
                "identity_sha256": _digest(identity),
            }
            _atomic_json(temporary / "block.json", metadata)
            # 崩溃可能留下已原子安装但尚未登记的块，复核后才可采纳。
            if block.exists():
                orphan = _read_json(block / "block.json")
                if orphan != metadata:
                    raise SurgeV2IdentityError("unregistered checkpoint block conflicts")
                _verify_files(block, orphan["files"])
            else:
                block.parent.mkdir(parents=True, exist_ok=True)
                replace_with_sharing_retry(temporary, block)
            metadata["files"]["block.json"] = file_fingerprint(block / "block.json")
            blocks[month] = metadata
            _atomic_json(work / "checkpoint.json", checkpoint)
        completed += 1
        logger.info(
            "surge_v2 month_completed research_id={} attempt_id={} month={} elapsed={:.3f}",
            research_id,
            attempt_id,
            month,
            time.monotonic() - started,
        )
        _emit(progress, "months", completed, len(bounds), month)

    # 注入仓库没有文件变化提示，始终重核；真实库变化时重核全部消费块。
    after = _source_identity(repository)
    if before != after or before.get("kind") != "duckdb":
        _emit(progress, "source_verification", 0, len(bounds))
        for index, (start, end) in enumerate(bounds, 1):
            _, _, hashes = _read_month(repository, start, end, calendar)
            if blocks[start.isoformat()[:7]]["sources"] != hashes:
                raise SurgeV2IdentityError("audit source changed during scan")
            _emit(progress, "source_verification", index, len(bounds))
        if after != _source_identity(repository):
            raise SurgeV2IdentityError("audit source changed during verification")
    if repository.get_trading_dates(contract.history_start, contract.cutoff) != calendar:
        raise SurgeV2IdentityError("audit calendar changed during scan")
    if _code_identity() != identity["code_hashes"]:
        raise SurgeV2IdentityError("audit code changed during scan")
    _emit(progress, "publication", 0, 1)
    source_rows = [row for month in sorted(blocks) for row in blocks[month]["sources"]]
    source_rows.sort(key=lambda row: (row["dataset"], row["month"]))
    source_root = _digest(source_rows)
    _atomic_json(work / "contract.json", identity["contract"])
    _write_csv(
        work / "calendar.csv",
        pd.DataFrame(
            {
                "trade_date": calendar,
                "calendar_basis": ["observed_calendar_only"] * len(calendar),
            }
        ),
    )
    source_frame = pd.DataFrame(
        source_rows,
        columns=[
            "dataset",
            "month",
            "start",
            "end",
            "fields",
            "keys",
            "rows",
            "observation_rows",
            "content_sha256",
            "observation_sha256",
            "research_content_sha256",
            "research_observation_sha256",
        ],
    )
    for field in ("fields", "keys"):
        source_frame[field] = source_frame[field].map(
            lambda value: _json_bytes(value).decode("utf-8")
        )
    _write_csv(work / "source_hashes.csv", source_frame)
    _write_csv(
        work / "source_summary.csv",
        source_frame[["dataset", "month", "start", "end", "rows", "observation_rows", "fields"]],
    )
    # 汇总按块流式写出，避免把全历史逐股质量表加载到内存。
    coverage_path = work / "coverage.csv"
    has_gaps = False
    with coverage_path.open("w", encoding="utf-8", newline="") as stream:
        for index, month in enumerate(sorted(blocks)):
            _verify_files(work / "months" / month, blocks[month]["files"])
            coverage = pd.read_csv(work / "months" / month / "coverage.csv")
            required = coverage.loc[coverage["purpose"].eq("input")]
            has_gaps |= bool(
                (
                    required["invalid_values"].gt(0)
                    | required["absence_basis"].eq("unknown")
                    | (
                        required["missing_stock_rows"].gt(0)
                        & ~required["dataset"].isin(["raw.stock_st", "raw.stock_suspend"])
                    )
                ).any()
            )
            coverage.to_csv(stream, index=False, header=index == 0, lineterminator="\n")
        stream.flush()
        os.fsync(stream.fileno())
    final_days = tuple(day for day in calendar if date(2026, 3, 11) <= day <= contract.cutoff)
    observed_months = {day.isoformat()[:7] for day in calendar}
    missing_months = sorted(expected_months - observed_months)
    calendar_complete = (
        (
            bool(calendar)
            and calendar[0] == contract.history_start
            and calendar[-1] == contract.cutoff
            and len(final_days) == 127
            and not missing_months
            and date(2026, 3, 4) in calendar
            and date(2026, 9, 4) in calendar
            and calendar.index(date(2026, 3, 10)) - calendar.index(date(2026, 3, 4)) == 4
            and calendar.index(date(2026, 9, 10)) - calendar.index(date(2026, 9, 4)) == 4
        )
        if (date(2026, 3, 10) in calendar)
        else False
    )
    coverage_status = "gaps_recorded" if has_gaps or not calendar_complete else "complete"
    _atomic_json(
        work / "disclosures.json",
        {
            "calendar_basis": "observed_calendar_only",
            "calendar_complete": calendar_complete,
            "missing_observed_months": missing_months,
            "observed_final_sessions": len(final_days),
            "expected_final_sessions": 127,
            "publication_time": "20:00 is an unverified historical assumption",
            "fee_basis": "fixed_research_assumption",
            "pollution": "previously_observed_windows",
            "warmup": "61 sessions do not establish listing age",
            "stock_basic": "exact-date report name only; unknown snapshots remain unknown",
            "coverage_status": coverage_status,
            "research_verdict": "pending",
            "recommendation_ready": False,
            "is_independent_out_of_sample": False,
        },
    )
    files = {
        str(path.relative_to(work)).replace("\\", "/"): file_fingerprint(path)
        for path in sorted(work.rglob("*"))
        if path.is_file()
        and not any(".tmp-" in part for part in path.relative_to(work).parts)
        and path.name != "manifest.json"
    }
    manifest = {
        "contract_id": contract.contract_id,
        "revision": contract.revision,
        "engineering_revision": contract.engineering_revision,
        "research_id": research_id,
        "attempt_id": attempt_id,
        "cutoff": contract.cutoff.isoformat(),
        "contract_sha256": str(file_fingerprint(work / "contract.json")["sha256"]),
        "source_root_sha256": source_root,
        "source_root_basis": "consumed_columns_and_observations",
        "code_hashes": identity["code_hashes"],
        "parent_manifest": None,
        "parent_manifest_sha256": None,
        "started_at": checkpoint["started_at"],
        "completed_at": datetime.now(UTC).isoformat(),
        "execution_status": "completed",
        "evidence_level": "raw_input_audit",
        "research_verdict": "pending",
        "coverage_status": coverage_status,
        "research_authorized": True,
        "recommendation_ready": False,
        "is_independent_out_of_sample": False,
        "source_identity_before": checkpoint["source_identity"],
        "source_identity_after": after,
        "elapsed_seconds": time.monotonic() - started,
        "outputs": files,
    }
    # 仅已登记并校验的文件进入发布目录；失败半块仍留在 .work。
    publication = work.parent / ("audit-publication-" + uuid4().hex)
    publication.mkdir()
    for name in files:
        target = publication / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(work / name, target)
    _verify_files(publication, files)
    latest = _source_identity(repository)
    if latest != after:
        for start, end in bounds:
            _, _, hashes = _read_month(repository, start, end, calendar)
            if blocks[start.isoformat()[:7]]["sources"] != hashes:
                raise SurgeV2IdentityError("audit source changed during publication")
        if latest != _source_identity(repository):
            raise SurgeV2IdentityError("audit source changed during publication verification")
        manifest["source_identity_after"] = latest
    if (
        _code_identity() != identity["code_hashes"]
        or repository.get_trading_dates(contract.history_start, contract.cutoff) != calendar
    ):
        raise SurgeV2IdentityError("audit code or calendar changed during publication")
    _atomic_json(publication / "manifest.json", manifest)
    replace_with_sharing_retry(publication, destination)
    _emit(progress, "publication", 1, 1)
    logger.info(
        "surge_v2 audit_completed research_id={} attempt_id={} source_root_sha256={} "
        "coverage_status={} elapsed={:.3f} output={}",
        research_id,
        attempt_id,
        source_root,
        coverage_status,
        time.monotonic() - started,
        destination,
    )
    return SurgeV2AuditResult(research_id, destination, source_root, coverage_status)
