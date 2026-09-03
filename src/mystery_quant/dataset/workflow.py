"""Repository-backed full and incremental CSV dataset construction."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final, Literal

import numpy as np
import pandas as pd
from tqdm import tqdm  # type: ignore[import-untyped]  # tqdm 当前未提供内置类型存根。

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import (
    ArtifactSnapshot,
    DatasetArtifactPaths,
    DatasetArtifactStore,
    build_dataset_state,
    write_frame,
    write_json,
)
from mystery_quant.factors.platform_features import build_signal_features
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    DATASET_FEATURE_COLUMNS,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
    SIGNAL_KEY_COLUMNS,
    DatasetSourceFrames,
)
from mystery_quant.selection.labels import attach_next_day_labels
from mystery_quant.selection.universe import select_eligible_signals

DatasetMode = Literal["full", "incremental"]
ProgressCallback = Callable[["DatasetProgress"], None]

_ROLLING_HISTORY_DAYS: Final[int] = 60
_SOURCE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
    STOCK_FACTOR_PRO_DATASET,
)


class DatasetBuildError(DataError):
    """Raised when a dataset cannot be constructed or installed safely."""


@dataclass(frozen=True)
class DatasetProgress:
    """Progress information emitted once for each signal-date batch."""

    batch_index: int
    batches_total: int
    signal_start: date
    signal_end: date
    history_rows: int
    daily_rows: int


@dataclass(frozen=True)
class DatasetBuildResult:
    """Machine-readable outcome of one dataset build."""

    mode: DatasetMode
    history_path: Path
    daily_path: Path
    state_path: Path
    history_rows: int
    daily_rows: int
    completed_signal_date: date | None
    latest_history_date: date | None
    latest_daily_date: date | None


@dataclass(frozen=True)
class _MarketContext:
    calendar: tuple[date, ...]
    raw_start_date: date | None
    raw_end_date: date | None
    stock_basic: pd.DataFrame


@dataclass(frozen=True)
class _BatchResult:
    history: pd.DataFrame
    daily: pd.DataFrame


class LimitUpDatasetWorkflow:
    """Build the platform dataset using only the public raw repository API."""

    def __init__(
        self,
        repository: DataRepository,
        settings: Settings,
        *,
        output_paths: DatasetArtifactPaths | Path | None = None,
        show_progress: bool = False,
        progress_callback: ProgressCallback | None = None,
    ) -> None:
        self.repository = repository
        self.settings = settings
        self.show_progress = show_progress
        self.progress_callback = progress_callback
        self.paths = self._resolve_paths(output_paths)

    def build(self, *, fresh: bool = False) -> DatasetBuildResult:
        """Build or incrementally update the fixed platform CSV artifacts.

        Args:
            fresh: Force a full rebuild even when compatible artifacts exist.

        Returns:
            The installed artifact paths and row/date summary.

        Raises:
            DataError: If raw reads or artifact installation fail.
            ValueError: If the configured date range or batch size is invalid.
        """
        self._validate_settings()
        self.paths.root.mkdir(parents=True, exist_ok=True)
        with SingleWriterLock(self.paths.lock):
            context = self._load_context()
            target_dates = self._target_dates(context)
            existing = None if fresh else self._load_compatible_artifacts(context, target_dates)
            if existing is None:
                return self._build_full(context, target_dates)
            return self._build_incremental(context, target_dates, existing)

    def run(self, *, fresh: bool = False) -> DatasetBuildResult:
        """Alias for ``build`` to match other repository workflows."""
        return self.build(fresh=fresh)

    def _resolve_paths(
        self,
        output_paths: DatasetArtifactPaths | Path | None,
    ) -> DatasetArtifactPaths:
        if isinstance(output_paths, DatasetArtifactPaths):
            return output_paths
        if isinstance(output_paths, Path):
            root = output_paths
        else:
            root = resolve_project_path(self.settings.dataset_output_dir) / "limit_up"
        return DatasetArtifactPaths(root)

    def _validate_settings(self) -> None:
        if self.settings.initial_backfill_date > self.settings.final_backfill_date:
            raise ValueError("initial backfill date must not exceed final backfill date")
        if self.settings.dataset_batch_size <= 0:
            raise ValueError("dataset batch size must be positive")

    def _load_context(self) -> _MarketContext:
        raw_start, raw_end = self.repository.get_date_bounds(STOCK_DAILY_DATASET)
        start_date = _as_date(raw_start)
        end_date = _as_date(raw_end)
        if start_date is None or end_date is None:
            return _MarketContext((), start_date, end_date, pd.DataFrame())
        if start_date > end_date:
            raise ValueError("raw daily date bounds are invalid")
        calendar = _normalize_dates(
            self.repository.get_trading_dates(start_date=start_date, end_date=end_date)
        )
        calendar = tuple(value for value in calendar if start_date <= value <= end_date)
        stock_basic = self._load_stock_basic()
        return _MarketContext(calendar, start_date, end_date, stock_basic)

    def _load_stock_basic(self) -> pd.DataFrame:
        _, snapshot_date_value = self.repository.get_date_bounds(STOCK_BASIC_DATASET)
        snapshot_date = _as_date(snapshot_date_value)
        if snapshot_date is None:
            return pd.DataFrame()
        return _frame_or_empty(
            self.repository.get_raw(STOCK_BASIC_DATASET, snapshot_date, snapshot_date)
        )

    def _target_dates(self, context: _MarketContext) -> tuple[date, ...]:
        if not context.calendar:
            return ()
        lower = max(self.settings.initial_backfill_date, context.calendar[0])
        upper = min(self.settings.final_backfill_date, context.calendar[-1])
        if lower > upper:
            return ()
        return tuple(value for value in context.calendar if lower <= value <= upper)

    def _load_compatible_artifacts(
        self,
        context: _MarketContext,
        target_dates: tuple[date, ...],
    ) -> ArtifactSnapshot | None:
        from mystery_quant.dataset.artifacts import ArtifactValidationError

        try:
            snapshot = self._artifact_store().validate()
        except (ArtifactValidationError, OSError, ValueError):
            return None
        if not self._state_matches_context(snapshot.state, context, target_dates):
            return None
        return snapshot

    def _state_matches_context(
        self,
        state: Mapping[str, object],
        context: _MarketContext,
        target_dates: tuple[date, ...],
    ) -> bool:
        if state.get("database_start_date") != _date_text(context.raw_start_date):
            return False
        old_end = _state_date(state, "database_end_date")
        if context.raw_end_date is None:
            if old_end is not None:
                return False
        elif old_end is None or old_end > context.raw_end_date:
            return False

        if state.get("signal_start_date") != _date_text(target_dates[0] if target_dates else None):
            return False
        processed = _state_dates(state, "processed_signal_dates")
        completed = _state_date(state, "completed_signal_date")
        if completed is None:
            return not processed and not target_dates
        if completed not in context.calendar:
            return False
        expected = tuple(value for value in target_dates if value <= completed)
        return processed == expected

    def _build_full(
        self,
        context: _MarketContext,
        target_dates: tuple[date, ...],
    ) -> DatasetBuildResult:
        build_dir = Path(tempfile.mkdtemp(prefix=".limit_up-build-", dir=self.paths.root))
        candidate = self._paths_for_root(build_dir)
        write_frame(candidate.history, pd.DataFrame(), HISTORY_COLUMNS)
        latest_daily = pd.DataFrame(columns=list(DAILY_COLUMNS))
        history_rows = 0
        batches = _batch_dates(target_dates, self.settings.dataset_batch_size)
        reporter = _ProgressReporter(len(batches), self.show_progress, self.progress_callback)
        try:
            for batch_index, batch in enumerate(batches, start=1):
                result = self._build_batch(context, batch)
                _append_frame(candidate.history, result.history, HISTORY_COLUMNS)
                history_rows += len(result.history.index)
                if batch[-1] == target_dates[-1]:
                    latest_daily = result.daily
                reporter.update(
                    DatasetProgress(
                        batch_index,
                        len(batches),
                        batch[0],
                        batch[-1],
                        history_rows,
                        len(latest_daily.index),
                    )
                )
        finally:
            reporter.close()

        write_frame(candidate.daily, latest_daily, DAILY_COLUMNS)
        state = self._make_state(
            candidate.history,
            candidate.daily,
            context,
            target_dates,
            mode="full",
        )
        write_json(candidate.state, state)
        self._artifact_store().validate(candidate)
        self._install_full(candidate, build_dir)
        snapshot = self._artifact_store().validate()
        _remove_directory(build_dir)
        return _result_from_snapshot(self.paths, snapshot, "full")

    def _build_incremental(
        self,
        context: _MarketContext,
        target_dates: tuple[date, ...],
        existing: ArtifactSnapshot,
    ) -> DatasetBuildResult:
        processed = _state_dates(existing.state, "processed_signal_dates")
        completed = _state_date(existing.state, "completed_signal_date")
        if completed is None:
            if not target_dates:
                return _result_from_snapshot(self.paths, existing, "incremental")
            return self._build_full(context, target_dates)

        pending = tuple(value for value in target_dates if value >= completed)
        if not pending:
            return _result_from_snapshot(self.paths, existing, "incremental")

        build_dir = Path(tempfile.mkdtemp(prefix=".limit_up-build-", dir=self.paths.root))
        candidate = self._paths_for_root(build_dir)
        delta_path = build_dir / "history.delta.csv"
        write_frame(delta_path, pd.DataFrame(), HISTORY_COLUMNS)
        latest_daily = pd.DataFrame(columns=list(DAILY_COLUMNS))
        existing_keys, last_existing_key = _read_history_keys(self.paths.history)
        batches = _batch_dates(pending, self.settings.dataset_batch_size)
        reporter = _ProgressReporter(len(batches), self.show_progress, self.progress_callback)
        history_delta_rows = 0
        try:
            for batch_index, batch in enumerate(batches, start=1):
                result = self._build_batch(context, batch)
                new_history = _drop_existing_keys(result.history, existing_keys)
                if not new_history.empty:
                    _append_frame(delta_path, new_history, HISTORY_COLUMNS)
                    history_delta_rows += len(new_history.index)
                    existing_keys.update(_key_set(new_history))
                if batch[-1] == pending[-1]:
                    latest_daily = result.daily
                reporter.update(
                    DatasetProgress(
                        batch_index,
                        len(batches),
                        batch[0],
                        batch[-1],
                        history_delta_rows,
                        len(latest_daily.index),
                    )
                )
        finally:
            reporter.close()

        write_frame(candidate.daily, latest_daily, DAILY_COLUMNS)
        delta_rows, _ = self._artifact_store().validate_csv(delta_path, HISTORY_COLUMNS)
        first_delta_key = _first_csv_key(delta_path) if delta_rows else None
        if (
            first_delta_key is not None
            and last_existing_key is not None
            and first_delta_key <= last_existing_key
        ):
            _remove_directory(build_dir)
            return self._build_full(context, target_dates)

        old_history_size = self.paths.history.stat().st_size
        daily_backup = build_dir / "old-daily.csv"
        state_backup = build_dir / "old-state.json"
        shutil.copy2(self.paths.daily, daily_backup)
        shutil.copy2(self.paths.state, state_backup)
        appended = False
        try:
            _append_csv_file(self.paths.history, delta_path)
            appended = delta_rows > 0
            self._artifact_store().validate_csv(self.paths.history, HISTORY_COLUMNS)
            processed_dates = tuple(sorted(set(processed).union(pending)))
            state = self._make_state(
                self.paths.history,
                candidate.daily,
                context,
                processed_dates,
                mode="incremental",
            )
            write_json(candidate.state, state)
            self._artifact_store().validate_files(
                self.paths.history,
                candidate.daily,
                candidate.state,
            )
            os.replace(candidate.daily, self.paths.daily)
            os.replace(candidate.state, self.paths.state)
        except Exception as exc:
            if appended or self.paths.history.stat().st_size != old_history_size:
                _truncate_file(self.paths.history, old_history_size)
            _restore_file(daily_backup, self.paths.daily)
            _restore_file(state_backup, self.paths.state)
            raise DatasetBuildError("incremental dataset update failed") from exc
        else:
            _remove_directory(build_dir)

        snapshot = self._artifact_store().validate()
        return _result_from_snapshot(self.paths, snapshot, "incremental")

    def _build_batch(
        self,
        context: _MarketContext,
        signal_dates: tuple[date, ...],
    ) -> _BatchResult:
        positions = {value: index for index, value in enumerate(context.calendar)}
        first_position = positions[signal_dates[0]]
        last_position = positions[signal_dates[-1]]
        source_start = context.calendar[max(0, first_position - _ROLLING_HISTORY_DAYS)]
        label_position = min(len(context.calendar) - 1, last_position + 1)
        source_end = context.calendar[label_position]
        source = self._read_source_frames(source_start, source_end, context.stock_basic)
        feature_source = _restrict_source_dates(source, source_start, signal_dates[-1])
        signal_daily = _restrict_frame(source.daily, signal_dates[0], signal_dates[-1])
        signal_limit = _restrict_frame(source.stock_limit, signal_dates[0], signal_dates[-1])
        signal_st = _restrict_frame(source.stock_st, signal_dates[0], signal_dates[-1])
        eligible = select_eligible_signals(
            signal_daily,
            signal_limit,
            signal_st,
            context.stock_basic,
            context.calendar,
        )
        features = build_signal_features(feature_source, eligible)
        labels = attach_next_day_labels(
            features.loc[:, list(SIGNAL_KEY_COLUMNS)],
            source.daily,
            source.stock_limit,
            source.stock_suspend,
            context.calendar,
        )
        combined = features.merge(
            labels,
            on=list(SIGNAL_KEY_COLUMNS),
            how="left",
            validate="one_to_one",
        )
        history = combined.loc[combined.loc[:, list(LABEL_COLUMNS)].notna().all(axis=1)].copy()
        history = history.reindex(columns=list(HISTORY_COLUMNS))
        daily = _build_daily_display(features, source.daily, source.stock_limit)
        daily = daily.loc[daily["signal_date"].eq(signal_dates[-1])].copy()
        return _BatchResult(
            history.sort_values(list(SIGNAL_KEY_COLUMNS), kind="mergesort").reset_index(drop=True),
            daily.sort_values(list(SIGNAL_KEY_COLUMNS), kind="mergesort").reset_index(drop=True),
        )

    def _read_source_frames(
        self,
        start_date: date,
        end_date: date,
        stock_basic: pd.DataFrame,
    ) -> DatasetSourceFrames:
        frames = {
            dataset: _frame_or_empty(self.repository.get_raw(dataset, start_date, end_date))
            for dataset in _SOURCE_DATASETS
        }
        return DatasetSourceFrames(
            daily=frames[STOCK_DAILY_DATASET],
            daily_basic=frames[STOCK_DAILY_BASIC_DATASET],
            adj_factor=frames[STOCK_ADJ_FACTOR_DATASET],
            stock_limit=frames[STOCK_LIMIT_DATASET],
            stock_st=frames[STOCK_ST_DATASET],
            stock_basic=stock_basic,
            factor_pro=frames[STOCK_FACTOR_PRO_DATASET],
            stock_suspend=frames[STOCK_SUSPEND_DATASET],
        )

    def _make_state(
        self,
        history_path: Path,
        daily_path: Path,
        context: _MarketContext,
        processed_dates: Sequence[date],
        *,
        mode: str,
    ) -> dict[str, object]:
        completed = processed_dates[-1] if processed_dates else None
        state = build_dataset_state(
            history_path,
            daily_path,
            completed_signal_date=completed,
            database_start_date=context.raw_start_date,
            database_end_date=context.raw_end_date,
            processed_signal_dates=tuple(processed_dates),
            mode=mode,
        )
        return state

    def _artifact_store(self) -> DatasetArtifactStore:
        return DatasetArtifactStore(self.paths)

    def _paths_for_root(self, root: Path) -> DatasetArtifactPaths:
        return DatasetArtifactPaths(root)

    def _install_full(self, candidate: DatasetArtifactPaths, build_dir: Path) -> None:
        backups: dict[Path, Path] = {}
        for target in (self.paths.history, self.paths.daily, self.paths.state):
            if target.exists():
                backup = build_dir / f"old-{target.name}"
                shutil.copy2(target, backup)
                backups[target] = backup
        installed: list[Path] = []
        try:
            for source, target in (
                (candidate.history, self.paths.history),
                (candidate.daily, self.paths.daily),
                (candidate.state, self.paths.state),
            ):
                os.replace(source, target)
                installed.append(target)
        except Exception as exc:
            for target in installed:
                if target not in backups:
                    with suppress(OSError):
                        target.unlink()
            for target, backup in backups.items():
                _restore_file(backup, target)
            raise DatasetBuildError("full dataset installation failed") from exc


class _ProgressReporter:
    """Emit callback progress and optionally render one batch-level tqdm bar."""

    def __init__(
        self,
        total: int,
        enabled: bool,
        callback: ProgressCallback | None,
    ) -> None:
        self.callback = callback
        self.last_batch = 0
        self.bar = (
            tqdm(total=total, desc="dataset", unit="batch", ascii=True, dynamic_ncols=True)
            if enabled and total > 0
            else None
        )

    def update(self, progress: DatasetProgress) -> None:
        if self.callback is not None:
            self.callback(progress)
        if self.bar is not None:
            delta = progress.batch_index - self.last_batch
            if delta > 0:
                self.bar.update(delta)
            self.last_batch = progress.batch_index
            self.bar.set_postfix(history=progress.history_rows, daily=progress.daily_rows)

    def close(self) -> None:
        if self.bar is not None:
            self.bar.close()
            self.bar = None


def _append_frame(path: Path, frame: pd.DataFrame, columns: tuple[str, ...]) -> None:
    if frame.empty:
        return
    with path.open("a", encoding="utf-8", newline="") as stream:
        frame.reindex(columns=list(columns)).to_csv(
            stream,
            index=False,
            header=False,
            lineterminator="\n",
        )
        stream.flush()
        os.fsync(stream.fileno())


def _append_csv_file(target: Path, source: Path) -> None:
    if source.stat().st_size <= _header_size(source):
        return
    needs_separator = False
    if target.stat().st_size > 0:
        with target.open("rb") as existing:
            existing.seek(-1, os.SEEK_END)
            needs_separator = existing.read(1) != b"\n"
    with target.open("ab") as destination, source.open("rb") as origin:
        origin.readline()
        if needs_separator:
            destination.write(b"\n")
        shutil.copyfileobj(origin, destination, length=1024 * 1024)
        destination.flush()
        os.fsync(destination.fileno())


def _header_size(path: Path) -> int:
    with path.open("rb") as stream:
        line = stream.readline()
    return len(line)


def _truncate_file(path: Path, size: int) -> None:
    with path.open("r+b") as stream:
        stream.truncate(size)
        stream.flush()
        os.fsync(stream.fileno())


def _restore_file(source: Path, target: Path) -> None:
    try:
        shutil.copy2(source, target)
    except OSError as exc:
        raise DatasetBuildError(f"dataset artifact rollback failed: {target.name}") from exc


def _remove_directory(path: Path) -> None:
    with suppress(OSError):
        shutil.rmtree(path)


def _restrict_source_dates(
    source: DatasetSourceFrames,
    start_date: date,
    end_date: date,
) -> DatasetSourceFrames:
    return DatasetSourceFrames(
        daily=_restrict_frame(source.daily, start_date, end_date),
        daily_basic=_restrict_frame(source.daily_basic, start_date, end_date),
        adj_factor=_restrict_frame(source.adj_factor, start_date, end_date),
        stock_limit=_restrict_frame(source.stock_limit, start_date, end_date),
        stock_st=_restrict_frame(source.stock_st, start_date, end_date),
        stock_basic=source.stock_basic,
        factor_pro=_restrict_frame(source.factor_pro, start_date, end_date),
        stock_suspend=_restrict_frame(source.stock_suspend, start_date, end_date),
    )


def _restrict_frame(frame: pd.DataFrame, start_date: date, end_date: date) -> pd.DataFrame:
    if "trade_date" not in frame.columns:
        return frame.iloc[0:0].copy()
    values = pd.to_datetime(frame["trade_date"], errors="coerce").dt.date
    mask = values.ge(start_date) & values.le(end_date)
    return frame.loc[mask.fillna(False)].copy()


def _build_daily_display(
    features: pd.DataFrame,
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
) -> pd.DataFrame:
    result = features.loc[:, list(DATASET_FEATURE_COLUMNS)].copy()
    daily_values = _display_values(daily, ("close",))
    limit_values = _display_values(stock_limit, ("up_limit", "down_limit"))
    result = result.merge(
        daily_values,
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )
    result = result.merge(
        limit_values,
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )
    return result.reindex(columns=list(DAILY_COLUMNS))


def _display_values(frame: pd.DataFrame, value_columns: tuple[str, ...]) -> pd.DataFrame:
    columns = [*SIGNAL_KEY_COLUMNS, *value_columns]
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return pd.DataFrame(columns=columns)
    result = frame.loc[:, ["ts_code", "trade_date"]].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    for column in value_columns:
        if column in frame.columns:
            result[column] = pd.to_numeric(frame[column], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
        else:
            result[column] = np.nan
    return result.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates(list(SIGNAL_KEY_COLUMNS))


def _drop_existing_keys(frame: pd.DataFrame, existing_keys: set[tuple[date, str]]) -> pd.DataFrame:
    if frame.empty:
        return frame
    mask = [key not in existing_keys for key in _key_tuples(frame)]
    return frame.loc[mask].copy()


def _key_set(frame: pd.DataFrame) -> set[tuple[date, str]]:
    return set(_key_tuples(frame))


def _key_tuples(frame: pd.DataFrame) -> list[tuple[date, str]]:
    dates = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
    codes = frame["ts_code"].astype("string").astype(str)
    return list(zip(dates, codes, strict=True))


def _read_history_keys(path: Path) -> tuple[set[tuple[date, str]], tuple[date, str] | None]:
    keys: set[tuple[date, str]] = set()
    last: tuple[date, str] | None = None
    for chunk in pd.read_csv(path, usecols=list(SIGNAL_KEY_COLUMNS), chunksize=100_000):
        if chunk.empty:
            continue
        chunk_keys = _key_tuples(chunk)
        keys.update(chunk_keys)
        last = chunk_keys[-1]
    return keys, last


def _first_csv_key(path: Path) -> tuple[date, str] | None:
    for chunk in pd.read_csv(path, usecols=list(SIGNAL_KEY_COLUMNS), chunksize=100_000):
        if not chunk.empty:
            return _key_tuples(chunk)[0]
    return None


def _batch_dates(dates: Sequence[date], batch_size: int) -> tuple[tuple[date, ...], ...]:
    return tuple(
        tuple(dates[start : start + batch_size]) for start in range(0, len(dates), batch_size)
    )


def _frame_or_empty(value: object) -> pd.DataFrame:
    return value.copy() if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _normalize_dates(values: Iterable[object]) -> tuple[date, ...]:
    dates = [_as_date(value) for value in values]
    return tuple(sorted({value for value in dates if value is not None}))


def _as_date(value: object) -> date | None:
    if value is None or value is pd.NaT:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    parsed = pd.to_datetime(str(value), errors="coerce")
    if not isinstance(parsed, pd.Timestamp) or pd.isna(parsed):
        return None
    return parsed.date()


def _state_date(state: Mapping[str, object], name: str) -> date | None:
    value = state.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _state_dates(state: Mapping[str, object], name: str) -> tuple[date, ...]:
    values = state.get(name)
    if not isinstance(values, list):
        return ()
    result = [_as_date(value) for value in values]
    return tuple(value for value in result if value is not None)


def _date_text(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _result_from_snapshot(
    paths: DatasetArtifactPaths,
    snapshot: ArtifactSnapshot,
    mode: DatasetMode,
) -> DatasetBuildResult:
    return DatasetBuildResult(
        mode,
        paths.history,
        paths.daily,
        paths.state,
        snapshot.history_rows,
        snapshot.daily_rows,
        _state_date(snapshot.state, "completed_signal_date"),
        snapshot.latest_history_date,
        snapshot.latest_daily_date,
    )
