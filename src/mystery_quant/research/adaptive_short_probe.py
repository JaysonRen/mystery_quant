"""Atomic, resumable four-year independent-event probe; never a portfolio result."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import pandas as pd

from mystery_quant.backtest.adaptive_short_events import replay_event
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.adaptive_short import (
    make_sessions,
    month_bounds,
    month_features,
    read_raw,
)
from mystery_quant.dataset.adaptive_short import read_market as read_market_inputs
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.dataset.surge_v2_workflow import source_frame_hash
from mystery_quant.research.adaptive_short_runtime import (
    AdaptiveBudgetExceeded,
    StageBudget,
    atomic_json,
)
from mystery_quant.research.adaptive_short_statistics import summarize
from mystery_quant.selection.adaptive_short import freeze_candidates
from mystery_quant.selection.adaptive_short_contract import (
    COSTS,
    CUTOFF,
    YEARS,
    AdaptiveIdentityError,
    EquityEvidence,
    digest,
    frozen_contract,
    load_registered_evidence,
    validate_id,
)
from mystery_quant.strategies.adaptive_short import freeze_intents
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

EVENT_COLUMNS = (
    "event_id",
    "signal_date",
    "ts_code",
    "variant",
    "cost_bp",
    "rank",
    "limit_cents",
    "quantity",
    "stop_ratio",
    "factor_anchor",
    "status",
    "bought",
    "entry_date",
    "exit_date",
    "buy_cash_cents",
    "exit_cash_cents",
    "cash_net_cents",
    "net_cents",
    "net_return",
    "gross_cents",
    "impact_cents",
    "cash_fees_cents",
    "execution_evidence",
    "equity_evidence",
    "trigger_date",
    "exit_reason",
    "holding_sessions",
    "blocked_days",
    "execution_unknown",
    "equity_unknown",
    "signal_state",
)


def code_identity(root: Path) -> dict[str, str]:
    """Cover transitive source dependencies and dependency/configuration identities."""
    files = sorted((root / "src").rglob("*.py"))
    files += sorted(
        path for path in (root / "scripts").rglob("*") if path.suffix in (".py", ".ps1")
    )
    files += [
        root / name
        for name in ("pyproject.toml", "uv.lock", "config/settings.yaml")
        if (root / name).is_file()
    ]
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in files
    }


def _json(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text("utf-8")))


def _csv(path: Path, frame: pd.DataFrame, budget: StageBudget | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if budget is not None:
        budget.write_csv(path, frame)
        return
    with path.open("wb") as stream:
        with (
            gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as zipped,
            io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text,
        ):
            frame.to_csv(text, index=False, lineterminator="\n")
        stream.flush()
        os.fsync(stream.fileno())


def _verify_sources(
    repository: DataRepository, sources: list[dict[str, Any]], check: Callable[[], None]
) -> None:
    for source in sources:
        check()
        begin, end = date.fromisoformat(source["start"]), date.fromisoformat(source["end"])
        frame = repository.get_raw(source["dataset"], begin, end, source.get("code"))
        schema = get_table_schema(source["dataset"])
        if (
            source_frame_hash(frame, tuple(source["fields"]), schema.key_columns)
            != source["sha256"]
        ):
            raise AdaptiveIdentityError("consumed source content changed")
        if "observation_sha256" in source:
            obs = repository.get_partition_observations(source["dataset"], begin, end)
            if (
                source_frame_hash(obs, tuple(obs.columns), ("dataset", "partition_date"))
                != (source["observation_sha256"])
            ):
                raise AdaptiveIdentityError("consumed observation content changed")
        check()


def _verify_files(work: Path, files: dict[str, Any], check: Callable[[], None]) -> None:
    for name, expected in files.items():
        check()
        path = work / name
        if not path.is_file() or file_fingerprint(path) != expected:
            raise AdaptiveIdentityError("completed adaptive block content changed")


def _preflight(
    repository: DataRepository,
    calendar: tuple[date, ...],
    evidence: EquityEvidence,
    work: Path,
    check: Callable[[], None],
    budget: StageBudget,
) -> dict[str, Any]:
    bounds: dict[str, Any] = {}
    sources: list[dict[str, Any]] = []
    sample_rows: dict[str, Any] = {}
    for dataset in frozen_contract_source_fields():
        check()
        begin, end = repository.get_date_bounds(dataset)
        bounds[dataset] = [begin.isoformat() if begin else None, end.isoformat() if end else None]
    for year in YEARS:
        dates = [day for day in calendar if day.year == year]
        if not dates:
            sample_rows[str(year)] = {"market_dates": 0}
            continue
        prefix = [day for day in calendar if day < dates[0]][-61:]
        raw, _, consumed = read_raw(repository, prefix[0] if prefix else dates[0], dates[0], check)
        sources += consumed
        sample_rows[str(year)] = {
            "market_dates": len(dates),
            "warmup_dates": len(prefix),
            "raw_rows": {key: len(value) for key, value in raw.items()},
        }
    # 当前清单仅登记部分已知事件，没有任何逐日逐股无权益义务的肯定证据。
    calendar_ready = all(
        value.get("market_dates", 0) >= 30 and value.get("warmup_dates", 0) >= 61
        for value in sample_rows.values()
    )
    ready = bool(evidence.clear) and calendar_ready
    missing = ([] if evidence.clear else ["equity_coverage_insufficient"]) + (
        [] if calendar_ready else ["calendar_warmup_insufficient"]
    )
    budget.write_json(work / "consumed-sources.json", {"sources": sources})
    budget.write_json(
        work / "inputs.json",
        {
            "bounds": bounds,
            "samples": sample_rows,
            "calendar_sha256": digest([day.isoformat() for day in calendar]),
            "partial_event_register_count": len(evidence.present),
            "explicit_clear_records": len(evidence.clear),
            "equity_input_identity": evidence.identity,
            "calendar_ready": calendar_ready,
            "equity_coverage_ready": bool(evidence.clear),
            "missing_input_reasons": missing,
            "raw_amount_multiplier": 1000,
            "current_metadata_not_used": True,
            "legal_settlement_coverage_certified": False,
            "sample_scope": "first_signal_day_and_61_day_prefix_per_year",
        },
    )
    return {
        "research_conclusion": "preflight_ready" if ready else "input_limited",
        "can_start_probe": ready,
        "coverage_status": "sampled_not_full_history",
        "missing_input_reasons": missing,
        "reason": "start_conditions_present_full_checks_in_probe"
        if ready
        else "missing_explicit_equity_clearance_or_calendar_warmup",
        "recommendation_ready": False,
    }


def frozen_contract_source_fields() -> tuple[str, ...]:
    """Expose just the six fixed dataset names without a configurable research surface."""
    from mystery_quant.selection.adaptive_short_contract import SOURCE_FIELDS

    return tuple(SOURCE_FIELDS)


def _compute_month(
    repository: DataRepository,
    calendar: tuple[date, ...],
    evidence: EquityEvidence,
    start: date,
    end: date,
    directory: Path,
    check: Callable[[], None],
    global_market: pd.DataFrame | None = None,
    budget: StageBudget | None = None,
) -> dict[str, Any]:
    dates = tuple(day for day in calendar if start <= day <= end)
    after = [day for day in calendar if day > end][:5]
    horizon = after[-1] if after else end
    prefix = [day for day in calendar if day < start][-61:]
    begin = prefix[0] if prefix else start
    if global_market is None:
        market, market_sources = read_market_inputs(repository, calendar, begin, horizon, check)
    else:
        market, market_sources = global_market, []
    features, raw, obs, sources = month_features(
        repository, calendar, market, start, horizon, check
    )
    sources += market_sources
    if features.empty:
        features = pd.DataFrame(
            columns=[
                "signal_date",
                "ts_code",
                "qualified",
                "e3",
                "e20_prev",
                "liquidity_previous20",
                "quality_reason",
            ]
        )
    signals = features.loc[features.signal_date.between(start, end)].copy()
    candidates = freeze_candidates(signals)
    intents = [intent for bp in COSTS for intent in freeze_intents(candidates, bp)]
    sessions = make_sessions(raw, obs, calendar, evidence)
    close_rows = features
    suffix_cache: dict[tuple[str, str], tuple[dict[date, SurgeV2Session], pd.DataFrame]] = {}

    def session_for(code: str, day: date) -> SurgeV2Session:
        nonlocal close_rows
        if day in sessions:
            return sessions[day]
        key = (code, day.strftime("%Y-%m"))
        if key not in suffix_cache:
            check()
            lo, hi = month_bounds(day, CUTOFF)
            previous = [value for value in calendar if value < lo][-61:]
            first = previous[0] if previous else lo
            m, ms = read_market_inputs(repository, calendar, first, hi, check)
            f, r, o, ss = month_features(repository, calendar, m, lo, hi, check, code)
            sources.extend(ss + ms)
            suffix_cache[key] = make_sessions(r, o, calendar, evidence), f
            close_rows = pd.concat([close_rows, f], ignore_index=True).drop_duplicates(
                ["signal_date", "ts_code"], keep="first"
            )
        return suffix_cache[key][0].get(day, SurgeV2Session(day, {}, {}))

    events, execution = [], []
    for intent in intents:
        check()

        def get_session(day: date, code: str = intent.ts_code) -> SurgeV2Session:
            return session_for(code, day)

        class CloseLookup(dict[date, tuple[float | None, str]]):
            def get(self, key: date, default: Any = None, code: str = intent.ts_code) -> Any:
                frame = close_rows.loc[close_rows.signal_date.eq(key) & close_rows.ts_code.eq(code)]
                if frame.empty:
                    return default
                row = frame.iloc[0]
                return (None if pd.isna(row.e3) else float(row.e3), str(row.state))

        event, records = replay_event(intent, calendar, get_session, CloseLookup(), check)
        event["signal_state"] = str(
            candidates.loc[
                candidates.signal_date.eq(intent.signal_date)
                & candidates.ts_code.eq(intent.ts_code)
                & candidates.variant.eq(intent.variant),
                "state",
            ].iloc[0]
        )
        events.append(event)
        execution.extend(records)
    check()
    directory.mkdir(parents=True)

    def save(name: str, frame: pd.DataFrame) -> None:
        _csv(directory / name, frame, budget)

    save("features.csv.gz", signals)
    save("market-state.csv.gz", market.loc[market.trade_date.between(start, end)])
    save("signals.csv.gz", candidates)
    save(
        "intents.csv.gz",
        pd.DataFrame(
            [asdict(value) for value in intents],
            columns=list(asdict(intents[0])) if intents else list(EVENT_COLUMNS[:10]),
        ),
    )
    save(
        "execution.csv.gz",
        pd.DataFrame(
            execution,
            columns=sorted({key for record in execution for key in record})
            if execution
            else ["event_id", "trade_date"],
        ),
    )
    event_frame = pd.DataFrame(events).reindex(columns=EVENT_COLUMNS)
    save("events.csv.gz", event_frame)
    labels = event_frame[
        ["event_id", "signal_date", "exit_date", "status", "net_return", "equity_evidence"]
    ].copy()
    labels["mature_as_of"] = labels.exit_date.where(labels.status.eq("resolved"))
    labels["planned_d5_exit_date"] = [
        calendar[calendar.index(day) + 5] if calendar.index(day) + 5 < len(calendar) else None
        for day in labels.signal_date
    ]
    save("labels.csv.gz", labels)
    save(
        "costs.csv.gz",
        event_frame[
            [
                "event_id",
                "gross_cents",
                "impact_cents",
                "cash_fees_cents",
                "cash_net_cents",
                "net_cents",
            ]
        ],
    )
    unknown = set(signals.loc[signals.quality_reason.eq("input_unknown"), "signal_date"])
    for day in dates:
        if not signals.signal_date.eq(day).any():
            unknown.add(day)
    metadata = {
        "sources": sources,
        "unknown_dates": [day.isoformat() for day in sorted(unknown)],
        "signal_dates": [day.isoformat() for day in dates],
        "events": len(events),
    }
    if budget is None:
        atomic_json(directory / "block.json", metadata)
    else:
        budget.write_json(directory / "block.json", metadata)
    check()
    return metadata


def _probe(
    repository: DataRepository,
    calendar: tuple[date, ...],
    evidence: EquityEvidence,
    work: Path,
    identity: dict[str, Any],
    check: Callable[[], None],
    progress: ProgressCallback | None,
    budget: StageBudget,
) -> dict[str, Any]:
    checkpoint = work / "checkpoint.json"
    state = _json(checkpoint) if checkpoint.exists() else {"identity": identity, "blocks": {}}
    if state["identity"] != identity:
        raise AdaptiveIdentityError("probe checkpoint identity changed")
    prior_usage = state.get("resources", {})
    if budget.prior < prior_usage.get("elapsed_seconds", 0):
        raise AdaptiveIdentityError("probe resource history was reduced")
    cache = work / "market-cache.csv.gz"
    if "market" not in state:
        before = [day for day in calendar if day < date(YEARS[0], 1, 1)][-61:]
        tail = [day for day in calendar if day > date(YEARS[-1], 12, 31)][:5]
        begin = before[0] if before else date(YEARS[0], 1, 1)
        horizon = tail[-1] if tail else date(YEARS[-1], 12, 31)
        global_market, sources = read_market_inputs(repository, calendar, begin, horizon, check)
        temporary = cache.with_name("market-cache-" + uuid4().hex + ".csv.gz")
        _csv(temporary, global_market, budget)
        replace_with_sharing_retry(temporary, cache)
        state["market"] = {"files": {cache.name: file_fingerprint(cache)}, "sources": sources}
        state["resources"] = budget.snapshot()
        budget.write_json(checkpoint, state)
    else:
        _verify_files(work, state["market"]["files"], check)
        _verify_sources(repository, state["market"]["sources"], check)
        global_market = pd.read_csv(cache, float_precision="round_trip")
        global_market["trade_date"] = pd.to_datetime(global_market.trade_date).dt.date
    for name, block in state["blocks"].items():
        _verify_files(work / "blocks" / name, block["files"], check)
        _verify_sources(repository, block["sources"], check)
    tasks = [
        (date(year, month, 1), month_bounds(date(year, month, 1), CUTOFF)[1])
        for year in YEARS
        for month in range(1, 13)
    ]
    for index, (start, end) in enumerate(tasks):
        name = start.strftime("%Y-%m")
        if name not in state["blocks"]:
            partial = work / ("partial-" + name + "-" + uuid4().hex)
            metadata = _compute_month(
                repository, calendar, evidence, start, end, partial, check, global_market, budget
            )
            destination = work / "blocks" / name
            destination.parent.mkdir(exist_ok=True)
            # 未登记的完整块也需重新核对，不以目录存在冒充可跳过检查点。
            if destination.exists():
                replace_with_sharing_retry(
                    destination, work / ("orphan-" + name + "-" + uuid4().hex)
                )
            replace_with_sharing_retry(partial, destination)
            metadata["files"] = {
                path.name: file_fingerprint(path) for path in destination.iterdir()
            }
            state["blocks"][name] = metadata
            state["resources"] = budget.snapshot()
            budget.write_json(checkpoint, state)
        if progress:
            progress(
                ProgressUpdate("adaptive-short", "probe", index + 1, len(tasks), "month", name)
            )
    frames: list[pd.DataFrame] = []
    all_sources: list[dict[str, Any]] = list(state["market"]["sources"])
    unknown_dates: set[date] = set()
    dates: list[date] = []
    for name, block in state["blocks"].items():
        check()
        frame = pd.read_csv(work / "blocks" / name / "events.csv.gz", float_precision="round_trip")
        for column in ("signal_date", "entry_date", "exit_date"):
            frame[column] = pd.to_datetime(frame[column], errors="raise").dt.date
        frames.append(frame)
        all_sources.extend(block["sources"])
        unknown_dates.update(date.fromisoformat(value) for value in block["unknown_dates"])
        dates.extend(date.fromisoformat(value) for value in block["signal_dates"])
    events = pd.concat(frames, ignore_index=True)
    if events.event_id.duplicated().any():
        raise ValueError("adaptive duplicate event identity")
    resolved = events.loc[events.status.eq("resolved")]
    if (
        not (resolved.gross_cents - resolved.impact_cents - resolved.cash_fees_cents)
        .eq(resolved.net_cents)
        .all()
    ):
        raise ValueError("adaptive aggregate cash attribution mismatch")
    metrics = summarize(events, tuple(sorted(set(dates))), unknown_dates)
    _csv(work / "date-batches.csv.gz", pd.DataFrame(metrics.pop("date_batches")), budget)
    budget.write_json(work / "metrics.json", metrics)
    budget.write_json(work / "consumed-sources.json", {"sources": all_sources})
    _verify_sources(repository, all_sources, check)
    for name, block in state["blocks"].items():
        _verify_files(work / "blocks" / name, block["files"], check)
    return {
        "research_conclusion": metrics["research_conclusion"],
        "can_start_probe": False,
        "recommendation_ready": False,
        "continuous_account_implemented": False,
        "cash_attribution_verified": True,
        "cost_sets_compared": {
            "identical_intents": set(
                events.loc[events.cost_bp.eq(10), "event_id"].str.rsplit("-", n=1).str[0]
            )
            == set(events.loc[events.cost_bp.eq(25), "event_id"].str.rsplit("-", n=1).str[0]),
            "difference_is_not_pure_fee_attribution": True,
            "identical_fills_and_quantities": events.loc[
                events.cost_bp.eq(10),
                [
                    "signal_date",
                    "ts_code",
                    "variant",
                    "quantity",
                    "entry_date",
                    "exit_date",
                    "status",
                ],
            ]
            .sort_values(["signal_date", "ts_code", "variant"])
            .reset_index(drop=True)
            .equals(
                events.loc[
                    events.cost_bp.eq(25),
                    [
                        "signal_date",
                        "ts_code",
                        "variant",
                        "quantity",
                        "entry_date",
                        "exit_date",
                        "status",
                    ],
                ]
                .sort_values(["signal_date", "ts_code", "variant"])
                .reset_index(drop=True)
            ),
        },
        "history_seen_before": True,
    }


def _publish(
    work: Path,
    destination: Path,
    decision: dict[str, Any],
    stage: str,
    budget: StageBudget,
    check: Callable[[], None],
) -> dict[str, Any]:
    save = (
        atomic_json if decision["research_conclusion"] == "budget_exceeded" else budget.write_json
    )
    decision.update(
        execution_status="completed",
        stage=stage,
        resources=budget.snapshot(),
        exit_zero_is_not_strategy_pass=True,
    )
    save(work / "decision.json", decision)
    (work / "report.md").write_text(
        f"# adaptive-short V1 {stage}\n\n结论: {decision['research_conclusion']}。\n\n"
        "本轮为已见历史上的日线开盘代理、独立事件诊断; 不代表连续账户或可交易结论。\n"
        "完整费用与未知状态保留; 退出码零只表示停止报告完整。\n",
        encoding="utf-8",
    )
    manifest = {}
    stopped = decision["research_conclusion"] == "budget_exceeded"
    # 触限后只发布小型停止原件，不再扫描或摘要未完成的大产物。
    files = [work / "decision.json", work / "report.md"] if stopped else work.rglob("*")
    for path in files:
        if path.is_file() and path.name != "manifest.json":
            check()
            manifest[path.relative_to(work).as_posix()] = file_fingerprint(path)
            check()
    decision["resources"] = budget.snapshot()
    save(work / "decision.json", decision)
    manifest["decision.json"] = file_fingerprint(work / "decision.json")
    save(work / "manifest.json", {"files": manifest, "partial_artifacts_verified": not stopped})
    check()
    replace_with_sharing_retry(work, destination)
    return {**decision, "output_dir": str(destination)}


def run_adaptive_short(
    repository: DataRepository,
    research_id: str,
    *,
    project_root: Path,
    preflight_only: bool = False,
    resume: bool = False,
    progress: ProgressCallback | None = None,
    evidence: EquityEvidence | None = None,
    equity_input: Path | None = None,
) -> dict[str, Any]:
    """Freeze identity and atomically publish a preflight or a bounded independent probe.

    Explicit evidence injection is for offline fixtures; the CLI always consumes
    the existing partial historical register. Completed stages refuse overwrite.
    """
    validate_id(research_id)
    if evidence is not None and equity_input is not None:
        raise AdaptiveIdentityError("fixture evidence and equity input are mutually exclusive")
    root = project_root / "outputs" / "adaptive_short_v1" / research_id
    root.mkdir(parents=True, exist_ok=True)
    stage = "preflight" if preflight_only else "probe"
    work, destination = root / ".work" / stage, root / stage
    with SingleWriterLock(root / "research.lock"):
        if destination.exists():
            raise AdaptiveIdentityError("completed adaptive stage refuses overwrite")
        if work.exists() and not resume:
            raise AdaptiveIdentityError("incomplete adaptive stage requires resume")
        if resume and not work.exists():
            raise AdaptiveIdentityError("no adaptive stage checkpoint to resume")
        if resume and not (root / ".work" / f"{stage}-resources.json").is_file():
            raise AdaptiveIdentityError("adaptive stage resource history missing")
        work.mkdir(parents=True, exist_ok=True)
        budget = StageBudget(root, stage, 1800 if preflight_only else 7200)
        decision: dict[str, Any]
        try:
            with budget:
                supplied = (
                    evidence
                    if evidence is not None
                    else load_registered_evidence(project_root, equity_input)
                )
                contract = frozen_contract(project_root, supplied)
                calendar = repository.get_trading_dates(end_date=CUTOFF)
                if not calendar or tuple(sorted(set(calendar))) != calendar:
                    raise ValueError("adaptive calendar empty or unordered")
                get_identity = getattr(repository, "get_source_identity", None)
                identity = {
                    "contract": digest(contract),
                    "code": code_identity(project_root),
                    "calendar": digest([day.isoformat() for day in calendar]),
                    "source_metadata_hint": get_identity() if get_identity else None,
                }
                frozen = root / "contract.json"
                payload = {"contract": contract, "identity": identity}
                handoff = root / "handoff" / "frozen-request.json"
                if handoff.is_file():
                    requested = _json(handoff)
                    if (
                        digest(requested["contract"]) != identity["contract"]
                        or requested["code"] != identity["code"]
                        or requested["research_id"] != research_id
                    ):
                        raise AdaptiveIdentityError("adaptive frozen handoff changed")
                if frozen.exists() and _json(frozen) != json.loads(json.dumps(payload)):
                    raise AdaptiveIdentityError("frozen adaptive contract identity changed")
                if not frozen.exists():
                    budget.write_json(frozen, payload)
                budget.write_json(work / "contract.json", payload)
                budget.check()
                if preflight_only:
                    decision = _preflight(
                        repository, calendar, supplied, work, budget.check, budget
                    )
                    _verify_sources(
                        repository, _json(work / "consumed-sources.json")["sources"], budget.check
                    )
                else:
                    prior = root / "preflight" / "decision.json"
                    if prior.is_file():
                        _verify_files(
                            root / "preflight",
                            _json(root / "preflight" / "manifest.json")["files"],
                            budget.check,
                        )
                    if not prior.is_file() or not _json(prior).get("can_start_probe"):
                        raise AdaptiveIdentityError("probe requires a ready completed preflight")
                    _verify_sources(
                        repository,
                        _json(root / "preflight" / "consumed-sources.json")["sources"],
                        budget.check,
                    )
                    decision = _probe(
                        repository,
                        calendar,
                        supplied,
                        work,
                        identity,
                        budget.check,
                        progress,
                        budget,
                    )
                if identity["code"] != code_identity(project_root):
                    raise AdaptiveIdentityError("adaptive source code changed during stage")
                if digest(frozen_contract(project_root, supplied)) != identity["contract"]:
                    raise AdaptiveIdentityError("adaptive documents changed during stage")
                if (
                    evidence is None
                    and load_registered_evidence(project_root, equity_input).to_dict()
                    != supplied.to_dict()
                ):
                    raise AdaptiveIdentityError("adaptive equity input changed during stage")
                if get_identity and get_identity() != identity["source_metadata_hint"]:
                    raise AdaptiveIdentityError("adaptive database identity changed during stage")
                budget.check()
                return _publish(work, destination, decision, stage, budget, budget.check)
        except (KeyboardInterrupt, AdaptiveBudgetExceeded) as exc:
            if budget.failure:
                raise OSError("resource observation failed") from None
            if not budget.reason and not isinstance(exc, AdaptiveBudgetExceeded):
                atomic_json(
                    root / ".work" / f"{stage}-interruption.json",
                    {"execution_status": "interrupted", "resources": budget.snapshot()},
                )
                raise
            decision = {
                "research_conclusion": "budget_exceeded",
                "can_start_probe": False,
                "recommendation_ready": False,
                "budget_reason": budget.reason,
            }
        return _publish(work, destination, decision, stage, budget, lambda: None)
