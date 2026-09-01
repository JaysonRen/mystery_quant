"""Contract tests for the shared v1 model scoring boundary."""

from __future__ import annotations

import numpy as np

from mystery_quant.selection.limit_up_model import _predict_scores
from mystery_quant.selection.limit_up_scoring import score_model


class _FakeBooster:
    best_iteration = 2

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[int, ...], int | None]] = []

    def predict(self, features: np.ndarray, *, num_iteration: int | None = None) -> np.ndarray:
        self.calls.append((features.shape, num_iteration))
        return features[:, 0] * 0.5

    def num_trees(self) -> int:
        return 3


def test_score_model_preserves_batched_best_iteration_semantics() -> None:
    booster = _FakeBooster()
    features = np.array([[2.0, 9.0], [4.0, 8.0]], dtype=np.float32)

    scores = score_model(booster, features)  # type: ignore[arg-type]

    np.testing.assert_array_equal(scores, np.array([1.0, 2.0]))
    assert booster.calls == [((2, 2), 2)]


def test_legacy_score_wrapper_matches_stable_entry_and_empty_contract() -> None:
    booster = _FakeBooster()
    features = np.array([[2.0], [4.0]], dtype=np.float32)

    np.testing.assert_array_equal(
        _predict_scores(booster, features),  # type: ignore[arg-type]
        score_model(booster, features),  # type: ignore[arg-type]
    )
    empty = score_model(booster, np.empty((0, 1), dtype=np.float32))  # type: ignore[arg-type]
    assert empty.dtype == np.float64
    assert empty.shape == (0,)
