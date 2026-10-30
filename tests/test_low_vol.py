"""Frozen low-volatility selection, endpoint economics and monthly recovery."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from test_adaptive_short_probe import inputs as inputs
from test_surge_v2_computation import CODE, session
from test_surge_v2_inputs import raw_frame

from mystery_quant.backtest.low_vol import EVENT_COLUMNS, replay_event
from mystery_quant.dataset.low_vol import WindowCache
from mystery_quant.research import low_vol_probe as workflow
from mystery_quant.research.adaptive_short_saved_review import read_json, verify_files
from mystery_quant.research.low_vol_statistics import summarize, validate_events
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError
from mystery_quant.strategies.adaptive_short import cash_flow
from mystery_quant.strategies.low_vol import LowVolIntent, freeze_intents


@pytest.fixture
def mini(inputs, monkeypatch):
    repository, root, _ = inputs
    repository.dates = tuple(d for d in repository.dates if d < date(2018, 4, 1))
    for key, frame in repository.frames.items():
        repository.frames[key] = frame.loc[frame.trade_date.isin(repository.dates)].copy()
    for key, frame in repository.observations.items():
        repository.observations[key] = frame.loc[frame.partition_date.isin(repository.dates)].copy()
    path = root / "src/mystery_quant/research/low_vol_probe.py"
    path.write_text("VERSION=1\n", "utf-8")
    monkeypatch.setattr(workflow, "YEARS", (2018,))
    return repository, root


def quality(repository, day=date(2018, 1, 31)):
    return WindowCache(repository, repository.dates, lambda: None).read(day)[0]


def test_temporal_isolation_historical_universe_and_frozen_budget(mini):
    repository, _ = mini
    before = quality(repository)
    intents = freeze_intents(before)
    assert intents and CODE in before.ts_code.to_list()
    for intent in intents:
        assert intent.quantity % 100 == 0
        assert (
            cash_flow(intent.limit_cents, intent.quantity, "buy", intent.signal_date)[0] <= 500000
        )
        assert (
            cash_flow(intent.limit_cents, intent.quantity + 100, "buy", intent.signal_date)[0]
            > 500000
        )
    for key in ("raw.stock_daily", "raw.stock_adj_factor"):
        frame = repository.frames[key]
        columns = ["open", "close", "amount"] if key.endswith("daily") else ["adj_factor"]
        frame.loc[frame.trade_date.gt(date(2018, 1, 31)), columns] = 999999
    pd.testing.assert_frame_equal(before, quality(repository))
    assert intents == freeze_intents(quality(repository))
    assert all(
        call[0] not in ("raw.stock_basic", "raw.stock_daily_basic") for call in repository.calls
    )


@pytest.mark.parametrize(
    "missing,loss", [("daily", 2), ("factor", 2), ("amount", 1), ("suspended", 1)]
)
def test_adjacent_returns_do_not_compress_gaps_or_suspension(mini, missing, loss):
    repository, _ = mini
    before = quality(repository).set_index("ts_code").loc[CODE]
    day = date(2018, 1, 10)
    if missing == "suspended":
        repository.frames["raw.stock_suspend"] = raw_frame(
            "raw.stock_suspend",
            [{"ts_code": CODE, "trade_date": day, "suspend_type": "S", "suspend_timing": None}],
        )
    else:
        key = "raw.stock_adj_factor" if missing == "factor" else "raw.stock_daily"
        frame = repository.frames[key]
        match = frame.trade_date.eq(day) & frame.ts_code.eq(CODE)
        if missing == "daily":
            repository.frames[key] = frame.loc[~match]
        else:
            frame.loc[match, "adj_factor" if missing == "factor" else "amount"] = np.nan
    after = quality(repository).set_index("ts_code").loc[CODE]
    assert after.valid_returns == before.valid_returns - loss
    assert after.missing_returns == before.missing_returns + loss
    assert after.volatility > 0


def test_sample_std_liquidity_same_qualification_and_ties(mini):
    repository, _ = mini
    daily = repository.frames["raw.stock_daily"]
    stock = daily.loc[daily.ts_code.eq(CODE)].set_index("trade_date").close
    expected = stock.loc[: date(2018, 1, 31)].tail(127).pct_change(fill_method=None).std(ddof=1)
    result = quality(repository).set_index("ts_code")
    assert result.loc[CODE, "volatility"] == pytest.approx(expected)
    assert result.loc[CODE, "amount_median_yuan"] == 60000000
    assert result.loc["000002.SZ", "quality_reason"] == "nonpositive_volatility"
    assert result.loc[CODE, "low_vol_rank"] == result.loc[CODE, "liquidity_rank"] == 1
    source = daily.loc[daily.ts_code.eq(CODE)].copy()
    source["ts_code"] = "000002.SZ"
    repository.frames["raw.stock_daily"] = pd.concat(
        [daily.loc[daily.ts_code.ne("000002.SZ")], source]
    )
    tied = quality(repository).set_index("ts_code")
    assert tied.loc[CODE, "low_vol_rank"] == 1
    assert tied.loc["000002.SZ", "low_vol_rank"] == 2


DAYS = tuple(pd.bdate_range("2024-01-31", periods=25).date)


def order(**changes):
    return replace(LowVolIntent("test", DAYS[0], CODE, "low_vol", 10, 1, 1010, 400), **changes)


def run_event(**changes):
    sessions = {day: session(day) for day in DAYS[1:]}
    sessions.update(changes.pop("sessions", {}))
    return replay_event(
        changes.pop("intent", order()), changes.pop("calendar", DAYS), sessions.__getitem__
    )


@pytest.mark.parametrize("bp", [10, 25])
def test_cross_month_t21_costs_and_factor_proxy(bp):
    row, records = run_event(
        intent=order(cost_bp=bp),
        sessions={DAYS[21]: session(DAYS[21], factor=Decimal(2), open_price=500, down=400)},
    )
    assert row["price_repair_label"] == pytest.approx(0)
    assert row["entry_date"] == DAYS[1] and row["exit_date"] == DAYS[21]
    assert row["holding_open_intervals"] == 20 and len(records) == 2
    assert row["endpoint_factor_changed"]
    assert row["buy_fee_components"]["commission"] == 500
    assert row["cost_adjusted_proxy"] == pytest.approx(
        row["price_repair_label"] - row["cash_fee_ratio"] - row["impact_ratio"]
    )
    validate_events(pd.DataFrame([row], columns=EVENT_COLUMNS))


def test_retry_unknown_cannot_disappear_and_unresolved_is_not_unmatured():
    row, _ = run_event(sessions={DAYS[21]: session(DAYS[21], opening="blocked")})
    assert row["exit_date"] == DAYS[22] and row["blocked_days"] == 1
    assert row["exit_delay_sessions"] == 1 and row["status"] == "proxy_computable"
    row, _ = run_event(sessions={DAYS[21]: session(DAYS[21], opening="unknown")})
    assert row["exit_date"] == DAYS[22] and row["status"] == "exit_unknown"
    assert row["cost_adjusted_proxy"] is None and row["unknown_exit_days"] == 1
    row, _ = run_event(
        calendar=DAYS[:22], sessions={DAYS[21]: session(DAYS[21], opening="blocked")}
    )
    assert row["status"] == "exit_unresolved"
    row, _ = run_event(calendar=DAYS[:20])
    assert row["status"] == "right_censored" and row["planned_exit_date"] is None


def test_frozen_limit_unaffordable_and_missing_factor():
    row, _ = run_event(sessions={DAYS[1]: session(DAYS[1], open_price=1020)})
    assert row["status"] == "not_bought" and row["quantity"] == 400
    row, records = run_event(intent=order(quantity=0))
    assert row["status"] == "unaffordable" and records == []
    value = session(DAYS[1])
    value = replace(value, bars={CODE: replace(value.bars[CODE], adj_factor=None)})
    row, _ = run_event(sessions={DAYS[1]: value})
    assert row["status"] == "label_unknown" and row["cost_adjusted_proxy"] is None


def test_pause_resume_negative_small_sample_and_month_denominators(mini):
    repository, root = mini
    full = workflow.run_low_vol(repository, "full", project_root=root)
    partial = workflow.run_low_vol(
        repository,
        "resume",
        project_root=root,
        progress=lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    assert partial["execution_status"] == "interrupted" and partial["completed_months"] == 1
    (root / "README.md").write_text("documentation changed", "utf-8")
    completed = workflow.run_low_vol(repository, "resume", project_root=root, resume=True)
    metrics = read_json(Path(full["output_dir"]) / "metrics.json")
    assert metrics == read_json(Path(completed["output_dir"]) / "metrics.json")
    assert metrics["coverage"]["planned_months"] == 12
    assert metrics["coverage"]["signal_dates"] == 3
    assert metrics["research_conclusion"] == "not_supported"
    assert completed["resources"]["elapsed_seconds"] >= partial["resources"]["elapsed_seconds"]
    verify_files(
        Path(completed["output_dir"]),
        read_json(Path(completed["output_dir"]) / "manifest.json")["files"],
    )
    assert all(call[0] != "raw.stock_daily_basic" for call in repository.calls)
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_low_vol(repository, "full", project_root=root)


@pytest.mark.parametrize("change", ["block", "code", "input"])
def test_resume_rejects_corruption_and_source_changes(mini, monkeypatch, change):
    repository, root = mini
    hint = {"revision": 1}
    monkeypatch.setattr(repository, "get_source_identity", lambda: dict(hint), raising=False)
    workflow.run_low_vol(
        repository,
        "broken",
        project_root=root,
        progress=lambda _: (_ for _ in ()).throw(KeyboardInterrupt()),
    )
    if change == "block":
        (root / "outputs/low_vol_v1/broken/.work/probe/blocks/2018-01/events.csv.gz").write_bytes(
            b"bad"
        )
    elif change == "code":
        (root / "src/mystery_quant/research/low_vol_probe.py").write_text("VERSION=2", "utf-8")
    else:
        repository.frames["raw.stock_daily"]["close"] = 999
        hint["revision"] = 2
    with pytest.raises(AdaptiveIdentityError):
        workflow.run_low_vol(repository, "broken", project_root=root, resume=True)
    assert not (root / "outputs/low_vol_v1/broken/probe").exists()


def test_preflight_without_announcements_and_unknown_selection(mini):
    repository, root = mini
    repository.observations["raw.stock_st"] = repository.observations["raw.stock_st"].iloc[:0]
    result = workflow.run_low_vol(repository, "preflight", project_root=root, preflight_only=True)
    assert result["execution_status"] == "completed" and not result["can_start_probe"]
    assert result["samples"][0]["selection_known"] is False


def test_unknown_denominator_and_cash_do_not_create_event_returns():
    known, _ = run_event()
    unknown = {
        **known,
        "event_id": "unknown",
        "variant": "liquidity",
        "status": "exit_unknown",
        "cost_adjusted_proxy": None,
        "batch_proxy_contribution": None,
    }
    month = {"month": "2024-01", "year": 2024, "signal_date": str(DAYS[0]), "selection_known": True}
    metrics, batches = summarize(pd.DataFrame([known, unknown], columns=EVENT_COLUMNS), [month])
    assert metrics["cost_scenarios"]["10"]["paired"]["known_dates"] == 0
    assert batches.iloc[0].liquidity_unknown_events == 1
    assert pd.isna(batches.iloc[0].liquidity_batch)
    cash = {**unknown, "status": "not_bought"}
    metrics, batches = summarize(pd.DataFrame([known, cash], columns=EVENT_COLUMNS), [month])
    assert batches.iloc[0].liquidity_batch == 0
    assert metrics["cost_scenarios"]["10"]["liquidity"]["net_mean"] is None


def test_cli_help_registers_independent_command():
    from typer.testing import CliRunner

    from mystery_quant.cli.main import app

    result = CliRunner().invoke(app, ["research", "low-vol", "probe", "--help"])
    assert result.exit_code == 0 and "--research-id" in result.stdout


def test_missing_raw_publishes_limited_report_without_cash_fabrication(mini):
    repository, root = mini
    repository.frames["raw.stock_daily"] = repository.frames["raw.stock_daily"].iloc[:0]
    result = workflow.run_low_vol(repository, "empty", project_root=root)
    assert result["execution_status"] == "completed"
    assert result["research_conclusion"] == "not_evaluable"
    metrics = read_json(Path(result["output_dir"]) / "metrics.json")
    assert metrics["coverage"]["intents_all_costs"] == 0
    assert metrics["cost_scenarios"]["10"]["paired"]["known_dates"] == 0


def test_slot_quantity_reserves_minimum_fee_and_never_redistributes():
    candidates = pd.DataFrame(
        [
            {
                "signal_date": DAYS[0],
                "ts_code": CODE,
                "close": 49.51,
                "low_vol_rank": 1,
                "liquidity_rank": 1,
            },
            {
                "signal_date": DAYS[0],
                "ts_code": "600001.SH",
                "close": 100,
                "low_vol_rank": 2,
                "liquidity_rank": 2,
            },
        ]
    )
    intents = freeze_intents(candidates)
    assert len(intents) == 8
    # 100 shares at the frozen 50-yuan limit exhaust the slot before commission.
    assert all(intent.quantity == 0 for intent in intents)


def test_current_pressure_pauses_then_recovers(mini, monkeypatch):
    from mystery_quant.research import adaptive_short_runtime as runtime

    repository, root = mini
    monkeypatch.setattr(runtime, "tree_rss", lambda: 3 * 1024**3)
    result = workflow.run_low_vol(repository, "pressure", project_root=root, preflight_only=True)
    assert result["execution_status"] == "paused" and result["reason"] == "rss"
    monkeypatch.setattr(runtime, "tree_rss", lambda: 1024**2)
    result = workflow.run_low_vol(
        repository, "pressure", project_root=root, preflight_only=True, resume=True
    )
    assert result["execution_status"] == "completed"


def test_calendar_month_cache_does_not_reread_overlap(mini):
    repository, _ = mini
    cache = WindowCache(repository, repository.dates, lambda: None)
    cache.read(date(2018, 1, 31))
    calls = len(repository.calls)
    cached, _, _ = cache.read(date(2018, 2, 28))
    new_daily_calls = [call for call in repository.calls[calls:] if call[0] == "raw.stock_daily"]
    assert len(new_daily_calls) == 1
    pd.testing.assert_frame_equal(cached, quality(repository, date(2018, 2, 28)))


def test_bootstrap_keeps_years_separate_and_missing_positions():
    from mystery_quant.research.low_vol_statistics import _interval

    batches = pd.DataFrame(
        [
            {"year": year, "month": f"{year}-{month:02}", "gain": gain}
            for year, gain in ((2018, -1.0), (2020, 1.0))
            for month in range(1, 13)
        ]
    )
    interval = _interval(batches, "gain")
    assert interval["low"] == interval["high"] == 0
    assert interval["valid_resamples"] == 2000
    batches.loc[batches.year.eq(2018), "gain"] = np.nan
    interval = _interval(batches, "gain")
    assert interval["low"] == interval["high"] == 1
