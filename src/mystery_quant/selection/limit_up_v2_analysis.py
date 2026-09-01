"""Streaming data-quality analysis for the memmap-backed v2 feature store."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final
from uuid import uuid4

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.selection.limit_up_v2_contract import (
    EXTRA_FEATURE_COLUMNS,
    FEATURE_COLUMNS,
    REPORT_FILENAME,
)
from mystery_quant.selection.limit_up_v2_store import V2DatasetStore, write_manifest

ANALYSIS_FILENAME: Final[str] = "dataset_analysis.json"
PROFILE_FILENAME: Final[str] = "feature_profile.csv"
CLUSTERS_FILENAME: Final[str] = "correlation_clusters.json"
SELECTED_FEATURES_FILENAME: Final[str] = "selected_features.json"
ANALYSIS_CHUNK_ROWS: Final[int] = 100_000
CORRELATION_SAMPLE_ROWS: Final[int] = 50_000
CORRELATION_THRESHOLD: Final[float] = 0.995
CORRELATION_LOCK_DATE: Final[np.datetime64] = np.datetime64("2022-12-31", "D")


@dataclass(frozen=True)
class V2AnalysisResult:
    """Saved static-analysis findings used to initialize model experiments."""

    rows: int
    constant_features: tuple[str, ...]
    duplicate_features: tuple[str, ...]
    correlation_clusters: tuple[tuple[str, ...], ...]
    selected_features: tuple[str, ...]
    output_path: Path


def analyze_store(dataset_dir: Path) -> V2AnalysisResult:
    """Analyze all history rows without loading the complete matrix into RAM."""
    store = V2DatasetStore.load(dataset_dir)
    cached = _load_cached_analysis(dataset_dir, store)
    if cached is not None:
        return cached
    missing, minima, maxima, digests = _scan_feature_profiles(store)
    constants = tuple(
        column
        for index, column in enumerate(FEATURE_COLUMNS)
        if missing[index] == store.rows or minima[index] == maxima[index]
    )
    duplicate_map = _confirmed_duplicates(store, constants, digests)
    duplicate = tuple(column for column in FEATURE_COLUMNS if column in duplicate_map)
    selected = tuple(
        column
        for column in FEATURE_COLUMNS
        if column not in constants and column not in duplicate_map
    )
    clusters, correlations, correlation_rows = _correlation_clusters(store, selected)
    missing_rates = missing.astype(np.float64) / max(store.rows, 1)
    profiles = pd.DataFrame(
        {
            "feature": FEATURE_COLUMNS,
            "source": [
                "v2_extension" if name in EXTRA_FEATURE_COLUMNS else "shared_point_in_time"
                for name in FEATURE_COLUMNS
            ],
            "missing_rate": missing_rates,
            "minimum": minima,
            "maximum": maxima,
            "is_constant": [name in constants for name in FEATURE_COLUMNS],
            "duplicate_of": [duplicate_map.get(name, "") for name in FEATURE_COLUMNS],
            "is_static_selected": [name in selected for name in FEATURE_COLUMNS],
        }
    )
    _write_csv(profiles, dataset_dir / PROFILE_FILENAME)
    cluster_payload = {
        "threshold": CORRELATION_THRESHOLD,
        "sample_rows": correlation_rows,
        "sample_end_date": str(CORRELATION_LOCK_DATE),
        "clusters": [
            {
                "features": list(cluster),
                "representative": _cluster_representative(cluster, missing_rates),
            }
            for cluster in clusters
        ],
        "pairs": correlations,
        "note": "clusters are ablation candidates and are not statically removed",
    }
    write_manifest(dataset_dir / CLUSTERS_FILENAME, cluster_payload)
    write_manifest(
        dataset_dir / SELECTED_FEATURES_FILENAME,
        {
            "dataset_fingerprint": store.dataset_fingerprint,
            "selection_stage": "static_only",
            "features": list(selected),
        },
    )
    analysis = {
        "dataset_fingerprint": store.dataset_fingerprint,
        "rows": store.rows,
        "labeled_rows": int(np.isin(store.labels, (0, 1)).sum()),
        "positives": int((store.labels == 1).sum()),
        "constant_features": list(constants),
        "duplicate_features": duplicate_map,
        "correlation_clusters": [list(cluster) for cluster in clusters],
        "selected_features": list(selected),
    }
    write_manifest(dataset_dir / ANALYSIS_FILENAME, analysis)
    _merge_dataset_report(dataset_dir, analysis)
    return V2AnalysisResult(
        store.rows,
        constants,
        duplicate,
        clusters,
        selected,
        dataset_dir / ANALYSIS_FILENAME,
    )


def _load_cached_analysis(dataset_dir: Path, store: V2DatasetStore) -> V2AnalysisResult | None:
    path = dataset_dir / ANALYSIS_FILENAME
    required = (
        dataset_dir / PROFILE_FILENAME,
        dataset_dir / CLUSTERS_FILENAME,
        dataset_dir / SELECTED_FEATURES_FILENAME,
    )
    if not path.is_file() or any(not artifact.is_file() for artifact in required):
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("dataset_fingerprint") != store.dataset_fingerprint
    ):
        return None
    constants = tuple(str(value) for value in payload.get("constant_features", []))
    duplicate_payload = payload.get("duplicate_features", {})
    duplicates = (
        tuple(str(value) for value in duplicate_payload)
        if isinstance(duplicate_payload, dict)
        else ()
    )
    raw_clusters = payload.get("correlation_clusters", [])
    clusters = (
        tuple(tuple(str(value) for value in cluster) for cluster in raw_clusters)
        if isinstance(raw_clusters, list)
        else ()
    )
    selected = tuple(str(value) for value in payload.get("selected_features", []))
    return V2AnalysisResult(store.rows, constants, duplicates, clusters, selected, path)


def _scan_feature_profiles(
    store: V2DatasetStore,
) -> tuple[
    NDArray[np.int64],
    NDArray[np.float64],
    NDArray[np.float64],
    tuple[bytes, ...],
]:
    columns = len(FEATURE_COLUMNS)
    missing = np.zeros(columns, dtype=np.int64)
    minima = np.full(columns, np.inf, dtype=np.float64)
    maxima = np.full(columns, -np.inf, dtype=np.float64)
    hashers = [hashlib.sha256() for _ in FEATURE_COLUMNS]
    for start in range(0, store.rows, ANALYSIS_CHUNK_ROWS):
        stop = min(start + ANALYSIS_CHUNK_ROWS, store.rows)
        rows = np.arange(start, stop, dtype=np.int64)
        block = store.read_feature_rows(rows, FEATURE_COLUMNS)
        missing_mask = np.isnan(block)
        missing += missing_mask.sum(axis=0)
        chunk_min = np.where(missing_mask, np.inf, block).min(axis=0)
        chunk_max = np.where(missing_mask, -np.inf, block).max(axis=0)
        finite_min = np.isfinite(chunk_min)
        finite_max = np.isfinite(chunk_max)
        minima[finite_min] = np.minimum(minima[finite_min], chunk_min[finite_min])
        maxima[finite_max] = np.maximum(maxima[finite_max], chunk_max[finite_max])
        normalized = np.ascontiguousarray(block, dtype="<f4")
        normalized[missing_mask] = np.float32(np.nan)
        for index, hasher in enumerate(hashers):
            hasher.update(normalized[:, index].tobytes())
    minima[~np.isfinite(minima)] = np.nan
    maxima[~np.isfinite(maxima)] = np.nan
    return missing, minima, maxima, tuple(hasher.digest() for hasher in hashers)


def _confirmed_duplicates(
    store: V2DatasetStore,
    constants: tuple[str, ...],
    digests: tuple[bytes, ...],
) -> dict[str, str]:
    by_digest: dict[bytes, list[str]] = {}
    for column, digest in zip(FEATURE_COLUMNS, digests, strict=True):
        if column not in constants:
            by_digest.setdefault(digest, []).append(column)
    duplicates: dict[str, str] = {}
    for candidates in by_digest.values():
        representatives: list[str] = []
        for column in candidates:
            matched = next(
                (other for other in representatives if _columns_equal(store, other, column)),
                None,
            )
            if matched is None:
                representatives.append(column)
            else:
                duplicates[column] = matched
    return duplicates


def _columns_equal(store: V2DatasetStore, first: str, second: str) -> bool:
    for start in range(0, store.rows, ANALYSIS_CHUNK_ROWS):
        stop = min(start + ANALYSIS_CHUNK_ROWS, store.rows)
        rows = np.arange(start, stop, dtype=np.int64)
        block = store.read_feature_rows(rows, (first, second))
        if not bool(np.all((block[:, 0] == block[:, 1]) | np.isnan(block).all(axis=1))):
            return False
    return True


def _correlation_clusters(
    store: V2DatasetStore,
    selected: tuple[str, ...],
) -> tuple[tuple[tuple[str, ...], ...], list[dict[str, float | str]], int]:
    if len(selected) < 2 or store.rows == 0:
        return (), [], 0
    eligible_rows = np.flatnonzero(store.signal_dates <= CORRELATION_LOCK_DATE).astype(np.int64)
    if len(eligible_rows) == 0:
        raise ValueError("v2 correlation analysis has no rows through 2022")
    sample_size = min(len(eligible_rows), CORRELATION_SAMPLE_ROWS)
    positions = np.unique(np.linspace(0, len(eligible_rows) - 1, num=sample_size, dtype=np.int64))
    sample_rows = eligible_rows[positions]
    sample = store.read_feature_rows(sample_rows, selected)
    correlation = pd.DataFrame(sample, columns=selected).corr(method="spearman")
    parent = list(range(len(selected)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first: int, second: int) -> None:
        root_first, root_second = find(first), find(second)
        if root_first != root_second:
            parent[root_second] = root_first

    pairs: list[dict[str, float | str]] = []
    values = correlation.to_numpy(dtype=np.float64)
    for first in range(len(selected)):
        for second in range(first + 1, len(selected)):
            value = values[first, second]
            if np.isfinite(value) and abs(value) >= CORRELATION_THRESHOLD:
                union(first, second)
                pairs.append(
                    {
                        "first": selected[first],
                        "second": selected[second],
                        "spearman": float(value),
                    }
                )
    grouped: dict[int, list[str]] = {}
    for index, column in enumerate(selected):
        grouped.setdefault(find(index), []).append(column)
    clusters = tuple(tuple(columns) for columns in grouped.values() if len(columns) > 1)
    return clusters, pairs, len(sample_rows)


def _cluster_representative(cluster: tuple[str, ...], missing_rates: NDArray[np.float64]) -> str:
    lookup = {name: index for index, name in enumerate(FEATURE_COLUMNS)}
    return min(cluster, key=lambda name: (missing_rates[lookup[name]], lookup[name]))


def _merge_dataset_report(dataset_dir: Path, analysis: dict[str, object]) -> None:
    path = dataset_dir / REPORT_FILENAME
    payload: dict[str, object] = {}
    if path.is_file():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            payload = loaded
    payload.update(
        {
            "constant_features": analysis["constant_features"],
            "duplicate_features": analysis["duplicate_features"],
            "correlation_clusters": analysis["correlation_clusters"],
            "selected_features": analysis["selected_features"],
            "static_analysis_status": "complete",
        }
    )
    write_manifest(path, payload)


def _write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        frame.to_csv(temporary, index=False, lineterminator="\n")
        os.replace(temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
