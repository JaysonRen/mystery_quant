"""CPU and RAM profiles for limit-up model training."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Final, Literal

HardwareTier = Literal["low", "medium", "high"]
HardwareProfileName = Literal["auto", "low", "medium", "high"]

GIB: Final[int] = 1024**3
_FALLBACK_TOTAL_RAM: Final[int] = 8 * GIB
_FALLBACK_AVAILABLE_RAM: Final[int] = 4 * GIB


@dataclass(frozen=True)
class HardwareSnapshot:
    """Observed machine memory and CPU counts."""

    total_ram_bytes: int
    available_ram_bytes: int
    cpu_count: int


@dataclass(frozen=True)
class HardwareProfile:
    """Training knobs derived from a hardware snapshot."""

    name: HardwareTier
    total_ram_bytes: int
    available_ram_bytes: int
    cpu_count: int
    num_threads: int
    max_bin: int
    num_leaves: int
    min_child_samples: int
    csv_chunk_rows: int
    preferred_negative_ratio: int | None
    always_downsample: bool
    refit_train_valid: bool

    @property
    def ram_budget_bytes(self) -> int:
        """Peak training bytes allowed before downsampling the train split."""
        return int(self.available_ram_bytes * 0.55)


def probe_hardware() -> HardwareSnapshot:
    """Read RAM and CPU; unknown platforms fall back to an 8 GiB machine."""
    try:
        total, available = _probe_memory()
    except OSError:
        total, available = _FALLBACK_TOTAL_RAM, _FALLBACK_AVAILABLE_RAM
    cpu = os.cpu_count() or 1
    return HardwareSnapshot(max(total, 1), max(available, 1), max(int(cpu), 1))


def resolve_hardware_profile(
    requested: str = "auto",
    snapshot: HardwareSnapshot | None = None,
) -> HardwareProfile:
    """Build a profile from ``auto`` detection or an explicit tier name.

    Raises:
        ValueError: If ``requested`` is not auto/low/medium/high.
    """
    snap = snapshot if snapshot is not None else probe_hardware()
    name = requested.strip().lower()
    if name == "auto":
        return _profile_for_tier(_tier_from_snapshot(snap), snap)
    if name == "low":
        return _profile_for_tier("low", snap)
    if name == "medium":
        return _profile_for_tier("medium", snap)
    if name == "high":
        return _profile_for_tier("high", snap)
    raise ValueError("model_hardware_profile must be auto, low, medium, or high")


def estimate_training_peak_bytes(rows: int, n_features: int) -> int:
    """Estimate LightGBM peak RAM for one feature matrix plus histograms."""
    data = max(int(rows), 0) * max(int(n_features), 1) * 4
    overhead = GIB if rows >= 100_000 else 32 * 1024 * 1024
    return int(data * 2.8) + overhead


def choose_negative_per_positive(
    train_rows: int,
    train_positives: int,
    n_features: int,
    profile: HardwareProfile,
) -> int | None:
    """Return a per-day negative cap, or None to keep the full train split."""
    budget = profile.ram_budget_bytes
    full_fits = estimate_training_peak_bytes(train_rows, n_features) <= budget
    if full_fits and not profile.always_downsample:
        return None
    start = profile.preferred_negative_ratio or 50
    ratios: list[int] = []
    for ratio in (start, 50, 20, 10, 5):
        if ratio > 0 and ratio not in ratios:
            ratios.append(ratio)
    negatives = max(train_rows - train_positives, 0)
    positives = max(train_positives, 0)
    for ratio in ratios:
        sampled = positives + min(negatives, positives * ratio)
        sampled = max(sampled, 1)
        if estimate_training_peak_bytes(sampled, n_features) <= budget:
            return ratio
    return ratios[-1] if ratios else 5


def _tier_from_snapshot(snapshot: HardwareSnapshot) -> HardwareTier:
    total = snapshot.total_ram_bytes
    available = snapshot.available_ram_bytes
    if available >= 24 * GIB or total >= 32 * GIB:
        return "high"
    if available >= 10 * GIB and total >= 16 * GIB:
        return "medium"
    return "low"


def _profile_for_tier(tier: HardwareTier, snapshot: HardwareSnapshot) -> HardwareProfile:
    cpu = snapshot.cpu_count
    if tier == "high":
        return HardwareProfile(
            "high",
            snapshot.total_ram_bytes,
            snapshot.available_ram_bytes,
            cpu,
            _clamp_threads(cpu, 8),
            255,
            64,
            200,
            200_000,
            None,
            False,
            True,
        )
    if tier == "medium":
        return HardwareProfile(
            "medium",
            snapshot.total_ram_bytes,
            snapshot.available_ram_bytes,
            cpu,
            _clamp_threads(cpu, 6),
            127,
            48,
            150,
            100_000,
            50,
            False,
            False,
        )
    return HardwareProfile(
        "low",
        snapshot.total_ram_bytes,
        snapshot.available_ram_bytes,
        cpu,
        _clamp_threads(cpu, 4),
        63,
        31,
        100,
        50_000,
        20,
        True,
        False,
    )


def _clamp_threads(cpu_count: int, cap: int) -> int:
    return max(min(max(cpu_count - 1, 1), cap), 1)


def _probe_memory() -> tuple[int, int]:
    if sys.platform == "win32":
        return _windows_memory()
    return _linux_memory()


def _windows_memory() -> tuple[int, int]:
    import ctypes

    class MemoryStatusEx(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong),
            ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatusEx()
    status.dwLength = ctypes.sizeof(MemoryStatusEx)
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) == 0:
        raise OSError("GlobalMemoryStatusEx failed")
    return int(status.ullTotalPhys), int(status.ullAvailPhys)


def _linux_memory() -> tuple[int, int]:
    total = 0
    available = 0
    with open("/proc/meminfo", encoding="ascii") as stream:
        for line in stream:
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) * 1024
            elif line.startswith("MemAvailable:"):
                available = int(line.split()[1]) * 1024
    if total <= 0:
        raise OSError("MemTotal is missing")
    if available <= 0:
        available = total
    return total, available
