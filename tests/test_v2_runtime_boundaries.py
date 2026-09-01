"""Contract tests for v2 runtime ranking and artifact boundaries."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from mystery_quant.selection.limit_up_v2_artifacts import (
    atomic_copy,
    load_json,
    merge_shadow_rows,
    write_csv,
)
from mystery_quant.selection.limit_up_v2_ranking import top10_frame


def test_v2_top10_frame_keeps_exact_rank_and_tie_order() -> None:
    codes = np.asarray([f"600{index:03d}.SH" for index in range(10)], dtype="S12")
    daily = pd.DataFrame(
        {
            "signal_date": pd.to_datetime(["2024-01-02"] * 10),
            "ts_code": codes.astype(str),
            "signal_close": np.arange(10, dtype=np.float64) + 10.0,
        }
    )
    scores = np.arange(10, dtype=np.float64)

    result = top10_frame(daily, codes, scores, "candidate")

    assert result["rank"].tolist() == list(range(1, 11))
    assert result["ts_code"].tolist() == [f"600{index:03d}.SH" for index in range(9, -1, -1)]
    assert result["model_kind"].eq("candidate").all()


def test_v2_shadow_merge_replaces_one_day_and_keeps_other_days(tmp_path: Path) -> None:
    path = tmp_path / "forward_shadow.csv"
    write_csv(
        pd.DataFrame(
            [
                {"signal_date": "2024-01-02", "model_kind": "candidate", "rank": 1},
                {"signal_date": "2024-01-03", "model_kind": "candidate", "rank": 1},
            ]
        ),
        path,
    )
    replacement = pd.DataFrame(
        [{"signal_date": "2024-01-02", "model_kind": "candidate", "rank": 1, "value": 7}]
    )

    merge_shadow_rows(path, replacement)
    result = pd.read_csv(path)

    assert result[["signal_date", "model_kind", "rank"]].to_dict("records") == [
        {"signal_date": "2024-01-02", "model_kind": "candidate", "rank": 1},
        {"signal_date": "2024-01-03", "model_kind": "candidate", "rank": 1},
    ]
    assert result.loc[result["signal_date"] == "2024-01-02", "value"].iloc[0] == 7


def test_v2_json_and_copy_helpers_keep_artifacts_readable(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("artifact", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"version": 2}), encoding="utf-8")

    atomic_copy(source, destination)

    assert destination.read_text(encoding="utf-8") == "artifact"
    assert load_json(manifest) == {"version": 2}
