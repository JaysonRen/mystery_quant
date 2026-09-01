"""Incrementally maintain canonical historical and daily prediction CSV files."""

from __future__ import annotations

import hashlib
import heapq
import json
import os
import shutil
from dataclasses import asdict, dataclass
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Any, BinaryIO, cast
from uuid import uuid4

import pandas as pd
from tqdm.auto import tqdm  # type: ignore[import-untyped]  # tqdm has no bundled stubs.

from mystery_quant.constants import STOCK_DAILY_DATASET, STOCK_LIMIT_DATASET
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DataRepository
from mystery_quant.selection.limit_up_candidates import PROFIT_TARGET_COLUMN
from mystery_quant.selection.limit_up_dataset import (
    DATASET_COLUMNS,
    DATASET_CONTRACT_REVISION,
    FEATURE_DATASETS,
    DatasetBuildResult,
    LimitUpDatasetBuilder,
    validate_dataset_csv_header,
    write_dataset_csv_stream,
)

_HISTORY_NAME = "history_dataset.csv"
_DAILY_NAME = "daily.csv"
_STATE_NAME = "history_dataset.state.json"
_MERGE_RESERVE_BYTES = 2 * 1024**3


@dataclass(frozen=True)
class HistoryState:
    """Recoverable date-level state for the canonical history CSV."""

    contract_revision: int
    schema_fingerprint: str
    completed_dates: dict[str, int]
    total_rows: int
    positives: int
    file_size: int
    last_key: str | None


@dataclass(frozen=True)
class DatasetUpdateResult:
    """Summary of one unified history and daily update."""

    latest_date: date
    history_action: str
    missing_history_dates: tuple[date, ...]
    pending_label_dates: tuple[date, ...]
    missing_input_dates: dict[str, tuple[date, ...]]
    added_dates: int
    added_rows: int
    history_rows: int
    history_positives: int
    history_path: Path
    history_size_bytes: int
    daily: DatasetBuildResult


@dataclass(frozen=True)
class _ChunkSet:
    paths: tuple[Path, ...]
    rows_by_date: dict[str, int]
    rows: int
    positives: int


@dataclass(frozen=True)
class _RebuildCheckpoint:
    """Durable progress for one in-place historical CSV rebuild."""

    temporary_path: str
    state: HistoryState


