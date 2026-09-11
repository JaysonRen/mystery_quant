"""LightGBM boundary for fixed ranking training and prediction."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
import warnings
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, Protocol, cast

import lightgbm
import numpy as np
import numpy.typing as npt
import pandas as pd

from mystery_quant.dataset.artifacts import DatasetArtifactPaths
from mystery_quant.model.contract import (
    BASELINE_RECIPE,
    TRAINING_LOG_PERIOD,
    TRAINING_SEMANTICS_REVISION,
    ModelRecipe,
    feature_contract_fingerprint,
)
from mystery_quant.model.data import (
    CACHE_FORMAT_REVISION,
    ModelCacheResult,
    ModelDataSource,
    PreparedModelData,
    TemporalFold,
    install_binary_cache,
    install_cache_directory,
    prepare_model_data_source,
    prepare_model_date_split,
    write_v2_metadata,
)
from mystery_quant.model.evidence import file_sha256
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS


class RankingModel(Protocol):
    """Minimal trained-model interface used by artifact and prediction workflows."""

    def predict(self, frame: pd.DataFrame) -> npt.NDArray[np.float64]:
        """Return one score per input row."""

    def save_model(self, path: str) -> None:
        """Persist the model at ``path``."""


@dataclass(frozen=True)
class RankingTrainingResult:
    """Trained model plus reproducible diagnostics."""

    model: RankingModel
    best_iteration: int
    evaluation_history: Mapping[str, Mapping[str, tuple[float, ...]]]
    feature_importance: tuple[dict[str, object], ...]
    evidence: Mapping[str, object] = field(default_factory=dict)


class RankingBackend(Protocol):
    """Injectable model backend used by offline tests and production LightGBM."""

    @property
    def version(self) -> str:
        """Return the backend version recorded in model metadata."""

    def train(
        self,
        prepared: PreparedModelData,
        recipe: ModelRecipe = BASELINE_RECIPE,
        *,
        show_progress: bool = True,
        cache: ModelCacheResult | None = None,
    ) -> RankingTrainingResult:
        """Train one grouped ranking recipe."""

    def prepare_cache(
        self,
        dataset_paths: DatasetArtifactPaths,
        state: Mapping[str, object],
        cache_root: Path,
        *,
        progress_callback: Callable[[str], None] | None = None,
        retain_datasets: bool = True,
    ) -> ModelCacheResult:
        """Prepare or reuse the current dataset's binary cache."""

    def tuning_session(
        self,
        prepared: PreparedModelData,
        *,
        cache: ModelCacheResult | None = None,
    ) -> LightGBMTuningSession:
        """Create an optimization session over the prepared cache."""

    def prepare_folds(
        self,
        history_path: Path,
        folds: tuple[TemporalFold, ...],
        cache_root: Path,
        dataset_fingerprint: str,
        schema_fingerprint: str,
        *,
        progress_callback: Callable[[str], None] | None = None,
    ) -> tuple[TemporalFold, ...]:
        """Prepare independently binned training folds."""

    def load(self, path: Path) -> RankingModel:
        """Load a persisted model."""


class RankingBackendError(ValueError):
    """Raised when LightGBM cannot prepare, train, or load a ranking model."""


class _LightGBMCallback(Protocol):
    """Structural type for LightGBM callbacks with scheduling attributes."""

    order: int
    before_iteration: bool

    def __call__(self, env: lightgbm.callback.CallbackEnv) -> None:
        """Handle one callback environment."""


class _OrderedEvaluationCallback:
    """Present selected metrics to one callback in contract order."""

    def __init__(
        self,
        callback: _LightGBMCallback,
        metric_names: tuple[str, ...],
        *,
        include_only: bool,
    ) -> None:
        self.callback = callback
        self.metric_names = metric_names
        self.include_only = include_only
        self.order = callback.order
        self.before_iteration = callback.before_iteration

    def __call__(self, env: lightgbm.callback.CallbackEnv) -> None:
        """Temporarily reorder evaluation results without mutating other callbacks."""
        original = env.evaluation_result_list
        if original is None:
            self.callback(env)
            return
        ordered = [
            item for metric_name in self.metric_names for item in original if item[1] == metric_name
        ]
        if not self.include_only:
            ordered.extend(item for item in original if item not in ordered)
        if not ordered:
            raise RankingBackendError("required LightGBM evaluation metric is missing")
        env.evaluation_result_list = ordered
        try:
            self.callback(env)
        finally:
            env.evaluation_result_list = original


