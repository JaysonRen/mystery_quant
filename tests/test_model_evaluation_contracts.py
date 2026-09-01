"""Contract tests for pure v1 model evaluation helpers."""

from __future__ import annotations

import numpy as np

from mystery_quant.selection.limit_up_model_evaluation import (
    evaluate_random_split_trades,
    evaluate_split_ranking,
    evaluate_split_trades,
)
from mystery_quant.selection.limit_up_split import ModelSplit


class _FakeBooster:
    best_iteration = 1

    def predict(self, features: np.ndarray, *, num_iteration: int | None = None) -> np.ndarray:
        assert num_iteration == 1
        return features[:, 0]

    def num_trees(self) -> int:
        return 1


def _split() -> ModelSplit:
    return ModelSplit(
        "valid",
        np.array(
            ["2024-01-02", "2024-01-02", "2024-01-03", "2024-01-03"],
            dtype="datetime64[D]",
        ),
        np.array(["000001.SZ", "000002.SZ", "000001.SZ", "000002.SZ"], dtype="U16"),
        np.array([[0.1], [0.9], [0.8], [0.2]], dtype=np.float32),
        np.array([0, 1, 1, 0], dtype=np.int8),
        np.array([0.01, 0.05, 0.03, 0.02], dtype=np.float64),
        limit_up_targets=np.array([0, 1, 1, 0], dtype=np.int8),
    )


def test_split_evaluation_keeps_daily_ranking_and_complete_baskets() -> None:
    split = _split()

    ranking = evaluate_split_ranking(_FakeBooster(), split, top_k=1)  # type: ignore[arg-type]
    trade, summary, details = evaluate_split_trades(  # type: ignore[arg-type]
        _FakeBooster(), split, top_k=1
    )

    assert ranking.precision_at_k == 1.0
    assert ranking.hit_rate_at_k == 1.0
    assert trade.complete_days == 2
    assert summary["is_complete"].tolist() == [True, True]
    assert details["ts_code"].tolist() == ["000002.SZ", "000001.SZ"]


def test_random_evaluation_uses_the_same_trade_contract() -> None:
    trade, summary, details = evaluate_random_split_trades(_split(), top_k=1)

    assert trade.complete_days == int(summary["is_complete"].sum())
    assert set(details.columns) == {
        "signal_date",
        "rank",
        "ts_code",
        "ranking_score",
        "net_return",
        "limit_up_target",
    }
