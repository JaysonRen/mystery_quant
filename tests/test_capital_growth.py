"""Offline capital-growth contract, causality, accounts and workflow acceptance."""

from dataclasses import asdict, replace
from datetime import date, datetime
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from mystery_quant.backtest.capital_growth import GrowthDayLedger, mark_close, match_window
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.capital_growth import GrowthInputs
from mystery_quant.dataset.capital_growth_artifacts import (
    clean,
    read_json,
    restore_state,
    seal,
    verify,
    write_csv,
    write_json,
)
from mystery_quant.factors.capital_growth import build_features
from mystery_quant.selection.capital_growth_account import (
    ACCOUNT_COLUMNS,
    accept_account,
    create_account_template,
    load_account,
)
from mystery_quant.selection.capital_growth_contract import (
    CANDIDATES,
    FEATURES,
    SOURCE_FIELDS,
    TZ,
    GrowthAccountState,
    GrowthContract,
    GrowthError,
    GrowthWindowEvent,
)
from mystery_quant.strategies.capital_growth import (
    fees,
    freeze_plan,
    quantity_for_budget,
    rank_candidates,
)

CODE = "600001.SH"


class FakeGrowthRepository:
    def __init__(self, count=160, codes=(CODE, "300001.SZ", "688001.SH"), start="2019-01-01"):
        self.dates = tuple(pd.bdate_range(start, periods=count).date)
        self.frames, self.observations, self.calls = {}, {}, []
        for dataset in SOURCE_FIELDS:
            rows = []
            if dataset not in ("raw.stock_st", "raw.stock_suspend"):
                for i, day in enumerate(self.dates):
                    for n, code in enumerate(codes):
                        price = 10 + i * 0.01 + n
                        rows.append(
                            dict(
                                ts_code=code,
                                trade_date=day,
                                open=price,
                                high=price + 0.05,
                                low=price - 0.05,
                                close=price,
                                pre_close=price - 0.01,
                                amount=60000,
                                adj_factor=1,
                                turnover_rate=2,
                                turnover_rate_f=3,
                                volume_ratio=1,
                                circ_mv=100000,
                                pe_ttm=10,
                                pb=2,
                                dv_ttm=1,
                                rsi_hfq_12=60,
                                macd_hfq=0.3,
                                close_hfq=price,
                                up_limit=price * 1.1,
                                down_limit=price * 0.9,
                            )
                        )
            self.frames[dataset] = pd.DataFrame(rows).reindex(
                columns=get_table_schema(dataset).column_names
            )
            self.observations[dataset] = pd.DataFrame(
                [
                    dict(
                        dataset=dataset,
                        partition_date=d,
                        observation_status=("empty_confirmed" if not rows else "rows_observed"),
                    )
                    for d in self.dates
                ]
            ).reindex(columns=get_table_schema("meta.dataset_partition_observation").column_names)

    def get_raw(self, dataset, start_date, end_date, ts_code=None):
        self.calls.append((dataset, start_date, end_date, ts_code))
        frame = self.frames[dataset]
        mask = frame.trade_date.between(start_date, end_date)
        if ts_code:
            mask &= frame.ts_code.eq(ts_code)
        return frame.loc[mask].copy()

    def get_partition_observations(self, dataset, start_date=None, end_date=None):
        frame = self.observations[dataset]
        return frame.loc[frame.partition_date.between(start_date, end_date)].copy()

    def get_trading_dates(self, start_date=None, end_date=None):
        return tuple(
            d
            for d in self.dates
            if (start_date is None or d >= start_date) and (end_date is None or d <= end_date)
        )


def ranked(day=date(2024, 1, 2)):
    frame = pd.DataFrame(
        [
            dict(
                signal_date=day,
                ts_code=CODE,
                close=10,
                factor=1,
                atr20=0.1,
                atr20_ratio=0.01,
                ma20_distance=0.1,
                eligible=True,
                expected_return=0.1,
                q10_return=-0.02,
                horizon=5,
                model_id="test",
                market_breadth_60d=0.7,
                market_return_20d=0.05,
                risk_status="clear",
                suspension_status="clear",
            )
        ]
    )
    return rank_candidates(frame, 5_000_000, day, "base")


def initial():
    return GrowthAccountState(5_000_000, 5_000_000, 5_000_000, last_nav_cents=5_000_000)


