"""Cumulative resource enforcement for one bounded, resumable probe stage."""

from __future__ import annotations

import _thread
import ctypes
import gzip
import io
import json
import os
import threading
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
                total += max(int(memory.working), int(memory.peak_working))
            elif pid == os.getpid():
                raise OSError("resident memory observation unavailable")
        finally:
            kernel.CloseHandle(handle)
    return total


class StageBudget:
    """Persist active elapsed time; monitor the entire research directory and process tree."""

    def __init__(
        self, root: Path, stage: str, seconds: int, *, output_bytes: int = 1024**3
    ) -> None:
        self.output_bytes = output_bytes
        self.root = root
        self.path = root / ".work" / f"{stage}-resources.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prior = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self.prior = float(prior.get("elapsed_seconds", 0))
        self.peak = int(prior.get("peak_tree_rss_bytes", 0))
        self.bytes_peak = int(prior.get("peak_output_bytes", 0))
        self.seconds = seconds
        self.start = time.monotonic()
        self.reason: str | None = prior.get("reason")
        self.failure: str | None = None
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._watch, daemon=True)

    def snapshot(self) -> dict[str, Any]:
        """Record cumulative stage usage, including source verification and publication."""
        return {
            "elapsed_seconds": self.prior + time.monotonic() - self.start,
            "peak_tree_rss_bytes": self.peak,
            "peak_output_bytes": self.bytes_peak,
            "limit_seconds": self.seconds,
            "limit_rss_bytes": 2 * 1024**3,
            "limit_output_bytes": self.output_bytes,
            "reason": self.reason,
            "sampling_seconds": 0.5,
            "termination": "watchdog_interrupt_at_python_boundary",
        }

    def _watch(self) -> None:
        try:
            while not self.stop_event.is_set():
                self.peak = max(self.peak, tree_rss())
                size = directory_bytes(self.root)
                self.bytes_peak = max(self.bytes_peak, size)
                elapsed = self.prior + time.monotonic() - self.start
                self.reason = self.reason or (
                    "elapsed"
                    if elapsed >= self.seconds
                    else "rss"
                    if self.peak >= 2 * 1024**3
                    else "output"
                    if size >= self.output_bytes - 65536
                    else None
                )
                usage = self.snapshot()
                # 突然终止时保留下一采样片的时间额度，避免反复重启扣除未落盘工时。
                usage["elapsed_seconds"] += 0.5
                atomic_json(self.path, usage)
                if self.reason:
                    if not self.stop_event.is_set():
                        _thread.interrupt_main()
                    return
                self.stop_event.wait(0.5)
        except OSError:
            self.failure = "resource_monitor_failed"
            _thread.interrupt_main()

    def check(self) -> None:
        """Stop before each read/compute/write unit when a monitor limit is observed."""
        if self.failure:
            raise OSError("resource monitor failed")
        self.peak = max(self.peak, tree_rss())
        if self.peak >= 2 * 1024**3:
            self.reason = "rss"
        if self.bytes_peak >= self.output_bytes - 65536:
            self.reason = "output"
        if self.reason or self.prior + time.monotonic() - self.start >= self.seconds:
            self.reason = self.reason or "elapsed"
            raise AdaptiveBudgetExceeded(self.reason)

    def write_json(self, path: Path, payload: dict[str, Any]) -> None:
        """Check the temporary JSON copy against the same directory budget before writing."""
        self.check()
        size = len(
            (
                json.dumps(payload, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False)
                + "\n"
            ).encode("utf-8")
        )
        total = directory_bytes(self.root)
        if total + size > self.output_bytes - 65536:
            self.reason = "output"
            raise AdaptiveBudgetExceeded("output")
        atomic_json(path, payload)
        self.bytes_peak = max(self.bytes_peak, total + size)
        self.check()

    def write_csv(self, path: Path, frame: pd.DataFrame) -> None:
        """Limit each compressed write before it consumes the reserved stop-report space."""
        self.check()
        path.parent.mkdir(parents=True, exist_ok=True)
        old_size = path.stat().st_size if path.exists() else 0
        total = directory_bytes(self.root)
        remaining = self.output_bytes - 65536 - total + old_size
        owner = self

        class LimitedFile(io.RawIOBase):
            def __init__(self, stream: Any) -> None:
                self.stream = stream
                self.written = 0

            def writable(self) -> bool:
                return True

            def write(self, buffer: Any) -> int:
                if self.written + len(buffer) > remaining:
                    owner.reason = "output"
                    raise AdaptiveBudgetExceeded("output")
                owner.check()
                result = int(self.stream.write(buffer))
                self.written += result
                owner.bytes_peak = max(owner.bytes_peak, total - old_size + self.written)
                return result

        with path.open("wb") as stream:
            with (
                gzip.GzipFile(
                    filename="", fileobj=LimitedFile(stream), mode="wb", mtime=0
                ) as zipped,
                io.TextIOWrapper(zipped, encoding="utf-8", newline="") as text,
            ):
                frame.to_csv(text, index=False, lineterminator="\n")
            stream.flush()
            os.fsync(stream.fileno())
        self.check()

    def __enter__(self) -> StageBudget:
        self.check()
        self.thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.stop_event.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=5)
        atomic_json(self.path, self.snapshot())