class LightGBMBackend:
    """Production backend that reads bounded file-backed model inputs."""

    @property
    def version(self) -> str:
        """Return the installed LightGBM version."""
        return str(lightgbm.__version__)

    def prepare_cache(
        self,
        dataset_paths: DatasetArtifactPaths,
        state: Mapping[str, object],
        cache_root: Path,
        *,
        progress_callback: Callable[[str], None] | None = None,
        retain_datasets: bool = True,
    ) -> ModelCacheResult:
        """Prepare, validate, install, and summarize the current binary cache."""
        started = time.monotonic()
        scan = (
            (lambda rows: progress_callback(f"model-cache-scan rows={rows}"))
            if progress_callback is not None
            else None
        )
        source = prepare_model_data_source(
            dataset_paths,
            state,
            cache_root,
            backend_version=self.version,
            progress_callback=scan,
        )
        try:
            if source.prepared.cache_format_revision == CACHE_FORMAT_REVISION:
                if not retain_datasets:
                    return _cache_result(
                        "reused",
                        source.prepared,
                        str(state["dataset_fingerprint"]),
                        time.monotonic() - started,
                        None,
                        None,
                    )
                try:
                    train_dataset, validation_dataset = _load_binary_pair(source.prepared)
                except (lightgbm.basic.LightGBMError, RankingBackendError, OSError, ValueError):
                    source = prepare_model_data_source(
                        dataset_paths,
                        state,
                        cache_root,
                        backend_version=self.version,
                        progress_callback=scan,
                        force_rebuild=True,
                    )
                else:
                    elapsed = time.monotonic() - started
                    result = _cache_result(
                        "reused",
                        source.prepared,
                        str(state["dataset_fingerprint"]),
                        elapsed,
                        train_dataset,
                        validation_dataset,
                    )
                    _emit_cache_ready(progress_callback, result)
                    return result

            if progress_callback is not None:
                progress_callback(
                    "model-cache-convert status=started "
                    f"train={source.prepared.train_path} "
                    f"validation={source.prepared.validation_path}"
                )
            result = self._convert_cache(source, state, started, progress_callback)
            if not retain_datasets:
                result = replace(result, train_dataset=None, validation_dataset=None)
            _emit_cache_ready(progress_callback, result)
            return result
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM cache preparation failed") from exc
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RankingBackendError("LightGBM cache preparation failed") from exc

    def prepare_folds(
        self,
        history_path: Path,
        folds: tuple[TemporalFold, ...],
        cache_root: Path,
        dataset_fingerprint: str,
        schema_fingerprint: str,
        *,
        progress_callback: Callable[[str], None] | None = None,
    ) -> tuple[TemporalFold, ...]:
        """Build or reuse strict fold binaries without loading the outer dataset."""
        result: list[TemporalFold] = []
        for fold in folds:
            prepared = _prepare_strict_fold(
                history_path,
                fold,
                cache_root,
                dataset_fingerprint,
                schema_fingerprint,
                progress_callback,
            )
            result.append(
                replace(
                    fold,
                    prepared=prepared,
                    validation_rows_path=prepared.validation_rows_path,
                )
            )
        return tuple(result)

    def _convert_cache(
        self,
        source: ModelDataSource,
        state: Mapping[str, object],
        started: float,
        progress_callback: Callable[[str], None] | None,
    ) -> ModelCacheResult:
        source_root = source.source_root
        staging_dir = (
            source_root
            if source.is_temporary
            else Path(tempfile.mkdtemp(prefix=".model-cache-convert-", dir=source.cache_dir.parent))
        )
        source_prepared = source.prepared
        converted_prepared = PreparedModelData(
            staging_dir / "train.bin",
            staging_dir / "validation.bin",
            staging_dir / "validation_rows.csv",
            source_prepared.train_groups,
            source_prepared.validation_groups,
            source_prepared.training_dates,
            source_prepared.validation_dates,
            CACHE_FORMAT_REVISION,
        )
        try:
            if not source.is_temporary:
                shutil.copy2(
                    source_prepared.validation_rows_path,
                    converted_prepared.validation_rows_path,
                )
            train_dataset, validation_dataset, train_labels, validation_labels = _convert_text_pair(
                source_prepared,
                converted_prepared,
                progress_callback,
            )
            check_train, check_validation = _load_binary_pair(converted_prepared)
            _validate_dataset_pair(
                check_train,
                check_validation,
                converted_prepared,
                (train_labels, validation_labels),
            )
            write_v2_metadata(
                staging_dir / "metadata.json",
                converted_prepared,
                dataset_fingerprint=_state_string(state, "dataset_fingerprint"),
                schema_fingerprint=_state_string(state, "schema_fingerprint"),
                feature_fingerprint=feature_contract_fingerprint(),
                backend_version=self.version,
            )
            remove_text = _should_remove_text(source_prepared, converted_prepared)
            text_paths = (
                tuple(
                    source.cache_dir / path.name
                    for path in (source_prepared.train_path, source_prepared.validation_path)
                )
                if source.is_temporary
                else (source_prepared.train_path, source_prepared.validation_path)
            )
            if source.is_temporary:
                install_root = source.cache_dir
                install_cache_directory(source_root, install_root)
            else:
                install_binary_cache(source.cache_dir, staging_dir)
            if remove_text:
                for path in text_paths:
                    # Keep the text source when a platform lock prevents deletion.
                    with suppress(OSError):
                        path.unlink(missing_ok=True)
            prepared = PreparedModelData(
                source.cache_dir / "train.bin",
                source.cache_dir / "validation.bin",
                source.cache_dir / "validation_rows.csv",
                converted_prepared.train_groups,
                converted_prepared.validation_groups,
                converted_prepared.training_dates,
                converted_prepared.validation_dates,
                CACHE_FORMAT_REVISION,
            )
            if progress_callback is not None:
                progress_callback(
                    "model-cache-convert status=finished "
                    f"train_rows={sum(prepared.train_groups)} "
                    f"validation_rows={sum(prepared.validation_groups)}"
                )
            return _cache_result(
                "built" if source.is_temporary else "upgraded",
                prepared,
                _state_string(state, "dataset_fingerprint"),
                time.monotonic() - started,
                train_dataset,
                validation_dataset,
            )
        finally:
            if not source.is_temporary:
                shutil.rmtree(staging_dir, ignore_errors=True)
            elif source_root.exists():
                # A failed first build must not leave a temporary cache directory.
                shutil.rmtree(source_root, ignore_errors=True)

    def train(
        self,
        prepared: PreparedModelData,
        recipe: ModelRecipe = BASELINE_RECIPE,
        *,
        show_progress: bool = True,
        cache: ModelCacheResult | None = None,
    ) -> RankingTrainingResult:
        """Train one LambdaRank recipe from text or binary prepared data."""
        started = time.monotonic()
        try:
            source, validation = _dataset_pair(prepared, None)
            source.set_group(list(prepared.train_groups))
            training, training_groups = _training_view(
                source,
                prepared.train_groups,
                recipe,
            )
            training.set_group(list(training_groups))
            validation.set_group(list(prepared.validation_groups))
            preparation_seconds = time.monotonic() - started
            result = _train_model(training, validation, recipe, show_progress=show_progress)
            metadata_path = prepared.train_path.parent / "strict_metadata.json"
            binning = (
                json.loads(metadata_path.read_text(encoding="utf-8"))
                if metadata_path.is_file()
                else {"source": "outer_training_dates"}
            )
            return replace(
                result,
                evidence={
                    **result.evidence,
                    "preparation_seconds": preparation_seconds,
                    "binning": binning,
                },
            )
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM training failed") from exc

    def tuning_session(
        self,
        prepared: PreparedModelData,
        *,
        cache: ModelCacheResult | None = None,
    ) -> LightGBMTuningSession:
        """Construct one shared dataset for sequential temporal-fold trials."""
        return LightGBMTuningSession(prepared, cache=cache)

    def load(self, path: Path) -> RankingModel:
        """Load a LightGBM text model."""
        try:
            return cast(RankingModel, lightgbm.Booster(model_file=str(path)))
        except lightgbm.basic.LightGBMError as exc:
            raise RankingBackendError("LightGBM model loading failed") from exc


