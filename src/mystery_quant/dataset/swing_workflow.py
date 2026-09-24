"""Repository-backed generation workflow for the independent swing dataset."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final, Literal

import pandas as pd
from loguru import logger

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.swing_labels import SWING_LABEL_COLUMNS, SwingLabelStream
from mystery_quant.factors.swing_features import SWING_FEATURE_COLUMNS, build_swing_features
from mystery_quant.selection.swing_contract import (
    SWING_MODEL_FEATURE_COLUMNS,
    swing_contract_hash,
    swing_round2_contract_hash,
    swing_semantic_hashes,
)
from mystery_quant.selection.swing_universe import _valid_ohlc
from mystery_quant.strategies.swing_policy import EntryPolicy, ExitPolicy, FeeSchedule
from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    AdaptiveChunkSizer,
    available_memory_bytes,
)
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

SwingBuildMode = Literal["full", "incremental"]

SOURCE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
LABEL_SOURCE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)

_SOURCE_WORKING_SET_MULTIPLIER: Final[float] = 2.0
_SIGNAL_OUTPUT_WORKING_SET_MULTIPLIER: Final[float] = 2.0
_LABEL_FORWARD_SESSIONS: Final[int] = 3


class SwingDatasetBuildError(RuntimeError):
    """Raised when a swing generation cannot be completed safely."""

    def __init__(self, message: str, *, stage: str = "unknown") -> None:
        super().__init__(message)
        self.stage = stage


@dataclass(frozen=True)
class SwingDatasetBuildResult:
    """Installed files and row counts for one swing dataset generation."""

    mode: SwingBuildMode
    generation_id: str
    root: Path
    features_path: Path
    labels_path: Path
    daily_path: Path
    calendar_path: Path
    market_context_path: Path
    source_summary_path: Path
    state_path: Path
    features_rows: int
    labels_rows: int
    daily_rows: int
    completed_signal_date: date | None
    mature_signal_dates: tuple[date, ...]


@dataclass
class _SourceLoadAudit:
    """Bounded audit counters for overlapping adaptive source windows."""

    rows_loaded: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    bytes_loaded: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    chunks_loaded: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    columns: dict[str, tuple[str, ...]] = field(default_factory=dict)
    digests: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    partition_stats: dict[str, dict[str, list[int]]] = field(
        default_factory=lambda: defaultdict(dict)
    )
    partition_seen: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    partition_hashes: dict[str, dict[str, str]] = field(default_factory=lambda: defaultdict(dict))

    def observe(self, dataset: str, frame: pd.DataFrame) -> None:
        """Record one source chunk before the next chunk is loaded."""
        self.rows_loaded[dataset] += len(frame.index)
        self.bytes_loaded[dataset] += int(frame.memory_usage(index=True, deep=True).sum())
        self.chunks_loaded[dataset] += 1
        self.columns[dataset] = tuple(str(column) for column in frame.columns)
        self.digests[dataset].append(_chunk_fingerprint(frame))
        if "trade_date" not in frame.columns:
            return
        dates = pd.to_datetime(frame["trade_date"], errors="coerce").dt.date
        row_hashes = pd.util.hash_pandas_object(frame, index=False).astype("uint64")
        for partition_date, values in row_hashes.groupby(dates, dropna=True):
            if not isinstance(partition_date, date):
                continue
            partition_key = partition_date.isoformat()
            if partition_key in self.partition_seen[dataset]:
                continue
            self.partition_seen[dataset].add(partition_key)
            stats = self.partition_stats[dataset].setdefault(partition_key, [0, 0])
            stats[0] += len(values)
            stats[1] += sum(int(value) for value in values.tolist())
            self.partition_hashes[dataset][partition_key] = _frame_fingerprint(
                frame.loc[dates.eq(partition_date)].copy()
            )

    def fingerprints(self) -> dict[str, str]:
        """Return stable audit digests for the chunks consumed by the workflow."""
        result: dict[str, str] = {}
        for dataset, values in sorted(self.digests.items()):
            if dataset in self.columns:
                payload = {
                    "columns": list(self.columns.get(dataset, ())),
                    "partition_hashes": self.partition_hashes[dataset],
                }
                result[dataset] = hashlib.sha256(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
            else:
                result[dataset] = hashlib.sha256(
                    "|".join(sorted(values)).encode("utf-8")
                ).hexdigest()
        return result

    def summary(self) -> dict[str, object]:
        """Return the bounded source-load evidence written with the generation."""
        return {
            dataset: {
                "rows": self.rows_loaded[dataset],
                "rows_loaded": self.rows_loaded[dataset],
                "bytes_loaded": self.bytes_loaded[dataset],
                "chunks_loaded": self.chunks_loaded[dataset],
                "columns": list(self.columns.get(dataset, ())),
                "partition_hashes": dict(sorted(self.partition_hashes[dataset].items())),
                "read_mode": "adaptive_overlapping_windows",
            }
            for dataset in sorted(self.rows_loaded)
        }


@dataclass(frozen=True)
class _SwingBuildFrames:
    """Spilled output files and bounded frames from one generation."""

    features_path: Path
    labels_path: Path
    daily: pd.DataFrame
    market_context: pd.DataFrame
    features_rows: int
    labels_rows: int


class SwingDatasetWorkflow:
    """Build ``short_swing_v1`` files using only the public raw repository API."""

    def __init__(
        self,
        repository: DataRepository,
        settings: Settings,
        *,
        output_root: Path | None = None,
    ) -> None:
        """Initialize the workflow.

        Args:
            repository: Read-only source of raw frames and partition evidence.
            settings: Project settings containing the nested swing contract.
            output_root: Optional override for the swing generation root.
        """
        self.repository = repository
        self.settings = settings
        configured_root = settings.swing.output_root
        self.root = resolve_project_path(output_root or configured_root)
        self.contract_id = settings.swing.contract_id
        self.contract_hash = (
            swing_round2_contract_hash(settings)
            if self.contract_id == "swing_round2_20260921"
            else swing_contract_hash(settings)
        )
        self.dataset_root = self.root / "datasets" / self.contract_hash

    def build(
        self,
        *,
        fresh: bool = False,
        start_date: date | None = None,
        end_date: date | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> SwingDatasetBuildResult:
        """Build a complete or incremental generation and atomically publish it.

        ``fresh=False`` records an incremental mode when a compatible pointer
        exists.  The current implementation rebuilds the bounded source frame
        in one generation; this keeps the source prefix and label maturity
        checks auditable while preserving the same atomic installation boundary.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        with SingleWriterLock(self.root / ".lock"):
            mode: SwingBuildMode = (
                "full" if fresh or not self._has_compatible_pointer() else "incremental"
            )
            logger.info(
                "swing-build loading context contract={} mode={} requested_range={}:{}",
                self.contract_id,
                mode,
                start_date or "default",
                end_date or "latest",
            )
            context = self._load_context(start_date, end_date)
            signal_dates = context.get("signal_dates")
            calendar = context.get("calendar")
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        task="swing-build",
                        stage="context",
                        completed=1,
                        total=1,
                        unit="load",
                        detail=(
                            f"signals={len(signal_dates) if isinstance(signal_dates, tuple) else 0}"
                        ),
                    )
                )
            logger.info(
                "swing-build started contract={} mode={} signals={} calendar_sessions={} "
                "source_range={}:{}",
                self.contract_id,
                mode,
                len(signal_dates) if isinstance(signal_dates, tuple) else 0,
                len(calendar) if isinstance(calendar, tuple) else 0,
                context.get("source_start"),
                context.get("source_end"),
            )
            generation_parent = self.dataset_root / "generations"
            generation_parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".swing-build-", dir=generation_parent))
            spill_root = staging / ".swing-spill"
            stage = "build_frames"
            try:
                build_frames, state = self._build_frames(
                    context,
                    mode,
                    spill_root,
                    progress_callback=progress_callback,
                )
                stage = "write_generation"
                generation_id = self._generation_id()
                final_dir = generation_parent / generation_id
                logger.info(
                    "swing-build writing generation={} features_rows={} labels_rows={}",
                    generation_id,
                    build_frames.features_rows,
                    build_frames.labels_rows,
                )
                self._write_generation(
                    staging,
                    build_frames,
                    state,
                    generation_id,
                    context,
                )
                stage = "install_generation"
                _remove_directory(spill_root)
                os.replace(staging, final_dir)
                stage = "publish_pointer"
                pointer = {
                    "contract_id": self.contract_id,
                    "contract_hash": state["contract_hash"],
                    "generation_id": generation_id,
                    "dataset_path": str(self.dataset_root.relative_to(self.root)),
                    "generation_path": str(final_dir.relative_to(self.root)),
                    "state_path": str((final_dir / "state.json").relative_to(self.root)),
                    "published_at": datetime.now(UTC).isoformat(),
                }
                _write_json_atomic(self._pointer_path(), pointer)
            except Exception as exc:
                _remove_directory(staging)
                logger.error("swing-build failed stage={} error_type={}", stage, type(exc).__name__)
                raise SwingDatasetBuildError(
                    "swing dataset generation failed",
                    stage=stage,
                ) from exc

        logger.info(
            "swing-build completed generation={} features_rows={} labels_rows={} "
            "completed_signal_date={}",
            generation_id,
            build_frames.features_rows,
            build_frames.labels_rows,
            state.get("completed_signal_date"),
        )
        return SwingDatasetBuildResult(
            mode=mode,
            generation_id=generation_id,
            root=self.root,
            features_path=final_dir / "features.csv",
            labels_path=final_dir / "labels.csv",
            daily_path=final_dir / "daily.csv",
            calendar_path=final_dir / "calendar.csv",
            market_context_path=final_dir / "market_context.csv",
            source_summary_path=final_dir / "source_summary.json",
            state_path=final_dir / "state.json",
            features_rows=build_frames.features_rows,
            labels_rows=build_frames.labels_rows,
            daily_rows=len(build_frames.daily.index),
            completed_signal_date=_state_date(state, "completed_signal_date"),
            mature_signal_dates=_state_dates(state, "mature_signal_dates"),
        )

    def run(
        self,
        *,
        fresh: bool = False,
        start_date: date | None = None,
        end_date: date | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> SwingDatasetBuildResult:
        """Alias for :meth:`build` used by repository workflows."""
        return self.build(
            fresh=fresh,
            start_date=start_date,
            end_date=end_date,
            progress_callback=progress_callback,
        )

    def _load_context(
        self,
        start_date: date | None,
        end_date: date | None,
    ) -> dict[str, object]:
        raw_start, raw_end = self.repository.get_date_bounds(STOCK_DAILY_DATASET)
        if raw_start is None or raw_end is None:
            return {
                "calendar": (),
                "signal_dates": (),
                "source": {},
                "observations": {},
                "as_of_date": None,
                "source_start": raw_start,
                "source_end": raw_end,
            }
        requested_start = max(
            raw_start,
            start_date if start_date is not None else self.settings.swing.first_signal_date,
        )
        requested_end = min(raw_end, end_date or raw_end)
        if requested_start > requested_end:
            return {
                "calendar": (),
                "signal_dates": (),
                "source": {},
                "observations": {},
                "as_of_date": requested_end,
                "source_start": raw_start,
                "source_end": requested_end,
            }
        calendar = tuple(
            value
            for value in self.repository.get_trading_dates(
                start_date=raw_start, end_date=requested_end
            )
            if raw_start <= value <= requested_end
        )
        observations = {
            dataset: self.repository.get_partition_observations(dataset, raw_start, requested_end)
            for dataset in (STOCK_ST_DATASET, STOCK_SUSPEND_DATASET)
        }
        signal_dates = tuple(value for value in calendar if value >= requested_start)
        return {
            "calendar": calendar,
            "signal_dates": signal_dates,
            "source": {},
            "observations": observations,
            "as_of_date": requested_end,
            "source_start": raw_start,
            "source_end": requested_end,
        }

    def _read_source_frames(
        self,
        calendar: tuple[date, ...],
        start_date: date,
        end_date: date,
        audit: _SourceLoadAudit,
        datasets: Sequence[str] = SOURCE_DATASETS,
    ) -> dict[str, pd.DataFrame]:
        """Read one rolling source window with adaptive session batches."""
        result: dict[str, pd.DataFrame] = {}
        if not calendar:
            return {dataset: pd.DataFrame() for dataset in datasets}
        for dataset in datasets:
            parts: list[pd.DataFrame] = []
            max_batch = min(self.settings.memory.max_session_batch, len(calendar))
            config = _adaptive_config(
                self.settings,
                initial_units=min(self.settings.swing.batch_sessions, max_batch),
                max_units=max_batch,
            )
            sizer = AdaptiveChunkSizer(config, initial_bytes_per_unit=8 * 1024 * 1024)
            offset = 0
            while offset < len(calendar):
                units = min(sizer.next_units(), len(calendar) - offset)
                batch = calendar[offset : offset + units]
                batch_start = max(start_date, batch[0])
                batch_end = min(end_date, batch[-1])
                if batch_start > batch_end:
                    offset += units
                    continue
                frame = _frame_or_empty(self.repository.get_raw(dataset, batch_start, batch_end))
                audit.observe(dataset, frame)
                sizer.observe_frame(frame, units, multiplier=1.5)
                parts.append(frame)
                offset += units
            result[dataset] = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        return result

    def _build_frames(
        self,
        context: dict[str, object],
        mode: SwingBuildMode,
        spill_root: Path,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> tuple[_SwingBuildFrames, dict[str, object]]:
        calendar = context["calendar"]
        signal_dates = context["signal_dates"]
        observations = context["observations"]
        as_of_date = context["as_of_date"]
        if not isinstance(calendar, tuple) or not isinstance(signal_dates, tuple):
            raise ValueError("swing workflow context calendar is invalid")
        if not isinstance(observations, dict):
            raise ValueError("swing workflow source context is invalid")
        st_observations = _frame_or_empty(observations.get(STOCK_ST_DATASET))
        suspend_observations = _frame_or_empty(observations.get(STOCK_SUSPEND_DATASET))
        fees = FeeSchedule(
            commission_ppm=self.settings.swing.cost.commission_ppm,
            minimum_commission_cents=self.settings.swing.cost.minimum_commission_cents,
            transfer_ppm=self.settings.swing.cost.transfer_ppm,
            sell_stamp_ppm=self.settings.swing.cost.sell_stamp_ppm,
            impact_bps=self.settings.swing.cost.impact_bps,
        )

        spill_root.mkdir(parents=True, exist_ok=True)
        features_path = spill_root / "features.csv"
        labels_path = spill_root / "labels.csv"
        features_rows = 0
        labels_rows = 0
        wrote_features = False
        wrote_labels = False
        market_context_parts: list[pd.DataFrame] = []
        market_context_history = pd.DataFrame()
        daily_frame = pd.DataFrame(columns=list(SWING_FEATURE_COLUMNS))
        mature_signal_dates: set[date] = set()
        pending_label_keys: list[str] = []
        source_audit = _SourceLoadAudit()
        history_prefix: dict[str, int] = {}
        history_cursor = 0
        signal_positions = {value: index for index, value in enumerate(calendar)}
        max_lookback = max(25, self.settings.swing.universe.minimum_observed_bars)
        signal_config = _adaptive_config(
            self.settings,
            initial_units=min(self.settings.swing.batch_sessions, len(signal_dates))
            if signal_dates
            else 1,
            max_units=min(self.settings.memory.max_session_batch, len(signal_dates))
            if signal_dates
            else 1,
        )
        signal_sizer = AdaptiveChunkSizer(signal_config, initial_bytes_per_unit=64 * 1024 * 1024)
        source_budget_bytes = 0
        block_count = 0
        signal_batches: list[dict[str, object]] = []
        cursor = 0
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    task="swing-build",
                    stage="features",
                    completed=0,
                    total=len(signal_dates),
                    unit="session",
                    detail="preparing source windows",
                )
            )
        while cursor < len(signal_dates):
            available_for_signal = max(available_memory_bytes() - source_budget_bytes, 0)
            block_size = min(
                signal_sizer.next_units(available_bytes=available_for_signal),
                len(signal_dates) - cursor,
            )
            block_dates = signal_dates[cursor : cursor + block_size]
            signal_batches.append(
                {
                    "physical_batch_id": block_count,
                    "offset_start": cursor,
                    "offset_end": cursor + len(block_dates),
                    "start_date": block_dates[0],
                    "end_date": block_dates[-1],
                    "session_count": len(block_dates),
                }
            )
            first = signal_positions[block_dates[0]]
            last = signal_positions[block_dates[-1]]
            window_start = max(0, first - max_lookback)
            window_end = min(len(calendar) - 1, last + 1 + _LABEL_FORWARD_SESSIONS)
            if history_cursor < window_start:
                prefix_calendar = calendar[history_cursor:window_start]
                logger.info(
                    "swing-build loading history prefix dates={}:{} sessions={}",
                    prefix_calendar[0] if prefix_calendar else "none",
                    prefix_calendar[-1] if prefix_calendar else "none",
                    len(prefix_calendar),
                )
                prefix_daily = self._read_daily_prefix(
                    prefix_calendar,
                    source_audit,
                )
                _update_history_prefix(history_prefix, prefix_daily)
                history_cursor = window_start
            window_calendar = calendar[window_start : window_end + 1]
            logger.info(
                "swing-build loading source window block={} signal_progress={}/{} "
                "dates={}:{} sessions={}",
                block_count + 1,
                cursor + 1,
                len(signal_dates),
                window_calendar[0],
                window_calendar[-1],
                len(window_calendar),
            )
            source = self._read_source_frames(
                window_calendar,
                window_calendar[0],
                window_calendar[-1],
                source_audit,
            )
            daily = _frame_or_empty(source.get(STOCK_DAILY_DATASET))
            daily_basic = _frame_or_empty(source.get(STOCK_DAILY_BASIC_DATASET))
            adj_factor = _frame_or_empty(source.get(STOCK_ADJ_FACTOR_DATASET))
            stock_limit = _frame_or_empty(source.get(STOCK_LIMIT_DATASET))
            stock_st = _frame_or_empty(source.get(STOCK_ST_DATASET))
            stock_suspend = _frame_or_empty(source.get(STOCK_SUSPEND_DATASET))
            features = build_swing_features(
                daily,
                daily_basic,
                adj_factor,
                stock_limit,
                window_calendar,
                stock_st=stock_st,
                stock_st_observations=st_observations,
                output_dates=block_dates,
                minimum_price_cents=self.settings.swing.universe.minimum_price_cents,
                minimum_observed_bars=self.settings.swing.universe.minimum_observed_bars,
                median_amount_20_yuan=self.settings.swing.universe.median_amount_20_yuan,
                signal_amount_yuan=self.settings.swing.universe.signal_amount_yuan,
                distance_to_upper_min=self.settings.swing.universe.distance_to_upper_min,
                market_return_coverage_min=self.settings.swing.universe.market_return_coverage_min,
                history_prefix=history_prefix,
                market_context_prefix=market_context_history,
            )
            features = _ordered_output_frame(features, SWING_FEATURE_COLUMNS)
            _append_frame(
                features_path,
                features,
                SWING_FEATURE_COLUMNS,
                write_header=not wrote_features,
            )
            wrote_features = True
            features_rows += len(features.index)
            context_part = _market_context_frame(features, block_dates)
            market_context_parts.append(context_part)
            market_context_history = pd.concat(
                [market_context_history, context_part], ignore_index=True
            ).drop_duplicates("signal_date", keep="last")
            if block_dates[-1] == signal_dates[-1]:
                daily_frame = _latest_signal_frame(features)
            source_bytes = sum(
                int(frame.memory_usage(index=True, deep=True).sum()) for frame in source.values()
            )
            output_bytes = int(features.memory_usage(index=True, deep=True).sum())
            signal_sizer.observe(
                max(int(output_bytes * _SIGNAL_OUTPUT_WORKING_SET_MULTIPLIER), 1),
                len(block_dates),
            )
            source_budget_bytes = int(source_bytes * _SOURCE_WORKING_SET_MULTIPLIER)
            block_count += 1
            cursor += block_size
            detail = (
                f"date={block_dates[-1].isoformat()} rows={features_rows} "
                f"batch_sessions={len(block_dates)}"
            )
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        task="swing-build",
                        stage="features",
                        completed=cursor,
                        total=len(signal_dates),
                        unit="session",
                        detail=detail,
                    )
                )
            if block_count == 1 or block_count % 10 == 0 or cursor == len(signal_dates):
                logger.info(
                    "swing-build features progress={}/{} date={} rows={}",
                    cursor,
                    len(signal_dates),
                    block_dates[-1],
                    features_rows,
                )
            del (
                source,
                daily,
                daily_basic,
                adj_factor,
                stock_limit,
                stock_st,
                stock_suspend,
                features,
            )

        entry_policy = EntryPolicy(
            gap_min=self.settings.swing.entry.gap_min,
            gap_max=self.settings.swing.entry.gap_max,
        )
        exit_policy = ExitPolicy(
            close_stop_return=self.settings.swing.exit.close_stop_return,
            close_take_return=self.settings.swing.exit.close_take_return,
            no_progress_after_one_night=self.settings.swing.exit.no_progress_after_one_night,
            maximum_planned_nights=self.settings.swing.exit.maximum_planned_nights,
        )
        if calendar:
            label_reader = _SignalRowsReader(
                features_path,
                chunksize=_label_signal_chunk_size(self.settings),
            )
            label_writer = _LabelPartWriter(spill_root / "label-parts")
            label_stream = SwingLabelStream(
                calendar,
                fees=fees,
                entry_policy=entry_policy,
                exit_policy=exit_policy,
                entry_budget_cents=self.settings.swing.portfolio.per_position_cash_cap_cents,
                lot_size=self.settings.swing.entry.lot_size,
                as_of_date=as_of_date if isinstance(as_of_date, date) else None,
                stock_st_observations=st_observations,
                stock_suspend_observations=suspend_observations,
            )
            label_batch_size = max(
                1,
                min(self.settings.swing.batch_sessions, self.settings.memory.max_session_batch),
            )
            label_rows_seen = 0
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        task="swing-build",
                        stage="labels",
                        completed=0,
                        total=len(calendar),
                        unit="session",
                        detail="preparing label windows",
                    )
                )
            try:
                for offset in range(0, len(calendar), label_batch_size):
                    batch_calendar = calendar[offset : offset + label_batch_size]
                    signal_rows = label_reader.take_until(batch_calendar[-1])
                    label_source = self._read_source_frames(
                        batch_calendar,
                        batch_calendar[0],
                        batch_calendar[-1],
                        source_audit,
                        datasets=LABEL_SOURCE_DATASETS,
                    )
                    batch_labels = label_stream.advance(
                        batch_calendar,
                        signal_rows,
                        _frame_or_empty(label_source.get(STOCK_DAILY_DATASET)),
                        _frame_or_empty(label_source.get(STOCK_LIMIT_DATASET)),
                        _frame_or_empty(label_source.get(STOCK_SUSPEND_DATASET)),
                        _frame_or_empty(label_source.get(STOCK_ADJ_FACTOR_DATASET)),
                        stock_st=_frame_or_empty(label_source.get(STOCK_ST_DATASET)),
                    )
                    label_writer.append(batch_labels)
                    label_rows_seen += len(batch_labels.index)
                    mature_signal_dates.update(_mature_signal_dates(batch_labels, as_of_date))
                    pending_label_keys.extend(_pending_label_keys(batch_labels, as_of_date))
                    completed_sessions = offset + len(batch_calendar)
                    detail = (
                        f"date={batch_calendar[-1].isoformat()} "
                        f"batch_rows={len(batch_labels.index)} rows_seen={label_rows_seen}"
                    )
                    if progress_callback is not None:
                        progress_callback(
                            ProgressUpdate(
                                task="swing-build",
                                stage="labels",
                                completed=completed_sessions,
                                total=len(calendar),
                                unit="session",
                                detail=detail,
                            )
                        )
                    if offset // label_batch_size % 25 == 0:
                        logger.info(
                            "swing-build labels progress={}/{} date={} rows_seen={}",
                            completed_sessions,
                            len(calendar),
                            batch_calendar[-1],
                            label_rows_seen,
                        )
                    del label_source, signal_rows, batch_labels

                tail_labels = label_stream.finish()
                label_writer.append(tail_labels)
                mature_signal_dates.update(_mature_signal_dates(tail_labels, as_of_date))
                pending_label_keys.extend(_pending_label_keys(tail_labels, as_of_date))
                del tail_labels
                if label_reader.has_pending:
                    raise ValueError(
                        "feature rows contain signal dates outside the trading calendar"
                    )
                source_fingerprints = source_audit.fingerprints()
                for name, value in observations.items():
                    source_fingerprints[f"observation::{name}"] = _frame_fingerprint(
                        _frame_or_empty(value)
                    )
                source_snapshot_id = hashlib.sha256(
                    json.dumps(
                        {
                            "source_start": context["source_start"],
                            "source_end": context["source_end"],
                            "calendar": [value.isoformat() for value in calendar],
                            "source_fingerprints": dict(sorted(source_fingerprints.items())),
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                        default=str,
                    ).encode("utf-8")
                ).hexdigest()
                logger.info(
                    "swing-build label spill merge starting parts={}", len(label_writer._paths)
                )
                labels_rows = label_writer.finish(
                    labels_path,
                    source_snapshot_id,
                    progress_callback=progress_callback,
                )
                wrote_labels = True
            finally:
                label_reader.close()
                _remove_directory(label_writer.root)

        if not wrote_features:
            _write_frame(
                features_path,
                pd.DataFrame(columns=SWING_FEATURE_COLUMNS),
                SWING_FEATURE_COLUMNS,
            )
        if not wrote_labels:
            _write_frame(
                labels_path,
                pd.DataFrame(columns=SWING_LABEL_COLUMNS),
                SWING_LABEL_COLUMNS,
            )
        market_context = _concat_market_context(market_context_parts)
        source_fingerprints = source_audit.fingerprints()
        source_summary = source_audit.summary()
        pending_label_keys = sorted(set(pending_label_keys))
        for name, value in observations.items():
            source_fingerprints[f"observation::{name}"] = _frame_fingerprint(_frame_or_empty(value))
        source_snapshot_id = hashlib.sha256(
            json.dumps(
                {
                    "source_start": context["source_start"],
                    "source_end": context["source_end"],
                    "calendar": [value.isoformat() for value in calendar],
                    "source_fingerprints": dict(sorted(source_fingerprints.items())),
                },
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            ).encode("utf-8")
        ).hexdigest()
        context["source_snapshot_id"] = source_snapshot_id
        context["source_summary"] = source_summary
        state = {
            "contract_id": self.contract_id,
            "contract_hash": self.contract_hash,
            "semantic_hashes": swing_semantic_hashes(
                self.settings,
                data_identity={"source_snapshot_id": source_snapshot_id},
            ),
            "mode": mode,
            "key_columns": ["signal_date", "ts_code"],
            "model_feature_columns": list(SWING_MODEL_FEATURE_COLUMNS),
            "feature_columns": list(SWING_FEATURE_COLUMNS),
            "label_columns": list(SWING_LABEL_COLUMNS),
            "processed_signal_dates": [value.isoformat() for value in signal_dates],
            "completed_signal_date": signal_dates[-1] if signal_dates else None,
            "mature_signal_dates": sorted(mature_signal_dates),
            "pending_label_keys": pending_label_keys,
            "source_start_date": context["source_start"],
            "source_end_date": context["source_end"],
            "as_of_date": as_of_date,
            "batch_sessions": self.settings.swing.batch_sessions,
            "source_fingerprints": dict(sorted(source_fingerprints.items())),
            "source_partition_hashes": {
                dataset: dict(sorted(values.items()))
                for dataset, values in sorted(source_audit.partition_hashes.items())
            },
            "source_snapshot_id": source_snapshot_id,
            "source_load_summary": source_summary,
            "chunking": {
                "algorithm": "adaptive_available_memory",
                "signal_blocks": block_count,
                "lookback_sessions": max_lookback,
                "label_forward_sessions": _LABEL_FORWARD_SESSIONS,
                "source_working_set_multiplier": _SOURCE_WORKING_SET_MULTIPLIER,
                "signal_output_working_set_multiplier": _SIGNAL_OUTPUT_WORKING_SET_MULTIPLIER,
                "memory": self.settings.memory.model_dump(mode="json"),
                "signal_batches": signal_batches,
            },
            "features_rows": features_rows,
            "labels_rows": labels_rows,
            "daily_rows": len(daily_frame.index),
            "computed_at": datetime.now(UTC).isoformat(),
            "availability_assumption": "eod_reconstruction",
            "entry_budget_cents": self.settings.swing.portfolio.per_position_cash_cap_cents,
            "entry_lot_size": self.settings.swing.entry.lot_size,
            "fee_schedule": {
                "commission_ppm": fees.commission_ppm,
                "minimum_commission_cents": fees.minimum_commission_cents,
                "transfer_ppm": fees.transfer_ppm,
                "sell_stamp_ppm": fees.sell_stamp_ppm,
                "impact_ppm": fees.impact_ppm,
            },
        }
        return (
            _SwingBuildFrames(
                features_path=features_path,
                labels_path=labels_path,
                daily=daily_frame,
                market_context=market_context,
                features_rows=features_rows,
                labels_rows=labels_rows,
            ),
            state,
        )

    def _read_daily_prefix(
        self,
        calendar: Sequence[date],
        audit: _SourceLoadAudit,
    ) -> pd.DataFrame:
        """Read only the not-yet-counted prefix used by global history state."""
        if not calendar:
            return pd.DataFrame()
        parts: list[pd.DataFrame] = []
        max_batch = min(self.settings.memory.max_session_batch, len(calendar))
        batch_size = max(1, min(self.settings.swing.batch_sessions, max_batch))
        for offset in range(0, len(calendar), batch_size):
            batch = calendar[offset : offset + batch_size]
            frame = _frame_or_empty(
                self.repository.get_raw(STOCK_DAILY_DATASET, batch[0], batch[-1])
            )
            audit.observe(STOCK_DAILY_DATASET, frame)
            parts.append(frame)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    def _has_compatible_pointer(self) -> bool:
        path = self._pointer_path()
        try:
            with path.open("r", encoding="utf-8") as stream:
                pointer = json.load(stream)
        except (OSError, ValueError, json.JSONDecodeError):
            return False
        return isinstance(pointer, dict) and pointer.get("contract_hash") == self.contract_hash

    def _pointer_path(self) -> Path:
        """Return the pointer owned by this contract namespace."""
        if self.contract_id == "swing_round2_20260921":
            return self.dataset_root / "current.json"
        return self.root / "current.json"

    def _write_generation(
        self,
        directory: Path,
        build_frames: _SwingBuildFrames,
        state: dict[str, object],
        generation_id: str,
        context: dict[str, object],
    ) -> None:
        _copy_file(build_frames.features_path, directory / "features.csv")
        _copy_file(build_frames.labels_path, directory / "labels.csv")
        _write_frame(directory / "daily.csv", build_frames.daily, SWING_FEATURE_COLUMNS)
        calendar = context.get("calendar")
        source = context.get("source")
        observations = context.get("observations")
        if not isinstance(calendar, tuple):
            raise ValueError("swing workflow calendar is invalid")
        if not isinstance(source, dict) or not isinstance(observations, dict):
            raise ValueError("swing workflow source summary is invalid")
        _write_frame(
            directory / "calendar.csv",
            _calendar_frame(calendar),
            ("session_date", "session_index", "calendar_source", "calendar_quality"),
        )
        _write_frame(
            directory / "market_context.csv",
            build_frames.market_context,
            (
                "signal_date",
                "market_return_1d",
                "market_return_5d",
                "market_breadth_ma20",
                "market_limit_down_ratio",
                "market_price_coverage",
            ),
        )
        _write_json(
            directory / "source_summary.json",
            _source_summary(context, state, source, observations),
        )
        state["generation_id"] = generation_id
        _write_json(directory / "state.json", state)
        _write_json(
            directory / "manifest.json",
            {
                "status": "completed",
                "contract_id": state["contract_id"],
                "contract_hash": state["contract_hash"],
                "generation_id": generation_id,
                "mode": state["mode"],
                "state_path": "state.json",
                "features_path": "features.csv",
                "labels_path": "labels.csv",
                "calendar_path": "calendar.csv",
                "source_summary_path": "source_summary.json",
                "features_rows": state["features_rows"],
                "labels_rows": state["labels_rows"],
                "completed_signal_date": state["completed_signal_date"],
                "source_fingerprints": state["source_fingerprints"],
                "computed_at": state["computed_at"],
            },
        )

    @staticmethod
    def _generation_id() -> str:
        return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _latest_signal_frame(features: pd.DataFrame) -> pd.DataFrame:
    if features.empty or "signal_date" not in features.columns:
        return features.iloc[0:0].copy()
    latest = features["signal_date"].max()
    return features.loc[features["signal_date"].eq(latest)].copy()


def _calendar_frame(calendar: tuple[date, ...]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "session_date": calendar,
            "session_index": range(len(calendar)),
            "calendar_source": "repository_trading_dates",
            "calendar_quality": "observed_calendar_only",
        }
    )


