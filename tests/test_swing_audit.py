"""Source-scope comparison tests for the swing round2 input audit."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from mystery_quant.selection.swing_audit import _compare_generation_source_inputs


def _audit_inputs(tmp_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    generation = tmp_path / "generation"
    generation.mkdir()
    pd.DataFrame({"session_date": ["2016-01-04", "2016-07-07"]}).to_csv(
        generation / "calendar.csv",
        index=False,
    )
    state = {
        "source_snapshot_id": "consumed-scope-id",
        "source_partition_hashes": {"raw.stock_daily_basic": {"2016-07-07": "used-partition-hash"}},
        "source_load_summary": {
            "raw.stock_daily_basic": {"columns": ["ts_code", "trade_date", "close"]}
        },
        "source_fingerprints": {
            "observation::raw.stock_st": "st-observation-hash",
            "observation::raw.stock_suspend": "suspend-observation-hash",
        },
    }
    current = {
        "source_snapshot_id": "full-range-id",
        "calendar": ["2016-01-04", "2016-07-07"],
        "datasets": {
            "raw.stock_daily_basic": {
                "columns": ["ts_code", "trade_date", "close"],
                "partitions": {
                    "2016-01-04": "unconsumed-partition-hash",
                    "2016-07-07": "used-partition-hash",
                },
            }
        },
        "logical_fingerprints": {
            "observation::raw.stock_st": "st-observation-hash",
            "observation::raw.stock_suspend": "suspend-observation-hash",
        },
    }
    return state, current


def test_source_audit_ignores_current_partitions_not_consumed_by_generation(
    tmp_path: Path,
) -> None:
    state, current = _audit_inputs(tmp_path)

    comparison = _compare_generation_source_inputs(
        tmp_path / "generation",
        state,
        current,
    )

    assert comparison["status"] == "matched_generation_inputs"
    assert comparison["snapshot_ids_equal"] is False
    dataset_result = comparison["datasets"]["raw.stock_daily_basic"]
    assert dataset_result["matched_partition_count"] == 1
    assert dataset_result["current_only_partition_count"] == 1


def test_source_audit_detects_a_changed_consumed_partition(tmp_path: Path) -> None:
    state, current = _audit_inputs(tmp_path)
    current["datasets"]["raw.stock_daily_basic"]["partitions"]["2016-07-07"] = (
        "changed-partition-hash"
    )

    comparison = _compare_generation_source_inputs(
        tmp_path / "generation",
        state,
        current,
    )

    assert comparison["status"] == "mismatch"
    assert comparison["mismatched_datasets"] == ["raw.stock_daily_basic"]
    assert (
        comparison["datasets"]["raw.stock_daily_basic"]["changed_or_missing_partition_count"] == 1
    )
