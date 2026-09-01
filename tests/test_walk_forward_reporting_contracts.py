"""Contract tests for walk-forward reporting and promotion gates."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from mystery_quant.selection.limit_up_walk_forward_reporting import aggregate_windows


def test_aggregate_windows_preserves_compounded_random_baseline_gate(tmp_path: Path) -> None:
    windows: list[dict[str, object]] = []
    for index in range(4):
        audit_dir = tmp_path / str(index)
        audit_dir.mkdir()
        summary_path = audit_dir / "audit_summary.json"
        summary_path.write_text(
            json.dumps(
                {
                    "threshold_top3": {
                        "terminal_equity": 60_000.0,
                        "trade_count": 30,
                    }
                }
            ),
            encoding="utf-8",
        )
        pd.DataFrame(
            {
                "strategy": ["permuted_threshold_1", "permuted_threshold_2"],
                "terminal_equity": [51_000.0, 52_000.0],
            }
        ).to_csv(audit_dir / "portfolio_audit.csv", index=False)
        windows.append(
            {"year": 2021 + index, "status": "completed", "audit_summary_path": str(summary_path)}
        )

    aggregate = aggregate_windows(windows, 50_000.0)

    assert aggregate["completed_windows"] == 4
    assert aggregate["positive_median_excess_windows"] == 4
    assert aggregate["total_trade_count"] == 120
    assert aggregate["walk_forward_passed"] is True
