"""V2 monthly event research with explicit proxy scope and recoverable pauses."""

from __future__ import annotations

import errno
import json
from contextlib import nullcontext, suppress
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pandas as pd

from mystery_quant.backtest.adaptive_short_events import replay_event
from mystery_quant.backtest.adaptive_short_mechanism import diagnostic_event
from mystery_quant.config import AdaptiveShortResources
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.adaptive_short import (
    make_sessions,
    month_bounds,
    month_features,
    read_market,
)
from mystery_quant.dataset.artifacts import (
    file_fingerprint,
    replace_with_sharing_retry,
)
from mystery_quant.research.adaptive_short_mechanism_statistics import (
    mechanism_summary,
    report_text,
)
from mystery_quant.research.adaptive_short_runtime import (
    AdaptiveBudgetExceeded,
    StageBudget,
    atomic_json,
)
from mystery_quant.research.adaptive_short_saved_review import (
    load_events,
    read_json,
    validate_proxy_events,
    verify_files,
)
from mystery_quant.research.provenance import code_identity as code_identity
from mystery_quant.research.provenance import verify_sources as _verify_sources
from mystery_quant.selection.adaptive_short import freeze_candidates
from mystery_quant.selection.adaptive_short_contract import (
    COSTS,
    CUTOFF,
    YEARS,
    AdaptiveIdentityError,
    digest,
    frozen_contract,
    validate_id,
)
from mystery_quant.strategies.adaptive_short import AdaptiveIntent, freeze_intents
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
    "entry_reason",
    "exit_reason",
    "trigger_date",
    "holding_sessions",
    "blocked_days",
    "execution_unknown",
    "path_unknown",
    "entry_quote_cents",
    "exit_quote_cents",
    "entry_effective_cents",
    "exit_effective_cents",
    "entry_factor",
    "exit_factor",
    "factor_changed",
    "factor_window_missing",
    "entry_notional_cents",
    "price_label_status",
    "price_repair_label",
    "impact_estimate_cents",
    "cash_fee_estimate_cents",
    "buy_fee_components",
    "sell_fee_components",
    "impact_ratio",
    "cash_fee_ratio",
    "cost_adjusted_proxy",
    "event_proxy_pnl_yuan",
    "batch_proxy_contribution",
    "signal_state",
)


def _preflight(
    repository: DataRepository, calendar: tuple[date, ...], work: Path, budget: StageBudget
) -> dict[str, Any]:
    samples, sources = {}, []
    any_window = False
    for year in YEARS:
        dates = [day for day in calendar if day.year == year]
        prefix = [day for day in calendar if dates and day < dates[0]][-61:]
        record: dict[str, Any] = {"market_dates": len(dates), "warmup_dates": len(prefix)}
        if dates:
            begin = prefix[0] if prefix else dates[0]
            market, ms = read_market(repository, calendar, begin, dates[0], budget.check)
            features, raw, _, ss = month_features(
                repository, calendar, market, dates[0], dates[0], budget.check
            )
            sources.extend(ms + ss)
            record["raw_rows"] = {name: len(frame) for name, frame in raw.items()}
            record["qualification_counts"] = (
                features.quality_reason.value_counts().to_dict() if len(features) else {}
            )
            any_window |= len(prefix) >= 61 and bool(len(features) and features.input_known.any())
        samples[str(year)] = record
    atomic_json(
        work / "inputs.json", {"samples": samples, "scope": "first_day_samples_not_full_coverage"}
    )
    atomic_json(work / "consumed-sources.json", {"sources": sources})
    return {
        "research_conclusion": "preflight_ready" if any_window else "input_limited",
        "can_start_probe": any_window,
        "sample_coverage": samples,
    }


