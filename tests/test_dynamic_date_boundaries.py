"""Offline tests for dynamic trading-date boundaries."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from mystery_quant.cli import data_workflows
from mystery_quant.config import Settings
from mystery_quant.constants import DATASET_PARTITION_OBSERVATION_DATASET
from mystery_quant.data.fetcher import DateRequest, StockBasicRequest, TushareFetcher
from mystery_quant.data.raw_sync import RawHistorySynchronizer, RawSynchronizer
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.platform_workflow import DailyPlatformWorkflow
from mystery_quant.utils.trading_calendar import (
    latest_available_trading_date,
    previous_trading_date,
)

_OPEN_DATES = (date(2024, 1, 4), date(2024, 1, 5), date(2024, 1, 8))


def _platform_dependencies() -> dict[str, object]:
    return {
        "dataset_workflow": SimpleNamespace(
            build=lambda **kwargs: SimpleNamespace(mode="incremental")
        ),
        "trainer": SimpleNamespace(
            train=lambda **kwargs: SimpleNamespace(
                mode="skipped_unchanged",
                run_id="model-run",
                validation=None,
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


class CalendarProvider:
    """Return a fixed SSE calendar and empty normalized raw responses."""

    def __init__(self, open_dates: tuple[date, ...] = _OPEN_DATES) -> None:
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
        def fetch(**params: object) -> pd.DataFrame:
            self.calls.append((name, params))
            return pd.DataFrame()

        return fetch


class RecordingFetcher(TushareFetcher):
    """Record normalized request dates while retaining the fetcher boundary."""

    def __init__(self, client: CalendarProvider) -> None:
        super().__init__(client)
        self.stock_basic_requests: list[StockBasicRequest] = []
        self.date_requests: list[DateRequest] = []

    def fetch_stock_basic(self, request: StockBasicRequest) -> pd.DataFrame:
        self.stock_basic_requests.append(request)
        return super().fetch_stock_basic(request)

    def _fetch_date(self, dataset: str, method_name: str, request: DateRequest) -> pd.DataFrame:
        self.date_requests.append(request)
        return super()._fetch_date(dataset, method_name, request)


def _settings(tmp_path: Path, *, final_backfill_date: date | None = None) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        backup_dir=tmp_path / "backups",
        initial_backfill_date=date(2024, 1, 1),
        final_backfill_date=final_backfill_date,
        max_retries=0,
        request_interval_seconds=0,
        backoff_base_seconds=0,
        backoff_max_seconds=0,
    )


def test_previous_trading_date_returns_second_to_last_distinct_date() -> None:
    assert previous_trading_date((_OPEN_DATES[-1], _OPEN_DATES[0], *_OPEN_DATES)) == _OPEN_DATES[-2]


@pytest.mark.parametrize("values", [(), (date(2024, 1, 4),)])
def test_previous_trading_date_requires_two_dates(values: tuple[date, ...]) -> None:
    with pytest.raises(ValueError, match="at least two trading dates"):
        previous_trading_date(values)


@pytest.mark.parametrize(
    ("current_time", "expected"),
    [
        (datetime(2024, 1, 8, 19, 59, 59, tzinfo=ZoneInfo("Asia/Shanghai")), _OPEN_DATES[-2]),
        (datetime(2024, 1, 8, 20, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")), _OPEN_DATES[-2]),
        (datetime(2024, 1, 8, 20, 0, 1, tzinfo=ZoneInfo("Asia/Shanghai")), _OPEN_DATES[-1]),
        (datetime(2024, 1, 7, 12, 0, 0, tzinfo=ZoneInfo("Asia/Shanghai")), _OPEN_DATES[-2]),
    ],
)
def test_latest_available_trading_date_uses_beijing_cutoff(
    current_time: datetime,
    expected: date,
) -> None:
    assert latest_available_trading_date(_OPEN_DATES, current_time) == expected


def test_latest_available_trading_date_converts_utc_to_beijing() -> None:
    at_cutoff_utc = datetime(2024, 1, 8, 12, 0, tzinfo=UTC)
    after_cutoff_utc = datetime(2024, 1, 8, 12, 0, 1, tzinfo=UTC)

    assert latest_available_trading_date(_OPEN_DATES, at_cutoff_utc) == _OPEN_DATES[-2]
    assert latest_available_trading_date(_OPEN_DATES, after_cutoff_utc) == _OPEN_DATES[-1]


def test_latest_available_trading_date_rejects_naive_time() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        latest_available_trading_date(_OPEN_DATES, datetime(2024, 1, 8, 21, 0))


def test_latest_available_trading_date_requires_previous_date_before_cutoff() -> None:
    current_time = datetime(2024, 1, 4, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    with pytest.raises(ValueError, match="previous trading date"):
        latest_available_trading_date((_OPEN_DATES[0],), current_time)


def test_settings_default_final_date_is_dynamic() -> None:
    assert Settings(_env_file=None).final_backfill_date is None


def test_rebuild_default_resolves_latest_date_after_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(tmp_path)
    calls: list[Settings] = []

    class FakeCalendarFetcher:
        def fetch_open_trade_dates(self, start_date: date, end_date: date) -> tuple[date, ...]:
            calls.append(settings)
            assert start_date == settings.initial_backfill_date
            assert end_date >= start_date
            return _OPEN_DATES

    calendar_fetcher = FakeCalendarFetcher()
    monkeypatch.setattr(
        data_workflows.TushareFetcher,
        "from_settings",
        staticmethod(lambda resolved: calendar_fetcher),
    )

    current_time = datetime(2024, 1, 8, 20, 0, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    start, end, resolved, fetcher = data_workflows._resolve_rebuild_inputs(
        settings,
        None,
        None,
        current_time=current_time,
    )

    assert start == settings.initial_backfill_date
    assert end == _OPEN_DATES[-1]
    assert resolved.final_backfill_date == _OPEN_DATES[-1]
    assert fetcher is calendar_fetcher
    assert calls == [settings]


def test_rebuild_explicit_end_date_skips_calendar_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(tmp_path)

    def fail_factory(_resolved: Settings) -> object:
        raise AssertionError("explicit end date must not query the calendar")

    monkeypatch.setattr(
        data_workflows.TushareFetcher,
        "from_settings",
        staticmethod(fail_factory),
    )

    start, end, resolved, fetcher = data_workflows._resolve_rebuild_inputs(
        settings, None, "20240108"
    )

    assert start == settings.initial_backfill_date
    assert end == date(2024, 1, 8)
    assert resolved.final_backfill_date == date(2024, 1, 8)
    assert fetcher is None


def test_sync_latest_legacy_date_uses_end_of_day_and_one_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    fetcher = RecordingFetcher(CalendarProvider())

    result = RawHistorySynchronizer(RawSynchronizer(storage, settings), fetcher).sync_latest(
        preflight=False,
        as_of_date=_OPEN_DATES[-1],
    )

    assert result.plan.target_date == _OPEN_DATES[-1]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-1]}
    assert {request.trade_date for request in fetcher.date_requests} == set(_OPEN_DATES)


def test_sync_latest_at_cutoff_excludes_current_partition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    fetcher = RecordingFetcher(CalendarProvider())

    result = RawHistorySynchronizer(RawSynchronizer(storage, settings), fetcher).sync_latest(
        preflight=False,
        as_of_time=datetime(2024, 1, 8, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert result.plan.target_date == _OPEN_DATES[-2]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-2]}
    assert {request.trade_date for request in fetcher.date_requests} == set(_OPEN_DATES[:-1])
    with storage.connect(read_only=True) as connection:
        current_observations = connection.execute(
            f"SELECT count(*) FROM {DATASET_PARTITION_OBSERVATION_DATASET} "
            "WHERE partition_date = ?",
            [_OPEN_DATES[-1]],
        ).fetchone()
    assert current_observations == (0,)


def test_sync_latest_configured_end_overrides_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path, final_backfill_date=_OPEN_DATES[-1])
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    fetcher = RecordingFetcher(CalendarProvider())

    result = RawHistorySynchronizer(RawSynchronizer(storage, settings), fetcher).sync_latest(
        preflight=False,
        as_of_time=datetime(2024, 1, 8, 19, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert result.plan.target_date == _OPEN_DATES[-1]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-1]}
    assert {request.trade_date for request in fetcher.date_requests} == set(_OPEN_DATES)


def test_sync_latest_rejects_naive_time_before_calendar_request(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    storage = DuckDBStorage.from_settings(settings)
    storage.initialize()
    provider = CalendarProvider()

    with pytest.raises(ValueError, match="timezone-aware"):
        RawHistorySynchronizer(
            RawSynchronizer(storage, settings), RecordingFetcher(provider)
        ).sync_latest(preflight=False, as_of_time=datetime(2024, 1, 8, 21, 0))

    assert provider.calls == []


def test_platform_legacy_today_uses_end_of_day_for_all_raw_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    storage = DuckDBStorage.from_settings(settings)
    fetcher = RecordingFetcher(CalendarProvider())

    result = DailyPlatformWorkflow(
        settings,
        fetcher=fetcher,
        storage=storage,
        today=lambda: _OPEN_DATES[-1],
        **_platform_dependencies(),
    ).run(preflight=False)

    assert result.target_date == _OPEN_DATES[-1]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-1]}
    requested_dates = {request.trade_date for request in fetcher.date_requests}
    assert min(requested_dates) == settings.initial_backfill_date
    assert max(requested_dates) == _OPEN_DATES[-1]


def test_platform_initialization_before_cutoff_uses_previous_date_for_all_raw_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)
    settings = _settings(tmp_path)
    storage = DuckDBStorage.from_settings(settings)
    fetcher = RecordingFetcher(CalendarProvider())

    result = DailyPlatformWorkflow(
        settings,
        fetcher=fetcher,
        storage=storage,
        now=lambda: datetime(2024, 1, 8, 20, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        **_platform_dependencies(),
    ).run(preflight=False)

    assert result.target_date == _OPEN_DATES[-2]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-2]}
    requested_dates = {request.trade_date for request in fetcher.date_requests}
    assert max(requested_dates) == _OPEN_DATES[-2]


def test_platform_configured_end_skips_calendar_cutoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mystery_quant.data.pagination as pagination

    monkeypatch.setattr(pagination, "STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS", 0.0)

    class NoCalendarProvider(CalendarProvider):
        def trade_cal(self, **params: object) -> pd.DataFrame:
            raise AssertionError("configured final date must not query the calendar")

    settings = _settings(tmp_path, final_backfill_date=_OPEN_DATES[-2])
    storage = DuckDBStorage.from_settings(settings)
    fetcher = RecordingFetcher(NoCalendarProvider())

    result = DailyPlatformWorkflow(
        settings,
        fetcher=fetcher,
        storage=storage,
        now=lambda: datetime(2024, 1, 8, 19, 0, tzinfo=ZoneInfo("Asia/Shanghai")),
        **_platform_dependencies(),
    ).run(preflight=False)

    assert result.target_date == _OPEN_DATES[-2]
    assert {request.snapshot_date for request in fetcher.stock_basic_requests} == {_OPEN_DATES[-2]}
    assert max(request.trade_date for request in fetcher.date_requests) == _OPEN_DATES[-2]


def test_documented_default_date_has_no_obsolete_literal() -> None:
    root = Path(__file__).resolve().parents[1]
    paths = sorted(
        path
        for path in [*root.glob("*.md"), *(root / "docs").rglob("*.md")]
        if "archive" not in path.relative_to(root).parts
        and path.name != "surge-peer-v1-algorithm-audit.md"
        and not path.name.startswith("tmp-")
    )
    paths.append(root / "config" / "settings.yaml")
    paths.append(root / "src" / "mystery_quant" / "constants.py")
    obsolete = ("2026-08-21", "20260821", "2026/08/21")

    offenders = [
        str(path.relative_to(root))
        for path in paths
        if any(marker in path.read_text(encoding="utf-8") for marker in obsolete)
    ]

    assert offenders == []
    audit = root / "docs" / "archive" / "surge-v1" / "surge-peer-v1-algorithm-audit.md"
    assert "2026-08-21" in audit.read_text(encoding="utf-8")
