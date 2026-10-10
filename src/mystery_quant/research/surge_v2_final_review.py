"""Read-only verification of the unique frozen final historical daily proxy."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.backtest.surge_v2_account import SurgeV2AccountResult, SurgeV2AccountState
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import file_fingerprint
from mystery_quant.dataset.surge_v2_build import _run_contract
from mystery_quant.dataset.surge_v2_events import execution_sessions
from mystery_quant.dataset.surge_v2_final import FINAL_END, FINAL_START, read_surge_v2_final_month
from mystery_quant.dataset.surge_v2_workflow import (
    _atomic_json,
    _digest,
    _month_bounds,
    _read_json,
    _source_identity,
    _verify_files,
)
from mystery_quant.factors.surge_v2_features import FEATURE_COLUMNS
from mystery_quant.model.surge_v2 import NUM_BOOST_ROUND, PARAMETERS
from mystery_quant.research.surge_v2_final import _final_calendar_complete, _verified_freeze
from mystery_quant.research.surge_v2_final_metrics import (
    assess_surge_v2_final_scenario,
    summarize_surge_v2_final,
)
from mystery_quant.research.surge_v2_metrics import (
    label_surge_v2_account,
    summarize_surge_v2_account,
)
from mystery_quant.research.surge_v2_review import (
    SurgeV2ReviewResult,
    _account_checks,
    _exit_checks,
    _publish,
    _require,
    _run_path,
    _same,
    _same_frame,
    _table,
    _verify_controls,
)
from mystery_quant.research.surge_v2_review import _code_hashes as _study_review_code_hashes
from mystery_quant.research.surge_v2_statistics import (
    freeze_surge_v2_controls,
    surge_v2_matched_statistics,
)
from mystery_quant.research.surge_v2_study import _check_block, _emit, _intents, _read, _records
from mystery_quant.selection.surge_v2_contract import SurgeV2IdentityError
from mystery_quant.selection.surge_v2_rules import SurgeV2Recipe, percentile
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2Session,
    check_v2_open,
    effective_price,
    round_cents,
)
from mystery_quant.utils.progress import ProgressCallback


def _code_hashes() -> dict[str, str]:
    root = Path(__file__).resolve().parents[1]
    names = (
        "research/surge_v2_final_review.py",
        "research/surge_v2_final.py",
        "research/surge_v2_final_metrics.py",
        "research/surge_v2_freeze.py",
        "dataset/surge_v2_final.py",
    )
    return {
        **_study_review_code_hashes(),
        **{name: str(file_fingerprint(root / name)["sha256"]) for name in names},
    }


def _saved_state(path: Path) -> SurgeV2AccountState:
    value = _read_json(path)
    payload = {key: item for key, item in value.items() if key != "state_sha256"}
    checksum = hashlib.sha256(
        json.dumps(payload, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()
    _require(value.get("state_sha256") == checksum, "saved final account content identity differs")
    # 恢复入口还校验现金业务；只读复核需将业务矛盾登记为发现项，不能在这里提前退出。
    return SurgeV2AccountState(**payload)


def _verified_final(
    repository: DataRepository, run: Path, research_id: str, progress: ProgressCallback | None
) -> tuple[dict[str, Any], dict[str, Any], tuple[date, ...]]:
    for stage in ("audit", "build", "study", "review/study", "freeze", "final"):
        _require(
            (run / stage).resolve().is_relative_to(run.resolve()), "final parent path escapes run"
        )
    manifest = _read_json(run / "final/manifest.json")
    _require(
        manifest.get("research_id") == research_id
        and manifest.get("execution_status") == "completed"
        and manifest.get("raw_read_cutoff") == FINAL_END.isoformat()
        and manifest.get("recommendation_ready") is False,
        "final review requires completed final evidence",
    )
    _verify_files(run / "final", manifest["outputs"])
    parent, frozen, calendar, audited = _verified_freeze(
        repository, run, research_id, manifest["frozen_recipe_sha256"], progress
    )
    identity = _read_json(run / "final/frozen_identity.json")
    _require(
        identity["research_id"] == research_id
        and identity["frozen_recipe_sha256"] == manifest["frozen_recipe_sha256"]
        and identity["parent_manifest_sha256"]
        == file_fingerprint(run / "freeze/manifest.json")["sha256"]
        and identity["contract_sha256"] == parent["contract_sha256"]
        and identity["source_root_sha256"] == parent["source_root_sha256"]
        and identity["calendar"] == [day.isoformat() for day in calendar],
        "final frozen parent identity differs",
    )
    for field, value in identity.items():
        _same(manifest.get(field), value, "final manifest and saved identity differ")
    _require(
        set(identity["parents"]) == {"audit", "build", "study", "review/study", "freeze"},
        "final parent registry differs",
    )
    for stage, fingerprint in identity["parents"].items():
        _same(file_fingerprint(run / stage / "manifest.json"), fingerprint, "final parent changed")
        _verify_files(run / stage, _read_json(run / stage / "manifest.json")["outputs"])
    bounds = _month_bounds(date(2026, 3, 1), FINAL_END)
    expected = {"months/" + start.isoformat()[:7] for start, _ in bounds} | {
        f"accounts/{frozen['recipe_id']}/final/{cost}-{order}"
        for cost in (10, 25)
        for order in ("stop_first", "target_first")
    }
    actual = {
        name.rsplit("/", 1)[0] for name in manifest["outputs"] if name.endswith("/block.json")
    }
    _require(actual == expected, "final month or unique account task registry differs")
    _require(
        all(
            not name.startswith(("months/", "accounts/"))
            or any(name.startswith(key + "/") for key in expected)
            for name in manifest["outputs"]
        ),
        "final contains an unexpected policy artifact",
    )
    for key in expected:
        files = {
            name[len(key) + 1 :]: value
            for name, value in manifest["outputs"].items()
            if name.startswith(key + "/")
        }
        _check_block(run / "final" / key, {"files": files}, _digest(identity))
        if key.startswith("accounts/"):
            _saved_state(run / "final" / key / "account.json")
    sources = _read_json(run / "final/source_hashes.json")
    _require(
        set(sources) == {"months/" + start.isoformat()[:7] for start, _ in bounds},
        "final source month registry differs",
    )
    before = _source_identity(repository)
    _require(
        all(
            before.get(field) == manifest["source_identity_after"].get(field)
            for field in ("kind", "path")
        ),
        "final source location differs",
    )
    for count, (start, end) in enumerate(bounds, 1):
        _, _, hashes = read_surge_v2_final_month(repository, start, end, calendar, audited)
        _same(hashes, sources["months/" + start.isoformat()[:7]], "final consumed source changed")
        _emit(progress, "final_review_sources", count, len(bounds), "month", start.isoformat()[:7])
    _same(_source_identity(repository), before, "source changed during final review verification")
    return manifest, frozen, calendar


def _qualified(features: pd.DataFrame, recipe: SurgeV2Recipe) -> tuple[pd.DataFrame, list[str]]:
    """Check saved input qualification and score fields without constructing candidate queues."""
    f = features.copy()
    if f.empty:
        f["score_known"] = pd.Series(dtype=bool)
        return f, []
    market = f.board_breadth.ge(0.35) & f.board_r1.ge(-0.02)
    if recipe.mechanism == "h1":
        mask = (
            f[f"high{(20, 60)[recipe.a]}_distance"].gt(0)
            & f.amount_ratio20.ge((1.5, 2.0)[recipe.b])
            & f.close_position.ge(0.7)
            & f.r1.gt(0)
            & market
        )
        ratio = pd.to_numeric(f.amount_ratio20, errors="raise")
        f["log_amount_ratio20"] = np.log(ratio.where(ratio.gt(0)).to_numpy(dtype=float))
        fields = ["excess_r5", "log_amount_ratio20", "close_position"]
    elif recipe.mechanism == "h2":
        mask = (
            f.board_r3_prev.le((-0.02, -0.03)[recipe.a])
            & f.excess_r5.ge((0, 0.02)[recipe.b])
            & f.board_r1.gt(0)
            & f.board_breadth.ge(0.55)
            & f.r1.gt(0)
            & f.breakout_prev_high.gt(0)
        )
        fields = ["excess_r5", "r1", "close_position"]
    else:
        mask = (
            f.r20_prev.ge((0.10, 0.15)[recipe.a])
            & f.pullback_amount_ratio.le((0.6, 0.8)[recipe.b])
            & f.ma5_prev_ge_ma20.eq(True)
            & f.ma20_prev_ge_past.eq(True)
            & f.pullback_r3.between(-0.06, -0.01)
            & f.pullback_above_ma20.eq(True)
            & f.breakout_high3.gt(0)
            & f.r1.gt(0)
            & f.amount_ge_pullback.eq(True)
            & market
        )
        f["negative_pullback_amount"] = -f.pullback_amount_ratio
        fields = ["r20_prev", "negative_pullback_amount", "close_position"]
    f = f.loc[f.rule_eligible.eq(True) & mask].copy()
    f[fields] = f[fields].apply(pd.to_numeric, errors="raise")
    valid = pd.DataFrame(np.isfinite(f[fields].to_numpy(dtype=float)), index=f.index).all(axis=1)
    if recipe.s == 1:
        valid &= f.atr20_ratio.notna()
    f["score_known"] = valid
    return f, fields


def _queue_checks(
    features: pd.DataFrame,
    queue: pd.DataFrame,
    days: tuple[date, ...],
    frozen: dict[str, Any],
    predictions: pd.DataFrame | None,
    calibration: dict[str, Any] | None,
) -> None:
    recipe = SurgeV2Recipe(**frozen["rule"])
    _require(set(queue.recipe_id) == {frozen["recipe_id"]}, "final queue includes another policy")
    eligible, fields = _qualified(features, recipe)
    valid = eligible.loc[eligible.score_known].copy()
    selected = queue.loc[queue.queue_status.eq("candidate")].copy()
    keys = ["signal_date", "ts_code"]
    _require(not selected.duplicated(keys).any(), "duplicate final candidate")
    if predictions is not None:
        assert calibration is not None
        predictions = predictions.copy()
        # 无预测月份只有表头；concat 后可能保留 object，先验证数值再做有限性与校准检查。
        for column in ("raw_probability", "raw_prediction", "calibrated_probability", "score"):
            predictions[column] = pd.to_numeric(predictions[column], errors="raise")
        _same_frame(
            predictions[keys].sort_values(keys),
            valid[keys].sort_values(keys),
            "prediction qualified sample differs",
        )
        values = predictions[
            ["raw_probability", "raw_prediction", "calibrated_probability", "score"]
        ]
        _require(
            bool(
                np.isfinite(values.to_numpy()).all()
                and predictions.raw_probability.between(0, 1).all()
            ),
            "final predictions invalid",
        )
        p = predictions.raw_probability.clip(1e-6, 1 - 1e-6)
        expected = predictions.copy()
        expected["calibrated_probability"] = 1 / (
            1 + np.exp(-(np.log(p / (1 - p)) + calibration["intercept"]))
        )
        expected["score"] = predictions.raw_prediction + calibration["delta"]
        _same_frame(predictions, expected, "saved calibration application differs")
        wanted = (
            predictions.loc[predictions.score.gt(0)]
            .sort_values(
                ["signal_date", "calibrated_probability", "score", "ts_code"],
                ascending=[True, False, False, True],
            )
            .copy()
        )
        _same_frame(selected[wanted.columns], wanted, "model queue score or sample differs")
    else:
        _same_frame(
            selected[keys].sort_values(keys),
            valid[keys].sort_values(keys),
            "rule qualification sample differs",
        )
        wanted = valid[keys].copy()
        wanted["score"] = (
            sum(valid.groupby("signal_date")[field].transform(percentile) for field in fields) / 3
        )
        wanted = wanted.sort_values(
            ["signal_date", "score", "ts_code"], ascending=[True, False, True]
        )
        _same_frame(selected[[*keys, "score"]], wanted, "rule percentile score differs")
        excluded = queue.loc[queue.queue_status.eq("score_unknown")]
        _same_frame(
            excluded[keys].sort_values(keys),
            eligible.loc[~eligible.score_known, keys].sort_values(keys),
            "unknown score sample differs",
        )
        _require(not excluded.is_top5.any(), "unknown score entered Top5")
    wanted["rank"] = wanted.groupby("signal_date").cumcount() + 1
    wanted["is_top5"] = wanted["rank"].le(5)
    _same_frame(
        selected[[*keys, "rank", "is_top5"]],
        wanted[[*keys, "rank", "is_top5"]],
        "final frozen Top5 order differs",
    )
    empty = queue.loc[queue.queue_status.eq("queue_empty")]
    _require(
        set(empty.signal_date) == set(days) - set(selected.signal_date)
        and empty.signal_date.is_unique
        and not empty.is_top5.any(),
        "empty queue dates differ",
    )
    _require(
        bool(queue.queue_status.isin(["candidate", "queue_empty", "score_unknown"]).all()),
        "unknown final queue status",
    )
    if predictions is not None:
        _require(not queue.queue_status.eq("score_unknown").any(), "unexpected model score status")
    if selected.empty:
        return
    checked = selected.merge(
        features[[*keys, "board", "atr20_ratio", "atr20_yuan"]],
        on=keys,
        suffixes=("", "_input"),
        validate="one_to_one",
    )
    fixed = np.where(checked.board.eq("main"), 0.04, 0.06)
    _require(
        bool(
            np.allclose(
                checked.stop_ratio,
                fixed if recipe.s == 0 else np.clip(1.5 * checked.atr20_ratio, 0.02, fixed),
            )
            and np.allclose(checked.target_ratio, np.where(checked.board.eq("main"), 0.08, 0.12))
            and checked.stop_policy.eq("fixed" if recipe.s == 0 else "atr").all()
        ),
        "candidate frozen thresholds differ",
    )


def _cost_pairs(labels: dict[tuple[int, str], pd.DataFrame]) -> pd.DataFrame:
    columns = [
        "signal_date",
        "ts_code",
        "intraday_order",
        "pair_status",
        "quantity_10",
        "quantity_25",
        "status_10",
        "status_25",
        "net_return_10",
        "net_return_25",
        "return_difference_25_minus_10",
    ]
    rows = []
    for order in ("stop_first", "target_first"):
        by_cost = {
            cost: {
                (row["signal_date"], row["ts_code"]): row for row in _records(labels[(cost, order)])
            }
            for cost in (10, 25)
        }
        for signal, code in sorted(set(by_cost[10]) | set(by_cost[25])):
            a, b = by_cost[10].get((signal, code)), by_cost[25].get((signal, code))
            row = {
                "signal_date": signal,
                "ts_code": code,
                "intraday_order": order,
                "pair_status": "common" if a and b else "only_10" if a else "only_25",
            }
            for cost, value in ((10, a), (25, b)):
                for name in ("quantity", "status", "net_return"):
                    row[f"{name}_{cost}"] = value.get(name) if value else None
            row["return_difference_25_minus_10"] = (
                b["net_return"] - a["net_return"]
                if a and b and a.get("net_return") is not None and b.get("net_return") is not None
                else None
            )
            rows.append(row)
    return pd.DataFrame(rows, columns=columns)


def _mark_checks(state: SurgeV2AccountState, sessions: dict[date, SurgeV2Session]) -> None:
    previous: dict[str, dict[str, Any]] = {}
    for row in state.position_history:
        if row.get("reason") == "unverified_open_sale_equity_obligation":
            continue
        prior = previous.get(row["trade_id"])
        day = date.fromisoformat(row["trade_date"])
        bar = sessions[day].bars.get(row["ts_code"])
        mark = prior["last_mark_cents"] if prior is not None else row["entry_price_cents"]
        if bar is not None and bar.close_cents is not None and bar.close_cents > 0:
            mark, quality = bar.close_cents, "current"
        else:
            quality = "stale_valuation" if mark else "unknown"
        if row["corporate_action_unknown"]:
            quality = "unknown"
        _require(
            row["last_mark_cents"] == mark and row["mark_quality"] == quality,
            "saved mark differs from final execution close",
        )
        if prior is not None:
            changed = (
                bar is None
                or bar.adj_factor is None
                or not bar.adj_factor.is_finite()
                or prior["last_factor"] is None
                or Decimal(prior["last_factor"]) != bar.adj_factor
            )
            _require(
                row["corporate_action_unknown"] == (prior["corporate_action_unknown"] or changed),
                "saved company action state differs",
            )
        previous[row["trade_id"]] = row
    for position in state.positions.values():
        _require(position["trade_id"] in previous, "terminal position has no saved mark history")
        last = previous[position["trade_id"]]
        _require(
            last["trade_date"] == state.daily_nav[-1]["trade_date"],
            "terminal position mark is not at cutoff",
        )
        for key, value in position.items():
            _same(last.get(key), value, "terminal position differs from saved history")


def _inspect_final(
    run: Path,
    manifest: dict[str, Any],
    frozen: dict[str, Any],
    calendar: tuple[date, ...],
    progress: ProgressCallback | None,
) -> tuple[list[str], dict[str, Any], pd.DataFrame, dict[str, Any]]:
    root = run / "final"
    days = tuple(day for day in calendar if FINAL_START <= day <= FINAL_END)
    months = [
        "months/" + start.isoformat()[:7] for start, _ in _month_bounds(date(2026, 3, 1), FINAL_END)
    ]

    def collect(name: str) -> pd.DataFrame:
        parts = [_read(root / key / name) for key in months]
        if name == "quality.csv.gz":
            # 上游空 raw 的质量表沿用 trade_date 表头；只规范化空表，不填充业务行。
            parts = [
                part.rename(columns={"trade_date": "signal_date"})
                if part.empty and "signal_date" not in part
                else part
                for part in parts
            ]
        return pd.concat(parts, ignore_index=True)

    features, quality, execution, queue = (
        collect(name)
        for name in ("features.csv.gz", "quality.csv.gz", "execution.csv.gz", "candidates.csv.gz")
    )
    findings: list[str] = []
    calibration = None
    predictions = None
    if frozen["strategy_kind"] == "model":
        calibration = _read_json(run / "freeze/models/calibration.json")
        predictions = collect("predictions.csv.gz")
    try:
        for key in months:
            for name, date_field in (
                ("features.csv.gz", "signal_date"),
                ("quality.csv.gz", "signal_date"),
                ("execution.csv.gz", "trade_date"),
                ("candidates.csv.gz", "signal_date"),
            ):
                frame = _read(root / key / name)
                if frame.empty:
                    continue
                dates = pd.to_datetime(frame[date_field]).dt.date
                _require(
                    all(day in days and day.isoformat()[:7] == key.split("/")[1] for day in dates),
                    "saved monthly dates escape final bounds",
                )
            if frozen["strategy_kind"] == "rule":
                _require(
                    not (root / key / "predictions.csv.gz").exists(), "rule has model predictions"
                )
        _require(not features.duplicated(["signal_date", "ts_code"]).any(), "duplicate feature key")
        # CSV 规范化按列名排序；模型输入顺序由冻结 calibration.feature_columns 决定。
        _require(set(FEATURE_COLUMNS).issubset(features.columns), "final feature columns differ")
        _same_frame(
            quality[["signal_date", "ts_code"]],
            features[["signal_date", "ts_code"]],
            "quality and feature universe differ",
        )
        if calibration is not None:
            _require(
                calibration["feature_columns"] == list(FEATURE_COLUMNS)
                and calibration["parameters"] == PARAMETERS
                and calibration["rounds"] == NUM_BOOST_ROUND
                and calibration["segment_id"] == "final_fit"
                and calibration["recipe_id"] == frozen["base_rule_id"]
                and calibration["fit_id"] == frozen["fit"]["fit_id"]
                and calibration["samples"] == frozen["fit"]["samples"]
                and all(
                    date.fromisoformat(calibration[name]) <= date(2026, 3, 10)
                    for name in ("training_end", "calibration_end")
                ),
                "frozen calibration differs",
            )
        _queue_checks(features, queue, days, frozen, predictions, calibration)
    except (SurgeV2IdentityError, ValueError, KeyError, TypeError):
        findings.append("final_months: dates_qualification_or_queue_differs")
    evidence_complete = _final_calendar_complete(calendar) and (
        quality.empty
        or bool(
            quality.input_status.eq("valid").all()
            and quality.feature_status.eq("ready").all()
            and not quality.st_status.eq("unknown").any()
            and not quality.suspend_status.eq("unknown").any()
        )
    )
    scenarios, label_sets, funnel = [], {}, {}
    for cost in (10, 25):
        for order in ("stop_first", "target_first"):
            key = f"accounts/{frozen['recipe_id']}/final/{cost}-{order}"
            block = root / key
            state = _saved_state(block / "account.json")
            _require(
                state.factor_policy == _run_contract(run).factor_policy,
                "final account execution policy differs from audit",
            )
            saved_labels = _table(block / "labels.csv.gz")
            labels, controls = saved_labels, _table(block / "controls.csv.gz")
            try:
                _require(
                    state.cash_cents >= 0
                    and all(
                        row["cash_before_cents"] + row["delta_cents"] == row["cash_after_cents"]
                        for row in state.cash_ledger
                    ),
                    "cash ledger movement differs",
                )
                _account_checks(state, days, frozen["recipe_id"], "final", cost)
                for name, frame in SurgeV2AccountResult(state).tables().items():
                    _same_frame(
                        _table(block / (name + ".csv.gz")), frame, "account sidecar differs"
                    )
                _same_frame(
                    _read(block / "candidates.csv.gz"), queue, "account common queue differs"
                )
                intents = _intents(queue, features)
                matching = freeze_surge_v2_controls(features, queue.loc[queue.is_top5.eq(True)])
                codes = {intent.ts_code for intent in intents} | set(
                    matching.control_ts_code.dropna()
                )
                sessions = {
                    session.session_date: session
                    for session in execution_sessions(
                        [execution],
                        days,
                        codes,
                        known_corporate_events=_run_contract(run).known_corporate_events,
                    )
                }
                _mark_checks(state, sessions)
                _exit_checks(state, days, sessions, cost, order)
                by_signal = {
                    (intent.signal_date.isoformat(), intent.ts_code): intent for intent in intents
                }
                for trade in [*state.trades, *state.positions.values()]:
                    intent = by_signal[(trade["signal_date"], trade["ts_code"])]
                    entry_day = date.fromisoformat(trade["entry_date"])
                    _require(
                        days.index(entry_day) == days.index(intent.signal_date) + 1
                        and trade["signal_index"] == days.index(intent.signal_date)
                        and entry_day >= date(2026, 3, 12),
                        "final entry maturity differs",
                    )
                    opened = sessions[entry_day].opens.get(trade["ts_code"])
                    _require(check_v2_open(opened, "buy")[0] == "eligible", "invalid saved opening")
                    assert opened is not None and opened.event.open_cents is not None
                    entry = effective_price(opened.event.open_cents, cost, "buy")
                    _require(
                        trade["entry_price_cents"] == entry
                        and trade["stop_cents"]
                        == round_cents(Decimal(entry) * (1 - Decimal(str(intent.stop_ratio))))
                        and trade["target_cents"]
                        == round_cents(Decimal(entry) * (1 + Decimal(str(intent.target_ratio))))
                        and trade["stop_policy"] == intent.stop_policy,
                        "actual thresholds differ",
                    )

                def session_at(
                    day: date, code: str, sessions: dict[date, SurgeV2Session] = sessions
                ) -> SurgeV2Session:
                    return sessions[day]

                labels = label_surge_v2_account(days, state, intents, session_at)
                _same_frame(saved_labels, labels, "actual account labels differ")
                _same_frame(_table(block / "matching.csv.gz"), matching, "matched pool differs")
                _verify_controls(
                    labels,
                    matching,
                    controls,
                    cost,
                    "final",
                    frozen["recipe_id"],
                    order,
                    days,
                    sessions,
                )
                for row in _records(labels):
                    for name, value in row.items():
                        if name.endswith("known_date") and value is not None:
                            _require(
                                date.fromisoformat(value) <= FINAL_END,
                                "label matured beyond final cutoff",
                            )
            except (SurgeV2IdentityError, ValueError, KeyError, TypeError, IndexError):
                findings.append(key + ": account_labels_or_controls_differ")
            summary = summarize_surge_v2_account(
                state, labels, frozen["recipe_id"], "final", cost, order, 5_000_000
            )
            stats = surge_v2_matched_statistics(labels, controls)
            try:
                _same(_read_json(block / "summary.json"), summary, "account summary differs")
                _same(_read_json(block / "statistics.json"), stats, "matched statistics differ")
            except SurgeV2IdentityError:
                findings.append(key + ": summary_or_statistics_differ")
            scenarios.append(
                assess_surge_v2_final_scenario(
                    summary, labels, stats, evidence_complete=evidence_complete
                )
            )
            label_sets[(cost, order)] = labels
            funnel[f"{cost}-{order}"] = {
                "orders": len(state.orders),
                "fills": len(state.fills),
                "closed_trades": len(state.trades),
                "terminal_positions": len(state.positions),
                "corporate_obligations": len(state.corporate_obligations),
                "label_status": labels.status.value_counts().to_dict(),
                "control_count": len(controls),
                "unknown_nav_dates": sum(row["nav_cents"] is None for row in state.daily_nav),
            }
            _emit(progress, "final_review_accounts", len(scenarios), 4, detail=key)
    metrics = summarize_surge_v2_final(scenarios)
    metrics.update(
        research_id=manifest["research_id"],
        recipe_id=frozen["recipe_id"],
        frozen_recipe_sha256=manifest["frozen_recipe_sha256"],
        calendar_complete=_final_calendar_complete(calendar),
        evaluation_start=FINAL_START.isoformat(),
        evaluation_end=FINAL_END.isoformat(),
        expected_sessions=127,
        observed_sessions=len(days),
    )
    try:
        _same(_read_json(root / "metrics.json"), metrics, "final root metrics differ")
        _same(
            manifest["research_verdict"],
            metrics["research_verdict"],
            "final manifest verdict differs",
        )
        _same(
            manifest["coverage_status"],
            "complete" if evidence_complete else "gaps_recorded",
            "final coverage differs",
        )
    except SurgeV2IdentityError:
        findings.append("final: metrics_verdict_or_coverage_differs")
    return findings, metrics, _cost_pairs(label_sets), funnel


def review_surge_v2_final(
    repository: DataRepository,
    research_id: str,
    *,
    progress: ProgressCallback | None = None,
    project_root: Path | None = None,
    attempt_id: str | None = None,
) -> SurgeV2ReviewResult:
    """Verify saved final evidence without fitting, predicting or replaying accounts.

    Args:
        repository: Read-only source for bounded identity and calendar verification.
        research_id: Completed unique frozen final run identity.
        progress: Optional verification progress callback.
        project_root: Project root or isolated offline project.
        attempt_id: Optional invocation identity for logs.

    Returns:
        Published engineering verification and independently recomputed research verdict.
    """
    run = _run_path(research_id, project_root, "review/final")
    with SingleWriterLock(run / ".review-final.lock"):
        _require(not (run / "review/final").exists(), "completed final review already exists")
        started = time.monotonic()
        manifest, frozen, calendar = _verified_final(repository, run, research_id, progress)
        identity = {
            "research_id": research_id,
            "contract_sha256": manifest["contract_sha256"],
            "source_root_sha256": manifest["source_root_sha256"],
            "frozen_recipe_sha256": manifest["frozen_recipe_sha256"],
            "parents": {
                **manifest["parents"],
                "final": file_fingerprint(run / "final/manifest.json"),
            },
            "calendar": manifest["calendar"],
            "code_hashes": _code_hashes(),
        }
        logger.info(
            "surge_v2 final_review_start research_id={} frozen_sha256={}",
            research_id,
            identity["frozen_recipe_sha256"],
        )
        temporary = run / ".work" / ("review-final-" + uuid4().hex)
        temporary.mkdir(parents=True)
        findings, metrics, pairs, funnel = _inspect_final(run, manifest, frozen, calendar, progress)
        accepted = not findings
        verdict = metrics["research_verdict"] if accepted else "pending"
        _atomic_json(
            temporary / "verification.json",
            {
                **identity,
                "scope": "final",
                "verification_passed": accepted,
                "findings": findings,
                "research_verdict": verdict,
                "recomputed_research_verdict": metrics["research_verdict"],
                "recommendation_ready": False,
                "account_count": 4,
                "month_count": 7,
                "status_funnel": funnel,
                "is_independent_out_of_sample": False,
            },
        )
        _atomic_json(temporary / "metrics.json", metrics)
        pairs.to_csv(temporary / "cost_pairs.csv", index=False)
        (temporary / "audit.md").write_text(
            "# Surge v2 final read-only verification\n\nEngineering verification: "
            + ("passed" if accepted else "failed")
            + "\n\nResearch verdict: "
            + verdict
            + "\n\nFrozen SHA: "
            + identity["frozen_recipe_sha256"]
            + "\n\nRecommendation ready: false. Evidence is a frozen historical daily proxy, "
            "not independent prospective observation. Cost scenarios include distinct "
            "execution paths; "
            "paired differences are not pure fee contributions. Passing only supports "
            "drafting a future observation contract.\n\n"
            + "\n".join(
                f"- {row['cost_scenario']}bp {row['intraday_order']}: {row['research_verdict']}; "
                f"denominators={row['denominators']}"
                for row in metrics["scenarios"]
            )
            + "\n\nFindings:\n"
            + "\n".join("- " + item for item in findings),
            encoding="utf-8",
        )
        _emit(progress, "final_review_publication", 0, 1)
        current, current_frozen, current_calendar = _verified_final(
            repository, run, research_id, progress
        )
        _require(current == manifest, "final manifest changed before review publication")
        _require(current_frozen == frozen, "frozen recipe changed before review publication")
        _require(current_calendar == calendar, "calendar changed before review publication")
        _require(
            _code_hashes() == identity["code_hashes"], "review code changed before publication"
        )
        _publish(
            temporary,
            run / "review/final",
            identity,
            "final_review",
            started,
            {
                "parent_manifest": "final/manifest.json",
                "parent_manifest_sha256": identity["parents"]["final"]["sha256"],
                "raw_read_cutoff": FINAL_END.isoformat(),
                "coverage_status": manifest["coverage_status"],
                "verification_passed": accepted,
                "research_verdict": verdict,
                "attempt_id": attempt_id or uuid4().hex,
                "evidence_level": "saved_final_verification",
                "is_independent_out_of_sample": False,
            },
        )
        _emit(progress, "final_review_publication", 1, 1)
        logger.info(
            "surge_v2 final_review_completed research_id={} passed={} elapsed={:.3f}",
            research_id,
            accepted,
            time.monotonic() - started,
        )
        return SurgeV2ReviewResult(
            research_id,
            run / "review/final",
            accepted,
            manifest["coverage_status"],
            research_verdict=verdict,
        )
