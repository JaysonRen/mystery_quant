"""Contract tests for v1 model parameter assembly."""

from __future__ import annotations

from mystery_quant.selection.limit_up_hardware import HardwareProfile
from mystery_quant.selection.limit_up_model_parameters import (
    apply_class_weight,
    build_booster_params,
    resolve_round_limits,
    resolve_train_mode,
)


_PROFILE = HardwareProfile(
    name="test",
    total_ram_bytes=2,
    available_ram_bytes=1,
    cpu_count=4,
    num_threads=4,
    max_bin=63,
    num_leaves=31,
    min_child_samples=100,
    csv_chunk_rows=100,
    preferred_negative_ratio=None,
    always_downsample=False,
    refit_train_valid=False,
)


def test_parameter_assembly_preserves_full_recipe_overrides() -> None:
    params = build_booster_params(None, recipe="rank_balanced", full=True, profile=_PROFILE)

    assert params["num_leaves"] == 40
    assert params["min_child_samples"] == 500
    assert params["max_bin"] == 255
    assert params["num_threads"] == 2
    assert params["histogram_pool_size"] == 256


def test_custom_params_only_receive_missing_runtime_defaults() -> None:
    params = build_booster_params(
        {"num_threads": 1, "learning_rate": 0.1},
        recipe="rank_v1",
        full=True,
        profile=_PROFILE,
    )

    assert params == {
        "num_threads": 1,
        "learning_rate": 0.1,
        "histogram_pool_size": 256,
    }


def test_mode_round_and_class_weight_resolution_are_explicit() -> None:
    assert resolve_train_mode(False, False, False) == "research"
    assert resolve_train_mode(True, False, False) == "weekly"
    assert resolve_train_mode(False, True, False) == "quick"
    assert resolve_round_limits("quick", None, None) == (200, 20)
    assert resolve_round_limits("research", 7, 3) == (7, 3)

    params: dict[str, object] = {}
    apply_class_weight(params, rows=12, positives=3)
    assert params["scale_pos_weight"] == 3.0
