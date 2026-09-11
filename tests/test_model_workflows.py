"""Offline acceptance tests for the fixed model stage."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from typing import cast

import lightgbm
import numpy as np
import numpy.typing as npt
import pandas as pd
import pytest

import mystery_quant.model.workflow as model_workflow
from mystery_quant.config import Settings
from mystery_quant.dataset.artifacts import (
    ArtifactValidationError,
    DatasetArtifactPaths,
    DatasetArtifactStore,
    build_dataset_state,
    frame_fingerprint,
    write_frame,
    write_json,
)
from mystery_quant.model.artifacts import ModelArtifactError, ModelArtifactPaths, ModelArtifactStore
from mystery_quant.model.backend import (
    LightGBMBackend,
    ModelCacheResult,
    RankingBackendError,
    RankingModel,
    RankingTrainingResult,
    _train_model,
)
from mystery_quant.model.contract import (
    BASELINE_RECIPE,
    DEFAULT_RECIPE,
    EARLY_STOPPING_ROUNDS,
    MODEL_PARAMETERS,
    NUM_BOOST_ROUND,
    TRAINING_LOG_PERIOD,
    VALIDATION_DAYS,
    ModelRecipe,
    parameter_fingerprint,
    recipe_from_metadata,
    registered_recipes,
    stage_one_recipes,
    stage_two_recipes,
)
from mystery_quant.model.data import (
    ModelDataError,
    PreparedModelData,
    TemporalFold,
    prepare_model_data,
    prepare_temporal_folds,
)
from mystery_quant.model.evaluation import (
    evaluate_rankings,
    paired_bootstrap_lower_bound,
    stable_top,
)
from mystery_quant.model.optimization import (
    OptimizationOutcome,
    OptimizationTrial,
    _assess_recipes,
    _select_recipe,
)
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

    def train(
        self,
        prepared: PreparedModelData,
        recipe: object = None,
        *,
        show_progress: bool = True,
        cache: ModelCacheResult | None = None,
    ) -> RankingTrainingResult:
        del recipe, show_progress, cache
        self.train_calls += 1
        self.prepared = prepared
        if self.fail_training:
            raise RuntimeError("synthetic training failure")
        return RankingTrainingResult(
            FakeModel(),
            17,
            {"validation": {"ndcg@50": (0.1, 0.2)}},
            tuple({"feature": name, "gain": 1.0, "split": 1} for name in FEATURE_COLUMNS),
        )

    def prepare_cache(
        self,
        dataset_paths: DatasetArtifactPaths,
        state: object,
        cache_root: Path,
        *,
        progress_callback: object = None,
        retain_datasets: bool = True,
    ) -> ModelCacheResult:
        del progress_callback, retain_datasets
        prepared = prepare_model_data(dataset_paths, dict(state), cache_root)
        return ModelCacheResult(
            "built",
            str(dict(state)["dataset_fingerprint"]),
            prepared.cache_format_revision,
            sum(prepared.train_groups),
            sum(prepared.validation_groups),
            prepared.train_path,
            prepared.validation_path,
            prepared.validation_rows_path,
            prepared.train_path.stat().st_size,
            prepared.validation_path.stat().st_size,
            prepared.validation_rows_path.stat().st_size,
            0.0,
            prepared,
        )

    def prepare_folds(
        self,
        history_path: Path,
        folds: tuple[TemporalFold, ...],
        cache_root: Path,
        dataset_fingerprint: str,
        schema_fingerprint: str,
        *,
        progress_callback: object = None,
    ) -> tuple[TemporalFold, ...]:
        del history_path, cache_root, dataset_fingerprint, schema_fingerprint
        del progress_callback
        return folds

    def load(self, path: Path) -> RankingModel:
        if not path.is_file():
            raise OSError("missing fake model")
        return FakeModel()


class FakeOptimizationSession:
    """Return one deterministic outer candidate without real LightGBM work."""

    def prepare_fold(self, fold: TemporalFold, *, stage: str) -> int:
        del fold, stage
        return 0

    def train_active_fold(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        del recipe, show_progress
        return RankingTrainingResult(FakeModel(), 23, {}, ())

    def release_fold(self) -> None:
        return None

    def train_outer(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        del recipe, show_progress
        return RankingTrainingResult(FakeModel(), 23, {}, ())


class FakeOptimizationBackend(FakeBackend):
    """Expose the optimization session expected by the trainer."""

    def tuning_session(
        self,
        prepared: PreparedModelData,
        *,
        cache: ModelCacheResult | None = None,
    ) -> FakeOptimizationSession:
        del prepared, cache
        return FakeOptimizationSession()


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
    history_offset: float = 0.0,
    partial_date_index: int | None = None,
) -> DatasetArtifactPaths:
    paths = DatasetArtifactPaths(tmp_path / "datasets" / "limit_up")
    paths.root.mkdir(parents=True, exist_ok=True)
    dates = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(days))
    history_records: list[dict[str, object]] = []
    for day_index, signal_date in enumerate(dates):
        date_rows = rows_per_day - 1 if day_index == partial_date_index else rows_per_day
        for code_index in range(date_rows):
            record: dict[str, object] = {
                "signal_date": signal_date,
                "ts_code": f"{600000 + code_index:06d}.SH",
                **{
                    name: float(day_index + code_index) + history_offset for name in FEATURE_COLUMNS
                },
                "target_normalized_close_gain": float(code_index) / 10,
                "target_open_eligible": code_index % 2 == 0,
                "target_close_sealed": code_index == 0,
                "target_effective_limit_up": code_index == 0,
                "target_one_price_limit_up": False,
                "target_relevance": 3 if code_index == 0 else code_index % 3,
            }
            record.update(
                {
                    "is_main_board": 1.0,
                    "is_chinext": 0.0,
                    "is_star_market": 0.0,
                    "is_close_sealed_1d": float(code_index == 0),
                    "is_one_price_limit_up_1d": 0.0,
                }
            )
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
            "eligible_rows": (
                rows_per_day
                if partial_date_index is not None and signal_date == dates[partial_date_index]
                else len(group.index)
            ),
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

    assert MODEL_PARAMETERS["objective"] == "lambdarank"
    assert MODEL_PARAMETERS["metric"] == "ndcg"
    assert MODEL_PARAMETERS["label_gain"] == [0, 1, 3, 15]
    assert MODEL_PARAMETERS["eval_at"] == [50, 10]
    assert MODEL_PARAMETERS["lambdarank_truncation_level"] == 53
    feature_contri = MODEL_PARAMETERS["feature_contri"]
    assert isinstance(feature_contri, list)
    assert len(feature_contri) == len(FEATURE_COLUMNS)
    assert feature_contri[FEATURE_COLUMNS.index("is_one_price_limit_up_1d")] == 0.0
    assert NUM_BOOST_ROUND == 1500
    assert EARLY_STOPPING_ROUNDS == 100
    assert VALIDATION_DAYS == 60
    assert len(prepared.training_dates) == 2
    assert len(prepared.validation_dates) == 60
    assert prepared.validation_dates == tuple(sorted(prepared.validation_dates))
    assert prepared.train_groups == (3, 3)
    assert prepared.validation_groups == (3,) * 60


def test_temporal_optimization_folds_are_expanding_without_leakage(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, days=241)
    state = json.loads(paths.state.read_text(encoding="utf-8"))
    prepared = prepare_model_data(paths, state, tmp_path / "cache")

    folds = prepare_temporal_folds(paths, prepared)

    assert len(prepared.training_dates) == 181
    assert [len(fold.training_dates) for fold in folds] == [1, 61, 121]
    assert [len(fold.validation_dates) for fold in folds] == [60, 60, 60]
    assert (
        tuple(date for fold in folds for date in fold.validation_dates)
        == (prepared.training_dates[-180:])
    )
    for fold in folds:
        assert max(fold.training_dates) < min(fold.validation_dates)
        assert fold.validation_rows_path.is_file()


def test_twelve_registered_recipes_expand_from_stage_one_winner() -> None:
    stage_one = stage_one_recipes()
    stage_two = stage_two_recipes(stage_one[1])

    assert len(stage_one) == 2
    assert len(stage_two) == 10
    assert len({recipe.recipe_id for recipe in (*stage_one, *stage_two)}) == 12
    assert "feature_contri" in stage_one[0].parameters
    assert "feature_contri" not in stage_one[1].parameters
    assert {recipe.parameters["num_leaves"] for recipe in stage_two[:6]} == {24, 32, 64}
    assert {stage_two[6].date_weight_half_life, stage_two[7].date_weight_half_life} == {
        126,
        504,
    }
    assert stage_two[9].num_boost_round == 2500
    assert stage_two[9].early_stopping_rounds == 150
    assert len(registered_recipes()) == 22


def test_training_requires_at_least_sixty_one_usable_dates(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, days=60)
    state = json.loads(paths.state.read_text(encoding="utf-8"))

    with pytest.raises(ModelDataError, match="61"):
        prepare_model_data(paths, state, tmp_path / "cache")


def test_partial_label_date_is_included_with_its_smaller_group(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, days=63, partial_date_index=2)
    state = json.loads(paths.state.read_text(encoding="utf-8"))
    partial_date = date(2024, 1, 4).isoformat()

    prepared = prepare_model_data(paths, state, tmp_path / "cache")

    assert partial_date in {value.isoformat() for value in prepared.training_dates}
    assert prepared.train_groups == (3, 3, 2)
    assert len(prepared.validation_dates) == VALIDATION_DAYS


def test_revision_three_dataset_state_is_incompatible(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    state = json.loads(paths.state.read_text(encoding="utf-8"))
    state["contract_revision"] = 3
    write_json(paths.state, state)

    with pytest.raises(ArtifactValidationError, match="contract revision"):
        DatasetArtifactStore(paths).validate()


def test_revision_three_model_schema_is_incompatible_with_revision_four(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    backend = FakeBackend()
    trained = LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train()
    metadata = json.loads(trained.metadata_path.read_text(encoding="utf-8"))
    metadata["dataset_schema_fingerprint"] = "revision-two-schema"
    write_json(trained.metadata_path, metadata)
    current_path = ModelArtifactPaths(tmp_path / "models" / "limit_up").current
    current = json.loads(current_path.read_text(encoding="utf-8"))
    current["dataset_schema_fingerprint"] = "revision-two-schema"
    write_json(current_path, current)

    with pytest.raises(ModelWorkflowError, match="dataset_schema_fingerprint"):
        LimitUpModelPredictor(settings, backend=backend, dataset_paths=paths).predict()


def test_metrics_and_top_order_are_deterministic() -> None:
    frame = pd.DataFrame(
        {
            "signal_date": [date(2024, 1, 2)] * 3 + [date(2024, 1, 3)] * 3,
            "ts_code": ["000003.SZ", "000001.SZ", "000002.SZ"] * 2,
            "is_main_board": [1, 1, 1, 1, 1, 1],
            "is_chinext": [0, 0, 0, 0, 0, 0],
            "is_star_market": [0, 0, 0, 0, 0, 0],
            "is_close_sealed_1d": [0, 1, 0, 0, 0, 1],
            "is_one_price_limit_up_1d": [0, 0, 0, 0, 0, 1],
            "target_relevance": [0, 3, 2, 1, 0, 3],
            "target_effective_limit_up": ["False", "True", "False", "False", "False", "True"],
            "target_open_eligible": ["True", "True", "False", "False", "False", "True"],
            "target_close_sealed": ["False", "True", "False", "False", "False", "True"],
            "target_one_price_limit_up": ["False", "False", "False", "False", "False", "True"],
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
    assert model["ndcg_days"] == 2
    assert model["ndcg_candidates"] == 6
    assert model["ndcg_relevant_candidates"] == 4
    assert first["random_baseline"]["ndcg_candidates"] == 6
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
        "ineligible_sealed_top10_ratio",
        "growth_board_top50_recall",
        "signal_one_price_top10_ratio",
    }.issubset(model)
    tied = stable_top(frame.assign(score=0.0), 3)
    assert list(tied["ts_code"]) == ["000001.SZ", "000001.SZ", "000002.SZ"]


def test_paired_bootstrap_is_deterministic_and_requires_matching_dates() -> None:
    baseline = [{"signal_date": f"2024-01-{day:02d}", "metric": 0.1} for day in range(1, 11)]
    candidate = [{"signal_date": f"2024-01-{day:02d}", "metric": 0.2} for day in range(1, 11)]

    first = paired_bootstrap_lower_bound(candidate, baseline, "metric")
    second = paired_bootstrap_lower_bound(candidate, baseline, "metric")

    assert first == second == pytest.approx(0.1)
    with pytest.raises(ValueError, match="dates must match"):
        paired_bootstrap_lower_bound(candidate[:-1], baseline, "metric")


def test_recipe_selection_requires_two_fold_wins_and_positive_lower_bound(
    tmp_path: Path,
) -> None:
    baseline, candidate = stage_one_recipes()[:2]
    days = (date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 3))
    folds = tuple(
        TemporalFold(
            f"fold_{index}",
            0,
            1,
            1,
            2,
            (day - timedelta(days=1),),
            (day,),
            (1,),
            (1,),
            tmp_path / f"fold_{index}.csv",
        )
        for index, day in enumerate(days, start=1)
    )
    baseline_values = (0.1, 0.1, 0.1)
    candidate_values = (0.2, 0.2, 0.09)
    trials: list[OptimizationTrial] = []
    for recipe, values in (
        (baseline, baseline_values),
        (candidate, candidate_values),
    ):
        for fold, value in zip(folds, values, strict=True):
            metrics = {
                "opening_gate_precision_at_10": value,
                "precision_at_10": value,
                "top50_recall": value,
                "ndcg_at_50": value,
                "ineligible_sealed_top10_ratio": 0.1,
                "growth_board_top50_recall": 0.1,
            }
            trials.append(
                OptimizationTrial(
                    recipe.recipe_id,
                    fold.fold_id,
                    1,
                    0.1,
                    {
                        "model": metrics,
                        "daily": [{"signal_date": str(fold.validation_dates[0]), **metrics}],
                    },
                    {},
                )
            )

    assessments = _assess_recipes(
        (baseline, candidate),
        trials,
        baseline,
        folds,
    )

    assert assessments[1].fold_wins == 2
    assert assessments[1].bootstrap_lower_bound > 0.0
    assert assessments[1].is_eligible is True
    assert _select_recipe(assessments, baseline) == candidate

    for metric, value in (
        ("ineligible_sealed_top10_ratio", 0.11),
        ("growth_board_top50_recall", 0.09),
    ):
        guarded_trials = []
        for trial in trials:
            if trial.recipe_id != candidate.recipe_id:
                guarded_trials.append(trial)
                continue
            model = {**trial.report["model"], metric: value}
            daily = [{**item, metric: value} for item in trial.report["daily"]]
            guarded_trials.append(replace(trial, report={"model": model, "daily": daily}))

        guarded = _assess_recipes((baseline, candidate), guarded_trials, baseline, folds)

        assert guarded[1].is_eligible is False
        assert _select_recipe(guarded, baseline) == baseline


def test_training_installs_immutable_run_and_skips_same_fingerprints(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    backend = FakeBackend()
    progress: list[str] = []
    trainer = LimitUpModelTrainer(
        _settings(tmp_path),
        backend=backend,
        dataset_paths=paths,
        progress_callback=progress.append,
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
    assert {
        "model",
        "random_baseline",
        "exact_random_baseline",
        "confidence_intervals",
        "daily",
        "label_distribution",
        "feature_importance",
    }.issubset(report)
    history = json.loads(
        (first.model_path.parent / "training_history.json").read_text(encoding="utf-8")
    )
    assert history == {
        "best_iteration": 17,
        "evaluation": {"validation": {"ndcg@50": [0.1, 0.2]}},
        "log_period": 25,
    }
    assert len(progress) == 1
    assert "model-train dataset=" in progress[0]
    assert first.recipe_id == DEFAULT_RECIPE.recipe_id == "target_aligned_label_only"
    assert "recipe_id=target_aligned_label_only" in progress[0]
    assert "training_rows=6 validation_rows=180" in progress[0]
    assert len(list(first.model_path.parents[1].iterdir())) == 1


def test_model_metadata_without_recipe_is_rejected() -> None:
    metadata = {
        "parameters": MODEL_PARAMETERS,
        "parameter_fingerprint": parameter_fingerprint(),
    }

    with pytest.raises(ValueError, match="recipe metadata is missing"):
        recipe_from_metadata(metadata)


def test_unregistered_recipe_is_rejected_even_with_a_matching_fingerprint() -> None:
    recipe = ModelRecipe("unregistered", MODEL_PARAMETERS)
    metadata = {
        "parameters": MODEL_PARAMETERS,
        "recipe": recipe.as_dict(),
        "parameter_fingerprint": parameter_fingerprint(recipe),
    }

    with pytest.raises(ValueError, match="not registered"):
        recipe_from_metadata(metadata)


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


def test_training_failure_preserves_old_current_model(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    first = LimitUpModelTrainer(settings, backend=FakeBackend(), dataset_paths=paths).train()
    _write_dataset(tmp_path, days=63)
    current_path = ModelArtifactPaths(tmp_path / "models" / "limit_up").current
    old_pointer = current_path.read_bytes()

    with pytest.raises(RuntimeError, match="synthetic training failure"):
        LimitUpModelTrainer(
            settings,
            backend=FakeBackend(fail_training=True),
            dataset_paths=paths,
        ).train()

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


def test_prediction_accepts_a_model_when_only_later_dates_are_appended(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    backend = FakeBackend()
    trained = LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train()
    _write_dataset(tmp_path, days=63)

    result = LimitUpModelPredictor(settings, backend=backend, dataset_paths=paths).predict()

    assert result.run_id == trained.run_id


def test_prediction_rejects_a_model_when_historical_content_changes(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    backend = FakeBackend()
    LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train()
    _write_dataset(tmp_path, days=63, history_offset=1.0)

    with pytest.raises(ModelWorkflowError, match="dataset_fingerprint"):
        LimitUpModelPredictor(settings, backend=backend, dataset_paths=paths).predict()


def test_prediction_rejects_a_model_when_history_is_rolled_back(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path, days=63)
    settings = _settings(tmp_path)
    backend = FakeBackend()
    LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train()
    _write_dataset(tmp_path, days=62)

    with pytest.raises(ModelWorkflowError, match="dataset_fingerprint"):
        LimitUpModelPredictor(settings, backend=backend, dataset_paths=paths).predict()


@pytest.mark.parametrize(
    ("field", "value"),
    (("model_contract_revision", 99), ("features", [])),
)
def test_current_model_load_rejects_invalid_metadata_contract(
    tmp_path: Path, field: str, value: object
) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    trained = LimitUpModelTrainer(settings, backend=FakeBackend(), dataset_paths=paths).train()
    metadata = json.loads(trained.metadata_path.read_text(encoding="utf-8"))
    metadata[field] = value
    write_json(trained.metadata_path, metadata)

    with pytest.raises(ModelArtifactError, match="model"):
        ModelArtifactStore(ModelArtifactPaths(tmp_path / "models" / "limit_up")).load_current()


def test_current_model_load_rejects_invalid_validation_json(tmp_path: Path) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    trained = LimitUpModelTrainer(settings, backend=FakeBackend(), dataset_paths=paths).train()
    trained.validation_path.write_text("not-json", encoding="utf-8")

    with pytest.raises(ModelArtifactError, match="validation"):
        ModelArtifactStore(ModelArtifactPaths(tmp_path / "models" / "limit_up")).load_current()


def test_lightgbm_errors_are_normalized(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    prepared = PreparedModelData(
        tmp_path / "train.csv",
        tmp_path / "validation.csv",
        tmp_path / "validation_rows.csv",
        (1,),
        (1,),
        (date(2024, 1, 2),),
        (date(2024, 1, 3),),
    )

    def fail_dataset(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise lightgbm.basic.LightGBMError("synthetic backend failure")

    monkeypatch.setattr(lightgbm, "Dataset", fail_dataset)
    with pytest.raises(RankingBackendError, match="LightGBM training failed"):
        LightGBMBackend().train(prepared)

    def fail_booster(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise lightgbm.basic.LightGBMError("synthetic load failure")

    monkeypatch.setattr(lightgbm, "Booster", fail_booster)
    with pytest.raises(RankingBackendError, match="LightGBM model loading failed"):
        LightGBMBackend().load(tmp_path / "model.txt")


def test_training_callbacks_log_every_twenty_five_rounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed: dict[str, object] = {}

    class FakeDataset:
        def __init__(self) -> None:
            self.weight: object = None

        def construct(self) -> None:
            return None

        def get_group(self) -> npt.NDArray[np.int64]:
            return np.array([1], dtype="int64")

        def set_weight(self, value: object) -> None:
            self.weight = value

        def get_field(self, name: str) -> object:
            assert name == "weight"
            return self.weight

        def set_field(self, name: str, value: object) -> None:
            assert name == "weight"
            self.weight = value

    class FakeCallback:
        order = 10
        before_iteration = False

        def __call__(self, env: object) -> None:
            del env

    class FakeBooster:
        best_iteration = 7

        def current_iteration(self) -> int:
            return 7

        def feature_importance(self, *, importance_type: str) -> npt.NDArray[np.float64]:
            del importance_type
            return np.zeros(len(FEATURE_COLUMNS), dtype="float64")

        def feature_name(self) -> list[str]:
            return list(FEATURE_COLUMNS)

    def fake_early_stopping(
        rounds: int,
        *,
        verbose: bool,
        first_metric_only: bool,
    ) -> FakeCallback:
        observed["early_stopping"] = (rounds, verbose, first_metric_only)
        return FakeCallback()

    def fake_log_evaluation(*, period: int) -> FakeCallback:
        observed["log_period"] = period
        return FakeCallback()

    def fake_record_evaluation(history: object) -> FakeCallback:
        observed["history"] = history
        return FakeCallback()

    def fake_train(*args: object, **kwargs: object) -> FakeBooster:
        del args
        observed["parameters"] = kwargs
        return FakeBooster()

    monkeypatch.setattr(lightgbm, "early_stopping", fake_early_stopping)
    monkeypatch.setattr(lightgbm, "log_evaluation", fake_log_evaluation)
    monkeypatch.setattr(lightgbm, "record_evaluation", fake_record_evaluation)
    monkeypatch.setattr(lightgbm, "train", fake_train)

    result = _train_model(
        cast(lightgbm.Dataset, FakeDataset()),
        cast(lightgbm.Dataset, FakeDataset()),
        stage_one_recipes()[1],
        show_progress=True,
    )

    assert observed["log_period"] == TRAINING_LOG_PERIOD == 25
    assert observed["early_stopping"] == (100, True, True)
    assert observed["history"] == {}
    assert result.best_iteration == 7


def test_lightgbm_tuning_session_requires_prepared_strict_fold(
    tmp_path: Path,
) -> None:
    groups = (4,) * 8
    labels = np.tile(np.arange(4, dtype="int64"), 8)
    generator = np.random.default_rng(7)
    training = pd.DataFrame(
        generator.normal(size=(len(labels), len(FEATURE_COLUMNS))),
        columns=list(FEATURE_COLUMNS),
    )
    training.insert(0, "target_relevance", labels)
    validation = training.iloc[:8].copy()
    train_path = tmp_path / "train.csv"
    validation_path = tmp_path / "validation.csv"
    validation_rows_path = tmp_path / "validation_rows.csv"
    training.to_csv(train_path, header=False, index=False)
    validation.to_csv(validation_path, header=False, index=False)
    validation_rows_path.write_text("unused\n", encoding="utf-8")
    dates = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(8))
    prepared = PreparedModelData(
        train_path,
        validation_path,
        validation_rows_path,
        groups,
        (4, 4),
        dates,
        dates[:2],
    )
    fold = TemporalFold(
        "fold_1",
        0,
        4,
        4,
        6,
        dates[:4],
        dates[4:6],
        groups[:4],
        groups[4:6],
        validation_rows_path,
    )
    strict_train_path = tmp_path / "strict_train.csv"
    strict_validation_path = tmp_path / "strict_validation.csv"
    training.iloc[:16].to_csv(strict_train_path, header=False, index=False)
    training.iloc[16:24].to_csv(strict_validation_path, header=False, index=False)
    strict_prepared = PreparedModelData(
        strict_train_path,
        strict_validation_path,
        validation_rows_path,
        groups[:4],
        groups[4:6],
        dates[:4],
        dates[4:6],
    )
    fold = replace(fold, prepared=strict_prepared)
    backend = LightGBMBackend()
    session = backend.tuning_session(prepared)
    aligned = replace(
        stage_one_recipes()[1],
        num_boost_round=2,
        early_stopping_rounds=1,
    )
    query_bagging = replace(
        stage_two_recipes(stage_one_recipes()[1])[8],
        num_boost_round=2,
        early_stopping_rounds=1,
    )
    baseline = replace(
        BASELINE_RECIPE,
        num_boost_round=2,
        early_stopping_rounds=1,
    )

    aligned_result = session.train_fold(fold, aligned, show_progress=False)
    query_result = session.train_fold(fold, query_bagging, show_progress=False)
    baseline_result = session.train_fold(fold, baseline, show_progress=False)

    assert tuple(aligned_result.evaluation_history["validation"]) == (
        "ndcg@50",
        "ndcg@10",
    )
    assert tuple(query_result.evaluation_history["validation"]) == (
        "ndcg@50",
        "ndcg@10",
    )
    assert tuple(baseline_result.evaluation_history["validation"]) == (
        "ndcg@50",
        "ndcg@10",
    )
    assert len(aligned_result.feature_importance) == len(FEATURE_COLUMNS)
    baseline_importance = {
        str(item["feature"]): item for item in baseline_result.feature_importance
    }
    assert baseline_importance["is_one_price_limit_up_1d"]["gain"] == 0.0
    assert baseline_importance["is_one_price_limit_up_1d"]["split"] == 0


def _promotion_report(
    opening_gate: float,
    *,
    precision_at_10: float = 0.1,
    top50_recall: float = 0.1,
    ndcg_at_50: float = 0.2,
    ineligible_sealed_top10_ratio: float = 0.1,
    growth_board_top50_recall: float = 0.1,
) -> dict[str, object]:
    return {
        "model": {
            "opening_gate_precision_at_10": opening_gate,
            "precision_at_10": precision_at_10,
            "top50_recall": top50_recall,
            "ndcg_at_50": ndcg_at_50,
            "ineligible_sealed_top10_ratio": ineligible_sealed_top10_ratio,
            "growth_board_top50_recall": growth_board_top50_recall,
        },
        "daily": [
            {
                "signal_date": f"2024-01-{day:02d}",
                "opening_gate_precision_at_10": opening_gate,
                "ineligible_sealed_top10_ratio": ineligible_sealed_top10_ratio,
                "growth_board_top50_recall": growth_board_top50_recall,
            }
            for day in range(1, 11)
        ],
    }


@pytest.mark.parametrize(
    ("candidate_report", "expected_mode", "pointer_changes"),
    (
        (_promotion_report(0.2), "optimized_promoted", True),
        (
            _promotion_report(0.2, precision_at_10=0.08),
            "optimized_rejected",
            False,
        ),
        (
            _promotion_report(0.2, ineligible_sealed_top10_ratio=0.11),
            "optimized_rejected",
            False,
        ),
        (
            _promotion_report(0.2, growth_board_top50_recall=0.09),
            "optimized_rejected",
            False,
        ),
    ),
)
def test_optimization_atomically_promotes_or_preserves_current_pointer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    candidate_report: dict[str, object],
    expected_mode: str,
    pointer_changes: bool,
) -> None:
    paths = _write_dataset(tmp_path)
    settings = _settings(tmp_path)
    backend = FakeOptimizationBackend()
    first = LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train()
    current_path = ModelArtifactPaths(tmp_path / "models" / "limit_up").current
    old_pointer = current_path.read_bytes()
    selected = stage_one_recipes()[1]
    outcome = OptimizationOutcome(
        BASELINE_RECIPE,
        selected,
        selected,
        (),
        (),
    )
    current_report = _promotion_report(0.1)
    monkeypatch.setattr(model_workflow, "prepare_temporal_folds", lambda *args: ())
    monkeypatch.setattr(
        model_workflow.TemporalModelOptimizer,
        "run",
        lambda self: outcome,
    )
    monkeypatch.setattr(
        model_workflow.LimitUpModelTrainer,
        "_evaluate_current",
        lambda self, current, prepared: current_report,
    )
    monkeypatch.setattr(
        model_workflow,
        "_validation_report",
        lambda trained, validation_rows: candidate_report,
    )

    result = LimitUpModelTrainer(settings, backend=backend, dataset_paths=paths).train(
        optimize=True
    )

    assert result.mode == expected_mode
    assert result.run_id != first.run_id
    assert result.model_path.is_file()
    assert result.optimization_report_path is not None
    assert result.optimization_report_path.is_file()
    report = json.loads(result.optimization_report_path.read_text(encoding="utf-8"))
    assert report["promotion"]["accepted"] is pointer_changes
    assert report["outer"]["candidate_run_id"] == result.run_id
    pointer = json.loads(current_path.read_text(encoding="utf-8"))
    if pointer_changes:
        assert pointer["run_id"] == result.run_id
    else:
        assert current_path.read_bytes() == old_pointer
        assert pointer["run_id"] == first.run_id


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
