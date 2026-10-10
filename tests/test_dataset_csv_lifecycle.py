"""Offline tests for the platform CSV dataset lifecycle."""

from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.dataset.artifacts import DatasetArtifactStore
from mystery_quant.dataset.workflow import DatasetBuildError, LimitUpDatasetWorkflow
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    DATASET_CONTRACT_REVISION,
    HISTORY_COLUMNS,
    LABEL_COLUMNS,
)

_CODES = ("600001.SH", "300001.SZ")


class FakeRepository:
    """Small in-memory implementation of the public raw repository contract."""

    def __init__(self, days: int = 64) -> None:
        self.dates = [date(2024, 1, 2) + timedelta(days=index) for index in range(days)]
        self.frames = _build_frames(self.dates)
        self.calls: list[tuple[str, date, date, str | None]] = []

    def append_day(self) -> None:
        next_date = self.dates[-1] + timedelta(days=1)
        self.dates.append(next_date)
        extra = _build_frames([next_date])
        # 同一股票新增快照时上市日期不变，避免伪造历史身份更正。
        extra[STOCK_BASIC_DATASET] = (
            self.frames[STOCK_BASIC_DATASET]
            .sort_values("snapshot_date")
            .drop_duplicates("ts_code", keep="last")
            .assign(snapshot_date=next_date)
        )
        for dataset, frame in extra.items():
            self.frames[dataset] = pd.concat([self.frames[dataset], frame], ignore_index=True)

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        self.calls.append((dataset, start_date, end_date, ts_code))
        frame = self.frames.get(dataset, pd.DataFrame()).copy()
        date_column = "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
        if date_column in frame.columns:
            values = pd.to_datetime(frame[date_column]).dt.date
            frame = frame.loc[values.ge(start_date) & values.le(end_date)].copy()
        if ts_code is not None and "ts_code" in frame.columns:
            frame = frame.loc[frame["ts_code"].eq(ts_code)].copy()
        return frame.reset_index(drop=True)

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        frame = self.frames.get(dataset, pd.DataFrame())
        date_column = "snapshot_date" if dataset == STOCK_BASIC_DATASET else "trade_date"
        if frame.empty or date_column not in frame.columns:
            return None, None
        values = pd.to_datetime(frame[date_column]).dt.date
        return values.min(), values.max()

    def get_trading_dates(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        values = self.dates
        if start_date is not None:
            values = [value for value in values if value >= start_date]
        if end_date is not None:
            values = [value for value in values if value <= end_date]
        return tuple(values)

    def get_partition_dates(
        self,
        dataset: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        del dataset
        return self.get_trading_dates(start_date, end_date)

    def get_raw_tail(self, dataset: str, before_date: date, rows_per_symbol: int) -> pd.DataFrame:
        del rows_per_symbol
        return self.get_raw(dataset, self.dates[0], before_date - timedelta(days=1))


def _build_frames(dates: list[date]) -> dict[str, pd.DataFrame]:
    daily_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    factor_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    for index, trade_date in enumerate(dates):
        for code_index, code in enumerate(_CODES):
            pre_close = 10.0 + index * 0.01 + code_index * 0.1
            close = pre_close * (1.0 + 0.002 * (code_index + 1))
            daily_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "open": pre_close,
                    "high": close + 0.1,
                    "low": pre_close - 0.1,
                    "close": close,
                    "pre_close": pre_close,
                    "change": close - pre_close,
                    "pct_chg": (close / pre_close - 1.0) * 100.0,
                    "vol": 1000.0,
                    "amount": 10000.0,
                }
            )
            basic_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close": close,
                    "turnover_rate": 2.0 + code_index,
                    "turnover_rate_f": 3.0 + code_index,
                    "volume_ratio": 1.2 + code_index,
                    "total_mv": 1_000_000.0,
                    "circ_mv": 800_000.0,
                }
            )
            factor_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "close_hfq": close,
                    "ma_hfq_5": pre_close,
                    "ma_hfq_10": pre_close,
                    "ma_hfq_20": pre_close,
                    "rsi_hfq_6": 50.0,
                    "rsi_hfq_12": 50.0,
                    "macd_dif_hfq": 0.1,
                    "macd_dea_hfq": 0.05,
                    "macd_hfq": 0.05,
                }
            )
            limit_rows.append(
                {
                    "ts_code": code,
                    "trade_date": trade_date,
                    "pre_close": pre_close,
                    "up_limit": pre_close * 1.1,
                    "down_limit": pre_close * 0.9,
                }
            )
            adj_rows.append({"ts_code": code, "trade_date": trade_date, "adj_factor": 1.0})
    stock_basic = pd.DataFrame(
        {
            "ts_code": list(_CODES),
            "snapshot_date": [dates[-1]] * len(_CODES),
            "list_date": [dates[0] - timedelta(days=100)] * len(_CODES),
            "list_status": ["L"] * len(_CODES),
        }
    )
    return {
        STOCK_DAILY_DATASET: pd.DataFrame(daily_rows),
        STOCK_DAILY_BASIC_DATASET: pd.DataFrame(basic_rows),
        STOCK_FACTOR_PRO_DATASET: pd.DataFrame(factor_rows),
        STOCK_LIMIT_DATASET: pd.DataFrame(limit_rows),
        STOCK_ADJ_FACTOR_DATASET: pd.DataFrame(adj_rows),
        STOCK_ST_DATASET: pd.DataFrame(columns=["ts_code", "trade_date"]),
        STOCK_SUSPEND_DATASET: pd.DataFrame(columns=["ts_code", "trade_date"]),
        STOCK_BASIC_DATASET: stock_basic,
    }


