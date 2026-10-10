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
from typing import Literal

import pandas as pd
from tqdm import tqdm  # type: ignore[import-untyped]  # tqdm 当前未提供内置类型存根。

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import STOCK_BASIC_DATASET, STOCK_DAILY_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import (
    ArtifactSnapshot,
    DatasetArtifactPaths,
    DatasetArtifactStore,
    build_dataset_state,
    mapping_fingerprint,
    write_frame,
    write_json,
)
from mystery_quant.dataset.batch import SOURCE_DATASETS, DatasetBatchResult, build_dataset_batch
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    HISTORY_COLUMNS,
)

DatasetMode = Literal["full", "incremental"]
ProgressCallback = Callable[["DatasetProgress"], None]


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
    source_partition_fingerprints: Mapping[str, str]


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
        """Initialize the dataset workflow and its output boundary.

        Args:
            repository: Read-only raw repository used to build source frames.
            settings: Project settings controlling dates, batches, and output paths.
            output_paths: Optional artifact paths or output root override.
            show_progress: Whether to display batch progress on the console.
            progress_callback: Optional callback receiving batch progress events.

        """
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
        if (
            self.settings.final_backfill_date is not None
            and self.settings.initial_backfill_date > self.settings.final_backfill_date
        ):
            raise ValueError("initial backfill date must not exceed final backfill date")
        if self.settings.dataset_batch_size <= 0:
            raise ValueError("dataset batch size must be positive")

    def _load_context(self) -> _MarketContext:
        raw_start, raw_end = self.repository.get_date_bounds(STOCK_DAILY_DATASET)
        start_date = _as_date(raw_start)
        end_date = _as_date(raw_end)
        if start_date is None or end_date is None:
            return _MarketContext((), start_date, end_date, pd.DataFrame(), {})
        if start_date > end_date:
            raise ValueError("raw daily date bounds are invalid")
        calendar = _normalize_dates(
            self.repository.get_trading_dates(start_date=start_date, end_date=end_date)
        )
        calendar = tuple(value for value in calendar if start_date <= value <= end_date)
        stock_basic = self._load_stock_basic()
        source_fingerprints = self._source_partition_fingerprints(start_date, end_date)
        return _MarketContext(calendar, start_date, end_date, stock_basic, source_fingerprints)

    def _source_partition_fingerprints(
        self,
        start_date: date,
        end_date: date,
    ) -> Mapping[str, str]:
        fingerprints: dict[str, str] = {}
        for dataset in SOURCE_DATASETS:
            # 日期集合不变的回补也会更正数值，需同时比较最新观测身份。
            read_observations = getattr(self.repository, "get_partition_observations", None)
            observations = (
                read_observations(dataset, start_date, end_date)
                if callable(read_observations)
                else pd.DataFrame()
            )
            if not observations.empty:
                observations = observations.reindex(columns=sorted(observations.columns))
                observations = observations.sort_values("partition_date", kind="mergesort")
            fingerprints[dataset] = mapping_fingerprint(
                {
                    "revision": 2,
                    "dates": [
                        value.isoformat()
                        for value in self.repository.get_partition_dates(
                            dataset, start_date=start_date, end_date=end_date
                        )
                    ],
                    "observations": observations.to_json(orient="records", date_format="iso"),
                }
            )
        basic = self._load_stock_basic().reindex(columns=["ts_code", "list_date"])
        if not basic.empty:
            basic = basic.sort_values(["ts_code", "list_date"], kind="mergesort")
        fingerprints[STOCK_BASIC_DATASET] = mapping_fingerprint(
            {"listing_dates": basic.to_json(orient="records", date_format="iso")}
        )
        return fingerprints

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
        if self.settings.final_backfill_date is None:
            upper = context.calendar[-1]
        else:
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
            snapshot = self._artifact_store().validate_fast()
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
        stored_source_fingerprints = state.get("source_partition_fingerprints")
        if context.raw_start_date is not None and old_end is not None:
            observed_source_fingerprints = self._source_partition_fingerprints(
                context.raw_start_date,
                old_end,
            )
            if stored_source_fingerprints != dict(sorted(observed_source_fingerprints.items())):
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
        date_statistics: dict[str, Mapping[str, object]] = {}
        batches = _batch_dates(target_dates, self.settings.dataset_batch_size)
        reporter = _ProgressReporter(len(batches), self.show_progress, self.progress_callback)
        try:
            for batch_index, batch in enumerate(batches, start=1):
                result = self._build_batch(context, batch)
                _append_frame(candidate.history, result.history, HISTORY_COLUMNS)
                history_rows += len(result.history.index)
                date_statistics.update(result.date_statistics)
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
            date_statistics,
            history_rows,
            mode="full",
        )
        write_json(candidate.state, state)
        self._artifact_store().validate(candidate)
        self._install_full(candidate, build_dir)
        snapshot = self._artifact_store().validate_fast()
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
        date_statistics = _state_statistics(existing.state)
        latest_history_date = existing.latest_history_date
        batches = _batch_dates(pending, self.settings.dataset_batch_size)
        reporter = _ProgressReporter(len(batches), self.show_progress, self.progress_callback)
        history_delta_rows = 0
        try:
            for batch_index, batch in enumerate(batches, start=1):
                result = self._build_batch(context, batch)
                new_history, must_rebuild = _incremental_history(
                    result,
                    date_statistics,
                    latest_history_date,
                )
                if must_rebuild:
                    reporter.close()
                    _remove_directory(build_dir)
                    return self._build_full(context, target_dates)
                if not new_history.empty:
                    _append_frame(delta_path, new_history, HISTORY_COLUMNS)
                    history_delta_rows += len(new_history.index)
                    latest_history_date = _latest_frame_date(new_history)
                date_statistics.update(result.date_statistics)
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
        old_history_size = self.paths.history.stat().st_size
        daily_backup = build_dir / "old-daily.csv"
        state_backup = build_dir / "old-state.json"
        shutil.copy2(self.paths.daily, daily_backup)
        shutil.copy2(self.paths.state, state_backup)
        appended = False
        try:
            _append_csv_file(self.paths.history, delta_path)
            appended = delta_rows > 0
            processed_dates = tuple(sorted(set(processed).union(pending)))
            total_history_rows = existing.history_rows + delta_rows
            state = self._make_state(
                self.paths.history,
                candidate.daily,
                context,
                processed_dates,
                date_statistics,
                total_history_rows,
                mode="incremental",
            )
            write_json(candidate.state, state)
            self._artifact_store().validate_fast_files(
                self.paths.history,
                candidate.daily,
                candidate.state,
            )
            os.replace(candidate.daily, self.paths.daily)
            os.replace(candidate.state, self.paths.state)
        except BaseException as exc:
            if appended or self.paths.history.stat().st_size != old_history_size:
                _truncate_file(self.paths.history, old_history_size)
            _restore_file(daily_backup, self.paths.daily)
            _restore_file(state_backup, self.paths.state)
            if not isinstance(exc, Exception):
                raise
            raise DatasetBuildError("incremental dataset update failed") from exc
        else:
            _remove_directory(build_dir)

        snapshot = self._artifact_store().validate_fast()
        return _result_from_snapshot(self.paths, snapshot, "incremental")

    def _build_batch(
        self,
        context: _MarketContext,
        signal_dates: tuple[date, ...],
    ) -> DatasetBatchResult:
        return build_dataset_batch(
            self.repository,
            context.calendar,
            context.stock_basic,
            signal_dates,
        )

    def _make_state(
        self,
        history_path: Path,
        daily_path: Path,
        context: _MarketContext,
        processed_dates: Sequence[date],
        date_statistics: Mapping[str, Mapping[str, object]],
        history_rows: int,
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
            date_statistics=date_statistics,
            source_partition_fingerprints=context.source_partition_fingerprints,
            history_rows=history_rows,
            latest_history_date=_latest_history_date(date_statistics),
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
        except BaseException as exc:
            for target in installed:
                if target not in backups:
                    with suppress(OSError):
                        target.unlink()
            for target, backup in backups.items():
                _restore_file(backup, target)
            if not isinstance(exc, Exception):
                raise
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


def _incremental_history(
    result: DatasetBatchResult,
    existing_statistics: Mapping[str, Mapping[str, object]],
    latest_history_date: date | None,
) -> tuple[pd.DataFrame, bool]:
    new_dates: list[str] = []
    for date_text, statistics in result.date_statistics.items():
        previous = existing_statistics.get(date_text)
        if previous is None:
            new_dates.append(date_text)
            continue
        if previous == statistics:
            continue
        date_value = date.fromisoformat(date_text)
        can_append = (
            _stat_count(previous, "history_rows") == 0
            and _stat_count(statistics, "history_rows") > 0
            and (latest_history_date is None or date_value > latest_history_date)
        )
        if not can_append:
            return pd.DataFrame(columns=list(HISTORY_COLUMNS)), True
        new_dates.append(date_text)
    selected = result.history.loc[
        result.history["signal_date"].astype("string").isin(new_dates)
    ].copy()
    return selected, False


def _state_statistics(
    state: Mapping[str, object],
) -> dict[str, Mapping[str, object]]:
    value = state.get("date_statistics")
    if not isinstance(value, dict):
        return {}
    return {
        str(name): statistics for name, statistics in value.items() if isinstance(statistics, dict)
    }


def _latest_history_date(statistics: Mapping[str, Mapping[str, object]]) -> date | None:
    values = [
        date.fromisoformat(name)
        for name, value in statistics.items()
        if _stat_count(value, "history_rows") > 0
    ]
    return max(values, default=None)


def _latest_frame_date(frame: pd.DataFrame) -> date | None:
    if frame.empty:
        return None
    value = pd.to_datetime(frame["signal_date"], errors="coerce").max()
    return value.date() if isinstance(value, pd.Timestamp) else None


def _stat_count(statistics: Mapping[str, object], name: str) -> int:
    value = statistics.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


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