def event(day=date(2024, 1, 3), phase="open", **values):
    return replace(
        GrowthWindowEvent(day, phase, CODE, 1000, 1000, 1100, 900, "clear", "clear", Decimal(1)),
        **values,
    )


def test_dictionary_temporal_isolation_and_units():
    repo = FakeGrowthRepository()
    reader = GrowthInputs(repo, repo.dates, repo.dates[-1])
    days = (repo.dates[125],)
    before = reader.signals(days)
    features, quality, market, _ = before
    assert tuple(features.columns[2:]) == FEATURES and len(FEATURES) == 48
    assert len(set(FEATURES)) == 48 and len(CANDIDATES) == 9
    assert quality.eligible.all()
    row = features.loc[features.ts_code.eq(CODE)].iloc[0]
    assert row.return_120d == pytest.approx(11.25 / 10.05 - 1)
    assert row.log_median_amount_20d == pytest.approx(np.log1p(60_000_000))
    assert row.turnover_rate == 0.02 and row.earnings_yield == 0.1
    assert market.breadth_numerator.iloc[0] == 3
    for frame in repo.frames.values():
        cols = [c for c in frame.select_dtypes("number").columns if c != "trade_date"]
        frame.loc[frame.trade_date.gt(days[0]), cols] = 999999
    for a, b in zip(before, reader.signals(days), strict=True):
        pd.testing.assert_frame_equal(a, b)


def test_gaps_missing_values_and_factor_scale():
    repo = FakeGrowthRepository()
    day = repo.dates[130]
    before = build_features(repo.frames, repo.observations, repo.dates, (day,))
    repo.frames["raw.stock_adj_factor"].adj_factor *= 3
    after = build_features(repo.frames, repo.observations, repo.dates, (day,))
    pd.testing.assert_frame_equal(before[0], after[0], check_exact=False, atol=1e-12, rtol=1e-12)
    frame = repo.frames["raw.stock_daily"]
    repo.frames["raw.stock_daily"] = frame.loc[
        ~(frame.ts_code.eq(CODE) & frame.trade_date.eq(repo.dates[120]))
    ]
    quality = build_features(repo.frames, repo.observations, repo.dates, (day,))[1]
    assert not quality.loc[quality.ts_code.eq(CODE), "eligible"].iloc[0]


def test_labels_exclude_entry_gap_and_keep_censored_rows():
    repo = FakeGrowthRepository()
    reader = GrowthInputs(repo, repo.dates, repo.dates[-1])
    keys = pd.DataFrame({"signal_date": [repo.dates[130], repo.dates[-2]], "ts_code": [CODE] * 2})
    labels = reader.labels(keys)
    row = labels.iloc[0]
    assert row.entry_date == repo.dates[131] and row.exit_date == repo.dates[136]
    assert row.price_return == pytest.approx(11.36 / 11.31 - 1)
    assert labels.iloc[-1].label_status == "right_censored"
    assert len(labels) == 6


@pytest.mark.parametrize(
    "code,maximum,expected", [(CODE, 201, 200), ("688001.SH", 201, 201), ("688001.SH", 199, 0)]
)
def test_board_quantities_and_costs(code, maximum, expected):
    q = quantity_for_budget(
        code, 1000, 10_000_000, 10_000_000, 100_000, 0.05, date(2024, 1, 2), maximum=maximum
    )
    assert q == expected
    assert fees(1000000, "sell", date(2024, 1, 2)) == dict(
        commission=500, transfer=10, stamp=500, impact=0
    )
    assert fees(1000000, "sell", date(2021, 1, 2))["stamp"] == 1000


def test_proxy_units_cash_and_checkpoint_roundtrip():
    state, day = initial(), date(2024, 1, 3)
    plan = freeze_plan(state, ranked(), date(2024, 1, 2), day, "base")
    ledger = GrowthDayLedger()
    match_window(state, plan, {CODE: event()}, "base", 1, ledger, day, "open")
    assert CODE in state.positions
    position = state.positions[CODE]
    assert state.cash_cents == 5_000_000 - position.entry_cost_cents
    restored = restore_state(clean(asdict(state)))
    assert restored == state
    state.exit_queue[CODE] = ["horizon"]
    later = date(2024, 1, 4)
    match_window(
        state, None, {CODE: event(later, factor=Decimal("1.1"))}, "base", 2, ledger, later, "open"
    )
    assert not state.positions
    sell = ledger.rows["fills"][-1]
    assert Decimal(sell["quantity"]) == Decimal(position.entry_quantity) * Decimal("1.1")
    assert sum(r["delta"] for r in ledger.rows["cash-ledger"]) == state.cash_cents - 5_000_000


