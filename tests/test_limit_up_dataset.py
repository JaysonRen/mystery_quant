"""Dataset batching and atomic CSV contract tests."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
)
from mystery_quant.data.schemas import STOCK_FACTOR_PRO_SCHEMA, get_table_schema
from mystery_quant.selection.limit_up_candidates import TARGET_COLUMN
from mystery_quant.selection.limit_up_dataset import (
    DATASET_COLUMNS,
    FEATURE_COLUMNS,
    LimitUpDatasetBuilder,
)


class FrameRepository:
    """In-memory implementation of the read-only dataset repository contract."""

    def __init__(self, frames: dict[str, pd.DataFrame]) -> None:
        self.frames = frames

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        frame = self.frames[dataset].copy()
        date_column = "snapshot_date" if dataset.endswith("stock_basic") else "trade_date"
        dates = pd.to_datetime(frame[date_column])
        selected = frame.loc[
            dates.between(pd.Timestamp(start_date), pd.Timestamp(end_date), inclusive="both")
        ]
        if ts_code is not None:
            selected = selected.loc[selected["ts_code"] == ts_code]
        return selected.reset_index(drop=True)

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        frame = self.frames[dataset]
        if frame.empty:
            return None, None
        values = pd.to_datetime(frame["trade_date"]).dt.date
        return min(values), max(values)

    def get_trading_dates(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        values = sorted(set(pd.to_datetime(self.frames[STOCK_DAILY_DATASET]["trade_date"]).dt.date))
        return tuple(
            value
            for value in values
            if (start_date is None or value >= start_date)
            and (end_date is None or value <= end_date)
        )

    def get_raw_tail(self, dataset: str, before_date: date, rows_per_symbol: int) -> pd.DataFrame:
        frame = self.frames[dataset].copy()
        frame["trade_date"] = pd.to_datetime(frame["trade_date"])
        frame = frame.loc[frame["trade_date"] < pd.Timestamp(before_date)]
        return (
            frame.sort_values(["ts_code", "trade_date"])
            .groupby("ts_code", sort=False)
            .tail(rows_per_symbol)
            .reset_index(drop=True)
        )


def _repository(days: int = 253) -> FrameRepository:
    daily_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    factor_rows: list[dict[str, object]] = []
    for code_index, code in enumerate(("600001.SH", "300001.SZ")):
        previous_close = 10.0 + code_index * 10.0
        for offset in range(days):
            trade_date = date(2020, 1, 1) + timedelta(days=offset)
            is_signal = offset in (124, 125, 251)
            close = previous_close * (1.1 if is_signal else 1.001)
            up_limit = previous_close * 1.1
            daily_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "open": previous_close,
                    "high": up_limit if is_signal else close,
                    "low": previous_close * 0.99,
                    "close": up_limit if is_signal else close,
                    "pre_close": previous_close,
                    "change": close - previous_close,
                    "pct_chg": (close / previous_close - 1.0) * 100.0,
                    "vol": 100.0 + offset,
                    "amount": 1000.0 + offset,
                }
            )
            limit_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "pre_close": previous_close,
                    "up_limit": up_limit,
                    "down_limit": previous_close * 0.9,
                }
            )
            adj_rows.append({"ts_code": code, "trade_date": trade_date, "adj_factor": 1.0})
            basic_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close": close,
                    "turnover_rate": 10.0,
                    "turnover_rate_f": 20.0,
                    "volume_ratio": 1.5,
                    "pe": 10.0,
                    "pe_ttm": 11.0,
                    "pb": 2.0,
                    "ps": 3.0,
                    "ps_ttm": 4.0,
                    "dv_ratio": 1.0,
                    "dv_ttm": 2.0,
                    "total_share": 100.0,
                    "float_share": 80.0,
                    "free_share": 60.0,
                    "total_mv": 1000.0,
                    "circ_mv": 800.0,
                }
            )
            factor = {column: None for column in STOCK_FACTOR_PRO_SCHEMA.column_names}
            factor.update(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close_hfq": close,
                    "boll_lower_hfq": close * 0.9,
                    "boll_mid_hfq": close,
                    "boll_upper_hfq": close * 1.1,
                    "atr_hfq": close * 0.02,
                    "obv_hfq": 100.0 + offset,
                }
            )
            for window in (5, 10, 20, 60, 90, 250):
                factor[f"ma_hfq_{window}"] = close
            factor_rows.append(factor)
            previous_close = close
    frames = {
        STOCK_DAILY_DATASET: pd.DataFrame(daily_rows).loc[
            :, list(get_table_schema(STOCK_DAILY_DATASET).column_names)
        ],
        STOCK_LIMIT_DATASET: pd.DataFrame(limit_rows).loc[
            :, list(get_table_schema(STOCK_LIMIT_DATASET).column_names)
        ],
        STOCK_ADJ_FACTOR_DATASET: pd.DataFrame(adj_rows),
        STOCK_DAILY_BASIC_DATASET: pd.DataFrame(basic_rows),
        STOCK_FACTOR_PRO_DATASET: pd.DataFrame(factor_rows),
        STOCK_ST_DATASET: pd.DataFrame(
            columns=list(get_table_schema(STOCK_ST_DATASET).column_names)
        ),
    }
    return FrameRepository(frames)


def test_history_and_daily_outputs_share_feature_contract(tmp_path: Path) -> None:
    repository = _repository()
    builder = LimitUpDatasetBuilder(repository, batch_size=125)
    history_path = tmp_path / "history.csv"
    daily_path = tmp_path / "daily.csv"

    history = builder.build_history(date(2020, 1, 1), date(2020, 9, 9), history_path)
    daily = builder.build_daily(date(2020, 9, 8), daily_path)
    history_frame = pd.read_csv(history_path)
    daily_frame = pd.read_csv(daily_path)

    assert tuple(history_frame.columns) == DATASET_COLUMNS
    assert tuple(daily_frame.columns) == DATASET_COLUMNS
    assert tuple(history_frame.columns[3:]) == FEATURE_COLUMNS
    assert history.candidates >= history.rows > 0
    assert set(history_frame[TARGET_COLUMN]) <= {0, 1}
    assert daily.rows == daily.candidates == 2
    assert daily_frame[TARGET_COLUMN].isna().all()


def test_batch_boundary_features_equal_single_batch_result(tmp_path: Path) -> None:
    repository = _repository()
    split_path = tmp_path / "split.csv"
    single_path = tmp_path / "single.csv"

    LimitUpDatasetBuilder(repository, batch_size=125).build_history(
        date(2020, 1, 1), date(2020, 9, 9), split_path
    )
    LimitUpDatasetBuilder(repository, batch_size=1000).build_history(
        date(2020, 1, 1), date(2020, 9, 9), single_path
    )

    split = pd.read_csv(split_path)
    single = pd.read_csv(single_path)
    pd.testing.assert_frame_equal(split, single)


def test_empty_candidate_csv_is_deterministic_and_atomic_failure_preserves_old_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _repository(days=10)
    builder = LimitUpDatasetBuilder(repository)
    output = tmp_path / "empty.csv"

    first = builder.build_daily(date(2020, 1, 5), output)
    original = output.read_bytes()
    second = builder.build_daily(date(2020, 1, 5), output)

    assert first.rows == second.rows == 0
    assert first.sha256 == second.sha256
    assert output.read_bytes() == original
    assert tuple(pd.read_csv(output).columns) == DATASET_COLUMNS

    def fail_to_csv(*args: object, **kwargs: object) -> None:
        raise OSError("disk failure")

    monkeypatch.setattr(pd.DataFrame, "to_csv", fail_to_csv)
    with pytest.raises(OSError, match="disk failure"):
        builder.build_daily(date(2020, 1, 5), output)
    assert output.read_bytes() == original
    assert not list(tmp_path.glob(".*.tmp"))


def test_dataset_contains_no_infinite_values(tmp_path: Path) -> None:
    output = tmp_path / "history.csv"
    LimitUpDatasetBuilder(_repository(), batch_size=125).build_history(
        date(2020, 1, 1), date(2020, 9, 9), output
    )

    frame = pd.read_csv(output)
    numeric = frame.loc[:, list(FEATURE_COLUMNS)].to_numpy(dtype="float64")
    assert not np.isinf(numeric).any()
    assert not frame.duplicated(subset=["signal_date", "ts_code"]).any()
