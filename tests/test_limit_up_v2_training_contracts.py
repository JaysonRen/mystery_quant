"""Contract tests for the v2 training configuration boundary."""

from __future__ import annotations

from mystery_quant.selection.limit_up_v2_training_config import (
    BINARY_BASELINE,
    INNER_YEARS,
    MAX_BOOST_ROUNDS,
    OUTER_YEARS,
    RECIPES,
    V2TrainConfig,
)


def test_v2_training_windows_and_recipe_order_are_frozen() -> None:
    assert INNER_YEARS == (2019, 2020, 2021, 2022)
    assert OUTER_YEARS == (2023, 2024, 2025, 2026)
    assert tuple(recipe.name for recipe in RECIPES) == (
        "rank_balanced",
        "rank_stable_31",
        "rank_compact_24",
        "rank_regularized_31",
        "rank_expressive_48",
        "xendcg_stable_31",
        "xendcg_balanced_40",
        "xendcg_regularized_31",
    )
    assert BINARY_BASELINE.objective == "binary"
    assert MAX_BOOST_ROUNDS == 1500


def test_v2_training_defaults_remain_bounded(tmp_path) -> None:
    config = V2TrainConfig(tmp_path / "dataset", tmp_path / "output")

    assert config.full is True
    assert config.max_hours == 24.0
    assert config.num_threads <= 8
    assert config.max_boost_rounds == MAX_BOOST_ROUNDS
