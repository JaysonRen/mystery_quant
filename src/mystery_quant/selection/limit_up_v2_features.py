"""Streaming A-share limit-stage and market-ecology features for limit_up_v2."""

from __future__ import annotations

import math
import os
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Protocol, cast
from uuid import uuid4

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_v2_contract import (
    BASE_FEATURE_COLUMNS,
    CROSS_SECTION_FEATURES,
    EXTRA_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    FREE_TURNOVER_FEATURES,
    LIMIT_ECOLOGY_FEATURES,
    LIMIT_STAGE_FEATURES,
)

DECAY_FACTOR: Final[float] = math.exp(-0.1)
DATE_PROBE_ROWS: Final[int] = 100_000
_BASE_INDEX: Final[dict[str, int]] = {
    column: index for index, column in enumerate(BASE_FEATURE_COLUMNS)
}


class PointInTimeFeatureSource(Protocol):
    """Logical ordered feature rows consumed by the streaming extension builder."""

    @property
    def rows(self) -> int:
        """Return the logical row count."""

    def dates(self, start: int, stop: int) -> NDArray[np.datetime64]:
        """Read signal dates for a logical slice."""

    def codes(self, start: int, stop: int) -> NDArray[np.bytes_]:
        """Read stock codes for a logical slice."""

    def base_features(self, start: int, stop: int) -> NDArray[np.float32]:
        """Read base features for a logical slice."""


@dataclass
class _RollingValues:
    size: int
    values: deque[float] = field(default_factory=deque)
    finite_sum: float = 0.0
    finite_count: int = 0

    def append(self, value: float) -> None:
        if len(self.values) == self.size:
            removed = self.values.popleft()
            if math.isfinite(removed):
                self.finite_sum -= removed
                self.finite_count -= 1
        self.values.append(value)
        if math.isfinite(value):
            self.finite_sum += value
            self.finite_count += 1

    def mean(self) -> float:
        if len(self.values) != self.size or self.finite_count != self.size:
            return math.nan
        return self.finite_sum / self.size

    def std(self) -> float:
        if len(self.values) != self.size or self.finite_count != self.size:
            return math.nan
        array = np.asarray(self.values, dtype=np.float64)
        return float(array.std(ddof=0))


@dataclass
class _CodeState:
    close_decay: float = 0.0
    failed_decay: float = 0.0
    last_day_index: int = -1
    turnover_5d: _RollingValues = field(default_factory=lambda: _RollingValues(5))
    turnover_20d: _RollingValues = field(default_factory=lambda: _RollingValues(20))


@dataclass
class _EcologyState:
    close_ratios: _RollingValues = field(default_factory=lambda: _RollingValues(20))

    def change_5d(self, current: float) -> float:
        if len(self.close_ratios.values) < 5:
            return math.nan
        return current - list(self.close_ratios.values)[-5]

    def zscore_20d(self, current: float) -> float:
        history = list(self.close_ratios.values)[-19:]
        if len(history) != 19 or not all(math.isfinite(value) for value in history):
            return math.nan
        values = np.asarray([*history, current], dtype=np.float64)
        std = float(values.std(ddof=0))
        return 0.0 if std == 0.0 else float((current - values.mean()) / std)

    def append(self, current: float) -> None:
        self.close_ratios.append(current)


