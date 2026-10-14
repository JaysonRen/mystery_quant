"""Synthetic repository, temporal isolation, atomic publication and recovery tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from test_surge_v2_inputs import FakeRepository, raw_frame
from typer.testing import CliRunner

from mystery_quant.cli.main import app
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage, upsert_records
from mystery_quant.dataset.adaptive_short import month_features, read_market, read_raw
from mystery_quant.factors.adaptive_short import market_daily, market_features
from mystery_quant.research import adaptive_short_probe as workflow
from mystery_quant.research.adaptive_short_runtime import StageBudget, atomic_json, tree_rss
from mystery_quant.research.adaptive_short_statistics import interval, summarize
from mystery_quant.selection.adaptive_short import freeze_candidates
from mystery_quant.selection.adaptive_short_contract import (
    DOCS,
    SOURCE_FIELDS,
    AdaptiveIdentityError,
    EquityEvidence,
    frozen_contract,
)
from mystery_quant.strategies.adaptive_short import freeze_intents


@dataclass
class Repository(FakeRepository):
    def get_raw(self, dataset, start_date, end_date, ts_code=None):
        frame = super().get_raw(dataset, start_date, end_date, ts_code)
        return frame if ts_code is None else frame.loc[frame.ts_code.eq(ts_code)]

    def get_date_bounds(self, dataset):
        frame = self.frames[dataset]
        return (frame.trade_date.min(), frame.trade_date.max()) if len(frame) else (None, None)


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    from mystery_quant.research import adaptive_short_runtime as runtime

    monkeypatch.setattr(runtime, "tree_rss", lambda: 64 * 1024**2)
    days = tuple(pd.bdate_range("2017-08-01", "2025-01-10").date)
    codes = ("000001.SZ", "600001.SH", "000002.SZ")
    keys = [
        {"ts_code": code, "trade_date": day} for index, day in enumerate(days) for code in codes
    ]
    prices = np.array(
        [
            10 * (1.0007**index) * (1 - 0.025 if index % 20 in (16, 17, 18) else 1)
            if code == codes[0]
            else 10
            for index, _ in enumerate(days)
            for code in codes
        ]
    )
    frames = {key: raw_frame(key, []) for key in SOURCE_FIELDS}
    daily = raw_frame(
        "raw.stock_daily",
        [{**key, "pct_chg": 0.02, "amount": 60000, "vol": 100000} for key in keys],
    )
    for name, multiplier in (("open", 1), ("close", 1), ("high", 1.015), ("low", 0.985)):
        daily[name] = prices * multiplier
    daily["pre_close"] = daily.groupby("ts_code").close.shift(1).fillna(10)
    frames["raw.stock_daily"] = daily
    for key, values in (
        ("raw.stock_adj_factor", {"adj_factor": 1}),
        ("raw.stock_limit", {"up_limit": 100, "down_limit": 1}),
        ("raw.stock_daily_basic", {}),
    ):
        frames[key] = raw_frame(key, [{**row, **values} for row in keys])
    observations = {
        dataset: pd.DataFrame(
            [
                {
                    "dataset": dataset,
                    "partition_date": day,
                    "run_id": "fake",
                    "rows_received": 0
                    if dataset in ("raw.stock_st", "raw.stock_suspend")
                    else len(codes),
                    "rows_written": 0
                    if dataset in ("raw.stock_st", "raw.stock_suspend")
                    else len(codes),
                    "observation_status": "empty_confirmed"
                    if dataset in ("raw.stock_st", "raw.stock_suspend")
                    else "rows_observed",
                    "observed_at": pd.Timestamp("2026-10-01T00:00:00Z"),
                }
                for day in days
            ],
            columns=get_table_schema("meta.dataset_partition_observation").column_names,
        )
        for dataset in SOURCE_FIELDS
    }
    for name in DOCS:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("offline contract fixture", "utf-8")
    # 独立测试工程也有代码身份，代码变化必须拒绝恢复。
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "fixture.py").write_text("VERSION=1\n", "utf-8")
    evidence = EquityEvidence(
        clear=frozenset((row["trade_date"], row["ts_code"]) for row in keys),
        identity={"scope": "synthetic_explicit_clear"},
    )
    return Repository(days, frames, observations), tmp_path, evidence


def features(repository, start=date(2018, 1, 1), end=date(2018, 1, 31)):
    market, _ = read_market(repository, repository.dates, date(2017, 8, 1), end, lambda: None)
    return month_features(repository, repository.dates, market, start, end, lambda: None)[0]


def test_features_and_orders_are_past_only_and_ignore_current_universe(inputs):
    repository, _, _ = inputs
    target = date(2018, 1, 23)
    before = features(repository, target, target)
    orders = freeze_intents(freeze_candidates(before), 10)
    daily = repository.frames["raw.stock_daily"]
    daily.loc[
        daily.trade_date.gt(target), ["open", "close", "high", "low", "pct_chg", "amount"]
    ] = 9e8
    repository.frames["raw.stock_adj_factor"].loc[
        repository.frames["raw.stock_adj_factor"].trade_date.gt(target), "adj_factor"
    ] = 900
    after = features(repository, target, target)
    pd.testing.assert_frame_equal(before, after)
    assert freeze_intents(freeze_candidates(after), 10) == orders
    assert all(call[0] != "raw.stock_basic" for call in repository.calls)


def test_market_zeros_and_nonmain_codes_do_not_change_denominator():
    day = date(2018, 1, 2)
    rows = pd.DataFrame(
        {
            "trade_date": [day] * 4,
            "ts_code": ["000001.SZ", "600001.SH", "000002.SZ", "300001.SZ"],
            "pct_chg": [2, 0, -1, 99],
        }
    )
    result = market_daily(rows, (day,)).iloc[0]
    assert (
        result.denominator == 3 and result.positive == 1 and result.breadth == pytest.approx(1 / 3)
    )
    assert result.market_return == 0


def test_calendar_gap_cannot_be_compressed_into_61_stock_rows(inputs):
    repository, _, _ = inputs
    daily = repository.frames["raw.stock_daily"]
    repository.frames["raw.stock_daily"] = daily.loc[
        ~(daily.trade_date.eq(date(2018, 1, 3)) & daily.ts_code.eq("000001.SZ"))
    ]
    result = features(repository).query("ts_code == '000001.SZ'").iloc[-1]
    assert not result.qualified and result.quality_reason == "history_gap"


def test_missing_status_observation_does_not_mean_nonst(inputs):
    repository, _, _ = inputs
    repository.observations["raw.stock_st"] = repository.observations["raw.stock_st"].iloc[:0]
    result = features(repository)
    assert result.st_status.eq("unknown").all() and not result.qualified.any()


@pytest.mark.parametrize("kind,qualified", [("S", False), ("R", True)])
def test_signal_day_afternoon_suspension_and_resumption_are_distinct(inputs, kind, qualified):
    repository, _, _ = inputs
    day = date(2018, 1, 23)
    repository.frames["raw.stock_suspend"] = raw_frame(
        "raw.stock_suspend",
        [
            {
                "ts_code": "000001.SZ",
                "trade_date": day,
                "suspend_type": kind,
                "suspend_timing": "13:00-15:00",
            }
        ],
    )
    result = features(repository, day, day).set_index("ts_code")
    assert bool(result.loc["000001.SZ", "qualified"]) == qualified


def test_previous_amount_excludes_signal_day_and_optional_basic_fields(inputs):
    repository, _, _ = inputs
    result = features(repository)
    assert result.amount_median20.eq(60_000_000).all()
    assert result.liquidity_previous20.eq(60_000_000).all()
    assert result.qualified.all()
    assert result.stop_ratio.between(0.02, 0.06).all()


def test_candidate_ties_are_deterministic_and_no_open_refill(inputs):
    repository, _, _ = inputs
    sample = features(repository).iloc[:3].copy()
    sample["e3"] = -0.01
    sample["e20_prev"] = 0.01
    sample["state"] = "neutral"
    sample["qualified"] = True
    sample["stop_ratio"] = 0.02
    ordered = freeze_candidates(sample.sample(frac=1, random_state=7))
    primary = ordered.loc[ordered.variant.eq("strategy")]
    assert primary.ts_code.tolist() == sorted(sample.ts_code.tolist())
    intents = freeze_intents(ordered, 10)
    assert max(pd.Series([value.variant for value in intents]).value_counts()) == 2
    assert all(value.quantity % 100 == 0 for value in intents)


@pytest.mark.parametrize("change", ["duplicate", "schema", "key"])
def test_repository_validation_rejects_malformed_raw(inputs, change):
    repository, _, _ = inputs
    daily = repository.frames["raw.stock_daily"]
    if change == "duplicate":
        repository.frames["raw.stock_daily"] = pd.concat([daily, daily.iloc[:1]])
    elif change == "schema":
        repository.frames["raw.stock_daily"] = daily.drop(columns="open")
    else:
        daily.loc[0, "ts_code"] = None
    with pytest.raises(ValueError):
        read_raw(repository, repository.dates[0], repository.dates[1], lambda: None)


def test_unknown_market_window_never_produces_strong_state():
    days = tuple(pd.bdate_range("2018-01-01", periods=35).date)
    frame = pd.DataFrame(
        {"trade_date": days, "market_return": 0.01, "breadth": 0.9, "denominator": 3, "positive": 3}
    )
    frame.loc[20, "market_return"] = np.nan
    result = market_features(frame)
    assert result.iloc[23].state == "unknown" and result.iloc[30].state == "unknown"


def test_partial_equity_register_stops_preflight_without_creating_probe(inputs):
    repository, root, _ = inputs
    result = workflow.run_adaptive_short(
        repository, "limited", project_root=root, preflight_only=True, evidence=EquityEvidence()
    )
    assert result["research_conclusion"] == "input_limited"
    assert result["exit_zero_is_not_strategy_pass"] and not result["can_start_probe"]
    directory = Path(result["output_dir"])
    assert (directory / "manifest.json").is_file()
    assert not (directory.parent / "probe").exists()
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(
            repository, "limited", project_root=root, preflight_only=True, evidence=EquityEvidence()
        )


def ready(inputs, research_id):
    repository, root, evidence = inputs
    return workflow.run_adaptive_short(
        repository, research_id, project_root=root, preflight_only=True, evidence=evidence
    )


def test_month_execution_retains_sources_future_labels_and_no_account_claims(inputs):
    repository, root, evidence = inputs
    directory = root / "month"
    result = workflow._compute_month(
        repository,
        repository.dates,
        evidence,
        date(2018, 1, 1),
        date(2018, 1, 31),
        directory,
        lambda: None,
    )
    events = pd.read_csv(directory / "events.csv.gz")
    assert len(events) > 0 and events.status.isin(["resolved", "not_bought"]).all()
    assert events.variant.nunique() == 3 and events.cost_bp.nunique() == 2
    assert events.quantity.mod(100).eq(0).all()
    resolved = events.loc[events.status.eq("resolved")]
    assert (
        (resolved.gross_cents - resolved.impact_cents - resolved.cash_fees_cents)
        .eq(resolved.net_cents)
        .all()
    )
    assert all(date.fromisoformat(value) <= date(2018, 1, 31) for value in result["signal_dates"])
    assert (directory / "labels.csv.gz").is_file()
    labels = pd.read_csv(directory / "labels.csv.gz")
    assert labels.loc[labels.status.eq("resolved"), "mature_as_of"].notna().all()
    assert labels.loc[~labels.status.eq("resolved"), "mature_as_of"].isna().all()
    assert labels.planned_d5_exit_date.notna().all()
    metrics = summarize(
        events.assign(
            signal_date=pd.to_datetime(events.signal_date).dt.date,
            entry_date=pd.to_datetime(events.entry_date).dt.date,
        ),
        tuple(date.fromisoformat(day) for day in result["signal_dates"]),
        set(),
    )
    assert not metrics["continuous_account_implemented"] and not metrics["recommendation_ready"]
    assert "max_drawdown" not in metrics


def test_resume_revalidates_completed_blocks_and_preserves_budget(inputs, monkeypatch):
    repository, root, evidence = inputs
    ready(inputs, "resume")

    def interrupt(update):
        if update.completed == 1:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        workflow.run_adaptive_short(
            repository, "resume", project_root=root, evidence=evidence, progress=interrupt
        )
    run = root / "outputs/adaptive_short_v1/resume"
    resources = json.loads((run / ".work/probe-resources.json").read_text())
    assert resources["elapsed_seconds"] > 0
    checkpoint = json.loads((run / ".work/probe/checkpoint.json").read_text())
    assert set(checkpoint["blocks"]) == {"2018-01"}
    first = (run / ".work/probe/blocks/2018-01/events.csv.gz").read_bytes()
    with pytest.raises(KeyboardInterrupt):
        workflow.run_adaptive_short(
            repository,
            "resume",
            project_root=root,
            evidence=evidence,
            progress=interrupt,
            resume=True,
        )
    newer = json.loads((run / ".work/probe-resources.json").read_text())
    assert newer["elapsed_seconds"] > resources["elapsed_seconds"]
    assert (run / ".work/probe/blocks/2018-01/events.csv.gz").read_bytes() == first
    repository.frames["raw.stock_daily"].loc[0, "close"] = 999
    # 第一行不在消费窗口，因此明确修改一个实际消费的前缀行。
    daily = repository.frames["raw.stock_daily"]
    daily.loc[daily.trade_date.eq(date(2017, 12, 15)), "close"] = 999
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(
            repository, "resume", project_root=root, evidence=evidence, resume=True
        )


def test_code_change_rejects_resume_before_new_blocks(inputs):
    repository, root, evidence = inputs
    ready(inputs, "identity")

    def interrupt(update):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        workflow.run_adaptive_short(
            repository, "identity", project_root=root, evidence=evidence, progress=interrupt
        )
    (root / "src/fixture.py").write_text("VERSION=2\n", "utf-8")
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(
            repository, "identity", project_root=root, evidence=evidence, resume=True
        )


def test_block_statistics_keep_known_zero_and_unknown_dates_distinct():
    days = tuple(pd.bdate_range("2018-01-01", periods=40).date)
    events = pd.DataFrame(columns=workflow.EVENT_COLUMNS)
    known = summarize(events, days, set())
    unknown = summarize(events, days, {days[1]})
    assert known["research_conclusion"] == "insufficient_evidence"
    assert known["cost_scenarios"]["10"]["matched"]["known_dates"] == 40
    assert unknown["research_conclusion"] == "input_limited"
    assert unknown["cost_scenarios"]["10"]["matched"]["known_dates"] == 39
    assert interval(pd.DataFrame({"signal_date": days, "value": 0.0}), "value") == [0.0, 0.0]


def test_prior_budget_exhaustion_publishes_normal_stop_without_reset(inputs):
    repository, root, evidence = inputs
    ready(inputs, "budget")
    run = root / "outputs/adaptive_short_v1/budget"
    (run / ".work/probe").mkdir()
    atomic_json(run / ".work/probe-resources.json", {"elapsed_seconds": 7201})
    result = workflow.run_adaptive_short(
        repository, "budget", project_root=root, evidence=evidence, resume=True
    )
    assert result["research_conclusion"] == "budget_exceeded"
    assert result["resources"]["elapsed_seconds"] >= 7201


def test_native_memory_observation_is_available_and_cumulative(tmp_path, monkeypatch):
    assert tree_rss() > 0
    from mystery_quant.research import adaptive_short_runtime as runtime

    monkeypatch.setattr(runtime, "tree_rss", lambda: 64 * 1024**2)
    with StageBudget(tmp_path, "probe", 100) as budget:
        budget.check()
    first = budget.snapshot()["elapsed_seconds"]
    with StageBudget(tmp_path, "probe", 100) as budget:
        budget.check()
    assert budget.snapshot()["elapsed_seconds"] > first


def test_temporary_duckdb_respects_registered_repository_schema(tmp_path):
    storage = DuckDBStorage(tmp_path / "offline.duckdb")
    storage.initialize()
    with storage.connect() as connection:
        upsert_records(
            connection,
            "raw.stock_daily",
            [("000001.SZ", date(2018, 1, 2), 10, *([None] * 8))],
        )
    repository = DuckDBRepository(storage)
    raw, observations, sources = read_raw(
        repository, date(2018, 1, 2), date(2018, 1, 2), lambda: None
    )
    assert len(raw["raw.stock_daily"]) == 1 and len(sources) == 6
    assert observations["raw.stock_st"].empty
    workflow._verify_sources(repository, sources, lambda: None)


@pytest.mark.parametrize("changed", ["raw", "observation"])
def test_temporary_duckdb_source_recheck_detects_real_changes(tmp_path, changed):
    storage = DuckDBStorage(tmp_path / "offline.duckdb")
    storage.initialize()
    day = date(2018, 1, 2)
    with storage.connect() as connection:
        upsert_records(connection, "raw.stock_daily", [("000001.SZ", day, 10, *([None] * 8))])
        upsert_records(
            connection,
            "meta.dataset_partition_observation",
            [
                (
                    "raw.stock_daily",
                    day,
                    "offline",
                    1,
                    1,
                    "rows_observed",
                    datetime(2026, 10, 13, tzinfo=UTC),
                )
            ],
        )
    repository = DuckDBRepository(storage)
    _, _, sources = read_raw(repository, day, day, lambda: None)
    workflow._verify_sources(repository, sources, lambda: None)
    _, market_sources = read_market(repository, (day,), day, day, lambda: None)
    workflow._verify_sources(repository, market_sources, lambda: None)
    with storage.connect() as connection:
        if changed == "raw":
            upsert_records(
                connection,
                "raw.stock_daily",
                [("000001.SZ", day, 11, *([None] * 5), 1, None, None)],
            )
        else:
            upsert_records(
                connection,
                "meta.dataset_partition_observation",
                [
                    (
                        "raw.stock_daily",
                        day,
                        "offline",
                        1,
                        1,
                        "empty_confirmed",
                        datetime(2026, 10, 13, tzinfo=UTC),
                    )
                ],
            )
    with pytest.raises(AdaptiveIdentityError, match=r"consumed .* content changed"):
        workflow._verify_sources(repository, sources, lambda: None)
    with pytest.raises(AdaptiveIdentityError, match=r"consumed .* content changed"):
        workflow._verify_sources(repository, market_sources, lambda: None)


def test_cli_has_only_frozen_surface_and_identity_exit_code():
    runner = CliRunner()
    result = runner.invoke(app, ["research", "adaptive-short", "probe", "--help"])
    assert result.exit_code == 0 and "--preflight-only" in result.output
    assert "--years" not in result.output and "--cutoff" not in result.output
    result = runner.invoke(app, ["research", "adaptive-short", "probe", "--research-id", "../bad"])
    assert result.exit_code == 2 and "identity_conflict" in result.output


def test_machine_contract_freezes_all_four_years_and_costs(inputs):
    _, root, evidence = inputs
    contract = frozen_contract(root, evidence)
    assert contract["years"] == (2018, 2020, 2022, 2024)
    assert contract["cost_bp"] == (10, 25) and contract["initial_cash_cents"] == 10_000_000
    assert contract["parameters"]["budgets"]["probe_seconds"] == 7200


@pytest.mark.parametrize(
    "limit,usage",
    [("rss", {"peak_tree_rss_bytes": 2 * 1024**3}), ("output", {"peak_output_bytes": 1024**3})],
)
def test_prior_peak_budget_cannot_be_ignored_on_resume(inputs, limit, usage):
    repository, root, evidence = inputs
    ready(inputs, limit)
    run = root / "outputs/adaptive_short_v1" / limit
    (run / ".work/probe").mkdir()
    atomic_json(run / ".work/probe-resources.json", usage)
    result = workflow.run_adaptive_short(
        repository, limit, project_root=root, evidence=evidence, resume=True
    )
    assert result["research_conclusion"] == "budget_exceeded"
    assert result["budget_reason"] == limit


def test_cross_month_proxy_and_features_match_full_prefix(inputs):
    repository, _, _ = inputs
    market, _ = read_market(
        repository, repository.dates, date(2017, 8, 1), date(2018, 2, 15), lambda: None
    )
    target = date(2018, 2, 12)
    full = month_features(
        repository, repository.dates, market, date(2018, 1, 1), target, lambda: None
    )[0]
    month = month_features(
        repository, repository.dates, market, date(2018, 2, 1), target, lambda: None
    )[0]
    left = full.loc[full.signal_date.eq(target)].reset_index(drop=True)
    right = month.loc[month.signal_date.eq(target)].reset_index(drop=True)
    pd.testing.assert_frame_equal(left, right)


def test_complete_four_year_synthetic_job_publishes_statistics_and_refuses_overwrite(inputs):
    repository, root, evidence = inputs
    ready(inputs, "complete")
    result = workflow.run_adaptive_short(
        repository, "complete", project_root=root, evidence=evidence
    )
    directory = Path(result["output_dir"])
    assert len(list((directory / "blocks").iterdir())) == 48
    assert (directory / "date-batches.csv.gz").is_file()
    assert result["cash_attribution_verified"] and result["history_seen_before"]
    assert not result["recommendation_ready"] and not result["continuous_account_implemented"]
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(repository, "complete", project_root=root, evidence=evidence)


@pytest.mark.parametrize(
    "failure,exit_code",
    [(None, 0), (KeyboardInterrupt, 130), (ValueError, 1), (AdaptiveIdentityError, 2)],
)
def test_cli_business_stop_and_errors_use_distinct_exit_codes(
    tmp_path, monkeypatch, failure, exit_code
):
    from mystery_quant.cli import adaptive_short_workflows as cli

    def execute(*args, **kwargs):
        if failure:
            raise failure("sensitive-do-not-log")
        return {
            "execution_status": "completed",
            "research_conclusion": "input_limited",
            "output_dir": str(tmp_path),
        }

    monkeypatch.setattr(cli, "resolve_project_path", lambda path: tmp_path / path)
    monkeypatch.setattr(cli, "run_adaptive_short", execute)
    result = CliRunner().invoke(
        app,
        [
            "research",
            "adaptive-short",
            "probe",
            "--research-id",
            "fake",
            "--preflight-only",
            "--no-progress",
        ],
    )
    assert result.exit_code == exit_code
    assert "sensitive-do-not-log" not in result.output
    assert all(
        "sensitive-do-not-log" not in path.read_text("utf-8")
        for path in (tmp_path / "outputs/adaptive_short_v1/fake/logs").glob("*.log")
    )


def test_compressed_write_stops_before_consuming_reserved_report_space(tmp_path, monkeypatch):
    from mystery_quant.research import adaptive_short_runtime as runtime

    monkeypatch.setattr(runtime, "tree_rss", lambda: 64 * 1024**2)
    monkeypatch.setattr(runtime, "directory_bytes", lambda root: 1024**3 - 65536 - 20)
    budget = StageBudget(tmp_path, "probe", 100)
    destination = tmp_path / "partial.csv.gz"
    with pytest.raises(runtime.AdaptiveBudgetExceeded):
        budget.write_csv(destination, pd.DataFrame({"value": np.arange(100)}))
    assert destination.stat().st_size <= 20 and budget.reason == "output"


def test_json_temporary_copy_cannot_exceed_output_budget(tmp_path, monkeypatch):
    from mystery_quant.research import adaptive_short_runtime as runtime

    monkeypatch.setattr(runtime, "tree_rss", lambda: 64 * 1024**2)
    monkeypatch.setattr(runtime, "directory_bytes", lambda root: 1024**3 - 65536 - 20)
    budget = StageBudget(tmp_path, "probe", 100)
    destination = tmp_path / "checkpoint.json"
    with pytest.raises(runtime.AdaptiveBudgetExceeded):
        budget.write_json(destination, {"fact": "too large to fit the remaining bytes"})
    assert not destination.exists() and budget.reason == "output"


def test_missing_resource_history_cannot_restart_resume_budget(inputs):
    repository, root, evidence = inputs
    ready(inputs, "journal")

    def interrupt(update):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        workflow.run_adaptive_short(
            repository, "journal", project_root=root, evidence=evidence, progress=interrupt
        )
    run = root / "outputs/adaptive_short_v1/journal"
    (run / ".work/probe-resources.json").unlink()
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_adaptive_short(
            repository, "journal", project_root=root, evidence=evidence, resume=True
        )
