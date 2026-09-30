"""Descriptive diagnostics over a completed surge replay, without refitting."""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from mystery_quant.research.surge_reporting import _board, _csv, _json, _progress, _sha256
from mystery_quant.utils.progress import ProgressCallback

RULE_RECIPES = ("shape_only", "peer_diffusion")
MODEL_RECIPES = ("own_and_market", "own_market_and_peers")
SCENARIOS = ("10bp", "25bp")
POLICIES = ("ungated_ranking", "calibrated_positive")
STATUSES = (
    "resolved",
    "not_bought",
    "insufficient_lot_budget",
    "entry_unknown",
    "exit_unknown",
    "exit_blocked",
    "pending",
    "right_censored",
    "corporate_action_unknown",
    "label_missing",
    "unpaired_resolved",
    "other_status",
)
LABELS = (
    "entry_day_target_touch",
    "sellable_window_target_touch",
    "target_before_stop_proxy",
    "next_day_close_limit",
)


def _ranked(frame: pd.DataFrame, keys: list[str], name: str) -> None:
    if frame.duplicated([*keys, "ts_code"]).any() or frame.duplicated([*keys, "rank"]).any():
        raise ValueError(f"duplicate {name} frozen key or rank")
    ranks = pd.to_numeric(frame["rank"], errors="coerce")
    if ranks.isna().any() or ranks.le(0).any() or ranks.mod(1).ne(0).any():
        raise ValueError(f"invalid {name} rank")
    if not frame.empty:
        bounds = frame.groupby(keys)["rank"].agg(["size", "max"])
        if not bounds["size"].eq(bounds["max"]).all():
            raise ValueError(f"noncontiguous {name} frozen rank")


def _status(events: pd.DataFrame) -> pd.Series:
    status = events["exit_status"].fillna("label_missing").astype(str)
    status = status.replace(
        {
            "resolved_proxy": "resolved",
            "pending_label": "pending",
            "exit_limit_blocked": "exit_blocked",
        }
    )
    status = status.where(~events["entry_status"].eq("not_bought"), "not_bought")
    status = status.where(
        ~events["entry_status"].eq("insufficient_lot_budget"), "insufficient_lot_budget"
    )
    allowed = {
        "resolved",
        "not_bought",
        "insufficient_lot_budget",
        "entry_unknown",
        "exit_unknown",
        "exit_blocked",
        "pending",
        "right_censored",
        "corporate_action_unknown",
        "label_missing",
    }
    if not set(status).issubset(allowed):
        raise ValueError(f"unsupported surge diagnostic status: {set(status) - allowed}")
    returns = pd.to_numeric(events["net_return"], errors="coerce")
    if (status.eq("resolved") & returns.isna()).any() or (
        ~status.eq("resolved") & returns.notna()
    ).any():
        raise ValueError("surge diagnostic return/status mismatch")
    return status


def _selection(frame: pd.DataFrame, rank_group: str, policy: str | None = None) -> pd.DataFrame:
    selected = frame.loc[frame["rank"].le(1 if rank_group == "Top1" else 5)]
    if policy == "calibrated_positive":
        selected = selected.loc[selected["positive_selected"].eq(True)]
    return selected


def _summary(frame: pd.DataFrame, group: dict[str, Any]) -> dict[str, Any]:
    counts = Counter(frame["status"])
    resolved = pd.to_numeric(frame.loc[frame["status"].eq("resolved"), "net_return"])
    if sum(counts.values()) != len(frame):
        raise ValueError("surge diagnostic status counts do not balance")
    return {
        **group,
        "signals": len(frame),
        "resolved_count": len(resolved),
        "valid_dates": frame["signal_date"].nunique(),
        "mean_net_return": float(resolved.mean()) if len(resolved) else None,
        "intraday_order_ambiguous_count": int(
            frame["intraday_order_ambiguous"].astype("string").str.lower().eq("true").sum()
        ),
        **{f"{name}_count": counts[name] for name in STATUSES},
    }


def _same_mean(left: Any, right: Any) -> bool:
    if pd.isna(left) or pd.isna(right):
        return bool(pd.isna(left) and pd.isna(right))
    return bool(np.isclose(left, right, rtol=0, atol=1e-12))


