"""Point-in-time pool and event interpretation for repository research exports."""

from __future__ import annotations

import numpy as np
import pandas as pd

from mystery_quant.constants import STOCK_ST_DATASET, STOCK_SUSPEND_DATASET
from mystery_quant.data.stock_universe import filter_target_stock_rows
from mystery_quant.factors.platform_features import calculate_close_sealed, calculate_limit_up_count

KEYS = ["trade_date", "ts_code"]


def normalize_raw(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize raw date/security keys without creating missing business rows."""
    data = frame.copy()
    data["trade_date"] = pd.to_datetime(
        data["trade_date"].astype("string"), format="mixed", errors="coerce"
    ).dt.normalize()
    data["ts_code"] = data["ts_code"].astype("string").str.strip()
    return filter_target_stock_rows(data.dropna(subset=KEYS)).frame


def event_states(
    keys: pd.DataFrame, events: pd.DataFrame, observations: pd.DataFrame, dataset: str
) -> pd.Series:
    """Resolve nullable ST/full-day suspension using explicit latest partition evidence.

    Args:
        keys: Target date/security pairs; may include actual event-only keys.
        events: Raw ST or suspension rows, not inferred from today's stock status.
        observations: Latest per-date audit rows including failures.
        dataset: ST or suspension registered dataset.

    Returns:
        Nullable boolean aligned to keys. Unobserved event absence remains unknown.
    """
    successful = observations.loc[
        observations["observation_status"].isin(["rows_observed", "empty_confirmed"]),
        "partition_date",
    ]
    known_dates = pd.to_datetime(successful).dt.normalize()
    state = pd.Series(pd.NA, index=keys.index, dtype="boolean")
    state.loc[keys.trade_date.isin(known_dates)] = False
    if events.empty:
        return state
    if dataset == STOCK_ST_DATASET:
        positive = events[KEYS].drop_duplicates().assign(_state=True)
    elif dataset == STOCK_SUSPEND_DATASET:
        types = events["suspend_type"].astype("string").str.upper()
        timing = events["suspend_timing"].astype("string").str.strip()
        whole_day = (
            timing.isna()
            | timing.eq("")
            | timing.eq("09:30-15:00")
            | timing.eq("09:30-11:30,13:00-15:00")
        )
        values = pd.Series(pd.NA, index=events.index, dtype="boolean")
        values.loc[types.eq("R").fillna(False)] = False
        values.loc[types.eq("S").fillna(False)] = whole_day.loc[types.eq("S").fillna(False)]
        positive = events[KEYS].assign(_state=values)
        grouped = positive.groupby(KEYS)["_state"]
        positive = (
            grouped.max()
            .where(grouped.count().eq(grouped.size()) | grouped.max().eq(True))
            .reset_index()
        )
    else:
        raise ValueError("unsupported research event dataset")
    matched = keys.merge(positive, on=KEYS, how="left", validate="one_to_one", indicator=True)
    present = matched["_merge"].eq("both").to_numpy()
    state.loc[present] = matched.loc[present, "_state"].to_numpy()
    return state


def build_export_frames(
    frames: dict[str, pd.DataFrame],
    observations: dict[str, pd.DataFrame],
    calendar: pd.DatetimeIndex,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build eligible factors, event prices and auditable pool exclusions for a batch.

    Args:
        frames: Normalized registered raw frames covering warmup and output dates.
        observations: Latest ST and suspension partition observations.
        calendar: Consecutive market sessions including nine warmup sessions.

    Returns:
        Eligible factor rows, execution price/event rows, and all daily pool rows.
        Features include T only; later exit prices never affect pool eligibility.
    """
    daily = frames["raw.stock_daily"]
    data = daily[[*KEYS, "close"]].copy()
    basic = frames["raw.stock_daily_basic"][[*KEYS, "turnover_rate_f"]]
    limits = frames["raw.stock_limit"][[*KEYS, "up_limit", "down_limit"]]
    data = data.merge(basic, on=KEYS, how="left", validate="one_to_one").merge(
        limits, on=KEYS, how="left", validate="one_to_one"
    )
    # 完整市场窗口使缺行情不能被下一条个股行情压缩掉；空格只用于内部计算
    codes = data.ts_code.unique()
    grid = pd.MultiIndex.from_product([codes, calendar], names=["ts_code", "trade_date"])
    rolling = data.set_index(["ts_code", "trade_date"]).reindex(grid).reset_index()
    rolling["is_close_sealed_1d"] = calculate_close_sealed(rolling.close, rolling.up_limit)
    rolling["limit_up_count_10d"] = calculate_limit_up_count(rolling)
    data = data.merge(
        rolling[[*KEYS, "limit_up_count_10d"]], on=KEYS, how="left", validate="one_to_one"
    )
    data["is_st"] = event_states(
        data[KEYS], frames[STOCK_ST_DATASET], observations[STOCK_ST_DATASET], STOCK_ST_DATASET
    )
    data["pool_status"] = "eligible"
    data.loc[data.is_st.isna(), "pool_status"] = "unknown_st"
    data.loc[data.is_st.fillna(False), "pool_status"] = "excluded_st"
    numeric = data[["close", "up_limit", "down_limit"]].apply(pd.to_numeric, errors="coerce")
    valid = numeric.gt(0).all(axis=1) & np.isfinite(numeric).all(axis=1)
    data.loc[data.pool_status.eq("eligible") & ~valid, "pool_status"] = (
        "unknown_signal_price_or_limits"
    )
    data = data.rename(
        columns={"trade_date": "signal_date", "turnover_rate_f": "turnover_rate_free"}
    )
    eligible = data.loc[
        data.pool_status.eq("eligible"),
        ["signal_date", "ts_code", "turnover_rate_free", "limit_up_count_10d"],
    ].copy()
    # 用真实停牌键补入价格表，保留无日线但已确认的受阻事件；不填价格
    event_keys = frames[STOCK_SUSPEND_DATASET][KEYS].drop_duplicates()
    price_keys = pd.concat([daily[KEYS], event_keys], ignore_index=True).drop_duplicates()
    prices = price_keys.merge(
        daily[[*KEYS, "open", "close"]], on=KEYS, how="left", validate="one_to_one"
    )
    prices = prices.merge(limits, on=KEYS, how="left", validate="one_to_one")
    prices = prices.merge(
        frames["raw.stock_adj_factor"][[*KEYS, "adj_factor"]],
        on=KEYS,
        how="left",
        validate="one_to_one",
    )
    prices["is_full_day_suspended"] = event_states(
        prices[KEYS],
        frames[STOCK_SUSPEND_DATASET],
        observations[STOCK_SUSPEND_DATASET],
        STOCK_SUSPEND_DATASET,
    )
    return eligible, prices, data
