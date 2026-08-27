"""Dataset CLI wiring tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import ClassVar

from typer.testing import CliRunner

from mystery_quant.cli import dataset_workflows
from mystery_quant.cli.main import app
from mystery_quant.config import Settings
from mystery_quant.constants import STOCK_DAILY_DATASET, STOCK_LIMIT_DATASET
from mystery_quant.selection.limit_up_dataset import DATASET_VERSION, DatasetBuildResult


class FakeRepository:
    """Only expose date bounds used by CLI defaults."""

    def __init__(self, storage: object) -> None:
        self.storage = storage

    def get_date_bounds(self, dataset: str) -> tuple[date, date]:
        if dataset == STOCK_DAILY_DATASET:
            return date(2020, 1, 2), date(2020, 1, 6)
        if dataset == STOCK_LIMIT_DATASET:
            return date(2020, 1, 2), date(2020, 1, 3)
        raise AssertionError(dataset)


class FakeBuilder:
    """Capture resolved CLI arguments without building feature frames."""

    calls: ClassVar[list[tuple[str, date, date, Path]]] = []

    def __init__(self, repository: object, *, batch_size: int) -> None:
        assert isinstance(repository, FakeRepository)
        assert batch_size == 7

    def build_history(
        self, start_date: date, end_date: date, output_path: Path
    ) -> DatasetBuildResult:
        self.calls.append(("history", start_date, end_date, output_path))
        return _result(start_date, end_date, output_path)

    def build_daily(self, as_of_date: date, output_path: Path) -> DatasetBuildResult:
        self.calls.append(("daily", as_of_date, as_of_date, output_path))
        return _result(as_of_date, as_of_date, output_path)


def _result(start_date: date, end_date: date, output_path: Path) -> DatasetBuildResult:
    return DatasetBuildResult(
        DATASET_VERSION,
        start_date,
        end_date,
        2,
        2,
        1,
        153,
        output_path,
        "abc123",
    )


def test_dataset_cli_resolves_default_ranges_and_paths(tmp_path: Path, monkeypatch) -> None:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        dataset_output_dir=tmp_path / "datasets",
        dataset_batch_size=7,
    )
    FakeBuilder.calls.clear()
    monkeypatch.setattr(dataset_workflows, "get_settings", lambda: settings)
    monkeypatch.setattr(dataset_workflows, "DuckDBRepository", FakeRepository)
    monkeypatch.setattr(dataset_workflows, "LimitUpDatasetBuilder", FakeBuilder)
    runner = CliRunner()

    history = runner.invoke(app, ["dataset", "build-history"])
    daily = runner.invoke(app, ["dataset", "build-daily"])

    assert history.exit_code == 0
    assert daily.exit_code == 0
    assert "candidates=2 rows=2 positives=1 columns=153" in history.stdout
    assert FakeBuilder.calls == [
        (
            "history",
            date(2020, 1, 2),
            date(2020, 1, 6),
            tmp_path / "datasets" / DATASET_VERSION / "history_20200102_20200106.csv",
        ),
        (
            "daily",
            date(2020, 1, 3),
            date(2020, 1, 3),
            tmp_path / "datasets" / DATASET_VERSION / "daily_20200103.csv",
        ),
    ]


def test_dataset_cli_accepts_explicit_dates_and_reports_invalid_date(
    tmp_path: Path, monkeypatch
) -> None:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        dataset_output_dir=tmp_path / "datasets",
        dataset_batch_size=7,
    )
    FakeBuilder.calls.clear()
    monkeypatch.setattr(dataset_workflows, "get_settings", lambda: settings)
    monkeypatch.setattr(dataset_workflows, "DuckDBRepository", FakeRepository)
    monkeypatch.setattr(dataset_workflows, "LimitUpDatasetBuilder", FakeBuilder)
    runner = CliRunner()

    success = runner.invoke(
        app,
        [
            "dataset",
            "build-history",
            "--start-date",
            "20200103",
            "--end-date",
            "2020-01-06",
            "--output",
            str(tmp_path / "custom.csv"),
        ],
    )
    failure = runner.invoke(app, ["dataset", "build-daily", "--as-of-date", "bad"])

    assert success.exit_code == 0
    assert FakeBuilder.calls[0][1:] == (
        date(2020, 1, 3),
        date(2020, 1, 6),
        tmp_path / "custom.csv",
    )
    assert failure.exit_code == 1
    assert "error_type=ValueError" in failure.stderr
