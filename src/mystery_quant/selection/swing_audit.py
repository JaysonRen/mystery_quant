"""Read-only input identity and reproducibility evidence for swing round2."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from datetime import UTC, date, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

import pandas as pd
from loguru import logger

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.selection.swing_contract import (
    swing_round2_contract_hash,
    swing_semantic_hashes,
)
from mystery_quant.strategies.swing import select_swing_candidates
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_AUDIT_DATASETS = (
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
_OBSERVATION_DATASETS = frozenset({STOCK_ST_DATASET, STOCK_SUSPEND_DATASET})
_ARCHIVE_IDENTITY = {
    "source_commit": "cdfe53853a01aa38647afa9bd4265dc874142a9e",
    "experiment_id": "20260921T020953629949Z-research-c99d7849e5ea",
    "dataset_generation": "20260920T075659463675Z",
    "contract_hash": "c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2",
    "signal_start": "2017-01-03",
    "signal_end": "2026-09-04",
    "account_end": "2026-09-10",
}
_ARCHIVED_SHA256 = {
    "research/20260921T020953629949Z-research-c99d7849e5ea/manifest.json": (
        "23713527ffc3c11413a7231a7fa9fd8c70bb20eabfd68656bd5b03166730f732"
    ),
    "research/20260921T020953629949Z-research-c99d7849e5ea/metrics.json": (
        "801bfa97165490177ea2eee7a937b6d331e729b52d08618735a97d1ce445b55e"
    ),
    "research/20260921T020953629949Z-research-c99d7849e5ea/audit.md": (
        "79f3631730aa6f0094ce914a6f74498e064ae3cd457006a5094b52816cca51b1"
    ),
}
_ARCHIVED_DATASET_GENERATION = (
    "datasets/c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2/"
    "generations/20260920T075659463675Z"
)


def audit_swing_inputs(
    repository: DataRepository,
    settings: Settings,
    *,
    generation_id: str,
    compare_generation: str | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, object]:
    """Create a read-only input manifest and archive verification report."""
    logger.info(
        "swing-audit started generation={} compare_generation={}",
        generation_id,
        compare_generation or "none",
    )
    root = resolve_project_path(settings.swing.output_root)
    generation = _resolve_generation(root, generation_id)
    state = _read_json(generation / "state.json")
    source_start = _date_or_none(state.get("source_start_date"))
    source_end = _date_or_none(state.get("source_end_date"))
    if source_start is None or source_end is None:
        source_start, source_end = repository.get_date_bounds(STOCK_DAILY_DATASET)
    if source_start is None or source_end is None:
        raise ValueError("swing input source bounds are unavailable")

    source_identity = _source_identity(
        repository,
        source_start,
        source_end,
        progress_callback=progress_callback,
    )
    contract_hash = swing_round2_contract_hash(settings)
    semantic_hashes = swing_semantic_hashes(
        settings,
        data_identity={"source_snapshot_id": source_identity["source_snapshot_id"]},
    )
    audit_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    audit_root = root / "audits" / audit_id
    archive_report = _verify_archive(root)
    generation_comparison = (
        _compare_generations(root, generation_id, compare_generation)
        if compare_generation is not None
        else None
    )
    source_comparison = _compare_generation_source_inputs(
        generation,
        state,
        source_identity,
    )
    compared_datasets = source_comparison.get("datasets")
    if isinstance(compared_datasets, dict):
        for dataset, result in sorted(compared_datasets.items()):
            if not isinstance(result, dict):
                continue
            logger.info(
                "swing-audit input dataset={} status={} matched_partitions={}/{} "
                "changed_or_missing={} current_only={}",
                dataset,
                result.get("status", "unknown"),
                result.get("matched_partition_count", 0),
                result.get("generation_partition_count", 0),
                result.get("changed_or_missing_partition_count", 0),
                result.get("current_only_partition_count", 0),
            )
    source_identity_mismatch = source_comparison["status"] != "matched_generation_inputs"
    if generation_comparison is not None:
        source_identity_mismatch = source_identity_mismatch or (
            generation_comparison.get("current_source_snapshot_id")
            != generation_comparison.get("previous_source_snapshot_id")
        )
    manifest: dict[str, object] = {
        "audit_id": audit_id,
        "contract_id": "swing_round2_20260921",
        "contract_hash": contract_hash,
        "generation_id": generation_id,
        "compare_generation": compare_generation,
        "source_snapshot_id": source_identity["source_snapshot_id"],
        "raw_bounds": {"start_date": source_start, "end_date": source_end},
        "source_identity": source_identity,
        "source_identity_comparison": source_comparison,
        "semantic_hashes": semantic_hashes,
        "generation_state": state,
        "source_code": _source_code_identity(),
        "runtime": _runtime_identity(),
        "archive_verification": archive_report,
        "archived_experiment": _ARCHIVE_IDENTITY,
        "source_identity_mismatch": source_identity_mismatch,
        "generated_at": datetime.now(UTC).isoformat(),
    }
    if generation_comparison is not None:
        manifest["generation_comparison"] = generation_comparison
    batch_equivalence = (
        _compare_generation_content(root, generation_id, compare_generation)
        if compare_generation is not None
        else {
            "status": "not_run",
            "reason": "audit-inputs is read-only and no comparison generation was supplied",
            "generation_id": generation_id,
        }
    )
    manifest["batch_equivalence"] = batch_equivalence
    logger.info(
        "swing-audit writing artifacts audit_id={} input_match={} batch_equivalence={}",
        audit_id,
        source_comparison["status"],
        batch_equivalence.get("status"),
    )
    _write_json_atomic(audit_root / "input_manifest.json", manifest)
    _write_json_atomic(audit_root / "archive_errata.json", archive_report["errata"])
    _write_json_atomic(audit_root / "batch_equivalence.json", batch_equivalence)
    _write_funnel(audit_root / "funnel_daily.csv", generation, settings)
    _write_generation_diff(
        audit_root / "generation_diff.csv",
        root,
        generation_id,
        compare_generation,
    )
    logger.info(
        "swing-audit completed audit_id={} source_identity_mismatch={} root={}",
        audit_id,
        source_identity_mismatch,
        audit_root,
    )
    return {"audit_id": audit_id, "root": audit_root, **manifest}


def _source_identity(
    repository: DataRepository,
    start_date: date,
    end_date: date,
    *,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, object]:
    datasets: dict[str, object] = {}
    logical_fingerprints: dict[str, str] = {}
    for dataset_index, dataset in enumerate(_AUDIT_DATASETS):
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-audit",
                    stage="source-datasets",
                    completed=dataset_index,
                    total=len(_AUDIT_DATASETS),
                    unit="dataset",
                    detail=f"loading={dataset}",
                )
            )
        logger.info(
            "swing-audit reading dataset={} range={}:{}",
            dataset,
            start_date,
            end_date,
        )
        frame = repository.get_raw(dataset, start_date, end_date)
        partitions = _partition_fingerprints(frame)
        observations = repository.get_partition_observations(dataset, start_date, end_date)
        logical_fingerprints[dataset] = _hash_payload(
            {
                "columns": [str(column) for column in frame.columns],
                "partition_hashes": partitions,
            }
        )
        if dataset in _OBSERVATION_DATASETS:
            logical_fingerprints[f"observation::{dataset}"] = _frame_hash(observations)
        datasets[dataset] = {
            "columns": [str(column) for column in frame.columns],
            "rows": len(frame.index),
            "content_hash": _frame_hash(frame),
            "partitions": partitions,
            "observations": _frame_hash(observations),
        }
        logger.info(
            "swing-audit read dataset={} rows={} partitions={}",
            dataset,
            len(frame.index),
            len(partitions),
        )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-audit",
                    stage="source-datasets",
                    completed=dataset_index + 1,
                    total=len(_AUDIT_DATASETS),
                    unit="dataset",
                    detail=f"dataset={dataset} rows={len(frame.index)}",
                )
            )
    calendar = tuple(repository.get_trading_dates(start_date=start_date, end_date=end_date))
    payload = {
        "source_start": start_date,
        "source_end": end_date,
        "calendar": [value.isoformat() for value in calendar],
        "source_fingerprints": dict(sorted(logical_fingerprints.items())),
    }
    return {
        "source_snapshot_id": _hash_payload(payload),
        "start_date": start_date,
        "end_date": end_date,
        "calendar": [value.isoformat() for value in calendar],
        "logical_fingerprints": dict(sorted(logical_fingerprints.items())),
        "datasets": datasets,
    }


def _compare_generation_source_inputs(
    generation: Path,
    state: dict[str, object],
    source_identity: dict[str, object],
) -> dict[str, object]:
    """Compare current raw values only for partitions consumed by a generation."""
    generation_parts = state.get("source_partition_hashes")
    source_summary = state.get("source_load_summary")
    generation_fingerprints = state.get("source_fingerprints")
    current_datasets = source_identity.get("datasets")
    current_fingerprints = source_identity.get("logical_fingerprints")
    if not all(
        isinstance(value, dict)
        for value in (
            generation_parts,
            source_summary,
            generation_fingerprints,
            current_datasets,
            current_fingerprints,
        )
    ):
        return {
            "status": "mismatch",
            "comparison_scope": "generation_consumed_source_partitions",
            "reason": "source_fingerprint_evidence_unavailable",
        }

    used_datasets = set(cast(dict[str, object], source_summary)) | set(
        cast(dict[str, object], generation_parts)
    )
    dataset_results: dict[str, object] = {}
    mismatched_datasets: list[str] = []
    for dataset in sorted(used_datasets):
        summary_entry = cast(dict[str, object], source_summary).get(dataset)
        current_entry = cast(dict[str, object], current_datasets).get(dataset)
        expected_partitions = cast(dict[str, object], generation_parts).get(dataset, {})
        if not isinstance(summary_entry, dict) or not isinstance(current_entry, dict):
            mismatched_datasets.append(dataset)
            dataset_results[dataset] = {"status": "missing_source_evidence"}
            continue
        expected_columns = summary_entry.get("columns")
        current_columns = current_entry.get("columns")
        columns_match = expected_columns == current_columns
        expected_hashes = expected_partitions if isinstance(expected_partitions, dict) else {}
        current_hashes = current_entry.get("partitions")
        current_hashes = current_hashes if isinstance(current_hashes, dict) else {}
        changed_dates = sorted(
            partition_date
            for partition_date, expected_hash in expected_hashes.items()
            if current_hashes.get(partition_date) != expected_hash
        )
        current_only_count = len(set(current_hashes) - set(expected_hashes))
        matched_count = len(expected_hashes) - len(changed_dates)
        dataset_status = "matched" if columns_match and not changed_dates else "mismatch"
        if dataset_status != "matched":
            mismatched_datasets.append(dataset)
        dataset_results[dataset] = {
            "status": dataset_status,
            "columns_match": columns_match,
            "generation_partition_count": len(expected_hashes),
            "matched_partition_count": matched_count,
            "changed_or_missing_partition_count": len(changed_dates),
            "changed_or_missing_partition_sample": changed_dates[:10],
            "current_only_partition_count": current_only_count,
        }

    observation_mismatches: list[str] = []
    for dataset in sorted(_OBSERVATION_DATASETS):
        key = f"observation::{dataset}"
        expected_hash = cast(dict[str, object], generation_fingerprints).get(key)
        current_hash = cast(dict[str, object], current_fingerprints).get(key)
        if expected_hash is None or expected_hash != current_hash:
            observation_mismatches.append(dataset)

    current_calendar = source_identity.get("calendar")
    calendar_matches = False
    calendar_path = generation / "calendar.csv"
    if isinstance(current_calendar, list) and calendar_path.is_file():
        calendar_frame = pd.read_csv(
            calendar_path,
            usecols=["session_date"],
            dtype={"session_date": "string"},
        )
        generation_calendar = calendar_frame["session_date"].dropna().tolist()
        calendar_matches = generation_calendar == current_calendar

    matched = not mismatched_datasets and not observation_mismatches and calendar_matches
    return {
        "status": "matched_generation_inputs" if matched else "mismatch",
        "comparison_scope": "generation_consumed_source_partitions",
        "generation_source_snapshot_id": state.get("source_snapshot_id"),
        "current_source_snapshot_id": source_identity.get("source_snapshot_id"),
        "snapshot_ids_equal": state.get("source_snapshot_id")
        == source_identity.get("source_snapshot_id"),
        "calendar_match": calendar_matches,
        "datasets": dataset_results,
        "mismatched_datasets": mismatched_datasets,
        "mismatched_observations": observation_mismatches,
    }


def _partition_fingerprints(frame: pd.DataFrame) -> dict[str, str]:
    if "trade_date" not in frame.columns:
        return {}
    dates = pd.to_datetime(frame["trade_date"], errors="coerce").dt.date
    result: dict[str, str] = {}
    for partition_date, group in frame.loc[dates.notna()].groupby(dates[dates.notna()]):
        if isinstance(partition_date, date):
            result[partition_date.isoformat()] = _frame_hash(group)
    return dict(sorted(result.items()))


def swing_partition_fingerprints(frame: pd.DataFrame) -> dict[str, str]:
    """Return the same per-date raw fingerprints used by generation audits."""
    return _partition_fingerprints(frame)


def swing_observation_fingerprint(frame: pd.DataFrame) -> str:
    """Return the existing audit fingerprint of a partition-observation frame."""
    return _frame_hash(frame)


def _verify_archive(root: Path) -> dict[str, object]:
    actual: dict[str, object] = {}
    errata: list[dict[str, object]] = []
    for relative_path, expected in _ARCHIVED_SHA256.items():
        path = root / relative_path
        actual_hash = _file_sha256(path) if path.is_file() else None
        actual[relative_path] = {
            "expected": expected,
            "actual": actual_hash,
            "matches": actual_hash == expected,
        }
        if actual_hash != expected:
            errata.append(
                {
                    "path": relative_path,
                    "archived_sha256": expected,
                    "actual_sha256": actual_hash,
                    "reason": "archive_file_hash_mismatch_or_missing",
                }
            )
    dataset_path = root / _ARCHIVED_DATASET_GENERATION
    actual["dataset_generation"] = {
        "path": _ARCHIVED_DATASET_GENERATION,
        "exists": dataset_path.is_dir(),
    }
    return {"files": actual, "errata": errata}


def _compare_generations(root: Path, current: str, previous: str) -> dict[str, object]:
    current_state = _read_json(_resolve_generation(root, current) / "state.json")
    previous_state = _read_json(_resolve_generation(root, previous) / "state.json")
    return {
        "current_generation": current,
        "previous_generation": previous,
        "changed_state_keys": sorted(
            key
            for key in set(current_state) | set(previous_state)
            if current_state.get(key) != previous_state.get(key)
        ),
        "current_contract_hash": current_state.get("contract_hash"),
        "previous_contract_hash": previous_state.get("contract_hash"),
        "current_source_snapshot_id": current_state.get("source_snapshot_id"),
        "previous_source_snapshot_id": previous_state.get("source_snapshot_id"),
    }


def _compare_generation_content(
    root: Path,
    current_generation: str,
    previous_generation: str,
) -> dict[str, object]:
    """Compare two installed generations without rebuilding either one."""
    current_root = _resolve_generation(root, current_generation)
    previous_root = _resolve_generation(root, previous_generation)
    reports: dict[str, object] = {}
    first_difference: dict[str, object] | None = None
    for filename, key_columns in (
        ("features.csv", ("signal_date", "ts_code")),
        ("labels.csv", ("signal_date", "ts_code")),
        ("market_context.csv", ("signal_date",)),
    ):
        current = pd.read_csv(current_root / filename)
        previous = pd.read_csv(previous_root / filename)
        report, difference = _compare_frames(current, previous, key_columns)
        reports[filename] = report
        if first_difference is None and difference is not None:
            first_difference = {"file": filename, **difference}
    return {
        "status": "computed",
        "current_generation": current_generation,
        "previous_generation": previous_generation,
        "files": reports,
        "candidate_comparison": "not_available_in_dataset_generation",
        "first_minimal_difference": first_difference,
    }


def _compare_frames(
    current: pd.DataFrame,
    previous: pd.DataFrame,
    key_columns: tuple[str, ...],
) -> tuple[dict[str, object], dict[str, object] | None]:
    if not set(key_columns).issubset(current.columns) or not set(key_columns).issubset(
        previous.columns
    ):
        return {"status": "missing_key_columns"}, {"reason": "missing_key_columns"}
    current_keys = _frame_keys(current, key_columns)
    previous_keys = _frame_keys(previous, key_columns)
    current_only = sorted(current_keys - previous_keys)
    previous_only = sorted(previous_keys - current_keys)
    common = current_keys & previous_keys
    common_current = current.loc[current_keys_series(current, key_columns).isin(common)].copy()
    common_previous = previous.loc[current_keys_series(previous, key_columns).isin(common)].copy()
    current_index = current_keys_series(common_current, key_columns)
    previous_index = current_keys_series(common_previous, key_columns)
    common_current = common_current.assign(_comparison_key=current_index).set_index(
        "_comparison_key"
    )
    common_previous = common_previous.assign(_comparison_key=previous_index).set_index(
        "_comparison_key"
    )
    numeric_max: dict[str, float] = {}
    status_differences: dict[str, int] = {}
    difference: dict[str, object] | None = None
    for column in sorted(set(common_current.columns) & set(common_previous.columns)):
        if column in key_columns:
            continue
        left = common_current[column]
        right = common_previous[column]
        left_number = pd.to_numeric(left, errors="coerce")
        right_number = pd.to_numeric(right, errors="coerce")
        numeric = left_number.notna() | right_number.notna()
        if numeric.any():
            delta = (left_number - right_number).abs()
            numeric_max[column] = float(delta.loc[numeric].max(skipna=True) or 0.0)
        changed = ~_equal_series(left, right)
        changed_count = int(changed.sum())
        if changed_count:
            status_differences[column] = changed_count
            if difference is None:
                first_key = str(changed[changed].index[0])
                difference = {"key": first_key, "column": column}
    return (
        {
            "current_rows": len(current.index),
            "previous_rows": len(previous.index),
            "current_only_keys": len(current_only),
            "previous_only_keys": len(previous_only),
            "common_keys": len(common),
            "max_numeric_abs_error": numeric_max,
            "column_differences": status_differences,
        },
        difference,
    )


def _frame_keys(frame: pd.DataFrame, columns: tuple[str, ...]) -> set[str]:
    return set(current_keys_series(frame, columns).dropna().astype(str))


def current_keys_series(frame: pd.DataFrame, columns: tuple[str, ...]) -> pd.Series:
    values = frame.loc[:, list(columns)].astype("string").fillna("<NA>")
    return values.agg("|".join, axis=1)


def _equal_series(left: pd.Series, right: pd.Series) -> pd.Series:
    left_text = left.astype("string")
    right_text = right.astype("string")
    numeric_left = pd.to_numeric(left, errors="coerce")
    numeric_right = pd.to_numeric(right, errors="coerce")
    numeric_equal = (numeric_left - numeric_right).abs().le(1e-12).fillna(False)
    text_equal = left_text.eq(right_text).fillna(False)
    both_missing = left.isna() & right.isna()
    return numeric_equal | text_equal | both_missing


def _write_funnel(path: Path, generation: Path, settings: Settings) -> None:
    """Write a read-only per-day eligibility funnel from generation features."""
    columns = [
        "signal_date",
        "physical_batch_id",
        "offset_in_batch",
        "raw_signal_rows",
        "supported_board_rows",
        "valid_required_price_rows",
        "risk_known_clear_rows",
        "normal_limit_regime_rows",
        "sufficient_global_history_rows",
        "complete_required_window_rows",
        "liquidity_pass_rows",
        "distance_limit_pass_rows",
        "local_eligible_rows",
        "market_context_known_rows",
        "market_context_unknown_count",
        "observed_history_count_min",
        "observed_history_count_max",
        "observed_history_count_q10",
        "observed_history_count_q90",
        "market_gate_pass_rows",
        "selector_pass_rows",
        "top5_intents",
        "next_open_enterable_intents",
        "next_open_unknown_intents",
        "budget_admitted_entries",
        "filled_entries",
        "completed_exits",
        "pending_known_blocked",
        "pending_unknown_execution",
    ]
    frame = pd.read_csv(generation / "features.csv")
    if frame.empty or "signal_date" not in frame.columns:
        pd.DataFrame(columns=columns).to_csv(path, index=False, lineterminator="\n")
        return
    frame["signal_date"] = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
    grouped = frame.groupby("signal_date", sort=True, dropna=True)
    result = grouped.size().rename("raw_signal_rows").to_frame()
    reasons = frame.get("eligibility_reason", pd.Series(index=frame.index, dtype="string")).astype(
        "string"
    )
    local_reasons = frame.get("local_eligibility_reason", reasons).astype("string")
    statuses = frame.get("eligibility_status", pd.Series(index=frame.index, dtype="string")).astype(
        "string"
    )
    local_statuses = frame.get("local_eligibility_status", statuses).astype("string")
    history = pd.to_numeric(
        frame.get("observed_history_count", pd.Series(index=frame.index)), errors="coerce"
    )
    valid_required = ~local_reasons.isin(("unsupported_board", "invalid_required_price"))
    risk_clear = local_reasons.isin(
        (
            "unsupported_limit_regime",
            "insufficient_observed_history",
            "incomplete_required_window",
            "insufficient_liquidity",
            "too_close_to_upper_limit",
            "eligible",
        )
    )
    normal_limit = local_reasons.isin(
        (
            "insufficient_observed_history",
            "incomplete_required_window",
            "insufficient_liquidity",
            "too_close_to_upper_limit",
            "eligible",
        )
    )
    complete_window = local_reasons.isin(
        ("insufficient_liquidity", "too_close_to_upper_limit", "eligible")
    )
    liquidity_pass = local_reasons.isin(("too_close_to_upper_limit", "eligible"))
    distance_pass = local_reasons.eq("eligible")
    market_unknown = reasons.eq("market_context_unknown")
    market_gate = (
        pd.to_numeric(
            frame.get("market_breadth_ma20", pd.Series(index=frame.index)), errors="coerce"
        ).ge(settings.swing.market_gate.breadth_min)
        & pd.to_numeric(
            frame.get("market_return_1d", pd.Series(index=frame.index)), errors="coerce"
        ).ge(settings.swing.market_gate.daily_market_return_min)
    ).fillna(False)
    try:
        selector = select_swing_candidates(
            frame,
            max_candidates=settings.swing.entry.pool_size,
            breadth_min=settings.swing.market_gate.breadth_min,
            daily_market_return_min=settings.swing.market_gate.daily_market_return_min,
        )
    except (KeyError, TypeError, ValueError):
        selector = pd.DataFrame(columns=["signal_date", "ts_code"])
    selector_counts = (
        selector.groupby("signal_date").size()
        if not selector.empty and "signal_date" in selector.columns
        else pd.Series(dtype="int64")
    )
    result["physical_batch_id"], result["offset_in_batch"] = _batch_columns(
        generation, result.index
    )
    result["supported_board_rows"] = _group_mask(frame, ~local_reasons.eq("unsupported_board"))
    result["valid_required_price_rows"] = _group_mask(frame, valid_required)
    result["risk_known_clear_rows"] = _group_mask(frame, risk_clear)
    result["normal_limit_regime_rows"] = _group_mask(frame, normal_limit)
    result["sufficient_global_history_rows"] = _group_mask(frame, history.ge(120))
    result["complete_required_window_rows"] = _group_mask(frame, complete_window)
    result["liquidity_pass_rows"] = _group_mask(frame, liquidity_pass)
    result["distance_limit_pass_rows"] = _group_mask(frame, distance_pass)
    result["local_eligible_rows"] = _group_mask(frame, local_statuses.eq("eligible"))
    result["market_context_known_rows"] = _group_mask(frame, ~market_unknown)
    result["market_context_unknown_count"] = _group_mask(frame, market_unknown)
    result["market_gate_pass_rows"] = _group_mask(frame, market_gate)
    result["selector_pass_rows"] = selector_counts
    result["top5_intents"] = selector_counts
    result["observed_history_count_min"] = history.groupby(frame["signal_date"], sort=True).min()
    result["observed_history_count_max"] = history.groupby(frame["signal_date"], sort=True).max()
    result["observed_history_count_q10"] = history.groupby(
        frame["signal_date"], sort=True
    ).quantile(0.1)
    result["observed_history_count_q90"] = history.groupby(
        frame["signal_date"], sort=True
    ).quantile(0.9)
    for column in columns:
        if column not in result.columns and column != "signal_date":
            result[column] = 0
    result = result.reset_index()
    result["signal_date"] = result["signal_date"].map(str)
    result.loc[:, columns].to_csv(path, index=False, lineterminator="\n")


def _group_mask(frame: pd.DataFrame, mask: pd.Series) -> pd.Series:
    """Count non-null signal rows satisfying one diagnostic condition."""
    return mask.fillna(False).groupby(frame["signal_date"], sort=True).sum()


def _batch_columns(
    generation: Path,
    signal_dates: pd.Index,
) -> tuple[pd.Series, pd.Series]:
    state = _read_json(generation / "state.json")
    chunking = state.get("chunking")
    batches = chunking.get("signal_batches") if isinstance(chunking, dict) else None
    if not isinstance(batches, list):
        return (
            pd.Series("unknown", index=signal_dates, dtype="string"),
            pd.Series(pd.NA, index=signal_dates, dtype="Int64"),
        )
    order: dict[date, int] = {}
    processed_dates = state.get("processed_signal_dates", [])
    if isinstance(processed_dates, list):
        for index, raw_value in enumerate(processed_dates):
            value = _date_or_none(raw_value)
            if value is not None:
                order[value] = index
    batch_values: dict[date, tuple[object, int]] = {}
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        start = _date_or_none(batch.get("start_date"))
        end = _date_or_none(batch.get("end_date"))
        start_offset = batch.get("offset_start")
        batch_id = batch.get("physical_batch_id")
        if start is None or end is None or not isinstance(start_offset, int):
            continue
        for value, position in order.items():
            if start <= value <= end:
                batch_values[value] = (batch_id, position - start_offset)
    ids = pd.Series(
        [batch_values.get(value, ("unknown", pd.NA))[0] for value in signal_dates],
        index=signal_dates,
        dtype="object",
    )
    offsets = pd.Series(
        [batch_values.get(value, ("unknown", pd.NA))[1] for value in signal_dates],
        index=signal_dates,
        dtype="Int64",
    )
    return ids, offsets


def _write_generation_diff(
    path: Path,
    root: Path,
    current_generation: str,
    previous_generation: str | None,
) -> None:
    columns = [
        "signal_date",
        "current_generation",
        "previous_generation",
        "current_features_rows",
        "previous_features_rows",
        "current_labels_rows",
        "previous_labels_rows",
        "source_identity_mismatch",
    ]
    if previous_generation is None:
        pd.DataFrame(columns=columns).to_csv(path, index=False, lineterminator="\n")
        return
    current = _read_json(_resolve_generation(root, current_generation) / "state.json")
    previous = _read_json(_resolve_generation(root, previous_generation) / "state.json")
    pd.DataFrame(
        [
            {
                "signal_date": "",
                "current_generation": current_generation,
                "previous_generation": previous_generation,
                "current_features_rows": current.get("features_rows"),
                "previous_features_rows": previous.get("features_rows"),
                "current_labels_rows": current.get("labels_rows"),
                "previous_labels_rows": previous.get("labels_rows"),
                "source_identity_mismatch": current.get("source_snapshot_id")
                != previous.get("source_snapshot_id"),
            }
        ],
        columns=columns,
    ).to_csv(path, index=False, lineterminator="\n")


def _resolve_generation(root: Path, generation_id: str) -> Path:
    candidates = list(root.glob(f"datasets/*/generations/{generation_id}"))
    if len(candidates) != 1 or not candidates[0].is_dir():
        raise ValueError(f"swing generation is not uniquely available: {generation_id}")
    return candidates[0]


def _source_code_identity() -> dict[str, object]:
    root = Path(__file__).resolve().parents[3]
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        ).stdout.strip()
        diff = subprocess.run(
            ["git", "diff", "--binary", "--", "src", "config", "AGENTS.md"],
            cwd=root,
            capture_output=True,
            timeout=5,
            check=False,
        ).stdout
        status = subprocess.run(
            ["git", "status", "--short", "--untracked-files=all"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
            check=False,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return {
            "head": None,
            "worktree_diff_sha256": None,
            "worktree_status": [],
            "worktree_status_sha256": None,
        }
    status_payload = "\n".join(status).encode("utf-8")
    return {
        "head": head or None,
        "worktree_diff_sha256": _hash_bytes(diff),
        "worktree_status": status,
        "worktree_status_sha256": _hash_bytes(status_payload),
    }


def _runtime_identity() -> dict[str, object]:
    packages: dict[str, str | None] = {}
    for name in ("numpy", "pandas", "lightgbm", "pydantic"):
        try:
            packages[name] = version(name)
        except Exception:
            packages[name] = None
    return {"python": sys.version, "platform": platform.platform(), "packages": packages}


def _frame_hash(frame: pd.DataFrame) -> str:
    columns = [str(column) for column in frame.columns]
    if not columns:
        return _hash_bytes(b"")
    normalized = frame.copy()
    normalized.columns = columns
    normalized = normalized.astype("string")
    normalized = normalized.sort_values(columns, kind="mergesort", na_position="first")
    return _hash_bytes(normalized.to_csv(index=False, lineterminator="\n").encode("utf-8"))


def _stable_value(value: object) -> str:
    if value is None or value is pd.NA:
        return "<NA>"
    try:
        is_missing = bool(pd.isna(cast(Any, value)))
    except TypeError:
        is_missing = False
    if is_missing:
        return "<NA>"
    return str(value)


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _hash_payload(value: object) -> str:
    payload = json.dumps(
        value,
        default=_json_default,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _hash_bytes(payload.encode())


def _json_default(value: object) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return value.as_posix()
    return str(value)


def _read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _write_json_atomic(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=True, indent=2, default=_json_default) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _date_or_none(value: object) -> date | None:
    if isinstance(value, date):
        return value
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


__all__ = ["audit_swing_inputs"]