def _market_context_frame(features: pd.DataFrame, calendar: tuple[date, ...]) -> pd.DataFrame:
    columns = [
        "signal_date",
        "market_return_1d",
        "market_return_5d",
        "market_breadth_ma20",
        "market_limit_down_ratio",
        "market_price_coverage",
    ]
    result = pd.DataFrame({"signal_date": calendar})
    if not features.empty and set(columns).issubset(features.columns):
        context = features.loc[:, columns].drop_duplicates("signal_date")
        result = result.merge(context, on="signal_date", how="left", validate="one_to_one")
    return result.reindex(columns=columns)


def _source_summary(
    context: dict[str, object],
    state: dict[str, object],
    source: dict[str, object],
    observations: dict[str, object],
) -> dict[str, object]:
    fingerprints = state.get("source_fingerprints")
    fingerprint_map = fingerprints if isinstance(fingerprints, dict) else {}
    calendar = context.get("calendar")
    loaded_summary = context.get("source_summary")
    if isinstance(loaded_summary, dict):
        datasets = {
            name: {
                **value,
                "fingerprint": fingerprint_map.get(name),
            }
            for name, value in loaded_summary.items()
            if isinstance(name, str) and isinstance(value, dict)
        }
    else:
        datasets = {}
    if not datasets:
        for name, value in source.items():
            frame = _frame_or_empty(value)
            datasets[name] = {
                "rows": len(frame.index),
                "columns": [str(column) for column in frame.columns],
                "fingerprint": fingerprint_map.get(name),
            }
    observation_summary: dict[str, object] = {}
    for name, value in observations.items():
        frame = _frame_or_empty(value)
        observation_summary[name] = {
            "rows": len(frame.index),
            "columns": [str(column) for column in frame.columns],
            "fingerprint": fingerprint_map.get(f"observation::{name}"),
        }
    return {
        "source_start_date": context.get("source_start"),
        "source_end_date": context.get("source_end"),
        "as_of_date": context.get("as_of_date"),
        "calendar_rows": len(calendar) if isinstance(calendar, tuple) else 0,
        "calendar_quality": "observed_calendar_only",
        "datasets": datasets,
        "partition_observations": observation_summary,
    }


