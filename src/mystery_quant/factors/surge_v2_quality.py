"""Bounded monthly input quality, without strategy features or labels."""

from __future__ import annotations

from datetime import date
from typing import Final

import numpy as np
import pandas as pd

from mystery_quant.data.schemas import get_table_schema

SOURCE_FIELDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "raw.stock_daily",
        (
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "pct_chg",
            "amount",
            "vol",
        ),
    ),
    ("raw.stock_adj_factor", ("ts_code", "trade_date", "adj_factor")),
    ("raw.stock_daily_basic", ("ts_code", "trade_date", "turnover_rate", "circ_mv")),
    ("raw.stock_limit", ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit")),
    ("raw.stock_st", ("ts_code", "trade_date", "type", "type_name")),
    ("raw.stock_suspend", ("ts_code", "trade_date", "suspend_type", "suspend_timing")),
    ("raw.stock_basic", ("ts_code", "snapshot_date", "name")),
)

_KNOWN = ("rows_observed", "empty_confirmed")
_KEYS = ["ts_code", "trade_date"]


def invalid_fields(dataset: str, frame: pd.DataFrame) -> pd.DataFrame:
    """Return per-consumed-field missing or invalid masks, retaining raw values."""
    fields = dict(SOURCE_FIELDS)[dataset]
    schema = get_table_schema(dataset)
    invalid = frame.loc[:, list(fields)].isna()
    for field in fields:
        if field not in schema.numeric_columns:
            invalid[field] |= frame[field].astype("string").str.strip().eq("").fillna(False)
            continue
        values = pd.to_numeric(frame[field], errors="coerce")
        invalid[field] |= ~np.isfinite(values)
        if field in (
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "adj_factor",
            "up_limit",
            "down_limit",
            "circ_mv",
        ):
            invalid[field] |= values.le(0)
        elif field in ("amount", "vol", "turnover_rate"):
            invalid[field] |= values.lt(0)
    if dataset == "raw.stock_daily":
        prices = frame[["open", "high", "low", "close"]].apply(pd.to_numeric, errors="coerce")
        inconsistent = (
            prices["low"].gt(prices[["open", "close"]].min(axis=1))
            | prices["high"].lt(prices[["open", "close"]].max(axis=1))
            | prices["low"].gt(prices["high"])
        )
        invalid.loc[inconsistent, list(prices.columns)] = True
    if dataset == "raw.stock_limit":
        inconsistent = pd.to_numeric(frame["down_limit"], errors="coerce").ge(
            pd.to_numeric(frame["up_limit"], errors="coerce")
        )
        invalid.loc[inconsistent, ["up_limit", "down_limit"]] = True
    return invalid