class ExtensionFeatureCalculator:
    """Stateful calculator for date-sorted base feature rows."""

    def __init__(self) -> None:
        self._code_states: dict[bytes, _CodeState] = {}
        self._day_index = -1
        self._ecology_states = {
            scope: _EcologyState() for scope in ("market", "main", "chinext", "star")
        }

    def calculate_day(
        self,
        codes: NDArray[np.bytes_],
        base: NDArray[np.float32],
    ) -> NDArray[np.float32]:
        """Return extension columns for one complete signal-date group."""
        if base.shape != (len(codes), len(BASE_FEATURE_COLUMNS)):
            raise ValueError("base feature block does not match the v2 base registry")
        self._day_index += 1
        result = np.full((len(codes), len(EXTRA_FEATURE_COLUMNS)), np.nan, dtype=np.float32)
        close_limit = _column(base, "is_close_limit")
        failed_limit = _column(base, "is_failed_limit")
        touch_limit = _column(base, "is_touch_limit")
        prior_streak = _column(base, "prior_limit_streak")
        prior_days = _column(base, "trading_days_since_limit_up_capped_60")
        open_distance = _column(base, "open_to_up_limit_ratio")
        low_ratio = _column(base, "low_to_up_limit_ratio")
        is_close = close_limit == 1.0
        is_failed = failed_limit == 1.0
        is_one_price = is_close & np.isclose(open_distance, 0.0) & np.isclose(low_ratio, 0.0)
        current_streak = np.where(is_close, np.nan_to_num(prior_streak, nan=0.0) + 1.0, 0.0)
        current_days = np.where(is_close, 0.0, prior_days)
        stage = self._stage_and_turnover(codes, base, is_close, is_failed)
        stage[:, 0] = current_streak
        stage[:, 1] = is_one_price.astype(np.float32)
        stage[:, 2] = current_days
        result[:, : len(LIMIT_STAGE_FEATURES) + len(FREE_TURNOVER_FEATURES)] = stage

        boards = _board_names(codes)
        ecology = self._ecology_features(
            boards, is_close, touch_limit == 1.0, is_failed, is_one_price
        )
        ecology_start = len(LIMIT_STAGE_FEATURES) + len(FREE_TURNOVER_FEATURES)
        result[:, ecology_start : ecology_start + len(LIMIT_ECOLOGY_FEATURES)] = ecology
        result[:, ecology_start + len(LIMIT_ECOLOGY_FEATURES) :] = _cross_section_features(
            boards, base, current_streak
        )
        return result

    def _stage_and_turnover(
        self,
        codes: NDArray[np.bytes_],
        base: NDArray[np.float32],
        is_close: NDArray[np.bool_],
        is_failed: NDArray[np.bool_],
    ) -> NDArray[np.float32]:
        columns = len(LIMIT_STAGE_FEATURES) + len(FREE_TURNOVER_FEATURES)
        result = np.full((len(codes), columns), np.nan, dtype=np.float32)
        turnover = _column(base, "turnover_rate_f")
        for index, raw_code in enumerate(codes):
            code = bytes(raw_code)
            state = self._code_states.setdefault(code, _CodeState())
            elapsed_days = max(self._day_index - state.last_day_index, 1)
            decay = DECAY_FACTOR**elapsed_days
            state.close_decay = state.close_decay * decay + float(is_close[index])
            state.failed_decay = state.failed_decay * decay + float(is_failed[index])
            state.last_day_index = self._day_index
            value = float(turnover[index])
            state.turnover_5d.append(value)
            state.turnover_20d.append(value)
            mean_5d = state.turnover_5d.mean()
            mean_20d = state.turnover_20d.mean()
            std_20d = state.turnover_20d.std()
            result[index, 3] = state.close_decay
            result[index, 4] = state.failed_decay
            result[index, 5] = _relative_to_mean(value, mean_5d)
            result[index, 6] = _relative_to_mean(value, mean_20d)
            result[index, 7] = (
                math.nan
                if not math.isfinite(std_20d) or std_20d == 0.0
                else (value - mean_20d) / std_20d
            )
        return result

    def _ecology_features(
        self,
        boards: NDArray[np.str_],
        is_close: NDArray[np.bool_],
        is_touch: NDArray[np.bool_],
        is_failed: NDArray[np.bool_],
        is_one_price: NDArray[np.bool_],
    ) -> NDArray[np.float32]:
        result = np.full((len(boards), len(LIMIT_ECOLOGY_FEATURES)), np.nan, dtype=np.float32)
        market = _ecology_ratios(is_close, is_touch, is_failed, is_one_price)
        result[:, 0:4] = market
        market_close_ratio = float(is_close.mean())
        market_change, market_zscore = self._ecology_history("market", market_close_ratio)
        result[:, 8] = market_change
        result[:, 9] = market_zscore
        for board in ("main", "chinext", "star"):
            mask = boards == board
            if not bool(mask.any()):
                continue
            ratios = _ecology_ratios(
                is_close[mask], is_touch[mask], is_failed[mask], is_one_price[mask]
            )
            result[mask, 4:8] = ratios
            board_close_ratio = float(is_close[mask].mean())
            change, zscore = self._ecology_history(board, board_close_ratio)
            result[mask, 10] = change
            result[mask, 11] = zscore
        return result

    def _ecology_history(self, scope: str, current: float) -> tuple[float, float]:
        state = self._ecology_states[scope]
        change = state.change_5d(current)
        zscore = state.zscore_20d(current)
        state.append(current)
        return change, zscore


