"""Contract tests for stable CLI result rendering."""

from __future__ import annotations

from pathlib import Path

from mystery_quant.selection.limit_up_metrics import RankingMetrics
from mystery_quant.cli.presentation import (
    format_metric_fields,
    format_optional_float,
    format_v2_train_result,
)


def test_metric_and_optional_float_rendering_is_stable() -> None:
    metrics = RankingMetrics(0.25, 0.5, 1.0, 2, 20, 2)

    assert format_optional_float(None) == "none"
    assert format_optional_float(0.125) == "0.125000"
    assert format_metric_fields("valid", metrics) == (
        "valid_precision_at_k=0.250000 valid_hit_rate_at_k=0.500000 "
        "valid_mean_hits_at_k=1.000000 valid_days=2"
    )
    assert "test_precision_at_k=none" in format_metric_fields("test", None)


def test_v2_train_result_rendering_keeps_machine_readable_fields(tmp_path: Path) -> None:
    result = type(
        "Result",
        (),
        {
            "status": "historical_gate_failed",
            "passed": False,
            "candidate_recipe": None,
            "baseline_recipe": "binary_v2_baseline",
            "outer_precision_at_10": None,
            "baseline_precision_at_10": 0.1,
            "bootstrap_lower_bound": None,
            "report_path": tmp_path / "training_report.json",
        },
    )()

    message = format_v2_train_result(result)

    assert message == (
        "model-train-v2 status=historical_gate_failed passed=false "
        "candidate_recipe=none baseline_recipe=binary_v2_baseline "
        "candidate_p10=none baseline_p10=0.100000 delta_p05=none "
        f"report_path={tmp_path / 'training_report.json'}"
    )
