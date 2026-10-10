"""Adaptive memory-aware readers used by dataset and model workflows."""

from __future__ import annotations

import ctypes
import os
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pandas as pd

_MIB: Final[int] = 1024 * 1024
_FALLBACK_AVAILABLE_BYTES: Final[int] = 1024 * _MIB


@dataclass(frozen=True)
class AdaptiveChunkConfig:
    """Bounds for one adaptive chunk controller."""

    reserve_bytes: int = 512 * _MIB
    target_fraction: float = 0.20
    min_target_bytes: int = 32 * _MIB
    max_target_bytes: int = 256 * _MIB
    min_units: int = 1
    max_units: int = 100_000
    initial_units: int = 100_000

    def __post_init__(self) -> None:
        """Reject unsafe or contradictory chunk bounds."""
        if self.reserve_bytes < 0:
            raise ValueError("adaptive memory reserve must be non-negative")
        if not 0 < self.target_fraction <= 1:
            raise ValueError("adaptive memory target fraction must be in (0, 1]")
        if self.min_target_bytes <= 0 or self.max_target_bytes < self.min_target_bytes:
            raise ValueError("adaptive memory target byte bounds are invalid")
        if self.min_units <= 0 or self.max_units < self.min_units:
            raise ValueError("adaptive memory unit bounds are invalid")
        if not self.min_units <= self.initial_units <= self.max_units:
            raise ValueError("adaptive memory initial units are invalid")


class AdaptiveChunkSizer:
    """Choose chunk units from available memory and observed unit size."""

    def __init__(
        self,
        config: AdaptiveChunkConfig | None = None,
        *,
        initial_bytes_per_unit: float = 256.0,
    ) -> None:
        """Initialize a controller with a conservative initial estimate.

        Args:
            config: Bounds and target policy for the controller.
            initial_bytes_per_unit: Estimated memory footprint before the first
                observed chunk is available.
        """
        self.config = config or AdaptiveChunkConfig()
        if initial_bytes_per_unit <= 0:
            raise ValueError("adaptive memory initial unit size must be positive")
        self._bytes_per_unit = float(initial_bytes_per_unit)
        self._has_observation = False

    @property
    def bytes_per_unit(self) -> float:
        """Return the smoothed memory estimate for one unit."""
        return self._bytes_per_unit

    def next_units(self, available_bytes: int | None = None) -> int:
        """Return the next row/session count for the current memory state."""
        available = available_memory_bytes() if available_bytes is None else max(available_bytes, 0)
        usable = max(available - self.config.reserve_bytes, 0)
        if usable == 0:
            target_bytes = max(1, available // 4)
        else:
            target_bytes = int(usable * self.config.target_fraction)
            target_bytes = max(
                self.config.min_target_bytes,
                min(target_bytes, self.config.max_target_bytes),
            )
        estimated_units = max(1, int(target_bytes / max(self._bytes_per_unit, 1.0)))
        if not self._has_observation:
            estimated_units = min(estimated_units, self.config.initial_units)
        return min(max(estimated_units, self.config.min_units), self.config.max_units)

    def observe(self, observed_bytes: int, units: int) -> None:
        """Update the estimate after one chunk has been processed."""
        if observed_bytes <= 0 or units <= 0:
            return
        sample = max(float(observed_bytes) / float(units), 1.0)
        if self._has_observation:
            self._bytes_per_unit = (self._bytes_per_unit + sample) / 2.0
        else:
            self._bytes_per_unit = sample
            self._has_observation = True

    def observe_frame(self, frame: pd.DataFrame, units: int, *, multiplier: float = 1.0) -> None:
        """Update the estimate from a pandas frame's deep memory footprint."""
        if multiplier <= 0:
            raise ValueError("adaptive memory multiplier must be positive")
        observed = int(frame.memory_usage(index=True, deep=True).sum() * multiplier)
        self.observe(observed, units)


def available_memory_bytes() -> int:
    """Return currently available physical memory without adding a dependency."""
    if os.name == "nt":
        value = _windows_available_memory()
        if value is not None:
            return value
    else:
        value = _posix_available_memory()
        if value is not None:
            return value
    return _FALLBACK_AVAILABLE_BYTES


def iter_csv_chunks(
    path: Path,
    *,
    usecols: Sequence[str] | None = None,
    dtype: Any = None,
    config: AdaptiveChunkConfig | None = None,
) -> Iterator[pd.DataFrame]:
    """Yield CSV frames while adapting the next read to remaining memory.

    ``TextFileReader.get_chunk`` permits changing the requested row count
    between reads without repeatedly reopening the CSV from its beginning.
    """
    reader = pd.read_csv(
        path,
        usecols=list(usecols) if usecols is not None else None,
        dtype=dtype,
        iterator=True,
        chunksize=(config or AdaptiveChunkConfig()).initial_units,
    )
    sizer = AdaptiveChunkSizer(config, initial_bytes_per_unit=1024.0)
    try:
        while True:
            try:
                chunk = reader.get_chunk(sizer.next_units())
            except StopIteration:
                return
            if chunk.empty:
                continue
            sizer.observe_frame(chunk, len(chunk.index))
            yield chunk
    finally:
        reader.close()


def read_csv_adaptive(
    path: Path,
    *,
    usecols: Sequence[str] | None = None,
    dtype: Any = None,
    config: AdaptiveChunkConfig | None = None,
) -> pd.DataFrame:
    """Read a CSV through adaptive chunks and combine its bounded result."""
    chunks = list(iter_csv_chunks(path, usecols=usecols, dtype=dtype, config=config))
    if chunks:
        return pd.concat(chunks, ignore_index=True)
    return pd.read_csv(
        path, nrows=0, usecols=list(usecols) if usecols is not None else None, dtype=dtype
    )


def _windows_available_memory() -> int | None:
    class _MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    try:
        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        kernel32 = ctypes.windll.kernel32
        if kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullAvailPhys)
    except (AttributeError, OSError, TypeError):
        return None
    return None


def _posix_available_memory() -> int | None:
    try:
        sysconf = os.__dict__.get("sysconf")
        if not callable(sysconf):
            return None
        pages = sysconf("SC_AVPHYS_PAGES")
        page_size = sysconf("SC_PAGE_SIZE")
    except (AttributeError, OSError, ValueError, TypeError):
        return None
    if not isinstance(pages, int) or not isinstance(page_size, int) or pages <= 0 or page_size <= 0:
        return None
    return pages * page_size


__all__ = [
    "AdaptiveChunkConfig",
    "AdaptiveChunkSizer",
    "available_memory_bytes",
    "iter_csv_chunks",
    "read_csv_adaptive",
]
