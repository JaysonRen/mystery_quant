from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import lightgbm
import numpy as np
import pandas as pd
import pytest

import mystery_quant.model.backend as backend_module
import mystery_quant.model.optimization as optimization_module
import mystery_quant.model.workflow as workflow_module
from mystery_quant.dataset.artifacts import DatasetArtifactPaths, schema_fingerprint
from mystery_quant.model.backend import (
    LightGBMBackend,
    ModelCacheResult,
    RankingBackendError,
    RankingTrainingResult,
)
from mystery_quant.model.contract import (
    BASELINE_RECIPE,
    ModelRecipe,
    feature_contract_fingerprint,
    stage_one_recipes,
    stage_two_recipes,
)
from mystery_quant.model.data import (
    PreparedModelData,
    TemporalFold,
    prepare_model_data,
)
from mystery_quant.model.workflow import LimitUpModelTrainer
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, HISTORY_COLUMNS, LABEL_COLUMNS


def _cache_fixture(
    tmp_path: Path, *, days: int = 62
) -> tuple[DatasetArtifactPaths, dict[str, object]]:
    paths = DatasetArtifactPaths(tmp_path / "dataset")
    paths.root.mkdir(parents=True)
    dates = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(days))
    records: list[dict[str, object]] = []
    for day_index, signal_date in enumerate(dates):
        for code_index in range(2):
            features = {name: float(day_index + code_index) / 10.0 for name in FEATURE_COLUMNS}
            features.update(
                {
                    "is_main_board": 1.0,
                    "is_chinext": 0.0,
                    "is_star_market": 0.0,
                    "is_close_sealed_1d": float(code_index == 0),
                    "is_one_price_limit_up_1d": 0.0,
                }
            )
            records.append(
                {
                    "signal_date": signal_date,
                    "ts_code": f"{600000 + code_index:06d}.SH",
                    **features,
                    "target_normalized_close_gain": float(code_index) / 10.0,
                    "target_open_eligible": code_index == 0,
                    "target_close_sealed": code_index == 0,
                    "target_effective_limit_up": code_index == 0,
                    "target_one_price_limit_up": False,
                    "target_relevance": 3 if code_index == 0 else 1,
                }
            )
    pd.DataFrame(records).reindex(columns=list(HISTORY_COLUMNS)).to_csv(
        paths.history,
        index=False,
    )
    state = {
        "dataset_fingerprint": "d" * 64,
        "schema_fingerprint": schema_fingerprint(),
        "usable_label_dates": [value.isoformat() for value in dates],
    }
    return paths, state