def _paired(frame: pd.DataFrame, group: dict[str, Any], keys: list[str]) -> dict[str, Any]:
    low = frame.loc[frame["cost_scenario"].eq("10bp") & frame["status"].eq("resolved")]
    high = frame.loc[frame["cost_scenario"].eq("25bp") & frame["status"].eq("resolved")]
    columns = [*keys, "net_return", "quantity", "exit_date", "exit_reason"]
    both = low[columns].merge(
        high[columns], on=keys, how="inner", validate="one_to_one", suffixes=("_10bp", "_25bp")
    )
    return {
        **group,
        "common_resolved": len(both),
        "only_10bp": len(low) - len(both),
        "only_25bp": len(high) - len(both),
        "mean_net_difference_25_minus_10": float(
            (both["net_return_25bp"] - both["net_return_10bp"]).mean()
        )
        if len(both)
        else None,
        "quantity_changed": int(both["quantity_10bp"].ne(both["quantity_25bp"]).sum()),
        "exit_date_changed": int(both["exit_date_10bp"].ne(both["exit_date_25bp"]).sum()),
        "exit_reason_changed": int(both["exit_reason_10bp"].ne(both["exit_reason_25bp"]).sum()),
    }


def _labels(frame: pd.DataFrame, group: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for label in LABELS:
        values = frame[label].astype("string").str.lower()
        true = int(values.eq("true").sum())
        false = int(values.eq("false").sum())
        if values.notna().sum() != true + false:
            raise ValueError(f"invalid surge diagnostic label: {label}")
        rows.append(
            {
                **group,
                "label": label,
                "true": true,
                "false": false,
                "unknown": len(frame) - true - false,
                "valid": true + false,
            }
        )
    return rows


def _concentration(
    frame: pd.DataFrame, group: dict[str, Any]
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    dates = frame.groupby("signal_date").size()
    stocks = frame.groupby("ts_code").size()
    return (
        {
            **group,
            "events": len(frame),
            "dates": len(dates),
            "stocks": len(stocks),
            "max_date_share": float(dates.max() / len(frame)) if len(frame) else None,
            "max_stock_share": float(stocks.max() / len(frame)) if len(frame) else None,
        },
        [{**group, "signal_date": day, "count": int(count)} for day, count in dates.items()],
        [{**group, "ts_code": code, "count": int(count)} for code, count in stocks.items()],
    )


def _strata(
    frame: pd.DataFrame, group: dict[str, Any], fields: tuple[str, ...]
) -> list[dict[str, Any]]:
    rows = []
    for field in fields:
        for value, part in frame.groupby(field, dropna=False):
            rows.append(_summary(part, {**group, "dimension": field, "value": value}))
    return rows


def _source(run_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    revision = _json(run_dir / "revision" / "manifest.json")
    original = _json(run_dir / "original" / "manifest.json")
    report_manifest = _json(run_dir / "report" / "manifest.json")
    if (
        revision.get("execution_status") != "completed"
        or original.get("execution_status") != "completed"
        or revision.get("mode") != "revision"
        or original.get("mode") != "original"
        or revision.get("database_sha256") != original.get("database_sha256")
        or revision.get("calculation_revision") != "calculation_revision"
    ):
        raise ValueError("surge diagnostic source identity differs")
    for manifest in (revision, original):
        if (
            manifest.get("continue_full_build") is not False
            or manifest.get("recommendation_ready") is not False
        ):
            raise ValueError("surge diagnostic stop flags differ")
    for name in ("original", "revision"):
        if report_manifest["source_manifests"][name] != _sha256(run_dir / name / "manifest.json"):
            raise ValueError(f"surge diagnostic {name} manifest differs from report")
    if report_manifest["run_id"] != run_dir.name:
        raise ValueError("surge diagnostic report run differs")
    for name, digest in report_manifest["files"].items():
        if _sha256(run_dir / "report" / name) != digest:
            raise ValueError(f"surge diagnostic report file differs: {name}")
    report = _json(run_dir / "report" / "metrics.json")
    if (
        report.get("run_id") != run_dir.name
        or report.get("calculation_revision") != revision["calculation_revision"]
    ):
        raise ValueError("surge diagnostic report identity differs")
    return revision, report_manifest, report


def build_surge_diagnostics(
    run_dir: Path, diagnostic_run_id: str, *, progress: ProgressCallback | None = None
) -> Path:
    """Validate a saved replay and publish D1/D2 diagnostics under a new ID.

    Args:
        run_dir: Completed replay with original, revision, and report directories.
        diagnostic_run_id: Unique output name under the sibling diagnostics directory.
        progress: Optional stage progress callback.

    Returns:
        Newly published diagnostic directory. Existing directories are never replaced.
    """
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", diagnostic_run_id) is None:
        raise ValueError("invalid surge diagnostic run id")
    destination = run_dir.parent / "diagnostics" / diagnostic_run_id
    if destination.exists():
        raise FileExistsError(f"surge diagnostics already exist: {destination}")
    _progress(progress, "source", 0, 1)
    manifest, report_manifest, report = _source(run_dir)
    _progress(progress, "source", 1, 1)
    revision = run_dir / "revision"
    sources: list[str] = [
        "predictions.csv.gz",
        "model_events.csv.gz",
        "model_evaluation.csv.gz",
        "calibration.json",
    ]
    rule_parts = []
    months = sorted(manifest["months"])
    _progress(progress, "months", 0, len(months))
    for month_index, month in enumerate(months, start=1):
        base = f"months/{month}"
        candidates = _csv(revision, manifest, f"{base}/rule_candidates.csv.gz")
        events = _csv(revision, manifest, f"{base}/rule_events.csv.gz")
        metrics = _csv(revision, manifest, f"{base}/rule_metrics.csv.gz")
        funnel = _csv(revision, manifest, f"{base}/rule_funnel.csv.gz")
        sources.extend(
            f"{base}/{name}.csv.gz"
            for name in ("rule_candidates", "rule_events", "rule_metrics", "rule_funnel")
        )
        _ranked(candidates, ["recipe", "signal_date"], "rule")
        if events.duplicated(["recipe", "signal_date", "ts_code", "cost_scenario"]).any():
            raise ValueError("duplicate surge rule event")
        if set(events["cost_scenario"].dropna()) != set(SCENARIOS) and not events.empty:
            raise ValueError("surge rule scenarios differ")
        for scenario in SCENARIOS:
            found = events.loc[
                events["cost_scenario"].eq(scenario), ["recipe", "signal_date", "ts_code", "rank"]
            ]
            expected = candidates[["recipe", "signal_date", "ts_code", "rank"]]
            if (
                len(found) != len(expected)
                or not found.merge(expected, how="outer", indicator=True)
                .loc[lambda x: x["_merge"].ne("both")]
                .empty
            ):
                raise ValueError("surge rule frozen candidates and events differ")
        if not metrics.empty and (
            set(metrics["calculation_revision"]) != {manifest["calculation_revision"]}
        ):
            raise ValueError("surge rule metrics revision differs")
        if not funnel.empty and set(funnel["calculation_revision"]) != {
            manifest["calculation_revision"]
        }:
            raise ValueError("surge rule funnel revision differs")
        if not candidates.empty and set(candidates["calculation_revision"]) != {
            manifest["calculation_revision"]
        }:
            raise ValueError("surge rule candidates revision differs")
        if not events.empty and set(events["calculation_revision"]) != {
            manifest["calculation_revision"]
        }:
            raise ValueError("surge rule events revision differs")
        rule_parts.append(events)
        _progress(progress, "months", month_index, len(months))
    rules = pd.concat(rule_parts, ignore_index=True)
    if rules.duplicated(["recipe", "signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate surge rule event across months")
    rules["status"] = rules["outcome"]
    if not rules.empty and not rules["status"].eq(_status(rules)).all():
        raise ValueError("surge rule saved outcome differs from event status")
    _progress(progress, "model", 0, 1)
    predictions = _csv(revision, manifest, "predictions.csv.gz")
    model_events = _csv(revision, manifest, "model_events.csv.gz")
    evaluation = _csv(revision, manifest, "model_evaluation.csv.gz")
    calibration = _json(revision / "calibration.json")["recipes"]
    if _sha256(revision / "calibration.json") != manifest["files"]["calibration.json"]["sha256"]:
        raise ValueError("surge calibration hash differs")
    _ranked(predictions, ["recipe", "split", "signal_date"], "model")
    if model_events.duplicated(["signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate surge model event")
    if not model_events.empty and set(model_events["calculation_revision"]) != {
        manifest["calculation_revision"]
    }:
        raise ValueError("surge model event revision differs")
    if set(predictions["split"].dropna()) - {"calibration", "test"}:
        raise ValueError("surge model split differs")
    if set(predictions["recipe"].dropna()) != set(MODEL_RECIPES):
        raise ValueError("surge model recipes differ")
    if model_events.empty:
        raise ValueError("surge model event source is empty")
    joined = predictions.merge(
        model_events.drop(columns="rank", errors="ignore"),
        on=["signal_date", "ts_code"],
        how="left",
        validate="many_to_many",
    )
    if joined.duplicated(["recipe", "split", "signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate joined surge model event")
    missing = joined["cost_scenario"].isna()
    if missing.any():
        absent = joined.loc[missing].copy()
        present = joined.loc[~missing].copy()
        joined = pd.concat(
            [present, *(absent.assign(cost_scenario=scenario) for scenario in SCENARIOS)],
            ignore_index=True,
        )
    for scenario in SCENARIOS:
        count = joined["cost_scenario"].eq(scenario).sum()
        if count != len(predictions):
            raise ValueError("surge model scenario coverage differs")
    joined["status"] = _status(joined)
    for recipe in MODEL_RECIPES:
        config = next((row for row in calibration if row["recipe"] == recipe), None)
        if (
            config is None
            or config["status"] != "calibrated"
            or config["calculation_revision"] != manifest["calculation_revision"]
        ):
            raise ValueError("surge calibration identity differs")
        recipe_predictions = predictions.loc[predictions["recipe"].eq(recipe)]
        if not np.allclose(
            recipe_predictions["calibration_delta"], config["calibration_delta"], rtol=0, atol=1e-12
        ):
            raise ValueError("surge prediction delta differs")
        if not np.allclose(
            recipe_predictions["score"],
            recipe_predictions["raw_prediction"] + config["calibration_delta"],
            rtol=0,
            atol=1e-12,
        ):
            raise ValueError("surge prediction score differs")
        if not recipe_predictions["positive_selected"].eq(recipe_predictions["score"].gt(0)).all():
            raise ValueError("surge positive selection differs")

    _progress(progress, "model", 1, 1)
    _progress(progress, "summary", 0, 1)
    tables: dict[str, list[dict[str, Any]]] = {
        name: []
        for name in (
            "execution_status",
            "cost_pairs",
            "labels",
            "exit_reasons",
            "calibration_bias",
            "concentration",
            "date_counts",
            "stock_counts",
            "daily_returns",
            "same_day_ablation",
            "strata",
        )
    }
    for recipe in RULE_RECIPES:
        for rank_group in ("Top1", "Top5"):
            selected = _selection(rules.loc[rules["recipe"].eq(recipe)], rank_group)
            group = {
                "study": "rule",
                "recipe": recipe,
                "split": "frozen",
                "rank_group": rank_group,
                "policy": "fixed_rule",
            }
            tables["cost_pairs"].append(
                _paired(selected, group, ["recipe", "signal_date", "ts_code"])
            )
            for scenario in SCENARIOS:
                part = selected.loc[selected["cost_scenario"].eq(scenario)]
                key = {**group, "cost_scenario": scenario}
                tables["execution_status"].append(_summary(part, key))
                tables["labels"].extend(_labels(part, key))
                for reason, count in part["exit_reason"].fillna("unknown").value_counts().items():
                    tables["exit_reasons"].append(
                        {**key, "exit_reason": reason, "count": int(count)}
                    )
                if scenario == "25bp":
                    resolved = part.loc[part["status"].eq("resolved")]
                    for state, subset in (("selected", part), ("resolved", resolved)):
                        concentration, date_counts, stock_counts = _concentration(
                            subset, {**key, "population": state}
                        )
                        tables["concentration"].append(concentration)
                        tables["date_counts"].extend(date_counts)
                        tables["stock_counts"].extend(stock_counts)
                    daily = resolved.groupby("signal_date")["net_return"].agg(["size", "mean"])
                    tables["daily_returns"].extend(
                        {
                            **key,
                            "signal_date": day,
                            "resolved": int(row["size"]),
                            "mean_net_return": float(row["mean"]),
                            "valid_days": len(daily),
                        }
                        for day, row in daily.iterrows()
                    )
                tables["strata"].extend(
                    _strata(
                        part.assign(
                            year=part["signal_date"].str[:4],
                            month=part["signal_date"].str[:7],
                            board=part["ts_code"].map(_board),
                        ),
                        key,
                        ("year", "month", "board", "pattern_tag"),
                    )
                )
    for recipe in MODEL_RECIPES:
        config = next(row for row in calibration if row["recipe"] == recipe)
        for split in ("calibration", "test"):
            for rank_group in ("Top1", "Top5"):
                for policy in POLICIES:
                    selected = _selection(
                        joined.loc[joined["recipe"].eq(recipe) & joined["split"].eq(split)],
                        rank_group,
                        policy,
                    )
                    group = {
                        "study": "model",
                        "recipe": recipe,
                        "split": split,
                        "rank_group": rank_group,
                        "policy": policy,
                    }
                    tables["cost_pairs"].append(
                        _paired(selected, group, ["signal_date", "ts_code"])
                    )
                    for scenario in SCENARIOS:
                        part = selected.loc[selected["cost_scenario"].eq(scenario)]
                        key = {**group, "cost_scenario": scenario}
                        tables["execution_status"].append(_summary(part, key))
                        tables["labels"].extend(_labels(part, key))
                        for reason, count in (
                            part["exit_reason"].fillna("unknown").value_counts().items()
                        ):
                            tables["exit_reasons"].append(
                                {**key, "exit_reason": reason, "count": int(count)}
                            )
                        resolved = part.loc[part["status"].eq("resolved")]
                        bias = resolved["net_return"].sub(resolved["score"])
                        tables["calibration_bias"].append(
                            {
                                **key,
                                "candidates": len(part),
                                "resolved": len(resolved),
                                "valid_dates": part["signal_date"].nunique(),
                                "raw_prediction_mean": float(part["raw_prediction"].mean())
                                if len(part)
                                else None,
                                "score_mean": float(part["score"].mean()) if len(part) else None,
                                "resolved_actual_mean": float(resolved["net_return"].mean())
                                if len(resolved)
                                else None,
                                "resolved_actual_minus_score": float(bias.mean())
                                if len(bias)
                                else None,
                            }
                        )
                        if scenario == "25bp":
                            for state, subset in (("selected", part), ("resolved", resolved)):
                                concentration, date_counts, stock_counts = _concentration(
                                    subset, {**key, "population": state}
                                )
                                tables["concentration"].append(concentration)
                                tables["date_counts"].extend(date_counts)
                                tables["stock_counts"].extend(stock_counts)
                            daily = resolved.groupby("signal_date")["net_return"].agg(
                                ["size", "mean"]
                            )
                            tables["daily_returns"].extend(
                                {
                                    **key,
                                    "signal_date": day,
                                    "resolved": int(row["size"]),
                                    "mean_net_return": float(row["mean"]),
                                    "valid_days": len(daily),
                                }
                                for day, row in daily.iterrows()
                            )
                            tables["strata"].extend(
                                _strata(
                                    part.assign(
                                        month=part["signal_date"].str[:7],
                                        board=part["ts_code"].map(_board),
                                    ),
                                    key,
                                    ("month", "board"),
                                )
                            )
        frozen = _selection(
            joined.loc[
                joined["recipe"].eq(recipe)
                & joined["split"].eq("calibration")
                & joined["cost_scenario"].eq("25bp")
            ],
            "Top5",
        )
        resolved = frozen.loc[frozen["status"].eq("resolved")]
        delta = (
            float((resolved["net_return"] - resolved["raw_prediction"]).mean())
            if len(resolved)
            else None
        )
        if (
            len(resolved) != config["calibration_resolved_top5"]
            or delta is None
            or not np.isclose(delta, config["calibration_delta"], rtol=0, atol=1e-12)
        ):
            raise ValueError("surge calibration delta or resolved set differs")
    for split in ("calibration", "test"):
        for rank_group in ("Top1", "Top5"):
            for policy in POLICIES:
                frame = joined.loc[joined["split"].eq(split) & joined["cost_scenario"].eq("25bp")]
                frame = _selection(frame, rank_group, policy)
                daily = (
                    frame.groupby(["signal_date", "recipe"])["net_return"]
                    .agg(lambda values: values.mean() if values.notna().any() else np.nan)
                    .unstack("recipe")
                )
                for day, row in daily.iterrows():
                    left, right = (row.get(recipe, np.nan) for recipe in MODEL_RECIPES)
                    tables["same_day_ablation"].append(
                        {
                            "split": split,
                            "rank_group": rank_group,
                            "policy": policy,
                            "signal_date": day,
                            "own_and_market_mean": None if pd.isna(left) else float(left),
                            "own_market_and_peers_mean": None if pd.isna(right) else float(right),
                            "difference_peers_minus_own": float(right - left)
                            if pd.notna(left) and pd.notna(right)
                            else None,
                            "excluded_reason": None
                            if pd.notna(left) and pd.notna(right)
                            else "one_or_both_unresolved",
                        }
                    )
    for evaluation_row in evaluation.to_dict("records"):
        derived = next(
            item
            for item in tables["execution_status"]
            if item["study"] == "model"
            and item["split"] == "test"
            and item["cost_scenario"] == "25bp"
            and all(
                item[field] == evaluation_row[field] for field in ("recipe", "rank_group", "policy")
            )
        )
        if (
            evaluation_row["signals"] != derived["signals"]
            or evaluation_row["resolved_count"] != derived["resolved_count"]
            or not _same_mean(evaluation_row["mean_net_return"], derived["mean_net_return"])
        ):
            raise ValueError("surge diagnostic model evaluation differs")
    for rule_row in report["rule"]:
        if rule_row["year"] is not None or rule_row["board"] is not None:
            continue
        derived = next(
            item
            for item in tables["execution_status"]
            if item["study"] == "rule"
            and all(
                item[field] == rule_row[field]
                for field in ("recipe", "rank_group", "cost_scenario")
            )
        )
        if (
            derived["signals"] != rule_row["signals"]
            or derived["resolved_count"] != rule_row["resolved_count"]
            or not _same_mean(derived["mean_net_return"], rule_row["mean_net_return"])
        ):
            raise ValueError("surge diagnostic rule report differs")
    diagnostic_metrics = {
        "run_id": diagnostic_run_id,
        "source_run_id": run_dir.name,
        "calculation_revision": manifest["calculation_revision"],
        "evidence_level": "exploratory_saved_proxy_diagnostics",
        "continue_full_build": False,
        "recommendation_ready": False,
        "calibration_delta_verified": True,
        "original_event_rows_available": False,
        "intraday_order_available": False,
        "report_source_manifests": report_manifest["source_manifests"],
        "table_rows": {name: len(rows) for name, rows in tables.items()},
    }
    audit = "# surge_peer_v1 D1/D2 diagnostics\n\n" + (
        f"Source: `{run_dir.name}`; calculation revision: `{manifest['calculation_revision']}`.\n\n"
        "Exploratory evidence from saved daily-bar proxy artifacts only. "
        "Not independent validation or real execution. "
        "Cost-pair differences include all scenario effects. "
        "The target-before-stop proxy derives from exit reason, not independent intraday ordering. "
        "Original per-event rows and intraday paths are unavailable. "
        "continue_full_build=false; recommendation_ready=false.\n"
    )
    _progress(progress, "summary", 1, 1)
    _progress(progress, "publish", 0, 1)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".surge-diagnostic-", dir=destination.parent
    ) as temporary:
        stage = Path(temporary)
        for name, rows in tables.items():
            pd.DataFrame(rows).to_csv(stage / f"{name}.csv", index=False)
        (stage / "metrics.json").write_text(
            json.dumps(diagnostic_metrics, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        (stage / "audit.md").write_text(audit, encoding="utf-8")
        output_manifest = {
            "run_id": diagnostic_run_id,
            "source_run_id": run_dir.name,
            "source_manifests": report_manifest["source_manifests"],
            "consumed_files": {
                name: manifest["files"].get(name, manifest["files"].get(name.replace("/", "\\")))[
                    "sha256"
                ]
                for name in sources
            },
            "diagnostic_source_sha256": _sha256(Path(__file__)),
            "files": {path.name: _sha256(path) for path in stage.iterdir() if path.is_file()},
        }
        (stage / "manifest.json").write_text(
            json.dumps(output_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if destination.exists():
            raise FileExistsError(f"surge diagnostics already exist: {destination}")
        os.rename(stage, destination)
    _progress(progress, "publish", 1, 1)
    return destination
