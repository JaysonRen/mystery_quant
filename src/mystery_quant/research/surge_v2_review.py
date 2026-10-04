"""Read-only verification of saved surge v2 research evidence and selection."""

from __future__ import annotations

import ast
import hashlib
import math
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.backtest.surge_v2_account import (
    SurgeV2AccountResult,
    SurgeV2AccountState,
    _bar_exit,
    _factor_unknown,
    _open_exit,
)
from mystery_quant.config import resolve_project_path
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_events import execution_sessions
from mystery_quant.dataset.surge_v2_workflow import (
    _atomic_json,
    _digest,
    _read_json,
    _source_identity,
    _verify_files,
)
from mystery_quant.model.surge_v2 import (
    NUM_BOOST_ROUND,
    PARAMETERS,
    _matrix,
    calibrate_surge_v2,
    date_equal_weights,
    load_surge_v2_models,
    prepare_surge_v2_samples,
)
from mystery_quant.research.surge_v2_metrics import (
    label_surge_v2_account,
    summarize_surge_v2_account,
)
from mystery_quant.research.surge_v2_statistics import (
    freeze_surge_v2_controls,
    surge_v2_matched_statistics,
)
from mystery_quant.research.surge_v2_study import (
    _check_block,
    _check_source,
    _emit,
    _fit_inputs,
    _intents,
    _parents,
    _read,
    _records,
)
from mystery_quant.research.surge_v2_study import (
    _code_hashes as _study_code_hashes,
)
from mystery_quant.selection.surge_v2_contract import (
    SurgeV2Contract,
    SurgeV2IdentityError,
    validate_research_id,
)
from mystery_quant.selection.surge_v2_rules import build_surge_v2_splits, surge_v2_recipes
from mystery_quant.selection.surge_v2_selection import (
    SEGMENTS,
    assess_surge_v2_strategy,
    build_surge_v2_model_candidates,
    can_replace_surge_v2_rule,
    select_surge_v2_candidate,
)
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2Intent,
    SurgeV2Session,
    cash_flow,
    check_v2_open,
    effective_price,
    maximum_quantity,
    round_cents,
)
from mystery_quant.utils.progress import ProgressCallback


@dataclass(frozen=True)
class SurgeV2ReviewResult:
    """Engineering verification without a research pass or a frozen strategy."""

    research_id: str
    output_dir: Path
    verification_passed: bool
    coverage_status: str
    execution_status: str = "completed"
    research_verdict: str = "pending"


def _code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    return {
        **_study_code_hashes(),
        "research/surge_v2_review.py": str(file_fingerprint(Path(__file__))["sha256"]),
        "data/lock.py": str(file_fingerprint(root / "data/lock.py")["sha256"]),
        "utils/progress.py": str(file_fingerprint(root / "utils/progress.py")["sha256"]),
    }


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise SurgeV2IdentityError(reason)


def _same(actual: Any, expected: Any, reason: str) -> None:
    if isinstance(expected, dict):
        _require(isinstance(actual, dict) and actual.keys() == expected.keys(), reason)
        for key, value in expected.items():
            _same(actual[key], value, reason)
    elif isinstance(expected, list):
        _require(isinstance(actual, list) and len(actual) == len(expected), reason)
        for left, right in zip(actual, expected, strict=True):
            _same(left, right, reason)
    elif isinstance(expected, float):
        _require(
            isinstance(actual, (int, float))
            and math.isfinite(actual)
            and math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-12),
            reason,
        )
    else:
        _require(actual == expected, reason)


