"""Contract tests for the v1 model artifact file boundary."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from mystery_quant.selection.limit_up_dataset import DATASET_COLUMNS, FEATURE_COLUMNS
from mystery_quant.selection.limit_up_model import (
    CANDIDATE_META_FILENAME,
    CANDIDATE_MODEL_FILENAME,
    META_FILENAME,
    MODEL_FILENAME,
    PREV_MODEL_FILENAME,
    clear_model_weights,
    promote_candidate_model,
)
from mystery_quant.selection.limit_up_model_artifacts import read_daily_frame


def test_read_daily_frame_uses_registered_columns_and_preserves_missing_values(
    tmp_path: Path,
) -> None:
    values = ["2024-01-02", "000001.SZ", "10.0"] + [""] * (len(DATASET_COLUMNS) - 3)
    daily_path = tmp_path / "daily.csv"
    daily_path.write_text(
        ",".join(DATASET_COLUMNS) + "\n" + ",".join(values) + "\n",
        encoding="utf-8",
    )

    frame = read_daily_frame(daily_path)

    assert tuple(frame.columns) == DATASET_COLUMNS
    assert frame.loc[0, "ts_code"] == "000001.SZ"
    assert pd.isna(frame.loc[0, FEATURE_COLUMNS[0]])


def test_artifact_cleanup_keeps_feature_cache(tmp_path: Path) -> None:
    output_dir = tmp_path / "model"
    cache_dir = output_dir / "cache"
    cache_dir.mkdir(parents=True)
    (output_dir / MODEL_FILENAME).write_text("weights", encoding="utf-8")
    (output_dir / META_FILENAME).write_text("{}", encoding="utf-8")
    (cache_dir / "features.npy").write_bytes(b"cache")

    removed = clear_model_weights(output_dir)

    assert set(removed) == {MODEL_FILENAME, META_FILENAME}
    assert not (output_dir / MODEL_FILENAME).exists()
    assert not (output_dir / META_FILENAME).exists()
    assert (cache_dir / "features.npy").is_file()


def test_candidate_promotion_preserves_previous_formal_model(tmp_path: Path) -> None:
    output_dir = tmp_path / "model"
    output_dir.mkdir()
    (output_dir / CANDIDATE_MODEL_FILENAME).write_text("candidate", encoding="utf-8")
    (output_dir / CANDIDATE_META_FILENAME).write_text("candidate-meta", encoding="utf-8")
    (output_dir / MODEL_FILENAME).write_text("formal", encoding="utf-8")
    (output_dir / META_FILENAME).write_text("formal-meta", encoding="utf-8")

    context = {
        "test_window": {"start": "2025-01-01", "end": "2025-12-31"},
        "schema_fingerprint": "revision-six",
        "execution_config": {"max_positions": 3},
    }
    candidate = {
        **context,
        "model_kind": "candidate",
        "threshold_random_baseline_passed": True,
        "threshold_top3": {"terminal_equity": 55_000},
    }
    formal = {
        **context,
        "model_kind": "formal",
        "threshold_random_baseline_passed": True,
        "threshold_top3": {"terminal_equity": 51_000},
    }
    candidate_audit = tmp_path / "candidate-audit.json"
    formal_audit = tmp_path / "formal-audit.json"
    candidate_audit.write_text(json.dumps(candidate), encoding="utf-8")
    formal_audit.write_text(json.dumps(formal), encoding="utf-8")

    model_path, meta_path = promote_candidate_model(output_dir, candidate_audit, formal_audit)

    assert model_path.read_text(encoding="utf-8") == "candidate"
    assert meta_path.read_text(encoding="utf-8") == "candidate-meta"
    assert (output_dir / PREV_MODEL_FILENAME).read_text(encoding="utf-8") == "formal"
