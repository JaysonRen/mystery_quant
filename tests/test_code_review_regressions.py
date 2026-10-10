"""Independent offline counterexamples found during the whole-source review."""

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from test_surge_v2_inputs import repository as repository

from mystery_quant.config import Settings
from mystery_quant.constants import STOCK_DAILY_DATASET
from mystery_quant.data.fetcher import TushareFetcher
from mystery_quant.data.pagination import DateEndpoint, _CheckpointState, _PartitionResult
from mystery_quant.data.raw_sync import RawHistorySynchronizer, RawSynchronizer
from mystery_quant.data.storage import DuckDBStorage, transaction, write_partition_observation


@pytest.mark.parametrize("volume", [0.0, float("nan")])
def test_reso_open_execution_does_not_read_same_day_volume(volume: float) -> None:
    from mystery_quant.selection.reso_replay import REQUIRED_DATASETS, _replay_one

    sessions = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(5))
    code = "000001.SZ"
    plan = {
        "ts_code": code,
        "strategy": "s",
        "entry_low": 9.8,
        "entry_high": 10.2,
        "invalid_price": 9.8,
        "stop_price": 9.5,
        "quantity_cap": 100,
    }
    daily = pd.DataFrame(
        {
            "ts_code": [code] * 5,
            "trade_date": sessions,
            "open": [10.0] * 5,
            "close": [10.0] * 5,
            "pre_close": [10.0] * 5,
            "vol": [volume] * 5,
        }
    )
    limits = pd.DataFrame(
        {
            "ts_code": [code] * 5,
            "trade_date": sessions,
            "up_limit": [11.0] * 5,
            "down_limit": [9.0] * 5,
        }
    )
    empty = pd.DataFrame(columns=["trade_date", "ts_code"])
    result = _replay_one(
        plan,
        sessions,
        daily,
        limits,
        empty,
        empty,
        {dataset: set(sessions) for dataset in REQUIRED_DATASETS},
    )
    assert result["status"] == "filled_closed"
    # 100 股平价开平，佣金每边 5 元，过户每边 0.01 元，卖出税 0.5 元，冲击每边 2 元。
    assert result["net_return"] == pytest.approx(992.49 / 1007.01 - 1, abs=1e-8)


def test_p2_trade_report_preserves_signal_date(tmp_path: Path) -> None:
    from mystery_quant.backtest.context import CandidateIntent, CloseEvent
    from mystery_quant.backtest.engine import run_account
    from mystery_quant.selection.swing_workflow import _trade_rows
    from mystery_quant.strategies.swing_policy import OpenEvent

    days = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(4))
    code = "000001.SZ"
    opens = [
        OpenEvent(day, code, 1000, 1000, 1100, 900, risk_status=False, adj_factor=1) for day in days
    ]
    closes = [CloseEvent(day, code, 1000, adj_factor=1) for day in days]
    account = run_account(days, [CandidateIntent(days[0], code, 1)], opens, closes)
    rows = _trade_rows("rule", account.fills, account.orders)
    assert rows and rows[0]["signal_date"] == days[0]


def test_surge_labels_reject_duplicate_dates_after_normalization() -> None:
    from test_surge_labels import DATES, _bars, _candidate

    from mystery_quant.dataset.surge_labels import build_surge_labels
    from mystery_quant.strategies.surge_policy import SurgeLabelContract

    bars = _bars()
    duplicate = bars.iloc[[1]].copy()
    duplicate["session_date"] = str(DATES[1])
    bars = pd.concat([bars, duplicate], ignore_index=True)
    with pytest.raises(ValueError, match="duplicate forward bar"):
        build_surge_labels(_candidate(), bars, DATES, SurgeLabelContract("calculation_revision"))


@pytest.mark.parametrize("round2", [False, True])
def test_unknown_account_returns_are_insufficient_evidence(round2: bool) -> None:
    from mystery_quant.config import SwingResearchSettings
    from mystery_quant.selection.swing_reporting import (
        AccountEvidence,
        build_research_evaluation,
        build_round2_research_evaluation,
    )

    evidence = AccountEvidence(
        {"total_return": None, "max_drawdown": None, "closed_position_count": 10}, {}, 30
    )
    accounts = {name: evidence for name in ("rule", "linear", "tree")}
    evaluator = build_round2_research_evaluation if round2 else build_research_evaluation
    result = evaluator(accounts, {25: accounts}, SwingResearchSettings(bootstrap_samples=10))
    assert result["decision"] == "insufficient_evidence"