def monthly_quality(
    raw: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: tuple[date, ...],
    start: date,
    end: date,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build historical daily-row quality and per-date/field stock coverage.

    Args:
        raw: Schema-validated bounded frames including a market-day prefix.
        observations: Latest partition observations within the same bounds.
        calendar: Complete observed market dates within the contract.
        start: Inclusive monthly output start.
        end: Inclusive monthly output end.

    Returns:
        Daily-row quality and long-form source coverage; unknowns remain explicit.
    """
    daily = raw["raw.stock_daily"].sort_values(_KEYS).reset_index(drop=True)
    daily_bad = invalid_fields("raw.stock_daily", daily)
    quality = daily[_KEYS].copy()
    quality["reason"] = ""

    def add_reason(mask: pd.Series, reason: str) -> None:
        quality.loc[mask, "reason"] += reason + ";"

    supported = (
        daily["ts_code"]
        .astype("string")
        .str.fullmatch(r"(?:00|30)\d{4}\.SZ|(?:60|68)\d{4}\.SH")
        .fillna(False)
    )
    add_reason(~supported, "unsupported_code")
    current_bad = daily_bad.any(axis=1)
    for field in daily_bad.columns:
        add_reason(daily_bad[field], f"daily_{field}_invalid")
    adj = raw["raw.stock_adj_factor"]
    joined = daily[_KEYS].merge(adj, on=_KEYS, how="left", validate="one_to_one")
    adj_bad = invalid_fields("raw.stock_adj_factor", joined)["adj_factor"]
    adj_bad.index = quality.index
    add_reason(adj_bad, "adj_factor_missing_or_invalid")
    prices_bad = daily_bad[["open", "high", "low", "close", "pre_close"]].any(axis=1)
    quality["window_valid"] = ~(prices_bad | adj_bad)
    ordinal = {day: index for index, day in enumerate(calendar)}
    quality["market_index"] = quality["trade_date"].map(ordinal)
    grouped = quality.groupby("ts_code", sort=False)
    window_count = grouped["window_valid"].transform(
        lambda values: values.rolling(61, min_periods=61).sum()
    )
    first_index = grouped["market_index"].shift(60)
    warm = window_count.eq(61) & quality["market_index"].sub(first_index).eq(60)
    add_reason(~warm, "warmup_or_window_gap")
    quality["feature_status"] = np.where(warm & ~current_bad, "ready", "unknown")

    limit = daily[_KEYS].merge(raw["raw.stock_limit"], on=_KEYS, how="left")
    limit_bad = invalid_fields("raw.stock_limit", limit).any(axis=1)
    limit_bad.index = quality.index
    add_reason(limit_bad, "limit_missing_or_invalid")
    basic = daily[_KEYS].merge(raw["raw.stock_daily_basic"], on=_KEYS, how="left")
    basic_bad = invalid_fields("raw.stock_daily_basic", basic).any(axis=1)
    basic_bad.index = quality.index
    quality["auxiliary_status"] = np.where(basic_bad, "missing_or_invalid", "valid")
    add_reason(basic_bad, "auxiliary_missing_or_invalid")
    for dataset, column in (("raw.stock_st", "st_status"), ("raw.stock_suspend", "suspend_status")):
        evidence = raw[dataset][_KEYS].drop_duplicates().assign(has_row=True)
        flags = daily[_KEYS].merge(evidence, on=_KEYS, how="left")
        known_dates = observations[dataset].loc[
            observations[dataset]["observation_status"].isin(_KNOWN), "partition_date"
        ]
        has_row = flags["has_row"].fillna(False).astype(bool).to_numpy()
        known = daily["trade_date"].isin(known_dates).to_numpy()
        quality[column] = np.select([has_row, known], ["flagged", "clear"], default="unknown")
        add_reason(quality[column].eq("unknown"), f"{column}_unknown")
        add_reason(quality[column].eq("flagged"), f"{column}_flagged")
    name = raw["raw.stock_basic"][["ts_code", "snapshot_date", "name"]].rename(
        columns={"snapshot_date": "trade_date"}
    )
    quality = quality.merge(name, on=_KEYS, how="left", validate="one_to_one")
    name_missing = quality["name"].isna() | quality["name"].astype("string").str.strip().eq("")
    quality["name_status"] = np.where(name_missing.fillna(True), "unknown", "exact_snapshot")
    quality["input_status"] = np.select(
        [(current_bad | ~supported).to_numpy(), (adj_bad | limit_bad).to_numpy()],
        ["invalid", "unknown"],
        default="valid",
    )
    # 转换值用于核对单位，不生成任何交易或研究标签。
    quality["pct_chg_fraction"] = pd.to_numeric(daily["pct_chg"], errors="coerce").to_numpy() / 100
    quality["amount_yuan"] = (
        pd.to_numeric(daily["amount"], errors="coerce").astype(float).to_numpy() * 1000
    )
    quality["vol_hands"] = pd.to_numeric(daily["vol"], errors="coerce").astype(float).to_numpy()
    quality["turnover_fraction"] = pd.to_numeric(basic["turnover_rate"], errors="coerce") / 100
    quality["circ_mv_yuan"] = pd.to_numeric(basic["circ_mv"], errors="coerce") * 10000
    quality = quality.loc[quality["trade_date"].between(start, end)].drop(
        columns=["window_valid", "market_index"]
    )
    quality = quality.replace([np.inf, -np.inf], np.nan).sort_values(["trade_date", "ts_code"])
    quality["reason"] = quality["reason"].str.rstrip(";")

    coverage_rows: list[dict[str, object]] = []
    monthly_daily = daily.loc[daily["trade_date"].between(start, end), _KEYS]
    days = tuple(day for day in calendar if start <= day <= end)
    for dataset, fields in SOURCE_FIELDS:
        schema = get_table_schema(dataset)
        date_column = schema.date_index_column
        assert date_column is not None
        frame = raw[dataset]
        frame = frame.loc[frame[date_column].between(start, end)]
        bad = invalid_fields(dataset, frame)
        obs = observations[dataset].set_index("partition_date")
        counts = frame.groupby(date_column).size()
        by_field = bad.groupby(frame[date_column]).sum().to_dict(orient="index")
        # 停牌可有多种记录，覆盖以逐股日期去重，不按记录条数冒充股票数。
        available = (
            frame[["ts_code", date_column]]
            .drop_duplicates()
            .rename(columns={date_column: "trade_date"})
            .assign(covered=True)
        )
        missing = monthly_daily.merge(available, on=_KEYS, how="left")
        missing_counts = missing["covered"].isna().groupby(missing["trade_date"]).sum()
        for day in days:
            state = str(obs.at[day, "observation_status"]) if day in obs.index else "unknown"
            for field in fields:
                if field in schema.key_columns:
                    continue
                coverage_rows.append(
                    {
                        "dataset": dataset,
                        "trade_date": day,
                        "field": field,
                        "rows": int(counts.get(day, 0)),
                        "invalid_values": int(by_field.get(day, {}).get(field, 0)),
                        "missing_stock_rows": int(missing_counts.get(day, 0)),
                        "observation_status": state,
                        "absence_basis": "confirmed" if state in _KNOWN else "unknown",
                        "purpose": "report_name_only" if dataset == "raw.stock_basic" else "input",
                    }
                )
    coverage = pd.DataFrame(
        coverage_rows,
        columns=[
            "dataset",
            "trade_date",
            "field",
            "rows",
            "invalid_values",
            "missing_stock_rows",
            "observation_status",
            "absence_basis",
            "purpose",
        ],
    )
    return quality, coverage