def _compute_month(
    repository: DataRepository,
    calendar: tuple[date, ...],
    market: pd.DataFrame,
    start: date,
    end: date,
    directory: Path,
    budget: StageBudget,
    mode: str,
) -> dict[str, Any]:
    days = tuple(day for day in calendar if start <= day <= end)
    suffix = [day for day in calendar if day > end][:5]
    horizon = suffix[-1] if suffix else end
    if days:
        features, raw, observations, sources = month_features(
            repository, calendar, market, start, horizon, budget.check
        )
    else:
        features, raw, observations, sources = pd.DataFrame(), {}, {}, []
    signals = (
        features.loc[features.signal_date.between(start, end)].copy()
        if len(features)
        else pd.DataFrame()
    )
    candidates = freeze_candidates(signals) if len(signals) else pd.DataFrame()
    intents = (
        [intent for bp in COSTS for intent in freeze_intents(candidates, bp)]
        if len(candidates)
        else []
    )
    unknown = (
        set(signals.loc[signals.quality_reason.eq("input_unknown"), "signal_date"])
        if len(signals)
        else set(days)
    )
    observed = set(signals.signal_date) if len(signals) else set()
    unknown.update(day for day in days if day not in observed)
    if len(signals):
        known_by_date = signals.groupby("signal_date").input_known.any()
        unknown.update(known_by_date.index[~known_by_date])
    codes = {intent.ts_code for intent in intents}
    active_days = {
        day
        for intent in intents
        for day in calendar[calendar.index(intent.signal_date) + 1 :]
        if day <= horizon
    }
    # 全市场冻结候选后再缩小执行对象范围，避免为全市场历史创建对象。
    narrow = {
        name: frame.loc[frame.ts_code.isin(codes) & frame.trade_date.isin(active_days)].copy()
        for name, frame in raw.items()
    }
    sessions = make_sessions(narrow, observations, calendar) if intents else {}
    close_lookup = (
        {
            (r.ts_code, r.signal_date): (
                None if pd.isna(r.e3) else float(cast(Any, r.e3)),
                str(r.state),
            )
            for r in features.loc[features.ts_code.isin(codes)].itertuples(name="Feature")
        }
        if len(features)
        else {}
    )
    state_lookup = (
        {(r.ts_code, r.signal_date): str(r.state) for r in candidates.itertuples()}
        if len(candidates)
        else {}
    )
    del features, raw, observations, narrow
    budget.check()
    suffix_cache: dict[tuple[str, str], dict[date, SurgeV2Session]] = {}

    def session_for(code: str, day: date) -> SurgeV2Session:
        if day <= horizon:
            return sessions.get(day, SurgeV2Session(day, {}, {}))
        key = (code, day.strftime("%Y-%m"))
        if key not in suffix_cache:
            lo, hi = month_bounds(day, CUTOFF)
            prefix = [value for value in calendar if value < lo][-61:]
            begin = prefix[0] if prefix else lo
            m, ms = read_market(repository, calendar, begin, hi, budget.check)
            f, r, o, ss = month_features(repository, calendar, m, lo, hi, budget.check, code)
            sources.extend(ms + ss)
            suffix_cache[key] = make_sessions(r, o, calendar)
            if len(suffix_cache) > 8:
                suffix_cache.pop(next(iter(suffix_cache)))
            if len(f):
                close_lookup.update(
                    {
                        (code, item.signal_date): (
                            None if pd.isna(item.e3) else float(cast(Any, item.e3)),
                            str(item.state),
                        )
                        for item in f.itertuples()
                    }
                )
        return suffix_cache[key].get(day, SurgeV2Session(day, {}, {}))

    class CloseLookup(dict[date, tuple[float | None, str]]):
        def __init__(self, code: str) -> None:
            super().__init__()
            self.code = code

        def get(self, key: date, default: Any = None) -> Any:
            return close_lookup.get((self.code, key), default)

    events, execution = [], []
    positions = {day: i for i, day in enumerate(calendar)}
    for intent in intents:
        budget.check()

        def get_session(day: date, code: str = intent.ts_code) -> SurgeV2Session:
            return session_for(code, day)

        if mode == "fixed_d1_d5":
            event = diagnostic_event(intent, calendar, sessions, calendar_positions=positions)
        else:
            event, records = replay_event(
                intent,
                calendar,
                get_session,
                CloseLookup(intent.ts_code),
                budget.check,
            )
            execution.extend(records)
        event["signal_state"] = state_lookup[(intent.ts_code, intent.signal_date)]
        events.append(event)
    directory.mkdir(parents=True)
    budget.write_csv(
        directory / "events.csv.gz", pd.DataFrame(events).reindex(columns=EVENT_COLUMNS)
    )
    budget.write_csv(
        directory / "intents.csv.gz",
        pd.DataFrame(
            [asdict(i) for i in intents], columns=list(AdaptiveIntent.__dataclass_fields__)
        ),
    )
    budget.write_csv(
        directory / "execution.csv.gz",
        pd.DataFrame(
            execution,
            columns=sorted({k for r in execution for k in r})
            if execution
            else ["event_id", "trade_date"],
        ),
    )
    budget.write_csv(directory / "signals.csv.gz", candidates)
    budget.write_csv(
        directory / "quality.csv.gz",
        signals[["signal_date", "ts_code", "quality_reason"]]
        if len(signals)
        else pd.DataFrame(columns=["signal_date", "ts_code", "quality_reason"]),
    )
    return {
        "sources": sources,
        "unknown_dates": [d.isoformat() for d in sorted(unknown)],
        "signal_dates": [d.isoformat() for d in days],
        "events": len(events),
        "selection_quality_counts": signals.quality_reason.value_counts().to_dict()
        if len(signals)
        else {},
    }