@pytest.mark.parametrize(
    "change,status",
    [
        ({"quote_cents": 1100}, "not_submitted"),
        ({"suspension_status": "unknown"}, "execution_unknown"),
        ({"quote_cents": None}, "execution_unknown"),
        ({"suspension_status": "blocked"}, "not_filled"),
    ],
)
def test_unknown_and_blocked_not_zero_returns(change, status):
    state = initial()
    plan = freeze_plan(state, ranked(), date(2024, 1, 2), date(2024, 1, 3), "base")
    ledger = GrowthDayLedger()
    match_window(state, plan, {CODE: event(**change)}, "base", 1, ledger, date(2024, 1, 3), "open")
    assert ledger.rows["orders"][0]["status"] == status
    assert state.path_unknown == (status == "execution_unknown")


def test_unknown_nav_and_permanent_risk_pause():
    state = initial()
    plan = freeze_plan(state, ranked(), date(2024, 1, 2), date(2024, 1, 3), "base")
    ledger = GrowthDayLedger()
    match_window(state, plan, {CODE: event()}, "base", 1, ledger, date(2024, 1, 3), "open")
    mark_close(state, pd.DataFrame(), date(2024, 1, 3), 1, ledger, "base")
    assert state.last_nav_cents is None and state.nav_gap
    state.last_nav_cents = 4_000_000
    frozen = freeze_plan(state, ranked(), date(2024, 1, 3), date(2024, 1, 4), "base")
    assert state.paused and not frozen.buys and CODE in frozen.exits


def test_manifest_preserves_immutable_completed_files(tmp_path):
    write_json(tmp_path / "contract.json", GrowthContract().payload())
    seal(tmp_path)
    verify(tmp_path)
    (tmp_path / "contract.json").write_text("{}", "utf-8")
    with pytest.raises(GrowthError):
        verify(tmp_path)


def account_inputs(directory, day="2024-01-02", **changes):
    directory.mkdir(parents=True, exist_ok=True)
    account = dict(
        account_id="manual",
        as_of_date=day,
        captured_at=day + "T20:00:01+08:00",
        cash_total_yuan="50000",
        cash_available_yuan="50000",
        reported_nav_yuan="50000",
        net_external_flow_yuan="0",
        reconcile_note="",
        risk_action="none",
    )
    account.update(changes)
    for name, columns in ACCOUNT_COLUMNS.items():
        pd.DataFrame([account] if name == "account" else [], columns=columns).to_csv(
            directory / f"{name}.csv", index=False, encoding="utf-8-sig"
        )


def test_manual_snapshot_idempotence_flows_and_unexplained_adjustments(tmp_path):
    inputs, accepted = tmp_path / "input", tmp_path / "accounts"
    account_inputs(inputs)
    first = load_account(inputs, tmp_path / "run1", date(2024, 1, 2), accepted, {})
    assert first["status"] == "valid"
    accept_account(first, accepted, "one")
    again = load_account(inputs, tmp_path / "run2", date(2024, 1, 2), accepted, {})
    assert again["idempotent"]
    account_inputs(
        inputs,
        "2024-01-03",
        cash_total_yuan="60000",
        cash_available_yuan="60000",
        reported_nav_yuan="60000",
        net_external_flow_yuan="10000",
    )
    flowed = load_account(inputs, tmp_path / "run3", date(2024, 1, 3), accepted, {})
    assert flowed["status"] == "valid" and Decimal(flowed["unit_nav"]) == 1
    accept_account(flowed, accepted, "two")
    account_inputs(
        inputs,
        "2024-01-04",
        cash_total_yuan="61000",
        cash_available_yuan="61000",
        reported_nav_yuan="61000",
    )
    bad = load_account(inputs, tmp_path / "run4", date(2024, 1, 4), accepted, {})
    assert bad["status"] == "reconciliation_required"
    assert read_json(accepted / "manual/accepted/current.json")["as_of_date"] == "2024-01-03"


