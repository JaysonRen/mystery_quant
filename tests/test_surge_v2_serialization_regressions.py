"""Numeric object columns from empty monthly CSV concatenation remain valid inputs."""

from datetime import date

import numpy as np
import pandas as pd
import pytest
from test_surge_v2_computation import mechanism_rows

from mystery_quant.research.surge_v2_final_review import _qualified
from mystery_quant.research.surge_v2_statistics import freeze_surge_v2_controls
from mystery_quant.selection.surge_v2_rules import build_surge_v2_candidates, surge_v2_recipes


@pytest.mark.parametrize("recipe", surge_v2_recipes(), ids=lambda recipe: recipe.recipe_id)
def test_object_numeric_rule_and_readonly_qualification(recipe):
    days = (date(2026, 3, 11),)
    features = mechanism_rows(day=days[0])
    expected = build_surge_v2_candidates(features, days, recipe=recipe)
    objects = features.astype(object)
    actual = build_surge_v2_candidates(objects, days, recipe=recipe)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
    qualified, fields = _qualified(objects, recipe)
    baseline, baseline_fields = _qualified(features, recipe)
    assert fields == baseline_fields
    pd.testing.assert_frame_equal(qualified, baseline, check_dtype=False)


@pytest.mark.parametrize("value", [1.0, "1.0", None, "invalid", np.inf])
def test_object_numeric_matching_pool(value):
    features = pd.DataFrame(
        [
            dict(
                signal_date="2020-01-02",
                ts_code=code,
                rule_eligible=True,
                amount_median20=value,
                sigma20=0.01,
                board="main",
                atr20_ratio=0.02,
                signal_adj_factor=1.0,
            )
            for code in (f"{value:06d}.SZ" for value in range(1, 11))
        ],
        dtype=object,
    )
    top = pd.DataFrame(
        [dict(signal_date="2020-01-02", ts_code="000001.SZ", recipe_id="r", is_top5=True)]
    )
    if value == "invalid":
        with pytest.raises(ValueError):
            freeze_surge_v2_controls(features, top)
    else:
        controls = freeze_surge_v2_controls(features, top)
        assert controls.matching_status.tolist() == [
            "matching_missing" if value is None or value == np.inf else "matched"
        ]
