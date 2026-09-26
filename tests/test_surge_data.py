"""Offline contract tests for the first surge reproduction task."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.constants import (
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_FAILED,
    STOCK_DAILY_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, transaction
from mystery_quant.dataset.surge_workflow import prepare_surge_month
from mystery_quant.selection.surge_contract import SOURCE_FIELDS


@dataclass
class FakeRepository:
    dates: tuple[date, ...]
    frames: dict[str, pd.DataFrame]
    audits: dict[str, pd.DataFrame]

    def get_trading_dates(
        self, start_date: date | None = None, end_date: date | None = None
    ) -> tuple[date, ...]:
        return tuple(
            day
            for day in self.dates
            if (start_date is None or day >= start_date) and (end_date is None or day <= end_date)
        )

    def get_raw(
        self, dataset: str, start_date: date, end_date: date, ts_code: str | None = None
    ) -> pd.DataFrame:
        frame = self.frames[dataset]
        date_column = get_table_schema(dataset).date_index_column
        assert date_column is not None
        return frame.loc[frame[date_column].between(start_date, end_date)].copy()

    def get_partition_observations(
        self, dataset: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        frame = self.audits[dataset]
        return frame.loc[frame["partition_date"].between(start_date, end_date)].copy()


def _raw_frame(dataset: str, rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=list(get_table_schema(dataset).column_names))


def _audit_frame(dataset: str, days: tuple[date, ...], status: str) -> pd.DataFrame:
    rows = [
        {
            "dataset": dataset,
            "partition_date": day,
            "run_id": "synthetic-run",
            "rows_received": 0,
            "rows_written": 0,
            "observation_status": status,
            "observed_at": pd.Timestamp("2024-08-01T00:00:00Z"),
        }
        for day in days
    ]
    return pd.DataFrame(
        rows, columns=list(get_table_schema("meta.dataset_partition_observation").column_names)
    )


@pytest.fixture
def fake_repository() -> FakeRepository:
    dates = tuple(pd.bdate_range("2024-01-01", "2024-07-05").date)
    july = tuple(day for day in dates if day.month == 7)
    frames = {dataset: _raw_frame(dataset, []) for dataset in SOURCE_FIELDS}
    frames[STOCK_DAILY_DATASET] = _raw_frame(
        STOCK_DAILY_DATASET,
        [
            {
                "ts_code": code,
                "trade_date": day,
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.0,
                "pre_close": 9.8,
                "pct_chg": 2.0,
                "amount": 50_000.0,
                "vol": 1000.0,
            }
            for day in july
            for code in ("000001.SZ", "600001.SH")
            if not (day == july[1] and code == "600001.SH")
        ],
    )
    for dataset, fields in (
        ("raw.stock_adj_factor", {"adj_factor": 1.0}),
        ("raw.stock_daily_basic", {"turnover_rate": 3.2, "circ_mv": 100_000.0}),
        ("raw.stock_limit", {"pre_close": 9.8, "up_limit": 11.0, "down_limit": 9.0}),
    ):
        frames[dataset] = _raw_frame(
            dataset,
            [
                {"ts_code": code, "trade_date": day, **fields}
                for day in july
                for code in ("000001.SZ", "600001.SH")
            ],
        )
    audits = {
        dataset: _audit_frame(dataset, (), OBSERVATION_EMPTY_CONFIRMED) for dataset in SOURCE_FIELDS
    }
    for dataset in (STOCK_ST_DATASET, STOCK_SUSPEND_DATASET):
        audits[dataset] = _audit_frame(dataset, july, OBSERVATION_EMPTY_CONFIRMED)
    return FakeRepository(dates, frames, audits)


def test_midmonth_blocks_share_month_identity_and_keep_missing_market_day(
    fake_repository: FakeRepository, tmp_path: Path
) -> None:
    july = tuple(day for day in fake_repository.dates if day.month == 7)
    first = prepare_surge_month(fake_repository, july[2], july[0], july[1], tmp_path / "a")
    second = prepare_surge_month(
        fake_repository,
        july[2],
        july[2],
        july[-1],
        tmp_path / "b",
        expected_source_hash=first["source_hash"],
    )
    assert first["source_hash"] == second["source_hash"]
    assert first["source_bounds"][0] < "2024-07-01"
    assert first["sources"][STOCK_ST_DATASET]["observation_rows"] == len(july)
    assert first["sources"][STOCK_ST_DATASET]["observation_columns"] == list(
        get_table_schema("meta.dataset_partition_observation").column_names
    )
    status = pd.read_csv(tmp_path / "a" / "input_status.csv")
    missing = status.loc[
        (status["signal_date"] == july[1].isoformat()) & (status["ts_code"] == "600001.SH")
    ].iloc[0]
    assert missing["input_status"] == "unknown"
    assert missing["missing_reason"] == "daily_missing"
    good = status.loc[
        (status["signal_date"] == july[0].isoformat()) & (status["ts_code"] == "000001.SZ")
    ].iloc[0]
    assert good["input_status"] == "valid"
    assert good["st_status"] == "not_marked"
    assert good["pct_chg_fraction"] == pytest.approx(0.02)
    assert good["amount_yuan"] == pytest.approx(50_000_000)


def test_status_grid_uses_stocks_seen_by_each_signal_day(
    fake_repository: FakeRepository, tmp_path: Path
) -> None:
    july = tuple(day for day in fake_repository.dates if day.month == 7)
    daily = fake_repository.frames[STOCK_DAILY_DATASET]
    prior = daily.iloc[[0]].copy()
    prior.loc[:, "trade_date"] = fake_repository.dates[fake_repository.dates.index(july[0]) - 1]
    prior.loc[:, "ts_code"] = "000003.SZ"
    new = daily.iloc[[0]].copy()
    new.loc[:, "trade_date"] = july[2]
    new.loc[:, "ts_code"] = "000004.SZ"
    fake_repository.frames[STOCK_DAILY_DATASET] = pd.concat([daily, prior, new], ignore_index=True)
    prepare_surge_month(fake_repository, july[0], july[0], july[1], tmp_path / "first")
    first = pd.read_csv(tmp_path / "first" / "input_status.csv", dtype={"ts_code": str})
    assert "000003.SZ" in set(first["ts_code"])
    assert "000004.SZ" not in set(first["ts_code"])
    assert set(first.loc[first["ts_code"].eq("000003.SZ"), "missing_reason"]) == {"daily_missing"}
    prepare_surge_month(fake_repository, july[0], july[2], july[2], tmp_path / "later")
    later = pd.read_csv(tmp_path / "later" / "input_status.csv", dtype={"ts_code": str})
    assert "000004.SZ" in set(later["ts_code"])


def test_unknown_st_observation_does_not_mean_unmarked(
    fake_repository: FakeRepository, tmp_path: Path
) -> None:
    day = next(day for day in fake_repository.dates if day.month == 7)
    fake_repository.audits[STOCK_ST_DATASET].loc[
        lambda frame: frame["partition_date"] == day, "observation_status"
    ] = OBSERVATION_FAILED
    prepare_surge_month(fake_repository, day, day, day, tmp_path)
    status = pd.read_csv(tmp_path / "input_status.csv")
    assert set(status["st_status"]) == {"unknown"}
    assert set(status["input_status"]) == {"unknown"}
    assert set(status["missing_reason"]) == {"st_observation_unknown"}


def test_duplicate_price_error_and_changed_source_stop(
    fake_repository: FakeRepository, tmp_path: Path
) -> None:
    day = next(day for day in fake_repository.dates if day.month == 7)
    first = prepare_surge_month(fake_repository, day, day, day, tmp_path / "first")
    daily = fake_repository.frames[STOCK_DAILY_DATASET]
    fake_repository.frames[STOCK_DAILY_DATASET] = pd.concat(
        [daily, daily.iloc[[0]]], ignore_index=True
    )
    with pytest.raises(ValueError, match="duplicate raw key"):
        prepare_surge_month(fake_repository, day, day, day, tmp_path / "duplicate")
    fake_repository.frames[STOCK_DAILY_DATASET] = daily.copy()
    fake_repository.frames[STOCK_DAILY_DATASET].loc[0, "high"] = 8.0
    with pytest.raises(ValueError, match="source identity changed"):
        prepare_surge_month(
            fake_repository, day, day, day, tmp_path / "changed", first["source_hash"]
        )
    prepare_surge_month(fake_repository, day, day, day, tmp_path / "invalid")
    status = pd.read_csv(tmp_path / "invalid" / "input_status.csv")
    assert status.loc[status["ts_code"] == "000001.SZ", "input_status"].iloc[0] == "invalid"


def test_missing_daily_measure_has_reason(fake_repository: FakeRepository, tmp_path: Path) -> None:
    day = next(day for day in fake_repository.dates if day.month == 7)
    fake_repository.frames[STOCK_DAILY_DATASET].loc[0, "amount"] = None
    prepare_surge_month(fake_repository, day, day, day, tmp_path)
    status = pd.read_csv(tmp_path / "input_status.csv")
    row = status.loc[status["ts_code"] == "000001.SZ"].iloc[0]
    assert row["input_status"] == "unknown"
    assert row["missing_reason"] == "daily_amount_unknown"


def test_temporary_duckdb_read_keeps_raw_unchanged(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, db_path=tmp_path / "market.duckdb")
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    dates = tuple(pd.bdate_range("2024-01-01", "2024-07-01").date)
    day = dates[-1]
    daily = _raw_frame(
        STOCK_DAILY_DATASET,
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": session,
                "open": 10.0,
                "high": 11.0,
                "low": 9.0,
                "close": 10.0,
                "pre_close": 9.8,
                "pct_chg": 2.0,
                "amount": 50_000.0,
                "vol": 1000.0,
            }
            for session in dates
        ],
    )
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, daily)
    repository = DuckDBRepository(storage)
    before = repository.get_raw(STOCK_DAILY_DATASET, dates[0], day)
    result = prepare_surge_month(repository, day, day, day, tmp_path / "output")
    after = repository.get_raw(STOCK_DAILY_DATASET, dates[0], day)
    pd.testing.assert_frame_equal(before, after)
    assert result["status_rows"] == 1