def test_unknown_nav_cannot_supply_research_bootstrap_returns() -> None:
    from mystery_quant.backtest.context import AccountRunResult, AccountState, DailyNav
    from mystery_quant.selection.swing_reporting import capture_account_evidence

    day = date(2024, 1, 2)
    state = AccountState.new(1000)
    state.nav_history.append(DailyNav(day, 100, 100, 0, 0, 1, 0, 1, 100, "unknown"))
    assert capture_account_evidence(AccountRunResult(state, (day,))).daily_returns == {}


def test_v3_unknown_nav_cannot_supply_cash_return_lower_bound() -> None:
    from mystery_quant.backtest.context import AccountRunResult, AccountState, DailyNav
    from mystery_quant.config import SwingV3Settings
    from mystery_quant.selection.swing_v3_pilot import _account_evidence

    settings = SwingV3Settings(evidence={"bootstrap_samples": 10})
    state = AccountState.new(settings.portfolio.initial_cash_cents)
    days = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(20))
    for index, day in enumerate(days):
        nav = settings.portfolio.initial_cash_cents + (index + 1) * 1000
        state.nav_history.append(
            DailyNav(day, nav, nav, 0, 0, 0, 0, 0, nav, "unknown" if index == 0 else "current")
        )
    metrics = _account_evidence(AccountRunResult(state, days), settings)
    assert metrics["cash_mean_daily_return_lcb"] is None


