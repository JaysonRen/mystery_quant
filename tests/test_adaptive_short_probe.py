"""Synthetic repository, temporal isolation, atomic publication and recovery tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd
import pytest
from test_surge_v2_inputs import FakeRepository, raw_frame

from mystery_quant.data.schemas import get_table_schema
from mystery_quant.dataset.adaptive_short import month_features, read_market, read_raw
from mystery_quant.factors.adaptive_short import market_daily, market_features
from mystery_quant.selection.adaptive_short import freeze_candidates
from mystery_quant.selection.adaptive_short_contract import (
    SOURCE_FIELDS,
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
    path = tmp_path / "src/mystery_quant/research/adaptive_short_probe.py"
    path.parent.mkdir(parents=True)
    path.write_text("VERSION=2\n", "utf-8")
    return Repository(days, frames, observations), tmp_path, None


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