class LimitUpDatasetWorkflow:
    """Coordinate date coverage, history updates, and latest-date export."""

    def __init__(
        self,
        repository: DataRepository,
        *,
        batch_size: int = 20,
        buy_commission_rate: float = 0.0003,
        sell_commission_rate: float = 0.0003,
        sell_stamp_tax_rate: float = 0.001,
        transfer_fee_rate: float = 0.00001,
        holding_trading_days: int = 3,
        target_net_return: float = 0.05,
        show_progress: bool = False,
    ) -> None:
        self.repository = repository
        self.builder = LimitUpDatasetBuilder(
            repository,
            batch_size=batch_size,
            buy_commission_rate=buy_commission_rate,
            sell_commission_rate=sell_commission_rate,
            sell_stamp_tax_rate=sell_stamp_tax_rate,
            transfer_fee_rate=transfer_fee_rate,
            holding_trading_days=holding_trading_days,
            target_net_return=target_net_return,
        )
        self.show_progress = show_progress

    def run(self, output_dir: Path) -> DatasetUpdateResult:
        """Update canonical history and daily files from read-only raw data.

        Args:
            output_dir: Versioned dataset output directory.

        Returns:
            Coverage findings and installed file summaries.

        Raises:
            DataError: If no market trading date is available.
            OSError: If output files cannot be safely installed.
            ValueError: If an existing or generated CSV violates the contract.
        """
        trading_dates = self.repository.get_trading_dates()
        if not trading_dates:
            raise DataError("stock daily data is empty")
        output_dir.mkdir(parents=True, exist_ok=True)
        latest_date = trading_dates[-1]
        expected_history = trading_dates[:-4]
        partitions = self._partition_dates(trading_dates[0], latest_date)
        missing_inputs = {
            dataset: tuple(value for value in trading_dates if value not in values)
            for dataset, values in partitions.items()
            if dataset != STOCK_DAILY_DATASET
        }
        next_dates = dict(pairwise(trading_dates))
        sell_dates = {
            trading_dates[index]: trading_dates[index + 4]
            for index in range(len(trading_dates) - 4)
        }
        limit_dates = partitions[STOCK_LIMIT_DATASET]
        st_coverage_start, _ = self.repository.get_date_bounds("raw.stock_st")
        buildable = tuple(
            value
            for value in expected_history
            if next_dates[value] in limit_dates
            and sell_dates.get(value) in limit_dates
            and _is_universe_partition_ready(value, limit_dates, st_coverage_start)
        )
        pending_labels = tuple(
            value for value in expected_history if value not in buildable
        ) + tuple(trading_dates[-4:])
        history_path = output_dir / _HISTORY_NAME
        state_path = output_dir / _STATE_NAME
        state, requires_rebuild = _load_history_state(history_path, state_path)
        missing_history = tuple(
            value for value in buildable if value.isoformat() not in state.completed_dates
        )
        action, state, added_rows = self._update_history(
            history_path,
            state_path,
            state,
            buildable,
            missing_history,
            trading_dates,
            requires_rebuild,
        )
        daily = self.builder.build_daily(latest_date, output_dir / _DAILY_NAME)
        return DatasetUpdateResult(
            latest_date=latest_date,
            history_action=action,
            missing_history_dates=missing_history,
            pending_label_dates=pending_labels,
            missing_input_dates=missing_inputs,
            added_dates=len(buildable) if action == "rebuilt" else len(missing_history),
            added_rows=added_rows,
            history_rows=state.total_rows,
            history_positives=state.positives,
            history_path=history_path,
            history_size_bytes=state.file_size,
            daily=daily,
        )

    def _partition_dates(self, start_date: date, end_date: date) -> dict[str, set[date]]:
        return {
            dataset: set(self.repository.get_partition_dates(dataset, start_date, end_date))
            for dataset in FEATURE_DATASETS
        }

    def _update_history(
        self,
        history_path: Path,
        state_path: Path,
        state: HistoryState,
        buildable: tuple[date, ...],
        missing_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
        requires_rebuild: bool,
    ) -> tuple[str, HistoryState, int]:
        if requires_rebuild or not history_path.exists():
            rebuilt = self._rebuild_history(history_path, buildable, trading_dates)
            _write_history_state(state_path, rebuilt)
            return "rebuilt", rebuilt, rebuilt.total_rows
        if not missing_dates:
            return "unchanged", state, 0
        chunks = self._build_chunks(history_path.parent, missing_dates, trading_dates)
        try:
            is_append = _can_append(state, missing_dates)
            if is_append:
                _append_chunks(history_path, chunks.paths)
                action = "appended"
            else:
                _merge_history(history_path, chunks.paths, show_progress=self.show_progress)
                action = "merged"
            completed = {**state.completed_dates, **chunks.rows_by_date}
            updated = _state_for_file(
                history_path,
                completed,
                state.total_rows + chunks.rows,
                state.positives + chunks.positives,
            )
            _write_history_state(state_path, updated)
            return action, updated, chunks.rows
        finally:
            for path in chunks.paths:
                path.unlink(missing_ok=True)

    def _rebuild_history(
        self,
        history_path: Path,
        signal_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
    ) -> HistoryState:
        lock_path = _rebuild_lock_path(history_path)
        with _RebuildLock(lock_path):
            temporary, checkpoint = _open_rebuild(history_path, signal_dates, self.show_progress)
            state = checkpoint.state
            remaining = tuple(
                value for value in signal_dates if value.isoformat() not in state.completed_dates
            )
            progress = tqdm(
                total=len(signal_dates),
                initial=len(signal_dates) - len(remaining),
                desc="Building history dataset",
                unit="day",
                disable=not self.show_progress,
            )
            try:
                with temporary.open("a", encoding="utf-8", newline="") as stream:
                    for batch_dates, frame in self._built_batches(remaining, trading_dates):
                        write_dataset_csv_stream(frame, stream, include_header=False)
                        stream.flush()
                        os.fsync(stream.fileno())
                        counts = _rows_by_date(frame, batch_dates)
                        state = _updated_state(temporary, state, counts, frame)
                        _write_rebuild_checkpoint(
                            _rebuild_checkpoint_path(temporary), temporary, state
                        )
                        progress.update(len(batch_dates))
                        progress.set_postfix(
                            date=f"{batch_dates[0]}..{batch_dates[-1]}",
                            rows=state.total_rows,
                            size=f"{state.file_size / 1024**3:.2f}GiB",
                        )
                validate_dataset_csv_header(temporary)
                installed = _state_for_file(
                    temporary, state.completed_dates, state.total_rows, state.positives
                )
                os.replace(temporary, history_path)
                _rebuild_checkpoint_path(temporary).unlink(missing_ok=True)
                return _state_for_file(
                    history_path,
                    installed.completed_dates,
                    installed.total_rows,
                    installed.positives,
                )
            finally:
                progress.close()

    def _build_chunks(
        self,
        output_dir: Path,
        signal_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
    ) -> _ChunkSet:
        paths: list[Path] = []
        rows_by_date: dict[str, int] = {}
        rows = 0
        positives = 0
        progress = tqdm(
            total=len(signal_dates),
            desc="Building history chunks",
            unit="day",
            disable=not self.show_progress,
        )
        try:
            for batch_dates, frame in self._built_batches(signal_dates, trading_dates):
                rows_by_date.update(_rows_by_date(frame, batch_dates))
                rows += len(frame.index)
                positives += int(frame[PROFIT_TARGET_COLUMN].sum())
                if not frame.empty:
                    path = output_dir / f".history-chunk-{uuid4().hex}.csv"
                    with path.open("w", encoding="utf-8", newline="") as stream:
                        write_dataset_csv_stream(frame, stream, include_header=True)
                    paths.append(path)
                progress.update(len(batch_dates))
        except (OSError, ValueError):
            for path in paths:
                path.unlink(missing_ok=True)
            raise
        finally:
            progress.close()
        return _ChunkSet(tuple(paths), rows_by_date, rows, positives)

    def _built_batches(
        self,
        signal_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
    ) -> Any:
        for run in _consecutive_runs(signal_dates, trading_dates):
            history_tail: dict[str, pd.DataFrame] | None = None
            for batch_dates in _batches(run, self.builder.batch_size):
                result = self.builder.build_batch(
                    batch_dates,
                    trading_dates,
                    include_labels=True,
                    history_tail=history_tail,
                )
                history_tail = result.history_tail
                yield batch_dates, result.frame


