"""Resumable frozen rule and conditional-model research, separate from daily run."""

from __future__ import annotations

import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd
from loguru import logger

from mystery_quant.backtest.surge_v2_account import SurgeV2AccountState, run_surge_v2_account
from mystery_quant.config import resolve_project_path
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.dataset.surge_v2_build import _check_sources, _csv, _run_contract, _verify_parent
from mystery_quant.dataset.surge_v2_events import execution_sessions
from mystery_quant.dataset.surge_v2_workflow import (
    _atomic_json,
    _digest,
    _read_json,
    _read_month,
    _source_identity,
    _verify_files,
    canonical_value,
)
from mystery_quant.model.surge_v2 import SurgeV2Models, fit_surge_v2_models, save_surge_v2_models
from mystery_quant.research.surge_v2_metrics import (
    label_surge_v2_account,
    summarize_surge_v2_account,
)
from mystery_quant.research.surge_v2_statistics import (
    freeze_surge_v2_controls,
    replay_surge_v2_controls,
    surge_v2_matched_statistics,
)
from mystery_quant.selection.surge_v2_contract import (
    SurgeV2Contract,
    SurgeV2IdentityError,
    validate_research_id,
)
from mystery_quant.selection.surge_v2_rules import surge_v2_recipes
from mystery_quant.selection.surge_v2_selection import (
    SEGMENTS,
    assess_surge_v2_strategy,
    build_surge_v2_model_candidates,
    can_replace_surge_v2_rule,
    select_surge_v2_candidate,
)
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2AccountLimits,
    SurgeV2Intent,
    SurgeV2Session,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


@dataclass(frozen=True)
class SurgeV2StudyResult:
    """Engineering completion and proposed selection, without a frozen recipe."""

    research_id: str
    output_dir: Path
    selection_status: str
    coverage_status: str
    execution_status: str = "completed"
    research_verdict: str = "pending"


def _emit(
    callback: ProgressCallback | None,
    stage: str,
    done: int,
    total: int,
    unit: str = "task",
    detail: str = "",
) -> None:
    if callback is not None:
        callback(ProgressUpdate("surge-v2-study", stage, done, total, unit, detail))


def _code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = (
        "research/surge_v2_study.py",
        "research/surge_v2_metrics.py",
        "research/surge_v2_statistics.py",
        "model/surge_v2.py",
        "selection/surge_v2_selection.py",
        "selection/surge_v2_rules.py",
        "selection/surge_v2_contract.py",
        "strategies/surge_v2_factor_policy.py",
        "selection/surge_v2_spec.py",
        "backtest/surge_v2_account.py",
        "strategies/surge_v2_policy.py",
        "strategies/swing_policy.py",
        "dataset/surge_v2_build.py",
        "dataset/surge_v2_events.py",
        "dataset/surge_v2_labels.py",
        "dataset/surge_v2_workflow.py",
        "dataset/artifacts.py",
        "cli/surge_v2_workflows.py",
        "factors/surge_v2_quality.py",
        "factors/surge_v2_features.py",
        "data/repository.py",
        "data/repository_queries.py",
        "data/schemas.py",
    )
    return {name: str(file_fingerprint(root / name)["sha256"]) for name in names}