def _read_metadata(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(value, dict)
    return value


def _legacy_cache(
    tmp_path: Path,
) -> tuple[DatasetArtifactPaths, dict[str, object], PreparedModelData, Path]:
    paths, state = _cache_fixture(tmp_path)
    cache_root = tmp_path / "cache"
    prepared = prepare_model_data(paths, state, cache_root)
    return paths, state, prepared, cache_root / str(state["dataset_fingerprint"])


def test_v1_text_cache_upgrades_to_v2_and_validates_metadata(tmp_path: Path) -> None:
    paths, state, legacy, cache_dir = _legacy_cache(tmp_path)
    backend = LightGBMBackend()

    result = backend.prepare_cache(paths, state, cache_dir.parent)

    assert result.mode == "upgraded"
    assert result.cache_format_revision == 2
    assert result.train_rows == sum(legacy.train_groups)
    assert result.validation_rows == sum(legacy.validation_groups)
    assert result.train_path == cache_dir / "train.bin"
    assert result.validation_path == cache_dir / "validation.bin"
    assert result.validation_rows_path == cache_dir / "validation_rows.csv"
    metadata = _read_metadata(cache_dir / "metadata.json")
    assert metadata["cache_format_revision"] == 2
    assert metadata["lightgbm_version"] == backend.version
    assert metadata["dataset_fingerprint"] == state["dataset_fingerprint"]
    assert metadata["schema_fingerprint"] == state["schema_fingerprint"]
    assert metadata["feature_contract_fingerprint"] == feature_contract_fingerprint()
    assert metadata["features"] == list(FEATURE_COLUMNS)
    assert metadata["train_groups"] == list(legacy.train_groups)
    assert metadata["validation_groups"] == list(legacy.validation_groups)
    files = metadata["files"]
    assert isinstance(files, dict)
    assert files["train"]["rows"] == result.train_rows
    assert files["validation"]["rows"] == result.validation_rows
    assert files["validation_rows"]["bytes"] == result.validation_rows_bytes


def test_v2_hot_cache_does_not_read_history_csv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, state = _cache_fixture(tmp_path)
    backend = LightGBMBackend()
    first = backend.prepare_cache(paths, state, tmp_path / "cache")
    metadata_bytes = first.prepared.train_path.parent.joinpath("metadata.json").read_bytes()
    train_bytes = first.train_path.read_bytes()

    def fail_csv(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise AssertionError("hot cache must not read history CSV")

    monkeypatch.setattr(backend_module.pd, "read_csv", fail_csv)
    second = backend.prepare_cache(paths, state, tmp_path / "cache")

    assert second.mode == "reused"
    assert second.train_path.read_bytes() == train_bytes
    assert (
        second.prepared.train_path.parent.joinpath("metadata.json").read_bytes() == metadata_bytes
    )


def test_first_binary_cache_deletes_text_using_installed_cache_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, state = _cache_fixture(tmp_path)
    backend = LightGBMBackend()
    monkeypatch.setattr(backend_module, "_should_remove_text", lambda source, binary: True)

    result = backend.prepare_cache(paths, state, tmp_path / "cache")

    cache_dir = result.prepared.train_path.parent
    assert result.mode == "built"
    assert not (cache_dir / "train.csv").exists()
    assert not (cache_dir / "validation.csv").exists()
    assert (cache_dir / "train.bin").is_file()
    assert (cache_dir / "validation.bin").is_file()


@pytest.mark.parametrize("failure", ("convert", "reload", "install"))
def test_cache_upgrade_failure_preserves_v1_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    paths, state, legacy, cache_dir = _legacy_cache(tmp_path)
    old_metadata = (cache_dir / "metadata.json").read_bytes()
    old_train = legacy.train_path.read_bytes()
    old_validation = legacy.validation_path.read_bytes()
    backend = LightGBMBackend()

    if failure == "convert":

        def fail_save_binary(self: object, filename: str) -> None:
            del self, filename
            raise lightgbm.basic.LightGBMError("synthetic conversion failure")

        monkeypatch.setattr(lightgbm.Dataset, "save_binary", fail_save_binary)
    elif failure == "reload":

        def fail_validation(*args: object, **kwargs: object) -> None:
            del args, kwargs
            raise RankingBackendError("synthetic reload validation failure")

        monkeypatch.setattr(backend_module, "_validate_dataset_pair", fail_validation)
    else:

        def fail_install(*args: object, **kwargs: object) -> None:
            del args, kwargs
            raise OSError("synthetic metadata install failure")

        monkeypatch.setattr(backend_module, "install_binary_cache", fail_install)

    with pytest.raises(RankingBackendError):
        backend.prepare_cache(paths, state, cache_dir.parent)

    assert (cache_dir / "metadata.json").read_bytes() == old_metadata
    assert legacy.train_path.read_bytes() == old_train
    assert legacy.validation_path.read_bytes() == old_validation
    assert not (cache_dir / "train.bin").exists()
    assert not (cache_dir / "validation.bin").exists()


@pytest.mark.parametrize(
    "field",
    ("lightgbm_version", "dataset_fingerprint", "schema_fingerprint", "features"),
)
def test_cache_fingerprint_or_feature_mismatch_is_not_reused(
    tmp_path: Path,
    field: str,
) -> None:
    paths, state = _cache_fixture(tmp_path)
    backend = LightGBMBackend()
    first = backend.prepare_cache(paths, state, tmp_path / "cache")
    metadata_path = first.prepared.train_path.parent / "metadata.json"
    metadata = _read_metadata(metadata_path)
    metadata[field] = ["wrong"] if field == "features" else "wrong"
    metadata_path.write_text(json.dumps(metadata) + "\n", encoding="utf-8")

    result = backend.prepare_cache(paths, state, tmp_path / "cache")

    assert result.mode != "reused"
    assert _read_metadata(metadata_path)["cache_format_revision"] == 2
    assert _read_metadata(metadata_path)[field] != metadata[field]


def test_text_and_binary_training_match_within_float_tolerance(tmp_path: Path) -> None:
    paths, state = _cache_fixture(tmp_path)
    text_prepared = prepare_model_data(paths, state, tmp_path / "text-cache")
    backend = LightGBMBackend()
    binary_cache = backend.prepare_cache(paths, state, tmp_path / "binary-cache")
    recipe = replace(BASELINE_RECIPE, num_boost_round=2, early_stopping_rounds=1)

    text_result = backend.train(text_prepared, recipe, show_progress=False)
    binary_result = backend.train(
        binary_cache.prepared,
        recipe,
        show_progress=False,
        cache=binary_cache,
    )
    validation = pd.read_csv(binary_cache.validation_rows_path)
    text_scores = text_result.model.predict(validation.loc[:, list(FEATURE_COLUMNS)])
    binary_scores = binary_result.model.predict(validation.loc[:, list(FEATURE_COLUMNS)])

    assert text_result.best_iteration == binary_result.best_iteration
    np.testing.assert_allclose(text_scores, binary_scores, rtol=1e-6, atol=1e-7)


class _RecordingModel:
    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return np.zeros(len(frame.index), dtype="float64")

    def save_model(self, path: str) -> None:
        Path(path).write_text("synthetic\n", encoding="utf-8")


class _RecordingSession:
    def __init__(self) -> None:
        self.active: str | None = None
        self.max_active = 0
        self.prepare_events: list[tuple[str, str]] = []
        self.trial_keys: list[tuple[str, str]] = []
        self.validation_releases = 0

    def prepare_fold(self, fold: TemporalFold, *, stage: str) -> int:
        assert self.active is None
        self.active = fold.fold_id
        self.max_active = max(self.max_active, 1)
        self.prepare_events.append((stage, fold.fold_id))
        return sum(fold.train_groups) + sum(fold.validation_groups)

    def train_active_fold(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        del show_progress
        assert self.active is not None
        self.trial_keys.append((recipe.recipe_id, self.active))
        return RankingTrainingResult(_RecordingModel(), 1, {}, ())

    def release_fold(self) -> None:
        if self.active is not None:
            self.validation_releases += 1
        self.active = None

    def train_outer(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        del recipe, show_progress
        return RankingTrainingResult(_RecordingModel(), 1, {}, ())


def _optimization_folds(tmp_path: Path) -> tuple[TemporalFold, ...]:
    frame = pd.DataFrame(
        {
            "signal_date": ["2024-01-03", "2024-01-03"],
            "ts_code": ["600000.SH", "600001.SH"],
            **{name: [0.0, 1.0] for name in FEATURE_COLUMNS},
            **{name: [0, 1] for name in LABEL_COLUMNS if name != "target_normalized_close_gain"},
            "target_normalized_close_gain": [0.0, 0.1],
        }
    )
    folds: list[TemporalFold] = []
    for index in range(3):
        path = tmp_path / f"fold_{index + 1}_validation_rows.csv"
        frame.to_csv(path, index=False)
        train_date = date(2024, 1, 1) + timedelta(days=index)
        validation_date = train_date + timedelta(days=1)
        folds.append(
            TemporalFold(
                f"fold_{index + 1}",
                0,
                1,
                1,
                2,
                (train_date,),
                (validation_date,),
                (2,),
                (2,),
                path,
            )
        )
    return tuple(folds)


def test_optimization_is_fold_first_with_one_validation_read_per_stage_fold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _RecordingSession()
    folds = _optimization_folds(tmp_path)
    validation_reads: list[Path] = []
    original_read_csv = optimization_module.pd.read_csv

    def read_csv(path: object, *args: object, **kwargs: object) -> pd.DataFrame:
        if str(path).endswith("_validation_rows.csv"):
            validation_reads.append(Path(str(path)))
        return original_read_csv(path, *args, **kwargs)

    def evaluation_report(
        frame: pd.DataFrame, scores: object, *, include_diagnostics: bool
    ) -> dict[str, object]:
        del frame, scores, include_diagnostics
        model = {
            "opening_gate_precision_at_10": 0.1,
            "precision_at_10": 0.1,
            "top50_recall": 0.1,
            "ndcg_at_50": 0.2,
            "ineligible_sealed_top10_ratio": 0.1,
            "growth_board_top50_recall": 0.1,
        }
        daily = {
            "signal_date": "2024-01-01",
            **model,
        }
        return {"model": model, "daily": [daily]}

    monkeypatch.setattr(optimization_module.pd, "read_csv", read_csv)
    monkeypatch.setattr(optimization_module, "evaluate_rankings", evaluation_report)
    outcome = optimization_module.TemporalModelOptimizer(
        session,
        folds,
        show_progress=False,
    ).run()

    assert len(outcome.trials) == 36
    assert len({(trial.recipe_id, trial.fold_id) for trial in outcome.trials}) == 36
    assert session.prepare_events == [
        *(("stage_one", f"fold_{index}") for index in range(1, 4)),
        *(("stage_two", f"fold_{index}") for index in range(1, 4)),
    ]
    assert [trial.fold_id for trial in outcome.trials[:6]] == [
        "fold_1",
        "fold_1",
        "fold_2",
        "fold_2",
        "fold_3",
        "fold_3",
    ]
    assert [trial.fold_id for trial in outcome.trials[6:]] == [
        fold_id for fold_id in ("fold_1", "fold_2", "fold_3") for _ in range(10)
    ]
    assert len(validation_reads) == 6
    assert session.max_active == 1
    assert session.active is None
    assert session.validation_releases == 6


def test_date_weights_are_replaced_and_none_clears_native_field() -> None:
    class RecordingDataset:
        def __init__(self) -> None:
            self.weights: list[object] = []
            self.fields: list[tuple[str, object]] = []

        def construct(self) -> None:
            return None

        def set_weight(self, value: object) -> None:
            self.weights.append(value)

        def set_field(self, name: str, value: object) -> None:
            self.fields.append((name, value))

    dataset = RecordingDataset()
    weighted = stage_two_recipes(stage_one_recipes()[0])[6]
    longer_weighted = stage_two_recipes(stage_one_recipes()[0])[7]
    backend_module._set_date_weights(dataset, (2, 2), weighted)  # type: ignore[arg-type]
    first = np.asarray(dataset.weights[-1])
    backend_module._set_date_weights(dataset, (2, 2), longer_weighted)  # type: ignore[arg-type]
    second = np.asarray(dataset.weights[-1])
    no_weights = replace(BASELINE_RECIPE, date_weight_half_life=None)
    backend_module._set_date_weights(dataset, (2, 2), no_weights)  # type: ignore[arg-type]

    assert not np.array_equal(first, second)
    assert dataset.weights[-1] is None
    assert dataset.fields[-1] == ("weight", None)


@pytest.mark.parametrize("half_life", (126, 252, 504))
def test_date_weights_match_native_lightgbm_field(
    half_life: int,
) -> None:
    groups = (1, 3, 2, 4, 1, 2, 3, 2)
    rows = sum(groups)
    dataset = lightgbm.Dataset(
        np.arange(rows, dtype="float64").reshape(-1, 1),
        label=np.arange(rows, dtype="float64"),
        free_raw_data=False,
        params={"feature_pre_filter": False, "num_threads": 2},
    )
    dataset.set_group(list(groups))
    recipe = replace(BASELINE_RECIPE, date_weight_half_life=half_life)

    backend_module._set_date_weights(dataset, groups, recipe)

    observed = np.asarray(dataset.get_field("weight"), dtype="float64")
    ages = np.arange(len(groups) - 1, -1, -1, dtype="float64")
    expected = np.repeat(np.power(0.5, ages / half_life), groups)
    np.testing.assert_allclose(observed, expected)
    for start, size in zip(np.cumsum((0, *groups[:-1])), groups, strict=True):
        np.testing.assert_allclose(observed[start : start + size], observed[start])
    assert observed[-1] == 1.0

    switched_half_life = 504 if half_life != 504 else 126
    backend_module._set_date_weights(
        dataset,
        groups,
        replace(BASELINE_RECIPE, date_weight_half_life=switched_half_life),
    )
    switched = np.asarray(dataset.get_field("weight"), dtype="float64")
    assert not np.array_equal(observed, switched)

    backend_module._set_date_weights(
        dataset, groups, replace(BASELINE_RECIPE, date_weight_half_life=None)
    )
    assert dataset.get_field("weight") is None


def test_prepare_cache_does_not_create_model_artifacts_or_change_current(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_path = tmp_path / "models" / "current.json"
    current_path.parent.mkdir(parents=True)
    current_path.write_text('{"run_id":"keep"}\n', encoding="utf-8")
    prepared = PreparedModelData(
        tmp_path / "train.bin",
        tmp_path / "validation.bin",
        tmp_path / "validation_rows.csv",
        (2,),
        (2,),
        (date(2024, 1, 1),),
        (date(2024, 1, 2),),
        2,
    )
    for path in (
        prepared.train_path,
        prepared.validation_path,
        prepared.validation_rows_path,
    ):
        path.write_bytes(b"cache")
    cache_result = ModelCacheResult(
        "reused",
        "d" * 64,
        2,
        2,
        2,
        prepared.train_path,
        prepared.validation_path,
        prepared.validation_rows_path,
        5,
        5,
        5,
        0.01,
        prepared,
    )

    class FakeBackend:
        version = "fake-1"

        def prepare_cache(self, *args: object, **kwargs: object) -> ModelCacheResult:
            del args, kwargs
            return cache_result

    monkeypatch.setattr(
        workflow_module.DatasetArtifactStore,
        "validate_fast",
        lambda self: SimpleNamespace(state={"dataset_fingerprint": "d" * 64}),
    )
    trainer = LimitUpModelTrainer(
        SimpleNamespace(),  # type: ignore[arg-type]
        backend=FakeBackend(),  # type: ignore[arg-type]
        dataset_paths=DatasetArtifactPaths(tmp_path / "dataset"),
        model_paths=tmp_path / "models",
    )

    result = trainer.prepare_cache(show_progress=False)

    assert result is cache_result
    assert current_path.read_text(encoding="utf-8") == '{"run_id":"keep"}\n'
    assert not (tmp_path / "models" / "runs").exists()
    assert not (tmp_path / "models" / "optimizations").exists()
