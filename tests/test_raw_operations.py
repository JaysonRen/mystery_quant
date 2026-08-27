"""Checkpoint, operational-safety, and atomic-rebuild tests."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import ClassVar
from unittest.mock import call, patch

import pandas as pd
import pytest
from conftest import FakeTushareClient
from typer.testing import CliRunner

from mystery_quant.cli.data_workflows import _TqdmProgressReporter
from mystery_quant.cli.main import app
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    RAW_DATASETS,
    SCOPE_ALL,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_FACTOR_PRO_PAGE_SIZE,
    STOCK_LIMIT_DATASET,
    STOCK_LIMIT_PAGE_SIZE,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.backup import BackupError, DuckDBBackupService
from mystery_quant.data.exceptions import DataError, SyncError
from mystery_quant.data.fetcher import DateRequest, StockBasicRequest, TushareFetcher
from mystery_quant.data.lock import LockError, SingleWriterLock
from mystery_quant.data.pagination import SyncProgress
from mystery_quant.data.raw_sync import (
    DateEndpoint,
    RawHistorySynchronizer,
    RawLatestPlan,
    RawLatestResult,
    RawPreflightError,
    RawSynchronizer,
    build_date_endpoints,
)
from mystery_quant.data.readiness import ReadinessChecker
from mystery_quant.data.rebuild import (
    RawDatabaseRebuilder,
    RawRebuildError,
    RawRebuildResult,
    list_rebuild_artifacts,
)
from mystery_quant.data.schemas import TABLE_SCHEMAS, get_table_schema
from mystery_quant.data.storage import (
    DuckDBStorage,
    database_wal_path,
    replace_database_file,
    transaction,
)


def _empty_frame(dataset: str) -> pd.DataFrame:
    return pd.DataFrame(columns=get_table_schema(dataset).column_names)


def _daily_frame(trade_date: date = date(2020, 1, 2)) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    return pd.DataFrame(
        [
            [
                "600000.SH",
                trade_date,
                20.0,
                21.0,
                19.0,
                20.0,
                19.0,
                1.0,
                5.0,
                100.0,
                2000.0,
            ]
        ],
        columns=list(schema.column_names),
    )


def _duplicate_daily_frame() -> pd.DataFrame:
    return pd.concat([_daily_frame(), _daily_frame()], ignore_index=True)


def _trade_calendar_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "cal_date": ["20200101", "20200102", "20200103"],
            "is_open": [1, 0, 1],
        }
    )


def test_date_checkpoint_resumes_from_next_partition(storage, test_settings) -> None:
    calls: list[tuple[date, int]] = []
    should_fail = True

    def fetch(request: DateRequest) -> pd.DataFrame:
        nonlocal should_fail
        calls.append((request.trade_date, request.offset))
        if request.trade_date == date(2020, 1, 2) and should_fail:
            should_fail = False
            raise SyncError("temporary provider failure", provider_error_category="transport")
        return _empty_frame(STOCK_DAILY_DATASET)

    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, fetch)
    first = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 1), date(2020, 1, 3)
    )
    assert first.status == STATUS_FAILED

    second = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 1), date(2020, 1, 3)
    )
    assert second.status == STATUS_SUCCEEDED
    assert calls == [
        (date(2020, 1, 1), 0),
        (date(2020, 1, 2), 0),
        (date(2020, 1, 2), 0),
        (date(2020, 1, 3), 0),
    ]
    with storage.connect(read_only=True) as connection:
        checkpoint = connection.execute(
            f"SELECT last_success_date, last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} "
            "WHERE dataset = 'raw.stock_daily'"
        ).fetchone()
    assert checkpoint == (date(2020, 1, 3), None)


def test_page_checkpoint_resumes_at_last_successful_offset(storage, test_settings) -> None:
    first_page = _daily_frame()
    client = FakeTushareClient({"daily": [first_page, SyncError("page failed")]})
    fetcher = TushareFetcher(client)
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 1, fetcher.fetch_daily)

    first = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )
    assert first.status == STATUS_FAILED
    with storage.connect(read_only=True) as connection:
        checkpoint = connection.execute(
            f"SELECT last_success_date, last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} "
            "WHERE dataset = 'raw.stock_daily'"
        ).fetchone()
    assert checkpoint == (date(2020, 1, 2), "1")

    second = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2020, 1, 2), date(2020, 1, 2)
    )
    assert second.status == STATUS_SUCCEEDED
    assert [params["offset"] for _, params in client.calls] == [0, 1, 1]
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET} "
            "WHERE dataset = 'raw.stock_daily' AND partition_date = '2020-01-02' "
            "ORDER BY observed_at DESC LIMIT 1"
        ).fetchone()
    assert observation == ("rows_observed",)


def test_latest_sync_requests_only_missing_trading_partitions(storage, test_settings) -> None:
    endpoint_names = (
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    )
    client = FakeTushareClient(
        {
            "trade_cal": [_trade_calendar_frame()],
            "stock_basic": [pd.DataFrame(), pd.DataFrame(), pd.DataFrame()],
            **{name: [pd.DataFrame(), pd.DataFrame()] for name in endpoint_names},
        }
    )
    synchronizer = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    )

    first = synchronizer.sync_latest(preflight=False, as_of_date=date(2020, 1, 3))

    assert first.status == STATUS_SUCCEEDED
    assert first.plan.target_date == date(2020, 1, 3)
    assert first.plan.missing_count == 14
    assert [name for name, _ in client.calls] == [
        "trade_cal",
        "stock_basic",
        "stock_basic",
        "stock_basic",
        *[name for name in endpoint_names for _ in range(2)],
    ]

    client.responses["trade_cal"] = [_trade_calendar_frame()]
    client.calls.clear()
    second = synchronizer.sync_latest(preflight=False, as_of_date=date(2020, 1, 3))

    assert second.status == STATUS_SUCCEEDED
    assert second.plan.missing_count == 0
    assert [name for name, _ in client.calls] == ["trade_cal"]


def test_latest_sync_fills_historical_observation_gap_without_repeating_completed_dates(
    storage, test_settings
) -> None:
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, lambda _: _empty_frame(STOCK_DAILY_DATASET))
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, _daily_frame(date(2020, 1, 2)))
    RawSynchronizer(storage, test_settings).sync_date_partitions(
        endpoint,
        (date(2020, 1, 1), date(2020, 1, 3)),
        date(2020, 1, 3),
    )
    history = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(FakeTushareClient({}))
    )

    assert history._missing_dates(STOCK_DAILY_DATASET, (date(2020, 1, 1), date(2020, 1, 3))) == ()
    assert history._missing_dates(
        STOCK_DAILY_DATASET, (date(2020, 1, 1), date(2020, 1, 2), date(2020, 1, 3))
    ) == (date(2020, 1, 2),)


def test_missing_partition_sync_resumes_without_repeating_a_successful_page(
    storage, test_settings
) -> None:
    client = FakeTushareClient({"daily": [_daily_frame(), RuntimeError("page failed")]})
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 1, TushareFetcher(client).fetch_daily)
    first = RawSynchronizer(storage, test_settings).sync_date_partitions(
        endpoint, (date(2020, 1, 2),), date(2020, 1, 2)
    )

    assert first.status == STATUS_FAILED
    client.responses["daily"] = [pd.DataFrame()]
    second = RawSynchronizer(storage, test_settings).sync_date_partitions(
        endpoint, (date(2020, 1, 2),), date(2020, 1, 2)
    )

    assert second.status == STATUS_SUCCEEDED
    assert [params["offset"] for _, params in client.calls] == [0, 1, 1]


def test_sync_all_continues_after_a_failed_endpoint(storage, test_settings) -> None:
    endpoint_names = [
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]
    client = FakeTushareClient(
        {
            "stock_basic": [RuntimeError("provider down")],
            **{name: [pd.DataFrame()] for name in endpoint_names},
        }
    )
    history = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    ).sync_all(date(2020, 1, 2), date(2020, 1, 2), preflight=False)

    assert history.status == STATUS_FAILED
    assert len(history.results) == 8
    assert history.results[0].status == STATUS_FAILED
    assert all(result.status == STATUS_SUCCEEDED for result in history.results[1:])
    assert [name for name, _ in client.calls] == ["stock_basic", *endpoint_names]


def test_raw_endpoint_contract_uses_official_methods_and_limits(test_settings) -> None:
    client = FakeTushareClient({"stk_limit": [pd.DataFrame()], "stk_factor_pro": [pd.DataFrame()]})
    fetcher = TushareFetcher(client)

    fetcher.fetch_limit(DateRequest(date(2020, 1, 2)))
    fetcher.fetch_factor_pro(DateRequest(date(2020, 1, 2)))

    limit_call = client.calls[0]
    factor_call = client.calls[1]
    assert limit_call[0] == "stk_limit"
    assert limit_call[1]["limit"] == 5800
    assert limit_call[1]["limit"] == STOCK_LIMIT_PAGE_SIZE
    assert limit_call[1]["fields"] == get_table_schema(STOCK_LIMIT_DATASET).request_fields
    assert factor_call[0] == "stk_factor_pro"
    assert factor_call[1]["limit"] == STOCK_FACTOR_PRO_PAGE_SIZE
    assert factor_call[1]["fields"] == get_table_schema(STOCK_FACTOR_PRO_DATASET).request_fields
    assert all(name != "limit_list_d" for name, _ in client.calls)

    endpoints = {endpoint.dataset: endpoint for endpoint in build_date_endpoints(fetcher)}
    assert endpoints[STOCK_LIMIT_DATASET].page_size == STOCK_LIMIT_PAGE_SIZE
    assert endpoints[STOCK_LIMIT_DATASET].oversized_page_is_final is True
    assert endpoints[STOCK_FACTOR_PRO_DATASET].page_size == STOCK_FACTOR_PRO_PAGE_SIZE


def test_stock_basic_request_passes_required_list_status(test_settings) -> None:
    client = FakeTushareClient({"stock_basic": [pd.DataFrame()]})

    TushareFetcher(client).fetch_stock_basic(
        StockBasicRequest(test_settings.final_backfill_date, "D", 7, 11)
    )

    name, params = client.calls[0]
    assert name == "stock_basic"
    assert params["list_status"] == "D"
    assert params["offset"] == 7
    assert params["limit"] == 11
    assert params["fields"] == get_table_schema(STOCK_BASIC_DATASET).request_fields


def test_preflight_checks_all_interfaces_without_writing(storage, test_settings) -> None:
    endpoint_names = [
        "stock_basic",
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]
    client = FakeTushareClient({name: [pd.DataFrame()] for name in endpoint_names})
    events = []
    synchronizer = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    )

    results = synchronizer.preflight(date(2020, 1, 1), date(2020, 1, 3), callback=events.append)

    assert [name for name, _ in client.calls] == ["stock_basic"] * 3 + endpoint_names[1:]
    assert [params["list_status"] for name, params in client.calls if name == "stock_basic"] == [
        "L",
        "D",
        "P",
    ]
    assert [result.status for result in results] == ["passed"] * 8
    assert events == list(results)
    with storage.connect(read_only=True) as connection:
        counts = connection.execute(
            "SELECT "
            f"(SELECT COUNT(*) FROM {SYNC_RUN_DATASET}), "
            f"(SELECT COUNT(*) FROM {SYNC_CHECKPOINT_DATASET}), "
            f"(SELECT COUNT(*) FROM {DATASET_PARTITION_OBSERVATION_DATASET})"
        ).fetchone()
    assert counts == (0, 0, 0)


def test_preflight_reports_all_failures_and_blocks_history_sync(storage, test_settings) -> None:
    endpoint_names = [
        "stock_basic",
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]
    responses = {name: [pd.DataFrame()] for name in endpoint_names}
    responses["stk_limit"] = [RuntimeError("provider response failed")]
    client = FakeTushareClient(responses)
    synchronizer = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    )

    with pytest.raises(RawPreflightError) as error:
        synchronizer.sync_all(date(2020, 1, 1), date(2020, 1, 3))

    assert error.value.failed_datasets == (STOCK_LIMIT_DATASET,)
    assert [name for name, _ in client.calls] == ["stock_basic"] * 3 + endpoint_names[1:]
    with storage.connect(read_only=True) as connection:
        count = connection.execute(f"SELECT COUNT(*) FROM {SYNC_RUN_DATASET}").fetchone()
    assert count == (0,)


def test_preflight_uses_checkpoint_cursor_only_when_resuming(storage, test_settings) -> None:
    with storage.connect() as connection, transaction(connection):
        connection.execute(
            f"INSERT INTO {SYNC_CHECKPOINT_DATASET} "
            "(dataset, scope, last_success_date, last_success_cursor, last_run_id) "
            "VALUES (?, ?, ?, ?, ?)",
            [STOCK_DAILY_DATASET, SCOPE_ALL, date(2020, 1, 2), "7", "seed"],
        )
    endpoint_names = [
        "stock_basic",
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]
    client = FakeTushareClient({name: [pd.DataFrame(), pd.DataFrame()] for name in endpoint_names})
    synchronizer = RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(client)
    )

    synchronizer.preflight(date(2020, 1, 1), date(2020, 1, 3))
    synchronizer.preflight(date(2020, 1, 1), date(2020, 1, 3), resume=False)

    daily_calls = [params for name, params in client.calls if name == "daily"]
    assert daily_calls[0]["trade_date"] == "20200102"
    assert daily_calls[0]["offset"] == 7
    assert daily_calls[1]["trade_date"] == "20200101"
    assert daily_calls[1]["offset"] == 0


def test_progress_starts_immediately_and_updates_each_partition(storage, test_settings) -> None:
    events = []
    endpoint = DateEndpoint(
        STOCK_DAILY_DATASET,
        2,
        lambda _: pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names),
    )

    result = RawSynchronizer(storage, test_settings, events.append).sync_date_endpoint(
        endpoint, date(2020, 1, 1), date(2020, 1, 3)
    )

    assert result.status == STATUS_SUCCEEDED
    assert [(event.partitions_completed, event.partitions_total) for event in events] == [
        (0, 3),
        (1, 3),
        (2, 3),
        (3, 3),
    ]


def test_tqdm_progress_reports_multiple_datasets_and_closes_partial_bars() -> None:
    stream = StringIO()
    reporter = _TqdmProgressReporter(stream)

    reporter(
        SyncProgress(
            "raw.stock_daily",
            date(2020, 1, 1),
            "rows_observed",
            1,
            2,
            10,
            2,
            8,
            date(2020, 1, 1),
            None,
        )
    )
    reporter(
        SyncProgress(
            "raw.stock_daily",
            date(2020, 1, 2),
            "rows_observed",
            2,
            2,
            20,
            4,
            16,
            date(2020, 1, 2),
            None,
        )
    )
    reporter(
        SyncProgress(
            "raw.stock_basic",
            date(2020, 1, 2),
            "empty_confirmed",
            1,
            1,
            0,
            0,
            0,
            date(2020, 1, 2),
            None,
        )
    )
    reporter(
        SyncProgress(
            "raw.stock_limit",
            date(2020, 1, 2),
            "failed",
            1,
            2,
            100,
            10,
            90,
            date(2020, 1, 2),
            "1",
        )
    )
    reporter.close()

    output = stream.getvalue()
    assert "raw.stock_daily" in output
    assert "raw.stock_basic" in output
    assert "rows=16" in output
    assert "checkpoint=2020-01-02:-" in output
    assert reporter._bars == {}
    assert reporter._completed == {}


def test_tqdm_progress_uses_cumulative_deltas_and_closes_empty_or_failed_bars() -> None:
    class FakeBar:
        def __init__(self, **options: object) -> None:
            self.options = options
            self.updates: list[int] = []
            self.postfixes: list[dict[str, object]] = []
            self.closed = False

        def update(self, count: int = 1) -> None:
            self.updates.append(count)

        def set_postfix(self, **values: object) -> None:
            self.postfixes.append(values)

        def close(self) -> None:
            self.closed = True

    bars: list[FakeBar] = []

    def make_bar(**options: object) -> FakeBar:
        bar = FakeBar(**options)
        bars.append(bar)
        return bar

    with patch("mystery_quant.cli.data_workflows.tqdm", side_effect=make_bar):
        reporter = _TqdmProgressReporter()
        reporter(
            SyncProgress(
                "raw.stock_daily",
                date(2020, 1, 1),
                "rows_observed",
                1,
                2,
                10,
                2,
                8,
                date(2020, 1, 1),
                None,
            )
        )
        reporter(
            SyncProgress(
                "raw.stock_daily",
                date(2020, 1, 2),
                "rows_observed",
                2,
                2,
                20,
                4,
                16,
                date(2020, 1, 2),
                None,
            )
        )
        reporter(
            SyncProgress(
                "raw.stock_basic",
                date(2020, 1, 2),
                "empty_confirmed",
                1,
                1,
                0,
                0,
                0,
                date(2020, 1, 2),
                None,
            )
        )
        reporter(
            SyncProgress(
                "raw.stock_limit",
                date(2020, 1, 2),
                "failed",
                1,
                2,
                100,
                10,
                90,
                date(2020, 1, 2),
                "1",
            )
        )
        reporter.close()

    assert [bar.updates for bar in bars] == [[1, 1], [1], [1]]
    assert bars[0].options["ascii"] is True
    assert bars[0].options["dynamic_ncols"] is True
    assert bars[0].postfixes[-1] == {
        "rows": 16,
        "filtered": 4,
        "date": "2020-01-02",
        "checkpoint": "2020-01-02:-",
    }
    assert all(bar.closed for bar in bars)


@pytest.mark.parametrize(
    ("history_status", "expected_exit_code"),
    [(STATUS_SUCCEEDED, 0), (STATUS_FAILED, 1)],
)
def test_sync_daily_all_cli_preserves_status_and_closes_progress(
    test_settings, history_status: str, expected_exit_code: int
) -> None:
    class FakeReporter:
        instances: ClassVar[list[FakeReporter]] = []

        def __init__(self) -> None:
            self.closed = False
            self.instances.append(self)

        def __call__(self, _: SyncProgress) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class FakeSynchronizer:
        def sync_latest(
            self,
            *,
            resume: bool = True,
            preflight: bool = True,
            preflight_callback: object = None,
            plan_callback: object = None,
        ) -> RawLatestResult:
            assert resume is True
            assert preflight is True
            assert preflight_callback is not None
            assert callable(plan_callback)
            plan = RawLatestPlan(date(2020, 1, 1), ())
            plan_callback(plan)
            return RawLatestResult(history_status, plan, ())

    with (
        patch("mystery_quant.cli.data_workflows.get_settings", return_value=test_settings),
        patch("mystery_quant.cli.data_workflows._TqdmProgressReporter", FakeReporter),
        patch(
            "mystery_quant.cli.data_workflows.RawHistorySynchronizer.from_settings",
            return_value=FakeSynchronizer(),
        ),
    ):
        result = CliRunner().invoke(app, ["data", "sync-daily-all"])

    assert result.exit_code == expected_exit_code
    assert FakeReporter.instances[0].closed is True


def test_rebuild_raw_cli_closes_progress_on_exception(test_settings) -> None:
    class FakeReporter:
        instances: ClassVar[list[FakeReporter]] = []

        def __init__(self) -> None:
            self.closed = False
            self.instances.append(self)

        def __call__(self, _: SyncProgress) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class FailingRebuilder:
        def __init__(self, _: object) -> None:
            pass

        def rebuild(self, *args: object, **kwargs: object) -> RawRebuildResult:
            raise RawRebuildError("synthetic rebuild failure")

    with (
        patch("mystery_quant.cli.data_workflows.get_settings", return_value=test_settings),
        patch("mystery_quant.cli.data_workflows._TqdmProgressReporter", FakeReporter),
        patch("mystery_quant.cli.data_workflows.RawDatabaseRebuilder", FailingRebuilder),
    ):
        result = CliRunner().invoke(
            app,
            [
                "data",
                "rebuild-raw",
                "--start-date",
                "20200101",
                "--end-date",
                "20200101",
                "--validate-only",
            ],
        )

    assert result.exit_code == 1
    assert FakeReporter.instances[0].closed is True


def test_rebuild_raw_cli_reports_resume_path(test_settings, tmp_path: Path) -> None:
    resume_path = tmp_path / ".market.duckdb.raw-rebuild-resume.tmp"

    class FailingRebuilder:
        def __init__(self, _: object) -> None:
            pass

        def rebuild(self, *args: object, **kwargs: object) -> RawRebuildResult:
            raise RawRebuildError("history failed", resume_path=resume_path)

    with (
        patch("mystery_quant.cli.data_workflows.get_settings", return_value=test_settings),
        patch("mystery_quant.cli.data_workflows.RawDatabaseRebuilder", FailingRebuilder),
    ):
        result = CliRunner().invoke(
            app,
            [
                "data",
                "rebuild-raw",
                "--start-date",
                "20200101",
                "--end-date",
                "20200101",
                "--validate-only",
            ],
        )

    assert result.exit_code == 1
    assert f"resume_path={resume_path}" in result.stderr


def test_readiness_failure_is_cleared_by_a_later_success(storage, test_settings) -> None:
    invalid = _duplicate_daily_frame()
    client = FakeTushareClient({"daily": [invalid, _daily_frame()]})
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily)
    synchronizer = RawSynchronizer(storage, test_settings)

    first = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert first.status == STATUS_FAILED
    assert ReadinessChecker(storage).check().ready is False

    second = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert second.status == STATUS_SUCCEEDED
    report = ReadinessChecker(storage).check()
    assert report.ready is True
    assert report.failed_runs == 0


def test_readiness_blocks_when_the_latest_run_fails(storage, test_settings) -> None:
    invalid = _duplicate_daily_frame()
    client = FakeTushareClient({"daily": [invalid, _daily_frame(), invalid]})
    endpoint = DateEndpoint(
        STOCK_DAILY_DATASET, 2, TushareFetcher(client).fetch_daily, short_page_is_final=True
    )
    synchronizer = RawSynchronizer(storage, test_settings)

    first = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    second = synchronizer.sync_date_endpoint(endpoint, date(2020, 1, 2), date(2020, 1, 2))
    assert first.status == STATUS_FAILED
    assert second.status == STATUS_SUCCEEDED
    assert (
        synchronizer.sync_date_endpoint(
            endpoint, date(2020, 1, 2), date(2020, 1, 2), resume=False
        ).status
        == STATUS_FAILED
    )

    report = ReadinessChecker(storage).check()
    assert report.ready is False
    assert report.failed_runs == 1


def test_provider_interval_applies_to_retry_and_success(storage, test_settings) -> None:
    settings = test_settings.model_copy(update={"max_retries": 1, "request_interval_seconds": 0.25})
    attempts = 0

    def fetch(_: DateRequest) -> pd.DataFrame:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SyncError("retry me", provider_error_category="transport")
        return _empty_frame(STOCK_DAILY_DATASET)

    with patch("mystery_quant.data.pagination.sleep") as mocked_sleep:
        result = RawSynchronizer(storage, settings).sync_date_endpoint(
            DateEndpoint(STOCK_DAILY_DATASET, 2, fetch), date(2020, 1, 2), date(2020, 1, 2)
        )
    assert result.status == STATUS_SUCCEEDED
    assert mocked_sleep.call_args_list == [call(0.25), call(0.25)]


def test_factor_pro_interval_respects_official_minimum(storage, test_settings) -> None:
    def fetch(_: DateRequest) -> pd.DataFrame:
        return pd.DataFrame(columns=get_table_schema(STOCK_FACTOR_PRO_DATASET).column_names)

    with patch("mystery_quant.data.pagination.sleep") as mocked_sleep:
        result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
            DateEndpoint(STOCK_FACTOR_PRO_DATASET, 2, fetch),
            date(2020, 1, 2),
            date(2020, 1, 2),
        )
    assert result.status == STATUS_SUCCEEDED
    assert mocked_sleep.call_args_list == [call(2.0)]


def test_vendor_truncated_page_is_a_pagination_failure(storage, test_settings) -> None:
    page = _daily_frame()
    offsets: list[int] = []

    def fetch(request: DateRequest) -> pd.DataFrame:
        offsets.append(request.offset)
        return page

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(STOCK_DAILY_DATASET, 2, fetch, short_page_is_final=False),
        date(2020, 1, 2),
        date(2020, 1, 2),
    )

    assert result.status == STATUS_FAILED
    assert result.error_type == "pagination_failure"
    assert offsets == [0, 1]
    assert result.rows_written == 1


def test_dead_lock_is_removed_but_live_lock_is_protected(tmp_path: Path) -> None:
    dead_path = tmp_path / "dead.lock"
    dead_path.write_text("pid=2147483647 owner=" + "a" * 32 + "\n", encoding="ascii")
    dead_lock = SingleWriterLock(dead_path)
    with patch("mystery_quant.data.lock._process_is_alive", return_value=False):
        dead_lock.acquire()
    dead_lock.release()
    assert not dead_path.exists()

    live_path = tmp_path / "live.lock"
    live_path.write_text(f"pid={os.getpid()} owner={'b' * 32}\n", encoding="ascii")
    with pytest.raises(LockError, match="already held"):
        SingleWriterLock(live_path).acquire()
    assert live_path.exists()


def test_storage_releases_lock_when_connection_close_fails(storage) -> None:
    class CloseFailConnection:
        def execute(self, _: str) -> None:
            return None

        def close(self) -> None:
            raise RuntimeError("close failed")

    class CloseFailDuckDB:
        def connect(self, _: str, *, read_only: bool) -> CloseFailConnection:
            return CloseFailConnection()

    lock_path = storage.db_path.with_name(storage.db_path.name + ".write.lock")
    replacement = patch("mystery_quant.data.storage.load_duckdb", return_value=CloseFailDuckDB())
    with replacement, pytest.raises(DataError, match="could not be closed"), storage.connect():
        pass
    assert not lock_path.exists()


def test_storage_releases_lock_after_operation_failure(storage) -> None:
    lock_path = storage.db_path.with_name(storage.db_path.name + ".write.lock")
    with pytest.raises(RuntimeError, match="expected test failure"), storage.connect():
        raise RuntimeError("expected test failure")
    assert not lock_path.exists()


def test_registry_drives_supplier_fields_for_all_raw_datasets() -> None:
    for dataset in RAW_DATASETS:
        schema = TABLE_SCHEMAS[dataset]
        assert tuple(schema.request_fields.split(",")) == schema.source_columns
        table_fields = tuple(name for name in schema.column_names if name != "snapshot_date")
        assert schema.source_columns == table_fields


def test_initialize_rejects_wrong_registered_schema(test_settings) -> None:
    storage = DuckDBStorage.from_settings(test_settings)
    with storage.connect() as connection:
        connection.execute('CREATE SCHEMA "raw"')
        connection.execute(
            'CREATE TABLE "raw"."stock_daily" '
            '("ts_code" VARCHAR, "trade_date" DATE, PRIMARY KEY ("ts_code", "trade_date"))'
        )
    with pytest.raises(DataError, match="columns do not match"):
        storage.initialize()


def test_backup_restore_removes_target_wal_and_preserves_checksum(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    backup = backup_service.create_backup()
    original_digest = hashlib.sha256(storage.db_path.read_bytes()).hexdigest()
    database_wal_path(storage.db_path).write_bytes(b"stale wal")

    restored = backup_service.restore(backup.path)
    assert restored.sha256 == backup.sha256
    assert not database_wal_path(storage.db_path).exists()
    assert hashlib.sha256(storage.db_path.read_bytes()).hexdigest() == original_digest
    assert backup_service.verify_backup(backup.path) == backup.sha256


def test_backup_prunes_daily_and_monthly_artifacts(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    for offset in range(8):
        backup_service.create_backup(
            kind="daily",
            created_at=datetime(2026, 1, 1) + timedelta(days=offset),
        )
    for offset in range(4):
        backup_service.create_backup(
            kind="monthly",
            created_at=datetime(2026, 1, 1) + timedelta(days=offset),
        )

    old_backup = backup_service.create_backup(
        kind="daily",
        created_at=datetime(2025, 1, 1),
    )

    assert len(list(test_settings.backup_dir.glob("daily-*"))) == 7
    assert len(list(test_settings.backup_dir.glob("monthly-*"))) == 3
    assert old_backup.path.is_dir()


def test_restore_failure_does_not_replace_active_database(storage, test_settings) -> None:
    backup_service = DuckDBBackupService(
        storage.db_path,
        test_settings.backup_dir,
        timezone=test_settings.timezone,
    )
    backup = backup_service.create_backup()
    original_digest = hashlib.sha256(storage.db_path.read_bytes()).hexdigest()
    manifest_path = backup.manifest_path
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BackupError):
        backup_service.restore(backup.path)
    assert hashlib.sha256(storage.db_path.read_bytes()).hexdigest() == original_digest


def test_failed_database_replace_restores_active_wal(
    storage, tmp_path: Path, test_settings
) -> None:
    source_path = tmp_path / "replacement.duckdb"
    source_path.write_bytes(storage.db_path.read_bytes())
    wal_path = database_wal_path(storage.db_path)
    wal_path.write_bytes(b"active wal")
    original_replace = os.replace
    calls = 0

    def fail_swap(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("swap failed")
        original_replace(source, target)

    with (
        patch("mystery_quant.data.storage.os.replace", side_effect=fail_swap),
        pytest.raises(DataError, match="database replacement failed"),
    ):
        replace_database_file(source_path, storage.db_path, timezone=test_settings.timezone)
    assert wal_path.read_bytes() == b"active wal"
    assert source_path.exists()


def test_validate_only_rebuild_keeps_activity_database(test_settings) -> None:
    client = FakeTushareClient({})
    fetcher = TushareFetcher(client)
    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1), date(2020, 1, 1), fetcher=fetcher, install=False
    )
    assert result.installed is False
    assert result.database_path.is_file()
    assert not test_settings.db_path.exists()
    DuckDBStorage(result.database_path, timezone=test_settings.timezone).validate_schema()
    assert not database_wal_path(result.database_path).exists()


def test_rebuild_reuses_completed_activity_without_historical_requests(test_settings) -> None:
    storage = DuckDBStorage.from_settings(test_settings)
    seed_client = FakeTushareClient({})
    RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(seed_client)
    ).sync_all(date(2020, 1, 1), date(2020, 1, 3), preflight=False)

    client = FakeTushareClient({})
    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1),
        date(2020, 1, 3),
        fetcher=TushareFetcher(client),
        install=False,
    )

    assert result.installed is False
    assert [name for name, _ in client.calls] == [
        "stock_basic",
        "stock_basic",
        "stock_basic",
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    ]


def test_rebuild_refreshes_only_completed_stock_basic_snapshot(test_settings) -> None:
    storage = DuckDBStorage.from_settings(test_settings)
    RawHistorySynchronizer(
        RawSynchronizer(storage, test_settings), TushareFetcher(FakeTushareClient({}))
    ).sync_all(date(2020, 1, 1), date(2020, 1, 3), preflight=False)
    client = FakeTushareClient({})

    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1),
        date(2020, 1, 3),
        fetcher=TushareFetcher(client),
        install=False,
        preflight=False,
        refresh_stock_basic=True,
    )

    assert result.installed is False
    assert [name for name, _ in client.calls] == ["stock_basic"] * 3
    assert [params["list_status"] for _, params in client.calls] == ["L", "D", "P"]


def test_rebuild_does_not_treat_narrow_activity_range_as_full_resume(
    storage, test_settings
) -> None:
    RawSynchronizer(storage, test_settings).sync_date_endpoint(
        DateEndpoint(
            STOCK_DAILY_DATASET,
            2,
            lambda _: pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names),
        ),
        date(2020, 1, 2),
        date(2020, 1, 2),
        resume=False,
    )

    with pytest.raises(RawRebuildError, match="activity database range is incompatible"):
        RawDatabaseRebuilder(test_settings).rebuild(
            date(2020, 1, 1),
            date(2020, 1, 3),
            fetcher=TushareFetcher(FakeTushareClient({})),
            install=False,
        )

    assert list_rebuild_artifacts(test_settings.db_path) == ()


def test_rebuild_rejects_activity_without_complete_run_coverage(storage, test_settings) -> None:
    with pytest.raises(RawRebuildError, match="activity database range is incompatible"):
        RawDatabaseRebuilder(test_settings).rebuild(
            date(2020, 1, 1),
            date(2020, 1, 3),
            fetcher=TushareFetcher(FakeTushareClient({})),
            preflight=False,
            install=False,
        )

    assert list_rebuild_artifacts(test_settings.db_path) == ()


def test_resume_path_must_cover_requested_range(test_settings) -> None:
    resume_path = test_settings.db_path.with_name(".market.duckdb.raw-rebuild-two-day.tmp")
    resume_storage = DuckDBStorage(resume_path, timezone=test_settings.timezone)
    resume_storage.initialize()
    RawSynchronizer(resume_storage, test_settings).sync_date_endpoint(
        DateEndpoint(
            STOCK_DAILY_DATASET,
            2,
            lambda _: pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names),
        ),
        date(2020, 1, 2),
        date(2020, 1, 2),
        resume=False,
    )

    with pytest.raises(RawRebuildError, match="range is incompatible"):
        RawDatabaseRebuilder(test_settings).rebuild(
            date(2020, 1, 1),
            date(2020, 1, 3),
            resume_path=resume_path,
            fetcher=TushareFetcher(FakeTushareClient({})),
            preflight=False,
            install=False,
        )
    assert resume_path.exists()


def test_rebuild_installs_when_activity_database_is_missing(test_settings) -> None:
    result = RawDatabaseRebuilder(test_settings).rebuild(
        date(2020, 1, 1), date(2020, 1, 1), fetcher=TushareFetcher(FakeTushareClient({}))
    )
    assert result.installed is True
    assert result.database_path == test_settings.db_path
    DuckDBStorage(result.database_path, timezone=test_settings.timezone).validate_schema()
    assert not database_wal_path(result.database_path).exists()


def test_failed_rebuild_does_not_replace_activity_database(storage, test_settings) -> None:
    with storage.connect() as connection, transaction(connection):
        storage.upsert_frame(connection, STOCK_DAILY_DATASET, _daily_frame())
    client = FakeTushareClient({"daily": [_duplicate_daily_frame()]})

    with pytest.raises(RawRebuildError):
        RawDatabaseRebuilder(test_settings).rebuild(
            date(2020, 1, 1),
            date(2020, 1, 1),
            fetcher=TushareFetcher(client),
            preflight=False,
        )
    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            f"SELECT COUNT(*) FROM {STOCK_DAILY_DATASET} WHERE ts_code = '600000.SH'"
        ).fetchone()
    assert row == (1,)


def test_failed_rebuild_preserves_and_resumes_auto_artifact(test_settings) -> None:
    invalid = _duplicate_daily_frame()
    failing_fetcher = TushareFetcher(FakeTushareClient({"daily": [invalid]}))
    rebuilder = RawDatabaseRebuilder(test_settings)

    with pytest.raises(RawRebuildError) as error:
        rebuilder.rebuild(
            date(2020, 1, 1),
            date(2020, 1, 1),
            fetcher=failing_fetcher,
            preflight=False,
        )

    resume_path = error.value.resume_path
    assert resume_path is not None
    assert resume_path.exists()
    assert not database_wal_path(resume_path).exists()
    assert not resume_path.with_name(resume_path.name + ".write.lock").exists()
    DuckDBStorage(resume_path, timezone=test_settings.timezone).validate_schema()

    result = rebuilder.rebuild(
        date(2020, 1, 1),
        date(2020, 1, 1),
        fetcher=TushareFetcher(FakeTushareClient({})),
        resume_path=resume_path,
        preflight=False,
        install=False,
    )
    assert result.database_path == resume_path
    assert result.installed is False
    assert resume_path.exists()


def test_failed_rebuild_resume_does_not_repeat_successful_page(test_settings) -> None:
    first_page = _daily_frame()
    initial_client = FakeTushareClient(
        {
            "daily": [first_page, RuntimeError("page failed")],
        }
    )
    rebuilder = RawDatabaseRebuilder(test_settings)

    with pytest.raises(RawRebuildError) as error:
        rebuilder.rebuild(
            date(2020, 1, 2),
            date(2020, 1, 2),
            fetcher=TushareFetcher(initial_client),
            preflight=False,
        )

    resume_path = error.value.resume_path
    assert resume_path is not None
    with DuckDBStorage(resume_path, timezone=test_settings.timezone).connect(
        read_only=True
    ) as connection:
        stored = connection.execute(f"SELECT COUNT(*) FROM {STOCK_DAILY_DATASET}").fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date, last_success_cursor FROM {SYNC_CHECKPOINT_DATASET} "
            "WHERE dataset = ?",
            [STOCK_DAILY_DATASET],
        ).fetchone()
    assert stored == (1,)
    assert checkpoint == (date(2020, 1, 2), "1")

    resume_client = FakeTushareClient({"daily": [pd.DataFrame()]})
    result = rebuilder.rebuild(
        date(2020, 1, 2),
        date(2020, 1, 2),
        fetcher=TushareFetcher(resume_client),
        resume_path=resume_path,
        preflight=False,
        install=False,
    )

    assert result.history.status == STATUS_SUCCEEDED
    assert [(name, params["offset"]) for name, params in resume_client.calls] == [("daily", 1)]
    with DuckDBStorage(resume_path, timezone=test_settings.timezone).connect(
        read_only=True
    ) as connection:
        stored = connection.execute(f"SELECT COUNT(*) FROM {STOCK_DAILY_DATASET}").fetchone()
    assert stored == (1,)


def test_storage_commands_use_dotenv_settings(test_settings) -> None:
    class FakeBackupResult:
        def __init__(self, path: Path) -> None:
            self.path = path
            self.sha256 = "a" * 64

    class FakeRestoreResult:
        sha256 = "b" * 64

    class FakeBackupService:
        instances: ClassVar[list[tuple[Path, Path, str]]] = []

        def __init__(self, database_path: Path, backup_dir: Path, *, timezone: str) -> None:
            self.instances.append((database_path, backup_dir, timezone))

        def create_backup(self, *, kind: str) -> FakeBackupResult:
            assert kind == "daily"
            return FakeBackupResult(test_settings.backup_dir / "daily-test")

        def restore(self, backup_path: Path) -> FakeRestoreResult:
            assert backup_path == test_settings.backup_dir / "daily-test"
            return FakeRestoreResult()

    with (
        patch("mystery_quant.cli.data_workflows.get_settings", return_value=test_settings),
        patch("mystery_quant.cli.data_workflows.DuckDBBackupService", FakeBackupService),
    ):
        backup_result = CliRunner().invoke(app, ["data", "backup"])
        restore_result = CliRunner().invoke(
            app,
            ["data", "restore", "--backup-path", str(test_settings.backup_dir / "daily-test")],
        )

    assert backup_result.exit_code == 0, backup_result.stdout
    assert restore_result.exit_code == 0, restore_result.stdout
    assert FakeBackupService.instances == [
        (test_settings.db_path, test_settings.backup_dir, test_settings.timezone),
        (test_settings.db_path, test_settings.backup_dir, test_settings.timezone),
    ]


def test_readiness_command_uses_dotenv_database_path(test_settings) -> None:
    with patch("mystery_quant.cli.data_workflows.get_settings", return_value=test_settings):
        result = CliRunner().invoke(app, ["data", "check-readiness"])

    assert result.exit_code == 0, result.stdout
    assert "readiness_check name=database status=warning" in result.stdout


def test_rebuild_artifact_inventory_is_read_only(test_settings) -> None:
    staging_path = test_settings.db_path.with_name(".market.duckdb.raw-rebuild-interrupted.tmp")
    wal_path = staging_path.with_name(staging_path.name + ".wal")
    staging_path.write_bytes(b"partial rebuild")
    wal_path.write_bytes(b"partial wal")
    try:
        assert list_rebuild_artifacts(test_settings.db_path) == (staging_path, wal_path)
        assert staging_path.exists()
        assert wal_path.exists()
    finally:
        staging_path.unlink(missing_ok=True)
        wal_path.unlink(missing_ok=True)


def test_cli_registers_raw_only_commands() -> None:
    runner = CliRunner()
    for command in (
        "sync-daily-all",
        "check-readiness",
        "backup",
        "restore",
        "rebuild-raw",
        "govern-stock-universe",
    ):
        result = runner.invoke(app, ["data", command, "--help"])
        assert result.exit_code == 0, result.stdout
    rebuild_help = runner.invoke(app, ["data", "rebuild-raw", "--help"])
    assert "--validate-only" in rebuild_help.stdout
    assert "--resume-path" in rebuild_help.stdout
    assert "--preflight" in rebuild_help.stdout
    assert "--reuse-existing" in rebuild_help.stdout
    assert "--refresh-stock-basic" in rebuild_help.stdout
    govern_help = runner.invoke(app, ["data", "govern-stock-universe", "--help"])
    assert "--validate-only" in govern_help.stdout
