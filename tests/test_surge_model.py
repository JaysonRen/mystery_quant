"""Offline tests for the fixed surge model ablations."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
import pytest

from mystery_quant.factors.surge_features import MODEL_COLUMNS
from mystery_quant.model import surge_backend
from mystery_quant.model.surge_backend import (
    NUM_BOOST_ROUND,
    PARAMETERS,
    SurgeModelContract,
    SurgeModelSplit,
    fit_surge_ablation,
)


@pytest.fixture
def study(tmp_path: Path) -> tuple[Path, Path, SurgeModelSplit, SurgeModelContract]:
    calendar = tuple(pd.bdate_range("2023-01-02", "2024-03-29").date)
    training_days = (date(2023, 1, 2), date(2023, 1, 3), date(2023, 1, 9))
    calibration_day = date(2023, 10, 2)
    test_day = date(2024, 1, 2)
    rows = []
    for day, codes in (
        (training_days[0], ("000001.SZ", "000002.SZ")),
        (training_days[1], ("000001.SZ",)),
        (training_days[2], ("000001.SZ",)),
        (calibration_day, tuple(f"{code:06d}.SZ" for code in range(1, 7))),
        (test_day, ("000001.SZ", "000002.SZ")),
    ):
        for index, code in enumerate(codes):
            values = {field: 0.01 for field in MODEL_COLUMNS}
            values["r1"] = 0.06 - index * 0.01 if day == calibration_day else 0.04 - index * 0.01
            if day == calibration_day and code == "000003.SZ":
                values["r1"] = 0.05
            rows.append(
                {
                    "signal_date": day,
                    "ts_code": code,
                    "graph_asof": day,
                    "eligibility_status": "eligible",
                    "eligibility_reason": "",
                    "source_quality_flags": "",
                    "calculation_revision": "calculation_revision",
                    **values,
                }
            )
    features_csv = tmp_path / "features.csv.gz"
    features = pd.DataFrame(rows)
    is_calibration = features["signal_date"].eq(calibration_day)
    features = pd.concat([features.loc[~is_calibration], features.loc[is_calibration].iloc[::-1]])
    features.to_csv(features_csv, index=False, compression="gzip")
    events = pd.DataFrame(
        [
            (training_days[0], "000001.SZ", "25bp", date(2023, 1, 4), "resolved_proxy", 0.11),
            (training_days[0], "000002.SZ", "25bp", date(2023, 1, 4), "resolved_proxy", 0.12),
            (training_days[1], "000001.SZ", "25bp", date(2023, 1, 5), "resolved_proxy", 9.99),
            (training_days[2], "000001.SZ", "25bp", date(2023, 1, 11), "resolved_proxy", 0.13),
            (calibration_day, "000001.SZ", "25bp", None, "entry_unknown", None),
            (calibration_day, "000002.SZ", "25bp", date(2023, 10, 4), "resolved_proxy", 0.15),
            (calibration_day, "000006.SZ", "25bp", date(2023, 10, 4), "resolved_proxy", 9.99),
            (training_days[0], "000001.SZ", "10bp", date(2023, 1, 4), "resolved_proxy", -9.0),
        ],
        columns=[
            "signal_date",
            "ts_code",
            "cost_scenario",
            "exit_date",
            "exit_status",
            "net_return",
        ],
    )
    events.insert(2, "calculation_revision", "calculation_revision")
    events_csv = tmp_path / "events.csv.gz"
    events.to_csv(events_csv, index=False, compression="gzip")
    return (
        features_csv,
        events_csv,
        SurgeModelSplit(calendar),
        SurgeModelContract("calculation_revision"),
    )


@pytest.fixture
def fake_lightgbm(monkeypatch: pytest.MonkeyPatch) -> list[tuple[dict[str, object], Any, int]]:
    calls: list[tuple[dict[str, object], Any, int]] = []

    class Dataset:
        def __init__(
            self,
            data: np.ndarray[Any, Any],
            *,
            label: np.ndarray[Any, Any],
            weight: np.ndarray[Any, Any],
            feature_name: list[str],
        ) -> None:
            self.data = data
            self.label = label
            self.weight = weight
            self.feature_name = feature_name

    class Model:
        def predict(self, matrix: np.ndarray[Any, Any]) -> np.ndarray[Any, Any]:
            return matrix[:, 0]

    def train(parameters: dict[str, object], dataset: Dataset, *, num_boost_round: int) -> Model:
        calls.append((parameters, dataset, num_boost_round))
        return Model()

    monkeypatch.setattr(surge_backend, "lightgbm", SimpleNamespace(Dataset=Dataset, train=train))
    return calls


def test_fixed_recipes_weights_and_frozen_calibration(
    study: tuple[Path, Path, SurgeModelSplit, SurgeModelContract],
    fake_lightgbm: list[tuple[dict[str, object], Any, int]],
) -> None:
    result = fit_surge_ablation(*study)
    assert len(fake_lightgbm) == 2
    assert [call[1].data.shape for call in fake_lightgbm] == [(3, 17), (3, 25)]
    assert [call[1].feature_name for call in fake_lightgbm] == [
        list(MODEL_COLUMNS[:17]),
        list(MODEL_COLUMNS),
    ]
    for params, dataset, rounds in fake_lightgbm:
        assert params == PARAMETERS
        assert rounds == NUM_BOOST_ROUND
        np.testing.assert_allclose(dataset.weight, [0.75, 0.75, 1.5])
        np.testing.assert_allclose(dataset.label, [0.11, 0.12, 0.13])
    assert set(result.calibration["status"]) == {"calibrated"}
    assert result.calibration["training_dates"].tolist() == [["2023-01-02", "2023-01-09"]] * 2
    assert result.calibration["calibration_resolved_top5"].eq(1).all()
    assert result.calibration["test_candidates"].eq(2).all()
    assert len(result.evaluation) == 8
    assert (
        result.evaluation.loc[
            result.evaluation["rank_group"].eq("Top1")
            & result.evaluation["policy"].eq("ungated_ranking"),
            "signals",
        ]
        .eq(1)
        .all()
    )
    assert result.evaluation["mean_net_return"].isna().all()
    np.testing.assert_allclose(result.calibration["calibration_delta"], [0.10, 0.10])
    for recipe in result.calibration["recipe"]:
        cal = result.predictions.loc[
            result.predictions["recipe"].eq(recipe) & result.predictions["split"].eq("calibration")
        ]
        assert cal["ts_code"].tolist() == [f"{code:06d}.SZ" for code in range(1, 7)]
        assert cal["rank"].tolist() == list(range(1, 7))
        assert cal.iloc[0]["ts_code"] == "000001.SZ"
        test = result.predictions.loc[
            result.predictions["recipe"].eq(recipe) & result.predictions["split"].eq("test")
        ]
        assert test["ts_code"].tolist() == ["000001.SZ", "000002.SZ"]
        assert test["positive_selected"].all()


def test_column_order_revision_and_label_boundaries(
    study: tuple[Path, Path, SurgeModelSplit, SurgeModelContract],
) -> None:
    features_csv, events_csv, split, contract = study
    features = pd.read_csv(features_csv)
    columns = list(features.columns)
    columns[-2:] = reversed(columns[-2:])
    features.loc[:, columns].to_csv(features_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="feature order"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    features.loc[:, list(features.columns)].to_csv(features_csv, index=False, compression="gzip")
    events = pd.read_csv(events_csv)
    events.loc[:, "calculation_revision"] = "literal"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="revisions differ"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[:, "calculation_revision"] = "calculation_revision"
    features.loc[:, "calculation_revision"] = "literal"
    features.to_csv(features_csv, index=False, compression="gzip")
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="feature artifact and model revisions differ"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    features.loc[:, "calculation_revision"] = "calculation_revision"
    features.to_csv(features_csv, index=False, compression="gzip")
    events.loc[0, "signal_date"] = "invalid-date"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="invalid date"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[0, "signal_date"] = "2023-01-02"
    events.loc[0, "exit_date"] = "2023-10-01"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="four-session label window"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[0, "exit_date"] = "2023-01-02"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="before its signal"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[0, "exit_date"] = "2023-01-04"
    events.loc[0, "exit_date"] = "2023-01-10"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="four-session label window"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[0, "exit_date"] = "2023-01-04"
    events.loc[4, "net_return"] = 0.0
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="unresolved surge event"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    events.loc[4, "net_return"] = np.nan
    events.loc[5, "exit_date"] = "2024-01-01"
    events.to_csv(events_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="four-session label window"):
        fit_surge_ablation(features_csv, events_csv, split, contract)


def test_empty_calibration_and_zero_candidates(
    study: tuple[Path, Path, SurgeModelSplit, SurgeModelContract],
    fake_lightgbm: list[tuple[dict[str, object], Any, int]],
) -> None:
    features_csv, events_csv, split, contract = study
    events = pd.read_csv(events_csv)
    events.loc[events["signal_date"].eq("2023-10-02"), "exit_status"] = "entry_unknown"
    events.loc[events["signal_date"].eq("2023-10-02"), "net_return"] = np.nan
    events.to_csv(events_csv, index=False, compression="gzip")
    result = fit_surge_ablation(features_csv, events_csv, split, contract)
    assert len(fake_lightgbm) == 2
    assert result.calibration["status"].eq("insufficient_evidence").all()
    assert result.calibration["calibration_delta"].isna().all()
    assert set(result.predictions["split"]) == {"calibration"}
    assert result.predictions["score"].isna().all()

    features = pd.read_csv(features_csv)
    features = features.loc[features["signal_date"].lt("2023-10-01")]
    features.to_csv(features_csv, index=False, compression="gzip")
    result = fit_surge_ablation(features_csv, events_csv, split, contract)
    assert len(fake_lightgbm) == 4
    assert result.predictions.empty
    assert result.calibration["calibration_candidates"].eq(0).all()


def test_test_policy_keeps_unresolved_in_frozen_rank_denominator(
    study: tuple[Path, Path, SurgeModelSplit, SurgeModelContract],
    fake_lightgbm: list[tuple[dict[str, object], Any, int]],
) -> None:
    features_csv, events_csv, split, contract = study
    events = pd.read_csv(events_csv)
    events.loc[
        events["signal_date"].eq("2023-10-02") & events["ts_code"].eq("000002.SZ"), "net_return"
    ] = 0.015
    events = pd.concat(
        [
            events,
            pd.DataFrame(
                [
                    {
                        "signal_date": "2024-01-02",
                        "ts_code": "000001.SZ",
                        "calculation_revision": "calculation_revision",
                        "cost_scenario": "25bp",
                        "exit_date": "2024-01-04",
                        "exit_status": "resolved_proxy",
                        "net_return": 0.02,
                    },
                    {
                        "signal_date": "2024-01-02",
                        "ts_code": "000002.SZ",
                        "calculation_revision": "calculation_revision",
                        "cost_scenario": "25bp",
                        "exit_date": None,
                        "exit_status": "entry_unknown",
                        "net_return": None,
                    },
                ]
            ),
        ],
        ignore_index=True,
    )
    events.to_csv(events_csv, index=False, compression="gzip")
    result = fit_surge_ablation(features_csv, events_csv, split, contract)
    top5 = result.evaluation.loc[
        result.evaluation["recipe"].eq("own_and_market")
        & result.evaluation["rank_group"].eq("Top5")
    ].set_index("policy")
    assert top5.loc["ungated_ranking", "signals"] == 2
    assert top5.loc["ungated_ranking", "unresolved_count"] == 1
    assert top5.loc["calibrated_positive", "signals"] == 1
    assert top5.loc["calibrated_positive", "mean_net_return"] == pytest.approx(0.02)


def test_empty_training_and_duplicate_keys(
    study: tuple[Path, Path, SurgeModelSplit, SurgeModelContract],
    fake_lightgbm: list[tuple[dict[str, object], Any, int]],
) -> None:
    features_csv, events_csv, split, contract = study
    features = pd.read_csv(features_csv)
    pd.concat([features, features.iloc[[0]]]).to_csv(features_csv, index=False, compression="gzip")
    with pytest.raises(ValueError, match="duplicate surge feature key"):
        fit_surge_ablation(features_csv, events_csv, split, contract)
    features.loc[features["signal_date"].ge("2023-10-01")].to_csv(
        features_csv, index=False, compression="gzip"
    )
    result = fit_surge_ablation(features_csv, events_csv, split, contract)
    assert not fake_lightgbm
    assert result.predictions.empty
    assert result.calibration["training_rows"].eq(0).all()
    assert result.calibration["status"].eq("insufficient_evidence").all()


def test_native_lightgbm_api_smoke() -> None:
    matrix = np.arange(32, dtype=np.float32).reshape(16, 2)
    dataset = lgb.Dataset(matrix, label=np.sin(matrix[:, 0]), feature_name=["x", "y"])
    model = lgb.train({"objective": "regression", "verbosity": -1, "num_threads": 1}, dataset, 2)
    assert np.isfinite(model.predict(matrix)).all()