def test_round2_replay_excludes_signals_before_model_availability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mystery_quant.selection.swing_round2_research as module
    from mystery_quant.selection.swing_contract import (
        swing_round2_contract_hash,
        swing_semantic_hashes,
    )

    settings = Settings(_env_file=None)
    model_root = tmp_path / "models" / "linear_pair_v2" / "model"
    model_root.mkdir(parents=True)
    (model_root / "metadata.json").write_text(
        json.dumps(
            {
                "status": "calibration_supported",
                "generation_id": "g",
                "contract_hash": swing_round2_contract_hash(settings),
                "semantic_hashes": swing_semantic_hashes(
                    settings, data_identity={"source_snapshot_id": "s"}
                ),
                "cutoff": "2024-01-04",
                "windows": {"evaluation": ["2024-01-03", "2024-01-04"]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(module, "_read_calibration", lambda path: object())
    monkeypatch.setattr(module, "load_swing_pair", lambda path: object())
    monkeypatch.setattr(module, "select_model_candidates", lambda frame, *args, **kwargs: frame)
    frame = pd.DataFrame({"signal_date": [date(2024, 1, 2), date(2024, 1, 3)]})
    result = module._load_model_candidates(
        tmp_path, frame, settings, "linear_pair_v2", generation_id="g", source_snapshot_id="s"
    )
    assert result is not None
    assert result["signal_date"].tolist() == [date(2024, 1, 3)]


def test_explicit_swing_prediction_rejects_preavailability_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mystery_quant.model.swing_workflow as module
    from mystery_quant.selection.swing_contract import (
        swing_round2_contract_hash,
        swing_semantic_hashes,
    )

    settings = Settings(_env_file=None)
    metadata = {
        "status": "calibration_supported",
        "generation_id": "g",
        "contract_hash": swing_round2_contract_hash(settings),
        "semantic_hashes": swing_semantic_hashes(
            settings, data_identity={"source_snapshot_id": "s"}
        ),
        "cutoff": "2024-01-04",
        "windows": {"evaluation": ["2024-01-03", "2024-01-04"]},
    }
    monkeypatch.setattr(
        module,
        "_load_round2_generation",
        lambda settings: (tmp_path, tmp_path, {"generation_id": "g", "source_snapshot_id": "s"}),
    )
    monkeypatch.setattr(module, "_find_model_root", lambda *args: tmp_path)
    monkeypatch.setattr(module, "_read_json", lambda path: metadata)
    monkeypatch.setattr(module, "load_swing_pair", lambda path: pytest.fail("model must not load"))
    with pytest.raises(module.SwingModelError, match="available"):
        module.predict_swing_model(settings, model_run_id="m", as_of_date=date(2024, 1, 2))


def test_v3_pilot_rejects_modified_sidecar_before_fitting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    import mystery_quant.selection.swing_v3_pilot as module

    identity = {"economic": {}, "source": {"source_snapshot_id": "s"}}
    sidecar_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:24]
    sidecar = tmp_path / "sidecars" / sidecar_id
    sidecar.mkdir(parents=True)
    shard = sidecar / "2024-01.csv.gz"
    shard.write_bytes(b"original")
    (sidecar / "manifest.json").write_text(
        json.dumps(
            {
                "plan_id": "p",
                "status": "completed",
                "months": [
                    {
                        "file": shard.name,
                        "month": "2024-01",
                        "bytes": 8,
                        "rows": 1,
                        "sha256": hashlib.sha256(b"original").hexdigest(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    pd.DataFrame([{"month": "2024-01", "file": shard.name}]).to_csv(
        sidecar / "month_index.csv", index=False
    )
    (tmp_path / "state.json").write_text('{"source_snapshot_id":"s"}', encoding="utf-8")
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "identity": identity,
                "plan_id": "p",
                "generation_path": str(tmp_path),
                "folds": [{"fit": {}, "calibration_a": {"start": "2024-02-01"}}],
            }
        ),
        encoding="utf-8",
    )
    shard.write_bytes(b"modified")
    monkeypatch.setattr(
        module, "fit_v3_ridge", lambda *args, **kwargs: pytest.fail("corrupt input reached fitting")
    )
    with pytest.raises(ValueError, match=r"sidecar.*changed"):
        module.run_v3_pilot(plan, tmp_path, object())


def test_latest_failed_observation_requires_refetch_after_old_success(tmp_path: Path) -> None:
    storage = DuckDBStorage(tmp_path / "review.duckdb")
    storage.initialize()
    day = date(2024, 1, 2)
    now = datetime(2024, 1, 3, tzinfo=ZoneInfo("Asia/Shanghai"))
    with storage.connect() as connection, transaction(connection):
        for run_id, status, observed_at in (
            ("old", "rows_observed", now),
            ("new", "failed", now + timedelta(seconds=1)),
        ):
            write_partition_observation(
                connection, (STOCK_DAILY_DATASET, day, run_id, 1, 1, status, observed_at)
            )
    settings = Settings(_env_file=None, db_path=storage.db_path)
    runner = RawHistorySynchronizer(RawSynchronizer(storage, settings), TushareFetcher(object()))
    assert runner._missing_dates(STOCK_DAILY_DATASET, (day,)) == (day,)


def test_transaction_interrupt_rolls_back_before_connection_reuse(tmp_path: Path) -> None:
    storage = DuckDBStorage(tmp_path / "review.duckdb")
    with storage.connect() as connection:
        connection.execute("CREATE TABLE sample (value INTEGER)")
        with pytest.raises(KeyboardInterrupt), transaction(connection):
            connection.execute("INSERT INTO sample VALUES (7)")
            raise KeyboardInterrupt
        assert connection.execute("SELECT COUNT(*) FROM sample").fetchone() == (0,)
        with transaction(connection):
            connection.execute("INSERT INTO sample VALUES (9)")
        assert connection.execute("SELECT value FROM sample").fetchall() == [(9,)]


def test_gap_fill_preserves_later_partition_page_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = DuckDBStorage(tmp_path / "review.duckdb")
    storage.initialize()
    settings = Settings(_env_file=None, db_path=storage.db_path)
    runner = RawSynchronizer(storage, settings)
    old, later = date(2024, 1, 2), date(2024, 1, 3)
    state = _CheckpointState(later, "6000", "interrupted")
    monkeypatch.setattr(runner, "_prepare", lambda *args: (state, None))
    observed = []

    def sync_partition(endpoint, partition_date, offset, run_id):
        observed.append((partition_date, offset))
        return _PartitionResult(0, 0, 0, "empty_confirmed", None, partition_date, None)

    monkeypatch.setattr(runner, "_sync_partition", sync_partition)
    endpoint = DateEndpoint(STOCK_DAILY_DATASET, 6000, lambda _: pd.DataFrame())
    runner.sync_date_partitions(endpoint, (old, later), later)
    assert observed == [(old, 0), (later, 6000)]


@pytest.mark.parametrize("invalid", [2, -1, 0.5])
def test_dataset_boolean_labels_reject_other_numbers(tmp_path: Path, invalid: float) -> None:
    from mystery_quant.dataset.artifacts import ArtifactValidationError, DatasetArtifactStore
    from mystery_quant.selection.dataset_contract import HISTORY_COLUMNS

    values = dict.fromkeys(HISTORY_COLUMNS, 0)
    values.update(signal_date="2024-01-02", ts_code="600001.SH", target_open_eligible=invalid)
    path = tmp_path / "history.csv"
    pd.DataFrame([values], columns=HISTORY_COLUMNS).to_csv(path, index=False)
    with pytest.raises(ArtifactValidationError, match="invalid boolean"):
        DatasetArtifactStore(tmp_path).validate_csv(path, HISTORY_COLUMNS)


def test_unknown_core_features_remove_public_qualification(repository) -> None:
    from mystery_quant.factors.surge_v2_features import build_surge_v2_features

    daily = repository.frames["raw.stock_daily"]
    daily.loc[daily.trade_date.eq(repository.dates[-2]), "pct_chg"] = float("nan")
    day = repository.dates[-1]
    result = build_surge_v2_features(
        repository.frames, repository.observations, repository.dates, day, day
    )
    assert result.features.feature_status.eq("unknown").all()
    assert not result.features.rule_eligible.any()
    assert not result.quality.rule_eligible.any()


def test_full_dataset_validation_detects_same_size_history_corruption(tmp_path: Path) -> None:
    from mystery_quant.dataset.artifacts import (
        ArtifactValidationError,
        DatasetArtifactStore,
        build_dataset_state,
        frame_fingerprint,
        write_frame,
        write_json,
    )
    from mystery_quant.selection.dataset_contract import DAILY_COLUMNS, HISTORY_COLUMNS

    day = date(2024, 1, 2)
    values = dict.fromkeys(HISTORY_COLUMNS, 0)
    values.update(signal_date=day.isoformat(), ts_code="600001.SH")
    frame = pd.DataFrame([values], columns=HISTORY_COLUMNS)
    history, daily = tmp_path / "history.csv", tmp_path / "daily.csv"
    write_frame(history, frame, HISTORY_COLUMNS)
    write_frame(daily, frame, DAILY_COLUMNS)
    state = build_dataset_state(
        history,
        daily,
        completed_signal_date=day,
        database_start_date=day,
        database_end_date=day,
        processed_signal_dates=(day,),
        date_statistics={
            day.isoformat(): {
                "eligible_rows": 1,
                "complete_label_rows": 1,
                "history_rows": 1,
                "content_fingerprint": frame_fingerprint(frame, HISTORY_COLUMNS),
            }
        },
        source_partition_fingerprints={},
        history_rows=1,
        latest_history_date=day,
        mode="full",
    )
    write_json(tmp_path / "state.json", state)
    store = DatasetArtifactStore(tmp_path)
    store.validate()
    data = history.read_bytes()
    history.write_bytes(data.replace(b"600001.SH", b"600002.SH"))
    assert history.stat().st_size == len(data)
    with pytest.raises(ArtifactValidationError, match="history content fingerprint"):
        store.validate()


@pytest.mark.parametrize("fresh", [True, False])
def test_dataset_interrupt_restores_all_published_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh: bool
) -> None:
    from test_dataset_csv_lifecycle import FakeRepository, _workflow

    import mystery_quant.dataset.workflow as module

    repository = FakeRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    paths = (first.history_path, first.daily_path, first.state_path)
    old = {path: path.read_bytes() for path in paths}
    repository.append_day()
    original = module.os.replace

    def interrupt(source, target):
        if Path(source).name == "state.json" and Path(source).parent != Path(target).parent:
            raise KeyboardInterrupt
        original(source, target)

    monkeypatch.setattr(module.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        workflow.build(fresh=fresh)
    assert {path: path.read_bytes() for path in paths} == old
    monkeypatch.setattr(module.os, "replace", original)
    restored = workflow.build(fresh=fresh)
    assert restored.history_rows > first.history_rows


def test_binary_cache_interrupt_preserves_previous_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mystery_quant.model.data as module

    cache, staging = tmp_path / "cache", tmp_path / "staging"
    cache.mkdir()
    staging.mkdir()
    names = ("train.bin", "validation.bin", "metadata.json")
    for name in names:
        (cache / name).write_bytes(b"old")
        (staging / name).write_bytes(b"new")
    original = module.os.replace

    def interrupt(source, target):
        if Path(source) == staging / "validation.bin":
            raise KeyboardInterrupt
        original(source, target)

    monkeypatch.setattr(module.os, "replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        module.install_binary_cache(cache, staging)
    assert {name: (cache / name).read_bytes() for name in names} == dict.fromkeys(names, b"old")


def test_yearly_account_return_includes_first_session_and_prior_year_close() -> None:
    from mystery_quant.backtest.context import AccountRunResult, AccountState, DailyNav
    from mystery_quant.backtest.report import build_account_report

    days = (date(2023, 12, 29), date(2024, 1, 2), date(2024, 1, 3))
    state = AccountState.new(1000)
    for day, nav in zip(days, (1100, 1210, 1331), strict=True):
        state.nav_history.append(DailyNav(day, nav, nav, 0, 0, 0, 0, 0, nav, "current"))
    report = build_account_report(AccountRunResult(state, days))
    assert report["diagnostics"]["yearly_nav_return"] == pytest.approx({"2023": 0.1, "2024": 0.21})


def test_trade_attribution_stops_at_exit_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import mystery_quant.research.swing_v3_evidence as module

    days = (date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4))
    pd.DataFrame({"session_date": days}).to_csv(tmp_path / "calendar.csv", index=False)
    code = "600001.SH"
    events = SimpleNamespace(
        openings={
            (days[1], code): SimpleNamespace(open_cents=1000, adj_factor=1),
            (days[2], code): SimpleNamespace(open_cents=1200, adj_factor=1),
        },
        closings={
            (days[0], code): SimpleNamespace(close_cents=1000, adj_factor=1),
            (days[1], code): SimpleNamespace(close_cents=1100, adj_factor=1),
        },
    )
    monkeypatch.setattr(module, "iter_verified_v3_events", lambda *args, **kwargs: [events])
    entries = [
        {
            "trade_id": "trade",
            "ts_code": code,
            "signal_date": str(days[0]),
            "entry_date": str(days[1]),
            "exit_date": str(days[2]),
            "corporate_action_proxy": "False",
        }
    ]
    missing = []
    module._decompose_price_path(entries, {"generation_path": str(tmp_path)}, object(), missing)
    assert not missing
    assert entries[0]["intraday_contribution"] == pytest.approx(0.1)
    assert entries[0]["overnight_contribution"] == pytest.approx(0.1)
    assert entries[0]["attribution_status"] == "complete"


def test_old_partition_refresh_invalidates_incremental_dataset(tmp_path: Path) -> None:
    from test_dataset_csv_lifecycle import FakeRepository, _workflow

    class ObservedRepository(FakeRepository):
        run_id = "original"

        def get_partition_observations(self, dataset, start_date, end_date):
            return pd.DataFrame(
                [
                    {
                        "partition_date": self.dates[0],
                        "run_id": self.run_id,
                        "observation_status": "rows_observed",
                    }
                ]
            )

    repository = ObservedRepository()
    workflow = _workflow(tmp_path, repository)
    first = workflow.build(fresh=True)
    old = first.history_path.read_bytes()
    raw = repository.frames[STOCK_DAILY_DATASET]
    corrected = raw.trade_date.eq(repository.dates[10])
    raw.loc[corrected, "close"] *= 1.001
    repository.run_id = "refetched"
    rebuilt = workflow.build()
    assert rebuilt.mode == "full"
    assert rebuilt.history_path.read_bytes() != old


@pytest.mark.parametrize("quality", ["unknown", "stale_valuation"])
def test_account_performance_requires_known_nav(quality: str) -> None:
    from mystery_quant.backtest.context import AccountRunResult, AccountState, DailyNav
    from mystery_quant.backtest.metrics import account_metrics

    day = date(2024, 1, 2)
    state = AccountState.new(1000)
    state.nav_history.append(DailyNav(day, 100, 100, 0, 0, 1, 0, 1, 100, quality))
    metrics = account_metrics(AccountRunResult(state, (day,)))
    assert metrics.total_return is None
    assert metrics.cagr is None
    assert metrics.max_drawdown is None
    assert metrics.daily_return_count == 0


@pytest.mark.parametrize(
    "days",
    [
        ["2024-01-03", "2024-01-02", "2024-01-04"],
        ["2024-01-02", "2024-01-02", "2024-01-04"],
        ["2024-01-02", None, "2024-01-04"],
    ],
)
def test_short_holding_rejects_invalid_execution_calendar(days: list[str | None]) -> None:
    from mystery_quant.research.short_holding import evaluate_open_to_close

    candidates = pd.DataFrame([{"signal_date": "2024-01-02", "ts_code": "600001.SH", "rank": 1}])
    prices = pd.DataFrame(
        [{"trade_date": "2024-01-02", "ts_code": "600001.SH", "open": 10, "close": 11}]
    )
    with pytest.raises(ValueError, match="calendar"):
        evaluate_open_to_close(candidates, prices, trading_dates=pd.DatetimeIndex(days))


def test_swing_head_weights_preserve_date_decay_and_balance_securities() -> None:
    import numpy as np

    from mystery_quant.model.swing_backend import _balanced_date_weights

    dates = pd.Series([date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 3)])
    # 两个日期的原始总权重应为 1:2，每个日期内均分，再归一到行均值 1。
    weights = _balanced_date_weights(np.array([0.5, 1.0, 1.0]), dates, pd.Series([True] * 3))
    assert weights == pytest.approx([1.0, 1.0, 1.0])
    assert weights[1:].sum() / weights[0] == pytest.approx(2.0)


def test_platform_cli_preserves_actual_intraday_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import typer
    from typer.testing import CliRunner

    import mystery_quant.cli.platform_workflows as module
    from mystery_quant.platform_workflow import PlatformRunResult

    actual = datetime(2024, 1, 8, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    captured = {}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return actual.astimezone(tz)

    class Workflow:
        def __init__(self, settings, **kwargs):
            captured.update(kwargs)

        def run(self, **kwargs):
            return PlatformRunResult("succeeded", actual.date(), "disabled", actual.date())

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(
        module, "get_settings", lambda: Settings(_env_file=None, db_path=tmp_path / "db")
    )
    monkeypatch.setattr(module, "DailyPlatformWorkflow", Workflow)
    app = typer.Typer()
    module.register_platform_workflow_command(app)
    result = CliRunner().invoke(app, ["--no-preflight"])
    assert result.exit_code == 0, result.output
    assert "today" not in captured
    assert captured["now"]() == actual


def test_header_only_adaptive_csv_preserves_requested_schema(tmp_path: Path) -> None:
    from mystery_quant.utils.adaptive_memory import read_csv_adaptive

    path = tmp_path / "empty.csv"
    path.write_text("signal_date,ts_code,value\n", encoding="utf-8")
    frame = read_csv_adaptive(path, usecols=["ts_code", "value"], dtype={"ts_code": "string"})
    assert frame.empty
    assert frame.columns.tolist() == ["ts_code", "value"]
    assert str(frame.ts_code.dtype) == "string"


@pytest.mark.parametrize(
    "sell_time,sell_price", [("2024-02-01", "10"), ("2024-01-03", "nan"), ("2024-01-03", "-1")]
)
def test_manual_observation_only_counts_mature_valid_exits(sell_time, sell_price) -> None:
    from mystery_quant.model.swing_observation import _manual_completed_count

    rows = [
        {
            "decision_at": "2024-01-02",
            "actual_sell_time": sell_time,
            "actual_sell_price": sell_price,
        }
    ]
    assert _manual_completed_count(rows, date(2024, 1, 5)) == 0


def test_rebuild_interrupt_preserves_valid_temporary_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mystery_quant.data.rebuild import RawDatabaseRebuilder

    settings = Settings(_env_file=None, db_path=tmp_path / "active.duckdb")
    runner = RawDatabaseRebuilder(settings)
    temporary = tmp_path / ".active.duckdb.raw-rebuild-review.tmp"
    monkeypatch.setattr(runner, "_resolve_temporary_path", lambda _: (temporary, False))

    def interrupted(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner, "_sync_temporary", interrupted)
    with pytest.raises(KeyboardInterrupt) as caught:
        runner.rebuild(date(2024, 1, 2), date(2024, 1, 3), preflight=False)
    assert temporary.is_file()
    assert caught.value.resume_path == temporary
    DuckDBStorage(temporary).validate_schema()
    assert not settings.db_path.exists()


def test_rebuild_verifies_new_backup_before_seeding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mystery_quant.data.backup import BackupError, DuckDBBackupService
    from mystery_quant.data.rebuild import RawDatabaseRebuilder

    active = tmp_path / "active.duckdb"
    DuckDBStorage(active).initialize()
    settings = Settings(_env_file=None, db_path=active, backup_dir=tmp_path / "backups")
    original = DuckDBBackupService.create_backup

    def corrupt(service, **kwargs):
        result = original(service, **kwargs)
        (result.path / "database.duckdb").write_bytes(b"corrupted")
        return result

    monkeypatch.setattr(DuckDBBackupService, "create_backup", corrupt)
    with pytest.raises(BackupError):
        RawDatabaseRebuilder(settings)._create_backup()
    DuckDBStorage(active).validate_schema()


def test_rebuild_rejects_backup_inside_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mystery_quant.data.rebuild as module

    active = tmp_path / "project" / "active.duckdb"
    DuckDBStorage(active).initialize()
    settings = Settings(_env_file=None, db_path=active, backup_dir=active.parent / "backups")
    monkeypatch.setattr(module, "PROJECT_ROOT", active.parent, raising=False)
    with pytest.raises(module.RawRebuildError, match="outside"):
        module.RawDatabaseRebuilder(settings)._create_backup()
    assert not settings.backup_dir.exists()


@pytest.mark.parametrize("early_exit", [False, True])
def test_sparse_stream_labels_match_batch_contract_across_entry_boundary(early_exit: bool) -> None:
    from test_swing_round2 import _observations, _source

    from mystery_quant.dataset.swing_labels import SwingLabelStream, build_swing_labels

    days, frames = _source(days=12)
    code = "600001.SH"
    if early_exit:
        mask = frames["daily"].trade_date.eq(days[4]) & frames["daily"].ts_code.eq(code)
        frames["daily"].loc[mask, "close"] = 11.1
        frames["daily"].loc[mask, "high"] = 11.2
    signals = pd.DataFrame([{"signal_date": days[3], "ts_code": code}])
    observations = _observations(days)
    options = dict(stock_st_observations=observations, stock_suspend_observations=observations)
    expected = build_swing_labels(
        signals,
        frames["daily"],
        frames["limit"],
        frames["empty"],
        frames["factor"],
        days,
        stock_st=frames["empty"],
        **options,
    )
    stream = SwingLabelStream(days, **options)
    parts = []
    for offset in range(0, len(days), 4):
        batch = days[offset : offset + 4]
        parts.append(
            stream.advance(
                batch,
                signals.loc[signals.signal_date.isin(batch)],
                frames["daily"].loc[frames["daily"].trade_date.isin(batch)],
                frames["limit"].loc[frames["limit"].trade_date.isin(batch)],
                frames["empty"],
                frames["factor"].loc[frames["factor"].trade_date.isin(batch)],
                stock_st=frames["empty"],
            )
        )
    parts.append(stream.finish())
    actual = pd.concat(parts, ignore_index=True)
    assert actual.iloc[0].entry_status == "entered"
    assert actual.iloc[0].entry_quantity == 900
    assert actual.iloc[0].fixed_h3_status == "complete"
    if early_exit:
        assert actual.iloc[0].actual_exit_date == days[5]
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)
