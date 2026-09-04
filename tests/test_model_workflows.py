"""Offline acceptance tests for the fixed model stage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.dataset.artifacts import (
    DatasetArtifactPaths,
    build_dataset_state,
    frame_fingerprint,
    write_frame,
    write_json,
)
from mystery_quant.model.artifacts import ModelArtifactPaths
from mystery_quant.model.backend import RankingModel
from mystery_quant.model.contract import (
    EARLY_STOPPING_ROUNDS,
    MODEL_PARAMETERS,
    NUM_BOOST_ROUND,
    VALIDATION_DAYS,
)
from mystery_quant.model.data import ModelDataError, PreparedModelData, prepare_model_data
from mystery_quant.model.evaluation import evaluate_rankings, stable_top
from mystery_quant.model.workflow import (
    DailyModelWorkflow,
    LimitUpModelPredictor,
    LimitUpModelTrainer,
    ModelWorkflowError,
)
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    FEATURE_COLUMNS,
    HISTORY_COLUMNS,
)


class FakeModel:
    """Deterministic file-persistable score model for workflow tests."""

    def predict(self, frame: pd.DataFrame) -> npt.NDArray[np.float64]:
        return np.zeros(len(frame.index), dtype="float64")

    def save_model(self, path: str) -> None:
        Path(path).write_text("fake model\n", encoding="utf-8")


class FakeBackend:
    """Capture prepared ranking groups without importing supplier data."""

    def __init__(self, *, fail_training: bool = False) -> None:
        self.fail_training = fail_training
        self.train_calls = 0
        self.prepared: PreparedModelData | None = None

    @property
    def version(self) -> str:
        return "fake-1"

    def train(self, prepared: PreparedModelData) -> tuple[RankingModel, int]:
        self.train_calls += 1
        self.prepared = prepared
        if self.fail_training:
            raise RuntimeError("synthetic training failure")
        return FakeModel(), 17

    def load(self, path: Path) -> RankingModel:
        if not path.is_file():
            raise OSError("missing fake model")
        return FakeModel()


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        dataset_output_dir=tmp_path / "datasets",
        model_output_dir=tmp_path / "models",
        prediction_output_dir=tmp_path / "predictions",
    )


def _write_dataset(
    tmp_path: Path,
    *,
    days: int = 62,
    rows_per_day: int = 3,
    daily_rows: int = 3,
) -> DatasetArtifactPaths:
    paths = DatasetArtifactPaths(tmp_path / "datasets" / "limit_up")
    paths.root.mkdir(parents=True, exist_ok=True)
    dates = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(days))
    history_records: list[dict[str, object]] = []
    for day_index, signal_date in enumerate(dates):
        for code_index in range(rows_per_day):
            record: dict[str, object] = {
                "signal_date": signal_date,
                "ts_code": f"{600000 + code_index:06d}.SH",
                **{name: float(day_index + code_index) for name in FEATURE_COLUMNS},
                "target_normalized_close_gain": float(code_index) / 10,
                "target_open_eligible": code_index % 2 == 0,
                "target_close_sealed": code_index == 0,
                "target_effective_limit_up": code_index == 0,
                "target_relevance": 4 if code_index == 0 else code_index % 4,
            }
            history_records.append(record)
    history = pd.DataFrame(history_records).reindex(columns=list(HISTORY_COLUMNS))
    daily_date = dates[-1]
    daily_records = []
    for code_index in range(daily_rows):
        daily_records.append(
            {
                "signal_date": daily_date,
                "ts_code": f"{600000 + code_index:06d}.SH",
                **{name: 1.0 for name in FEATURE_COLUMNS},
                "close": 10.0,
                "up_limit": 11.0,
                "down_limit": 9.0,
            }
        )
    daily = pd.DataFrame(daily_records).reindex(columns=list(DAILY_COLUMNS))
    write_frame(paths.history, history, HISTORY_COLUMNS)
    write_frame(paths.daily, daily, DAILY_COLUMNS)
    statistics = {}
    for signal_date, group in history.groupby("signal_date", sort=True):
        name = signal_date.isoformat()
        statistics[name] = {
            "eligible_rows": len(group.index),
            "complete_label_rows": len(group.index),
            "history_rows": len(group.index),
            "content_fingerprint": frame_fingerprint(group, HISTORY_COLUMNS),
        }
    state = build_dataset_state(
        paths.history,
        paths.daily,
        completed_signal_date=dates[-1],
        database_start_date=dates[0],
        database_end_date=dates[-1] + timedelta(days=1),
        processed_signal_dates=dates,
        date_statistics=statistics,
        source_partition_fingerprints={"daily": "a" * 64},
        history_rows=len(history.index),
        latest_history_date=dates[-1],
        mode="full",
    )
    write_json(paths.state, state)
    return paths


def test_fixed_recipe_and_latest_sixty_day_split(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    state = json.loads(paths.state.read_text(encoding="utf-8"))

    prepared = prepare_model_data(paths, state, tmp_path / "cache")

    assert MODEL_PARAMETERS == {
        "objective": "lambdarank",
        "metric": "ndcg",
        "label_gain": [0, 1, 3, 7, 15],
        "num_leaves": 40,
        "max_depth": 7,
        "min_data_in_leaf": 500,
        "learning_rate": 0.035,
        "lambda_l1": 0.2,
        "lambda_l2": 5.0,
        "feature_fraction": 0.8,
    }
    assert NUM_BOOST_ROUND == 1500
    assert EARLY_STOPPING_ROUNDS == 100
    assert VALIDATION_DAYS == 60
    assert len(prepared.training_dates) == 2
    assert len(prepared.validation_dates) == 60
    assert prepared.validation_dates == tuple(sorted(prepared.validation_dates))
    assert prepared.train_groups == (3, 3)
    assert prepared.validation_groups == (3,) * 60


def test_training_requires_at_least_sixty_one_complete_dates(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, days=60)
    state = json.loads(paths.state.read_text(encoding="utf-8"))

    with pytest.raises(ModelDataError, match="61"):
        prepare_model_data(paths, state, tmp_path / "cache")


def test_metrics_and_top_order_are_deterministic() -> None:
    frame = pd.DataFrame(
        {
            "signal_date": [date(2024, 1, 2)] * 3 + [date(2024, 1, 3)] * 3,
            "ts_code": ["000003.SZ", "000001.SZ", "000002.SZ"] * 2,
            "target_relevance": [0, 4, 2, 1, 0, 4],
            "target_effective_limit_up": ["False", "True", "False", "False", "False", "True"],
            "target_open_eligible": ["True", "True", "False", "False", "False", "True"],
            "target_close_sealed": ["False", "True", "False", "False", "False", "True"],
        }
    )
    scores = [0.0, 1.0, 0.5, 0.5, 0.0, 1.0]

    first = evaluate_rankings(frame, scores)
    second = evaluate_rankings(frame, scores)

    assert first == second
    model = first["model"]
    assert isinstance(model, dict)
    assert model["precision_at_1"] == 1.0
    assert model["top50_recall"] == 1.0
    assert model["top10_hit_day_ratio"] == 1.0
    assert model["opening_gate_precision_at_10"] == pytest.approx(0.75)
    assert {
        "trading_days",
        "precision_at_1",
        "precision_at_3",
        "precision_at_10",
        "top50_recall",
        "ndcg",
        "top10_hit_day_ratio",
        "opening_gate_precision_at_10",
        "opening_gate_zero_selection_day_ratio",
    }.issubset(model)
    tied = stable_top(frame.assign(score=0.0), 3)
    assert list(tied["ts_code"]) == ["000001.SZ", "000001.SZ", "000002.SZ"]


def test_training_installs_immutable_run_and_skips_same_fingerprints(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    backend = FakeBackend()
    trainer = LimitUpModelTrainer(
        _settings(tmp_path),
        backend=backend,
        dataset_paths=paths,
    )

    first = trainer.train()
    second = trainer.train()

    assert first.mode == "trained"
    assert second.mode == "skipped_unchanged"
    assert second.run_id == first.run_id
    assert backend.train_calls == 1
    assert first.model_path.read_text(encoding="utf-8") == "fake model\n"
    assert first.metadata_path.is_file()
    report = json.loads(first.validation_path.read_text(encoding="utf-8"))
    assert set(report) == {"model", "random_baseline", "random_seed"}
    assert len(list(first.model_path.parents[1].iterdir())) == 1


def test_pointer_failure_preserves_old_current_model(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    first = LimitUpModelTrainer(settings, backend=FakeBackend(), dataset_paths=paths).train()
    current_path = ModelArtifactPaths(tmp_path / "models" / "limit_up").current
    old_pointer = current_path.read_bytes()
    _write_dataset(tmp_path, days=63)
    trainer = LimitUpModelTrainer(settings, backend=FakeBackend(), dataset_paths=paths)

    def reject_pointer(payload: object) -> None:
        del payload
        raise OSError("synthetic pointer failure")

    trainer.store.update_current = reject_pointer  # type: ignore[method-assign]

    with pytest.raises(ModelWorkflowError):
        trainer.train()

    assert current_path.read_bytes() == old_pointer
    assert json.loads(current_path.read_text(encoding="utf-8"))["run_id"] == first.run_id


def test_prediction_writes_stable_top_fifty(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, daily_rows=55)
    settings = _settings(tmp_path)
    backend = FakeBackend()
    trained = LimitUpModelTrainer(
        settings,
        backend=backend,
        dataset_paths=paths,
    ).train()

    result = LimitUpModelPredictor(
        settings,
        backend=backend,
        dataset_paths=paths,
    ).predict()

    output = pd.read_csv(result.output_path)
    assert result.run_id == trained.run_id
    assert result.candidates == 50
    assert tuple(output.columns) == (
        "signal_date",
        "ts_code",
        "rank",
        "score",
        "close",
        "up_limit",
        "down_limit",
    )
    assert list(output["rank"]) == list(range(1, 51))
    assert list(output["ts_code"]) == sorted(output["ts_code"])


@dataclass
class StubTrainer:
    calls: int = 0

    def train(self) -> object:
        self.calls += 1
        return "trained"


@dataclass
class StubPredictor:
    calls: int = 0

    def predict(self) -> object:
        self.calls += 1
        return "predicted"


def test_calendar_routes_trading_day_only_to_prediction() -> None:
    trainer = StubTrainer()
    predictor = StubPredictor()
    workflow = DailyModelWorkflow(trainer, predictor, lambda value: value.weekday() < 5)  # type: ignore[arg-type]

    assert workflow.run(date(2024, 1, 2)) == "predicted"
    assert workflow.run(date(2024, 1, 6)) == "trained"
    assert trainer.calls == 1
    assert predictor.calls == 1
