"""Bounded repository inputs, provenance and explicit execution evidence."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import pandas as pd

from mystery_quant.data.repository import DataRepository, DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.artifacts import source_frame_hash
from mystery_quant.dataset.surge_v2_events import build_surge_v2_execution_rows, execution_sessions
from mystery_quant.factors.adaptive_short import build_features, market_daily, market_features
from mystery_quant.selection.adaptive_short_contract import SOURCE_FIELDS
from mystery_quant.strategies.surge_v2_policy import SurgeV2Session


def status_rows(
    daily: pd.DataFrame, raw: dict[str, pd.DataFrame], observations: dict[str, pd.DataFrame]
) -> pd.DataFrame:
    """Preserve absent/unknown status and distinguish resumption from suspension."""
    result = daily[["trade_date", "ts_code"]].copy()
    for dataset, column in (
        ("raw.stock_st", "st_status"),
        ("raw.stock_suspend", "suspension_status"),
    ):
        known = set(
            observations[dataset].loc[
                observations[dataset].observation_status.isin(["rows_observed", "empty_confirmed"]),
                "partition_date",
            ]
        )
        frame = raw[dataset]
        flags: dict[Any, str]
        if dataset == "raw.stock_st":
            flags = {(row.trade_date, row.ts_code): "flagged" for row in frame.itertuples()}
        else:
            flags = {}
            for key, group in frame.groupby(["trade_date", "ts_code"]):
                values = [str(row.suspend_type).strip().upper() for row in group.itertuples()]
                # T 日资格排除当日停牌；竞价执行的时段判断仍由开盘适配器负责。
                flags[key] = (
                    "blocked"
                    if "S" in values
                    else "clear"
                    if all(value == "R" for value in values)
                    else "unknown"
                )
        result[column] = [
            flags.get((day, code), "clear" if day in known else "unknown")
            for day, code in zip(result.trade_date, result.ts_code, strict=True)
        ]
    return result


def month_bounds(day: date, end: date) -> tuple[date, date]:
    """Return a calendar month clipped to the explicit consumer horizon."""
    start = day.replace(day=1)
    following = date(day.year + int(day.month == 12), day.month % 12 + 1, 1)
    return start, min(end, following - timedelta(days=1))


def read_raw(
    repository: DataRepository,
    start: date,
    end: date,
    check: Callable[[], None],
    code: str | None = None,
    *,
    source_fields: dict[str, tuple[str, ...]] | None = None,
    project_fields: bool = False,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], list[dict[str, Any]]]:
    """Read required bounded datasets and observation facts, fingerprinting consumed columns."""
    raw, observations, sources = {}, {}, []
    for dataset, fields in (SOURCE_FIELDS if source_fields is None else source_fields).items():
        check()
        schema = get_table_schema(dataset)
        if project_fields and isinstance(repository, DuckDBRepository):
            frame = repository.get_raw_fields(dataset, start, end, fields, code)
            expected_columns = fields
        else:
            frame = repository.get_raw(dataset, start, end, code)
            expected_columns = schema.column_names
        if tuple(frame.columns) != expected_columns:
            raise ValueError("adaptive raw schema mismatch")
        # 登记和复核都摘要 repository 原始表示；计算用日期转换不改变来源身份。
        raw_sha256 = source_frame_hash(frame, fields, schema.key_columns)
        frame = frame.copy()
        frame["trade_date"] = pd.to_datetime(frame.trade_date, errors="raise").dt.date
        if (
            frame[list(schema.key_columns)].isna().any().any()
            or frame.ts_code.astype(str).str.strip().eq("").any()
            or frame.duplicated(list(schema.key_columns)).any()
            or not frame.trade_date.between(start, end).all()
        ):
            raise ValueError("adaptive raw keys or date bounds invalid")
        obs = repository.get_partition_observations(dataset, start, end).copy()
        observation_schema = get_table_schema("meta.dataset_partition_observation")
        if tuple(obs.columns) != observation_schema.column_names:
            raise ValueError("adaptive observation schema mismatch")
        observation_sha256 = source_frame_hash(
            obs, tuple(obs.columns), ("dataset", "partition_date")
        )
        obs["partition_date"] = pd.to_datetime(obs.partition_date, errors="raise").dt.date
        if (
            obs[["dataset", "partition_date"]].isna().any().any()
            or obs.duplicated("partition_date").any()
            or not obs.dataset.eq(dataset).all()
            or not obs.partition_date.between(start, end).all()
        ):
            raise ValueError("adaptive observation identity invalid")
        raw[dataset], observations[dataset] = frame, obs
        sources.append(
            {
                "dataset": dataset,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "code": code,
                "fields": fields,
                "rows": len(frame),
                "sha256": raw_sha256,
                "observation_sha256": observation_sha256,
                "observation_status_counts": obs.observation_status.value_counts().to_dict(),
            }
        )
        check()
    return raw, observations, sources


def read_market(
    repository: DataRepository,
    calendar: tuple[date, ...],
    start: date,
    end: date,
    check: Callable[[], None],
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Accumulate only daily market inputs needed for the current signal/exit horizon."""
    blocks, sources = [], []
    cursor = start
    while cursor <= end:
        check()
        _, stop = month_bounds(cursor, end)
        daily = repository.get_raw("raw.stock_daily", cursor, stop)
        schema = get_table_schema("raw.stock_daily")
        if (
            tuple(daily.columns) != schema.column_names
            or daily[list(schema.key_columns)].isna().any().any()
            or daily.duplicated(list(schema.key_columns)).any()
        ):
            raise ValueError("adaptive market raw identity invalid")
        dates = tuple(day for day in calendar if cursor <= day <= stop)
        block = market_daily(daily, dates)
        observations = repository.get_partition_observations("raw.stock_daily", cursor, stop)
        states = observations.set_index("partition_date").observation_status.to_dict()
        block["partition_status"] = block.trade_date.map(states).fillna("unknown")
        block.loc[~block.partition_status.eq("rows_observed"), "market_return"] = float("nan")
        blocks.append(block)
        sources.append(
            {
                "dataset": "raw.stock_daily",
                "purpose": "market_proxy",
                "start": cursor.isoformat(),
                "end": stop.isoformat(),
                "fields": ("ts_code", "trade_date", "pct_chg"),
                "rows": len(daily),
                "sha256": source_frame_hash(
                    daily,
                    ("ts_code", "trade_date", "pct_chg"),
                    get_table_schema("raw.stock_daily").key_columns,
                ),
                "observation_sha256": source_frame_hash(
                    observations, tuple(observations.columns), ("dataset", "partition_date")
                ),
            }
        )
        cursor = stop + timedelta(days=1)
    return market_features(pd.concat(blocks, ignore_index=True)), sources


