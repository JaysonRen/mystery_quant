"""Cumulative resource enforcement for one bounded, resumable probe stage."""

from __future__ import annotations

import ctypes
import gzip
import io
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pandas as pd

from mystery_quant.dataset.artifacts import replace_with_sharing_retry, write_json


def atomic_json(path: Path, payload: dict[str, Any]) -> None:
    """Persist a complete JSON file using the established Windows replacement policy."""
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    write_json(temporary, payload)
    replace_with_sharing_retry(temporary, path)


class AdaptiveBudgetExceeded(RuntimeError):
    """The frozen stage budget was reached; it is a normal research stop."""


def directory_bytes(root: Path) -> int:
    """Count current files, tolerating atomic temporary-file disappearance."""
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except FileNotFoundError:
            continue
    return total


def tree_rss() -> int:
    """Read resident memory for this process and descendants using native interfaces."""
    if os.name != "nt":
        parents, sizes = {}, {}
        for folder in Path("/proc").iterdir():
            if not folder.name.isdigit():
                continue
            try:
                tail = (folder / "stat").read_text().rsplit(")", 1)[1].split()
                parents[int(folder.name)] = int(tail[1])
                sizes[int(folder.name)] = int(tail[21]) * cast(Any, os).sysconf("SC_PAGE_SIZE")
            except (FileNotFoundError, ProcessLookupError, PermissionError):
                continue
        members = {os.getpid()}
        while True:
            expanded = members | {pid for pid, parent in parents.items() if parent in members}
            if expanded == members:
                return sum(sizes.get(pid, 0) for pid in members)
            members = expanded
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("exe", wintypes.WCHAR * 260),
        ]

    class Memory(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (name, ctypes.c_size_t)
            for name in (
                "peak_working",
                "working",
                "peak_paged",
                "paged",
                "peak_nonpaged",
                "nonpaged",
                "pagefile",
                "peak_pagefile",
                "private",
            )
        ]

    kernel: Any = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi: Any = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Memory), wintypes.DWORD]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError("process tree resource observation unavailable")
    parents = {}
    entry = ProcessEntry()
    entry.size = ctypes.sizeof(entry)
    try:
        valid = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while valid:
            parents[int(entry.pid)] = int(entry.parent)
            valid = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    members = {os.getpid()}
    while True:
        expanded = members | {pid for pid, parent in parents.items() if parent in members}
        if expanded == members:
            break
        members = expanded
    total = 0
    for pid in members:
        handle = kernel.OpenProcess(0x410, False, pid)
        if not handle:
            if pid == os.getpid():
                raise OSError("resident memory observation unavailable")
            continue
        memory = Memory()
        memory.size = ctypes.sizeof(memory)
        try:
            if psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.size):
                total += int(memory.working)
            elif pid == os.getpid():
                raise OSError("resident memory observation unavailable")
        finally:
            kernel.CloseHandle(handle)
    return total


class StageBudget:
    """Warn on elapsed/output size; pause at safe boundaries on current pressure."""

    def __init__(
        self,
        root: Path,
        stage: str,
        seconds: int = 7200,
        *,
        output_bytes: int = 1024**3,
        rss_bytes: int = 2 * 1024**3,
        disk_free_bytes: int = 2 * 1024**3,
    ) -> None:
        self.root = root
        self.path = root / ".work" / f"{stage}-resources.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prior = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self.prior = float(prior.get("elapsed_seconds", 0))
        self.other_stage_elapsed = sum(
            float(json.loads(path.read_text("utf-8")).get("elapsed_seconds", 0))
            for path in self.path.parent.glob("*-resources.json")
            if path != self.path
        )
        self.peak = int(prior.get("peak_tree_rss_bytes", 0))
        self.bytes_peak = int(prior.get("peak_output_bytes", 0))
        self.warnings: list[str] = list(prior.get("warnings", []))
        self.seconds, self.output_bytes = seconds, output_bytes
        self.rss_bytes, self.disk_free_bytes = rss_bytes, disk_free_bytes
        self.start = time.monotonic()
        self.reason: str | None = None
        self.current = 0
        self.current_output_bytes = 0
        self.last_sample = float("-inf")
        self.failure: str | None = None

    def snapshot(self) -> dict[str, Any]:
        """Keep current pressure separate from cumulative historical maxima."""
        return {
            "elapsed_seconds": self.prior + time.monotonic() - self.start,
            "task_elapsed_seconds": self.other_stage_elapsed
            + self.prior
            + time.monotonic()
            - self.start,
            "current_tree_rss_bytes": self.current,
            "peak_tree_rss_bytes": self.peak,
            "peak_output_bytes": self.bytes_peak,
            "current_output_bytes": self.current_output_bytes,
            "warn_seconds": self.seconds,
            "pause_rss_bytes": self.rss_bytes,
            "warn_output_bytes": self.output_bytes,
            "pause_disk_free_bytes": self.disk_free_bytes,
            "reason": self.reason,
            "warnings": self.warnings,
            "sampling_seconds": 0.5,
            "termination": "cooperative_safe_boundary",
        }

    def check(self) -> None:
        """Sample current process-tree RSS and disk, without a watchdog interruption."""
        now = time.monotonic()
        if now - self.last_sample >= 0.5:
            self.current = tree_rss()
            self.peak = max(self.peak, self.current)
            self.current_output_bytes = directory_bytes(self.root)
            self.bytes_peak = max(self.bytes_peak, self.current_output_bytes)
            self.reason = (
                "rss"
                if self.current >= self.rss_bytes
                else "disk"
                if shutil.disk_usage(self.root).free < self.disk_free_bytes
                else None
            )
            for condition, warning in (
                (
                    self.other_stage_elapsed + self.prior + now - self.start >= self.seconds,
                    "elapsed",
                ),
                (self.current_output_bytes > self.output_bytes, "output"),
            ):
                if condition and warning not in self.warnings:
                    from loguru import logger

                    logger.warning("adaptive-short resource warning={}", warning)
                    self.warnings.append(warning)
            self.last_sample = now
            atomic_json(self.path, self.snapshot())
        if self.reason:
            raise AdaptiveBudgetExceeded(self.reason)

    def write_json(self, path: Path, payload: dict[str, Any]) -> None:
        """Write atomically after checking current resource pressure."""
        self.check()
        atomic_json(path, payload)

    def write_csv(self, path: Path, frame: pd.DataFrame) -> None:
        """Write a complete compressed file before installing it atomically."""
        self.check()
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
        with temporary.open("wb") as stream:
            with (
                gzip.GzipFile(filename="", fileobj=stream, mode="wb", mtime=0) as zipped,
                io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text,
            ):
                frame.to_csv(text, index=False, lineterminator="\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.check()
        replace_with_sharing_retry(temporary, path)

    def __enter__(self) -> StageBudget:
        self.check()
        return self

    def __exit__(self, *args: object) -> None:
        # 写盘失败时保留此前有效检查点，不覆盖原始中断原因。
        try:
            atomic_json(self.path, self.snapshot())
        except OSError:
            if not any(args):
                raise
