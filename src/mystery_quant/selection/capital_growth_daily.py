"""Registered-recipe training and immutable manual-account daily publications."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import numpy as np
import pandas as pd

from mystery_quant.config import CapitalGrowthSettings
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import replace_with_sharing_retry
from mystery_quant.dataset.capital_growth import GrowthInputs, cents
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
    GrowthTrainingData,
    fit_month,
    load_model,
    rule_scores,
)
from mystery_quant.research.capital_growth import _prepare_inputs, reviewed_stage
from mystery_quant.research.capital_growth_runtime import GrowthPaused, GrowthRuntime
from mystery_quant.research.provenance import code_identity
from mystery_quant.selection.capital_growth_account import (
    ACCOUNT_COLUMNS,
    accept_account,
    load_account,
    timestamp,
)
from mystery_quant.selection.capital_growth_contract import (
    FEATURES,
    KEYS,
    TZ,
    GrowthAccountState,
    GrowthContract,
    GrowthDailyResult,
    GrowthError,
    GrowthPosition,
    digest,
    recipe_parts,
    validate_id,
)
from mystery_quant.strategies.capital_growth import (
    freeze_plan,
    market_state,
    quantity_for_budget,
    rank_candidates,
    valid_number,
)

LIST_COLUMNS = (
    "rank",
    "ts_code",
    "name",
    "is_held",
    "expected_return",
    "q10_return",
    "calibration_count",
    "calibration_dates",
    "score",
    "raw_rule_score",
    "reference_quantity",
    "status",
    "reason",
)
ACTION_COLUMNS = (
    "ts_code",
    "quantity",
    "sellable_quantity",
    "status",
    "reasons",
    "age",
    "stop_reference_yuan",
    "risk_cents",
)
ORDER_COLUMNS = (
    "ts_code",
    "side",
    "rank",
    "maximum_quantity",
    "limit_cents",
    "primary_window",
    "fallback_window",
    "condition",
    "reasons",
)


def load_recipe(path: Path, output: Path) -> dict[str, Any]:
    """Verify registration against its actual compare/evaluate review chain."""
    recipe = read_json(path)
    payload = {k: v for k, v in recipe.items() if k != "sha256"}
    if (
        recipe.get("sha256") != digest(payload)
        or recipe.get("contract") != GrowthContract().payload()
    ):
        raise GrowthError("recipe contract or content mismatch")
    if recipe.get("economic_decision") != "promising_in_proxy_scope":
        raise GrowthError("recipe is not registered for quantity suggestions")
    recipe_parts(recipe["recipe_id"])
    research = output / "research" / validate_id(recipe["research_id"])
    compare, _ = reviewed_stage(research, "compare")
    evaluate, _ = reviewed_stage(research, "evaluate")
    if (
        compare["candidate"] != recipe["recipe_id"]
        or evaluate["candidate"] != recipe["recipe_id"]
        or recipe["stage_manifest_sha256"] != file_hash(research / "evaluate/manifest.json")
    ):
        raise GrowthError("recipe parent chain mismatch")
    review = research / "reviews/evaluate" / validate_id(recipe["review_id"])
    verify(review)
    if recipe["review_sha256"] != file_hash(review / "verification.json"):
        raise GrowthError("recipe review content mismatch")
    return recipe


def prepare_daily_inputs(
    repository: DataRepository,
    output: Path,
    as_of: date,
    directory: Path,
    next_session: date | None,
    *,
    check: Any = lambda: None,
    account_dir: Path | None = None,
) -> Path:
    """Freeze current signal inputs once; nightly training can then release their memory."""
    if directory.exists():
        raise GrowthError("daily frozen input directory exists")
    guard = getattr(repository, "read_guard", None)
    with guard() if callable(guard) else nullcontext():
        calendar = repository.get_trading_dates(date(2016, 1, 1), as_of)
        if not calendar:
            raise GrowthError("no observed daily market data")
        latest = calendar[-1]
        reader = GrowthInputs(repository, calendar, as_of, check)
        features, quality, market, signals = reader.signals((latest,))
        # 当前核心分区必须有观测; 成功同步并不等于所有字段已经新鲜。
        core = {}
        for dataset in ("raw.stock_daily", "raw.stock_adj_factor", "raw.stock_limit"):
            obs = repository.get_partition_observations(dataset, latest, latest)
            core[dataset] = bool(obs.observation_status.eq("rows_observed").any())
        for name, frame in (
            ("features", features),
            ("quality", quality),
            ("market", market),
            ("signals", signals),
        ):
            write_csv(directory / f"{name}.csv.gz", frame)
        display = getattr(repository, "get_stock_basic_snapshot", None)
        names: dict[str, str] = {}
        if callable(display):
            basic = display(latest)
            if not basic.empty:
                basic = basic.loc[pd.to_datetime(basic.snapshot_date).dt.date.le(latest)]
                names = dict(
                    zip(
                        basic.ts_code.astype(str), basic["name"].fillna("").astype(str), strict=True
                    )
                )
        write_json(directory / "display-names.json", {"as_of": latest, "names": names})
        account_sources = {}
        if account_dir:
            frozen_account = directory / "manual-account"
            frozen_account.mkdir()
            for name in ACCOUNT_COLUMNS:
                source = account_dir / f"{name}.csv"
                if source.is_file():
                    target = frozen_account / source.name
                    target.write_bytes(source.read_bytes())
                    account_sources[name] = file_hash(target)
        write_json(
            directory / "input.json",
            dict(
                as_of=as_of,
                latest=latest,
                next_session=next_session,
                calendar=calendar,
                core_partitions=core,
                sources=reader.sources,
                captured_at=datetime.now(TZ),
                contract=GrowthContract().payload(),
                account_sources=account_sources,
                account_requested=account_dir is not None,
            ),
        )
        seal(directory)
    return directory


def train_recipe(
    repository: DataRepository,
    project: Path,
    output: Path,
    recipe_path: Path,
    as_of: date,
    settings: CapitalGrowthSettings | None = None,
    *,
    progress: bool = True,
) -> dict[str, Any]:
    """Train the registered route only; never update an unrelated model pointer."""
    recipe = load_recipe(recipe_path, output)
    resources = settings or CapitalGrowthSettings()
    run_id = "train-" + as_of.isoformat() + "-" + uuid4().hex[:8]
    work = output / "runtime" / run_id
    runtime = GrowthRuntime(work, resources)
    with SingleWriterLock(output / "runtime" / ".train.lock"):
        try:
            guard = getattr(repository, "read_guard", None)
            with guard() if callable(guard) else nullcontext():
                calendar = repository.get_trading_dates(date(2016, 1, 1), as_of)
                if not calendar or calendar[-1] != as_of:
                    raise GrowthError("training requires current observed signal data")
                month_days = tuple(
                    d for d in calendar if (d.year, d.month) == (as_of.year, as_of.month)
                )
                first = month_days[0]
                reader = GrowthInputs(repository, calendar, as_of, runtime.check)
                _prepare_inputs(reader, work, calendar, resources.batch_days, runtime, progress)
                input_identity = digest(
                    {
                        "recipe": recipe["sha256"],
                        "sources": reader.sources,
                        "code": code_identity(project, "mystery_quant.model.capital_growth"),
                    }
                )
                training = GrowthTrainingData(
                    work / "blocks",
                    runtime.check,
                    cache_bytes=resources.training_cache_bytes,
                )
                try:
                    model = fit_month(
                        training,
                        calendar,
                        first,
                        recipe["recipe_id"],
                        work / "model",
                        input_identity,
                    )
                finally:
                    training.close()
                write_json(work / "model/registration.json", {"recipe_sha256": recipe["sha256"]})
                seal(work / "model")
                destination = output / "models" / model.model_id
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    existing = load_model(destination, recipe_id=recipe["recipe_id"])
                    if existing.metadata != model.metadata:
                        raise GrowthError("registered model id collision")
                else:
                    replace_with_sharing_retry(work / "model", destination)
                result = dict(
                    execution_status="completed",
                    model_id=model.model_id,
                    model_dir=str(destination),
                    recipe_sha256=recipe["sha256"],
                    as_of=as_of,
                )
                write_json(work / "result.json", result)
                runtime.result("completed")
                return cast(dict[str, Any], clean(result))
        except (GrowthPaused, KeyboardInterrupt, MemoryError) as exc:
            status = "interrupted" if isinstance(exc, KeyboardInterrupt) else "paused"
            return {
                **runtime.result(
                    status, str(exc) if isinstance(exc, GrowthPaused) else type(exc).__name__
                ),
                "output_dir": str(work),
            }


def _real_policy(
    account: dict[str, Any],
    signals: pd.DataFrame,
    reader: GrowthInputs,
    as_of: date,
    horizon: int,
) -> GrowthAccountState:
    nav = int(account["reported_nav_cents"])
    high = round(nav / max(1e-12, 1 - account["stage_drawdown"]))
    state = GrowthAccountState(
        account["cash_available_cents"], nav, high, paused=account["paused"], last_nav_cents=nav
    )
    previous = restore_state(account["previous_state"]) if account.get("previous_state") else None
    lookup = signals.set_index("ts_code").to_dict("index")
    for row in account["positions"]:
        code, q = row["ts_code"], int(row["quantity"])
        if q == 0:
            continue
        quote = lookup.get(code, {})
        factor = Decimal(str(quote["factor"])) if valid_number(quote.get("factor")) else None
        entry = date.fromisoformat(row["first_entry_date"])
        entry_index = reader.calendar.index(entry) if entry in reader.calendar else -1
        old = previous.positions.get(code) if previous else None
        stop = (
            old.stop_scaled
            if old and old.entry_date == entry
            else reader.holding_stop(
                code,
                entry,
                int(row["cost_price_cents"]),
                as_of,
            )
        )
        close = cents(quote.get("close"))
        state.positions[code] = GrowthPosition(
            code,
            Decimal(q) / factor if factor else Decimal(q),
            q,
            factor or Decimal(1),
            int(row["cost_price_cents"]),
            entry,
            entry_index,
            stop or Decimal(0),
            0.12,
            horizon,
            q * int(row["cost_price_cents"]),
            age=reader.calendar.index(as_of) - entry_index + 1 if entry_index >= 0 else 2 * horizon,
            rank_misses=old.rank_misses if old and old.entry_date == entry else 0,
            last_factor=factor,
            last_close_cents=close,
            risk_known=stop is not None and factor is not None and close is not None,
        )
        if old and valid_number(quote.get("atr20")) and factor and close:
            position = state.positions[code]
            position.stop_scaled = max(
                position.stop_scaled,
                factor * (Decimal(close) - Decimal("250") * Decimal(str(quote["atr20"]))),
            )
    if previous:
        state.last_exposure_cap = previous.last_exposure_cap
        state.exit_queue = {c: r for c, r in previous.exit_queue.items() if c in state.positions}
    return state


def _publish(
    output: Path,
    as_of: date,
    run_id: str,
    work: Path,
    status: dict[str, Any],
    recommendations: pd.DataFrame,
    candidates: pd.DataFrame,
    actions: pd.DataFrame,
    orders: pd.DataFrame,
) -> dict[str, Any]:
    for name, frame in (
        ("recommendations", recommendations),
        ("candidates", candidates),
        ("position-actions", actions),
        ("order-plan", orders),
    ):
        write_csv(work / f"{name}.csv", frame)
    write_json(work / "status.json", status)
    if not (work / "account-validation.json").exists():
        write_json(work / "account-validation.json", {"status": "missing", "errors": []})
    lines = [
        f"# 小账户每日辅助 {as_of.isoformat()}",
        "",
        f"数据日期: {status.get('market_data_date')}; 模型: {status['model_status']}; "
        f"账户: {status['account_status']}。",
        f"市场: {status.get('market_status', 'unknown')}; "
        f"总仓位上限: {status.get('exposure_cap', 0):.0%}; "
        f"数量建议: {status['quantity_status']}。",
        "",
        "## 持仓处理",
        "",
    ]
    lines.extend(
        f"- {r['ts_code']}: {r['status']}, 可卖上限 {r['sellable_quantity']} 股; {r['reasons']}"
        for r in actions.to_dict("records")
    )
    if actions.empty:
        lines.append("无已确认持仓, 或账户输入尚待核对。")
    for label, frame in (("推荐", recommendations), ("候选", candidates)):
        lines.extend(["", f"## {label} {len(frame)} 只", ""])
        for row in frame.to_dict("records"):
            estimate = (
                f"收益估计 {row['expected_return']:.2%}"
                if valid_number(row.get("expected_return"))
                else "收益估计未知"
            )
            lines.append(
                f"- {int(row['rank'])}. {row['ts_code']} {row.get('name', '')}: "
                f"{estimate}; {row['status']}; {row['reason']}"
            )
    lines.extend(
        [
            "",
            "## 操作窗口与异常",
            "",
            "9:30—10:30为主, 14:00—15:00备用。下午先核对早盘成交、撤单、余额与名额。",
            "条件单是按顺序替代的机会; 每确认一笔后扣减预算, 两窗口合计最多新买2只、持仓最多5只。",
            "复权模拟等效数量不能作为真实下单股数; 建议不表示已经成交。",
            "; ".join(status.get("reasons", [])) or "无新增异常。",
        ]
    )
    write_text(work / "report.md", "\n".join(lines) + "\n")
    seal(work)
    verify(work)
    destination = output / "daily" / as_of.isoformat() / run_id
    if destination.exists():
        raise GrowthError("daily run cannot be overwritten")
    replace_with_sharing_retry(work, destination)
    write_json(
        output / "runtime/latest-daily.json",
        {"as_of": as_of, "run_id": run_id, "path": str(destination), "status": status},
    )
    return {"execution_status": "completed", "output_dir": str(destination), **status}


def publish_failure(
    output: Path,
    as_of: date,
    reason: str,
    *,
    now: datetime | None = None,
    deadline: datetime | None = None,
) -> dict[str, Any]:
    """Publish a truthful failure page without reading the database or model files."""
    generated = now or datetime.now(TZ)
    run_id = "failure-" + uuid4().hex[:12]
    work = output / "daily" / as_of.isoformat() / (".work-" + run_id)
    previous = output / "runtime/latest-daily.json"
    link = read_json(previous).get("path") if previous.is_file() else None
    status = clean(
        asdict(
            GrowthDailyResult(
                as_of,
                None,
                generated,
                run_id,
                "unavailable",
                "unavailable",
                "unavailable",
                "watch_only",
                "unavailable",
                0,
                "missed_deadline" if deadline and generated > deadline else "failure_published",
                (reason,),
            )
        )
    )
    status.update(
        requested_count=10, market_data_date=None, previous_report=link, deadline=deadline
    )
    return _publish(
        output,
        as_of,
        run_id,
        work,
        clean(status),
        pd.DataFrame(columns=LIST_COLUMNS),
        pd.DataFrame(columns=LIST_COLUMNS),
        pd.DataFrame(columns=ACTION_COLUMNS),
        pd.DataFrame(columns=ORDER_COLUMNS),
    )


def run_daily(
    repository: DataRepository,
    project: Path,
    output: Path,
    as_of: date,
    *,
    account_dir: Path | None = None,
    recipe_path: Path | None = None,
    model_path: Path | None = None,
    next_session: date | None = None,
    deadline: datetime | None = None,
    now: datetime | None = None,
    prepared: Path | None = None,
) -> dict[str, Any]:
    """Publish calibrated recommendations or the fixed trend/H20 observation fallback."""
    generated = now or datetime.now(TZ)
    if generated.tzinfo is None or (deadline and deadline.tzinfo is None):
        raise GrowthError("daily times require timezone")
    run_id = generated.strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
    work = output / "daily" / as_of.isoformat() / (".work-" + run_id)
    with SingleWriterLock(output / "runtime/.daily.lock"):
        work.mkdir(parents=True, exist_ok=True)
        input_dir = prepared or work / "input"
        if prepared is None:
            prepare_daily_inputs(
                repository, output, as_of, input_dir, next_session, account_dir=account_dir
            )
        verify(input_dir)
        inputs = read_json(input_dir / "input.json")
        if inputs.get("account_requested"):
            account_dir = input_dir / "manual-account"
        if inputs["as_of"] != as_of.isoformat() or inputs["contract"] != GrowthContract().payload():
            raise GrowthError("frozen daily input identity mismatch")
        latest = date.fromisoformat(inputs["latest"])
        target = date.fromisoformat(inputs["next_session"]) if inputs["next_session"] else None
        features, quality, signals = (
            read_csv(input_dir / f"{name}.csv.gz") for name in ("features", "quality", "signals")
        )
        eligible = features.merge(
            quality.loc[quality.eligible.eq(True), list(KEYS)], on=list(KEYS), validate="one_to_one"
        )
        quotes: dict[str, int] = {
            str(r.ts_code): cast(int, cents(r.close))
            for r in signals.itertuples()
            if cents(r.close) is not None
        }
        account: dict[str, Any] = (
            load_account(account_dir, work, as_of, output / "accounts", quotes)
            if account_dir
            else {
                "status": "missing",
                "positions": [],
                "orders": [],
                "errors": [],
            }
        )
        reasons: list[str] = []
        if account["status"] == "valid" and timestamp(account["captured_at"]) > generated:
            account["status"] = "reconciliation_required"
            account["errors"].append("capture_after_generation")
            write_json(work / "account-validation.json", account)
        data_status = (
            "current"
            if latest == as_of and all(inputs["core_partitions"].values()) and not eligible.empty
            else "data_stale"
        )
        if data_status != "current":
            reasons.append(data_status)
        model, model_status, recipe = None, "unavailable", None
        if recipe_path and model_path:
            try:
                recipe = load_recipe(recipe_path, output)
                model = load_model(model_path, recipe_id=recipe["recipe_id"])
                if read_json(model_path / "registration.json")["recipe_sha256"] != recipe["sha256"]:
                    raise GrowthError("model registered recipe identity mismatch")
                first = date.fromisoformat(model.metadata["evaluation_start"])
                calendar = tuple(date.fromisoformat(d) for d in inputs["calendar"])
                current_month = next(
                    d for d in calendar if (d.year, d.month) == (latest.year, latest.month)
                )
                age = sum(first < d <= latest for d in calendar)
                if first > latest or age > 40:
                    model, model_status = None, "expired"
                elif first < current_month:
                    model_status = "model_stale"
                else:
                    model_status = "current"
            except (GrowthError, OSError, KeyError, ValueError, StopIteration):
                model, model_status = None, "incompatible"
        if account["status"] != "valid":
            model = None
        if model is None:
            reasons.append("no_compatible_registered_model")
        if model is not None:
            prediction = model.predict(eligible[[*KEYS, *FEATURES]])
            horizon = recipe_parts(model.recipe_id)[1]
        else:
            prediction = eligible[list(KEYS)].copy()
            prediction["raw_rule_score"] = rule_scores(eligible, "trend")
            for name in ("expected_return", "q10_return"):
                prediction[name] = np.nan
            prediction["calibration_count"], prediction["calibration_dates"] = 0, 0
            prediction["model_id"], horizon = "watch-trend-h20", 20
        frame = signals.merge(
            features[[*KEYS, "atr20_ratio", "relative_return_60d", "high120_distance"]],
            on=list(KEYS),
            validate="one_to_one",
        ).merge(
            prediction.drop(columns=["horizon", "recipe_id"], errors="ignore"),
            on=list(KEYS),
            how="left",
            validate="one_to_one",
        )
        frame["horizon"] = horizon
        nav = int(account.get("reported_nav_cents", 5_000_000))
        ranked = rank_candidates(frame, nav, latest, "base")
        if model is None and not ranked.empty:
            ranked["score"] = ranked.raw_rule_score
            ranked["rank"] = pd.Series(pd.NA, index=ranked.index, dtype="Int64")
            ordering = (
                ranked.loc[ranked.reference_quantity.gt(0) & ranked.score.notna()]
                .sort_values(
                    ["score", "ts_code"],
                    ascending=[False, True],
                )
                .index
            )
            ranked.loc[ordering, "rank"] = range(1, len(ordering) + 1)
            ranked = ranked.sort_values(["rank", "ts_code"], na_position="last")
        plan, policy = None, None
        if account["status"] == "valid":
            reader = GrowthInputs(
                repository, tuple(date.fromisoformat(d) for d in inputs["calendar"]), as_of
            )
            guard = getattr(repository, "read_guard", None)
            with guard() if callable(guard) else nullcontext():
                policy = _real_policy(account, signals, reader, latest, horizon)
            if account.get("previous_policy_date") == latest.isoformat():
                # 同日重发不虚构连续两日跌出名单。
                old_ranks = account.get("policy_rank_before", {})
                for code, position in policy.positions.items():
                    if code in old_ranks:
                        position.rank_misses = int(old_ranks[code])
            account["policy_rank_before"] = {
                code: position.rank_misses for code, position in policy.positions.items()
            }
            plan = freeze_plan(
                policy, ranked, latest, target, "base", ranking_complete=model is not None
            )
            account["policy_state"] = clean(asdict(policy))
            account["policy_date"] = latest.isoformat()
            write_json(work / "account-validation.json", account)
        can_size = bool(
            data_status == "current"
            and model is not None
            and account["status"] == "valid"
            and target is not None
            and policy is not None
            and not policy.risk_unknown
        )
        if target is None:
            reasons.append("calendar_unknown")
        if account["status"] != "valid":
            reasons.append("account_missing_or_unreconciled")
        if policy and policy.risk_unknown:
            reasons.append("holding_risk_history_unknown")
        actions, orders = [], []
        pending_codes = {
            o["ts_code"]
            for o in account.get("orders", [])
            if o["status"] in ("open", "partial", "pending_cancel")
        }
        pending_buys = any(
            order["side"] == "buy"
            and order["status"] in ("open", "partial", "pending_cancel")
            and order["remaining_quantity"] > 0
            for order in account.get("orders", [])
        )
        if pending_buys:
            reasons.append("pending_buy_requires_confirmation_before_new_buy")
        for position in account.get("positions", []):
            code = position["ts_code"]
            actual = int(position["quantity"])
            p = policy.positions.get(code) if policy else None
            exits = plan.exits.get(code, []) if plan else []
            sellable = int(position.get("next_sellable_quantity", position["sellable_quantity"]))
            state = "planned_exit" if exits else "hold" if plan else "reconciliation_required"
            if code in pending_codes:
                state = "pending_order_confirmation"
            actions.append(
                dict(
                    ts_code=code,
                    quantity=actual,
                    sellable_quantity=sellable,
                    status=state,
                    reasons=";".join(exits),
                    age=p.age if p else None,
                    stop_reference_yuan=float(p.stop_scaled / p.last_factor / 100)
                    if p and p.last_factor and p.risk_known
                    else None,
                    risk_cents=None,
                )
            )
            if exits:
                orders.append(
                    dict(
                        ts_code=code,
                        side="sell",
                        rank=None,
                        maximum_quantity=sellable if can_size and code not in pending_codes else 0,
                        limit_cents=None,
                        primary_window="09:30-10:30",
                        fallback_window="14:00-15:00",
                        condition="confirm_sellable_and_prior_order_cancellation",
                        reasons=";".join(exits),
                    )
                )
        if plan and policy:
            for row in plan.buys:
                maximum = 0
                if (
                    can_size
                    and not pending_buys
                    and row["ts_code"] not in pending_codes
                    and len(policy.positions) < 5
                ):
                    remaining = max(
                        0,
                        int(nav * plan.exposure_cap)
                        - sum(
                            int(p.entry_quantity * (p.last_close_cents or 0))
                            for p in policy.positions.values()
                        ),
                    )
                    maximum = quantity_for_budget(
                        row["ts_code"],
                        int(row["limit_cents"]),
                        nav,
                        min(account["cash_available_cents"], remaining),
                        max(0, int(nav * 0.04) - (plan.risk_cents or 0)),
                        float(row["stop_distance"]),
                        latest,
                        maximum=int(row["reference_quantity"]),
                    )
                orders.append(
                    dict(
                        ts_code=row["ts_code"],
                        side="buy",
                        rank=row["rank"],
                        maximum_quantity=maximum,
                        limit_cents=row["limit_cents"],
                        primary_window="09:30-10:30",
                        fallback_window="14:00-15:00",
                        condition="frozen_order_reduce_only_recheck_cash_slots_risk_and_net_edge",
                        reasons="conditional_alternative",
                    )
                )
        held = {p["ts_code"] for p in account.get("positions", [])}
        shortlist = ranked.loc[ranked["rank"].le(10).fillna(False)].copy()
        names = read_json(input_dir / "display-names.json")["names"]
        shortlist["is_held"], shortlist["name"] = (
            shortlist.ts_code.isin(held),
            shortlist.ts_code.map(names).fillna(""),
        )
        shortlist["raw_rule_score"] = shortlist.get("raw_rule_score", np.nan)
        shortlist["status"] = "watch_only"
        if can_size:
            shortlist.loc[shortlist.net_edge.gt(0) & shortlist.score.gt(0), "status"] = (
                "conditional_buy"
            )
        if policy and (policy.paused or (plan and plan.market_status == "weak")):
            shortlist["status"] = "no_new_buys"
        if pending_buys:
            shortlist["status"] = "pending_order_confirmation"
        shortlist["reason"] = [
            f"60日相对收益 {r.relative_return_60d:.2%}, 距120日高点 {r.high120_distance:.2%}; "
            "须核对窗口价格与账户预算"
            for r in shortlist.itertuples()
        ]
        shortlist = shortlist.reindex(columns=LIST_COLUMNS)
        generated = now or datetime.now(TZ)
        late = bool(target and generated >= datetime.combine(target, time(9, 30), TZ))
        deadline_status = "missed_deadline" if deadline and generated > deadline else "on_time"
        if late:
            reasons.append("late_capture")
        status = clean(
            asdict(
                GrowthDailyResult(
                    as_of,
                    target,
                    generated,
                    run_id,
                    data_status,
                    account["status"],
                    model_status,
                    "model_assisted" if can_size else "watch_only",
                    "available" if can_size else "unavailable",
                    len(shortlist),
                    deadline_status,
                    tuple(reasons),
                )
            )
        )
        status.update(
            market_data_date=latest.isoformat(),
            requested_count=10,
            account_date=account.get("as_of_date"),
            model_id=model.model_id if model else None,
            market_status=plan.market_status if plan else market_state(ranked)[0],
            exposure_cap=plan.exposure_cap if plan else 0,
            late_capture=late,
            forward_sample_eligible=not late and can_size,
            deadline=deadline.isoformat() if deadline else None,
            input_manifest_sha256=file_hash(input_dir / "manifest.json"),
        )
        if prepared:
            write_json(
                work / "frozen-input-reference.json",
                {"path": str(prepared), "manifest_sha256": file_hash(prepared / "manifest.json")},
            )
        if account["status"] == "valid":
            accept_account(account, output / "accounts", run_id)
        return _publish(
            output,
            as_of,
            run_id,
            work,
            clean(status),
            shortlist.iloc[:5],
            shortlist.iloc[5:10],
            pd.DataFrame(actions, columns=ACTION_COLUMNS),
            pd.DataFrame(orders, columns=ORDER_COLUMNS),
        )
