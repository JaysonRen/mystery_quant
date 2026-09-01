"""Repository-backed point-in-time dataset batch assembly and CSV export."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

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
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.factors.limit_up_base_features import (
    BASE_FEATURE_COLUMNS,
    build_base_features,
)
from mystery_quant.factors.limit_up_context_features import build_context_features
from mystery_quant.selection.limit_up_dataset_contract import (
    DATASET_COLUMNS,
    DATASET_CONTRACT_REVISION,
    DATASET_VERSION,
    FEATURE_COLUMNS,
    FEATURE_DATASETS,
    REFERENCE_PRICE_COLUMN,
    empty_dataset,
    validate_dataset_frame,
)
from mystery_quant.selection.limit_up_dataset_io import (
    validate_dataset_csv_header,
    write_atomic_dataset_csv,
    write_dataset_csv,
    write_dataset_csv_stream,
)
from mystery_quant.selection.limit_up_labels import (
    ENTRY_DATE_COLUMN,
    ENTRY_OPEN_COLUMN,
    EXIT_DATE_COLUMN,
    EXIT_OPEN_COLUMN,
    NET_RETURN_COLUMN,
    PROFIT_TARGET_COLUMN,
    TARGET_COLUMN,
    attach_next_limit_up_target,
    attach_three_day_open_targets,
)
from mystery_quant.selection.limit_up_universe import select_prediction_universe

__all__ = (
    "DATASET_COLUMNS",
    "DATASET_CONTRACT_REVISION",
    "DATASET_VERSION",
    "FEATURE_COLUMNS",
    "FEATURE_DATASETS",
    "REFERENCE_PRICE_COLUMN",
    "DatasetBatchResult",
    "DatasetBuildResult",
    "LimitUpDatasetBuilder",
    "empty_dataset",
    "validate_dataset_csv_header",
    "validate_dataset_frame",
    "write_atomic_dataset_csv",
    "write_dataset_csv",
    "write_dataset_csv_stream",
)

_TAIL_ROWS: Final[dict[str, int]] = {
    STOCK_DAILY_DATASET: 250,
    STOCK_LIMIT_DATASET: 250,
    STOCK_ADJ_FACTOR_DATASET: 250,
    STOCK_DAILY_BASIC_DATASET: 60,
    STOCK_FACTOR_PRO_DATASET: 20,
}


@dataclass(frozen=True)
class DatasetBatchResult:
    """One in-memory dataset batch and its raw eligibility count."""

    frame: pd.DataFrame
    eligible_rows: int
    history_tail: dict[str, pd.DataFrame]


@dataclass(frozen=True)
class DatasetBuildResult:
    """Summary of one atomically installed daily dataset CSV."""

    version: str
    start_date: date
    end_date: date
    eligible_rows: int
    rows: int
    positives: int
    columns: int
    output_path: Path
    size_bytes: int


class LimitUpDatasetBuilder:
    """Build historical batches and daily prediction rows from repository data."""

    def __init__(
        self,
        repository: DataRepository,
        *,
        batch_size: int = 20,
        buy_commission_rate: float = 0.0003,
        sell_commission_rate: float = 0.0003,
        sell_stamp_tax_rate: float = 0.001,
        transfer_fee_rate: float = 0.00001,
        holding_trading_days: int = 3,
        target_net_return: float = 0.05,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self.repository = repository
        self.batch_size = batch_size
        self.buy_commission_rate = buy_commission_rate
        self.sell_commission_rate = sell_commission_rate
        self.sell_stamp_tax_rate = sell_stamp_tax_rate
        self.transfer_fee_rate = transfer_fee_rate
        self.holding_trading_days = holding_trading_days
        self.target_net_return = target_net_return

    def build_batch(
        self,
        signal_dates: tuple[date, ...],
        trading_dates: tuple[date, ...],
        *,
        include_labels: bool,
        history_tail: dict[str, pd.DataFrame] | None = None,
    ) -> DatasetBatchResult:
        """Build one date batch while carrying raw rolling history.

        Args:
            signal_dates: Ordered signal dates included in the output batch.
            trading_dates: Complete ordered market calendar used for labels.
            include_labels: Whether to attach next-session targets.
            history_tail: Optional raw per-symbol tails from the preceding batch.

        Returns:
            Validated dataset rows, eligibility count, and tails for the next batch.
        """
        if not signal_dates:
            return DatasetBatchResult(empty_dataset(), 0, history_tail or {})
        batch_start = signal_dates[0]
        batch_end = signal_dates[-1]
        raw = {
            dataset: self._load_with_tail(
                dataset,
                batch_start,
                batch_end,
                None if history_tail is None else history_tail[dataset],
            )
            for dataset in FEATURE_DATASETS
        }
        next_tail = {
            dataset: _per_symbol_tail(frame, _TAIL_ROWS[dataset]) for dataset, frame in raw.items()
        }
        daily = _date_slice(raw[STOCK_DAILY_DATASET], batch_start, batch_end)
        limits = _date_slice(raw[STOCK_LIMIT_DATASET], batch_start, batch_end)
        stock_st = self.repository.get_raw(STOCK_ST_DATASET, batch_start, batch_end)
        st_start, _ = self.repository.get_date_bounds(STOCK_ST_DATASET)
        universe = select_prediction_universe(
            daily,
            limits,
            stock_st,
            st_coverage_start=st_start,
        )
        requested = pd.to_datetime(pd.Series(signal_dates))
        universe = universe.loc[universe["trade_date"].isin(requested)].reset_index(drop=True)
        if universe.empty:
            return DatasetBatchResult(empty_dataset(), 0, next_tail)
        frame = self._assemble_features(universe, raw, trading_dates, include_labels)
        return DatasetBatchResult(validate_dataset_frame(frame), len(universe.index), next_tail)

    def build_daily(self, as_of_date: date, output_path: Path) -> DatasetBuildResult:
        """Build and atomically install the unlabeled latest-date dataset."""
        trading_dates = self.repository.get_trading_dates()
        result = self.build_batch((as_of_date,), trading_dates, include_labels=False)
        frame = result.frame.copy()
        frame[TARGET_COLUMN] = pd.Series(pd.NA, index=frame.index, dtype="Int8")
        frame[ENTRY_OPEN_COLUMN] = pd.Series(pd.NA, index=frame.index, dtype="Float64")
        frame[ENTRY_DATE_COLUMN] = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")
        frame[EXIT_OPEN_COLUMN] = pd.Series(pd.NA, index=frame.index, dtype="Float64")
        frame[EXIT_DATE_COLUMN] = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")
        frame[NET_RETURN_COLUMN] = pd.Series(pd.NA, index=frame.index, dtype="Float64")
        frame[PROFIT_TARGET_COLUMN] = pd.Series(pd.NA, index=frame.index, dtype="Int8")
        write_atomic_dataset_csv(frame, output_path)
        return DatasetBuildResult(
            DATASET_VERSION,
            as_of_date,
            as_of_date,
            result.eligible_rows,
            len(frame.index),
            0,
            len(frame.columns),
            output_path,
            output_path.stat().st_size,
        )

    def _assemble_features(
        self,
        universe: pd.DataFrame,
        raw: dict[str, pd.DataFrame],
        trading_dates: tuple[date, ...],
        include_labels: bool,
    ) -> pd.DataFrame:
        keys = universe.loc[:, ["ts_code", "trade_date"]]
        base = build_base_features(
            raw[STOCK_DAILY_DATASET],
            raw[STOCK_LIMIT_DATASET],
            raw[STOCK_ADJ_FACTOR_DATASET],
            raw[STOCK_DAILY_BASIC_DATASET],
        )
        context = build_context_features(
            base,
            raw[STOCK_DAILY_BASIC_DATASET],
            raw[STOCK_FACTOR_PRO_DATASET],
            keys,
        )
        selected_base = keys.merge(
            base.loc[:, ["ts_code", "trade_date", *BASE_FEATURE_COLUMNS]],
            on=["ts_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
        labeled = self._attach_labels(universe, trading_dates, include_labels)
        dataset = labeled.loc[
            :,
            [
                "ts_code",
                "trade_date",
                "close",
                TARGET_COLUMN,
                ENTRY_OPEN_COLUMN,
                ENTRY_DATE_COLUMN,
                EXIT_OPEN_COLUMN,
                EXIT_DATE_COLUMN,
                NET_RETURN_COLUMN,
                PROFIT_TARGET_COLUMN,
            ],
        ].rename(columns={"close": REFERENCE_PRICE_COLUMN})
        dataset = dataset.merge(
            selected_base,
            on=["ts_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
        dataset = dataset.merge(
            context,
            on=["ts_code", "trade_date"],
            how="left",
            validate="one_to_one",
        )
        dataset = dataset.rename(columns={"trade_date": "signal_date"})
        return dataset.loc[:, list(DATASET_COLUMNS)]

    def _load_with_tail(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        history_tail: pd.DataFrame | None,
    ) -> pd.DataFrame:
        tail = (
            self.repository.get_raw_tail(dataset, start_date, _TAIL_ROWS[dataset])
            if history_tail is None
            else history_tail
        )
        current = self.repository.get_raw(dataset, start_date, end_date)
        schema = get_table_schema(dataset)
        combined = pd.concat([tail, current], ignore_index=True)
        if combined.empty:
            return pd.DataFrame(columns=list(schema.column_names))
        combined["trade_date"] = pd.to_datetime(combined["trade_date"])
        return combined.drop_duplicates(subset=list(schema.key_columns), keep="last")

    def _attach_labels(
        self,
        universe: pd.DataFrame,
        trading_dates: tuple[date, ...],
        include_labels: bool,
    ) -> pd.DataFrame:
        if not include_labels:
            result = universe.copy()
            result[TARGET_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
            result[ENTRY_OPEN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
            result[ENTRY_DATE_COLUMN] = pd.Series(
                pd.NaT, index=result.index, dtype="datetime64[ns]"
            )
            result[EXIT_OPEN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
            result[EXIT_DATE_COLUMN] = pd.Series(pd.NaT, index=result.index, dtype="datetime64[ns]")
            result[NET_RETURN_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Float64")
            result[PROFIT_TARGET_COLUMN] = pd.Series(pd.NA, index=result.index, dtype="Int8")
            return result
        label_start = pd.to_datetime(universe["trade_date"]).min().date()
        batch_end = pd.to_datetime(universe["trade_date"]).max().date()
        label_end = batch_end
        for _ in range(4):
            next_date = _next_trading_date(trading_dates, label_end)
            if next_date is None:
                break
            label_end = next_date
        label_daily = self.repository.get_raw(STOCK_DAILY_DATASET, label_start, label_end)
        label_limit = self.repository.get_raw(STOCK_LIMIT_DATASET, label_start, label_end)
        stock_suspend = self.repository.get_raw(STOCK_SUSPEND_DATASET, label_start, label_end)
        labeled = attach_next_limit_up_target(universe, label_daily, label_limit, trading_dates)
        return attach_three_day_open_targets(
            labeled,
            label_daily,
            label_limit,
            stock_suspend,
            trading_dates,
            holding_trading_days=self.holding_trading_days,
            target_net_return=self.target_net_return,
            buy_commission_rate=self.buy_commission_rate,
            sell_commission_rate=self.sell_commission_rate,
            sell_stamp_tax_rate=self.sell_stamp_tax_rate,
            transfer_fee_rate=self.transfer_fee_rate,
        )


def _date_slice(frame: pd.DataFrame, start_date: date, end_date: date) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    dates = pd.to_datetime(frame["trade_date"])
    return frame.loc[
        dates.between(pd.Timestamp(start_date), pd.Timestamp(end_date), inclusive="both")
    ].copy()


def _per_symbol_tail(frame: pd.DataFrame, rows_per_symbol: int) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    return (
        frame.sort_values(["ts_code", "trade_date"])
        .groupby("ts_code", sort=False)
        .tail(rows_per_symbol)
        .reset_index(drop=True)
    )


def _next_trading_date(trading_dates: tuple[date, ...], value: date) -> date | None:
    try:
        index = trading_dates.index(value)
    except ValueError:
        return None
    if index + 1 >= len(trading_dates):
        return None
    return trading_dates[index + 1]
