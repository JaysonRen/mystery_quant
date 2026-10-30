"""Bounded compare/evaluate runs and independent saved-ledger verification."""

from __future__ import annotations

import csv
import gc
import gzip
from contextlib import ExitStack, nullcontext
from dataclasses import asdict
from datetime import date, datetime
from decimal import Decimal
from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.backtest.capital_growth import (
    TABLE_COLUMNS,
    GrowthDayLedger,
    mark_close,
    match_window,
)
from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository, DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.artifacts import replace_with_sharing_retry, source_frame_hash
from mystery_quant.dataset.capital_growth import GrowthInputs, month_dates
from mystery_quant.dataset.capital_growth_artifacts import (
    clean,
    file_hash,
    read_csv,
    read_json,
    restore_state,
    seal,
    verify,
    write_csv,
    write_json,
    write_text,
)
from mystery_quant.model.capital_growth import (
    GrowthFitUnavailable,
    GrowthTrainingData,
    calibration_from_evidence,
    fit_month,
    load_model,
    monthly_split,
    validate_features,
)
from mystery_quant.research.capital_growth_compat import (
    publish_upgrade,
    runtime_identity,
    validate_day_epoch,
    validate_model,
    validate_retained,
)
from mystery_quant.research.capital_growth_runtime import GrowthPaused, GrowthRuntime
from mystery_quant.research.capital_growth_statistics import (
    account_metrics,
    paired_bootstrap,
    return_tables,
    select_candidate,
)
from mystery_quant.research.provenance import code_identity
from mystery_quant.selection.capital_growth_contract import (
    CANDIDATES,
    CAPITALS,
    FEATURES,
    KEYS,
    SCENARIOS,
    TZ,
    GrowthAccountState,
    GrowthContract,
    GrowthError,
    GrowthPlan,
    digest,
    recipe_parts,
    validate_id,
)
from mystery_quant.strategies.capital_growth import (
    effective_price,
    fees,
    freeze_plan,
    rank_candidates,
    reference_quantities,
    round_money,
)


def computation_identity(project: Path) -> dict[str, Any]:
    """Bind relevant computation ASTs and all required dependency versions."""
    result: dict[str, Any] = code_identity(project, "mystery_quant.research.capital_growth")
    result["dependency:lightgbm"] = version("lightgbm")
    return result


def restore_plan(value: dict[str, Any] | None) -> GrowthPlan | None:
    """Recover overnight plans without using JSON key order as feature order."""
    if value is None:
        return None
    value = dict(value)
    value["signal_date"] = date.fromisoformat(value["signal_date"])
    value["execution_date"] = (
        date.fromisoformat(value["execution_date"]) if value["execution_date"] else None
    )
    value["buys"] = tuple(value["buys"])
    return GrowthPlan(**value)


def _raw_identity(repository: DataRepository) -> dict[str, Any]:
    getter = getattr(repository, "get_source_identity", None)
    return dict(getter()) if callable(getter) else {}


def verify_consumed(
    repository: DataRepository,
    sources: list[dict[str, Any]],
    runtime: GrowthRuntime,
) -> None:
    """On a metadata change, check exactly the already-consumed registered slices."""
    for source in {digest(s): s for s in sources}.values():
        runtime.check()
        start, end = date.fromisoformat(source["start"]), date.fromisoformat(source["end"])
        fields = tuple(source["fields"])
        frame = (
            repository.get_raw_fields(source["dataset"], start, end, fields, source.get("code"))
            if isinstance(repository, DuckDBRepository)
            else repository.get_raw(source["dataset"], start, end, source.get("code"))
        )
        obs = repository.get_partition_observations(source["dataset"], start, end)
        schema = get_table_schema(source["dataset"])
        if (
            source_frame_hash(frame, fields, schema.key_columns) != source["sha256"]
            or source_frame_hash(obs, tuple(obs.columns), ("dataset", "partition_date"))
            != source["observation_sha256"]
        ):
            raise GrowthError("consumed source conflict; preserve run and use a new research id")


