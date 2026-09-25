"""Build the V3 narrow sidecar from an existing completed generation."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import sys
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from typing import BinaryIO, cast

import pandas as pd
from loguru import logger

from mystery_quant.factors.swing_v3_features import MODEL_COLUMNS, SOURCE_COLUMNS, V3RollingFeatures
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

LABEL_COLUMNS = (
    "signal_date",
    "ts_code",
    "entry_date",
    "entry_status",
    "entry_reason_code",
    "entry_quantity",
    "entry_price_cents",
    "entry_total_cost_cents",
    "fixed_h1_return",
    "fixed_h1_status",
    "fixed_h2_return",
    "fixed_h2_status",
    "fixed_h3_return",
    "fixed_h3_status",
    "source_snapshot_id",
)
SIDECAR_COLUMNS = (
    "signal_date",
    "ts_code",
    *MODEL_COLUMNS,
    "universe_status",
    "feature_status",
    "local_eligibility_reason",
    "market_price_coverage",
    "log_median_amount20",
    "entry_date",
    "planned_exit_date_h2",
    "target_available_date_h2",
    "entry_status",
    "entry_reason_code",
    "fixed_h2_status",
    "target_net_h2_reference",
    "fixed_h1_return",
    "fixed_h1_status",
    "fixed_h3_return",
    "fixed_h3_status",
    "entry_quantity",
    "entry_total_cost_cents",
    "reference_close_cents",
    "source_snapshot_id",
    "source_generation_id",
    "data_quality_flags",
)


def process_peak_rss_bytes() -> int:
    """Return the operating system's peak resident memory for this process."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class MemoryCounters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t)
                for name in (
                    "peak_working_set",
                    "working_set",
                    "peak_paged_pool",
                    "paged_pool",
                    "peak_nonpaged_pool",
                    "nonpaged_pool",
                    "pagefile",
                    "peak_pagefile",
                )
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not psapi.GetProcessMemoryInfo(
            kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            raise OSError(ctypes.get_last_error(), "could not measure peak resident memory")
        return int(counters.peak_working_set)
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(peak if sys.platform == "darwin" else peak * 1024)


def _daily_groups(
    path: Path, columns: tuple[str, ...], read_bytes: list[int], chunk_rows: int = 20_000
) -> Iterator[tuple[str, pd.DataFrame]]:
    """Preserve complete dates across physical CSV chunk boundaries."""
    previous_key: tuple[str, str] | None = None
    tail = pd.DataFrame(columns=list(columns))
    with (
        path.open("rb") as raw,
        (
            gzip.GzipFile(fileobj=raw, mode="rb") if path.suffix == ".gz" else nullcontext(raw)
        ) as stream,
    ):
        for chunk in pd.read_csv(
            cast(BinaryIO, stream), usecols=list(columns), dtype=str, chunksize=chunk_rows
        ):
            read_bytes[0] = raw.tell()
            combined = pd.concat((tail, chunk), ignore_index=True)
            last_day = str(combined["signal_date"].iloc[-1])
            ready = combined.loc[combined["signal_date"] != last_day]
            tail = combined.loc[combined["signal_date"] == last_day].copy()
            for day, group in ready.groupby("signal_date", sort=False):
                key = (str(day), str(group["ts_code"].iloc[0]))
                if previous_key is not None and key <= previous_key:
                    raise ValueError("source CSV natural keys are not strictly ordered")
                codes = group["ts_code"]
                if not codes.is_monotonic_increasing or codes.duplicated().any():
                    raise ValueError("source CSV contains unordered or duplicate daily keys")
                previous_key = (str(day), str(codes.iloc[-1]))
                yield str(day), group
    if not tail.empty:
        day = str(tail["signal_date"].iloc[0])
        if previous_key is not None and (day, str(tail["ts_code"].iloc[0])) <= previous_key:
            raise ValueError("source CSV final day is unordered")
        if not tail["ts_code"].is_monotonic_increasing or tail["ts_code"].duplicated().any():
            raise ValueError("source CSV final day has unordered or duplicate keys")
        yield day, tail


def _shard_hash(path: Path, progress_callback: ProgressCallback | None) -> str:
    """Hash one shard with bounded memory and visible verification progress."""
    digest = hashlib.sha256()
    size = path.stat().st_size
    completed = 0
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            digest.update(block)
            completed += len(block)
            if progress_callback is not None:
                progress_callback(
                    ProgressUpdate(
                        "swing-v3-prepare", f"hash-{path.stem}", completed, max(size, 1), "byte"
                    )
                )
    return digest.hexdigest()


def prepare_v3_sidecar(
    plan_file: Path, output_root: Path, *, progress_callback: ProgressCallback | None = None
) -> Path:
    """Build month shards with frozen market-day windows and own-horizon labels.

    The original generation stays untouched. A failed build leaves only an
    unpublished staging directory; previously published sidecars are immutable.
    """
    started = time.monotonic()
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    generation = Path(plan["generation_path"])
    source_manifest = json.loads((generation / "manifest.json").read_text(encoding="utf-8"))
    source = plan["identity"]["source"]
    if (
        source_manifest["generation_id"] != source["generation_id"]
        or source_manifest["source_fingerprints"] != source["source_fingerprints"]
    ):
        raise ValueError("source generation identity changed")
    calendar_file = generation / source_manifest["calendar_path"]
    if hashlib.sha256(calendar_file.read_bytes()).hexdigest() != source["calendar_hash"]:
        raise ValueError("source calendar changed")
    calendar = pd.read_csv(calendar_file, usecols=["session_date"], dtype=str)[
        "session_date"
    ].tolist()
    dates = {day: index for index, day in enumerate(calendar)}
    start_index = max(0, plan["folds"][0]["fit"]["start_index"] - 25)
    last_day = plan["identity"]["cutoff"]
    sidecar_id = hashlib.sha256(json.dumps(plan["identity"], sort_keys=True).encode()).hexdigest()[
        :24
    ]
    published = output_root / "sidecars" / sidecar_id
    staging = published.with_name(f".{sidecar_id}.tmp")
    if published.exists():
        existing = json.loads((published / "manifest.json").read_text(encoding="utf-8"))
        if existing.get("plan_id") != plan["plan_id"] or existing.get("status") != "completed":
            raise ValueError("published sidecar has a different or incomplete identity")
        for shard in existing["months"]:
            path = published / shard["file"]
            if _shard_hash(path, progress_callback) != shard["sha256"]:
                raise ValueError("published sidecar shard changed")
        logger.info("swing-v3 prepare reused sidecar plan_id={}", plan["plan_id"])
        return published
    if staging.exists():
        raise ValueError("unpublished sidecar staging exists; inspect before retry")
    staging.mkdir(parents=True)
    feature_file = generation / source_manifest["features_path"]
    label_file = generation / source_manifest["labels_path"]
    logger.info("swing-v3 prepare reading source plan_id={} through={}", plan["plan_id"], last_day)
    feature_bytes, label_bytes = [0], [0]
    features = _daily_groups(feature_file, SOURCE_COLUMNS, feature_bytes)
    labels = _daily_groups(label_file, LABEL_COLUMNS, label_bytes)
    transform = V3RollingFeatures()
    source_rows = retained = compressed_bytes = 0
    counts: Counter[str] = Counter()
    month_rows: Counter[str] = Counter()
    last_index = start_index - 1
    last_source_index = -1
    for (feature_day, feature_frame), (label_day, label_frame) in zip(
        features, labels, strict=True
    ):
        if feature_day != label_day:
            raise ValueError("feature and label daily keys differ")
        if feature_day not in dates or dates[feature_day] <= last_source_index:
            raise ValueError("source dates are not ordered on the generation calendar")
        index = dates[feature_day]
        last_source_index = index
        if feature_day > last_day:
            break
        source_rows += len(feature_frame)
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate(
                    "swing-v3-prepare",
                    "sessions",
                    index + 1,
                    dates[last_day] + 1,
                    "session",
                    feature_day,
                )
            )
        if index < start_index:
            continue
        for _ in range(last_index + 1, index):
            transform.advance_empty_session()
        last_index = index
        if (
            not feature_frame["ts_code"]
            .reset_index(drop=True)
            .equals(label_frame["ts_code"].reset_index(drop=True))
        ):
            raise ValueError("feature and label daily natural keys differ")
        if label_frame["source_snapshot_id"].ne(source["source_snapshot_id"]).any():
            raise ValueError("label source snapshot changed")
        transformed = transform.transform(feature_frame)
        result = transformed.merge(
            label_frame.drop(columns="signal_date"), on="ts_code", validate="one_to_one", sort=False
        )
        exit_day = calendar[index + 3] if index + 3 < len(calendar) else None
        result["planned_exit_date_h2"] = exit_day
        result["target_available_date_h2"] = exit_day
        result["target_net_h2_reference"] = pd.to_numeric(
            result["fixed_h2_return"], errors="coerce"
        ).where(
            (result["entry_status"] == "entered")
            & (result["fixed_h2_status"] == "complete")
            & (exit_day is not None)
        )
        result["source_generation_id"] = source["generation_id"]
        result["data_quality_flags"] = result["source_quality_flags"].fillna("")
        month = feature_day[:7]
        shard = staging / f"{month}.csv.gz"
        previous_size = shard.stat().st_size if shard.exists() else 0
        with (
            shard.open("ab") as raw,
            gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6
            ) as compressed,
            io.TextIOWrapper(compressed, encoding="utf-8", newline="") as stream,
        ):
            result.loc[:, list(SIDECAR_COLUMNS)].to_csv(
                stream,
                index=False,
                header=previous_size == 0,
                lineterminator="\n",
                float_format="%.12g",
            )
        month_rows[month] += len(result)
        retained += len(result)
        counts.update(
            {str(key): int(value) for key, value in result["feature_status"].value_counts().items()}
        )
        compressed_bytes += shard.stat().st_size - previous_size
        if compressed_bytes > plan["resource_budget"]["max_sidecar_gib"] * 1024**3:
            raise ValueError("sidecar resource budget exceeded; staging preserved")
    months = [
        {
            "file": f"{month}.csv.gz",
            "month": month,
            "rows": rows,
            "bytes": (staging / f"{month}.csv.gz").stat().st_size,
            "sha256": _shard_hash(staging / f"{month}.csv.gz", progress_callback),
        }
        for month, rows in sorted(month_rows.items())
    ]
    pd.DataFrame(months).to_csv(staging / "month_index.csv", index=False)
    metadata = {
        "status": "completed",
        "plan_id": plan["plan_id"],
        "source_generation_id": source["generation_id"],
        "months": months,
        "rows_retained": retained,
        "source_rows_seen": source_rows,
        "rows_by_status": dict(counts),
        "source_read_bytes": feature_bytes[0] + label_bytes[0],
        "source_total_bytes_estimate": feature_file.stat().st_size + label_file.stat().st_size,
        "source_full_scan_count": int(feature_bytes[0] == feature_file.stat().st_size)
        + int(label_bytes[0] == label_file.stat().st_size),
        "source_scan_passes": 1,
        "sidecar_write_bytes": compressed_bytes,
        "sidecar_compression": "gzip-member-per-session-level6-mtime0",
        "wall_seconds": time.monotonic() - started,
        "peak_rss_bytes": process_peak_rss_bytes(),
        "physical_layout_hash": hashlib.sha256(b"monthly-csv-gzip-12g-v2").hexdigest(),
    }
    (staging / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    if metadata["peak_rss_bytes"] > plan["resource_budget"]["max_memory_mib"] * 1024**2:
        raise ValueError("sidecar memory budget exceeded; staging preserved")
    os.replace(staging, published)
    logger.info("swing-v3 prepare published plan_id={} rows={}", plan["plan_id"], retained)
    return published
