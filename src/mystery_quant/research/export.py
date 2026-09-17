"""Bounded repository export with frozen calendar, source evidence and manifests."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from time import perf_counter
from typing import Protocol

import pandas as pd

from mystery_quant.constants import STOCK_ST_DATASET, STOCK_SUSPEND_DATASET
from mystery_quant.data.repository import DataRepository
from mystery_quant.research.artifacts import (
    file_identity,
    new_research_directory,
    source_identities,
    write_contract_files,
    write_record,
)
from mystery_quant.research.inputs import build_export_frames, normalize_raw

DATASETS = (
    "raw.stock_daily",
    "raw.stock_daily_basic",
    "raw.stock_adj_factor",
    "raw.stock_limit",
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)


class ResearchRepository(DataRepository, Protocol):
    """Existing raw reads plus the partition audit required for event absence."""

    def get_partition_observations(
        self, dataset: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        """Return latest actual partition evidence, including failures."""
        ...


def export_short_holding_inputs(
    repository: ResearchRepository,
    root: Path,
    start_date: date = date(2017, 1, 1),
    end_date: date = date(2026, 9, 10),
    batch_days: int = 20,
    progress: Callable[[str], None] | None = None,
) -> Path:
    """Export retrospective research inputs in bounded market-session batches.

    Args:
        repository: Public raw/audit read boundary; never a direct SQL connection.
        root: Parent outputs directory; each invocation creates a separate export.
        start_date: Inclusive requested first signal date.
        end_date: Inclusive last source date, capped by the frozen study cutoff.
        batch_days: Output sessions per batch; nine extra sessions warm up counts.
        progress: Optional concise progress callback, disabled in offline tests.

    Returns:
        Unique export directory with CSVs, frozen contract and terminal manifest.
        Empty and partially covered data produce documented outputs without repair.

    Raises:
        ValueError: Invalid bounds or batch size.
        OSError: Output failure. Repository errors propagate without database writes.
    """
    if start_date > end_date or end_date > date(2026, 9, 10) or batch_days < 1:
        raise ValueError("invalid export dates or batch size for frozen contract")
    started = perf_counter()
    destination = new_research_directory(root, "inputs")
    write_contract_files(destination)
    manifest: dict[str, object] = {
        "status": "running",
        "start_date": start_date,
        "end_date": end_date,
        "batch_days": batch_days,
        "source_code": source_identities(),
        "source_mode": "read-only retrospective raw; not ingestion-time point-in-time snapshots",
    }
    write_record(destination / "manifest.json", manifest)
    calendar = pd.DatetimeIndex(pd.to_datetime(repository.get_trading_dates(end_date=end_date)))
    output_dates = calendar[calendar >= pd.Timestamp(start_date)]
    pd.DataFrame({"trade_date": output_dates}).to_csv(destination / "calendar.csv", index=False)
    counts: dict[str, int] = {"features": 0, "prices": 0, "universe": 0}
    batch_records = []
    try:
        for offset in range(0, len(output_dates), batch_days):
            dates = output_dates[offset : offset + batch_days]
            first_position = calendar.get_indexer(dates[:1])[0]
            warmup = calendar[max(0, first_position - 9) : first_position + len(dates)]
            start, end = warmup[0].date(), dates[-1].date()
            frames = {
                name: normalize_raw(repository.get_raw(name, start, end)) for name in DATASETS
            }
            observations = {
                name: repository.get_partition_observations(name, start, end)
                for name in (STOCK_ST_DATASET, STOCK_SUSPEND_DATASET)
            }
            factors, prices, universe = build_export_frames(frames, observations, warmup)
            for name, frame, column in (
                ("features", factors, "signal_date"),
                ("prices", prices, "trade_date"),
                ("universe", universe, "signal_date"),
            ):
                frame = frame.loc[frame[column].isin(dates)].sort_values([column, "ts_code"])
                frame.to_csv(destination / f"{name}.csv", index=False, mode="a", header=offset == 0)
                counts[name] += len(frame)
            audit = pd.concat(list(observations.values()), ignore_index=True)
            audit = audit.loc[pd.to_datetime(audit.partition_date).isin(dates)]
            audit.to_csv(
                destination / "observations.csv", index=False, mode="a", header=offset == 0
            )
            # 仅哈希实际读取帧，记录预热重读范围，不扫描整个活动库
            source_digests = {name: _frame_digest(frame) for name, frame in frames.items()}
            batch_records.append({"start": start, "end": end, "source_frames": source_digests})
            if progress:
                progress(
                    f"research-export completed_dates={min(offset + batch_days, len(output_dates))}"
                    f"/{len(output_dates)} features={counts['features']}"
                )
        if not len(output_dates):
            for name, columns in {
                "features": ["signal_date", "ts_code", "turnover_rate_free", "limit_up_count_10d"],
                "prices": [
                    "trade_date",
                    "ts_code",
                    "open",
                    "close",
                    "adj_factor",
                    "up_limit",
                    "down_limit",
                    "is_full_day_suspended",
                ],
                "universe": ["signal_date", "ts_code", "is_st", "pool_status"],
                "observations": ["dataset", "partition_date", "observation_status"],
            }.items():
                pd.DataFrame(columns=columns).to_csv(destination / f"{name}.csv", index=False)
        write_record(destination / "source_batches.json", batch_records)
        manifest.update(
            status="succeeded",
            rows=counts,
            market_dates=len(output_dates),
            elapsed_seconds=perf_counter() - started,
            files=[
                file_identity(path)
                for path in sorted(destination.iterdir())
                if path.name != "manifest.json"
            ],
        )
        write_record(destination / "manifest.json", manifest)
    except Exception as exc:
        # 导出失败只标记自身目录，保留审计；不修改数据库或上一轮产物
        manifest.update(
            status="failed", error_type=type(exc).__name__, elapsed_seconds=perf_counter() - started
        )
        write_record(destination / "manifest.json", manifest)
        raise
    return destination


def _frame_digest(frame: pd.DataFrame) -> dict[str, object]:
    import hashlib

    digest = hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes()
    ).hexdigest()
    return {"rows": len(frame), "columns": list(frame.columns), "sha256": digest}