def _workflow(
    tmp_path: Path,
    repository: FakeRepository,
    *,
    final_backfill_date: date | None = date(2025, 1, 1),
) -> LimitUpDatasetWorkflow:
    settings = Settings(
        _env_file=None,
        dataset_output_dir=tmp_path / "datasets",
        dataset_batch_size=64,
        initial_backfill_date=repository.dates[0],
        final_backfill_date=final_backfill_date,
    )
    return LimitUpDatasetWorkflow(repository, settings)


def test_full_build_writes_contract_and_state(tmp_path: Path) -> None:
    repository = FakeRepository()
    result = _workflow(tmp_path, repository).build(fresh=True)

    assert result.mode == "full"
    assert tuple(pd.read_csv(result.history_path, nrows=0).columns) == HISTORY_COLUMNS
    assert tuple(pd.read_csv(result.daily_path, nrows=0).columns) == DAILY_COLUMNS
    assert not set(LABEL_COLUMNS).intersection(pd.read_csv(result.daily_path, nrows=0).columns)
    assert result.history_rows == (len(repository.dates) - 1) * len(_CODES)
    assert result.daily_rows == len(_CODES)

    state = json.loads(result.state_path.read_text(encoding="utf-8"))
    assert state["contract_revision"] == DATASET_CONTRACT_REVISION == 4
    assert state["history_rows"] == result.history_rows
    assert state["daily_rows"] == result.daily_rows
    assert state["history_columns"] == list(HISTORY_COLUMNS)
    assert state["daily_columns"] == list(DAILY_COLUMNS)
    assert state["artifacts"]["history"]["size"] == result.history_path.stat().st_size
    assert state["artifacts"]["daily"]["size"] == result.daily_path.stat().st_size
    assert len(state["usable_label_dates"]) == len(repository.dates) - 1
    assert (
        sum(item["history_rows"] for item in state["date_statistics"].values())
        == result.history_rows
    )
    assert state["source_partition_fingerprints"]
    assert len(state["dataset_fingerprint"]) == 64
    assert (
        DatasetArtifactStore(result.history_path.parent).validate().history_rows
        == result.history_rows
    )


def test_incremental_relabels_previous_daily_and_rewrites_latest(tmp_path: Path) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    old_history = first.history_path.read_bytes()
    old_daily = first.daily_path.read_bytes()

    repository.append_day()
    second = workflow.build()

    assert second.mode == "incremental"
    assert second.history_rows == first.history_rows + len(_CODES)
    assert second.daily_rows == len(_CODES)
    assert second.history_path.read_bytes().startswith(old_history)
    assert second.daily_path.read_bytes() != old_daily
    assert set(pd.read_csv(second.daily_path)["signal_date"]) == {repository.dates[-1].isoformat()}


def test_missing_raw_fields_progresses_with_unknown_labels(tmp_path: Path) -> None:
    repository = FakeRepository(days=3)
    repository.frames[STOCK_DAILY_DATASET] = repository.frames[STOCK_DAILY_DATASET].drop(
        columns=["open", "high", "low", "close", "pre_close", "vol"]
    )

    result = _workflow(tmp_path, repository).build(fresh=True)

    assert result.history_rows == 0
    assert result.daily_rows == len(_CODES)
    assert pd.read_csv(result.daily_path)["close"].isna().all()
    state = json.loads(result.state_path.read_text(encoding="utf-8"))
    assert state["usable_label_dates"] == []


def test_partially_labelled_date_keeps_complete_rows_and_is_usable(tmp_path: Path) -> None:
    repository = FakeRepository(days=64)
    final_date = repository.dates[-1]
    daily = repository.frames[STOCK_DAILY_DATASET]
    mask = daily["trade_date"].eq(final_date) & daily["ts_code"].eq(_CODES[0])
    repository.frames[STOCK_DAILY_DATASET] = daily.loc[~mask].copy()

    result = _workflow(tmp_path, repository).build(fresh=True)

    state = json.loads(result.state_path.read_text(encoding="utf-8"))
    incomplete_signal = repository.dates[-2].isoformat()
    assert incomplete_signal in state["usable_label_dates"]
    assert state["date_statistics"][incomplete_signal]["eligible_rows"] == len(_CODES)
    assert state["date_statistics"][incomplete_signal]["complete_label_rows"] == 1
    assert state["date_statistics"][incomplete_signal]["history_rows"] == 1
    history = pd.read_csv(result.history_path)
    incomplete_rows = history.loc[history["signal_date"].eq(incomplete_signal)]
    assert incomplete_rows["ts_code"].tolist() == [_CODES[1]]