def test_projected_temporary_duckdb_feature_account_pipeline(tmp_path):
    from mystery_quant.config import Settings
    from mystery_quant.data.repository import DuckDBRepository
    from mystery_quant.data.storage import DuckDBStorage, transaction

    fake = FakeGrowthRepository(count=140, codes=(CODE,))
    storage = DuckDBStorage.from_settings(
        Settings(_env_file=None, db_path=tmp_path / "growth.duckdb")
    )
    storage.initialize()
    with storage.connect() as connection, transaction(connection):
        for dataset, frame in fake.frames.items():
            if not frame.empty:
                storage.upsert_frame(connection, dataset, frame)
        observations = pd.concat(fake.observations.values(), ignore_index=True)
        observations["run_id"] = "offline"
        observations["observed_at"] = datetime(2024, 1, 1, tzinfo=TZ)
        storage.upsert_frame(connection, "meta.dataset_partition_observation", observations)
    repo = DuckDBRepository(storage)
    with repo.read_guard():
        reader = GrowthInputs(repo, fake.dates, fake.dates[-1])
        _, quality, _, signals = reader.signals((fake.dates[-2],))
        assert quality.eligible.all()
        features = ranked(fake.dates[-2])
        features["close"] = signals.close.iloc[0]
        features = rank_candidates(features, 5_000_000, fake.dates[-2], "base")
        state = initial()
        plan = freeze_plan(state, features, fake.dates[-2], fake.dates[-1], "base")
        ledger = GrowthDayLedger()
        endpoints = reader.events(fake.dates[-1], {CODE}, "open")
        match_window(state, plan, endpoints, "base", 139, ledger, fake.dates[-1], "open")
        assert CODE in state.positions
        mark_close(state, signals, fake.dates[-1], 139, ledger, "base")
        assert state.last_nav_cents is not None
    projection = repo.get_raw_fields(
        "raw.stock_daily", fake.dates[-1], fake.dates[-1], ("ts_code", "trade_date", "close")
    )
    assert tuple(projection.columns) == ("ts_code", "trade_date", "close")
    with pytest.raises(ValueError):
        repo.get_raw_fields(
            "raw.stock_daily",
            fake.dates[-1],
            fake.dates[-1],
            ("close; DROP TABLE raw.stock_daily",),
        )


def test_manual_partial_fills_fee_supplement_and_current_quote_revalidation(tmp_path):
    inputs, accepted = tmp_path / "input", tmp_path / "accounts"
    account_inputs(inputs)
    first = load_account(inputs, tmp_path / "one", date(2024, 1, 2), accepted, {})
    accept_account(first, accepted, "one")
    account_inputs(inputs, "2024-01-03", cash_total_yuan="49000", cash_available_yuan="48000")
    position = dict(
        ts_code=CODE,
        quantity=100,
        sellable_quantity=0,
        cost_price_yuan="10",
        first_entry_date="2024-01-03",
    )
    fill = dict(
        fill_id="f1",
        order_id="o1",
        executed_at="2024-01-03T09:35:00+08:00",
        ts_code=CODE,
        side="buy",
        quantity=100,
        price_yuan="10",
        commission_yuan="",
        transfer_fee_yuan="",
        stamp_tax_yuan="",
    )
    order = dict(
        order_id="o1",
        ts_code=CODE,
        side="buy",
        submitted_at="2024-01-03T09:30:00+08:00",
        limit_price_yuan="10",
        remaining_quantity=100,
        reserved_cash_yuan="1000",
        status="pending_cancel",
    )
    for name, rows in (("positions", [position]), ("fills", [fill, fill]), ("orders", [order])):
        pd.DataFrame(rows, columns=ACCOUNT_COLUMNS[name]).to_csv(
            inputs / f"{name}.csv", index=False
        )
    partial = load_account(inputs, tmp_path / "two", date(2024, 1, 3), accepted, {CODE: 1000})
    assert partial["status"] == "valid" and not partial["fees_complete"]
    assert len(partial["fills"]) == 1 and partial["cash_available_cents"] == 4_800_000
    assert partial["positions"][0]["next_sellable_quantity"] == 100
    accept_account(partial, accepted, "two")
    changed_quote = load_account(
        inputs, tmp_path / "three", date(2024, 1, 3), accepted, {CODE: 1100}
    )
    assert changed_quote["status"] == "reconciliation_required"
    account_inputs(
        inputs,
        "2024-01-04",
        cash_total_yuan="48995",
        cash_available_yuan="48995",
        reported_nav_yuan="49995",
    )
    position["sellable_quantity"] = 100
    fill.update(commission_yuan="5", transfer_fee_yuan="0", stamp_tax_yuan="0")
    for name, rows in (("positions", [position]), ("fills", [fill])):
        pd.DataFrame(rows, columns=ACCOUNT_COLUMNS[name]).to_csv(
            inputs / f"{name}.csv", index=False
        )
    supplemented = load_account(inputs, tmp_path / "four", date(2024, 1, 4), accepted, {CODE: 1000})
    assert supplemented["status"] == "valid" and supplemented["fees_complete"]
    assert supplemented["fee_correction_cents"] == 500
    assert supplemented["unit_nav"] == "0.9999"