def _state_date(state: dict[str, object], name: str) -> date | None:
    value = state.get(name)
    if value is None:
        return None
    if not isinstance(value, date):
        raise ValueError(f"swing state date is invalid: {name}")
    return value


def _state_dates(state: dict[str, object], name: str) -> tuple[date, ...]:
    values = state.get(name)
    if not isinstance(values, list) or any(not isinstance(value, date) for value in values):
        raise ValueError(f"swing state dates are invalid: {name}")
    return tuple(values)


def _mature_signal_dates(labels: pd.DataFrame, as_of_date: object) -> list[date]:
    if labels.empty or not isinstance(as_of_date, date):
        return []
    cutoff = pd.Timestamp(as_of_date)
    deadline = pd.to_datetime(labels["nominal_h3_deadline"], errors="coerce")
    available = pd.to_datetime(labels["label_available_at"], errors="coerce")
    mask = deadline.le(cutoff) & available.le(cutoff)
    return sorted(set(labels.loc[mask.fillna(False), "signal_date"]))


def _pending_label_keys(labels: pd.DataFrame, as_of_date: object) -> list[str]:
    if labels.empty:
        return []
    if not isinstance(as_of_date, date):
        pending = labels
    else:
        cutoff = pd.Timestamp(as_of_date)
        deadline = pd.to_datetime(labels["nominal_h3_deadline"], errors="coerce")
        available = pd.to_datetime(labels["label_available_at"], errors="coerce")
        pending = labels.loc[deadline.gt(cutoff) | available.gt(cutoff) | deadline.isna()]
    return [
        f"{signal_date.isoformat()}|{ts_code}"
        for signal_date, ts_code in pending.loc[:, ["signal_date", "ts_code"]].itertuples(
            index=False, name=None
        )
    ]


