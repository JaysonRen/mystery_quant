"""One-batch feature, label, and daily-frame calculation."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final

import numpy as np
import pandas as pd

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.dataset.artifacts import frame_fingerprint
from mystery_quant.factors.platform_features import build_signal_features
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    DATASET_FEATURE_COLUMNS,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
    SIGNAL_KEY_COLUMNS,
    DatasetSourceFrames,
)
from mystery_quant.selection.labels import attach_next_day_labels
from mystery_quant.selection.universe import select_eligible_signals

ROLLING_HISTORY_DAYS: Final[int] = 60
SOURCE_DATASETS: Final[tuple[str, ...]] = (
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
    STOCK_FACTOR_PRO_DATASET,
)


@dataclass(frozen=True)
class DatasetBatchResult:
    """Labelled history, latest daily rows, and per-date summaries for one batch."""

    history: pd.DataFrame
    daily: pd.DataFrame
    date_statistics: Mapping[str, Mapping[str, object]]


def build_dataset_batch(
    repository: DataRepository,
    calendar: tuple[date, ...],
    stock_basic: pd.DataFrame,
    signal_dates: tuple[date, ...],
) -> DatasetBatchResult:
    """Build one bounded signal-date batch using repository-only raw reads."""
    positions = {value: index for index, value in enumerate(calendar)}
    first_position = positions[signal_dates[0]]
    last_position = positions[signal_dates[-1]]
    source_start = calendar[max(0, first_position - ROLLING_HISTORY_DAYS)]
    label_position = min(len(calendar) - 1, last_position + 1)
    source_end = calendar[label_position]
    source = _read_source_frames(repository, source_start, source_end, stock_basic)
    feature_source = _restrict_source_dates(source, source_start, signal_dates[-1])
    signal_daily = _restrict_frame(source.daily, signal_dates[0], signal_dates[-1])
    signal_limit = _restrict_frame(source.stock_limit, signal_dates[0], signal_dates[-1])
    signal_st = _restrict_frame(source.stock_st, signal_dates[0], signal_dates[-1])
    eligible = select_eligible_signals(
        signal_daily,
        signal_limit,
        signal_st,
        stock_basic,
        calendar,
    )
    features = build_signal_features(feature_source, eligible)
    labels = attach_next_day_labels(
        features.loc[:, list(SIGNAL_KEY_COLUMNS)],
        source.daily,
        source.stock_limit,
        source.stock_suspend,
        calendar,
    )
    combined = features.merge(
        labels, on=list(SIGNAL_KEY_COLUMNS), how="left", validate="one_to_one"
    )
    complete_rows = combined.loc[:, list(LABEL_COLUMNS)].notna().all(axis=1)
    complete_dates = _complete_dates(combined, complete_rows, signal_dates)
    history = combined.loc[combined["signal_date"].isin(complete_dates)].copy()
    history = history.reindex(columns=list(HISTORY_COLUMNS))
    date_statistics = _date_statistics(combined, complete_rows, history, signal_dates)
    daily = _build_daily_display(features, source.daily, source.stock_limit)
    daily = daily.loc[daily["signal_date"].eq(signal_dates[-1])].copy()
    return DatasetBatchResult(
        history.sort_values(list(SIGNAL_KEY_COLUMNS), kind="mergesort").reset_index(drop=True),
        daily.sort_values(list(SIGNAL_KEY_COLUMNS), kind="mergesort").reset_index(drop=True),
        date_statistics,
    )


def _complete_dates(
    combined: pd.DataFrame,
    complete_rows: pd.Series,
    signal_dates: tuple[date, ...],
) -> tuple[date, ...]:
    result: list[date] = []
    for signal_date in signal_dates:
        date_mask = combined["signal_date"].eq(signal_date)
        eligible_rows = int(date_mask.sum())
        if eligible_rows > 0 and int((date_mask & complete_rows).sum()) == eligible_rows:
            result.append(signal_date)
    return tuple(result)


def _date_statistics(
    combined: pd.DataFrame,
    complete_rows: pd.Series,
    history: pd.DataFrame,
    signal_dates: tuple[date, ...],
) -> Mapping[str, Mapping[str, object]]:
    result: dict[str, Mapping[str, object]] = {}
    for signal_date in signal_dates:
        date_mask = combined["signal_date"].eq(signal_date)
        date_history = history.loc[history["signal_date"].eq(signal_date)].sort_values(
            list(SIGNAL_KEY_COLUMNS), kind="mergesort"
        )
        result[signal_date.isoformat()] = {
            "eligible_rows": int(date_mask.sum()),
            "complete_label_rows": int((date_mask & complete_rows).sum()),
            "history_rows": len(date_history.index),
            "content_fingerprint": (
                frame_fingerprint(date_history, HISTORY_COLUMNS) if not date_history.empty else None
            ),
        }
    return result


def _read_source_frames(
    repository: DataRepository,
    start_date: date,
    end_date: date,
    stock_basic: pd.DataFrame,
) -> DatasetSourceFrames:
    frames = {
        dataset: _frame_or_empty(repository.get_raw(dataset, start_date, end_date))
        for dataset in SOURCE_DATASETS
    }
    return DatasetSourceFrames(
        daily=frames[STOCK_DAILY_DATASET],
        daily_basic=frames[STOCK_DAILY_BASIC_DATASET],
        adj_factor=frames[STOCK_ADJ_FACTOR_DATASET],
        stock_limit=frames[STOCK_LIMIT_DATASET],
        stock_st=frames[STOCK_ST_DATASET],
        stock_basic=stock_basic,
        factor_pro=frames[STOCK_FACTOR_PRO_DATASET],
        stock_suspend=frames[STOCK_SUSPEND_DATASET],
    )


def _restrict_source_dates(
    source: DatasetSourceFrames,
    start_date: date,
    end_date: date,
) -> DatasetSourceFrames:
    return DatasetSourceFrames(
        daily=_restrict_frame(source.daily, start_date, end_date),
        daily_basic=_restrict_frame(source.daily_basic, start_date, end_date),
        adj_factor=_restrict_frame(source.adj_factor, start_date, end_date),
        stock_limit=_restrict_frame(source.stock_limit, start_date, end_date),
        stock_st=_restrict_frame(source.stock_st, start_date, end_date),
        stock_basic=source.stock_basic,
        factor_pro=_restrict_frame(source.factor_pro, start_date, end_date),
        stock_suspend=_restrict_frame(source.stock_suspend, start_date, end_date),
    )


def _restrict_frame(frame: pd.DataFrame, start_date: date, end_date: date) -> pd.DataFrame:
    if "trade_date" not in frame.columns:
        return frame.iloc[0:0].copy()
    values = pd.to_datetime(frame["trade_date"], errors="coerce").dt.date
    mask = values.ge(start_date) & values.le(end_date)
    return frame.loc[mask.fillna(False)].copy()


def _build_daily_display(
    features: pd.DataFrame,
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
) -> pd.DataFrame:
    result = features.loc[:, list(DATASET_FEATURE_COLUMNS)].copy()
    result = result.merge(
        _display_values(daily, ("close",)),
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )
    result = result.merge(
        _display_values(stock_limit, ("up_limit", "down_limit")),
        on=list(SIGNAL_KEY_COLUMNS),
        how="left",
        validate="one_to_one",
    )
    return result.reindex(columns=list(DAILY_COLUMNS))


def _display_values(frame: pd.DataFrame, value_columns: tuple[str, ...]) -> pd.DataFrame:
    columns = [*SIGNAL_KEY_COLUMNS, *value_columns]
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        return pd.DataFrame(columns=columns)
    result = frame.loc[:, ["ts_code", "trade_date"]].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    for column in value_columns:
        if column in frame.columns:
            result[column] = pd.to_numeric(frame[column], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
        else:
            result[column] = np.nan
    return result.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates(list(SIGNAL_KEY_COLUMNS))


def _frame_or_empty(value: object) -> pd.DataFrame:
    return value.copy() if isinstance(value, pd.DataFrame) else pd.DataFrame()
