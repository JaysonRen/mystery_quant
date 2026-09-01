"""Offline protection tests for v1 candidate and dataset contracts."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.selection.limit_up_candidates import (
    ENTRY_DATE_COLUMN,
    ENTRY_OPEN_COLUMN,
    EXIT_DATE_COLUMN,
    EXIT_OPEN_COLUMN,
    NET_RETURN_COLUMN,
    PROFIT_TARGET_COLUMN,
    attach_three_day_open_targets,
)
from mystery_quant.selection.limit_up_dataset import (
    FEATURE_COLUMNS,
    empty_dataset,
    validate_dataset_frame,
    write_atomic_dataset_csv,
)


def _target_inputs(buy_open: float, sell_open: float) -> tuple[pd.DataFrame, ...]:
    signal = date(2024, 1, 2)
    trading_dates = tuple(signal + timedelta(days=index) for index in range(5))
    candidates = pd.DataFrame([["600001.SH", signal]], columns=["ts_code", "trade_date"])
    future_daily = pd.DataFrame(
        [
            ["600001.SH", trading_dates[1], buy_open],
            ["600001.SH", trading_dates[4], sell_open],
        ],
        columns=["ts_code", "trade_date", "open"],
    )
    future_limit = pd.DataFrame(
        [
            ["600001.SH", trading_dates[1], 11.0, 9.0],
            ["600001.SH", trading_dates[4], 11.0, 9.0],
        ],
        columns=["ts_code", "trade_date", "up_limit", "down_limit"],
    )
    suspended = pd.DataFrame(columns=["ts_code", "trade_date"])
    return candidates, future_daily, future_limit, suspended, trading_dates


def test_v1_open_targets_require_strictly_tradable_prices() -> None:
    valid_inputs = _target_inputs(10.0, 10.5)
    valid = attach_three_day_open_targets(
        *valid_inputs[:4],
        valid_inputs[4],
        target_net_return=0.05,
        buy_commission_rate=0.0,
        sell_commission_rate=0.0,
        sell_stamp_tax_rate=0.0,
        transfer_fee_rate=0.0,
    ).iloc[0]
    assert valid[ENTRY_OPEN_COLUMN] == pytest.approx(10.0)
    assert valid[EXIT_OPEN_COLUMN] == pytest.approx(10.5)
    assert valid[NET_RETURN_COLUMN] == pytest.approx(0.05)
    assert valid[PROFIT_TARGET_COLUMN] == 1

    boundary_inputs = _target_inputs(11.0, 9.0)
    boundary = attach_three_day_open_targets(
        *boundary_inputs[:4],
        boundary_inputs[4],
        target_net_return=0.05,
        buy_commission_rate=0.0,
        sell_commission_rate=0.0,
        sell_stamp_tax_rate=0.0,
        transfer_fee_rate=0.0,
    ).iloc[0]
    assert pd.isna(boundary[ENTRY_OPEN_COLUMN])
    assert pd.isna(boundary[EXIT_OPEN_COLUMN])
    assert pd.isna(boundary[PROFIT_TARGET_COLUMN])


def test_missing_execution_source_stays_unknown() -> None:
    inputs = _target_inputs(10.0, 10.5)
    missing_sell = inputs[1].iloc[:1].copy()
    result = attach_three_day_open_targets(
        inputs[0],
        missing_sell,
        inputs[2],
        inputs[3],
        inputs[4],
        target_net_return=0.05,
        buy_commission_rate=0.0,
        sell_commission_rate=0.0,
        sell_stamp_tax_rate=0.0,
        transfer_fee_rate=0.0,
    ).iloc[0]
    assert pd.isna(result[ENTRY_DATE_COLUMN])
    assert pd.isna(result[EXIT_DATE_COLUMN])
    assert pd.isna(result[NET_RETURN_COLUMN])
    assert pd.isna(result[PROFIT_TARGET_COLUMN])


def test_invalid_atomic_dataset_write_does_not_replace_existing_file(tmp_path: Path) -> None:
    output = tmp_path / "daily.csv"
    write_atomic_dataset_csv(empty_dataset(), output)
    original = output.read_bytes()

    with pytest.raises(ValueError, match="dataset columns"):
        write_atomic_dataset_csv(pd.DataFrame({"wrong": [1]}), output)

    assert output.read_bytes() == original


def test_dataset_validation_rejects_duplicate_keys_and_infinite_features() -> None:
    frame = empty_dataset()
    frame.loc[0, "signal_date"] = "2024-01-02"
    frame.loc[0, "ts_code"] = "600001.SH"
    frame.loc[0, "signal_close"] = 10.0
    duplicated = pd.concat([frame.iloc[:1], frame.iloc[:1]], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate signal keys"):
        validate_dataset_frame(duplicated)

    frame.loc[0, FEATURE_COLUMNS[0]] = float("inf")
    with pytest.raises(ValueError, match="infinite feature"):
        validate_dataset_frame(frame.iloc[:1])
