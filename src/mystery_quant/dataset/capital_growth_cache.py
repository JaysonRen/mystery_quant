"""Disposable monthly float64 training cache, bound to authoritative input manifests."""

from __future__ import annotations

import os
import shutil
from collections import OrderedDict
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any
from uuid import uuid4

import numpy as np
import pandas as pd

from mystery_quant.dataset.artifacts import replace_with_sharing_retry
from mystery_quant.dataset.capital_growth_artifacts import (
    file_hash,
    read_csv,
    read_json,
    seal,
    verify,
    write_json,
)
from mystery_quant.selection.capital_growth_contract import FEATURES, HORIZONS, KEYS, GrowthError


class GrowthTrainingCache:
    """Reuse month parsing across horizons, retaining at most a configured mapped byte count."""

    def __init__(
        self,
        blocks: Path,
        root: Path,
        maximum_bytes: int,
        check: Callable[[], None],
        count: Callable[[str, int], None],
    ) -> None:
        self.blocks, self.root, self.maximum_bytes = blocks, root, maximum_bytes
        self.check, self.count = check, count
        self.items: OrderedDict[str, tuple[dict[str, Any], str, tuple[int, ...]]] = OrderedDict()
        self.bytes = 0
        self.needs_trim = True

    def close(self) -> None:
        """Release all mapped file handles before Windows publication or replacement."""
        while self.items:
            self._evict()

    def _evict(self) -> None:
        _, (arrays, _, _) = self.items.popitem(last=False)
        self.bytes -= sum(a.nbytes for a in arrays.values())
        self._close_arrays(arrays)
        self.count("cache_evictions", 1)

    @staticmethod
    def _close_arrays(arrays: dict[str, Any]) -> None:
        for array in arrays.values():
            mapping = getattr(array, "_mmap", None)
            if mapping is not None:
                mapping.close()

    def _check_path(self, path: Path) -> None:
        if path.parent.resolve() != self.root.resolve() or not path.resolve().is_relative_to(
            self.root.resolve()
        ):
            raise GrowthError("numeric cache path escapes its dedicated root")

    def _remove(self, path: Path) -> None:
        self._check_path(path)
        shutil.rmtree(path)

    @classmethod
    def _open(cls, directory: Path) -> dict[str, Any]:
        arrays: dict[str, Any] = {}
        try:
            for name in ("features", "targets", "known", "dates", "codes"):
                arrays[name] = np.load(directory / f"{name}.npy", mmap_mode="r", allow_pickle=False)
            n = len(arrays["dates"])
            shapes = {
                "features": (n, len(FEATURES)),
                "targets": (n, len(HORIZONS)),
                "known": (n, len(HORIZONS)),
                "dates": (n,),
                "codes": (n,),
            }
            dtypes = {
                "features": np.dtype("float64"),
                "targets": np.dtype("float64"),
                "known": np.dtype("int32"),
                "dates": np.dtype("int32"),
                "codes": np.dtype("U9"),
            }
            if any(arrays[k].shape != shapes[k] or arrays[k].dtype != dtypes[k] for k in arrays):
                raise GrowthError("numeric cache shape or precision mismatch")
            return arrays
        except (OSError, ValueError, TypeError):
            cls._close_arrays(arrays)
            raise

    def _build(self, month: str, source_hash: str) -> None:
        source = self.blocks / month / "input"
        verify(source)
        self.check()
        features = read_csv(source / "features.csv.gz")
        if tuple(features.columns) != (*KEYS, *FEATURES) or features.duplicated(list(KEYS)).any():
            raise GrowthError("incompatible cached feature schema")
        quality = read_csv(source / "quality.csv.gz")
        selected = features.merge(
            quality.loc[quality.eligible.eq(True), list(KEYS)],
            on=list(KEYS),
            validate="one_to_one",
        )
        labels = read_csv(source / "labels.csv.gz")
        self.count("training_csv_reads", 3)
        index = pd.MultiIndex.from_frame(selected[list(KEYS)])
        values = selected[list(FEATURES)].to_numpy(dtype=np.float64, copy=True)
        targets = np.full((len(selected), len(HORIZONS)), np.nan, dtype=np.float64)
        known = np.full(targets.shape, -1, dtype=np.int32)
        for j, horizon in enumerate(HORIZONS):
            part = labels.loc[labels.horizon.eq(horizon)].set_index(list(KEYS)).reindex(index)
            targets[:, j] = part.price_return.to_numpy(dtype=np.float64)
            known[:, j] = [d.toordinal() if pd.notna(d) else -1 for d in part.label_known_date]
        arrays = {
            "features": values,
            "targets": targets,
            "known": known,
            "dates": np.asarray([d.toordinal() for d in selected.signal_date], dtype=np.int32),
            "codes": selected.ts_code.to_numpy(dtype="U9"),
        }
        if np.isinf(values).any() or np.isinf(targets).any():
            raise GrowthError("infinite cached training value")
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.root / (".building-" + month + "-" + uuid4().hex)
        temporary.mkdir()
        try:
            for name, array in arrays.items():
                self.check()
                np.save(temporary / f"{name}.npy", array, allow_pickle=False)
            write_json(
                temporary / "cache.json",
                {
                    "revision": 1,
                    "source_manifest_sha256": source_hash,
                    "features": FEATURES,
                    "horizons": HORIZONS,
                },
            )
            seal(temporary)
            verify(temporary)
            destination = self.root / month
            self._check_path(destination)
            if destination.exists():
                retained = self.root / (".invalid-" + month + "-" + uuid4().hex)
                self._check_path(retained)
                replace_with_sharing_retry(destination, retained)
                self._remove(retained)
            replace_with_sharing_retry(temporary, destination)
            self.count("cache_builds", 1)
            self.needs_trim = True
        finally:
            if temporary.exists():
                self._remove(temporary)

    def _signature(self, month: str) -> tuple[int, ...]:
        """Notice cache or authoritative input edits before reusing open mappings."""
        paths = sorted((self.root / month).glob("*")) + sorted(
            (self.blocks / month / "input").glob("*")
        )
        return tuple(
            value
            for p in paths
            if p.is_file()
            for value in (p.stat().st_size, p.stat().st_mtime_ns)
        )

    def _trim_disk(self, protected: str) -> None:
        """Bound disposable month files and open mappings, preserving authoritative CSV."""
        directories = [
            p
            for p in self.root.iterdir()
            if p.is_dir()
            and len(p.name) == 7
            and p.name[4] == "-"
            and p.name.replace("-", "").isdigit()
        ]
        sizes = {p: sum(f.stat().st_size for f in p.iterdir() if f.is_file()) for p in directories}
        total = sum(sizes.values())
        for path in sorted(directories, key=lambda p: p.stat().st_mtime_ns):
            if total <= self.maximum_bytes:
                break
            if path.name == protected:
                continue
            cached = self.items.pop(path.name, None)
            if cached:
                self.bytes -= sum(a.nbytes for a in cached[0].values())
                self._close_arrays(cached[0])
            self._remove(path)
            total -= sizes[path]
            self.count("cache_disk_evictions", 1)
        self.needs_trim = False

    def frame(self, month: str, days: tuple[date, ...], horizon: int, before: date) -> pd.DataFrame:
        """Return original row order and mature targets; arrays never escape mapped lifetimes."""
        source_hash = file_hash(self.blocks / month / "input/manifest.json")
        directory = self.root / month
        self._check_path(directory)
        signature = self._signature(month)
        cached = self.items.pop(month, None)
        arrays: dict[str, Any] = {}
        retained = False
        if cached and cached[1:] == (source_hash, signature):
            self.items[month] = cached
            arrays, retained = cached[0], True
            self.count("cache_memory_hits", 1)
        else:
            if cached:
                self.bytes -= sum(a.nbytes for a in cached[0].values())
                self._close_arrays(cached[0])
            try:
                verify(directory)
                metadata = read_json(directory / "cache.json")
                if metadata != {
                    "revision": 1,
                    "source_manifest_sha256": source_hash,
                    "features": list(FEATURES),
                    "horizons": list(HORIZONS),
                }:
                    raise GrowthError("stale numeric cache")
                # 核验权威输入一次后才复用派生缓存，不能让缓存替代来源检查。
                verify(self.blocks / month / "input")
                self.count("cache_disk_hits", 1)
            except (OSError, ValueError, KeyError):
                self._build(month, source_hash)
            try:
                arrays = self._open(directory)
            except (OSError, ValueError, TypeError):
                self._build(month, source_hash)
                arrays = self._open(directory)
            size = sum(a.nbytes for a in arrays.values())
            while self.items and self.bytes + size > self.maximum_bytes:
                self._evict()
            disk_size = sum(p.stat().st_size for p in directory.iterdir() if p.is_file())
            if size <= self.maximum_bytes and disk_size <= self.maximum_bytes:
                signature = self._signature(month)
                self.items[month] = arrays, source_hash, signature
                self.bytes += size
                retained = True
        self.count("training_cache_requests", 1)
        try:
            mask = np.isin(arrays["dates"], [d.toordinal() for d in days])
            ordinals = arrays["dates"][mask]
            lookup = {int(d): date.fromordinal(int(d)) for d in np.unique(ordinals)}
            frame = pd.DataFrame(arrays["features"][mask].copy(), columns=FEATURES)
            frame.insert(0, "ts_code", arrays["codes"][mask].copy())
            frame.insert(0, "signal_date", [lookup[int(d)] for d in ordinals])
            j = HORIZONS.index(horizon)
            known_days = arrays["known"][mask, j]
            target = arrays["targets"][mask, j].copy()
            target[(known_days < 0) | (known_days >= before.toordinal())] = np.nan
            frame["price_return"] = target
            frame["label_known_date"] = [
                date.fromordinal(int(d)) if d > 0 else None for d in known_days
            ]
            os.utime(directory, None)
            if self.needs_trim:
                self._trim_disk(month)
            return frame
        finally:
            if not retained:
                self._close_arrays(arrays)
                self._remove(directory)