def _consumed(work: Path) -> list[dict[str, Any]]:
    checkpoint = work / "checkpoint.json"
    if not checkpoint.exists():
        path = work / "consumed-sources.json"
        return read_json(path)["sources"] if path.exists() else []
    state = read_json(checkpoint)
    return list(state.get("market", {}).get("sources", [])) + [
        source for block in state["blocks"].values() for source in block["sources"]
    ]


def _probe(
    repository: DataRepository,
    calendar: tuple[date, ...],
    work: Path,
    identity: dict[str, Any],
    budget: StageBudget,
    progress: ProgressCallback | None,
    mode: str,
) -> dict[str, Any]:
    checkpoint = work / "checkpoint.json"
    state = read_json(checkpoint) if checkpoint.exists() else {"identity": identity, "blocks": {}}
    if state["identity"] != identity:
        raise AdaptiveIdentityError("probe checkpoint computation identity changed")
    if budget.prior + 0.001 < state.get("resources", {}).get("elapsed_seconds", 0):
        raise AdaptiveIdentityError("probe resource history missing or reduced")
    cache = work / "market-cache.csv.gz"
    if "market" not in state:
        before = [day for day in calendar if day < date(YEARS[0], 1, 1)][-61:]
        tail = [day for day in calendar if day > date(YEARS[-1], 12, 31)][:5]
        begin = before[0] if before else date(YEARS[0], 1, 1)
        horizon = tail[-1] if tail else date(YEARS[-1], 12, 31)
        market, sources = read_market(repository, calendar, begin, horizon, budget.check)
        budget.write_csv(cache, market)
        state["market"] = {"files": {cache.name: file_fingerprint(cache)}, "sources": sources}
        state["resources"] = budget.snapshot()
        budget.write_json(checkpoint, state)
    else:
        verify_files(work, state["market"]["files"])
        market = pd.read_csv(cache, float_precision="round_trip")
        market["trade_date"] = pd.to_datetime(market.trade_date).dt.date
    for name, block in state["blocks"].items():
        verify_files(work / "blocks" / name, block["files"])
    tasks = [
        (date(year, month, 1), month_bounds(date(year, month, 1), CUTOFF)[1])
        for year in YEARS
        for month in range(1, 13)
    ]
    for index, (start, end) in enumerate(tasks):
        name = start.strftime("%Y-%m")
        if name not in state["blocks"]:
            partial = work / ("partial-" + name + "-" + uuid4().hex)
            block = _compute_month(repository, calendar, market, start, end, partial, budget, mode)
            destination = work / "blocks" / name
            destination.parent.mkdir(exist_ok=True)
            if destination.exists():
                replace_with_sharing_retry(
                    destination, work / ("orphan-" + name + "-" + uuid4().hex)
                )
            replace_with_sharing_retry(partial, destination)
            block["files"] = {p.name: file_fingerprint(p) for p in destination.iterdir()}
            state["blocks"][name] = block
            state["resources"] = budget.snapshot()
            budget.write_json(checkpoint, state)
        if progress:
            progress(
                ProgressUpdate("adaptive-short-v2", mode, index + 1, len(tasks), "month", name)
            )
    frames: list[pd.DataFrame] = []
    dates: list[date] = []
    unknown: set[date] = set()
    for name, block in sorted(state["blocks"].items()):
        budget.check()
        verify_files(work / "blocks" / name, block["files"])
        frame = load_events(work / "blocks" / name / "events.csv.gz")
        if len(frame) != block["events"]:
            raise AdaptiveIdentityError("month event count mismatch")
        frames.append(frame)
        dates.extend(date.fromisoformat(d) for d in block["signal_dates"])
        unknown.update(date.fromisoformat(d) for d in block["unknown_dates"])
    events = pd.concat(frames, ignore_index=True)
    validate_proxy_events(events)
    metrics = mechanism_summary(events, tuple(sorted(dates)), unknown)
    metrics["selection_quality_by_month"] = {
        name: block.get("selection_quality_counts", {}) for name, block in state["blocks"].items()
    }
    metrics.update(research_mode=mode, dynamic_exit_evaluated=mode == "dynamic_exit")
    budget.write_csv(work / "date-batches.csv.gz", pd.DataFrame(metrics.pop("date_batches")))
    budget.write_json(work / "metrics.json", metrics)
    budget.write_json(
        work / "consumed-sources.json",
        {"sources": _consumed(work), "raw_revalidated_at_publish": False},
    )
    return {
        "research_conclusion": metrics["research_conclusion"],
        "coverage": metrics["coverage"],
        "months": len(state["blocks"]),
    }


