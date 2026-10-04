"""Frozen dual-output fitting, calibration and research selection counterexamples."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from mystery_quant.factors.surge_v2_features import FEATURE_COLUMNS
from mystery_quant.model import surge_v2 as model
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract
from mystery_quant.selection.surge_v2_selection import (
    YEARS,
    assess_surge_v2_strategy,
    build_surge_v2_model_candidates,
    can_replace_surge_v2_rule,
    select_surge_v2_candidate,
)

RECIPE = "h1-a0-b0-s0"


@pytest.fixture
def fit_inputs():
    train = tuple(pd.bdate_range("2016-01-04", periods=126).date)
    calibration = tuple(pd.bdate_range("2017-01-03", periods=40).date)
    evaluation = (date(2018, 1, 2), date(2018, 1, 3))
    rows, events, candidates, splits = [], [], [], []
    for days, role, cutoff, count in (
        (train, "training", calibration[0], 16),
        (calibration, "calibration", evaluation[0], 13),
        (evaluation, "evaluation", None, 8),
    ):
        for day in days:
            splits.append(
                {
                    "signal_date": day,
                    "segment_id": "2018",
                    "role": role,
                    "label_known_strictly_before": cutoff,
                }
            )
            for index in range(count):
                code = f"{index:06d}.SZ"
                rows.append(
                    {
                        "signal_date": day,
                        "ts_code": code,
                        **dict.fromkeys(FEATURE_COLUMNS, float(index)),
                        "turnover_rate": np.nan,
                    }
                )
                candidates.append(
                    {
                        "signal_date": day,
                        "ts_code": code,
                        "recipe_id": RECIPE,
                        "queue_status": "candidate",
                        "stop_policy": "fixed",
                        "stop_ratio": 0.04,
                        "target_ratio": 0.08,
                        "rank": index + 1,
                        "is_top5": index < 5,
                        "score": index,
                    }
                )
                events.append(
                    {
                        "signal_date": day,
                        "ts_code": code,
                        "stop_policy": "fixed",
                        "cost_scenario": 25,
                        "entry_status": "bought_proxy",
                        "exit_status": "resolved_proxy",
                        "net_return": 0.04 if index % 2 else -0.02,
                        "sellable_window_target_touch": bool(index % 2),
                        "net_return_known_date": day,
                        "sellable_window_target_touch_known_date": day,
                    }
                )
    return tuple(pd.DataFrame(values) for values in (rows, events, candidates, splits))


class FakeBooster:
    def __init__(self, objective=None, model_file=None):
        self.objective = (
            objective or json.loads(Path(model_file).read_text(encoding="utf-8"))["kind"]
        )

    def predict(self, matrix):
        return np.full(len(matrix), 0.4 if self.objective == "binary" else 0.01)

    def save_model(self, filename):
        with open(filename, "w", encoding="utf-8") as stream:
            json.dump({"kind": self.objective}, stream)


@pytest.fixture
def fake_lightgbm(monkeypatch):
    calls = []

    def train(params, dataset, num_boost_round, callbacks):
        calls.append((params, dataset, num_boost_round))
        for iteration in range(num_boost_round):
            for callback in callbacks:
                callback(SimpleNamespace(iteration=iteration))
        return FakeBooster(params["objective"])

    monkeypatch.setattr(
        model,
        "lightgbm",
        SimpleNamespace(
            Dataset=lambda data, **kwargs: (data, kwargs), train=train, Booster=FakeBooster
        ),
    )
    return calls


def fit(inputs, **kwargs):
    return model.fit_surge_v2_models(*inputs, RECIPE, "2018", **kwargs)


def test_date_weights_and_hand_calibration():
    weights = model.date_equal_weights(pd.Series(["a", "a", "b"]))
    np.testing.assert_allclose(weights, [0.75, 0.75, 1.5])
    b, delta = model.calibrate_surge_v2(
        np.full(3, 0.5), np.zeros(3), np.array([0, 0, 1.0]), np.array([0, 0, 0.2]), weights
    )
    assert b == pytest.approx(0, abs=1e-12)
    assert delta == pytest.approx(0.1)
    with pytest.raises(ValueError, match="not solvable"):
        model.calibrate_surge_v2(*(np.ones(3) for _ in range(5)))


def test_fixed_pair_uses_all_candidates_native_nan_and_rounds(fit_inputs, fake_lightgbm, tmp_path):
    updates = []
    result = fit(fit_inputs, progress=updates.append)
    assert result.status == "fitted"
    assert result.samples["training"]["rows"] == 2016
    assert result.samples["calibration"]["rows"] == 520
    assert len(result.predictions) == 16
    assert len(updates) == 240 and updates[-1].completed == 120
    assert [call[0]["objective"] for call in fake_lightgbm] == ["binary", "regression"]
    for parameters, (matrix, options), rounds in fake_lightgbm:
        contract_model = SurgeV2Contract().to_dict()["parameters"]["model"]
        assert parameters == {**contract_model["params"], "objective": parameters["objective"]}
        assert rounds == 120 and list(matrix) == list(FEATURE_COLUMNS)
        assert matrix.turnover_rate.isna().all()
        assert options["weight"].mean() == pytest.approx(1)
        assert options["feature_name"] == list(FEATURE_COLUMNS)
    assert result.models is not None
    model.save_surge_v2_models(result.models, tmp_path)
    loaded = model.load_surge_v2_models(tmp_path)
    pd.testing.assert_frame_equal(
        loaded.predict(fit_inputs[0]), result.models.predict(fit_inputs[0])
    )
    shuffled = fit(tuple(frame.sample(frac=1, random_state=7) for frame in fit_inputs))
    assert shuffled.models.calibration == result.models.calibration


@pytest.mark.parametrize(
    "change",
    [
        "training_rows",
        "dates",
        "class",
        "positive",
        "calibration",
        "cal_dates",
        "cal_class",
        "delayed_net",
        "delayed_touch",
    ],
)
def test_joint_known_thresholds_and_boundary_purge(fit_inputs, fake_lightgbm, change):
    features, events, candidates, splits = (frame.copy() for frame in fit_inputs)
    train = splits.loc[splits.role.eq("training"), "signal_date"]
    if change == "training_rows":
        events.loc[
            events.signal_date.isin(train) & events.ts_code.eq("000015.SZ"), "net_return"
        ] = np.nan
    elif change == "dates":
        events.loc[events.signal_date.eq(train.iloc[0]), "net_return"] = np.nan
    elif change == "class":
        events.loc[events.signal_date.isin(train), "sellable_window_target_touch"] = True
    elif change == "positive":
        events.loc[events.signal_date.isin(train), "sellable_window_target_touch"] = False
        events.loc[:48, "sellable_window_target_touch"] = True
    elif change == "calibration":
        mask = events.signal_date.between(date(2017, 1, 1), date(2017, 12, 31))
        events.loc[mask & events.ts_code.eq("000012.SZ"), "net_return"] = np.nan
    elif change == "cal_dates":
        events.loc[events.signal_date.eq(date(2017, 1, 3)), "net_return"] = np.nan
    elif change == "cal_class":
        mask = events.signal_date.between(date(2017, 1, 1), date(2017, 12, 31))
        events.loc[mask, "sellable_window_target_touch"] = False
        events.loc[events.loc[mask].index[:19], "sellable_window_target_touch"] = True
    else:
        mask = events.signal_date.isin(train)
        field = (
            "net_return_known_date"
            if change == "delayed_net"
            else "sellable_window_target_touch_known_date"
        )
        events.loc[mask, field] = date(2017, 1, 3)
    result = fit((features, events, candidates, splits))
    assert result.status == "insufficient_evidence" and not fake_lightgbm


def test_exact_minimum_rows_are_accepted(fit_inputs, fake_lightgbm):
    features, events, candidates, splits = (frame.copy() for frame in fit_inputs)
    events.loc[np.arange(16) * 16, "net_return"] = np.nan
    events.loc[2016 + np.arange(20) * 13, "net_return"] = np.nan
    result = fit((features, events, candidates, splits))
    assert result.status == "fitted"
    assert result.samples["training"]["rows"] == 2000
    assert result.samples["calibration"]["rows"] == 500


def test_nonfinite_predictions_do_not_produce_model(fit_inputs, fake_lightgbm, monkeypatch):
    monkeypatch.setattr(FakeBooster, "predict", lambda self, matrix: np.full(len(matrix), np.inf))
    result = fit(fit_inputs)
    assert result.status == "insufficient_evidence" and result.models is None
    assert result.reason == "calibration_invalid"


def test_real_synthetic_lightgbm_native_save_load(fit_inputs, tmp_path):
    result = fit(fit_inputs)
    assert result.status == "fitted" and result.models is not None
    model.save_surge_v2_models(result.models, tmp_path)
    loaded = model.load_surge_v2_models(tmp_path)
    pd.testing.assert_frame_equal(
        loaded.predict(fit_inputs[0]), result.models.predict(fit_inputs[0])
    )


def test_evaluation_labels_cannot_change_training_or_calibration(fit_inputs, fake_lightgbm):
    first = fit(fit_inputs)
    features, events, candidates, splits = (frame.copy() for frame in fit_inputs)
    mask = events.signal_date.ge(date(2018, 1, 1))
    events.loc[mask, "net_return"] = 1000
    events.loc[mask, "sellable_window_target_touch"] = True
    events.loc[mask, "net_return_known_date"] = date(2026, 9, 10)
    second = fit((features, events, candidates, splits))
    assert first.models.calibration == second.models.calibration
    pd.testing.assert_frame_equal(first.predictions, second.predictions)
    for before, after in zip(fake_lightgbm[:2], fake_lightgbm[2:], strict=True):
        np.testing.assert_array_equal(before[1][1]["label"], after[1][1]["label"])
        np.testing.assert_array_equal(before[1][1]["weight"], after[1][1]["weight"])


def annual_summary(recipe=RECIPE):
    return pd.DataFrame(
        [
            {
                "recipe_id": recipe,
                "segment_id": segment,
                "cost_scenario": cost,
                "intraday_order": "stop_first",
                "nav_known": True,
                "total_return": 0.03,
                "max_drawdown": 0.1,
                "touch_known": 10,
                "touch_unknown": 0,
                "touch_hits": 5,
            }
            for segment in (*YEARS, "supplement")
            for cost in (10, 25)
        ]
    )


def test_annual_gate_empty_zero_unknown_and_missing():
    frame = annual_summary()
    assessed = assess_surge_v2_strategy(frame, RECIPE, "h1")
    assert assessed["status"] == "qualified" and assessed["positive_years_25bp"] == 8
    for year in YEARS[:4]:
        frame.loc[frame.segment_id.eq(year), "total_return"] = 0
    assert assess_surge_v2_strategy(frame, RECIPE, "h1")["status"] == "research_rejected"
    frame.loc[0, "total_return"] = np.nan
    assert assess_surge_v2_strategy(frame, RECIPE, "h1")["reason"] == "annual_nav_unknown"
    assert (
        assess_surge_v2_strategy(frame.iloc[1:], RECIPE, "h1")["reason"]
        == "annual_evidence_missing"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("median_25bp", 0.04),
        ("supplement_25bp", 0.04),
        ("touch_rate_25bp", 0.6),
        ("max_drawdown", 0.09),
        ("recipe_id", "a"),
    ],
)
def test_all_ranking_tie_breaks(field, value):
    first = assess_surge_v2_strategy(annual_summary("z"), "z", "h1")
    second = {**first, "recipe_id": "zz", field: value}
    assert select_surge_v2_candidate([first, second])["recipe_id"] == second["recipe_id"]


def test_unknown_ranking_only_blocks_an_undecidable_winner_and_model_replacement():
    first = assess_surge_v2_strategy(annual_summary("a"), "a", "h1")
    second = {**first, "recipe_id": "b", "touch_rate_25bp": None, "ranking_status": "unknown"}
    assert select_surge_v2_candidate([first, second])["status"] == "insufficient_evidence"
    first["median_25bp"] = 0.04
    assert select_surge_v2_candidate([first, second])["recipe_id"] == "a"
    assert select_surge_v2_candidate([])["status"] == "no_candidate"
    improved = {**first, "median_25bp": 0.05}
    assert can_replace_surge_v2_rule(first, improved) == (True, "")
    assert not can_replace_surge_v2_rule(first, first)[0]
    assert not can_replace_surge_v2_rule(first, {**improved, "touch_rate_25bp": 0.49})[0]
    assert not can_replace_surge_v2_rule(first, second)[0]


def test_positive_model_queue_top5_probability_score_code_order(fit_inputs):
    _, _, candidates, splits = fit_inputs
    dates = tuple(splits.loc[splits.role.eq("evaluation"), "signal_date"])
    candidates = candidates.loc[candidates.signal_date.isin(dates)]
    predictions = candidates[["signal_date", "ts_code"]].copy()
    predictions["score"] = 0.01
    predictions["calibrated_probability"] = 0.8
    predictions.loc[predictions.ts_code.eq("000007.SZ"), "calibrated_probability"] = 0.9
    predictions.loc[predictions.ts_code.eq("000006.SZ"), "score"] = 0.02
    predictions.loc[predictions.signal_date.eq(dates[1]), "score"] = 0
    queue = build_surge_v2_model_candidates(candidates, predictions, dates, "h1-model")
    assert queue.loc[queue.is_top5.eq(True), "ts_code"].tolist() == [
        "000007.SZ",
        "000006.SZ",
        "000000.SZ",
        "000001.SZ",
        "000002.SZ",
    ]
    assert queue.queue_status.eq("queue_empty").sum() == 1
    assert queue.stop_policy.dropna().eq("fixed").all()


@pytest.mark.parametrize("value", [0.01, "0.01", None, "invalid", np.inf])
def test_model_queue_object_numeric_validation(fit_inputs, value):
    _, _, candidates, splits = fit_inputs
    dates = tuple(splits.loc[splits.role.eq("evaluation"), "signal_date"])
    candidates = candidates.loc[candidates.signal_date.isin(dates)]
    predictions = candidates[["signal_date", "ts_code"]].copy()
    predictions["score"] = pd.Series(
        [value] * len(predictions), index=predictions.index, dtype=object
    )
    predictions["calibrated_probability"] = pd.Series(
        [0.8] * len(predictions), index=predictions.index, dtype=object
    )
    if value is None or value == "invalid" or value == np.inf:
        with pytest.raises(ValueError):
            build_surge_v2_model_candidates(candidates, predictions, dates, "h1-model")
    else:
        queue = build_surge_v2_model_candidates(candidates, predictions, dates, "h1-model")
        assert queue.is_top5.eq(True).sum() == 5 * len(dates)