def _source_fingerprints(
    source: dict[str, object], observations: dict[str, object]
) -> dict[str, str]:
    result: dict[str, str] = {}
    for name, value in source.items():
        frame = _frame_or_empty(value)
        result[name] = _frame_fingerprint(frame)
    for name, value in observations.items():
        frame = _frame_or_empty(value)
        result[f"observation::{name}"] = _frame_fingerprint(frame)
    return dict(sorted(result.items()))


def _frame_fingerprint(frame: pd.DataFrame) -> str:
    normalized = frame.copy()
    normalized.columns = [str(column) for column in normalized.columns]
    columns = list(normalized.columns)
    if columns:
        normalized = normalized.astype("string")
        normalized = normalized.sort_values(columns, kind="mergesort", na_position="first")
        payload = normalized.to_csv(index=False, lineterminator="\n")
    else:
        payload = ""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _chunk_fingerprint(frame: pd.DataFrame) -> str:
    """Hash one source chunk without making a sorted copy of its rows."""
    if frame.empty:
        payload = ",".join(str(column) for column in frame.columns).encode("utf-8")
    else:
        values = pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes()
        payload = ",".join(str(column) for column in frame.columns).encode("utf-8") + values
    return hashlib.sha256(payload).hexdigest()


def _frame_or_empty(value: object) -> pd.DataFrame:
    return value if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _update_history_prefix(prefix: dict[str, int], daily: pd.DataFrame) -> None:
    """Advance global valid-bar counts without counting duplicate source rows."""
    required = {"ts_code", "trade_date", "open", "high", "low", "close"}
    if not required.issubset(daily.columns):
        return
    frame = daily.loc[:, sorted(required)].copy()
    frame["ts_code"] = frame["ts_code"].astype("string").str.strip()
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], errors="coerce").dt.date
    frame = frame.dropna(subset=["ts_code", "trade_date"])
    frame = frame.sort_values(["trade_date", "ts_code"], kind="mergesort")
    frame = frame.drop_duplicates(["ts_code", "trade_date"], keep="last")
    valid = _valid_ohlc(frame)
    counts = frame.loc[valid].groupby("ts_code", sort=False).size()
    for ts_code, count_value in counts.items():
        code = str(ts_code)
        prefix[code] = prefix.get(code, 0) + int(count_value)