def reviewed_stage(research: Path, stage: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Require an intact stage and a successful independently saved current review."""
    root = research / stage
    verify(root)
    pointer = read_json(research / "reviews" / stage / "current.json")
    review = research / "reviews" / stage / validate_id(pointer["review_id"])
    verify(review)
    if pointer["verification_sha256"] != file_hash(review / "verification.json"):
        raise GrowthError("review pointer content mismatch")
    verification = read_json(review / "verification.json")
    if not verification["passed"] or verification["stage_manifest_sha256"] != file_hash(
        root / "manifest.json"
    ):
        raise GrowthError("stage review is missing or incompatible")
    return read_json(root / "selection.json"), verification


def _account_tasks(stage: str, winner: str | None) -> list[tuple[str, int, str]]:
    if stage == "compare":
        recipes = (*CANDIDATES, *(f"liquidity_h{h}" for h in (5, 10, 20)))
        return [(r, c, s) for r in recipes for c in CAPITALS for s in ("base", "impact25")]
    if winner is None:
        raise GrowthError("evaluation requires a unique reviewed candidate")
    route, h = recipe_parts(winner)
    result = [(winner, c, s) for c in CAPITALS for s in SCENARIOS]
    controls = [f"liquidity_h{h}"] + ([f"trend_h{h}"] if route != "trend" else [])
    return result + [(r, c, s) for r in controls for c in CAPITALS for s in ("base", "impact25")]


def _key(task: tuple[str, int, str]) -> str:
    return f"{task[0]}/{task[1]}/{task[2]}"


def _prepare_inputs(
    reader: GrowthInputs,
    work: Path,
    calendar: tuple[date, ...],
    batch_days: int,
    runtime: GrowthRuntime,
    progress: bool,
) -> None:
    for month in sorted({d.strftime("%Y-%m") for d in calendar}):
        runtime.set_context(month=month, model_recipe=None, model_head=None)
        directory = work / "blocks" / month / "input"
        if (directory / "manifest.json").is_file():
            verify(directory)
            continue
        runtime.check()
        if progress:
            logger.info("capital-growth input_month={}", month)
        days = month_dates(calendar, month)
        # 月内小块只改变内存峰值, 不减少日期、股票或历史前缀。
        frames: dict[str, list[pd.DataFrame]] = {
            k: [] for k in ("features", "quality", "market", "signals", "labels")
        }
        first_source = len(reader.sources)
        for lo in range(0, len(days), batch_days):
            block = days[lo : lo + batch_days]
            features, quality, market, signals = reader.signals(block)
            labels = reader.labels(features[list(KEYS)])
            for name, frame in zip(
                frames, (features, quality, market, signals, labels), strict=True
            ):
                frames[name].append(frame)
        for name, parts in frames.items():
            write_csv(directory / f"{name}.csv.gz", pd.concat(parts, ignore_index=True))
        write_json(directory / "consumed-sources.json", {"sources": reader.sources[first_source:]})
        seal(directory)
        runtime.check()


def _all_sources(work: Path, extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources = list(extra)
    for path in sorted((work / "blocks").glob("*/input/consumed-sources.json")):
        sources.extend(read_json(path)["sources"])
    for path in sorted((work / "days").glob("*/consumed-sources.json")):
        if (path.parent / "manifest.json").exists():
            sources.extend(read_json(path)["sources"])
    return list({digest(s): s for s in sources}.values())


def _export_accounts(work: Path, tasks: list[tuple[str, int, str]], runtime: GrowthRuntime) -> None:
    # 每个安全日只保存一份共享包; 最终单次扫描导出所有账户, 避免重复读历史。
    with ExitStack() as stack:
        writers = {}
        for task in tasks:
            root = work / "accounts" / _key(task)
            root.mkdir(parents=True, exist_ok=True)
            for name, columns in TABLE_COLUMNS.items():
                stream = stack.enter_context(
                    gzip.open(root / f"{name}.csv.gz", "wt", encoding="utf-8", newline="")
                )
                writer = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
                writers[(_key(task), name)] = writer
        last = None
        for directory in sorted((work / "days").iterdir()):
            if not (directory / "manifest.json").exists():
                continue
            runtime.check()
            verify(directory)
            last = read_json(directory / "payload.json")
            for account, tables in last["ledgers"].items():
                for name, rows in tables.items():
                    writers[(account, name)].writerows(rows)
    if last:
        for account, state in last["states"].items():
            write_json(work / "accounts" / account / "checkpoint.json", state)


def _summarize(
    work: Path, tasks: list[tuple[str, int, str]], dates: tuple[date, ...], runtime: GrowthRuntime
) -> pd.DataFrame:
    results = []
    for recipe, capital, scenario in tasks:
        runtime.check()
        root = work / "accounts" / _key((recipe, capital, scenario))
        nav, fills, trades, orders = (
            read_csv(root / f"{name}.csv.gz") for name in ("daily-nav", "fills", "trades", "orders")
        )
        metrics = account_metrics(
            nav, fills, trades, orders, capital, dates, scope_complete=_scope_complete(dates)
        )
        results.append(dict(recipe_id=recipe, capital_cents=capital, scenario=scenario, **metrics))
        periods, rolling = return_tables(nav, capital)
        write_csv(root / "period-returns.csv.gz", periods)
        write_csv(root / "doubling-windows.csv.gz", rolling)
    return pd.DataFrame(results)


def _scope_complete(dates: tuple[date, ...]) -> bool:
    """An observed prefix cannot stand in for the frozen multi-year stage."""
    if not dates:
        return False
    if dates[0].year == 2020:
        return dates[0].month == 1 and (dates[-1].year, dates[-1].month) == (2023, 12)
    return (dates[0].year, dates[0].month) == (2024, 1) and dates[-1] == date(2026, 9, 10)


def _comparisons(work: Path, tasks: list[tuple[str, int, str]], runtime: GrowthRuntime) -> None:
    rows = []
    task_set = set(tasks)
    for recipe, capital, scenario in tasks:
        route, h = recipe_parts(recipe)
        if route == "liquidity" or scenario not in ("base", "impact25"):
            continue
        for control in (f"liquidity_h{h}", f"trend_h{h}"):
            if control == recipe or (control, capital, scenario) not in task_set:
                continue
            runtime.check()
            a = read_csv(work / "accounts" / _key((recipe, capital, scenario)) / "daily-nav.csv.gz")
            b = read_csv(
                work / "accounts" / _key((control, capital, scenario)) / "daily-nav.csv.gz"
            )
            rows.append(
                dict(
                    recipe_id=recipe,
                    capital_cents=capital,
                    scenario=scenario,
                    control=control,
                    **paired_bootstrap(a, b),
                )
            )
    write_json(work / "paired-comparisons.json", {"comparisons": rows})


def report_text(selection: dict[str, Any], metrics: pd.DataFrame, stage: str) -> str:
    """Explain software completion independently of proxy economic support."""
    lines = [
        f"# 收益驱动小账户 V1: {stage}",
        "",
        "软件状态: completed。",
        f"经济决定: {selection['economic_decision']}。",
        f"唯一候选: {selection['candidate'] or '无'}。",
        f"挑战目标: {selection['challenge_status']}。",
        "",
        "复权权益与开盘/收盘撮合均为研究代理; 历史年份已有项目级污染, 不能称独立未见样本。",
        "未计真实到账日、股息税及人工执行差异。未知路径不计算完整CAGR; 完成报告不自动启用交易。",
        "",
        "|配方|资金(元)|情景|CAGR|最大回撤|可计算日期|",
        "|---|---:|---|---:|---:|---:|",
    ]
    for r in metrics.to_dict("records"):

        def percent(value: Any) -> str:
            return f"{value:.3%}" if value is not None and pd.notna(value) else "未知"

        lines.append(
            f"|{r['recipe_id']}|{r['capital_cents'] / 100:g}|{r['scenario']}|"
            f"{percent(r['cagr'])}|{percent(r['maximum_drawdown'])}|"
            f"{r['known_dates']}/{r['expected_dates']}|"
        )
    return "\n".join(lines) + "\n"


def run_study(
    repository: DataRepository,
    project: Path,
    output: Path,
    research_id: str,
    stage: str = "compare",
    *,
    resume: bool = False,
    upgrade_runtime: bool = False,
    settings: CapitalGrowthSettings | None = None,
    progress: bool = True,
) -> dict[str, Any]:
    """Execute the fixed matrix; real long runs are explicitly started by the user."""
    validate_id(research_id)
    if stage not in ("compare", "evaluate"):
        raise GrowthError("invalid research stage")
    research = output / "research" / research_id
    research.mkdir(parents=True, exist_ok=True)
    work, formal = research / ".work" / stage, research / stage
    resources = settings or CapitalGrowthSettings()
    with SingleWriterLock(research / f".{stage}.lock"):
        if formal.exists():
            raise GrowthError("completed stage cannot be overwritten")
        if work.exists() and not resume:
            raise GrowthError("unfinished stage requires explicit resume or a new id")
        if resume and not (work / "identity.json").exists():
            raise GrowthError("no resumable stage identity")
        parent, winner = None, None
        if stage == "evaluate":
            selection, verification = reviewed_stage(research, "compare")
            winner = selection["candidate"]
            if winner is None:
                raise GrowthError("compare has no candidate; evaluation is not permitted")
            parent = {
                "selection": selection,
                "review": verification,
                "manifest_sha256": file_hash(research / "compare/manifest.json"),
            }
        runtime = GrowthRuntime(work, resources)
        sealed_days = sorted(p.parent.name for p in (work / "days").glob("*/manifest.json"))
        runtime.set_context(last_complete_day=sealed_days[-1] if sealed_days else None)
        reader: GrowthInputs | None = None
        training: GrowthTrainingData | None = None
        try:
            guard = getattr(repository, "read_guard", None)
            with guard() if callable(guard) else nullcontext():
                end = date(2023, 12, 31) if stage == "compare" else date(2026, 9, 10)
                begin = date(2020, 1, 1) if stage == "compare" else date(2024, 1, 1)
                calendar = repository.get_trading_dates(date(2016, 1, 1), end)
                dates = tuple(d for d in calendar if d >= begin)
                if not dates:
                    raise GrowthError("stage has no observed market dates")
                current_identity: dict[str, Any] = {
                    "contract": GrowthContract().payload(),
                    "code": computation_identity(project),
                    "calendar": [d.isoformat() for d in calendar],
                    "stage": stage,
                    "parent": parent,
                }
                identity, upgrade_record, pending_upgrade = runtime_identity(
                    work,
                    current_identity,
                    resume,
                    upgrade_runtime,
                )
                if not resume:
                    write_json(work / "identity.json", identity)
                contract_path = research / "contract.json"
                if (
                    contract_path.exists()
                    and read_json(contract_path) != GrowthContract().payload()
                ):
                    raise GrowthError("research contract changed")
                write_json(contract_path, GrowthContract().payload())
                raw_identity = _raw_identity(repository)
                if pending_upgrade or (
                    (work / "source-metadata.json").exists()
                    and read_json(work / "source-metadata.json") != raw_identity
                ):
                    saved = (
                        read_json(work / "consumed-sources.json")["sources"]
                        if (work / "consumed-sources.json").exists()
                        else []
                    )
                    with runtime.phase("source_verification"):
                        verify_consumed(repository, _all_sources(work, saved), runtime)
                write_json(work / "source-metadata.json", raw_identity)
                write_csv(
                    work / "calendar.csv",
                    pd.DataFrame(
                        {
                            "session_index": range(len(calendar)),
                            "session_date": calendar,
                        }
                    ),
                )
                reader = GrowthInputs(repository, calendar, end, runtime.check)
                with runtime.phase("input"):
                    _prepare_inputs(reader, work, calendar, resources.batch_days, runtime, progress)
                sources = {digest(s): s for s in _all_sources(work, reader.sources)}
                tasks = _account_tasks(stage, winner)
                states = {
                    _key(t): GrowthAccountState(t[1], t[1], t[1], last_nav_cents=t[1])
                    for t in tasks
                }
                pending: dict[str, dict[str, GrowthPlan]] = {_key(t): {} for t in tasks}
                previous_hash, completed = None, set()
                for path in sorted((work / "days").glob("*/payload.json")):
                    runtime.check()
                    directory = path.parent
                    if not (directory / "manifest.json").exists():
                        continue
                    verify(directory)
                    saved = read_json(path)
                    if saved["previous_hash"] != previous_hash or saved["identity"] != digest(
                        identity
                    ):
                        raise GrowthError("daily checkpoint chain mismatch")
                    previous_hash = file_hash(path)
                    validate_day_epoch(
                        saved, upgrade_record, current_identity["code"], previous_hash
                    )
                    completed.add(date.fromisoformat(saved["session_date"]))
                    states = {key: restore_state(value) for key, value in saved["states"].items()}
                    pending = {
                        key: {
                            d: plan
                            for d, value in plans.items()
                            if (plan := restore_plan(value)) is not None
                        }
                        for key, plans in saved["pending"].items()
                    }
                if completed and completed != set(dates[: len(completed)]):
                    raise GrowthError("completed day prefix has gaps")
                runtime.set_context(
                    last_complete_day=max(completed).isoformat() if completed else None
                )
                if pending_upgrade:
                    with runtime.phase("upgrade_verification"):
                        upgrade_record = publish_upgrade(
                            work,
                            identity,
                            current_identity,
                            completed,
                            previous_hash,
                            runtime.check,
                        )
                if upgrade_record:
                    boundary = upgrade_record["last_complete_day"]
                    if boundary and date.fromisoformat(boundary) not in completed:
                        raise GrowthError("runtime upgrade boundary is missing")
                    validate_retained(work, upgrade_record, runtime.check)
                splits: list[dict[str, Any]] = []
                training = GrowthTrainingData(
                    work / "blocks",
                    runtime.check,
                    cache_root=research / ".cache" / stage,
                    cache_bytes=resources.training_cache_bytes,
                )
                for month in sorted({d.strftime("%Y-%m") for d in dates}):
                    days = month_dates(dates, month)
                    block = work / "blocks" / month
                    split = monthly_split(calendar, days[0])
                    splits.extend(
                        dict(month=month, role=role, signal_date=d)
                        for role, values in split.items()
                        for d in values
                    )
                    if set(days).issubset(completed):
                        continue
                    runtime.set_context(month=month, model_recipe=None, model_head=None)
                    runtime.check()
                    if progress:
                        logger.info("capital-growth replay_month={} accounts={}", month, len(tasks))
                    features, quality, signals = (
                        read_csv(block / "input" / f"{name}.csv.gz")
                        for name in ("features", "quality", "signals")
                    )
                    eligible = features.merge(
                        quality.loc[quality.eligible.eq(True), list(KEYS)],
                        on=list(KEYS),
                        validate="one_to_one",
                    )
                    predictions, fit_states = [], {}
                    for recipe in dict.fromkeys(task[0] for task in tasks):
                        runtime.set_context(model_recipe=recipe, model_head=None)
                        runtime.check()
                        model_dir = work / "models" / month / recipe
                        unavailable = model_dir.parent / f"{recipe}-unavailable.json"
                        if model_dir.exists() and not (model_dir / "manifest.json").exists():
                            retained = (
                                work
                                / "diagnostics"
                                / "incomplete-models"
                                / (month + "-" + recipe + "-" + uuid4().hex)
                            )
                            retained.parent.mkdir(parents=True, exist_ok=True)
                            replace_with_sharing_retry(model_dir, retained)
                        if unavailable.exists():
                            fit_states[recipe] = read_json(unavailable)
                            continue
                        try:
                            if model_dir.exists():
                                with runtime.phase("model_verification"):
                                    compatible = validate_model(model_dir, identity, upgrade_record)
                                    model = load_model(
                                        model_dir,
                                        recipe_id=recipe,
                                        compatible_implementations=compatible,
                                    )
                                runtime.count("model_packages_reused")
                            else:
                                model = fit_month(
                                    training,
                                    calendar,
                                    days[0],
                                    recipe,
                                    model_dir,
                                    digest(identity),
                                )
                                runtime.count("model_packages_fitted")
                            with runtime.phase("prediction"):
                                predictions.append(model.predict(eligible[[*KEYS, *FEATURES]]))
                            fit_states[recipe] = {"status": "available", "model_id": model.model_id}
                            del model
                        except (GrowthFitUnavailable, np.linalg.LinAlgError) as exc:
                            fit_states[recipe] = {
                                "status": "not_evaluable",
                                "reason": type(exc).__name__,
                            }
                            write_json(unavailable, fit_states[recipe])
                        finally:
                            gc.collect()
                    prediction = (
                        pd.concat(predictions, ignore_index=True)
                        if predictions
                        else pd.DataFrame(
                            columns=[
                                *KEYS,
                                "recipe_id",
                                "horizon",
                                "model_id",
                                "expected_return",
                                "q10_return",
                            ],
                        )
                    )
                    del predictions, eligible
                    write_csv(block / "predictions.csv.gz", prediction)
                    write_json(block / "model-status.json", fit_states)
                    for day in days:
                        if day in completed:
                            continue
                        runtime.set_context(
                            session_date=day.isoformat(), model_recipe=None, model_head=None
                        )
                        runtime.check()
                        i = calendar.index(day)
                        today = signals.loc[signals.signal_date.eq(day)].merge(
                            features.loc[features.signal_date.eq(day), [*KEYS, "atr20_ratio"]],
                            on=list(KEYS),
                            validate="one_to_one",
                        )
                        source_offset = len(reader.sources)
                        payload: dict[str, Any] = {
                            "identity": digest(identity),
                            "session_date": day,
                            "previous_hash": previous_hash,
                            "ledgers": {},
                            "states": {},
                            "pending": {},
                            "plans": {},
                            "execution": [],
                            "rankings": {},
                        }
                        if upgrade_record:
                            payload["runtime_code"] = digest(current_identity["code"])
                        day_predictions = prediction.loc[prediction.signal_date.eq(day)]
                        merged_predictions = {}
                        for saved_recipe, pred in day_predictions.groupby("recipe_id", sort=False):
                            recipe = str(saved_recipe)
                            merged = today.merge(
                                pred.drop(columns=["recipe_id", "horizon"], errors="ignore"),
                                on=list(KEYS),
                                how="left",
                                validate="one_to_one",
                            )
                            merged["horizon"] = recipe_parts(str(recipe))[1]
                            merged_predictions[recipe] = merged
                        references: dict[tuple[int, str], pd.DataFrame] = {}
                        events_by_phase: dict[str, Any] = {}
                        codes = set().union(
                            *(
                                set(state.positions) | set(state.exit_queue)
                                for state in states.values()
                            )
                        )
                        for plans in pending.values():
                            if day.isoformat() in plans:
                                codes.update(row["ts_code"] for row in plans[day.isoformat()].buys)
                                codes.update(plans[day.isoformat()].exits)
                        for phase in ("open", "close"):
                            events_by_phase[phase] = reader.events(day, codes, phase)
                            payload["execution"].extend(
                                asdict(e) for e in events_by_phase[phase].values()
                            )
                        for task in tasks:
                            recipe, capital, scenario = task
                            key, state = _key(task), states[_key(task)]
                            ledger = GrowthDayLedger()
                            due = pending[key].pop(day.isoformat(), None)
                            if fit_states[recipe]["status"] != "available":
                                state.path_unknown, state.unknown_reason = (
                                    True,
                                    "monthly_model_unavailable",
                                )
                            with runtime.phase("replay"):
                                for phase in ("open", "close"):
                                    match_window(
                                        state,
                                        due,
                                        events_by_phase[phase],
                                        scenario,
                                        i,
                                        ledger,
                                        day,
                                        phase,
                                    )
                                mark_close(state, today, day, i, ledger, scenario)
                            if recipe not in merged_predictions:
                                merged = today.merge(
                                    prediction.iloc[:0].drop(
                                        columns=["recipe_id", "horizon"], errors="ignore"
                                    ),
                                    on=list(KEYS),
                                    how="left",
                                    validate="one_to_one",
                                )
                                merged["horizon"] = recipe_parts(recipe)[1]
                                merged_predictions[recipe] = merged
                            merged = merged_predictions[recipe]
                            nav = state.last_nav_cents or capital
                            reference_key = nav, scenario
                            with runtime.phase("ranking"):
                                if reference_key not in references:
                                    references[reference_key] = reference_quantities(
                                        today, nav, day, scenario
                                    )
                                    runtime.count("quantity_cache_misses")
                                else:
                                    runtime.count("quantity_cache_hits")
                                ranked = rank_candidates(
                                    merged, nav, day, scenario, reference=references[reference_key]
                                )
                            audit = ranked.loc[
                                ranked["rank"].le(10).fillna(False)
                                | ranked.ts_code.isin(state.positions)
                                | (ranked.eligible.eq(True) & ranked.reference_quantity.eq(0))
                            ]
                            payload["rankings"][key] = audit[
                                [
                                    "ts_code",
                                    "reference_quantity",
                                    "reference_cost",
                                    "net_edge",
                                    "score",
                                    "rank",
                                ]
                            ].to_dict("records")
                            offset = 2 if scenario == "delay1" else 1
                            target = calendar[i + offset] if i + offset < len(calendar) else None
                            active_exits = dict(state.exit_queue)
                            plan = freeze_plan(
                                state,
                                ranked,
                                day,
                                target,
                                scenario,
                                ranking_complete=fit_states[recipe]["status"] == "available",
                            )
                            if scenario == "delay1":
                                state.exit_queue = active_exits
                            if target:
                                pending[key][target.isoformat()] = plan
                            payload["plans"][key] = asdict(plan)
                            payload["ledgers"][key] = ledger.rows
                            payload["states"][key] = asdict(state)
                            payload["pending"][key] = {
                                d: asdict(p) for d, p in pending[key].items()
                            }
                        directory = work / "days" / day.isoformat()
                        payload["sources"] = reader.sources[source_offset:]
                        if payload["sources"]:
                            write_json(
                                directory / "consumed-sources.json", {"sources": payload["sources"]}
                            )
                        with runtime.phase("save"):
                            write_json(directory / "payload.json", payload)
                            seal(directory)
                        previous_hash = file_hash(directory / "payload.json")
                        completed.add(day)
                        runtime.set_context(last_complete_day=day.isoformat())
                        if payload["sources"]:
                            sources.update((digest(s), s) for s in payload["sources"])
                            write_json(
                                work / "consumed-sources.json",
                                {"sources": list(sources.values())},
                            )
                        runtime.check()
                    del prediction, features, quality, signals
                    gc.collect()
                training.close()
                write_csv(work / "splits.csv", pd.DataFrame(splits))
                _export_accounts(work, tasks, runtime)
                metrics = _summarize(work, tasks, dates, runtime)
                selection = select_candidate(
                    metrics, CANDIDATES if stage == "compare" else (str(winner),)
                )
                if stage == "evaluate" and selection["candidate"] != winner:
                    selection["frozen_candidate"] = winner
                write_csv(work / "metrics.csv", metrics)
                write_json(work / "selection.json", selection)
                _comparisons(work, tasks, runtime)
                write_json(work / "consumed-sources.json", {"sources": list(sources.values())})
                write_text(work / "report.md", report_text(selection, metrics, stage))
                runtime.result("completed")
                seal(work)
                verify(work)
                replace_with_sharing_retry(work, formal)
                return dict(execution_status="completed", output_dir=str(formal), **selection)
        except (GrowthPaused, KeyboardInterrupt, MemoryError) as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "paused"
            return {
                **runtime.result(
                    status, str(exc) if isinstance(exc, GrowthPaused) else type(exc).__name__
                ),
                "output_dir": str(work),
            }
        except (GrowthError, OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            runtime.result("failed", type(exc).__name__)
            raise
        finally:
            if training:
                training.close()


def _validate_account(root: Path, capital: int, scenario: str) -> None:
    tables = {name: read_csv(root / f"{name}.csv.gz") for name in TABLE_COLUMNS}
    fills, cash, positions, nav, orders = (
        tables[n]
        for n in (
            "fills",
            "cash-ledger",
            "positions",
            "daily-nav",
            "orders",
        )
    )
    if fills.fill_id.duplicated().any() or tuple(fills.fill_id) != tuple(cash.fill_id):
        raise GrowthError("saved fill ids or cash linkage invalid")
    running = capital
    units: dict[str, Decimal] = {}
    entries: dict[str, date] = {}
    daily_balances: dict[date, tuple[int, dict[str, Decimal]]] = {}
    filled_orders = orders.loc[orders.status.eq("filled")]
    linkage = ("session_date", "phase", "ts_code", "side")
    if set(fills[list(linkage)].itertuples(index=False, name=None)) != set(
        filled_orders[list(linkage)].itertuples(index=False, name=None)
    ):
        raise GrowthError("saved fills do not match confirmed orders")
    bought_by_day: dict[date, set[str]] = {}
    for row in fills.to_dict("records"):
        day, side = row["session_date"], row["side"]
        nominal = round_money(Decimal(str(row["quantity"])) * int(row["price_cents"]))
        expected = fees(nominal, side, day, scenario)
        if nominal != row["notional_cents"] or any(expected[k] != row[k] for k in expected):
            raise GrowthError("saved fee or nominal mismatch")
        delta = (
            -nominal - sum(expected.values()) if side == "buy" else nominal - sum(expected.values())
        )
        cash_row = cash.loc[cash.fill_id.eq(row["fill_id"])].iloc[0]
        if (
            cash_row.before != running
            or cash_row.delta != delta
            or cash_row.after != running + delta
        ):
            raise GrowthError("saved cash conservation mismatch")
        running += delta
        if running < 0:
            raise GrowthError("saved cash became negative")
        code, u, factor = row["ts_code"], Decimal(str(row["units"])), Decimal(str(row["factor"]))
        if abs(u * factor - Decimal(str(row["quantity"]))) > Decimal("1e-15"):
            raise GrowthError("saved proxy unit conversion mismatch")
        if side == "buy":
            if code in units:
                raise GrowthError("saved unexpected position addition")
            units[code] = u
            entries[code] = day
            quantity = Decimal(str(row["quantity"]))
            if quantity != quantity.to_integral_value() or (
                quantity < 200 if code.startswith("68") else quantity < 100 or quantity % 100 != 0
            ):
                raise GrowthError("saved entry violates board quantity rules")
            bought_by_day.setdefault(day, set()).add(code)
            if len(units) > 5 or len(bought_by_day[day]) > 2:
                raise GrowthError("saved portfolio slot limit violated")
        else:
            if code not in units or units.pop(code) != u:
                raise GrowthError("saved proxy unit conservation mismatch")
            if entries.pop(code) >= day:
                raise GrowthError("saved sale violates T plus one")
        daily_balances[day] = running, dict(units)
    if len(nav) and int(nav.cash_cents.iloc[-1]) != running:
        raise GrowthError("saved terminal cash mismatch")
    for row in positions.to_dict("records"):
        if pd.notna(row["value_cents"]):
            value = round_money(
                Decimal(str(row["units"])) * Decimal(str(row["factor"])) * int(row["close_cents"])
            )
            if value != row["value_cents"]:
                raise GrowthError("saved holding valuation mismatch")
    by_day = positions.groupby("session_date").value_cents.sum(min_count=1)
    position_days = {d: frame for d, frame in positions.groupby("session_date")}
    day_cash = capital
    day_units: dict[str, Decimal] = {}
    for row in nav.to_dict("records"):
        day = row["session_date"]
        if day in daily_balances:
            day_cash, day_units = daily_balances[day]
        saved_positions = position_days.get(day, positions.iloc[:0])
        if saved_positions.ts_code.duplicated().any():
            raise GrowthError("saved daily positions duplicated")
        saved_units = {r.ts_code: Decimal(str(r.units)) for r in saved_positions.itertuples()}
        if (
            row["cash_cents"] != day_cash
            or saved_units != day_units
            or row["position_count"] != len(day_units)
        ):
            raise GrowthError("saved daily cash or holding units violate fill conservation")
        if row["status"] == "known":
            market = by_day.get(row["session_date"], 0)
            if row["cash_cents"] + market != row["nav_cents"]:
                raise GrowthError("saved NAV identity mismatch")
    for row in orders.to_dict("records"):
        if pd.notna(row["signal_date"]) and row["signal_date"] >= row["session_date"]:
            raise GrowthError("saved order timing mismatch")
        if (
            row["status"] == "filled"
            and row["side"] == "buy"
            and row["effective_cents"] > row["limit_cents"]
        ):
            raise GrowthError("saved buy exceeds frozen price")
        if row["status"] == "filled":
            if row["effective_cents"] != effective_price(
                int(row["quote_cents"]), row["side"], scenario
            ):
                raise GrowthError("saved execution impact mismatch")
            if not row["down_limit_cents"] <= row["effective_cents"] <= row["up_limit_cents"]:
                raise GrowthError("saved fill outside statutory prices")
            if row["suspension_status"] != "clear" or row["risk_status"] == "unknown":
                raise GrowthError("saved fill lacks execution evidence")
            if row["side"] == "buy" and row["quote_cents"] >= row["up_limit_cents"]:
                raise GrowthError("saved limit-up queue assumed filled")
            if row["side"] == "sell" and row["quote_cents"] <= row["down_limit_cents"]:
                raise GrowthError("saved limit-down queue assumed filled")


def review_study(
    project: Path,
    output: Path,
    research_id: str,
    stage: str,
    settings: CapitalGrowthSettings | None = None,
) -> dict[str, Any]:
    """Recompute saved economics without raw access, model inference or account replay."""
    validate_id(research_id)
    if stage not in ("compare", "evaluate"):
        raise GrowthError("invalid review stage")
    research = output / "research" / research_id
    root = research / stage
    review_id = datetime.now(TZ).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
    destination = research / "reviews" / stage / review_id
    with SingleWriterLock(research / f".{stage}.lock"):
        runtime = GrowthRuntime(destination, settings or CapitalGrowthSettings())
        try:
            verify(root)
            identity = read_json(root / "identity.json")
            if identity["contract"] != GrowthContract().payload():
                raise GrowthError("saved contract incompatible")
            current_identity = {**identity, "code": computation_identity(project)}
            _, upgrade_record, _ = runtime_identity(root, current_identity, True, False)
            if upgrade_record:
                validate_retained(root, upgrade_record, runtime.check)
            winner = None
            if stage == "evaluate":
                parent, verification = reviewed_stage(research, "compare")
                winner = parent["candidate"]
                if identity["parent"]["manifest_sha256"] != file_hash(
                    research / "compare/manifest.json"
                ):
                    raise GrowthError("saved evaluation parent mismatch")
            tasks = _account_tasks(stage, winner)
            calendar = tuple(date.fromisoformat(d) for d in identity["calendar"])
            begin = date(2020, 1, 1) if stage == "compare" else date(2024, 1, 1)
            dates = tuple(d for d in calendar if d >= begin)
            expected_metrics = []
            for task in tasks:
                runtime.check()
                account = root / "accounts" / _key(task)
                _validate_account(account, task[1], task[2])
                nav, fills, trades, orders = (
                    read_csv(account / f"{n}.csv.gz")
                    for n in (
                        "daily-nav",
                        "fills",
                        "trades",
                        "orders",
                    )
                )
                expected_metrics.append(
                    dict(
                        recipe_id=task[0],
                        capital_cents=task[1],
                        scenario=task[2],
                        **account_metrics(
                            nav,
                            fills,
                            trades,
                            orders,
                            task[1],
                            dates,
                            scope_complete=_scope_complete(dates),
                        ),
                    )
                )
            metrics = pd.DataFrame(expected_metrics)
            saved_metrics = read_csv(root / "metrics.csv")
            if "first_doubled_date" in saved_metrics:
                saved_metrics["first_doubled_date"] = saved_metrics.first_doubled_date.map(
                    lambda value: value.isoformat() if pd.notna(value) else None
                )
            pd.testing.assert_frame_equal(
                saved_metrics.fillna(np.nan).infer_objects(),
                metrics.fillna(np.nan).infer_objects(),
                check_dtype=False,
                rtol=1e-12,
                atol=1e-12,
            )
            selection = select_candidate(
                metrics, CANDIDATES if stage == "compare" else (str(winner),)
            )
            saved_selection = read_json(root / "selection.json")
            if stage == "evaluate" and selection["candidate"] != winner:
                selection["frozen_candidate"] = winner
            if clean(selection) != saved_selection:
                raise GrowthError("saved unique selection does not match recomputed economics")
            previous_hash = None
            for day in dates:
                runtime.check()
                day_root = root / "days" / day.isoformat()
                verify(day_root)
                payload = read_json(day_root / "payload.json")
                if payload["previous_hash"] != previous_hash or payload["identity"] != digest(
                    identity
                ):
                    raise GrowthError("saved day chain invalid")
                if set(payload["states"]) != {_key(t) for t in tasks}:
                    raise GrowthError("saved account matrix incomplete")
                previous_hash = file_hash(day_root / "payload.json")
                validate_day_epoch(payload, upgrade_record, current_identity["code"], previous_hash)
            if (
                upgrade_record
                and upgrade_record["last_complete_day"]
                and date.fromisoformat(upgrade_record["last_complete_day"]) not in dates
            ):
                raise GrowthError("saved runtime upgrade boundary is missing")
            for path in sorted((root / "models").glob("*/*/model.json")):
                package = read_json(path)
                verify(path.parent)
                validate_model(path.parent, identity, upgrade_record)
                first = date.fromisoformat(package["metadata"]["evaluation_start"])
                split = monthly_split(calendar, first)
                if package["metadata"]["split"] != {
                    k: [d.isoformat() for d in ds] for k, ds in split.items()
                }:
                    raise GrowthError("saved model split invalid")
                calibration = read_csv(path.parent / "calibration.csv.gz")
                known = calibration.loc[calibration.price_return.notna()]
                if not known.label_known_date.lt(first).all():
                    raise GrowthError("saved calibration contains unavailable labels")
                recalculated, count, date_count = calibration_from_evidence(
                    package["metadata"]["recipe_id"], calibration
                )
                pd.testing.assert_frame_equal(
                    pd.json_normalize(clean(recalculated)).sort_index(axis=1),
                    pd.json_normalize(package["calibration"]).sort_index(axis=1),
                    check_dtype=False,
                    rtol=1e-12,
                    atol=1e-12,
                )
                if (
                    count != package["metadata"]["calibration_rows"]
                    or date_count != package["metadata"]["calibration_dates_available"]
                ):
                    raise GrowthError("saved calibration estimates invalid")
            for block in sorted((root / "blocks").iterdir()):
                if not (block / "predictions.csv.gz").exists():
                    continue
                runtime.check()
                features = read_csv(block / "input/features.csv.gz")
                validate_features(features)
                prediction = read_csv(block / "predictions.csv.gz")
                for saved_recipe, group in prediction.groupby("recipe_id"):
                    package = read_json(
                        root / "models" / block.name / str(saved_recipe) / "model.json"
                    )
                    calibration = package["calibration"]
                    if recipe_parts(str(saved_recipe))[0] in ("trend", "liquidity"):
                        groups = np.minimum(9, np.floor(group.raw_prediction * 10)).astype(int)
                        expected = [calibration["groups"][str(g)]["mean"] for g in groups]
                        lower = [calibration["groups"][str(g)]["q10"] for g in groups]
                    else:
                        expected = group.raw_prediction + calibration["mean_offset"]
                        lower = group.raw_q10 + calibration["q10_offset"]
                    if not (
                        np.allclose(group.expected_return, expected, rtol=1e-12, atol=1e-12)
                        and np.allclose(group.q10_return, lower, rtol=1e-12, atol=1e-12)
                        and group.model_id.eq(package["model_id"]).all()
                    ):
                        raise GrowthError("saved predictions do not match frozen calibration")
            write_csv(destination / "metrics.csv", metrics)
            verification = dict(
                passed=True,
                stage=stage,
                research_id=research_id,
                stage_manifest_sha256=file_hash(root / "manifest.json"),
                economic_decision=selection["economic_decision"],
                challenge_status=selection["challenge_status"],
                candidate=selection["candidate"],
                raw_revalidated=False,
                generated_at=datetime.now(TZ),
                code_identity=computation_identity(project),
            )
            write_json(destination / "verification.json", verification)
            runtime.result("completed")
            seal(destination)
            write_json(
                destination.parent / "current.json",
                {
                    "review_id": review_id,
                    "verification_sha256": file_hash(destination / "verification.json"),
                },
            )
            if stage == "evaluate" and selection["economic_decision"] == "promising_in_proxy_scope":
                recipe = dict(
                    contract=GrowthContract().payload(),
                    recipe_id=selection["candidate"],
                    economic_decision=selection["economic_decision"],
                    challenge_status=selection["challenge_status"],
                    historical_contamination=True,
                    research_id=research_id,
                    stage_manifest_sha256=file_hash(root / "manifest.json"),
                    review_id=review_id,
                    review_sha256=file_hash(destination / "verification.json"),
                    scope_start="2024-01-01",
                    scope_end="2026-09-10",
                )
                write_json(
                    research / "registered-recipe.json", {**recipe, "sha256": digest(recipe)}
                )
            return dict(execution_status="completed", output_dir=str(destination), **verification)
        except (GrowthPaused, KeyboardInterrupt) as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "paused"
            return {
                **runtime.result(
                    status, str(exc) if isinstance(exc, GrowthPaused) else type(exc).__name__
                ),
                "output_dir": str(destination),
            }
        except (GrowthError, OSError, ValueError, AssertionError, KeyError) as exc:
            write_json(
                destination / "failure.json", {"error_type": type(exc).__name__, "passed": False}
            )
            runtime.result("failed", type(exc).__name__)
            raise GrowthError("saved review failed; inspect independent review directory") from None
