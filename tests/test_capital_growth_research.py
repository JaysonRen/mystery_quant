"""Monthly model and saved-ledger study tests; no provider or local assets."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from test_capital_growth import CODE, FakeGrowthRepository

from mystery_quant.dataset.capital_growth_artifacts import read_json, seal, write_json
from mystery_quant.model.capital_growth import (
    GrowthFitUnavailable,
    fit_month,
    load_model,
    monthly_split,
    weighted_quantile,
)
from mystery_quant.research import capital_growth as workflow
from mystery_quant.research.capital_growth_runtime import GrowthPaused
from mystery_quant.research.capital_growth_statistics import select_candidate
from mystery_quant.selection.capital_growth_contract import (
    CANDIDATES,
    CAPITALS,
    FEATURES,
    SCENARIOS,
    GrowthError,
)


class NumericalTrainingData:
    def __init__(self, calendar):
        self.calendar, self.calls = calendar, []

    def check(self):
        pass

    def frames(self, days, horizon, known_before):
        self.calls.append((days, known_before))
        rows = []
        for i, d in enumerate(days):
            for j in range(1 if i % 2 else 3):
                values = dict.fromkeys(FEATURES, 0.0)
                values.update(
                    return_1d=(j - 1) * 0.01,
                    book_yield=np.nan,
                    skip5_relative_20d=j / 100,
                    skip5_relative_60d=j / 200,
                    high120_distance=(j - 3) / 10,
                )
                known = self.calendar.index(d) + horizon + 1
                label_day = self.calendar[known]
                rows.append(
                    dict(
                        signal_date=d,
                        ts_code=f"60000{j}.SH",
                        **values,
                        price_return=0.04 + j * 0.01 if label_day < known_before else np.nan,
                        label_known_date=label_day,
                    )
                )
        yield pd.DataFrame(
            rows, columns=["signal_date", "ts_code", *FEATURES, "price_return", "label_known_date"]
        )


@pytest.mark.parametrize("recipe", ["trend_h5", "ridge_h5", "lgbm_h5"])
def test_fixed_models_calibration_serialization_and_input_contract(tmp_path, recipe):
    calendar = tuple(pd.bdate_range("2016-01-04", periods=1050).date)
    data = NumericalTrainingData(calendar)
    first = calendar[1000]
    model = fit_month(data, calendar, first, recipe, tmp_path / "model", "frozen-input")
    restored = load_model(tmp_path / "model", recipe_id=recipe)
    fit_calls = list(data.calls)
    samples = next(data.frames((calendar[1001],), 5, calendar[-1]))
    features = samples[["signal_date", "ts_code", *FEATURES]]
    prediction = model.predict(features)
    pd.testing.assert_frame_equal(prediction, restored.predict(features))
    assert prediction.expected_return.notna().all()
    assert prediction.calibration_dates.gt(0).all()
    with pytest.raises(GrowthError):
        model.predict(samples)
    if recipe.startswith("ridge"):
        assert model.preprocessing["medians"][FEATURES.index("book_yield")] == 0
        assert "book_yield" in model.preprocessing["all_missing"]
        assert len(model.coefficients) == 49
    if recipe.startswith("lgbm"):
        assert len(model.heads) == 2
        assert model.metadata["parameters"]["num_leaves"] == 15
        assert model.metadata["num_boost_round"] == 300
    split = monthly_split(calendar, first)
    assert len(split["training"]) == 756 and len(split["calibration"]) == 126
    assert len(split["gap_before_calibration"]) == len(split["gap_before_evaluation"]) == 21
    assert all(known_before <= first for _, known_before in fit_calls)
    package = read_json(tmp_path / "model/model.json")
    package["calibration"]["tampered"] = True
    write_json(tmp_path / "model/model.json", package)
    seal(tmp_path / "model")
    with pytest.raises(GrowthError):
        load_model(tmp_path / "model", recipe_id=recipe)


def test_weighted_quantile_and_fixed_selection_ties():
    assert weighted_quantile(np.array([1.0, 2.0, 3.0]), np.array([0.5, 0.25, 0.25]), 0.5) == 1
    rows = []
    for recipe in (*CANDIDATES, *(f"liquidity_h{h}" for h in (5, 10, 20))):
        for capital in CAPITALS:
            for scenario in ("base", "impact25"):
                rows.append(
                    dict(
                        recipe_id=recipe,
                        capital_cents=capital,
                        scenario=scenario,
                        cagr=0.1 if not recipe.startswith("liquidity") else 0.01,
                        maximum_drawdown=0.1,
                        turnover=2,
                    )
                )
    frame = pd.DataFrame(rows)
    selection = select_candidate(frame)
    assert selection["candidate"] == "trend_h5"
    assert selection["challenge_status"] == "target_not_met"
    frame.loc[frame.recipe_id.eq("trend_h5"), "cagr"] = np.nan
    assert select_candidate(frame)["candidate"] == "trend_h10"
    frame.loc[~frame.recipe_id.str.startswith("liquidity"), "cagr"] = -0.01
    frame.loc[frame.recipe_id.eq("trend_h5"), "cagr"] = np.nan
    assert select_candidate(frame)["economic_decision"] == "not_evaluable"


def test_real_offline_matrix_and_independent_saved_review(tmp_path, monkeypatch):
    repo = FakeGrowthRepository(count=1052, start="2016-01-04", codes=(CODE,))
    original = workflow.fit_month

    def fit(data, calendar, first, recipe, directory, identity):
        if recipe.startswith(("ridge", "lgbm")):
            raise GrowthFitUnavailable("synthetic unavailable numeric fold")
        return original(data, calendar, first, recipe, directory, identity)

    monkeypatch.setattr(workflow, "fit_month", fit)
    project = Path(__file__).resolve().parents[1]
    output = tmp_path / "outputs"
    result = workflow.run_study(repo, project, output, "offline", progress=False)
    assert result["execution_status"] == "completed"
    root = output / "research/offline/compare"
    metrics = pd.read_csv(root / "metrics.csv")
    assert len(metrics) == 48
    assert max(call[2] for call in repo.calls).year <= 2023
    repo.calls.clear()
    review = workflow.review_study(project, output, "offline", "compare")
    assert review["passed"] and not repo.calls
    with pytest.raises(GrowthError):
        workflow.run_study(repo, project, output, "offline", resume=True, progress=False)
    with pytest.raises(GrowthError):
        workflow.run_study(repo, project, output, "offline", "evaluate", progress=False)
    # 完整交易日落盘后模拟暂停；恢复必须复用前缀并得到相同六张账本。
    original_seal = workflow.seal
    interrupted = False

    def seal_then_pause(directory):
        nonlocal interrupted
        result = original_seal(directory)
        if directory.parent.name == "days" and not interrupted:
            interrupted = True
            raise GrowthPaused("injected complete-day interruption")
        return result

    monkeypatch.setattr(workflow, "seal", seal_then_pause)
    paused = workflow.run_study(repo, project, output, "resumed", progress=False)
    assert paused["execution_status"] == "paused"
    resumed = workflow.run_study(repo, project, output, "resumed", resume=True, progress=False)
    assert resumed["execution_status"] == "completed"
    compared = 0
    for path in (root / "accounts").rglob("*.csv.gz"):
        other = output / "research/resumed/compare" / path.relative_to(root)
        pd.testing.assert_frame_equal(pd.read_csv(path), pd.read_csv(other))
        compared += 1
    assert compared == 48 * 8
    assert workflow.review_study(project, output, "resumed", "compare")["passed"]
    metrics = pd.read_csv(root / "metrics.csv")
    metrics.loc[0, "cagr"] = 999.0
    metrics.to_csv(root / "metrics.csv", index=False)
    workflow.seal(root)
    with pytest.raises(GrowthError):
        workflow.review_study(project, output, "offline", "compare")


@pytest.mark.parametrize("winner,count", [("trend_h5", 16), ("ridge_h20", 20), ("lgbm_h10", 20)])
def test_fixed_evaluation_matrix_has_only_winner_and_same_horizon_controls(winner, count):
    tasks = workflow._account_tasks("evaluate", winner)
    assert len(tasks) == count and len(set(tasks)) == count
    assert {scenario for recipe, _, scenario in tasks if recipe == winner} == set(SCENARIOS)
    horizon = winner.split("_")[-1]
    assert all(recipe.endswith(horizon) for recipe, _, _ in tasks)
    assert {recipe for recipe, _, _ in tasks} <= {
        winner,
        f"trend_{horizon}",
        f"liquidity_{horizon}",
    }
