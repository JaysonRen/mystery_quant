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
from mystery_quant.dataset.swing_labels import SWING_LABEL_COLUMNS, build_swing_labels
from mystery_quant.factors.swing_features import SWING_FEATURE_COLUMNS, build_swing_features
from mystery_quant.selection.swing_contract import (
    SWING_MODEL_FEATURE_COLUMNS,
    swing_contract_hash,
)
from mystery_quant.strategies.swing_policy import FeeSchedule
from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    AdaptiveChunkSizer,
    available_memory_bytes,
)

SwingBuildMode = Literal["full", "incremental"]

SOURCE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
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

    def observe(self, dataset: str, frame: pd.DataFrame) -> None:
        """Record one source chunk before the next chunk is loaded."""
        self.rows_loaded[dataset] += len(frame.index)
        self.bytes_loaded[dataset] += int(frame.memory_usage(index=True, deep=True).sum())
        self.chunks_loaded[dataset] += 1
        self.columns[dataset] = tuple(str(column) for column in frame.columns)
        self.digests[dataset].append(_chunk_fingerprint(frame))

    def fingerprints(self) -> dict[str, str]:
        """Return stable audit digests for the chunks consumed by the workflow."""
        return {
            dataset: hashlib.sha256("|".join(values).encode("utf-8")).hexdigest()
            for dataset, values in sorted(self.digests.items())
        }

    def summary(self) -> dict[str, object]:
        """Return the bounded source-load evidence written with the generation."""
        return {
            dataset: {
                "rows": self.rows_loaded[dataset],
                "rows_loaded": self.rows_loaded[dataset],
                "bytes_loaded": self.bytes_loaded[dataset],
                "chunks_loaded": self.chunks_loaded[dataset],
                "columns": list(self.columns.get(dataset, ())),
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
        self.dataset_root = self.root / "datasets" / swing_contract_hash(settings)

    def build(
        self,
        *,
        fresh: bool = False,
        start_date: date | None = None,
        end_date: date | None = None,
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
            context = self._load_context(start_date, end_date)
            generation_parent = self.dataset_root / "generations"
            generation_parent.mkdir(parents=True, exist_ok=True)
            staging = Path(tempfile.mkdtemp(prefix=".swing-build-", dir=generation_parent))
            spill_root = staging / ".swing-spill"
            try:
                build_frames, state = self._build_frames(context, mode, spill_root)
                generation_id = self._generation_id()
                final_dir = generation_parent / generation_id
                self._write_generation(
                    staging,
                    build_frames,
                    state,
                    generation_id,
                    context,
                )
                _remove_directory(spill_root)
                os.replace(staging, final_dir)
                pointer = {
                    "contract_id": "short_swing_v1",
                    "contract_hash": state["contract_hash"],
                    "generation_id": generation_id,
                    "dataset_path": str(self.dataset_root.relative_to(self.root)),
                    "generation_path": str(final_dir.relative_to(self.root)),
                    "state_path": str((final_dir / "state.json").relative_to(self.root)),
                    "published_at": datetime.now(UTC).isoformat(),
                }
                _write_json_atomic(self.root / "current.json", pointer)
            except Exception as exc:
                _remove_directory(staging)
                raise SwingDatasetBuildError("swing dataset generation failed") from exc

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
    ) -> SwingDatasetBuildResult:
        """Alias for :meth:`build` used by repository workflows."""
        return self.build(fresh=fresh, start_date=start_date, end_date=end_date)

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
    ) -> dict[str, pd.DataFrame]:
        """Read one rolling source window with adaptive session batches."""
        result: dict[str, pd.DataFrame] = {}
        if not calendar:
            return {dataset: pd.DataFrame() for dataset in SOURCE_DATASETS}
        for dataset in SOURCE_DATASETS:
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
        daily_frame = pd.DataFrame(columns=list(SWING_FEATURE_COLUMNS))
        mature_signal_dates: set[date] = set()
        pending_label_keys: list[str] = []
        source_audit = _SourceLoadAudit()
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
        cursor = 0
        while cursor < len(signal_dates):
            available_for_signal = max(available_memory_bytes() - source_budget_bytes, 0)
            block_size = min(
                signal_sizer.next_units(available_bytes=available_for_signal),
                len(signal_dates) - cursor,
            )
            block_dates = signal_dates[cursor : cursor + block_size]
            first = signal_positions[block_dates[0]]
            last = signal_positions[block_dates[-1]]
            window_start = max(0, first - max_lookback)
            window_end = min(len(calendar) - 1, last + 1 + _LABEL_FORWARD_SESSIONS)
            window_calendar = calendar[window_start : window_end + 1]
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
            )
            labels = build_swing_labels(
                features.loc[:, ["signal_date", "ts_code"]],
                daily,
                stock_limit,
                stock_suspend,
                adj_factor,
                window_calendar,
                stock_st=stock_st,
                stock_st_observations=st_observations,
                stock_suspend_observations=suspend_observations,
                fees=fees,
                entry_budget_cents=self.settings.swing.portfolio.per_position_cash_cap_cents,
                lot_size=self.settings.swing.entry.lot_size,
                as_of_date=as_of_date if isinstance(as_of_date, date) else None,
            )
            features = _ordered_output_frame(features, SWING_FEATURE_COLUMNS)
            labels = _ordered_output_frame(labels, SWING_LABEL_COLUMNS)
            _append_frame(
                features_path,
                features,
                SWING_FEATURE_COLUMNS,
                write_header=not wrote_features,
            )
            _append_frame(
                labels_path,
                labels,
                SWING_LABEL_COLUMNS,
                write_header=not wrote_labels,
            )
            wrote_features = True
            wrote_labels = True
            features_rows += len(features.index)
            labels_rows += len(labels.index)
            market_context_parts.append(_market_context_frame(features, block_dates))
            if block_dates[-1] == signal_dates[-1]:
                daily_frame = _latest_signal_frame(features)
            mature_signal_dates.update(_mature_signal_dates(labels, as_of_date))
            pending_label_keys.extend(_pending_label_keys(labels, as_of_date))
            source_bytes = sum(
                int(frame.memory_usage(index=True, deep=True).sum()) for frame in source.values()
            )
            output_bytes = int(features.memory_usage(index=True, deep=True).sum()) + int(
                labels.memory_usage(index=True, deep=True).sum()
            )
            signal_sizer.observe(
                max(int(output_bytes * _SIGNAL_OUTPUT_WORKING_SET_MULTIPLIER), 1),
                len(block_dates),
            )
            source_budget_bytes = int(source_bytes * _SOURCE_WORKING_SET_MULTIPLIER)
            block_count += 1
            cursor += block_size
            del (
                source,
                daily,
                daily_basic,
                adj_factor,
                stock_limit,
                stock_st,
                stock_suspend,
                features,
                labels,
            )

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
        for name, value in observations.items():
            source_fingerprints[f"observation::{name}"] = _frame_fingerprint(_frame_or_empty(value))
        context["source_summary"] = source_summary
        state = {
            "contract_id": "short_swing_v1",
            "contract_hash": swing_contract_hash(self.settings),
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
            "source_load_summary": source_summary,
            "chunking": {
                "algorithm": "adaptive_available_memory",
                "signal_blocks": block_count,
                "lookback_sessions": max_lookback,
                "label_forward_sessions": _LABEL_FORWARD_SESSIONS,
                "source_working_set_multiplier": _SOURCE_WORKING_SET_MULTIPLIER,
                "signal_output_working_set_multiplier": _SIGNAL_OUTPUT_WORKING_SET_MULTIPLIER,
                "memory": self.settings.memory.model_dump(mode="json"),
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

    def _has_compatible_pointer(self) -> bool:
        path = self.root / "current.json"
        try:
            with path.open("r", encoding="utf-8") as stream:
                pointer = json.load(stream)
        except (OSError, ValueError, json.JSONDecodeError):
            return False
        return isinstance(pointer, dict) and pointer.get("contract_hash") == swing_contract_hash(
            self.settings
        )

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
    if frame.empty:
        payload = ",".join(str(column) for column in frame.columns)
    else:
        normalized = frame.astype("string")
        ordered = normalized.sort_values(list(normalized.columns), kind="mergesort")
        payload = ordered.to_csv(index=False, lineterminator="\n")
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