def _load_history_state(
    history_path: Path,
    state_path: Path,
) -> tuple[HistoryState, bool]:
    if not history_path.exists():
        return _empty_state(), True
    try:
        validate_dataset_csv_header(history_path)
    except ValueError:
        return _empty_state(), True
    if state_path.exists():
        try:
            state = _read_history_state(state_path)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            state = None
        if state is not None:
            if state.contract_revision != DATASET_CONTRACT_REVISION:
                return _empty_state(), True
            if _state_matches_file(state, history_path):
                return state, False
    return _scan_history_state(history_path), False


def _read_history_state(path: Path) -> HistoryState:
    with path.open("r", encoding="utf-8") as stream:
        payload = cast(dict[str, Any], json.load(stream))
    return HistoryState(
        contract_revision=int(payload["contract_revision"]),
        schema_fingerprint=str(payload["schema_fingerprint"]),
        completed_dates={str(key): int(value) for key, value in payload["completed_dates"].items()},
        total_rows=int(payload["total_rows"]),
        positives=int(payload["positives"]),
        file_size=int(payload["file_size"]),
        last_key=None if payload["last_key"] is None else str(payload["last_key"]),
    )


def _write_history_state(path: Path, state: HistoryState) -> None:
    temporary = _temporary_path(path, "state")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(asdict(state), stream, ensure_ascii=True, sort_keys=True, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _rebuild_checkpoint_path(temporary: Path) -> Path:
    return temporary.with_name(f"{temporary.name}.checkpoint.json")


def _rebuild_lock_path(history_path: Path) -> Path:
    return history_path.with_name(f".{history_path.name}.rebuild.lock")


class _RebuildLock:
    """Prevent two rebuild commands from taking ownership of one temporary CSV."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> None:
        try:
            with self.path.open("x", encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
        except FileExistsError as exc:
            raise OSError("another dataset rebuild is active; refusing resume") from exc

    def __exit__(self, *_: object) -> None:
        self.path.unlink(missing_ok=True)


def _write_rebuild_checkpoint(path: Path, temporary: Path, state: HistoryState) -> None:
    payload = {"temporary_path": str(temporary), "state": asdict(state)}
    _write_json_atomic(path, payload)


def _read_rebuild_checkpoint(path: Path) -> _RebuildCheckpoint:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("state"), dict):
        raise ValueError("rebuild checkpoint is invalid")
    state_payload = cast(dict[str, Any], payload["state"])
    state = HistoryState(
        contract_revision=int(state_payload["contract_revision"]),
        schema_fingerprint=str(state_payload["schema_fingerprint"]),
        completed_dates={
            str(key): int(value) for key, value in state_payload["completed_dates"].items()
        },
        total_rows=int(state_payload["total_rows"]),
        positives=int(state_payload["positives"]),
        file_size=int(state_payload["file_size"]),
        last_key=None if state_payload["last_key"] is None else str(state_payload["last_key"]),
    )
    return _RebuildCheckpoint(str(payload["temporary_path"]), state)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = _temporary_path(path, "state")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=True, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _open_rebuild(
    history_path: Path, signal_dates: tuple[date, ...], show_progress: bool
) -> tuple[Path, _RebuildCheckpoint]:
    candidates = tuple(history_path.parent.glob(f".{history_path.name}.rebuild.*.tmp"))
    if len(candidates) > 1:
        raise OSError("multiple rebuild temporary files found; refusing automatic resume")
    if not candidates:
        temporary = _temporary_path(history_path, "rebuild")
        with temporary.open("w", encoding="utf-8", newline="") as stream:
            stream.write(",".join(DATASET_COLUMNS) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        state = _empty_state()
        _write_rebuild_checkpoint(_rebuild_checkpoint_path(temporary), temporary, state)
        return temporary, _RebuildCheckpoint(str(temporary), state)
    temporary = candidates[0]
    checkpoint_path = _rebuild_checkpoint_path(temporary)
    if checkpoint_path.exists():
        checkpoint = _read_rebuild_checkpoint(checkpoint_path)
        if (
            Path(checkpoint.temporary_path) != temporary
            or checkpoint.state.contract_revision != DATASET_CONTRACT_REVISION
            or checkpoint.state.schema_fingerprint != _schema_fingerprint()
            or not _state_matches_file(checkpoint.state, temporary)
        ):
            raise ValueError("rebuild checkpoint does not match temporary dataset")
        return temporary, checkpoint
    state = _adopt_legacy_rebuild(temporary, set(signal_dates), show_progress)
    _write_rebuild_checkpoint(checkpoint_path, temporary, state)
    return temporary, _RebuildCheckpoint(str(temporary), state)


def _adopt_legacy_rebuild(
    temporary: Path, expected_dates: set[date], show_progress: bool
) -> HistoryState:
    """Discard the final date because an older process had no durable batch checkpoint."""
    validate_dataset_csv_header(temporary)
    completed: dict[str, int] = {}
    total_rows = 0
    positives = 0
    previous_key: tuple[bytes, bytes] | None = None
    current_date: bytes | None = None
    current_start = 0
    current_rows = 0
    current_positives = 0
    progress = tqdm(
        total=temporary.stat().st_size,
        desc="Checking interrupted history",
        unit="B",
        unit_scale=True,
        disable=not show_progress,
    )
    try:
        with temporary.open("r+b") as stream:
            stream.readline()
            while True:
                position = stream.tell()
                line = stream.readline()
                if not line:
                    break
                if not line.endswith(b"\n"):
                    break
                signal_date, ts_code, _ = _line_fields(line)
                key = (signal_date, ts_code)
                if previous_key is not None and key <= previous_key:
                    raise ValueError("rebuild temporary CSV keys are not unique and sorted")
                parsed_date = date.fromisoformat(signal_date.decode("ascii"))
                if parsed_date not in expected_dates:
                    raise ValueError("rebuild temporary CSV contains an unexpected signal date")
                if current_date is not None and signal_date != current_date:
                    completed[current_date.decode("ascii")] = current_rows
                    total_rows += current_rows
                    positives += current_positives
                    current_start = position
                    current_rows = 0
                    current_positives = 0
                if current_date is None:
                    current_start = position
                current_date = signal_date
                current_rows += 1
                target = _line_profit_target(line)
                if target in (b"0", b"1"):
                    current_positives += int(target)
                previous_key = key
                progress.update(len(line))
            if current_date is not None:
                stream.truncate(current_start)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        progress.close()
    return _state_for_file(temporary, completed, total_rows, positives)


def _updated_state(
    temporary: Path, state: HistoryState, counts: dict[str, int], frame: pd.DataFrame
) -> HistoryState:
    return _state_for_file(
        temporary,
        {**state.completed_dates, **counts},
        state.total_rows + len(frame.index),
        state.positives + int(frame[PROFIT_TARGET_COLUMN].sum()),
    )


def _scan_history_state(path: Path) -> HistoryState:
    completed: dict[str, int] = {}
    total_rows = 0
    positives = 0
    previous_key: tuple[bytes, bytes] | None = None
    with path.open("rb") as stream:
        header = stream.readline().decode("utf-8").rstrip("\r\n").split(",")
        if tuple(header) != DATASET_COLUMNS:
            raise ValueError("dataset CSV header does not match the feature registry")
        for line in stream:
            signal_date, ts_code, _target = _line_fields(line)
            key = (signal_date, ts_code)
            if previous_key is not None and key <= previous_key:
                raise ValueError("history CSV keys are not unique and sorted")
            date_text = signal_date.decode("ascii")
            completed[date_text] = completed.get(date_text, 0) + 1
            total_rows += 1
            profit_target = _line_profit_target(line)
            if profit_target in (b"0", b"1"):
                positives += int(profit_target)
            previous_key = key
    return _state_for_file(path, completed, total_rows, positives)


def _state_for_file(
    path: Path,
    completed_dates: dict[str, int],
    total_rows: int,
    positives: int,
) -> HistoryState:
    return HistoryState(
        contract_revision=DATASET_CONTRACT_REVISION,
        schema_fingerprint=_schema_fingerprint(),
        completed_dates=dict(sorted(completed_dates.items())),
        total_rows=total_rows,
        positives=positives,
        file_size=path.stat().st_size,
        last_key=_last_data_key(path),
    )


def _empty_state() -> HistoryState:
    return HistoryState(
        DATASET_CONTRACT_REVISION,
        _schema_fingerprint(),
        {},
        0,
        0,
        0,
        None,
    )


def _state_matches_file(state: HistoryState, path: Path) -> bool:
    return (
        state.schema_fingerprint == _schema_fingerprint()
        and state.file_size == path.stat().st_size
        and state.last_key == _last_data_key(path)
    )


def _schema_fingerprint() -> str:
    contract = f"{DATASET_CONTRACT_REVISION}\0" + "\0".join(DATASET_COLUMNS)
    return hashlib.sha256(contract.encode("utf-8")).hexdigest()


def _can_append(state: HistoryState, missing_dates: tuple[date, ...]) -> bool:
    if not state.completed_dates:
        return True
    last_completed = max(date.fromisoformat(value) for value in state.completed_dates)
    return all(value > last_completed for value in missing_dates)


def _is_universe_partition_ready(
    signal_date: date,
    limit_dates: set[date],
    st_coverage_start: date | None,
) -> bool:
    return (
        st_coverage_start is not None and signal_date >= st_coverage_start
    ) or signal_date in limit_dates


def _append_chunks(history_path: Path, chunk_paths: tuple[Path, ...]) -> None:
    if not chunk_paths:
        return
    original_size = history_path.stat().st_size
    try:
        with history_path.open("r+b") as output:
            output.seek(0, os.SEEK_END)
            for path in chunk_paths:
                with path.open("rb") as source:
                    source.readline()
                    shutil.copyfileobj(source, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
    except OSError:
        with history_path.open("r+b") as output:
            output.truncate(original_size)
        raise


def _merge_history(
    history_path: Path, chunk_paths: tuple[Path, ...], *, show_progress: bool = False
) -> None:
    if not chunk_paths:
        return
    chunk_size = sum(path.stat().st_size for path in chunk_paths)
    required = history_path.stat().st_size + chunk_size + _MERGE_RESERVE_BYTES
    if shutil.disk_usage(history_path.parent).free < required:
        raise OSError("insufficient disk space for atomic history merge")
    temporary = _temporary_path(history_path, "merge")
    streams: list[BinaryIO] = []
    progress = tqdm(
        total=history_path.stat().st_size + chunk_size,
        desc="Merging history dataset",
        unit="B",
        unit_scale=True,
        disable=not show_progress,
    )
    pending_bytes = 0
    try:
        source_paths = (history_path, *chunk_paths)
        streams = [path.open("rb") for path in source_paths]
        for stream in streams:
            stream.readline()
        heap: list[tuple[tuple[bytes, bytes], int, bytes]] = []
        for index, stream in enumerate(streams):
            line = stream.readline()
            if line:
                signal_date, ts_code, _ = _line_fields(line)
                heapq.heappush(heap, ((signal_date, ts_code), index, line))
        previous_key: tuple[bytes, bytes] | None = None
        with temporary.open("wb") as output:
            output.write((",".join(DATASET_COLUMNS) + "\n").encode("utf-8"))
            while heap:
                key, index, line = heapq.heappop(heap)
                if previous_key is not None and key <= previous_key:
                    raise ValueError("history merge encountered duplicate or unsorted keys")
                output.write(line)
                pending_bytes += len(line)
                if pending_bytes >= 1024 * 1024:
                    progress.update(pending_bytes)
                    pending_bytes = 0
                previous_key = key
                next_line = streams[index].readline()
                if next_line:
                    signal_date, ts_code, _ = _line_fields(next_line)
                    heapq.heappush(heap, ((signal_date, ts_code), index, next_line))
            output.flush()
            os.fsync(output.fileno())
        if pending_bytes:
            progress.update(pending_bytes)
        for stream in streams:
            stream.close()
        streams.clear()
        os.replace(temporary, history_path)
    except (OSError, ValueError):
        temporary.unlink(missing_ok=True)
        raise
    finally:
        progress.close()
        for stream in streams:
            stream.close()


def _rows_by_date(frame: pd.DataFrame, dates: tuple[date, ...]) -> dict[str, int]:
    if frame.empty:
        return {value.isoformat(): 0 for value in dates}
    counts = frame["signal_date"].dt.date.value_counts().to_dict()
    return {value.isoformat(): int(counts.get(value, 0)) for value in dates}


def _consecutive_runs(
    signal_dates: tuple[date, ...],
    trading_dates: tuple[date, ...],
) -> tuple[tuple[date, ...], ...]:
    if not signal_dates:
        return ()
    positions = {value: index for index, value in enumerate(trading_dates)}
    runs: list[list[date]] = []
    for value in signal_dates:
        if not runs or positions[value] != positions[runs[-1][-1]] + 1:
            runs.append([value])
        else:
            runs[-1].append(value)
    return tuple(tuple(run) for run in runs)


def _batches(values: tuple[date, ...], size: int) -> tuple[tuple[date, ...], ...]:
    return tuple(values[index : index + size] for index in range(0, len(values), size))


def _line_fields(line: bytes) -> tuple[bytes, bytes, bytes]:
    fields = line.rstrip(b"\r\n").split(b",", maxsplit=3)
    if len(fields) != 4:
        raise ValueError("dataset CSV row has too few columns")
    return fields[0], fields[1], fields[2]


def _line_profit_target(line: bytes) -> bytes:
    fields = line.rstrip(b"\r\n").split(b",", maxsplit=5)
    if len(fields) != 6:
        raise ValueError("dataset CSV row has too few columns")
    return fields[4]


def _last_data_key(path: Path) -> str | None:
    last_line = _last_nonempty_line(path)
    header = ",".join(DATASET_COLUMNS).encode("utf-8")
    if last_line is None or last_line == header:
        return None
    signal_date, ts_code, _ = _line_fields(last_line)
    return f"{signal_date.decode('ascii')}|{ts_code.decode('ascii')}"


def _last_nonempty_line(path: Path) -> bytes | None:
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        position = stream.tell()
        buffer = b""
        while position > 0:
            read_size = min(64 * 1024, position)
            position -= read_size
            stream.seek(position)
            buffer = stream.read(read_size) + buffer
            lines = buffer.splitlines()
            if position == 0 or len(lines) > 1:
                return next((line for line in reversed(lines) if line), None)
    return None


def _temporary_path(path: Path, purpose: str) -> Path:
    return path.with_name(f".{path.name}.{purpose}.{uuid4().hex}.tmp")