def write_extension_features(source: PointInTimeFeatureSource, output_path: Path) -> dict[str, int]:
    """Stream extension features and return per-feature missing counts."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.name}.{uuid4().hex}.tmp")
    calculator = ExtensionFeatureCalculator()
    destination = cast(
        np.memmap[tuple[int, ...], np.dtype[np.float32]],
        np.lib.format.open_memmap(  # type: ignore[no-untyped-call]
            temporary,
            mode="w+",
            dtype=np.float32,
            shape=(source.rows, len(EXTRA_FEATURE_COLUMNS)),
        ),
    )
    missing_counts = np.zeros(len(FEATURE_COLUMNS), dtype=np.int64)
    try:
        start = 0
        while start < source.rows:
            probe_stop = min(start + DATE_PROBE_ROWS, source.rows)
            dates = source.dates(start, probe_stop).astype("datetime64[D]")
            if dates.size == 0:
                break
            current = dates[0]
            relative_stop = int(np.searchsorted(dates, current, side="right"))
            while relative_stop == len(dates) and probe_stop < source.rows:
                next_probe_stop = min(probe_stop + DATE_PROBE_ROWS, source.rows)
                extension = source.dates(probe_stop, next_probe_stop).astype("datetime64[D]")
                next_relative_stop = int(np.searchsorted(extension, current, side="right"))
                relative_stop += next_relative_stop
                probe_stop = next_probe_stop
                if next_relative_stop < len(extension):
                    break
            stop = start + relative_stop
            base = source.base_features(start, stop)
            extra = calculator.calculate_day(source.codes(start, stop), base)
            destination[start:stop] = extra
            missing_counts[: len(BASE_FEATURE_COLUMNS)] += np.isnan(base).sum(axis=0)
            missing_counts[len(BASE_FEATURE_COLUMNS) :] += np.isnan(extra).sum(axis=0)
            start = stop
    except (OSError, ValueError, MemoryError):
        del destination
        temporary.unlink(missing_ok=True)
        raise
    destination.flush()
    del destination
    try:
        os.replace(temporary, output_path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return {column: int(missing_counts[index]) for index, column in enumerate(FEATURE_COLUMNS)}


def add_extra_features(frame: pd.DataFrame) -> pd.DataFrame:
    """Add v2 extension features to a complete date-sorted base frame."""
    required = ("signal_date", "ts_code", *BASE_FEATURE_COLUMNS)
    missing = [column for column in required if column not in frame.columns]
    if missing:
        raise ValueError(f"base frame missing v2 extension fields: {missing}")
    result = frame.copy()
    result["signal_date"] = pd.to_datetime(result["signal_date"], errors="coerce")
    result = result.sort_values(["signal_date", "ts_code"], kind="mergesort").reset_index(drop=True)
    dates = pd.to_datetime(result["signal_date"]).to_numpy(dtype="datetime64[D]")
    codes = result["ts_code"].astype("string").str.encode("ascii").to_numpy(dtype="S12")
    base = result.loc[:, list(BASE_FEATURE_COLUMNS)].to_numpy(dtype=np.float32)
    calculator = ExtensionFeatureCalculator()
    extra = np.full((len(result), len(EXTRA_FEATURE_COLUMNS)), np.nan, dtype=np.float32)
    bounds = np.concatenate(([0], np.flatnonzero(dates[1:] != dates[:-1]) + 1, [len(result)]))
    for index in range(len(bounds) - 1):
        start, stop = int(bounds[index]), int(bounds[index + 1])
        extra[start:stop] = calculator.calculate_day(codes[start:stop], base[start:stop])
    result.loc[:, list(EXTRA_FEATURE_COLUMNS)] = extra
    return result


def _column(base: NDArray[np.float32], name: str) -> NDArray[np.float32]:
    return base[:, _BASE_INDEX[name]]


def _relative_to_mean(value: float, mean: float) -> float:
    if not math.isfinite(value) or not math.isfinite(mean) or mean == 0.0:
        return math.nan
    return value / mean - 1.0


def _board_names(codes: NDArray[np.bytes_]) -> NDArray[np.str_]:
    text = np.char.decode(codes.astype("S12"), "ascii")
    return np.where(
        np.char.startswith(text, "30"),
        "chinext",
        np.where(np.char.startswith(text, "68"), "star", "main"),
    )


def _ecology_ratios(
    is_close: NDArray[np.bool_],
    is_touch: NDArray[np.bool_],
    is_failed: NDArray[np.bool_],
    is_one_price: NDArray[np.bool_],
) -> NDArray[np.float32]:
    size = max(len(is_close), 1)
    touch_count = int(is_touch.sum())
    success = float(is_close.sum() / touch_count) if touch_count else 0.0
    return np.asarray(
        [is_touch.sum() / size, is_failed.sum() / size, success, is_one_price.sum() / size],
        dtype=np.float32,
    )


def _cross_section_features(
    boards: NDArray[np.str_],
    base: NDArray[np.float32],
    current_streak: NDArray[np.float64],
) -> NDArray[np.float32]:
    sources: dict[str, NDArray[np.float64]] = {
        "turnover_rate_f": _column(base, "turnover_rate_f").astype(np.float64),
        "return_max_10d": _column(base, "return_max_10d").astype(np.float64),
        "log_free_share": _column(base, "log_free_share").astype(np.float64),
        "current_limit_streak": current_streak.astype(np.float64),
        "prior_close_limit_count_20d": _column(base, "prior_close_limit_count_20d").astype(
            np.float64
        ),
    }
    result = np.full((len(boards), len(CROSS_SECTION_FEATURES)), np.nan, dtype=np.float32)
    column = 0
    for values in sources.values():
        result[:, column] = _percentile_rank(np.asarray(values, dtype=np.float64))
        column += 1
    for values in sources.values():
        for board in ("main", "chinext", "star"):
            mask = boards == board
            if bool(mask.any()):
                result[mask, column] = _percentile_rank(np.asarray(values[mask], dtype=np.float64))
        column += 1
    return result


def _percentile_rank(values: NDArray[np.float64]) -> NDArray[np.float32]:
    result = np.full(len(values), np.nan, dtype=np.float32)
    known = np.flatnonzero(np.isfinite(values))
    if known.size == 0:
        return result
    ranks = pd.Series(values[known]).rank(method="average").to_numpy(dtype=np.float64)
    result[known] = 0.5 if known.size == 1 else ((ranks - 1.0) / (known.size - 1.0))
    return result
