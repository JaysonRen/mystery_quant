"""Contract tests for the separated limit_up_v2 layers."""

from __future__ import annotations

import pandas as pd

from mystery_quant.selection.limit_up_v2 import (
    DATASET_COLUMNS as FACADE_COLUMNS,
)
from mystery_quant.selection.limit_up_v2 import (
    feature_contract_fingerprint as facade_fingerprint,
)
from mystery_quant.selection.limit_up_v2_contract import (
    DATASET_COLUMNS,
    FEATURE_COLUMNS,
    feature_contract_fingerprint,
)


def test_v2_facade_and_contract_share_one_feature_registry() -> None:
    assert FACADE_COLUMNS == DATASET_COLUMNS
    assert facade_fingerprint() == feature_contract_fingerprint()
    assert len(DATASET_COLUMNS) == len(FEATURE_COLUMNS) + 4


def test_v2_contract_normalizes_missing_features_without_fabricating_values() -> None:
    frame = pd.DataFrame(columns=DATASET_COLUMNS)

    from mystery_quant.selection.limit_up_v2_contract import validate_dataset_frame

    result = validate_dataset_frame(frame)

    assert tuple(result.columns) == DATASET_COLUMNS
    assert result.empty