class LightGBMTuningSession:
    """Load fresh native datasets per trial from strictly binned fold files."""

    def __init__(
        self,
        prepared: PreparedModelData,
        *,
        cache: ModelCacheResult | None = None,
    ) -> None:
        """Initialize a tuning session over prepared model data.

        Args:
            prepared: Outer training and validation data used after selection.
            cache: Optional cache summary retained for compatibility with callers.

        """
        self.prepared = prepared
        self._active: PreparedModelData | None = None

    def prepare_fold(self, fold: TemporalFold, *, stage: str) -> int:
        """Select a prepared strict fold without retaining native datasets."""
        self.release_fold()
        if fold.prepared is None:
            raise RankingBackendError("strict fold cache is required")
        self._active = fold.prepared
        return sum(fold.train_groups) + sum(fold.validation_groups)

    def train_active_fold(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train in a fresh native dataset pair, isolated from earlier recipes."""
        if self._active is None:
            raise RankingBackendError("LightGBM active fold is missing")
        return LightGBMBackend().train(self._active, recipe, show_progress=show_progress)

    def release_fold(self) -> None:
        """Release the active fold descriptor."""
        self._active = None

    def train_fold(
        self,
        fold: TemporalFold,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Train one explicitly prepared fold."""
        self.prepare_fold(fold, stage="single")
        try:
            return self.train_active_fold(recipe, show_progress=show_progress)
        finally:
            self.release_fold()

    def train_outer(
        self,
        recipe: ModelRecipe,
        *,
        show_progress: bool,
    ) -> RankingTrainingResult:
        """Load outer binaries only after an inner candidate has been selected."""
        self.release_fold()
        return LightGBMBackend().train(self.prepared, recipe, show_progress=show_progress)


_DATASET_PARAMETERS = {
    "header": False,
    "label_column": 0,
    "feature_pre_filter": False,
    "data_random_seed": 1,
    "max_bin": 255,
    "bin_construct_sample_cnt": 200_000,
    "num_threads": 2,
}


def _prepare_strict_fold(
    history_path: Path,
    fold: TemporalFold,
    cache_root: Path,
    dataset_fingerprint: str,
    schema_fingerprint: str,
    progress_callback: Callable[[str], None] | None,
) -> PreparedModelData:
    identity = {
        "strict_fold_revision": 1,
        "training_semantics_revision": TRAINING_SEMANTICS_REVISION,
        "dataset_fingerprint": dataset_fingerprint,
        "schema_fingerprint": schema_fingerprint,
        "feature_fingerprint": feature_contract_fingerprint(),
        "lightgbm_version": lightgbm.__version__,
        "dataset_parameters": _DATASET_PARAMETERS,
        "training_dates": [value.isoformat() for value in fold.training_dates],
        "validation_dates": [value.isoformat() for value in fold.validation_dates],
        "train_groups": list(fold.train_groups),
        "validation_groups": list(fold.validation_groups),
        "binning_source": "fold_training_dates_only",
    }
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    destination = cache_root / "strict_folds_v1" / fold.fold_id / fingerprint
    prepared = PreparedModelData(
        destination / "train.bin",
        destination / "validation.bin",
        destination / "validation_rows.csv",
        fold.train_groups,
        fold.validation_groups,
        fold.training_dates,
        fold.validation_dates,
        CACHE_FORMAT_REVISION,
    )
    metadata_path = destination / "strict_metadata.json"
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        matches = (
            metadata["identity"] == identity
            and all(
                (destination / name).is_file() and file_sha256(destination / name) == digest
                for name, digest in metadata["files"].items()
            )
            and set(metadata["files"]) == {"train.bin", "validation.bin", "validation_rows.csv"}
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        matches = False
    if matches:
        if progress_callback is not None:
            progress_callback(f"model-fold-cache fold={fold.fold_id} mode=reused")
        return prepared
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".strict-fold-", dir=destination.parent))
    try:
        if progress_callback is not None:
            progress_callback(f"model-fold-cache fold={fold.fold_id} mode=building")
        source = prepare_model_date_split(
            history_path,
            staging,
            fold.training_dates,
            fold.validation_dates,
            progress_callback=(
                None
                if progress_callback is None
                else lambda rows: progress_callback(
                    f"model-fold-scan fold={fold.fold_id} rows={rows}"
                )
            ),
        )
        if (
            source.train_groups != fold.train_groups
            or source.validation_groups != fold.validation_groups
        ):
            raise RankingBackendError("strict fold group counts changed")
        temporary = replace(
            prepared,
            train_path=staging / "train.bin",
            validation_path=staging / "validation.bin",
            validation_rows_path=staging / "validation_rows.csv",
        )
        training, validation, labels, validation_labels = _convert_text_pair(
            source,
            temporary,
            progress_callback,
        )
        del training, validation
        training, validation = _load_binary_pair(temporary)
        _validate_dataset_pair(training, validation, temporary, (labels, validation_labels))
        del training, validation, labels, validation_labels
        payload = {
            "identity": identity,
            "fingerprint": fingerprint,
            "files": {
                name: file_sha256(staging / name)
                for name in ("train.bin", "validation.bin", "validation_rows.csv")
            },
        }
        (staging / "strict_metadata.json").write_text(
            json.dumps(payload, ensure_ascii=True, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        source.train_path.unlink()
        source.validation_path.unlink()
        install_cache_directory(staging, destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return prepared


_TEXT_DATASET_PARAMETERS = {
    **_DATASET_PARAMETERS,
    "two_round": True,
}


def _dataset_pair(
    prepared: PreparedModelData,
    cache: ModelCacheResult | None,
) -> tuple[lightgbm.Dataset, lightgbm.Dataset]:
    if (
        cache is not None
        and cache.train_path == prepared.train_path
        and cache.validation_path == prepared.validation_path
        and isinstance(cache.train_dataset, lightgbm.Dataset)
        and isinstance(cache.validation_dataset, lightgbm.Dataset)
    ):
        return cache.train_dataset, cache.validation_dataset
    training = _dataset_from_path(prepared.train_path)
    training.set_group(list(prepared.train_groups))
    training.construct()
    validation = _dataset_from_path(prepared.validation_path, reference=training)
    validation.set_group(list(prepared.validation_groups))
    validation.construct()
    _validate_dataset_pair(training, validation, prepared)
    return training, validation


def _dataset_from_path(
    path: Path,
    *,
    reference: lightgbm.Dataset | None = None,
) -> lightgbm.Dataset:
    parameters = _DATASET_PARAMETERS if path.suffix == ".bin" else _TEXT_DATASET_PARAMETERS
    return lightgbm.Dataset(
        str(path),
        params=parameters,
        feature_name=list(FEATURE_COLUMNS),
        reference=reference,
        free_raw_data=True,
    )


def _convert_text_pair(
    source: PreparedModelData,
    destination: PreparedModelData,
    progress_callback: Callable[[str], None] | None,
) -> tuple[
    lightgbm.Dataset,
    lightgbm.Dataset,
    npt.NDArray[np.float64],
    npt.NDArray[np.float64],
]:
    if progress_callback is not None:
        progress_callback("model-cache-convert dataset=train status=started")
    training = _file_dataset(source.train_path)
    training.set_group(list(source.train_groups))
    training.construct()
    training.save_binary(str(destination.train_path))
    if progress_callback is not None:
        progress_callback(
            "model-cache-convert dataset=train status=finished "
            f"rows={sum(source.train_groups)} bytes={destination.train_path.stat().st_size}"
        )

    if progress_callback is not None:
        progress_callback("model-cache-convert dataset=validation status=started")
    validation = _dataset_from_path(source.validation_path, reference=training)
    validation.set_group(list(source.validation_groups))
    validation.construct()
    validation.save_binary(str(destination.validation_path))
    if progress_callback is not None:
        progress_callback(
            "model-cache-convert dataset=validation status=finished "
            f"rows={sum(source.validation_groups)} "
            f"bytes={destination.validation_path.stat().st_size}"
        )
    return (
        training,
        validation,
        _label_array(training),
        _label_array(validation),
    )


def _load_binary_pair(
    prepared: PreparedModelData,
) -> tuple[lightgbm.Dataset, lightgbm.Dataset]:
    training = _dataset_from_path(prepared.train_path)
    training.set_group(list(prepared.train_groups))
    training.construct()
    validation = _dataset_from_path(prepared.validation_path, reference=training)
    validation.set_group(list(prepared.validation_groups))
    validation.construct()
    _validate_dataset_pair(training, validation, prepared)
    return training, validation


def _validate_dataset_pair(
    training: lightgbm.Dataset,
    validation: lightgbm.Dataset,
    prepared: PreparedModelData,
    expected_labels: tuple[npt.NDArray[np.float64], npt.NDArray[np.float64]] | None = None,
) -> None:
    datasets = (
        (training, sum(prepared.train_groups), prepared.train_groups),
        (validation, sum(prepared.validation_groups), prepared.validation_groups),
    )
    for index, (dataset, expected_rows, expected_groups) in enumerate(datasets):
        if dataset.num_data() != expected_rows or dataset.num_feature() != len(FEATURE_COLUMNS):
            raise RankingBackendError("LightGBM cache dimensions are invalid")
        if tuple(dataset.get_feature_name()) != FEATURE_COLUMNS:
            raise RankingBackendError("LightGBM cache feature order is invalid")
        labels = dataset.get_label()
        if labels is None or len(labels) != expected_rows:
            raise RankingBackendError("LightGBM cache labels are invalid")
        native_groups = dataset.get_group()
        if native_groups is None:
            raise RankingBackendError("LightGBM cache groups are invalid")
        groups = tuple(int(value) for value in native_groups)
        if groups != expected_groups or sum(groups) != expected_rows:
            raise RankingBackendError("LightGBM cache groups are invalid")
        if expected_labels is not None and not np.array_equal(
            np.asarray(labels), expected_labels[index]
        ):
            raise RankingBackendError("LightGBM cache label values are invalid")


def _label_array(dataset: lightgbm.Dataset) -> npt.NDArray[np.float64]:
    labels = dataset.get_label()
    if labels is None:
        raise RankingBackendError("LightGBM cache labels are invalid")
    return cast(npt.NDArray[np.float64], np.asarray(labels, dtype="float64"))


def _cache_result(
    mode: Literal["built", "upgraded", "reused"],
    prepared: PreparedModelData,
    dataset_fingerprint: str,
    elapsed_seconds: float,
    train_dataset: lightgbm.Dataset | None,
    validation_dataset: lightgbm.Dataset | None,
) -> ModelCacheResult:
    return ModelCacheResult(
        mode,
        dataset_fingerprint,
        CACHE_FORMAT_REVISION,
        sum(prepared.train_groups),
        sum(prepared.validation_groups),
        prepared.train_path,
        prepared.validation_path,
        prepared.validation_rows_path,
        prepared.train_path.stat().st_size,
        prepared.validation_path.stat().st_size,
        prepared.validation_rows_path.stat().st_size,
        elapsed_seconds,
        prepared,
        train_dataset,
        validation_dataset,
    )


def _emit_cache_ready(
    progress_callback: Callable[[str], None] | None,
    result: ModelCacheResult,
) -> None:
    if progress_callback is None:
        return
    progress_callback(
        "model-cache-ready "
        f"mode={result.mode} revision={result.cache_format_revision} "
        f"train_rows={result.train_rows} validation_rows={result.validation_rows} "
        f"train_bytes={result.train_bytes} validation_bytes={result.validation_bytes} "
        f"validation_rows_bytes={result.validation_rows_bytes} "
        f"elapsed_seconds={result.elapsed_seconds:.3f}"
    )


def _state_string(state: Mapping[str, object], name: str) -> str:
    value = state.get(name)
    if not isinstance(value, str) or not value:
        raise RankingBackendError(f"model cache state field is missing: {name}")
    return value


def _should_remove_text(source: PreparedModelData, binary: PreparedModelData) -> bool:
    if not source.train_path.is_file() or not source.validation_path.is_file():
        return False
    text_bytes = source.train_path.stat().st_size + source.validation_path.stat().st_size
    binary_bytes = binary.train_path.stat().st_size + binary.validation_path.stat().st_size
    return binary_bytes < text_bytes


def _file_dataset(path: Path) -> lightgbm.Dataset:
    return lightgbm.Dataset(
        str(path),
        params=_TEXT_DATASET_PARAMETERS,
        feature_name=list(FEATURE_COLUMNS),
        free_raw_data=True,
    )


def _training_view(
    source: lightgbm.Dataset,
    groups: tuple[int, ...],
    recipe: ModelRecipe,
) -> tuple[lightgbm.Dataset, tuple[int, ...]]:
    group_start = _window_group_start(groups, recipe)
    selected_groups = groups[group_start:]
    if group_start == 0:
        training = source
    else:
        row_start = sum(groups[:group_start])
        training = _subset_dataset(source, row_start, sum(groups), selected_groups)
    _set_date_weights(training, selected_groups, recipe)
    return training, selected_groups


def _window_group_start(groups: tuple[int, ...], recipe: ModelRecipe) -> int:
    if recipe.training_window_dates is None:
        return 0
    return max(0, len(groups) - recipe.training_window_dates)


def _subset_dataset(
    source: lightgbm.Dataset,
    row_start: int,
    row_end: int,
    groups: tuple[int, ...],
) -> lightgbm.Dataset:
    indices = np.arange(row_start, row_end, dtype="int32").tolist()
    subset = source.subset(indices)
    subset.set_group(list(groups))
    return subset


def _set_date_weights(
    training: lightgbm.Dataset,
    groups: tuple[int, ...],
    recipe: ModelRecipe,
) -> None:
    # subset 延迟构造会覆盖提前设置的权重，所有入口统一先构造
    training.construct()
    half_life = recipe.date_weight_half_life
    if half_life is None:
        training.set_weight(None)
        training.set_field("weight", None)
        return
    ages = np.arange(len(groups) - 1, -1, -1, dtype="float64")
    query_weights = np.power(0.5, ages / float(half_life))
    row_weights = np.repeat(query_weights, np.asarray(groups, dtype="int64"))
    training.set_weight(row_weights)


def _train_model(
    training: lightgbm.Dataset,
    validation: lightgbm.Dataset,
    recipe: ModelRecipe,
    *,
    show_progress: bool,
) -> RankingTrainingResult:
    training.construct()
    groups = training.get_group()
    if groups is None:
        raise RankingBackendError("training groups are missing")
    _set_date_weights(training, tuple(int(value) for value in groups), recipe)
    weights = training.get_field("weight")
    weight_values = None if weights is None else np.asarray(weights, dtype="float32")
    effective_parameters = _runtime_parameters(recipe, show_progress=show_progress)
    evidence: dict[str, object] = {
        "training_semantics_revision": TRAINING_SEMANTICS_REVISION,
        "effective_parameters": effective_parameters,
        "weight_count": 0 if weight_values is None else len(weight_values),
        "weight_min": None if weight_values is None else float(weight_values.min()),
        "weight_max": None if weight_values is None else float(weight_values.max()),
        "weight_sha256": (
            None if weight_values is None else hashlib.sha256(weight_values.tobytes()).hexdigest()
        ),
    }
    evaluation_history: dict[str, dict[str, list[float]]] = {}
    early_stopping = cast(
        _LightGBMCallback,
        lightgbm.early_stopping(
            recipe.early_stopping_rounds,
            verbose=show_progress,
            first_metric_only=recipe.first_metric_only,
        ),
    )
    log_evaluation = cast(
        _LightGBMCallback,
        lightgbm.log_evaluation(period=TRAINING_LOG_PERIOD if show_progress else 0),
    )
    record_evaluation = cast(
        _LightGBMCallback,
        lightgbm.record_evaluation(evaluation_history),
    )
    if recipe.first_metric_only:
        early_stopping = _OrderedEvaluationCallback(
            early_stopping,
            ("ndcg@50",),
            include_only=True,
        )
        log_evaluation = _OrderedEvaluationCallback(
            log_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
        record_evaluation = _OrderedEvaluationCallback(
            record_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
    elif recipe.recipe_id == BASELINE_RECIPE.recipe_id and "eval_at" not in recipe.parameters:
        early_stopping = _OrderedEvaluationCallback(
            early_stopping,
            ("ndcg@1", "ndcg@2", "ndcg@3", "ndcg@4", "ndcg@5"),
            include_only=True,
        )
        log_evaluation = _OrderedEvaluationCallback(
            log_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
        record_evaluation = _OrderedEvaluationCallback(
            record_evaluation,
            ("ndcg@50", "ndcg@10"),
            include_only=False,
        )
    with warnings.catch_warnings():
        # 复用已构造 Dataset 时 Booster 参数会附加到引用参数，LightGBM 会发出已知误导性提示。
        warnings.filterwarnings(
            "ignore",
            message="Overriding the parameters from Reference Dataset.",
            category=UserWarning,
        )
        started = time.monotonic()
        model = lightgbm.train(
            effective_parameters,
            training,
            num_boost_round=recipe.num_boost_round,
            valid_sets=[validation],
            valid_names=["validation"],
            callbacks=[
                early_stopping,
                log_evaluation,
                record_evaluation,
            ],
        )
        evidence["training_seconds"] = time.monotonic() - started
    best_iteration = int(model.best_iteration or model.current_iteration())
    immutable_history = {
        dataset: {metric: tuple(values) for metric, values in metrics.items()}
        for dataset, metrics in evaluation_history.items()
    }
    gain = model.feature_importance(importance_type="gain")
    split = model.feature_importance(importance_type="split")
    importance = tuple(
        {
            "feature": name,
            "gain": float(gain_value),
            "split": int(split_value),
        }
        for name, gain_value, split_value in zip(model.feature_name(), gain, split, strict=True)
    )
    return RankingTrainingResult(
        cast(RankingModel, model),
        best_iteration,
        immutable_history,
        importance,
        evidence,
    )


def _runtime_parameters(
    recipe: ModelRecipe,
    *,
    show_progress: bool,
) -> dict[str, object]:
    """Add target-cutoff diagnostics without changing legacy baseline early stopping."""
    parameters = {
        "feature_contri": [1.0] * len(FEATURE_COLUMNS),
        "bagging_fraction": 1.0,
        "bagging_freq": 0,
        "bagging_by_query": False,
        **recipe.parameters,
    }
    if recipe.recipe_id == BASELINE_RECIPE.recipe_id and "eval_at" not in parameters:
        parameters["eval_at"] = [1, 2, 3, 4, 5, 50, 10]
    if not show_progress:
        parameters["verbosity"] = -1
    return parameters