def test_manual_same_day_nav_correction_keeps_flows_and_risk_visible(tmp_path):
    inputs, accepted = tmp_path / "input", tmp_path / "accounts"
    account_inputs(inputs)
    accept_account(
        load_account(inputs, tmp_path / "one", date(2024, 1, 2), accepted, {}), accepted, "one"
    )
    account_inputs(
        inputs,
        "2024-01-03",
        cash_total_yuan="60000",
        cash_available_yuan="60000",
        reported_nav_yuan="60000",
        net_external_flow_yuan="10000",
    )
    accept_account(
        load_account(inputs, tmp_path / "two", date(2024, 1, 3), accepted, {}), accepted, "two"
    )
    account_inputs(
        inputs,
        "2024-01-03",
        cash_total_yuan="52000",
        cash_available_yuan="52000",
        reported_nav_yuan="52000",
        net_external_flow_yuan="10000",
        reconcile_note="broker correction",
    )
    corrected = load_account(inputs, tmp_path / "three", date(2024, 1, 3), accepted, {})
    assert corrected["status"] == "valid"
    assert Decimal(corrected["unit_nav"]) == Decimal("0.84") and corrected["paused"]


def test_account_template_has_no_assumed_assets_or_overwrite(tmp_path):
    directory = create_account_template(tmp_path / "input", "manual", date(2024, 1, 2))
    for name, columns in ACCOUNT_COLUMNS.items():
        frame = pd.read_csv(directory / f"{name}.csv", keep_default_na=False)
        assert tuple(frame.columns) == columns
        assert len(frame) == (1 if name == "account" else 0)
    assert pd.read_csv(directory / "account.csv").cash_total_yuan.isna().all()
    with pytest.raises(FileExistsError):
        create_account_template(directory, "manual", date(2024, 1, 3))


@pytest.mark.parametrize("tamper", ["units", "intermediate_cash"])
def test_saved_review_links_each_daily_balance_to_actual_fill_ledger(tmp_path, tamper):
    from mystery_quant.backtest.capital_growth import TABLE_COLUMNS
    from mystery_quant.research.capital_growth import _validate_account

    state, day = initial(), date(2024, 1, 3)
    plan = freeze_plan(state, ranked(), date(2024, 1, 2), day, "base")
    first, second = GrowthDayLedger(), GrowthDayLedger()
    match_window(state, plan, {CODE: event()}, "base", 1, first, day, "open")
    quote = pd.DataFrame([dict(ts_code=CODE, close=10.0, factor=1.0, atr20=0.1)])
    mark_close(state, quote, day, 1, first, "base")
    mark_close(state, quote, date(2024, 1, 4), 2, second, "base")
    tables = {
        name: pd.DataFrame(first.rows[name] + second.rows[name], columns=columns)
        for name, columns in TABLE_COLUMNS.items()
    }
    for name, frame in tables.items():
        write_csv(tmp_path / f"{name}.csv.gz", frame)
    _validate_account(tmp_path, 5_000_000, "base")
    if tamper == "units":
        frame = tables["positions"]
        frame.loc[0, "units"] = str(Decimal(frame.loc[0, "units"]) * 2)
        frame.loc[0, "value_cents"] *= 2
        tables["daily-nav"].loc[0, "market_value_cents"] *= 2
        tables["daily-nav"].loc[0, "nav_cents"] += frame.loc[0, "value_cents"] // 2
    else:
        tables["daily-nav"].loc[0, "cash_cents"] += 1
        tables["daily-nav"].loc[0, "nav_cents"] += 1
    for name, frame in tables.items():
        write_csv(tmp_path / f"{name}.csv.gz", frame)
    with pytest.raises(GrowthError):
        _validate_account(tmp_path, 5_000_000, "base")