def _parents(run: Path, research_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    audit, _ = _verify_parent(run, research_id)
    build = _read_json(run / "build/manifest.json")
    if (
        build.get("execution_status") != "completed"
        or build.get("research_id") != research_id
        or build.get("contract_sha256") != audit["contract_sha256"]
        or build.get("source_root_sha256") != audit["source_root_sha256"]
        or build.get("raw_read_cutoff") != "2026-03-10"
        or build.get("parent_manifest_sha256")
        != file_fingerprint(run / "audit/manifest.json")["sha256"]
    ):
        raise SurgeV2IdentityError("study build parent identity differs")
    _verify_files(run / "build", build["outputs"])
    sources = []
    months = sorted({name.split("/")[1] for name in build["outputs"] if name.startswith("months/")})
    for month in months:
        for filename in (
            "features.csv.gz",
            "quality.csv.gz",
            "candidates.csv.gz",
            "events.csv.gz",
            "execution.csv.gz",
            "block.json",
        ):
            if f"months/{month}/{filename}" not in build["outputs"]:
                raise SurgeV2IdentityError("study build month is incomplete")
        sources.extend(_read_json(run / "build/months" / month / "block.json")["sources"])
    if (
        not months
        or _digest(sorted(sources, key=lambda row: (row["dataset"], row["month"])))
        != build["research_source_root_sha256"]
    ):
        raise SurgeV2IdentityError("study research source root differs")
    return build, sources


def _check_source(
    repository: DataRepository,
    calendar: tuple[date, ...],
    sources: list[dict[str, Any]],
    callback: ProgressCallback | None,
) -> None:
    bounds = sorted({(row["start"], row["end"]) for row in sources})
    for count, (first, last) in enumerate(bounds, 1):
        start, end = date.fromisoformat(first), date.fromisoformat(last)
        if end > date(2026, 3, 10):
            raise SurgeV2IdentityError("study raw bounds escape research cutoff")
        _, _, hashes = _read_month(repository, start, end, calendar)
        expected = [row for row in sources if row["month"] == first[:7]]
        _check_sources(hashes, expected, end)
        if hashes != expected:
            raise SurgeV2IdentityError("study consumed source block changed")
        _emit(callback, "source_verification", count, len(bounds), "month", first[:7])


def _read(path: Path) -> pd.DataFrame:
    frame = pd.read_csv(
        path,
        dtype={
            "ts_code": "str",
            "ma5_prev_ge_ma20": "boolean",
            "ma20_prev_ge_past": "boolean",
            "pullback_above_ma20": "boolean",
            "amount_ge_pullback": "boolean",
        },
        low_memory=False,
    )
    if "signal_date" in frame:
        frame["signal_date"] = pd.to_datetime(frame.signal_date).dt.date
    return frame


def _records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return [
        {str(key): canonical_value(value) for key, value in row.items()}
        for row in frame.to_dict(orient="records")
    ]


def _save_checkpoint(path: Path, payload: dict[str, Any]) -> None:
    _atomic_json(path, {**payload, "content_sha256": _digest(payload)})


def _check_block(directory: Path, metadata: dict[str, Any], identity: str) -> None:
    stored = _read_json(directory / "block.json")
    expected = {
        "identity_sha256": identity,
        "files": {name: value for name, value in metadata["files"].items() if name != "block.json"},
    }
    if stored != expected:
        raise SurgeV2IdentityError("study full block identity differs")
    _verify_files(directory, metadata["files"])


def _install(
    work: Path,
    key: str,
    identity: str,
    frames: dict[str, pd.DataFrame],
    documents: dict[str, dict[str, Any]],
    models: SurgeV2Models | None = None,
) -> dict[str, Any]:
    temporary = work.parent / "study-partials" / uuid4().hex
    temporary.mkdir(parents=True)
    for name, frame in frames.items():
        # JSON 检查点排序对象键；表身份不能依赖字典恢复后的列顺序。
        _csv(temporary / name, frame.reindex(sorted(frame.columns), axis=1))
    for name, document in documents.items():
        _atomic_json(temporary / name, document)
    if models is not None:
        save_surge_v2_models(models, temporary / "models")
    files = {
        str(path.relative_to(temporary)).replace("\\", "/"): file_fingerprint(path)
        for path in sorted(temporary.rglob("*"))
        if path.is_file()
    }
    block = {"identity_sha256": identity, "files": files.copy()}
    _atomic_json(temporary / "block.json", block)
    destination = work / "blocks" / key
    if destination.exists():
        if _read_json(destination / "block.json") != block:
            raise SurgeV2IdentityError("unregistered study block conflicts")
        _verify_files(destination, files)
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        replace_with_sharing_retry(temporary, destination)
    files["block.json"] = file_fingerprint(destination / "block.json")
    return {"files": files}


def _intents(queue: pd.DataFrame, features: pd.DataFrame) -> tuple[SurgeV2Intent, ...]:
    selected = queue.loc[queue.queue_status.eq("candidate") & queue.is_top5.eq(True)]
    if selected.empty:
        return ()
    selected = selected.merge(
        features[["signal_date", "ts_code", "signal_adj_factor"]],
        on=["signal_date", "ts_code"],
        validate="many_to_one",
    )
    return tuple(
        SurgeV2Intent(
            row["signal_date"],
            str(row["ts_code"]),
            str(row["recipe_id"]),
            int(row["rank"]),
            str(row["stop_policy"]),
            float(row["stop_ratio"]),
            float(row["target_ratio"]),
            Decimal(str(row["signal_adj_factor"])) if pd.notna(row["signal_adj_factor"]) else None,
        )
        for row in selected.sort_values(["signal_date", "rank"]).to_dict("records")
    )


def _account_task(
    work: Path,
    key: str,
    identity: str,
    calendar: tuple[date, ...],
    features: pd.DataFrame,
    queue: pd.DataFrame,
    execution: pd.DataFrame,
    recipe_id: str,
    segment: str,
    cost: int,
    order: str,
    progress: ProgressCallback | None,
    contract: SurgeV2Contract | None = None,
) -> dict[str, Any]:
    contract = contract or SurgeV2Contract()
    intents = _intents(queue, features)
    top = queue.loc[queue.is_top5.eq(True)].copy()
    _emit(progress, key + "-matching", 0, 1)
    frozen = freeze_surge_v2_controls(features, top)
    _emit(progress, key + "-matching", 1, 1)
    codes = {intent.ts_code for intent in intents} | set(frozen.control_ts_code.dropna())
    sessions = {
        session.session_date: session
        for session in execution_sessions(
            [execution], calendar, codes, known_corporate_events=contract.known_corporate_events
        )
    }

    def session_at(day: date, code: str) -> SurgeV2Session:
        session = sessions[day]
        return SurgeV2Session(
            day,
            {code: session.opens[code]} if code in session.opens else {},
            {code: session.bars[code]} if code in session.bars else {},
        )

    active = work / "active" / key
    if not active.resolve().is_relative_to(work.resolve()):
        raise SurgeV2IdentityError("study account checkpoint path escapes work")
    active.mkdir(parents=True, exist_ok=True)
    state = None
    if (active / "account.json").exists():
        saved = _read_json(active / "account.json")
        if saved["identity_sha256"] != identity:
            raise SurgeV2IdentityError("study account checkpoint identity differs")
        try:
            state = SurgeV2AccountState.from_dict(saved["state"])
        except ValueError as exc:
            raise SurgeV2IdentityError("study account checkpoint changed") from exc

    def checkpoint(payload: dict[str, Any]) -> None:
        _atomic_json(active / "account.json", {"identity_sha256": identity, "state": payload})

    next_index = state.next_calendar_index if state is not None else 0
    result = run_surge_v2_account(
        calendar,
        intents,
        (sessions[day] for day in calendar[next_index:]),
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=cost,
        segment_id=segment,
        intraday_order=order,
        state=state,
        checkpoint=checkpoint,
        progress=progress,
        factor_policy=contract.factor_policy,
    )
    labels = label_surge_v2_account(calendar, result.state, intents, session_at)
    control_state: dict[str, Any] = {"identity_sha256": identity, "completed": 0, "records": []}
    if (active / "controls.json").exists():
        saved = _read_json(active / "controls.json")
        checksum = saved.pop("content_sha256", None)
        if saved.get("identity_sha256") != identity or checksum != _digest(saved):
            raise SurgeV2IdentityError("study control checkpoint changed")
        control_state = saved
    trades = _records(labels)
    if not 0 <= control_state["completed"] <= len(trades):
        raise SurgeV2IdentityError("control checkpoint count differs")
    for count, trade in enumerate(trades):
        if count < control_state["completed"]:
            continue

        def factory(code: str, signal: date) -> Iterator[SurgeV2Session]:
            for day in calendar:
                if day > signal:
                    yield session_at(day, code)

        controls = replay_surge_v2_controls(
            calendar, pd.DataFrame([trade]), frozen, factory, intraday_order=order
        )
        controls["recipe_id"] = recipe_id
        controls["segment_id"] = segment
        controls["intraday_order"] = order
        control_state["records"].extend(_records(controls))
        control_state["completed"] = count + 1
        _atomic_json(
            active / "controls.json", {**control_state, "content_sha256": _digest(control_state)}
        )
        _emit(progress, key + "-controls", count + 1, len(trades), "trade")
    controls = pd.DataFrame(control_state["records"])
    _emit(progress, key + "-resampling", 0, 1)
    statistics = surge_v2_matched_statistics(labels, controls)
    _emit(progress, key + "-resampling", 1, 1)
    summary = summarize_surge_v2_account(
        result.state, labels, recipe_id, segment, cost, order, 5_000_000
    )
    frames = {name + ".csv.gz": frame for name, frame in result.tables().items()}
    frames.update(
        {
            "labels.csv.gz": labels,
            "controls.csv.gz": controls,
            "matching.csv.gz": frozen,
            "candidates.csv.gz": queue,
        }
    )
    return _install(
        work,
        key,
        identity,
        frames,
        {
            "summary.json": summary,
            "statistics.json": statistics,
            "account.json": result.state.to_dict(),
        },
    )


def _fit_inputs(
    run: Path, months: list[str], recipe_id: str
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    feature_parts, event_parts, candidate_parts = [], [], []
    for month in months:
        directory = run / "build/months" / month
        candidates = _read(directory / "candidates.csv.gz")
        candidates = candidates.loc[
            candidates.recipe_id.eq(recipe_id) & candidates.queue_status.eq("candidate")
        ]
        keys = candidates[["signal_date", "ts_code"]]
        features = _read(directory / "features.csv.gz").merge(
            keys, on=["signal_date", "ts_code"], validate="one_to_one"
        )
        events = _read(directory / "events.csv.gz")
        events = events.merge(keys, on=["signal_date", "ts_code"], validate="many_to_one")
        feature_parts.append(features)
        event_parts.append(events)
        candidate_parts.append(candidates)
    return (
        pd.concat(feature_parts, ignore_index=True),
        pd.concat(event_parts, ignore_index=True),
        pd.concat(candidate_parts, ignore_index=True),
    )


def run_surge_v2_study(
    repository: DataRepository,
    research_id: str,
    *,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2StudyResult:
    """Run the frozen study from completed, verified research-only build artifacts.

    Args:
        repository: Registered read-only source interface for identity verification.
        research_id: Existing audit/build run ID.
        resume: Validate and reuse complete tasks of an unfinished study.
        progress: Optional workflow, account, control and training progress callback.
        project_root: Normal project root or isolated temporary offline project.
        attempt_id: Optional caller invocation identity for logs.

    Returns:
        Published engineering study with a proposed, unfrozen candidate decision.
    """
    validate_research_id(research_id)
    root = (project_root or resolve_project_path(Path("."))).resolve()
    run = root / "outputs/surge_peer_v2" / research_id
    if not run.resolve().is_relative_to(root / "outputs") or not (
        run / ".work"
    ).resolve().is_relative_to(run.resolve()):
        raise SurgeV2IdentityError("study path escapes outputs")
    for relative in ("study", ".work/study", ".work/study-partials"):
        if not (run / relative).resolve().is_relative_to(run.resolve()):
            raise SurgeV2IdentityError("study stage path escapes research run")
    with SingleWriterLock(run / ".study.lock"):
        return _study(repository, research_id, run, resume, progress, attempt_id or uuid4().hex)


def _study(
    repository: DataRepository,
    research_id: str,
    run: Path,
    resume: bool,
    progress: ProgressCallback | None,
    attempt_id: str,
) -> SurgeV2StudyResult:
    started = time.monotonic()
    work, destination = run / ".work/study", run / "study"
    if destination.exists() or work.exists() != resume:
        raise SurgeV2IdentityError("study completion or resume mode conflicts")
    parent, sources = _parents(run, research_id)
    contract = _run_contract(run)
    calendar = repository.get_trading_dates(contract.history_start, contract.research_cutoff)
    saved_calendar = tuple(
        pd.to_datetime(pd.read_csv(run / "audit/calendar.csv").trade_date).dt.date
    )
    if tuple(day for day in saved_calendar if day <= contract.research_cutoff) != calendar:
        raise SurgeV2IdentityError("study calendar differs from audit")
    before = _source_identity(repository)
    for field in ("kind", "path"):
        if before.get(field) != parent["source_identity_after"].get(field):
            raise SurgeV2IdentityError("study source location changed")
    identity = {
        "research_id": research_id,
        "contract_sha256": parent["contract_sha256"],
        "parent_manifest_sha256": file_fingerprint(run / "build/manifest.json")["sha256"],
        "source_root_sha256": parent["source_root_sha256"],
        "research_source_root_sha256": parent["research_source_root_sha256"],
        "code_hashes": _code_hashes(),
        "calendar": [day.isoformat() for day in calendar],
        "engineering_revision": "study_dual_output_v2",
    }
    identity_hash = _digest(identity)
    if resume:
        checkpoint = _read_json(work / "checkpoint.json")
        checksum = checkpoint.pop("content_sha256", None)
        if checksum != _digest(checkpoint) or checkpoint.get("identity") != identity:
            raise SurgeV2IdentityError("study checkpoint identity changed")
    else:
        work.mkdir(parents=True)
        checkpoint = {
            "identity": identity,
            "tasks": {},
            "fits": {},
            "started_at": datetime.now(UTC).isoformat(),
        }
        _save_checkpoint(work / "checkpoint.json", checkpoint)
    _check_source(repository, calendar, sources, progress)
    for group in ("tasks", "fits"):
        if not isinstance(checkpoint.get(group), dict):
            raise SurgeV2IdentityError("study checkpoint task registry is invalid")
        for key, metadata in checkpoint[group].items():
            if not (work / "blocks" / key).resolve().is_relative_to((work / "blocks").resolve()):
                raise SurgeV2IdentityError("study checkpoint path escapes blocks")
            _check_block(work / "blocks" / key, metadata, identity_hash)
            pieces = key.split("/")
            recipes = {recipe.recipe_id for recipe in surge_v2_recipes()}
            model_ids = {"h1-model", "h2-model", "h3-model"}
            valid = (
                len(pieces) == 4
                and pieces[0] == "accounts"
                and pieces[1] in recipes | model_ids
                and pieces[2] in SEGMENTS
                and pieces[3]
                in {"10-stop_first", "25-stop_first", "10-target_first", "25-target_first"}
                if group == "tasks"
                else len(pieces) == 3
                and pieces[0] == "fits"
                and pieces[1] in model_ids
                and pieces[2] in SEGMENTS
            )
            if not valid:
                raise SurgeV2IdentityError("study checkpoint task escapes frozen budget")
    months = sorted({row["month"] for row in sources})
    ledger: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    logger.info(
        "surge_v2 study_start research_id={} parent_sha256={} source_root_sha256={}",
        research_id,
        identity["parent_manifest_sha256"],
        parent["source_root_sha256"],
    )

    def segment_inputs(
        segment: str,
    ) -> tuple[tuple[date, ...], pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        first = date(int(segment), 1, 1) if segment != "supplement" else date(2026, 1, 1)
        last = date(int(segment), 12, 31) if segment != "supplement" else contract.research_cutoff
        days = tuple(day for day in calendar if first <= day <= last)
        relevant = [
            month for month in months if first.isoformat()[:7] <= month <= last.isoformat()[:7]
        ]

        def collect(filename: str) -> pd.DataFrame:
            frames = [_read(run / "build/months" / month / filename) for month in relevant]
            if not frames:
                # 没有市场日的段仍登记缺证；空 schema 取父产物，不能伪造日期。
                return _read(run / "build/months" / months[0] / filename).iloc[:0].copy()
            return pd.concat(frames, ignore_index=True)

        return (
            days,
            collect("features.csv.gz"),
            collect("candidates.csv.gz"),
            collect("execution.csv.gz"),
        )

    def account(
        queue: pd.DataFrame,
        features: pd.DataFrame,
        execution: pd.DataFrame,
        days: tuple[date, ...],
        recipe_id: str,
        segment: str,
        cost: int,
        order: str,
    ) -> None:
        key = f"accounts/{recipe_id}/{segment}/{cost}-{order}"
        if key not in checkpoint["tasks"]:
            task_started = time.monotonic()
            logger.info("surge_v2 study_task_started task={} operation=account_task", key)
            checkpoint["tasks"][key] = _account_task(
                work,
                key,
                identity_hash,
                days,
                features,
                queue,
                execution,
                recipe_id,
                segment,
                cost,
                order,
                progress,
                contract,
            )
            _save_checkpoint(work / "checkpoint.json", checkpoint)
            logger.info(
                "surge_v2 study_task_completed research_id={} task={} elapsed={:.3f}",
                research_id,
                key,
                time.monotonic() - task_started,
            )
        summary = _read_json(work / "blocks" / key / "summary.json")
        summaries.append(summary)
        ledger.append(
            {
                "trial_id": key,
                "recipe_id": recipe_id,
                "segment_id": segment,
                "cost_scenario": cost,
                "intraday_order": order,
                "kind": "account",
                "execution_status": "completed",
                "research_verdict": "pending",
            }
        )
        if not recipe_id.endswith("-model"):
            count = sum("-model/" not in name for name in checkpoint["tasks"])
            _emit(progress, "rule_accounts", count, 24 * len(SEGMENTS) * 4, detail=key)

    for segment in SEGMENTS:
        days, features, candidates, execution = segment_inputs(segment)
        for recipe in surge_v2_recipes():
            queue = candidates.loc[candidates.recipe_id.eq(recipe.recipe_id)].copy()
            for cost in (10, 25):
                for order in ("stop_first", "target_first"):
                    account(
                        queue, features, execution, days, recipe.recipe_id, segment, cost, order
                    )
    rule_frame = pd.DataFrame(summaries)
    assessments = [
        assess_surge_v2_strategy(rule_frame, recipe.recipe_id, recipe.mechanism)
        for recipe in surge_v2_recipes()
    ]
    decisions = {
        mechanism: select_surge_v2_candidate(
            [row for row in assessments if row["mechanism"] == mechanism]
        )
        for mechanism in ("h1", "h2", "h3")
    }
    model_assessments = []
    model_rows = []
    for mechanism, decision in decisions.items():
        selected = decision["recipe_id"]
        if selected is None:
            model_rows.append(
                {"mechanism": mechanism, "status": "skipped", "reason": decision["reason"]}
            )
            ledger.append(
                {
                    "trial_id": mechanism + "-model-skipped",
                    "recipe_id": mechanism + "-model",
                    "kind": "model",
                    "execution_status": "skipped",
                    "reason": decision["reason"],
                }
            )
            continue
        fit_features, fit_events, fit_candidates = _fit_inputs(run, months, selected)
        splits = _read(run / "build/splits.csv")
        model_id = mechanism + "-model"
        complete = True
        for fold_index, segment in enumerate(SEGMENTS, 1):
            fit_key = f"fits/{model_id}/{segment}"
            boundaries = {}
            for role in ("training", "calibration", "evaluation"):
                dates = splits.loc[splits.segment_id.eq(segment) & splits.role.eq(role)]
                boundaries[role] = {
                    "signal_start": None if dates.empty else str(dates.signal_date.min()),
                    "signal_end": None if dates.empty else str(dates.signal_date.max()),
                    "label_known_strictly_before": None
                    if dates.empty or dates.label_known_strictly_before.isna().all()
                    else str(dates.label_known_strictly_before.dropna().min()),
                }
            if fit_key not in checkpoint["fits"]:
                logger.info("surge_v2 study_task_started task={} operation=fit", fit_key)
                result = fit_surge_v2_models(
                    fit_features,
                    fit_events,
                    fit_candidates,
                    splits,
                    selected,
                    segment,
                    progress=progress,
                )
                if result.status == "fitted" and result.models is None:
                    raise SurgeV2IdentityError("completed fit has no native model pair")
                checkpoint["fits"][fit_key] = _install(
                    work,
                    fit_key,
                    identity_hash,
                    {"predictions.csv.gz": result.predictions},
                    {
                        "fit.json": {
                            "fit_id": result.fit_id,
                            "status": result.status,
                            "reason": result.reason,
                            "samples": result.samples,
                            "boundaries": boundaries,
                        }
                    },
                    result.models,
                )
                _save_checkpoint(work / "checkpoint.json", checkpoint)
            fit = _read_json(work / "blocks" / fit_key / "fit.json")
            if fit["status"] == "fitted" and not all(
                name in checkpoint["fits"][fit_key]["files"]
                for name in (
                    "models/classifier.txt",
                    "models/regressor.txt",
                    "models/calibration.json",
                )
            ):
                raise SurgeV2IdentityError("completed fit pair is incomplete")
            _emit(progress, model_id + "-fits", fold_index, len(SEGMENTS), "fit", fit["status"])
            ledger.append(
                {
                    "trial_id": fit_key,
                    "recipe_id": model_id,
                    "segment_id": segment,
                    "kind": "fit",
                    "execution_status": fit["status"],
                    "reason": fit["reason"],
                    "fit_id": fit["fit_id"],
                    "training_start": boundaries["training"]["signal_start"],
                    "training_end": boundaries["training"]["signal_end"],
                    "calibration_start": boundaries["calibration"]["signal_start"],
                    "calibration_end": boundaries["calibration"]["signal_end"],
                    "training_rows": fit["samples"].get("training", {}).get("rows"),
                    "calibration_rows": fit["samples"].get("calibration", {}).get("rows"),
                }
            )
            model_rows.append(
                {
                    "mechanism": mechanism,
                    "recipe_id": model_id,
                    "rule_recipe_id": selected,
                    "segment_id": segment,
                    **fit,
                }
            )
            if fit["status"] != "fitted":
                complete = False
                continue
            days, features, candidates, execution = segment_inputs(segment)
            predictions = _read(work / "blocks" / fit_key / "predictions.csv.gz")
            queue = build_surge_v2_model_candidates(
                candidates.loc[candidates.recipe_id.eq(selected)], predictions, days, model_id
            )
            for cost in (10, 25):
                for order in ("stop_first", "target_first"):
                    account(queue, features, execution, days, model_id, segment, cost, order)
        assessment = assess_surge_v2_strategy(pd.DataFrame(summaries), model_id, mechanism)
        if not complete:
            assessment.update(status="insufficient_evidence", reason="model_fold_incomplete")
        rule = next(row for row in assessments if row["recipe_id"] == selected)
        replace, reason = can_replace_surge_v2_rule(rule, assessment)
        assessment.update(replaces_rule=replace, replacement_reason=reason, rule_recipe_id=selected)
        model_assessments.append(assessment)
    finalists = []
    for mechanism, decision in decisions.items():
        if decision["recipe_id"] is None:
            continue
        rule = next(row for row in assessments if row["recipe_id"] == decision["recipe_id"])
        models = [
            row
            for row in model_assessments
            if row["mechanism"] == mechanism and row["replaces_rule"]
        ]
        finalists.append(models[0] if models else rule)
    selection: dict[str, Any] = {
        "mechanisms": decisions,
        "rules": assessments,
        "models": model_assessments,
        "proposed_candidate": select_surge_v2_candidate(finalists),
        "freeze_status": "pending",
        "research_verdict": "pending",
        "recommendation_ready": False,
    }
    after = _source_identity(repository)
    if after != before or after.get("kind") != "duckdb":
        _check_source(repository, calendar, sources, progress)
    _emit(progress, "publication", 0, 1)
    current, _ = _parents(run, research_id)
    if (
        current != parent
        or _code_hashes() != identity["code_hashes"]
        or repository.get_trading_dates(contract.history_start, contract.research_cutoff)
        != calendar
    ):
        raise SurgeV2IdentityError("study parent code or calendar changed during execution")
    if _source_identity(repository) != after:
        observed = _source_identity(repository)
        _check_source(repository, calendar, sources, progress)
        after = _source_identity(repository)
        if after != observed:
            raise SurgeV2IdentityError("study source changed during publication")
    publication = work.parent / ("study-publication-" + uuid4().hex)
    publication.mkdir()
    for group in ("tasks", "fits"):
        for key, metadata in sorted(checkpoint[group].items()):
            block = work / "blocks" / key
            _check_block(block, metadata, identity_hash)
            shutil.copytree(block, publication / key)
    registrations = [
        {
            "recipe_id": recipe.recipe_id,
            "mechanism": recipe.mechanism,
            "kind": "rule_registration",
            "trial_id": recipe.recipe_id,
            "execution_status": "registered",
        }
        for recipe in surge_v2_recipes()
    ]
    trial_ledger = pd.DataFrame([*registrations, *ledger])
    trial_ledger["parent_manifest_sha256"] = identity["parent_manifest_sha256"]
    trial_ledger["code_sha256"] = _digest(identity["code_hashes"])
    trial_ledger["research_verdict"] = "pending"
    trial_ledger.to_csv(publication / "trial_ledger.csv", index=False)
    rule_frame.to_csv(publication / "rule_summary.csv", index=False)
    pd.DataFrame(model_rows).to_csv(publication / "model_summary.csv", index=False)
    pd.DataFrame(summaries).to_csv(publication / "account_summary.csv", index=False)
    _atomic_json(publication / "selection.json", selection)
    files = {
        str(path.relative_to(publication)).replace("\\", "/"): file_fingerprint(path)
        for path in sorted(publication.rglob("*"))
        if path.is_file()
    }
    _verify_files(publication, files)
    if _code_hashes() != identity["code_hashes"] or _parents(run, research_id)[0] != parent:
        raise SurgeV2IdentityError("study identity changed during publication")
    if repository.get_trading_dates(contract.history_start, contract.research_cutoff) != calendar:
        raise SurgeV2IdentityError("study calendar changed during publication")
    if _source_identity(repository) != after or after.get("kind") != "duckdb":
        observed = _source_identity(repository)
        _check_source(repository, calendar, sources, progress)
        after = _source_identity(repository)
        if after != observed:
            raise SurgeV2IdentityError("study source changed during publication")
    _atomic_json(
        publication / "manifest.json",
        {
            **identity,
            "contract_id": contract.contract_id,
            "revision": contract.revision,
            "cutoff": contract.cutoff.isoformat(),
            "raw_read_cutoff": contract.research_cutoff.isoformat(),
            "parent_manifest": "build/manifest.json",
            "started_at": checkpoint["started_at"],
            "completed_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": time.monotonic() - started,
            "execution_status": "completed",
            "coverage_status": parent["coverage_status"],
            "evidence_level": "frozen_historical_study",
            "research_verdict": "pending",
            "recommendation_ready": False,
            "is_independent_out_of_sample": False,
            "attempt_id": attempt_id,
            "outputs": files,
            "source_identity_before": before,
            "source_identity_after": after,
        },
    )
    replace_with_sharing_retry(publication, destination)
    _emit(progress, "publication", 1, 1)
    logger.info(
        "surge_v2 study_completed research_id={} elapsed={:.3f} selection_status={}",
        research_id,
        time.monotonic() - started,
        selection["proposed_candidate"]["status"],
    )
    return SurgeV2StudyResult(
        research_id,
        destination,
        selection["proposed_candidate"]["status"],
        parent["coverage_status"],
    )
