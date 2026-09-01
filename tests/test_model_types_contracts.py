"""Contract tests for the v1 model value-object boundary."""

from __future__ import annotations

from mystery_quant.selection.limit_up_model import (
    OverwriteDecision as FacadeOverwriteDecision,
)
from mystery_quant.selection.limit_up_model import (
    PredictResult as FacadePredictResult,
)
from mystery_quant.selection.limit_up_model import (
    TrainConfig as FacadeTrainConfig,
)
from mystery_quant.selection.limit_up_model_types import (
    OverwriteDecision,
    PredictResult,
    TrainConfig,
)


def test_model_facade_reexports_the_shared_value_objects() -> None:
    assert FacadeTrainConfig is TrainConfig
    assert FacadeOverwriteDecision is OverwriteDecision
    assert FacadePredictResult is PredictResult


def test_overwrite_decision_serialization_keeps_all_gate_fields() -> None:
    decision = OverwriteDecision(
        accepted=True,
        reason="precision_and_hit_rate",
        new_precision_at_k=0.4,
        old_precision_at_k=0.3,
        new_hit_rate_at_k=0.8,
        old_hit_rate_at_k=0.7,
        precision_delta_lower_bound=0.05,
        new_basket_win_rate=0.6,
        old_basket_win_rate=0.5,
        net_return_delta_lower_bound=0.02,
    )

    assert decision.as_dict() == {
        "accepted": True,
        "reason": "precision_and_hit_rate",
        "new_precision_at_k": 0.4,
        "old_precision_at_k": 0.3,
        "new_hit_rate_at_k": 0.8,
        "old_hit_rate_at_k": 0.7,
        "precision_delta_lower_bound": 0.05,
        "new_basket_win_rate": 0.6,
        "old_basket_win_rate": 0.5,
        "net_return_delta_lower_bound": 0.02,
    }