def _publish(
    work: Path, destination: Path, decision: dict[str, Any], budget: StageBudget, mode: str
) -> dict[str, Any]:
    decision.update(
        execution_status="completed",
        research_mode=mode,
        research_basis="adjusted_price_proxy",
        contract_version="adaptive_short_v2",
        resources=budget.snapshot(),
    )
    budget.write_json(work / "decision.json", decision)
    sources = {
        "raw_revalidated_at_publish": False,
        "input_content_hashed_on_consumption": True,
        "metadata_is_content_proof": False,
        "source_change_checks": decision.get("source_change_checks", []),
    }
    metrics_path = work / "metrics.json"
    text = (
        report_text(read_json(metrics_path), mode, sources)
        if metrics_path.exists()
        else "# adaptive-short V2 预检\n\n" + json.dumps(decision, ensure_ascii=False, indent=2)
    )
    (work / "report.md").write_text(text, "utf-8")
    budget.check()
    manifest = {}
    for path in work.rglob("*"):
        if path.is_file() and path.name != "manifest.json":
            budget.check()
            manifest[path.relative_to(work).as_posix()] = file_fingerprint(path)
    budget.write_json(work / "manifest.json", {"files": manifest})
    budget.check()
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
    resources: AdaptiveShortResources | None = None,
    research_mode: str = "dynamic_exit",
) -> dict[str, Any]:
    """Run V2 without announcements; old V1 workspaces cannot be resumed in place."""
    validate_id(research_id)
    if research_mode not in ("dynamic_exit", "fixed_d1_d5"):
        raise ValueError("invalid adaptive research mode")
    root = project_root / "outputs/adaptive_short_v2" / research_id
    stage = "preflight" if preflight_only else "probe"
    work, destination = root / ".work" / stage, root / stage
    if resume and not work.exists():
        raise AdaptiveIdentityError("no V2 workspace to resume; V1 cannot resume in place")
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
                    "code": code_identity(project_root),
                    "calendar": digest([d.isoformat() for d in calendar]),
                    "mode": research_mode,
                }
                get_hint = getattr(repository, "get_source_identity", lambda: None)
                hint = get_hint()
                frozen = root / "contract.json"
                changes = []
                if frozen.exists():
                    previous = read_json(frozen)
                    if previous["identity"] != identity:
                        raise AdaptiveIdentityError("V2 computation identity changed")
                    if previous["source_metadata_hint"] != hint:
                        sources = _consumed(work)
                        prior = root / "preflight/consumed-sources.json"
                        if prior.exists():
                            sources += read_json(prior)["sources"]
                        _verify_sources(repository, sources, budget)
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
                    # 预检是可选的快速检查，不作为零缺失或样本数放行闸门。
                    decision = _probe(
                        repository, calendar, work, identity, budget, progress, research_mode
                    )
                if code_identity(project_root) != identity["code"]:
                    raise AdaptiveIdentityError("computation code changed during run")
                end_hint = get_hint()
                if end_hint != hint:
                    sources = _consumed(work)
                    _verify_sources(repository, sources, budget)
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
                return _publish(work, destination, decision, budget, research_mode)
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
                "research_mode": research_mode,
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