def make_sessions(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
) -> dict[date, SurgeV2Session]:
    """Reuse raw/open separation; corporate action fields do not gate proxy research."""
    daily = raw["raw.stock_daily"]
    if daily.empty:
        return {}
    begin, end = daily.trade_date.min(), daily.trade_date.max()
    rows = build_surge_v2_execution_rows(raw, observations, begin, end)
    dates = tuple(day for day in calendar if begin <= day <= end)
    return {
        session.session_date: session
        for session in execution_sessions([rows], dates, known_corporate_events=None)
    }


def month_features(
    repository: DataRepository,
    calendar: tuple[date, ...],
    market: pd.DataFrame,
    start: date,
    end: date,
    check: Callable[[], None],
    code: str | None = None,
) -> tuple[pd.DataFrame, dict[str, pd.DataFrame], dict[str, pd.DataFrame], list[dict[str, Any]]]:
    """Consume a market-date prefix without compressing missing stock rows."""
    prefix = [day for day in calendar if day < start][-61:]
    source_start = prefix[0] if prefix else start
    raw, obs, sources = read_raw(repository, source_start, end, check, code)
    if raw["raw.stock_daily"].empty:
        return pd.DataFrame(), raw, obs, sources
    features = build_features(
        raw, status_rows(raw["raw.stock_daily"], raw, obs), calendar, market, start, end
    )
    return features, raw, obs, sources