def test_default_signal_range_uses_latest_available_raw_trading_date(tmp_path: Path) -> None:
    repository = FakeRepository()

    result = _workflow(tmp_path, repository, final_backfill_date=None).build(fresh=True)

    assert result.latest_daily_date == repository.dates[-1]
    assert set(pd.read_csv(result.daily_path)["signal_date"]) == {repository.dates[-1].isoformat()}
    assert result.history_rows == (len(repository.dates) - 1) * len(_CODES)


@pytest.mark.parametrize("failure", ["append", "daily", "state"])
def test_incremental_failure_preserves_formal_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    old_files = {
        path.name: path.read_bytes()
        for path in (first.history_path, first.daily_path, first.state_path)
    }
    repository.append_day()

    if failure == "append":
        import mystery_quant.dataset.workflow as workflow_module

        def fail_append(target: Path, source: Path) -> None:
            del target, source
            raise OSError("append failed")

        monkeypatch.setattr(
            workflow_module,
            "_append_csv_file",
            fail_append,
        )
    else:
        import mystery_quant.dataset.workflow as workflow_module

        real_replace = os.replace

        def failing_replace(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
            expected_name = "state.json" if failure == "state" else "daily.csv"
            if Path(source).name == expected_name and Path(source).parent != Path(target).parent:
                raise OSError(f"{failure} replace failed")
            real_replace(source, target)

        monkeypatch.setattr(workflow_module.os, "replace", failing_replace)

    with pytest.raises(DatasetBuildError):
        workflow.build()

    assert {
        path.name: path.read_bytes()
        for path in (first.history_path, first.daily_path, first.state_path)
    } == old_files


def test_contract_mismatch_forces_full_rebuild(tmp_path: Path) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    state = json.loads(first.state_path.read_text(encoding="utf-8"))
    state["contract_revision"] = 999
    first.state_path.write_text(json.dumps(state), encoding="utf-8")

    result = workflow.build()

    assert result.mode == "full"
    assert (
        DatasetArtifactStore(result.history_path.parent).validate().history_rows
        == result.history_rows
    )


def test_internal_processed_date_gap_forces_full_rebuild(tmp_path: Path) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    state = json.loads(first.state_path.read_text(encoding="utf-8"))
    state["processed_signal_dates"].pop(1)
    first.state_path.write_text(json.dumps(state), encoding="utf-8")

    result = workflow.build()

    assert result.mode == "full"
    processed_dates = json.loads(result.state_path.read_text(encoding="utf-8"))[
        "processed_signal_dates"
    ]
    assert len(processed_dates) == len(repository.dates)


def test_changed_historical_source_partition_set_forces_full_rebuild(tmp_path: Path) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    workflow.build(fresh=True)
    original = repository.get_partition_dates

    def changed_partitions(
        dataset: str,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[date, ...]:
        values = original(dataset, start_date, end_date)
        if dataset == STOCK_LIMIT_DATASET:
            return values[1:]
        return values

    repository.get_partition_dates = changed_partitions  # type: ignore[method-assign]

    result = workflow.build()

    assert result.mode == "full"


def test_incremental_startup_does_not_deep_scan_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    workflow.build(fresh=True)
    repository.append_day()

    def reject_deep_validation(*args: object, **kwargs: object) -> object:
        del args, kwargs
        raise AssertionError("incremental startup must not deep-scan history")

    monkeypatch.setattr(DatasetArtifactStore, "validate", reject_deep_validation)

    result = workflow.build()

    assert result.mode == "incremental"


def test_empty_raw_database_still_writes_valid_empty_artifacts(tmp_path: Path) -> None:
    repository = FakeRepository(days=1)
    repository.frames[STOCK_DAILY_DATASET] = repository.frames[STOCK_DAILY_DATASET].iloc[0:0]

    result = _workflow(tmp_path, repository).build(fresh=True)

    assert result.history_rows == 0
    assert result.daily_rows == 0
    assert DatasetArtifactStore(result.history_path.parent).validate().history_rows == 0


def test_repository_reads_are_bounded_and_do_not_use_future_feature_rows(tmp_path: Path) -> None:
    repository = FakeRepository(days=64)
    workflow = _workflow(tmp_path, repository)

    workflow.build(fresh=True)

    source_calls = [call for call in repository.calls if call[0] != STOCK_BASIC_DATASET]
    assert source_calls
    assert all(call[1] <= call[2] for call in source_calls)
    assert all(call[2] <= repository.dates[-1] for call in source_calls)
    assert all(len(call) == 4 and call[3] is None for call in source_calls)