def _adaptive_config(
    settings: Settings,
    *,
    initial_units: int,
    max_units: int,
) -> AdaptiveChunkConfig:
    """Translate project memory settings into a bounded chunk controller."""
    memory = settings.memory
    bounded_max = max(1, max_units)
    bounded_initial = min(max(initial_units, 1), bounded_max)
    return AdaptiveChunkConfig(
        reserve_bytes=memory.reserve_mib * 1024 * 1024,
        target_fraction=memory.target_fraction,
        min_target_bytes=memory.min_target_mib * 1024 * 1024,
        max_target_bytes=memory.max_target_mib * 1024 * 1024,
        min_units=1,
        max_units=bounded_max,
        initial_units=bounded_initial,
    )


def _ordered_output_frame(frame: pd.DataFrame, columns: Sequence[str]) -> pd.DataFrame:
    """Order one bounded output block before it is appended to staging."""
    return (
        frame.reindex(columns=list(columns))
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


class _SignalRowsReader:
    """Read feature keys in bounded chunks while preserving date order."""

    def __init__(self, path: Path, *, chunksize: int) -> None:
        self._reader = pd.read_csv(
            path,
            usecols=["signal_date", "ts_code"],
            chunksize=chunksize,
        )
        self._buffer = pd.DataFrame(columns=["signal_date", "ts_code"])
        self._exhausted = False

    @property
    def has_pending(self) -> bool:
        """Return whether unread feature keys remain after the last calendar date."""
        return not self._buffer.empty

    def take_until(self, end_date: date) -> pd.DataFrame:
        """Return buffered signal keys through ``end_date``."""
        parts: list[pd.DataFrame] = []
        while True:
            if self._buffer.empty:
                if self._exhausted:
                    break
                try:
                    self._buffer = next(self._reader)
                except StopIteration:
                    self._exhausted = True
                    break
            parsed_dates = pd.to_datetime(self._buffer["signal_date"], errors="coerce").dt.date
            eligible = parsed_dates.notna() & (parsed_dates <= end_date)
            if not bool(eligible.any()):
                break
            parts.append(self._buffer.loc[eligible].copy())
            self._buffer = self._buffer.loc[~eligible].reset_index(drop=True)
        if not parts:
            return pd.DataFrame(columns=["signal_date", "ts_code"])
        return pd.concat(parts, ignore_index=True)

    def close(self) -> None:
        """Close the underlying CSV reader before staging cleanup."""
        self._reader.close()


class _LabelPartWriter:
    """Spill label records by signal date before assigning the final source id."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._paths: set[Path] = set()
        self.root.mkdir(parents=True, exist_ok=True)

    def append(self, frame: pd.DataFrame) -> None:
        """Append a bounded batch into per-date temporary label files."""
        if frame.empty:
            return
        signal_dates = pd.to_datetime(frame["signal_date"], errors="coerce").dt.date
        for signal_date in sorted(value for value in signal_dates.dropna().unique()):
            if not isinstance(signal_date, date):
                continue
            part_path = self.root / f"{signal_date.isoformat()}.csv"
            part = _ordered_output_frame(
                frame.loc[signal_dates.eq(signal_date)], SWING_LABEL_COLUMNS
            )
            _append_frame(
                part_path,
                part,
                SWING_LABEL_COLUMNS,
                write_header=not part_path.exists(),
            )
            self._paths.add(part_path)

    def finish(
        self,
        destination: Path,
        source_snapshot_id: str,
        *,
        progress_callback: ProgressCallback | None = None,
    ) -> int:
        """Merge temporary label parts into the final ordered CSV."""
        wrote_header = False
        rows = 0
        part_paths = sorted(self._paths)
        for part_index, part_path in enumerate(part_paths, start=1):
            part = pd.read_csv(part_path)
            if not part.empty:
                part["source_snapshot_id"] = source_snapshot_id
                part = _ordered_output_frame(part, SWING_LABEL_COLUMNS)
                _append_frame(
                    destination,
                    part,
                    SWING_LABEL_COLUMNS,
                    write_header=not wrote_header,
                )
                wrote_header = True
                rows += len(part.index)
            detail = f"date={part_path.stem} rows={rows}"
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        task="swing-build",
                        stage="label-write",
                        completed=part_index,
                        total=len(part_paths),
                        unit="part",
                        detail=detail,
                    )
                )
            if part_index == 1 or part_index % 100 == 0 or part_index == len(part_paths):
                logger.info(
                    "swing-build label-write progress={}/{} rows={}",
                    part_index,
                    len(part_paths),
                    rows,
                )
        if not wrote_header:
            _write_frame(
                destination,
                pd.DataFrame(columns=SWING_LABEL_COLUMNS),
                SWING_LABEL_COLUMNS,
            )
        return rows


def _label_signal_chunk_size(settings: Settings) -> int:
    """Choose a bounded feature-key chunk for the chronological label scan."""
    return max(settings.memory.min_csv_rows, min(settings.memory.max_csv_rows, 100_000))


def _concat_market_context(frames: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """Combine the one-row-per-date market context kept in memory."""
    columns = (
        "signal_date",
        "market_return_1d",
        "market_return_5d",
        "market_breadth_ma20",
        "market_limit_down_ratio",
        "market_price_coverage",
    )
    if not frames:
        return pd.DataFrame(columns=list(columns))
    return (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates("signal_date", keep="last")
        .sort_values("signal_date", kind="mergesort")
        .reindex(columns=list(columns))
        .reset_index(drop=True)
    )


def _append_frame(
    path: Path,
    frame: pd.DataFrame,
    columns: Sequence[str],
    *,
    write_header: bool,
) -> None:
    """Append one bounded frame to a staging CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if write_header else "a"
    with path.open(mode, encoding="utf-8", newline="") as stream:
        frame.reindex(columns=list(columns)).to_csv(
            stream,
            index=False,
            header=write_header,
            lineterminator="\n",
        )


def _copy_file(source: Path, destination: Path) -> None:
    """Copy a completed staging file and make the destination durable."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as source_stream, destination.open("wb") as destination_stream:
        shutil.copyfileobj(source_stream, destination_stream)
        destination_stream.flush()
        os.fsync(destination_stream.fileno())


def _write_frame(path: Path, frame: pd.DataFrame, columns: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        frame.reindex(columns=list(columns)).to_csv(stream, index=False, lineterminator="\n")
        stream.flush()
        os.fsync(stream.fileno())


def _write_json(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        json.dump(payload, stream, ensure_ascii=True, indent=2, sort_keys=True, default=str)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    """Replace a JSON pointer only after its complete contents are durable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(handle)
    temporary = Path(temporary_name)
    try:
        _write_json(temporary, payload)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _remove_directory(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


__all__ = [
    "SOURCE_DATASETS",
    "SwingDatasetBuildError",
    "SwingDatasetBuildResult",
    "SwingDatasetWorkflow",
]
