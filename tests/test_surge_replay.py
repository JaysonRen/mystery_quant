"""Offline checks for bounded, read-only surge replay orchestration."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest

from mystery_quant.constants import (
    OBSERVATION_EMPTY_CONFIRMED,
    STOCK_DAILY_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.research import surge_replay


@dataclass
class FakeRepository:
    dates: tuple[date, ...]
    frames: dict[str, pd.DataFrame]
    audits: dict[str, pd.DataFrame]
    change_on_verification: bool = False
    daily_reads: int = 0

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
        if dataset == STOCK_DAILY_DATASET:
            self.daily_reads += 1
        frame = self.frames[dataset]
        field = get_table_schema(dataset).date_index_column
        assert field is not None
        selected = frame.loc[frame[field].between(start_date, end_date)].copy()
        if dataset == STOCK_DAILY_DATASET and self.change_on_verification and self.daily_reads >= 3:
            selected.loc[selected.index[:1], "close"] = 10.01
        return selected

    def get_partition_observations(
        self, dataset: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        frame = self.audits[dataset]
        return frame.loc[frame["partition_date"].between(start_date, end_date)].copy()


@pytest.fixture
def repository() -> FakeRepository:
    dates = tuple(pd.bdate_range("2023-01-02", "2023-07-10").date)
    frames: dict[str, pd.DataFrame] = {}
    audits: dict[str, pd.DataFrame] = {}
    for dataset in (*surge_replay._DATASETS, "raw.stock_basic"):
        frames[dataset] = pd.DataFrame(columns=get_table_schema(dataset).column_names)
        audits[dataset] = pd.DataFrame(
            columns=get_table_schema("meta.dataset_partition_observation").column_names
        )
    codes = tuple(f"{number:06d}.SZ" for number in range(1, 49))
    frames[STOCK_DAILY_DATASET] = pd.DataFrame(
        [
            {
                "ts_code": code,
                "trade_date": day,
                "open": 10.0,
                "high": 10.3,
                "low": 9.8,
                "close": 10.2,
                "pre_close": 10.0,
                "pct_chg": float(np.sin(index * 0.31)) * (1 if code < codes[24] else -1),
                "amount": 60_000.0,
                "vol": 1000.0,
            }
            for index, day in enumerate(dates)
            for code in codes
        ],
        columns=get_table_schema(STOCK_DAILY_DATASET).column_names,
    )
    for dataset, values in (
        ("raw.stock_adj_factor", {"adj_factor": 1.0}),
        ("raw.stock_daily_basic", {"turnover_rate": 3.0, "circ_mv": 100_000.0}),
        ("raw.stock_limit", {"pre_close": 10.0, "up_limit": 11.0, "down_limit": 9.0}),
    ):
        frames[dataset] = pd.DataFrame(
            [{"ts_code": code, "trade_date": day, **values} for day in dates for code in codes],
            columns=get_table_schema(dataset).column_names,
        )
    for dataset in (STOCK_ST_DATASET, STOCK_SUSPEND_DATASET):
        audits[dataset] = pd.DataFrame(
            [
                {
                    "dataset": dataset,
                    "partition_date": day,
                    "run_id": "fake",
                    "rows_received": 0,
                    "rows_written": 0,
                    "observation_status": OBSERVATION_EMPTY_CONFIRMED,
                    "observed_at": pd.Timestamp("2023-07-11T00:00:00Z"),
                }
                for day in dates
            ],
            columns=get_table_schema("meta.dataset_partition_observation").column_names,
        )
    return FakeRepository(dates, frames, audits)


def test_original_script_hash_and_run_directory_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    document = (
        root / "docs" / "archive" / "surge-v1" / "surge-peer-v1-algorithm-audit.md"
    ).read_text(encoding="utf-8")
    for name in ("rule-probe", "model-probe"):
        assert surge_replay._audit_script(document, name).startswith("\n")
    monkeypatch.chdir(tmp_path)
    path = surge_replay._new_mode_dir("review-1", "revision")
    path.mkdir(parents=True)
    with pytest.raises(FileExistsError):
        surge_replay._new_mode_dir("review-1", "revision")
    assert surge_replay._new_mode_dir("review-1", "original") != path


def test_original_replay_preserves_scripts_and_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[1]
    audit_path = Path("docs/archive/surge-v1/surge-peer-v1-algorithm-audit.md")
    (tmp_path / audit_path).parent.mkdir(parents=True)
    (tmp_path / "data").mkdir()
    copyfile(
        root / audit_path,
        tmp_path / audit_path,
    )
    (tmp_path / "data" / "market.duckdb").write_bytes(b"fake read-only source")
    scripts: list[str] = []

    def fake_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        scripts.append(kwargs["input"])
        kwargs["stdout"].write("year_funnel {}\n")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(surge_replay.subprocess, "run", fake_run)
    manifest = surge_replay.run_surge_original(tmp_path / "original", project_root=tmp_path)
    assert len(scripts) == 2
    assert set(manifest["scripts"]) == {"rule-probe", "model-probe"}
    assert all(record["exit_code"] == 0 for record in manifest["scripts"].values())
    assert (tmp_path / "original" / "rule-probe.log").read_text() == "year_funnel {}\n"
    with pytest.raises(FileExistsError):
        surge_replay.run_surge_original(tmp_path / "original", project_root=tmp_path)


def test_revision_replay_stays_bounded_and_preserves_unknown(
    repository: FakeRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    july = tuple(day for day in repository.dates if day.month == 7)
    repository.audits[STOCK_ST_DATASET] = repository.audits[STOCK_ST_DATASET].loc[
        ~repository.audits[STOCK_ST_DATASET]["partition_date"].eq(july[0])
    ]
    status = surge_replay._normalized_status(
        repository.frames[STOCK_DAILY_DATASET], repository.frames, repository.audits
    )
    row = status.loc[status["trade_date"].eq(july[0])].iloc[0]
    assert row["st_status"] == "unknown"
    monkeypatch.setattr(surge_replay, "_signals", lambda _: ({july[1]}, {july[1]}))
    output = tmp_path / "revision"
    manifest = surge_replay.run_surge_revision(repository, output)
    assert manifest["execution_status"] == "completed"
    assert manifest["months"]["2023-07"]["rule_signal_dates"] == 1
    assert (output / "months" / "2023-07" / "rule_metrics.csv.gz").is_file()
    assert (output / "calibration.json").is_file()
    assert manifest["files"]["calendar.csv"]["rows"] == len(repository.dates)
    calendar = pd.read_csv(output / "calendar.csv")
    assert list(calendar) == [
        "session_date",
        "session_index",
        "calendar_source",
        "calendar_quality",
    ]
    assert calendar["calendar_source"].eq(STOCK_DAILY_DATASET).all()
    assert calendar["calendar_quality"].eq("observed_calendar_only").all()
    listed = manifest["files"]
    actual = {
        str(path.relative_to(output))
        for path in output.rglob("*")
        if path.is_file() and path.name != "manifest.json"
    }
    assert set(listed) == actual
    for relative, record in listed.items():
        data = (output / relative).read_bytes()
        assert record["bytes"] == len(data)
        assert record["sha256"] == hashlib.sha256(data).hexdigest()
    contract_dir = output / "months" / "2023-07" / "contract"
    input_path = contract_dir / "input_status.csv"
    identity_path = contract_dir / "source_identity.json"
    input_status = pd.read_csv(input_path)
    assert listed[str(input_path.relative_to(output))]["rows"] == len(input_status)
    assert "rows" not in listed[str(identity_path.relative_to(output))]
    candidates = pd.read_csv(output / "months" / "2023-07" / "rule_candidates.csv.gz")
    events = pd.read_csv(output / "months" / "2023-07" / "events.csv.gz")
    metrics = pd.read_csv(output / "months" / "2023-07" / "rule_metrics.csv.gz")
    assert not candidates.empty
    assert len(events) >= candidates[["signal_date", "ts_code"]].drop_duplicates().shape[0] * 2
    status_columns = [column for column in metrics if column.endswith("_count")]
    assert metrics[status_columns].sum(axis=1).eq(metrics["signals"]).all()


def test_multiple_suspension_records_remain_unknown(repository: FakeRepository) -> None:
    day = next(day for day in repository.dates if day.month == 7)
    repository.frames[STOCK_SUSPEND_DATASET] = pd.DataFrame(
        [{"trade_date": day, "ts_code": "000001.SZ", "suspend_type": kind} for kind in ("S", "R")],
        columns=get_table_schema(STOCK_SUSPEND_DATASET).column_names,
    )
    status = surge_replay._normalized_status(
        repository.frames[STOCK_DAILY_DATASET], repository.frames, repository.audits
    )
    row = status.loc[status["trade_date"].eq(day) & status["ts_code"].eq("000001.SZ")].iloc[0]
    assert row["suspend_status"] == "unknown"


def test_invalid_input_cannot_become_replay_candidate(
    repository: FakeRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    signal = next(day for day in repository.dates if day.month == 7)
    code = "000001.SZ"
    daily = repository.frames[STOCK_DAILY_DATASET]
    daily.loc[daily["trade_date"].eq(signal) & daily["ts_code"].eq(code), "open"] = 12.0
    monkeypatch.setattr(surge_replay, "_signals", lambda _: ({signal}, {signal}))
    output = tmp_path / "invalid-input"
    surge_replay.run_surge_revision(repository, output)
    month = output / "months" / "2023-07"
    status = pd.read_csv(month / "contract" / "input_status.csv")
    row = status.loc[status["ts_code"].eq(code) & status["signal_date"].eq(str(signal))].iloc[0]
    assert row["input_status"] == "invalid"
    features = pd.read_csv(month / "features.csv.gz")
    feature = features.loc[features["ts_code"].eq(code)].iloc[0]
    assert feature["eligibility_status"] == "unknown"
    assert feature["eligibility_reason"] == "input_invalid"
    assert feature["source_quality_flags"] == "invalid:ohlc_inconsistent"
    for name in ("rule_candidates", "model_candidates"):
        path = month / f"{name}.csv.gz"
        if path.is_file():
            assert code not in set(pd.read_csv(path)["ts_code"])


def test_sparse_model_dates_allow_intervening_input_status(
    repository: FakeRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    july = tuple(day for day in repository.dates if day.month == 7)
    monkeypatch.setattr(surge_replay, "_signals", lambda _: (set(), {july[0], july[2]}))
    output = tmp_path / "sparse-model"
    surge_replay.run_surge_revision(repository, output)
    month = output / "months" / "2023-07"
    status = pd.read_csv(month / "contract" / "input_status.csv")
    features = pd.read_csv(month / "features.csv.gz")
    assert set(status["signal_date"]) == {str(day) for day in july[:3]}
    assert set(features["signal_date"]) == {str(july[0]), str(july[2])}


def test_revision_stops_when_consumed_source_changes(
    repository: FakeRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    july = next(day for day in repository.dates if day.month == 7)
    repository.change_on_verification = True
    monkeypatch.setattr(surge_replay, "_signals", lambda _: ({july}, set()))
    with pytest.raises(ValueError, match="source changed"):
        surge_replay.run_surge_revision(repository, tmp_path / "changed")