def _table(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_csv(
            path,
            dtype={
                "ts_code": str,
                "segment_id": str,
                "control_ts_code": str,
                "strategy_ts_code": str,
            },
        )
    except pd.errors.EmptyDataError:
        return pd.DataFrame()
    for name in ("signal_date", "trade_date", "entry_date", "exit_date"):
        if name in frame:
            frame[name] = pd.to_datetime(frame[name], errors="raise").dt.strftime("%Y-%m-%d")
    return frame


def _same_frame(actual: pd.DataFrame, expected: pd.DataFrame, reason: str) -> None:
    if actual.empty and expected.empty:
        return
    a, b = (
        frame.where(frame.notna(), np.nan).infer_objects()
        for frame in (actual.copy(), expected.copy())
    )
    _require(set(a.columns) == set(b.columns), reason)
    for frame in (a, b):
        for column in frame:
            if str(column).endswith("date") or column in (
                "d4",
                "label_known_strictly_before",
                "evaluation_start",
                "evaluation_end",
            ):
                frame[column] = pd.to_datetime(frame[column]).dt.strftime("%Y-%m-%d")
            elif column == "last_factor":
                frame[column] = frame[column].map(
                    lambda value: None if pd.isna(value) else Decimal(str(value))
                )
            elif column == "segment_id":
                frame[column] = frame[column].map(
                    lambda value: None if pd.isna(value) else str(value)
                )
    for frame in (a, b):
        for column in ("samples", "boundaries"):
            if column in frame:
                frame[column] = frame[column].map(
                    lambda value: (
                        _digest(ast.literal_eval(value) if isinstance(value, str) else value)
                        if isinstance(value, (str, dict))
                        else None
                    )
                )
    if "total_return" in a:
        keys = ["segment_id", "recipe_id", "cost_scenario", "intraday_order"]
        a, b = (frame.sort_values(keys) for frame in (a, b))
    try:
        pd.testing.assert_frame_equal(
            a.reindex(sorted(a.columns), axis=1).reset_index(drop=True),
            b.reindex(sorted(b.columns), axis=1).reset_index(drop=True),
            check_dtype=False,
            check_exact=False,
            rtol=1e-10,
            atol=1e-12,
        )
    except AssertionError as exc:
        raise SurgeV2IdentityError(reason) from exc


def _run_path(research_id: str, project_root: Path | None, relative: str) -> Path:
    validate_research_id(research_id)
    root = (project_root or resolve_project_path(Path("."))).resolve()
    run = root / "outputs/surge_peer_v2" / research_id
    _require(run.resolve().is_relative_to(root / "outputs"), "research path escapes outputs")
    for name in (relative, ".work", "review/study"):
        _require((run / name).resolve().is_relative_to(run.resolve()), "stage path escapes run")
    return run


def _verified_study(
    repository: DataRepository, run: Path, research_id: str, progress: ProgressCallback | None
) -> tuple[dict[str, Any], tuple[date, ...], list[dict[str, Any]]]:
    build, sources = _parents(run, research_id)
    manifest = _read_json(run / "study/manifest.json")
    contract = SurgeV2Contract()
    calendar = repository.get_trading_dates(contract.history_start, contract.research_cutoff)
    saved = tuple(pd.to_datetime(pd.read_csv(run / "audit/calendar.csv").trade_date).dt.date)
    _require(
        tuple(day for day in saved if day <= contract.research_cutoff) == calendar,
        "review calendar differs from audit",
    )
    _require(
        manifest.get("execution_status") == "completed"
        and manifest.get("research_id") == research_id
        and manifest.get("raw_read_cutoff") == "2026-03-10"
        and manifest.get("contract_sha256") == build["contract_sha256"]
        and manifest.get("source_root_sha256") == build["source_root_sha256"]
        and manifest.get("research_source_root_sha256") == build["research_source_root_sha256"]
        and manifest.get("parent_manifest_sha256")
        == file_fingerprint(run / "build/manifest.json")["sha256"]
        and manifest.get("calendar") == [day.isoformat() for day in calendar]
        and manifest.get("research_verdict") == "pending"
        and manifest.get("recommendation_ready") is False,
        "review study parent identity differs",
    )
    _verify_files(run / "study", manifest["outputs"])
    for field in ("kind", "path"):
        _require(
            _source_identity(repository).get(field) == manifest["source_identity_after"].get(field),
            "review source location changed",
        )
    _check_source(repository, calendar, sources, progress)
    _same_frame(
        _table(run / "build/splits.csv"), build_surge_v2_splits(saved), "build splits differ"
    )
    return manifest, calendar, sources


def _identity(run: Path, manifest: dict[str, Any], code: dict[str, str]) -> dict[str, Any]:
    return {
        "research_id": manifest["research_id"],
        "contract_sha256": manifest["contract_sha256"],
        "source_root_sha256": manifest["source_root_sha256"],
        "research_source_root_sha256": manifest["research_source_root_sha256"],
        "study_manifest_sha256": file_fingerprint(run / "study/manifest.json")["sha256"],
        "audit_manifest_sha256": file_fingerprint(run / "audit/manifest.json")["sha256"],
        "build_manifest_sha256": file_fingerprint(run / "build/manifest.json")["sha256"],
        "calendar_sha256": _digest(manifest["calendar"]),
        "code_hashes": code,
    }


def _account_checks(
    state: SurgeV2AccountState, days: tuple[date, ...], recipe: str, segment: str, cost: int
) -> None:
    _require(state.next_calendar_index == len(days), "account calendar is incomplete")
    _require(
        [row["trade_date"] for row in state.daily_nav] == [day.isoformat() for day in days],
        "account NAV calendar differs",
    )
    cash = 5_000_000
    for row in state.cash_ledger:
        _require(
            row["cash_before_cents"] == cash and row["cost_scenario"] == cost,
            "account cash initial value or scenario differs",
        )
        cash = row["cash_after_cents"]
    _require(state.cash_cents == cash, "account terminal cash differs")
    filled = set()
    buy_counts: dict[str, int] = {}
    orders = {row["order_id"]: row for row in state.orders}
    _require(len(orders) == len(state.orders), "duplicate account order")
    trades = {row["trade_id"]: row for row in [*state.trades, *state.positions.values()]}
    prior_cash = 5_000_000
    prior_nav: int | None = 5_000_000
    peak, paused = 5_000_000, False
    history: dict[str, list[dict[str, Any]]] = {}
    for row in state.position_history:
        history.setdefault(row["trade_date"], []).append(row)
    for fill in state.fills:
        side = fill["side"]
        _require(
            fill["order_id"] not in filled and fill["order_id"] in orders,
            "fill has no unique order",
        )
        filled.add(fill["order_id"])
        order = orders[fill["order_id"]]
        _require(
            order["side"] == side
            and order["trade_date"] == fill["trade_date"]
            and order["ts_code"] == fill["ts_code"]
            and order["status"] == ("eligible" if side == "buy" else "resolved_proxy"),
            "order and fill differ",
        )
        _require(
            fill["recipe_id"] == recipe
            and str(fill["segment_id"]) == segment
            and fill["cost_scenario"] == cost,
            "account fill scenario differs",
        )
        value, fees = cash_flow(fill["effective_price_cents"], fill["quantity"], side)
        _require(
            fill["effective_price_cents"] == effective_price(fill["base_price_cents"], cost, side),
            "fill effective price differs",
        )
        for key, fee in fees.items():
            _require(fill[key] == fee, "fill fees differ")
        ledger = [
            row
            for row in state.cash_ledger
            if row["trade_id"] == fill["trade_id"]
            and row["trade_date"] == fill["trade_date"]
            and row["phase"] == fill["phase"]
        ]
        _require(
            len(ledger) == 1 and ledger[0]["delta_cents"] == value * (-1 if side == "buy" else 1),
            "fill cash movement differs",
        )
        trade = trades[fill["trade_id"]]
        _require(trade["quantity"] == fill["quantity"], "trade quantity differs")
        if side == "buy":
            buy_counts[fill["trade_date"]] = buy_counts.get(fill["trade_date"], 0) + 1
            _require(
                value == trade["buy_cash_cents"]
                and value <= order["budget_cents"]
                and 1 <= order["rank"] <= 5,
                "buy budget or rank differs",
            )
            _require(
                fill["quantity"]
                == maximum_quantity(
                    fill["ts_code"],
                    fill["effective_price_cents"],
                    trade["stop_cents"],
                    cost,
                    order["budget_cents"],
                    order["risk_budget_cents"],
                ),
                "buy lot or planned risk differs",
            )
        else:
            _require(
                fill["trade_date"] > trade["entry_date"] and value == trade["exit_cash_cents"],
                "D1 sale or exit cash differs",
            )
            if trade["status"] == "resolved_proxy":
                _same(
                    trade["net_return"], value / trade["buy_cash_cents"] - 1, "trade return differs"
                )
            else:
                _require(trade["net_return"] is None, "unknown trade return was filled")
    _require(len(state.cash_ledger) == len(state.fills), "cash and fill counts differ")
    _require(all(count <= 1 for count in buy_counts.values()), "daily new-position limit exceeded")
    for day_index, nav in enumerate(state.daily_nav):
        day = nav["trade_date"]
        daily_cash = [row for row in state.cash_ledger if row["trade_date"] == day]
        closing_cash = daily_cash[-1]["cash_after_cents"] if daily_cash else prior_cash
        bought = [row for row in state.fills if row["trade_date"] == day and row["side"] == "buy"]
        previous_positions = (
            history.get(state.daily_nav[day_index - 1]["trade_date"], []) if day_index else []
        )
        for fill in bought:
            order = orders[fill["order_id"]]
            _require(not paused and prior_nav is not None, "buy after pause or unknown NAV")
            assert prior_nav is not None
            sold_open = {
                row["trade_id"]
                for row in state.fills
                if row["trade_date"] == day and row["side"] == "sell" and row["phase"] == "open"
            }
            remaining = [row for row in previous_positions if row["trade_id"] not in sold_open]
            exposure = sum(row["quantity"] * row["last_mark_cents"] for row in remaining)
            budget = min(
                prior_cash,
                int(Decimal(prior_nav) * Decimal("0.25")),
                int(Decimal(prior_nav) * Decimal("0.50")) - exposure,
            )
            _require(
                order["overnight_budget_cents"] == prior_cash
                and order["budget_cents"] == budget
                and order["risk_budget_cents"] == int(Decimal(prior_nav) * Decimal("0.01")),
                "overnight cash or account limits differ",
            )
            _require(
                len(remaining) < 2,
                "position limit exceeded before entry",
            )
        positions = history.get(day, [])
        normal = [
            row
            for row in positions
            if row.get("reason") != "unverified_open_sale_equity_obligation"
        ]
        displayed = closing_cash + sum(row["quantity"] * row["last_mark_cents"] for row in normal)
        obligations = [row for row in state.corporate_obligations if row["trade_date"] <= day]
        known = not obligations and all(row["mark_quality"] == "current" for row in normal)
        _require(
            nav["cash_cents"] == closing_cash
            and nav["displayed_nav_cents"] == displayed
            and nav["positions"] == len(normal) + len(obligations)
            and nav["positions"] <= 2
            and (nav["nav_cents"] is not None) == known,
            "NAV cash valuation or position count differs",
        )
        if nav["nav_cents"] is not None:
            _require(
                all(row["mark_quality"] == "current" for row in positions),
                "known NAV uses unknown mark",
            )
            _require(nav["nav_cents"] == displayed, "NAV value differs")
            peak = max(peak, displayed)
            drawdown = float(1 - Decimal(displayed) / Decimal(peak))
            _same(nav["drawdown"], drawdown, "NAV drawdown differs")
            paused |= Decimal(1) - Decimal(displayed) / Decimal(peak) >= Decimal("0.10")
        else:
            _require(nav["drawdown"] is None, "unknown NAV has known drawdown")
        _require(nav["peak_cents"] == peak and nav["paused"] == paused, "NAV peak or pause differs")
        prior_cash, prior_nav = closing_cash, nav["nav_cents"]
    _require(
        state.corporate_cash_unknown == bool(state.corporate_obligations),
        "corporate cash state differs",
    )
    _require(
        state.peak_cents == peak and state.paused == paused and state.prior_nav_cents == prior_nav,
        "terminal NAV state differs",
    )


def _recompute_selection(
    summaries: pd.DataFrame, fits: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    rules = [
        assess_surge_v2_strategy(summaries, recipe.recipe_id, recipe.mechanism)
        for recipe in surge_v2_recipes()
    ]
    decisions = {
        mechanism: select_surge_v2_candidate(
            [row for row in rules if row["mechanism"] == mechanism]
        )
        for mechanism in ("h1", "h2", "h3")
    }
    models, finalists = [], []
    for mechanism, decision in decisions.items():
        selected = decision["recipe_id"]
        if selected is None:
            continue
        rule = next(row for row in rules if row["recipe_id"] == selected)
        model_id = mechanism + "-model"
        assessment = assess_surge_v2_strategy(summaries, model_id, mechanism)
        if not all(
            fits[f"fits/{model_id}/{segment}"]["status"] == "fitted" for segment in SEGMENTS
        ):
            assessment.update(status="insufficient_evidence", reason="model_fold_incomplete")
        replace, reason = can_replace_surge_v2_rule(rule, assessment)
        assessment.update(replaces_rule=replace, replacement_reason=reason, rule_recipe_id=selected)
        models.append(assessment)
        finalists.append(assessment if replace else rule)
    return {
        "mechanisms": decisions,
        "rules": rules,
        "models": models,
        "proposed_candidate": select_surge_v2_candidate(finalists),
        "freeze_status": "pending",
        "research_verdict": "pending",
        "recommendation_ready": False,
    }


def _publish(
    directory: Path,
    destination: Path,
    identity: dict[str, Any],
    stage: str,
    started: float,
    extra: dict[str, Any],
) -> None:
    files = {
        path.relative_to(directory).as_posix(): file_fingerprint(path)
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }
    _verify_files(directory, files)
    _atomic_json(
        directory / "manifest.json",
        {
            **identity,
            "contract_id": SurgeV2Contract().contract_id,
            "revision": SurgeV2Contract().revision,
            "engineering_revision": stage + "_v1",
            "cutoff": "2026-09-10",
            "raw_read_cutoff": "2026-03-10",
            "execution_status": "completed",
            "research_verdict": "pending",
            "recommendation_ready": False,
            "completed_at": datetime.now(UTC).isoformat(),
            "elapsed_seconds": time.monotonic() - started,
            "outputs": files,
            **extra,
        },
    )
    _require(not destination.exists(), "completed destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.replace(directory, destination)


def review_surge_v2_study(
    repository: DataRepository,
    research_id: str,
    *,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2ReviewResult:
    """Verify saved research, publish engineering findings, and never fit or replay accounts.

    Args:
        repository: Read-only source for research-prefix identity checks.
        research_id: Completed audit/build/study identity.
        progress: Optional verification progress callback.
        project_root: Project root or isolated offline test directory.
        attempt_id: Optional invocation identity.

    Returns:
        Completed review; verification failure blocks freeze without inventing a verdict.
    """
    run = _run_path(research_id, project_root, "review/study")
    with SingleWriterLock(run / ".review-study.lock"):
        _require(not (run / "review/study").exists(), "completed study review already exists")
        started = time.monotonic()
        manifest, calendar, sources = _verified_study(repository, run, research_id, progress)
        identity = _identity(run, manifest, _code_hashes())
        logger.info(
            "surge_v2 review_start research_id={} parent_sha256={}",
            research_id,
            identity["study_manifest_sha256"],
        )
        temporary = run / ".work" / ("review-study-" + uuid4().hex)
        temporary.mkdir(parents=True)
        findings, selection = _inspect_study(run, manifest, calendar, progress)
        verification = {
            **identity,
            "verification_passed": not findings,
            "findings": findings,
            "selection": selection,
            "scope": "study",
            "research_verdict": "pending",
            "recommendation_ready": False,
            "rule_count": 24,
            "rule_account_count": 24 * len(SEGMENTS) * 4,
        }
        _atomic_json(temporary / "verification.json", verification)
        (temporary / "audit.md").write_text(
            "# Surge v2 study verification\n\nEngineering verification: "
            + ("passed" if not findings else "failed")
            + "\n\nResearch verdict: pending.\n\n"
            + "\n".join("- " + row for row in findings),
            encoding="utf-8",
        )
        _emit(progress, "review_publication", 0, 1)
        current, _, _ = _verified_study(repository, run, research_id, progress)
        _require(
            _identity(run, current, _code_hashes()) == identity,
            "review identity changed during execution",
        )
        _check_source(repository, calendar, sources, progress)
        _parents(run, research_id)
        _verify_files(run / "study", current["outputs"])
        _require(
            _identity(run, current, _code_hashes()) == identity,
            "review identity changed before publication",
        )
        _publish(
            temporary,
            run / "review/study",
            identity,
            "study_review",
            started,
            {
                "parent_manifest": "study/manifest.json",
                "parent_manifest_sha256": identity["study_manifest_sha256"],
                "coverage_status": manifest["coverage_status"],
                "verification_passed": not findings,
                "attempt_id": attempt_id or uuid4().hex,
                "evidence_level": "saved_study_verification",
            },
        )
        _emit(progress, "review_publication", 1, 1)
        logger.info(
            "surge_v2 review_completed research_id={} passed={} elapsed={:.3f}",
            research_id,
            not findings,
            time.monotonic() - started,
        )
        return SurgeV2ReviewResult(
            research_id, run / "review/study", not findings, manifest["coverage_status"]
        )


def _inspect_study(
    run: Path,
    manifest: dict[str, Any],
    calendar: tuple[date, ...],
    progress: ProgressCallback | None,
) -> tuple[list[str], dict[str, Any]]:
    """Recompute each complete evidence block, then compare all saved selection decisions."""
    root = run / "study"
    ledger = _table(root / "trial_ledger.csv")
    recipes = surge_v2_recipes()
    rule_ids = {recipe.recipe_id for recipe in recipes}
    registered = ledger.loc[ledger.kind.eq("rule_registration")]
    _require(
        len(registered) == 24
        and set(registered.recipe_id) == rule_ids
        and bool(registered.recipe_id.is_unique)
        and ledger.trial_id.is_unique,
        "study rule registrations or trial IDs differ",
    )
    _require(
        bool(
            ledger.parent_manifest_sha256.eq(manifest["parent_manifest_sha256"]).all()
            and ledger.code_sha256.eq(_digest(manifest["code_hashes"])).all()
        ),
        "trial parent or code identity differs",
    )
    required = {
        f"accounts/{recipe}/{segment}/{cost}-{order}"
        for recipe in rule_ids
        for segment in SEGMENTS
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    }
    actual = set(ledger.loc[ledger.kind.eq("account"), "trial_id"])
    _require(required.issubset(actual), "study rule account budget is incomplete")
    block_identity = _digest(
        {
            key: manifest[key]
            for key in (
                "research_id",
                "contract_sha256",
                "parent_manifest_sha256",
                "source_root_sha256",
                "research_source_root_sha256",
                "code_hashes",
                "calendar",
                "engineering_revision",
            )
        }
    )
    block_keys = {
        name.rsplit("/", 1)[0] for name in manifest["outputs"] if name.endswith("/block.json")
    }
    fits: dict[str, dict[str, Any]] = {}
    summaries: list[dict[str, Any]] = []
    findings: list[str] = []
    months = sorted(
        {
            name.split("/")[1]
            for name in _read_json(run / "build/manifest.json")["outputs"]
            if name.startswith("months/")
        }
    )
    saved_selection = _read_json(root / "selection.json")
    selected_rules = {
        key: value["recipe_id"] for key, value in saved_selection["mechanisms"].items()
    }
    fit_inputs: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    for key in sorted(block_keys):
        files = {
            name[len(key) + 1 :]: value
            for name, value in manifest["outputs"].items()
            if name.startswith(key + "/")
        }
        _check_block(root / key, {"files": files}, block_identity)
        if key.startswith("fits/"):
            fits[key] = _read_json(root / key / "fit.json")
    _require(block_keys == actual | set(fits), "study block and trial registries differ")
    _require(
        set(ledger.loc[ledger.kind.eq("fit"), "trial_id"]) == set(fits),
        "study fit registry differs",
    )
    splits = _read(run / "build/splits.csv")
    for segment in SEGMENTS:
        first = date(int(segment), 1, 1) if segment != "supplement" else date(2026, 1, 1)
        last = date(int(segment), 12, 31) if segment != "supplement" else date(2026, 3, 10)
        days = tuple(day for day in calendar if first <= day <= last)
        relevant = [
            month for month in months if first.isoformat()[:7] <= month <= last.isoformat()[:7]
        ]

        def collect(name: str, relevant: list[str] = relevant) -> pd.DataFrame:
            return (
                pd.concat(
                    [_read(run / "build/months" / month / name) for month in relevant],
                    ignore_index=True,
                )
                if relevant
                else _read(run / "build/months" / months[0] / name).iloc[:0]
            )

        features, candidates, execution = (
            collect(name) for name in ("features.csv.gz", "candidates.csv.gz", "execution.csv.gz")
        )
        model_queues = {}
        for mechanism, selected in selected_rules.items():
            if selected is None:
                continue
            model_id = mechanism + "-model"
            key = f"fits/{model_id}/{segment}"
            _require(key in fits, "selected mechanism has missing model fold")
            if selected not in fit_inputs:
                fit_inputs[selected] = _fit_inputs(run, months, selected)
            inputs = fit_inputs[selected]
            try:
                _verify_fit(root / key, fits[key], inputs, splits, selected, segment)
            except SurgeV2IdentityError:
                findings.append(key + ": model_evidence_differs")
            if fits[key]["status"] == "fitted":
                model_queues[model_id] = build_surge_v2_model_candidates(
                    candidates.loc[candidates.recipe_id.eq(selected)],
                    _read(root / key / "predictions.csv.gz"),
                    days,
                    model_id,
                )
        keys = sorted(key for key in actual if key.split("/")[2] == segment)
        for key in keys:
            _, recipe, _, scenario = key.split("/")
            cost_str, order = scenario.split("-", 1)
            cost = int(cost_str)
            _require(
                cost in (10, 25) and order in ("stop_first", "target_first"),
                "account scenario escapes budget",
            )
            _require(recipe in rule_ids or recipe in model_queues, "unexpected model account")
            queue = (
                model_queues[recipe]
                if recipe in model_queues
                else candidates.loc[candidates.recipe_id.eq(recipe)]
            )
            state = SurgeV2AccountState.from_dict(_read_json(root / key / "account.json"))
            try:
                _account_checks(state, days, recipe, segment, cost)
                for name, frame in SurgeV2AccountResult(state).tables().items():
                    _same_frame(
                        _table(root / key / (name + ".csv.gz")), frame, "account sidecar differs"
                    )
                _same_frame(
                    _table(root / key / "candidates.csv.gz"), queue, "account frozen queue differs"
                )
                matching = freeze_surge_v2_controls(features, queue.loc[queue.is_top5.eq(True)])
                codes = {row.ts_code for row in _intents(queue, features)} | set(
                    matching.control_ts_code.dropna()
                )
                sessions = {
                    session.session_date: session
                    for session in execution_sessions([execution], days, codes)
                }

                def session_at(
                    day: date, code: str, sessions: dict[date, SurgeV2Session] = sessions
                ) -> SurgeV2Session:
                    return sessions[day]

                intents = _intents(queue, features)
                _exit_checks(state, days, sessions, cost, order)
                by_signal = {
                    (intent.signal_date.isoformat(), intent.ts_code): intent for intent in intents
                }
                for trade in [*state.trades, *state.positions.values()]:
                    intent = by_signal[(trade["signal_date"], trade["ts_code"])]
                    signal = intent.signal_date
                    entry_day = date.fromisoformat(trade["entry_date"])
                    _require(
                        days.index(entry_day) == days.index(signal) + 1
                        and trade["signal_index"] == days.index(signal),
                        "account entry maturity differs",
                    )
                    opened = sessions[entry_day].opens.get(trade["ts_code"])
                    _require(
                        check_v2_open(opened, "buy")[0] == "eligible",
                        "account bought at invalid opening",
                    )
                    assert opened is not None and opened.event.open_cents is not None
                    entry = effective_price(opened.event.open_cents, cost, "buy")
                    _require(
                        trade["entry_price_cents"] == entry
                        and trade["stop_cents"]
                        == round_cents(Decimal(entry) * (1 - Decimal(str(intent.stop_ratio))))
                        and trade["target_cents"]
                        == round_cents(Decimal(entry) * (1 + Decimal(str(intent.target_ratio))))
                        and trade["stop_policy"] == intent.stop_policy,
                        "account frozen thresholds differ",
                    )

                labels = label_surge_v2_account(
                    days,
                    state,
                    intents,
                    session_at,
                )
                _same_frame(_table(root / key / "labels.csv.gz"), labels, "account labels differ")
                _same_frame(
                    _table(root / key / "matching.csv.gz"), matching, "frozen matching pool differs"
                )
                controls = _table(root / key / "controls.csv.gz")
                _verify_controls(
                    labels, matching, controls, cost, segment, recipe, order, days, sessions
                )
                _same(
                    _read_json(root / key / "statistics.json"),
                    surge_v2_matched_statistics(labels, controls),
                    "matched statistics differ",
                )
            except (SurgeV2IdentityError, ValueError):
                findings.append(key + ": account_evidence_differs")
            summary = summarize_surge_v2_account(
                state, _table(root / key / "labels.csv.gz"), recipe, segment, cost, order, 5_000_000
            )
            try:
                _same(_read_json(root / key / "summary.json"), summary, "account summary differs")
            except SurgeV2IdentityError:
                findings.append(key + ": summary_differs")
            summaries.append(summary)
            _emit(progress, "review_accounts", len(summaries), len(actual), detail=key)
    _require(len(summaries) == len(actual), "account segment escapes budget")
    selection = _recompute_selection(pd.DataFrame(summaries), fits)
    expected_models = {
        f"fits/{mechanism}-model/{segment}"
        for mechanism, decision in selection["mechanisms"].items()
        if decision["recipe_id"] is not None
        for segment in SEGMENTS
    }
    _require(set(fits) == expected_models, "conditional fit budget differs")
    expected_accounts = required | {
        f"accounts/{key.split('/')[1]}/{key.split('/')[2]}/{cost}-{order}"
        for key, fit in fits.items()
        if fit["status"] == "fitted"
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    }
    _require(actual == expected_accounts, "conditional account budget differs")
    try:
        _same(saved_selection, selection, "study selection differs")
        _same_frame(
            _table(root / "account_summary.csv"),
            pd.DataFrame(summaries),
            "study account summary differs",
        )
        _same_frame(
            _table(root / "rule_summary.csv"),
            pd.DataFrame([row for row in summaries if row["recipe_id"] in rule_ids]),
            "study rule summary differs",
        )
    except SurgeV2IdentityError:
        findings.append("selection_or_root_summary_differs")
    for mechanism, decision in selection["mechanisms"].items():
        skipped = ledger.loc[ledger.trial_id.eq(mechanism + "-model-skipped")]
        _require(
            (len(skipped) == 1 and skipped.iloc[0].reason == decision["reason"])
            if decision["recipe_id"] is None
            else skipped.empty,
            "model skip reason differs",
        )
    model_rows = []
    for mechanism, decision in selection["mechanisms"].items():
        if decision["recipe_id"] is None:
            model_rows.append(
                {"mechanism": mechanism, "status": "skipped", "reason": decision["reason"]}
            )
        else:
            for segment in SEGMENTS:
                model_rows.append(
                    {
                        "mechanism": mechanism,
                        "recipe_id": mechanism + "-model",
                        "rule_recipe_id": decision["recipe_id"],
                        "segment_id": segment,
                        **fits[f"fits/{mechanism}-model/{segment}"],
                    }
                )
    try:
        _same_frame(
            _table(root / "model_summary.csv"), pd.DataFrame(model_rows), "model summary differs"
        )
    except SurgeV2IdentityError:
        findings.append("model_summary_differs")
    return findings, selection


def _verify_fit(
    directory: Path,
    fit: dict[str, Any],
    inputs: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame],
    splits: pd.DataFrame,
    recipe: str,
    segment: str,
) -> None:
    train, calibration, evaluation, samples = prepare_surge_v2_samples(
        *inputs, splits, recipe, segment
    )
    _same(fit["samples"], samples, "fit sample funnel differs")
    shortfall = ""
    for name, limits in (("training", (2000, 126, 50)), ("calibration", (500, 40, 20))):
        count = samples[name]
        if (
            count["rows"] < limits[0]
            or count["dates"] < limits[1]
            or min(count["positive"], count["negative"]) < limits[2]
        ):
            shortfall = name + "_sample_shortfall"
            break
    if shortfall:
        _require(
            fit["status"] == "insufficient_evidence" and fit["reason"] == shortfall,
            "fit sample threshold differs",
        )
        return
    _require(fit["status"] in ("fitted", "insufficient_evidence"), "invalid fit status")
    if fit["status"] != "fitted":
        _require(
            fit["reason"] in ("calibration_invalid", "prediction_invalid"),
            "invalid fit failure reason",
        )
        return
    for native_name in ("classifier", "regressor"):
        native = (directory / "models" / (native_name + ".txt")).read_text(encoding="utf-8")
        parameters = dict(re.findall(r"^\[([^:\n]+): ([^\n]*)\]$", native, flags=re.MULTILINE))
        for name, value in {
            **PARAMETERS,
            "num_iterations": NUM_BOOST_ROUND,
            "early_stopping_round": 0,
        }.items():
            _require(
                name in parameters
                and Decimal(parameters[name])
                == Decimal(str(int(value) if isinstance(value, bool) else value)),
                "native LightGBM parameters differ",
            )
    models = load_surge_v2_models(directory / "models")
    metadata = models.calibration
    _require(
        metadata["parameters"] == PARAMETERS
        and metadata["rounds"] == NUM_BOOST_ROUND
        and metadata["recipe_id"] == recipe
        and metadata["segment_id"] == segment
        and metadata["fit_id"] == fit["fit_id"],
        "model identity differs",
    )
    _same(metadata["samples"], samples, "model sample counts differ")
    for name, frame in (("training", train), ("calibration", calibration)):
        _require(
            metadata[name + "_end"] == str(frame.signal_date.max())
            and metadata[name + "_weight_sha256"]
            == hashlib.sha256(date_equal_weights(frame.signal_date).tobytes()).hexdigest(),
            "model date weights differ",
        )
    for booster, objective in ((models.classifier, "binary"), (models.regressor, "regression")):
        _require(
            booster.feature_name() == metadata["feature_columns"]
            and booster.dump_model()["objective"].split()[0] == objective
            and 1 <= booster.current_iteration() <= 120,
            "native model contract differs",
        )
    b, delta = calibrate_surge_v2(
        np.asarray(models.classifier.predict(_matrix(calibration)), dtype=float),
        np.asarray(models.regressor.predict(_matrix(calibration)), dtype=float),
        calibration.sellable_window_target_touch.to_numpy(dtype=float),
        calibration.net_return.to_numpy(dtype=float),
        date_equal_weights(calibration.signal_date),
    )
    _same(metadata["intercept"], b, "model calibration intercept differs")
    _same(metadata["delta"], delta, "model calibration residual differs")
    _same_frame(
        _table(directory / "predictions.csv.gz"),
        models.predict(evaluation),
        "model predictions differ",
    )


def _exit_checks(
    state: SurgeV2AccountState,
    days: tuple[date, ...],
    sessions: dict[date, SurgeV2Session],
    cost: int,
    order: str,
) -> None:
    """Verify saved daily positions and sell fills against the frozen price policy."""
    history: dict[str, dict[str, Any]] = {}
    fills = {
        (row["trade_date"], row["trade_id"]): row for row in state.fills if row["side"] == "sell"
    }
    closed = {row["trade_id"]: row for row in state.trades}
    rows = {
        (row["trade_date"], row["trade_id"]): row
        for row in state.position_history
        if row.get("reason") != "unverified_open_sale_equity_obligation"
    }
    for day in days:
        today = day.isoformat()
        for trade_id, previous in list(history.items()):
            code = previous["ts_code"]
            session = sessions[day]
            age = days.index(day) - previous["signal_index"]
            price, reason, phase = None, "", ""
            if not previous["corporate_action_unknown"]:
                price, status, reason = _open_exit(previous, session.opens.get(code), age)
                phase = "open"
                if (
                    price is None
                    and not status
                    and not _factor_unknown(previous, session.bars.get(code))
                ):
                    price, _, reason, _ = _bar_exit(previous, session.bars.get(code), age, order)
                    phase = "bar"
            fill = fills.get((today, trade_id))
            _require((fill is not None) == (price is not None), "saved exit timing differs")
            if fill is not None:
                assert price is not None
                _require(
                    fill["base_price_cents"] == price
                    and fill["effective_price_cents"] == effective_price(price, cost, "sell")
                    and fill["phase"] == phase
                    and closed[trade_id]["exit_reason"] == reason,
                    "saved exit policy differs",
                )
                history.pop(trade_id)
        for (row_day, trade_id), row in rows.items():
            if row_day == today:
                history[trade_id] = row
    _require(
        set(fills) == {(row["exit_date"], row["trade_id"]) for row in state.trades},
        "saved sell and closed trade identities differ",
    )


def _verify_controls(
    labels: pd.DataFrame,
    matching: pd.DataFrame,
    controls: pd.DataFrame,
    cost: int,
    segment: str,
    recipe: str,
    order: str,
    days: tuple[date, ...],
    sessions: dict[date, SurgeV2Session],
) -> None:
    expected = []
    for trade in _records(labels):
        pool = matching.loc[
            pd.to_datetime(matching.signal_date).dt.strftime("%Y-%m-%d").eq(trade["signal_date"])
            & matching.strategy_ts_code.eq(trade["ts_code"])
        ]
        for control in _records(pool):
            expected.append((trade["signal_date"], trade["ts_code"], control["control_ts_code"]))
    actual = [
        (row["signal_date"], row["strategy_ts_code"], row.get("control_ts_code"))
        for row in _records(controls)
    ]
    _require(
        sorted(expected, key=str) == sorted(actual, key=str),
        "control pool members or counts differ",
    )
    for control in _records(controls):
        _require(
            control["cost_scenario"] == cost
            and str(control["segment_id"]) == segment
            and control["recipe_id"] == recipe
            and control["intraday_order"] == order,
            "control scenario differs",
        )
        if control.get("matching_status") == "matching_missing":
            _require(
                control.get("sellable_window_target_touch") is None, "missing match has known label"
            )
        elif control.get("entry_status") != "bought_proxy":
            _require(control.get("net_return") is None, "unbought control has known return")
            _require(
                all(
                    control.get(name) is None
                    for name in (
                        "sellable_window_target_touch",
                        "entry_day_target_touch",
                        "target_before_stop_proxy",
                        "next_day_close_limit",
                    )
                ),
                "unbought control has known label",
            )
            strategy = next(
                row
                for row in _records(labels)
                if row["signal_date"] == control["signal_date"]
                and row["ts_code"] == control["strategy_ts_code"]
            )
            day = date.fromisoformat(control["signal_date"])
            index = days.index(day) + 1
            expected_entry = "entry_unknown"
            if index < len(days):
                opening = sessions[days[index]].opens.get(control["control_ts_code"])
                status, _ = check_v2_open(opening, "buy")
                expected_entry = "entry_unknown" if status == "unknown" else "not_bought"
                if status == "eligible":
                    assert opening is not None and opening.event.open_cents is not None
                    entry = effective_price(opening.event.open_cents, cost, "buy")
                    fixed = 0.04 if control["board"] == "main" else 0.06
                    stop = (
                        fixed
                        if control["stop_policy"] == "fixed"
                        else float(np.clip(1.5 * control["control_atr20_ratio"], 0.02, fixed))
                    )
                    quantity = maximum_quantity(
                        control["control_ts_code"],
                        entry,
                        round_cents(Decimal(entry) * (1 - Decimal(str(stop)))),
                        cost,
                        strategy["buy_budget_cents"],
                        strategy["risk_budget_cents"],
                    )
                    expected_entry = "bought_proxy" if quantity > 0 else "insufficient_lot_budget"
            _require(control.get("entry_status") == expected_entry, "control entry status differs")
        else:
            strategy = next(
                row
                for row in _records(labels)
                if row["signal_date"] == control["signal_date"]
                and row["ts_code"] == control["strategy_ts_code"]
            )
            day = date.fromisoformat(control["signal_date"])
            code = control["control_ts_code"]
            _require(
                control["budget_cents"] == strategy["buy_budget_cents"], "control budget differs"
            )
            fixed = 0.04 if control["board"] == "main" else 0.06
            stop = (
                fixed
                if control["stop_policy"] == "fixed"
                else float(np.clip(1.5 * control["control_atr20_ratio"], 0.02, fixed))
            )
            target = 0.08 if control["board"] == "main" else 0.12
            entry = control["entry_price_cents"]
            entry_day = date.fromisoformat(control["entry_date"])
            _require(days.index(entry_day) == days.index(day) + 1, "control entry maturity differs")
            opening = sessions[entry_day].opens.get(code)
            _require(
                check_v2_open(opening, "buy")[0] == "eligible", "control bought at invalid opening"
            )
            assert opening is not None and opening.event.open_cents is not None
            _require(
                entry == effective_price(opening.event.open_cents, cost, "buy"),
                "control entry price differs",
            )
            _require(
                control["stop_cents"] == round_cents(Decimal(entry) * (1 - Decimal(str(stop))))
                and control["target_cents"]
                == round_cents(Decimal(entry) * (1 + Decimal(str(target)))),
                "control thresholds differ",
            )
            _require(
                control["quantity"]
                == maximum_quantity(
                    code,
                    entry,
                    control["stop_cents"],
                    cost,
                    strategy["buy_budget_cents"],
                    strategy["risk_budget_cents"],
                ),
                "control lot or risk differs",
            )
            _require(
                control["buy_cash_cents"] == cash_flow(entry, control["quantity"], "buy")[0],
                "control buy cash differs",
            )
            if control.get("exit_status") == "resolved_proxy":
                sell = cash_flow(control["exit_price_cents"], control["quantity"], "sell")[0]
                _require(control["exit_cash_cents"] == sell, "control exit cash differs")
                if control["net_return"] is not None:
                    _same(
                        control["net_return"],
                        sell / control["buy_cash_cents"] - 1,
                        "control return differs",
                    )
            entry_bar = sessions[entry_day].bars.get(code)
            intent = SurgeV2Intent(
                day,
                code,
                "matched-control",
                1,
                control["stop_policy"],
                stop,
                target,
                entry_bar.adj_factor if entry_bar is not None else None,
            )
            trade = {**control, "trade_id": control["event_key"]}
            state = SurgeV2AccountState("label-only", 0, None, 0, trades=[trade])
            observed = _records(
                label_surge_v2_account(days, state, (intent,), lambda day, code: sessions[day])
            )[0]
            # 独立控制沿用 V2-2 标签口径：可卖窗口以 D1 因子为基准，D2 收盘标签独立。
            original_factor = (
                Decimal(str(control["control_adj_factor"]))
                if control["control_adj_factor"] is not None
                else None
            )
            if (
                entry_bar is None
                or entry_bar.adj_factor != original_factor
                or original_factor is None
            ):
                observed["entry_day_target_touch"] = None
                observed["entry_day_target_touch_known_date"] = None
            d2_index = days.index(day) + 2
            d2 = days[d2_index] if d2_index < len(days) else None
            next_bar = sessions[d2].bars.get(code) if d2 is not None else None
            observed["next_day_close_limit"] = None
            observed["next_day_close_limit_known_date"] = None
            if (
                next_bar is not None
                and next_bar.has_valid_prices
                and next_bar.up_limit_cents is not None
            ):
                assert next_bar.close_cents is not None
                observed["next_day_close_limit"] = next_bar.close_cents >= next_bar.up_limit_cents
                observed["next_day_close_limit_known_date"] = (
                    d2.isoformat() if d2 is not None else None
                )
            for name in (
                "sellable_window_target_touch",
                "sellable_window_target_touch_known_date",
                "entry_day_target_touch",
                "entry_day_target_touch_known_date",
                "target_before_stop_proxy",
                "target_before_stop_proxy_known_date",
                "next_day_close_limit",
                "next_day_close_limit_known_date",
                "net_return_known_date",
            ):
                _same(control.get(name), observed.get(name), "control labels differ")
