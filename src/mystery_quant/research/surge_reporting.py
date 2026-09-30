"""Reconcile saved surge replay artifacts without running a new experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate


def _progress(progress: ProgressCallback | None, stage: str, completed: int, total: int) -> None:
    if progress is not None:
        progress(ProgressUpdate("surge_reporting", stage, completed, total, "items"))


_OUTCOMES = (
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
_RULE_KEYS = ("recipe", "rank_group", "cost_scenario")
_MODEL_KEYS = ("recipe", "rank_group", "policy")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"surge artifact is not a JSON object: {path}")
    return value


def _verified_path(root: Path, relative: str, record: dict[str, Any]) -> Path:
    path = root / relative
    if not path.is_file() or path.stat().st_size != record["bytes"]:
        raise ValueError(f"surge artifact is missing or has a different size: {relative}")
    if _sha256(path) != record["sha256"]:
        raise ValueError(f"surge artifact hash differs: {relative}")
    return path


def _csv(root: Path, manifest: dict[str, Any], relative: str, **kwargs: Any) -> pd.DataFrame:
    record = manifest["files"].get(relative, manifest["files"].get(relative.replace("/", "\\")))
    if not isinstance(record, dict):
        raise ValueError(f"surge manifest does not list: {relative}")
    frame: pd.DataFrame = pd.read_csv(
        _verified_path(root, relative, record), dtype={"ts_code": str}, **kwargs
    )
    if "rows" in record and len(frame) != record["rows"]:
        raise ValueError(f"surge artifact row count differs: {relative}")
    return frame


def _board(code: str) -> str:
    if code.startswith(("00", "60")):
        return "main"
    if code.startswith("30"):
        return "chinext"
    if code.startswith("68"):
        return "star"
    raise ValueError(f"unsupported surge stock board: {code}")


def _rule_summary(
    frame: pd.DataFrame, *, year: int | None, board: str | None
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for recipe in ("shape_only", "peer_diffusion"):
        for rank_group in ("Top1", "Top5"):
            for scenario in ("10bp", "25bp"):
                selected = frame.loc[
                    frame["recipe"].eq(recipe)
                    & frame["cost_scenario"].eq(scenario)
                    & (frame["rank"].eq(1) if rank_group == "Top1" else True)
                ]
                counts = Counter(selected["outcome"])
                unknown = set(counts) - set(_OUTCOMES)
                if unknown or sum(counts.values()) != len(selected):
                    raise ValueError(f"surge rule outcomes do not balance: {unknown}")
                resolved = pd.to_numeric(
                    selected.loc[selected["outcome"].eq("resolved"), "net_return"],
                    errors="coerce",
                )
                if resolved.isna().any():
                    raise ValueError("resolved surge rule event lacks a return")
                if selected.loc[~selected["outcome"].eq("resolved"), "net_return"].notna().any():
                    raise ValueError("unresolved surge rule event contains a return")
                rows.append(
                    {
                        "year": year,
                        "board": board,
                        "recipe": recipe,
                        "rank_group": rank_group,
                        "cost_scenario": scenario,
                        "signals": len(selected),
                        "status_counts": {name: counts[name] for name in _OUTCOMES},
                        "resolved_count": len(resolved),
                        "mean_net_return": float(resolved.mean()) if len(resolved) else None,
                    }
                )
    return rows


def _check_monthly_rule(month: str, events: pd.DataFrame, metrics: pd.DataFrame) -> None:
    if events.duplicated(["signal_date", "ts_code", "recipe", "cost_scenario"]).any():
        raise ValueError(f"duplicate surge rule event in {month}")
    if events["outcome"].isna().any():
        raise ValueError(f"missing surge rule outcome in {month}")
    expected = _rule_summary(events, year=None, board=None)
    if metrics.duplicated(list(_RULE_KEYS)).any() or len(metrics) != len(expected):
        raise ValueError(f"surge monthly rule metric keys differ in {month}")
    indexed = metrics.set_index(list(_RULE_KEYS))
    for row in expected:
        key = tuple(row[name] for name in _RULE_KEYS)
        if key not in indexed.index:
            raise ValueError(f"missing surge monthly rule metric in {month}: {key}")
        saved = indexed.loc[key]
        if int(saved["signals"]) != row["signals"]:
            raise ValueError(f"surge monthly rule signals differ in {month}: {key}")
        for outcome, count in row["status_counts"].items():
            if int(saved[f"{outcome}_count"]) != count:
                raise ValueError(f"surge monthly rule outcomes differ in {month}: {key}")
        actual = row["mean_net_return"]
        saved_mean = saved["mean_net_return"]
        if (actual is None and not pd.isna(saved_mean)) or (
            actual is not None and not np.isclose(actual, saved_mean, rtol=0, atol=1e-12)
        ):
            raise ValueError(f"surge monthly rule return differs in {month}: {key}")


def _model_summary(frame: pd.DataFrame, *, board: str | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for recipe in ("own_and_market", "own_market_and_peers"):
        for rank_group, maximum in (("Top1", 1), ("Top5", 5)):
            ranked = frame.loc[frame["recipe"].eq(recipe) & frame["rank"].le(maximum)]
            for policy in ("ungated_ranking", "calibrated_positive"):
                selected = (
                    ranked
                    if policy == "ungated_ranking"
                    else ranked.loc[ranked["positive_selected"].eq(True)]
                )
                counts = Counter(selected["outcome"])
                if sum(counts.values()) != len(selected):
                    raise ValueError("surge model outcomes do not balance")
                resolved = pd.to_numeric(
                    selected.loc[selected["outcome"].eq("resolved"), "net_return"],
                    errors="coerce",
                )
                if resolved.isna().any():
                    raise ValueError("resolved surge model event lacks a return")
                rows.append(
                    {
                        "year": 2024,
                        "board": board,
                        "recipe": recipe,
                        "rank_group": rank_group,
                        "policy": policy,
                        "cost_scenario": "25bp",
                        "signals": len(selected),
                        "status_counts": dict(sorted(counts.items())),
                        "resolved_count": len(resolved),
                        "mean_net_return": float(resolved.mean()) if len(resolved) else None,
                    }
                )
    return rows


def _check_model(saved: pd.DataFrame, derived: list[dict[str, Any]]) -> None:
    if saved.duplicated(list(_MODEL_KEYS)).any() or len(saved) != len(derived):
        raise ValueError("surge model evaluation keys differ")
    indexed = saved.set_index(list(_MODEL_KEYS))
    for row in derived:
        key = tuple(row[name] for name in _MODEL_KEYS)
        if key not in indexed.index:
            raise ValueError(f"missing surge model evaluation: {key}")
        recorded = indexed.loc[key]
        if (
            int(recorded["signals"]) != row["signals"]
            or int(recorded["resolved_count"]) != row["resolved_count"]
            or int(recorded["unresolved_count"]) != row["signals"] - row["resolved_count"]
        ):
            raise ValueError(f"surge model outcome counts differ: {key}")
        actual = row["mean_net_return"]
        recorded_mean = recorded["mean_net_return"]
        if (actual is None and not pd.isna(recorded_mean)) or (
            actual is not None and not np.isclose(actual, recorded_mean, rtol=0, atol=1e-12)
        ):
            raise ValueError(f"surge model return differs: {key}")


def _original_records(path: Path, prefix: str) -> list[dict[str, Any]]:
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        label, _, value = line.partition(" ")
        if label == prefix:
            record = json.loads(value)
            if not isinstance(record, dict):
                raise ValueError(f"invalid original surge record: {prefix}")
            records.append(record)
    if not records:
        raise ValueError(f"original surge log has no {prefix} records")
    return records


def _comparison(
    rule: list[dict[str, Any]], model: list[dict[str, Any]], original: Path
) -> list[dict[str, Any]]:
    comparisons = []
    rules = {
        (r["recipe"], r["rank_group"]): r
        for r in rule
        if r["year"] is None and r["board"] is None and r["cost_scenario"] == "25bp"
    }
    models = {(r["recipe"], r["rank_group"], r["policy"]): r for r in model if r["board"] is None}
    original_rules = _original_records(original / "rule-probe.log", "total_summary")
    original_models = _original_records(original / "model-probe.log", "learning_test")
    rule_keys = [(row["recipe"], row["rank"]) for row in original_rules]
    model_keys = [(row["recipe"], row["top"], row["policy"]) for row in original_models]
    if (
        len(rule_keys) != 4
        or len(set(rule_keys)) != 4
        or any(rank not in ("all", "top1") for _, rank in rule_keys)
    ):
        raise ValueError("original surge rule summaries are incomplete")
    if (
        len(model_keys) != 8
        or len(set(model_keys)) != 8
        or any(top not in (1, 5) for _, top, _ in model_keys)
    ):
        raise ValueError("original surge model summaries are incomplete")
    for old in original_rules:
        key = (old["recipe"], "Top1" if old["rank"] == "top1" else "Top5")
        new = rules[key]
        comparisons.append(_compare_row("rule", key, old, new))
    for old in original_models:
        model_key = (old["recipe"], f"Top{old['top']}", old["policy"])
        new = models[model_key]
        comparisons.append(_compare_row("model", model_key, old, new))
    return comparisons


def _compare_row(
    study: str, key: tuple[str, ...], old: dict[str, Any], new: dict[str, Any]
) -> dict[str, Any]:
    old_mean = old["mean_net_stress25_bps"]
    new_mean = new["mean_net_return"]
    return {
        "study": study,
        "key": list(key),
        "original_signals": old["signals"],
        "revision_signals": new["signals"],
        "original_resolved": old["resolved"],
        "revision_resolved": new["resolved_count"],
        "original_mean_net_25bp_bps": old_mean,
        "revision_mean_net_25bp_bps": new_mean * 10_000 if new_mean is not None else None,
        "difference_bps": new_mean * 10_000 - old_mean if new_mean is not None else None,
        "comparison_level": "aggregate_only_no_original_event_rows",
    }


def _render_audit(metrics: dict[str, Any]) -> str:
    lines = [
        "# surge_peer_v1 已保存产物对账",
        "",
        f"- 运行身份: `{metrics['run_id']}`; 数据库 SHA-256: `{metrics['database_sha256']}`。",
        "- 工程报告: 已验证所消费产物哈希、月度规则状态守恒及模型评估重算。",
        "- 离线验收: 本报告不把测试文件存在或历史测试记录当成本次测试执行。",
        "- 真实证据: 同配方历史日线代理复现; 不是独立前瞻或真实成交。",
        "- 研究决定: `continue_full_build=false`、`recommendation_ready=false`。",
        "",
        "## 25bp/边汇总",
        "",
        "| 类型 | 配方 | 排名/政策 | 信号 | 已解决 | 平均净收益 |",
        "| --- | --- | --- | ---: | ---: | ---: |",
    ]
    selected = [
        row
        for row in metrics["rule"]
        if row["year"] is None and row["board"] is None and row["cost_scenario"] == "25bp"
    ]
    selected.extend(
        row for row in metrics["model"] if row["board"] is None and row["rank_group"] == "Top1"
    )
    for row in selected:
        study = "规则" if "policy" not in row else "模型"
        label = row["rank_group"] + (f" / {row['policy']}" if "policy" in row else "")
        mean = row["mean_net_return"]
        display = "null" if mean is None else f"{mean * 100:.4f}%"
        lines.append(
            f"| {study} | {row['recipe']} | {label} | {row['signals']} |"
            f" {row['resolved_count']} | {display} |"
        )
    lines.extend(
        [
            "",
            "## 对账边界",
            "",
            "原样日志与修订产物只能在汇总层比较。",
            "`metrics.json` 保存双方信号数、已解决数和 25bp 均值差。",
            "原样脚本没有逐笔候选、标签或排名 CSV, 无法生成可信的逐键 `correction_diff.csv.gz`。",
            "当前仅有日期截断的历史供应商数据, 日线 OHLC 成交为代理。",
            "没有账户净值、独立前瞻或人工成交证据。",
            "任务 1 的 `input_status` 已接入任务 3 的资格判定, 真实窗口的状态分布仍需按产物核验。",
            "本次已保存窗口的输入状态计数见 `metrics.json`。",
            "技术报告完成不改变负诊断, 也不开放账户或候选推荐。",
            "",
        ]
    )
    return "\n".join(lines)


def build_surge_report(run_dir: Path, *, progress: ProgressCallback | None = None) -> Path:
    """Validate saved original/revision outputs and create a new report directory.

    Args:
        run_dir: Existing replay run containing completed original and revision modes.
        progress: Optional stage progress callback.

    Returns:
        Newly created report directory. Existing source and report files are never replaced.
    """
    original = run_dir / "original"
    revision = run_dir / "revision"
    destination = run_dir / "report"
    if destination.exists():
        raise FileExistsError(f"surge report already exists: {destination}")
    _progress(progress, "source", 0, 1)
    first = _json(original / "manifest.json")
    second = _json(revision / "manifest.json")
    if any(manifest.get("execution_status") != "completed" for manifest in (first, second)):
        raise ValueError("surge replay mode is incomplete")
    if first.get("mode") != "original" or second.get("mode") != "revision":
        raise ValueError("surge replay modes differ")
    if first.get("database_sha256") != second.get("database_sha256"):
        raise ValueError("surge original and revision databases differ")
    if any(
        manifest.get("continue_full_build") is not False
        or manifest.get("recommendation_ready") is not False
        for manifest in (first, second)
    ):
        raise ValueError("surge replay stop flags differ from the frozen decision")
    for name in ("rule-probe", "model-probe"):
        script = first["scripts"][name]
        if script["exit_code"] != 0:
            raise ValueError(f"original surge script failed: {name}")
        _verified_path(
            original, f"{name}.log", {"bytes": script["log_bytes"], "sha256": script["log_sha256"]}
        )

    _progress(progress, "source", 1, 1)
    months = sorted(second["months"])
    if not months:
        raise ValueError("surge revision has no completed months")
    rule_frames = []
    input_counts: Counter[str] = Counter()
    _progress(progress, "months", 0, len(months))
    for month_index, month in enumerate(months, start=1):
        base = f"months/{month}"
        events = _csv(revision, second, f"{base}/rule_events.csv.gz")
        monthly = _csv(revision, second, f"{base}/rule_metrics.csv.gz")
        status = _csv(revision, second, f"{base}/contract/input_status.csv")
        _check_monthly_rule(month, events, monthly)
        if not events.empty:
            if not events["signal_date"].astype(str).str.startswith(month).all():
                raise ValueError(f"surge rule month differs: {month}")
            rule_frames.append(events)
        input_counts.update(status["input_status"].astype(str))
        _progress(progress, "months", month_index, len(months))
    rule_events = pd.concat(rule_frames, ignore_index=True) if rule_frames else pd.DataFrame()
    if rule_events.empty:
        raise ValueError("surge revision has no frozen rule events")
    rule_events["year"] = rule_events["signal_date"].astype(str).str[:4].astype(int)
    rule_events["board"] = rule_events["ts_code"].map(_board)
    rule = _rule_summary(rule_events, year=None, board=None)
    for year in sorted(rule_events["year"].unique()):
        rule.extend(
            _rule_summary(rule_events.loc[rule_events["year"].eq(year)], year=int(year), board=None)
        )
    for board in ("main", "chinext", "star"):
        rule.extend(
            _rule_summary(rule_events.loc[rule_events["board"].eq(board)], year=None, board=board)
        )

    _progress(progress, "model", 0, 1)
    predictions = _csv(
        revision,
        second,
        "predictions.csv.gz",
        usecols=["recipe", "split", "signal_date", "ts_code", "rank", "positive_selected"],
    )
    events = _csv(
        revision,
        second,
        "model_events.csv.gz",
        usecols=["signal_date", "ts_code", "cost_scenario", "exit_status", "net_return"],
    )
    recorded = _csv(revision, second, "model_evaluation.csv.gz")
    if events.duplicated(["signal_date", "ts_code", "cost_scenario"]).any():
        raise ValueError("duplicate surge model event")
    test = predictions.loc[predictions["split"].eq("test")].copy()
    if test.duplicated(["recipe", "signal_date", "ts_code"]).any():
        raise ValueError("duplicate surge model prediction")
    ranks = pd.to_numeric(test["rank"], errors="coerce")
    if ranks.isna().any() or ranks.le(0).any() or ranks.mod(1).ne(0).any():
        raise ValueError("invalid surge model rank")
    if test.duplicated(["recipe", "signal_date", "rank"]).any():
        raise ValueError("duplicate surge model rank")
    rank_bounds = test.groupby(["recipe", "signal_date"])["rank"].agg(["size", "max"])
    if not rank_bounds["size"].eq(rank_bounds["max"]).all():
        raise ValueError("surge model ranks are not contiguous")
    test_events = events.loc[events["cost_scenario"].eq("25bp")]
    joined = test.merge(
        test_events, on=["signal_date", "ts_code"], how="left", validate="many_to_one"
    )
    joined["outcome"] = joined["exit_status"].fillna("label_missing")
    joined.loc[joined["outcome"].eq("resolved_proxy"), "outcome"] = "resolved"
    if joined.loc[~joined["outcome"].eq("resolved"), "net_return"].notna().any():
        raise ValueError("unresolved surge model event contains a return")
    joined["board"] = joined["ts_code"].map(_board)
    model = _model_summary(joined, board=None)
    _check_model(recorded, model)
    for board in ("main", "chinext", "star"):
        model.extend(_model_summary(joined.loc[joined["board"].eq(board)], board=board))
    calibration_path = _verified_path(
        revision, "calibration.json", second["files"]["calibration.json"]
    )
    calibration = _json(calibration_path)["recipes"]
    if len(calibration) != 2 or any(row["status"] != "calibrated" for row in calibration):
        raise ValueError("surge calibration is incomplete")

    _progress(progress, "model", 1, 1)
    _progress(progress, "summary", 0, 1)
    metrics = {
        "contract_id": "surge_peer_v1",
        "run_id": run_dir.name,
        "evidence_level": "same_recipe_aggregate_reconciliation",
        "database_sha256": first["database_sha256"],
        "calculation_revision": second["calculation_revision"],
        "execution_status": "completed",
        "continue_full_build": False,
        "recommendation_ready": False,
        "input_status_counts": dict(sorted(input_counts.items())),
        "calibration": calibration,
        "rule": rule,
        "model": model,
        "aggregate_comparison": _comparison(rule, model, original),
        "correction_diff_status": "unavailable_original_event_rows_not_saved",
    }
    audit = _render_audit(metrics)
    content = (
        json.dumps(metrics, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
    )
    _progress(progress, "summary", 1, 1)
    _progress(progress, "publish", 0, 1)
    with tempfile.TemporaryDirectory(prefix=".surge-report-", dir=run_dir) as temporary:
        stage = Path(temporary)
        (stage / "metrics.json").write_text(content, encoding="utf-8")
        (stage / "audit.md").write_text(audit, encoding="utf-8")
        manifest = {
            "run_id": run_dir.name,
            "source_manifests": {
                "original": _sha256(original / "manifest.json"),
                "revision": _sha256(revision / "manifest.json"),
            },
            "files": {name: _sha256(stage / name) for name in ("metrics.json", "audit.md")},
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        if destination.exists():
            raise FileExistsError(f"surge report already exists: {destination}")
        os.rename(stage, destination)
    _progress(progress, "publish", 1, 1)
    return destination


def main() -> None:
    """Create a report or diagnostics from an explicit completed replay run."""
    from mystery_quant.cli.presentation import WorkflowProgressReporter, configure_cli_logging
    from mystery_quant.config import PROJECT_ROOT

    parser = argparse.ArgumentParser(description="Reconcile saved surge replay artifacts")
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--diagnostic-run-id")
    parser.add_argument("--log-file", type=Path)
    args = parser.parse_args()
    configure_cli_logging()
    reporter = WorkflowProgressReporter()
    started = time.monotonic()
    stage_started = started
    stage = "startup"
    sink_id: int | None = None
    log_resources = ExitStack()

    def on_progress(update: ProgressUpdate) -> None:
        nonlocal stage, stage_started
        if update.stage != stage:
            stage = update.stage
            stage_started = time.monotonic()
            logger.info("Surge stage {} started", stage)
        reporter(update)
        if update.completed == update.total:
            logger.info(
                "Surge stage {} completed in {:.2f}s", stage, time.monotonic() - stage_started
            )

    try:
        if args.log_file is not None:
            log_path = args.log_file.resolve()
            if not log_path.is_relative_to((PROJECT_ROOT / "outputs").resolve()):
                raise ValueError("surge log file must be under outputs")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            # 独占创建由操作系统保证，已有日志不能被截断。
            stream = log_resources.enter_context(log_path.open("x", encoding="utf-8"))
            sink_id = logger.add(stream, backtrace=False, diagnose=False, colorize=False)
            _run_cli(args.run_dir, args.diagnostic_run_id, on_progress, started)
        else:
            _run_cli(args.run_dir, args.diagnostic_run_id, on_progress, started)
    except KeyboardInterrupt:
        logger.warning(
            "Surge interrupted at stage {} after {:.2f}s", stage, time.monotonic() - started
        )
        raise SystemExit(130) from None
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, pd.errors.ParserError) as error:
        # 不输出任意异常内容或局部变量，避免敏感内容进入日志。
        logger.error(
            "Surge failed at stage {}: {} after {:.2f}s",
            stage,
            type(error).__name__,
            time.monotonic() - started,
        )
        raise SystemExit(1) from None
    finally:
        reporter.close()
        if sink_id is not None:
            logger.remove(sink_id)
        log_resources.close()


def _run_cli(
    run_dir: Path, diagnostic_run_id: str | None, progress: ProgressCallback, started: float
) -> None:
    logger.info("Surge run {} diagnostic {} started", run_dir.name, diagnostic_run_id)
    if diagnostic_run_id is None:
        destination = build_surge_report(run_dir, progress=progress)
    else:
        from mystery_quant.research.surge_diagnostics import build_surge_diagnostics

        destination = build_surge_diagnostics(run_dir, diagnostic_run_id, progress=progress)
    logger.info("Surge completed in {:.2f}s: {}", time.monotonic() - started, destination)


if __name__ == "__main__":
    main()
