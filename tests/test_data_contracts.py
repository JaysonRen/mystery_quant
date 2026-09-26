"""Offline protection tests for the raw data boundaries."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import mystery_quant.data.pagination as pagination
from mystery_quant.config import Settings
from mystery_quant.constants import (
    DATASET_PARTITION_OBSERVATION_DATASET,
    OBSERVATION_EMPTY_CONFIRMED,
    RAW_DATASETS,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_LIMIT_PAGE_SIZE,
    SYNC_CHECKPOINT_DATASET,
    SYNC_RUN_DATASET,
)
from mystery_quant.data.exceptions import DataError, SyncError
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.pagination import DateEndpoint
from mystery_quant.data.raw_sync import RawSynchronizer
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import filter_target_stock_rows
from mystery_quant.data.storage import DuckDBStorage, transaction
from mystery_quant.data.sync_audit import SyncRunAudit, SyncRunStats
from mystery_quant.platform_workflow import (
    DailyPlatformWorkflow,
    PlatformRunResult,
    PlatformWorkflowError,
)


def _platform_dependencies() -> dict[str, object]:
    return {
        "dataset_workflow": SimpleNamespace(
            build=lambda **kwargs: SimpleNamespace(mode="incremental")
        ),
        "trainer": SimpleNamespace(
            train=lambda **kwargs: SimpleNamespace(
                mode="skipped_unchanged",
                run_id="model-run",
                validation={"model": {"trading_days": 60}},
            )
        ),
        "predictor": SimpleNamespace(
            predict=lambda: SimpleNamespace(
                mode="predicted",
                run_id="model-run",
                candidates=50,
            )
        ),
        "show_progress": False,
    }


class FakeProvider:
    """Return a configured frame while recording the supplier request."""

    def __init__(self, responses: Mapping[str, Sequence[pd.DataFrame]]) -> None:
        self.responses = {name: list(frames) for name, frames in responses.items()}
        self.calls: list[tuple[str, dict[str, object]]] = []

    def daily(self, **params: object) -> pd.DataFrame:
        return self._next("daily", params)

    def stk_limit(self, **params: object) -> pd.DataFrame:
        return self._next("stk_limit", params)

    def _next(self, name: str, params: dict[str, object]) -> pd.DataFrame:
        self.calls.append((name, params))
        queue = self.responses.setdefault(name, [])
        if not queue:
            return pd.DataFrame()
        return queue.pop(0).copy()


_RAW_METHODS = frozenset(
    {
        "stock_basic",
        "daily",
        "daily_basic",
        "adj_factor",
        "stock_st",
        "suspend_d",
        "stk_limit",
        "stk_factor_pro",
    }
)


class EmptyPlatformProvider:
    """Return explicit empty raw responses and a fixed SSE calendar."""

    def __init__(self, open_dates: tuple[date, ...]) -> None:
        self.open_dates = open_dates
        self.calls: list[tuple[str, dict[str, object]]] = []

    def trade_cal(self, **params: object) -> pd.DataFrame:
        self.calls.append(("trade_cal", params))
        return pd.DataFrame(
            {
                "cal_date": [value.strftime("%Y%m%d") for value in self.open_dates],
                "is_open": [1] * len(self.open_dates),
            }
        )

    def __getattr__(self, name: str) -> Callable[..., pd.DataFrame]:
        if name not in _RAW_METHODS:
            raise AttributeError(name)

        def fetch(**params: object) -> pd.DataFrame:
            self.calls.append((name, params))
            return pd.DataFrame()

        return fetch


class FailingCalendarProvider(EmptyPlatformProvider):
    """Fail before platform initialization can create a database."""

    def trade_cal(self, **params: object) -> pd.DataFrame:
        self.calls.append(("trade_cal", params))
        raise RuntimeError("provider unavailable")


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """Build settings that cannot read the project dotenv or active database."""
    return Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        backup_dir=tmp_path / "backups",
        initial_backfill_date=date(2024, 1, 1),
        final_backfill_date=date(2024, 1, 3),
        max_retries=0,
        request_interval_seconds=0,
        backoff_base_seconds=0,
        backoff_max_seconds=0,
    )


@pytest.fixture
def storage(test_settings: Settings) -> DuckDBStorage:
    """Create an isolated raw-only DuckDB database."""
    result = DuckDBStorage.from_settings(test_settings)
    result.initialize()
    return result


def _daily_frame(*, close: object = 10.0) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    return pd.DataFrame(
        [
            [
                "600001.SH",
                date(2024, 1, 2),
                10.0,
                11.0,
                9.0,
                close,
                9.5,
                0.5,
                5.26,
                100.0,
                1_000.0,
            ]
        ],
        columns=list(schema.column_names),
    )


def test_schema_registry_is_the_raw_field_source() -> None:
    for dataset in RAW_DATASETS:
        schema = get_table_schema(dataset)

        assert schema.dataset == dataset
        assert schema.request_fields == ",".join(schema.source_columns)
        assert set(schema.key_columns).issubset(schema.column_names)
        assert set(schema.source_columns).issubset(schema.column_names)


def test_fetcher_normalizes_dates_numbers_and_missing_fields() -> None:
    source = pd.DataFrame(
        {
            "ts_code": [" 600001.SH "],
            "trade_date": ["20240102"],
            "close": ["10.5"],
        }
    )
    provider = FakeProvider({"daily": [source]})
    result = TushareFetcher(provider).fetch_daily(DateRequest(date(2024, 1, 2), offset=7, limit=19))

    assert tuple(result.columns) == get_table_schema(STOCK_DAILY_DATASET).column_names
    assert result.loc[0, "ts_code"] == "600001.SH"
    assert result.loc[0, "trade_date"] == date(2024, 1, 2)
    assert result.loc[0, "close"] == pytest.approx(10.5)
    assert pd.isna(result.loc[0, "open"])
    assert provider.calls[0][1]["fields"] == get_table_schema(STOCK_DAILY_DATASET).request_fields
    assert provider.calls[0][1]["offset"] == 7
    assert provider.calls[0][1]["limit"] == 19


def test_fetcher_keeps_official_limit_endpoint_and_page_size() -> None:
    provider = FakeProvider({"stk_limit": [pd.DataFrame()]})
    TushareFetcher(provider).fetch_limit(DateRequest(date(2024, 1, 2)))

    name, params = provider.calls[0]
    assert name == "stk_limit"
    assert params["limit"] == STOCK_LIMIT_PAGE_SIZE
    assert params["fields"] == get_table_schema(STOCK_LIMIT_DATASET).request_fields


def test_stock_universe_keeps_target_codes_without_using_security_status() -> None:
    source = pd.DataFrame(
        {
            "ts_code": [
                "600001.SH",
                "688001.SH",
                "000001.SZ",
                "300001.SZ",
                "430001.BJ",
                "830001.BJ",
            ],
            "name": ["ST sample", "Paused sample", "Main", "Growth", "BSE", "BSE"],
        }
    )

    result = filter_target_stock_rows(source)

    assert tuple(result.frame["ts_code"]) == (
        "600001.SH",
        "688001.SH",
        "000001.SZ",
        "300001.SZ",
    )
    assert result.rows_filtered == 2


def test_storage_null_upsert_overwrites_previous_value(storage: DuckDBStorage) -> None:
    first = _daily_frame()
    second = _daily_frame(close=None)
    with storage.connect() as connection:
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, first)
        with transaction(connection):
            storage.upsert_frame(connection, STOCK_DAILY_DATASET, second)

    result = DuckDBRepository(storage).get_raw(
        STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert len(result) == 1
    assert pd.isna(result.loc[0, "close"])


def test_empty_response_is_successful_and_advances_checkpoint(
    storage: DuckDBStorage, test_settings: Settings
) -> None:
    empty = pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names)
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, lambda _: empty)

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert result.status == STATUS_SUCCEEDED
    with storage.connect(read_only=True) as connection:
        observation = connection.execute(
            f"SELECT observation_status FROM {DATASET_PARTITION_OBSERVATION_DATASET}"
        ).fetchone()
        checkpoint = connection.execute(
            f"SELECT last_success_date FROM {SYNC_CHECKPOINT_DATASET}"
        ).fetchone()
    assert observation == (OBSERVATION_EMPTY_CONFIRMED,)
    assert checkpoint == (date(2024, 1, 2),)


def test_invalid_primary_key_rows_are_dropped_without_fabricating_data(
    storage: DuckDBStorage, test_settings: Settings
) -> None:
    frame = pd.concat([_daily_frame(), _daily_frame()], ignore_index=True)
    frame.loc[1, "ts_code"] = None
    empty = pd.DataFrame(columns=get_table_schema(STOCK_DAILY_DATASET).column_names)
    pages = iter((frame, empty))
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 2, lambda _: next(pages))

    result = RawSynchronizer(storage, test_settings).sync_date_endpoint(
        endpoint, date(2024, 1, 2), date(2024, 1, 2)
    )

    assert result.status == STATUS_SUCCEEDED
    assert result.rows_received == 2
    assert result.rows_written == 1
    stored = DuckDBRepository(storage).get_raw(
        STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 2)
    )
    assert len(stored) == 1


def test_sync_run_audit_keeps_running_and_terminal_writes_separate(
    storage: DuckDBStorage,
) -> None:
    def now() -> pd.Timestamp:
        return pd.Timestamp("2024-01-02 09:30:00", tz="Asia/Shanghai").to_pydatetime()

    audit = SyncRunAudit(storage, now)
    run_id, started_at = audit.start(STOCK_DAILY_DATASET, date(2024, 1, 2), date(2024, 1, 3))
    audit.update(
        run_id,
        STOCK_DAILY_DATASET,
        date(2024, 1, 2),
        date(2024, 1, 3),
        started_at,
        SyncRunStats(2, 1, date(2024, 1, 2), date(2024, 1, 2)),
    )
    audit.finish(
        run_id,
        STOCK_DAILY_DATASET,
        date(2024, 1, 2),
        date(2024, 1, 3),
        STATUS_FAILED,
        SyncRunStats(2, 1, date(2024, 1, 2), date(2024, 1, 2)),
        "interface_failure",
        started_at,
    )

    with storage.connect(read_only=True) as connection:
        row = connection.execute(
            f"SELECT status, rows_received, rows_written, error_type "
            f"FROM {SYNC_RUN_DATASET} WHERE run_id = ?",
            [run_id],
        ).fetchone()

    assert row == (STATUS_FAILED, 2, 1, "interface_failure")


@pytest.fixture
def platform_settings(tmp_path: Path) -> Settings:
    """Build platform settings isolated from dotenv and the activity database."""
    return Settings(
        _env_file=None,
        db_path=tmp_path / "platform.duckdb",
        backup_dir=tmp_path / "platform-backups",
        initial_backfill_date=date(2024, 1, 5),
        final_backfill_date=date(2024, 1, 5),
        max_retries=0,
        request_interval_seconds=0,
        backoff_base_seconds=0,
        backoff_max_seconds=0,
    )


def test_platform_initializes_then_only_fills_a_historical_gap(
    platform_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    friday = date(2024, 1, 5)
    provider = EmptyPlatformProvider((friday,))
    storage = DuckDBStorage.from_settings(platform_settings)
    workflow = DailyPlatformWorkflow(
        platform_settings,
        fetcher=TushareFetcher(provider),
        storage=storage,
        today=lambda: date(2024, 1, 7),
        **_platform_dependencies(),
    )

    initialized = workflow.run(preflight=False)

    assert initialized.status == STATUS_SUCCEEDED
    assert initialized.data_mode == "initialized"
    assert initialized.run_date == date(2024, 1, 7)
    assert initialized.target_date == friday
    assert initialized.missing_partitions is None
    assert initialized.dataset_mode == "incremental"
    assert initialized.model_mode == "skipped_unchanged"
    assert storage.has_raw_sync_state()

    provider.calls.clear()
    repeated = workflow.run(preflight=False)

    assert repeated.data_mode == "incremental"
    assert repeated.missing_partitions == 0
    assert [name for name, _ in provider.calls] == ["trade_cal"]

    with storage.connect() as connection, transaction(connection):
        connection.execute(
            f"DELETE FROM {DATASET_PARTITION_OBSERVATION_DATASET} "
            "WHERE dataset = ? AND partition_date = ?",
            [STOCK_DAILY_DATASET, friday],
        )
    provider.calls.clear()

    repaired = workflow.run(preflight=False)

    assert repaired.data_mode == "incremental"
    assert repaired.missing_partitions == 1
    assert [name for name, _ in provider.calls] == ["trade_cal", "daily"]


def test_platform_treats_a_valid_empty_database_as_initialization(
    platform_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    storage = DuckDBStorage.from_settings(platform_settings)
    storage.initialize()
    assert not storage.has_raw_sync_state()
    provider = EmptyPlatformProvider((date(2024, 1, 5),))

    result = DailyPlatformWorkflow(
        platform_settings,
        fetcher=TushareFetcher(provider),
        storage=storage,
        today=lambda: date(2024, 1, 5),
        **_platform_dependencies(),
    ).run(preflight=False)

    assert result.data_mode == "initialized"
    assert result.model_mode == "predicted"
    assert result.prediction_candidates == 50
    assert storage.has_raw_sync_state()
    assert any(Path(platform_settings.backup_dir).glob("daily-*/manifest.json"))


def test_platform_rejects_an_incompatible_database_without_replacing_it(
    platform_settings: Settings,
) -> None:
    storage = DuckDBStorage.from_settings(platform_settings)
    with storage.connect() as connection:
        connection.execute("CREATE TABLE legacy_marker (value INTEGER)")
        connection.execute("INSERT INTO legacy_marker VALUES (7)")
    provider = EmptyPlatformProvider((date(2024, 1, 5),))

    with pytest.raises(DataError, match="table inventory does not match"):
        DailyPlatformWorkflow(
            platform_settings,
            fetcher=TushareFetcher(provider),
            storage=storage,
            today=lambda: date(2024, 1, 5),
            **_platform_dependencies(),
        ).run(preflight=False)

    assert provider.calls == []
    with storage.connect(read_only=True) as connection:
        assert connection.execute("SELECT value FROM legacy_marker").fetchone() == (7,)


def test_platform_calendar_failure_does_not_create_an_activity_database(
    platform_settings: Settings,
) -> None:
    dynamic_settings = platform_settings.model_copy(update={"final_backfill_date": None})
    storage = DuckDBStorage.from_settings(dynamic_settings)
    provider = FailingCalendarProvider(())

    with pytest.raises(SyncError, match="provider request failed"):
        DailyPlatformWorkflow(
            dynamic_settings,
            fetcher=TushareFetcher(provider),
            storage=storage,
            today=lambda: date(2024, 1, 5),
            **_platform_dependencies(),
        ).run(preflight=False)

    assert not storage.exists


def test_platform_failed_data_stage_skips_dataset_and_model(
    platform_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    workflow = DailyPlatformWorkflow(
        platform_settings,
        dataset_workflow=SimpleNamespace(build=lambda **kwargs: calls.append("dataset")),
        trainer=SimpleNamespace(train=lambda **kwargs: calls.append("train")),
        predictor=SimpleNamespace(predict=lambda: calls.append("predict")),
        today=lambda: date(2024, 1, 5),
        show_progress=False,
    )
    monkeypatch.setattr(workflow.storage, "has_raw_sync_state", lambda: False)
    monkeypatch.setattr(
        workflow,
        "_run_initialization",
        lambda *args, **kwargs: PlatformRunResult(
            "failed",
            date(2024, 1, 5),
            "initialized",
            date(2024, 1, 5),
        ),
    )

    result = workflow.run(preflight=False)

    assert result.failed_stage == "data"
    assert calls == []


def test_platform_disabled_database_uses_dataset_date_without_accessing_raw_state(
    platform_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = platform_settings.model_copy(
        update={
            "platform_modules": platform_settings.platform_modules.model_copy(
                update={
                    "database": platform_settings.platform_modules.database.model_copy(
                        update={"enabled": False}
                    )
                }
            )
        }
    )
    calls: list[str] = []
    workflow = DailyPlatformWorkflow(
        settings,
        dataset_workflow=SimpleNamespace(
            build=lambda: (
                calls.append("dataset")
                or SimpleNamespace(mode="incremental", latest_daily_date=date(2024, 1, 4))
            )
        ),
        trainer=SimpleNamespace(
            train=lambda **kwargs: (
                calls.append("train")
                or SimpleNamespace(mode="skipped_unchanged", run_id="test", validation=None)
            )
        ),
        today=lambda: date(2024, 1, 5),
    )
    monkeypatch.setattr(
        workflow.storage,
        "has_raw_sync_state",
        lambda: pytest.fail("disabled database stage accessed raw state"),
    )

    result = workflow.run()

    assert calls == ["dataset", "train"]
    assert result.data_mode == "disabled"
    assert result.target_date == date(2024, 1, 4)
    assert result.disabled_modules == ("数据库同步",)


def test_platform_disabled_dataset_and_model_only_run_database_stage(
    platform_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    modules = platform_settings.platform_modules
    settings = platform_settings.model_copy(
        update={
            "platform_modules": modules.model_copy(
                update={
                    "dataset": modules.dataset.model_copy(update={"enabled": False}),
                    "model": modules.model.model_copy(update={"enabled": False}),
                }
            )
        }
    )
    workflow = DailyPlatformWorkflow(
        settings,
        dataset_workflow=SimpleNamespace(build=lambda: pytest.fail("dataset was called")),
        trainer=SimpleNamespace(train=lambda **kwargs: pytest.fail("trainer was called")),
        predictor=SimpleNamespace(predict=lambda: pytest.fail("predictor was called")),
        today=lambda: date(2024, 1, 5),
    )
    monkeypatch.setattr(workflow.storage, "has_raw_sync_state", lambda: True)
    monkeypatch.setattr(
        workflow,
        "_run_incremental",
        lambda *args, **kwargs: PlatformRunResult(
            "succeeded", date(2024, 1, 5), "incremental", date(2024, 1, 5)
        ),
    )

    result = workflow.run()

    assert result.dataset_mode is None
    assert result.model_mode is None
    assert result.disabled_modules == ("CSV数据集", "模型训练或预测")


def test_platform_dataset_and_model_failures_are_attributed(
    platform_settings: Settings,
) -> None:
    data_result = PlatformRunResult(
        "succeeded",
        date(2024, 1, 6),
        "incremental",
        date(2024, 1, 5),
    )

    def fail_dataset(**kwargs: object) -> object:
        del kwargs
        raise DataError("sensitive dataset detail")

    dataset_failure = DailyPlatformWorkflow(
        platform_settings,
        dataset_workflow=SimpleNamespace(build=fail_dataset),
        show_progress=False,
    )
    with pytest.raises(PlatformWorkflowError) as dataset_error:
        dataset_failure._run_downstream(data_result)
    assert dataset_error.value.stage == "dataset"
    assert dataset_error.value.result.dataset_mode is None

    def fail_model(**kwargs: object) -> object:
        del kwargs
        raise DataError("sensitive model detail")

    model_failure = DailyPlatformWorkflow(
        platform_settings,
        dataset_workflow=SimpleNamespace(
            build=lambda **kwargs: SimpleNamespace(mode="incremental")
        ),
        trainer=SimpleNamespace(train=fail_model),
        show_progress=False,
    )
    with pytest.raises(PlatformWorkflowError) as model_error:
        model_failure._run_downstream(data_result)
    assert model_error.value.stage == "model"
    assert model_error.value.result.dataset_mode == "incremental"
