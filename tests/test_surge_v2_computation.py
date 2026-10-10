"""Hand-calculated v2 features, frozen queues and daily execution counterexamples."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest
from test_surge_v2_inputs import repository as repository

from mystery_quant.backtest.surge_v2_account import SurgeV2AccountState, run_surge_v2_account
from mystery_quant.dataset.surge_v2_events import build_surge_v2_execution_rows, execution_sessions
from mystery_quant.dataset.surge_v2_labels import replay_surge_v2_event
from mystery_quant.factors.surge_v2_features import FEATURE_COLUMNS, build_surge_v2_features
from mystery_quant.research.surge_v2_metrics import label_surge_v2_account
from mystery_quant.research.surge_v2_statistics import (
    freeze_surge_v2_controls,
    replay_surge_v2_controls,
    surge_v2_matched_statistics,
)
from mystery_quant.selection.surge_v2_contract import SurgeV2Contract
from mystery_quant.selection.surge_v2_rules import (
    build_surge_v2_candidates,
    build_surge_v2_splits,
    percentile,
    purge_surge_v2_labels,
    surge_v2_recipes,
)
from mystery_quant.strategies.surge_v2_policy import (
    SurgeV2AccountLimits,
    SurgeV2BarEvent,
    SurgeV2Intent,
    SurgeV2OpenEvent,
    SurgeV2Session,
    cash_flow,
    check_v2_open,
    effective_price,
    maximum_quantity,
    raw_price_cents,
)
from mystery_quant.strategies.swing_policy import OpenEvent

DAYS = tuple(pd.bdate_range("2020-01-06", periods=9).date)
CODE = "000001.SZ"


def intent(signal=DAYS[0], code=CODE, rank=1):
    return SurgeV2Intent(signal, code, "h1-a0-b0-s0", rank, "fixed", 0.04, 0.08, Decimal(1))


def session(
    day,
    code=CODE,
    *,
    open_price=1000,
    high=1020,
    low=980,
    close=1000,
    down=900,
    factor=Decimal(1),
    opening="clear",
    intraday="clear",
    st="normal",
):
    opened = OpenEvent(day, code, open_price, 1000, 1200, down, risk_status=st)
    return SurgeV2Session(
        day,
        {code: SurgeV2OpenEvent(opened, str(day), suspension_status=opening)},
        {code: SurgeV2BarEvent(day, code, high, low, close, down, 1200, factor, intraday)},
    )


def replay(sessions, *, calendar=DAYS, cost=10, order="stop_first", event_intent=None):
    return replay_surge_v2_event(
        calendar, event_intent or intent(), sessions, cost_bp=cost, intraday_order=order
    )


def test_fixed_features_hand_calculation_and_auxiliary_units(repository):
    result = build_surge_v2_features(
        repository.frames,
        repository.observations,
        repository.dates,
        repository.dates[-1],
        repository.dates[-1],
    )
    row = result.features.iloc[0]
    assert (
        list(FEATURE_COLUMNS)
        == SurgeV2Contract().to_dict()["parameters"]["model"]["feature_columns"]
    )
    assert row.r1 == pytest.approx(0.02)
    assert row.r20 == 0
    assert row.atr20_ratio == pytest.approx(0.2)
    assert row.sigma20 == 0
    assert row.amount_yuan == 50_000_000
    assert row.turnover_rate == pytest.approx(0.03)
    assert row.log_circ_mv == pytest.approx(np.log1p(1_000_000_000))
    assert row.excess_r5 == pytest.approx(-(1.02**5 - 1))
    assert row.rule_eligible


def test_t_basis_endpoints_flat_day_and_future_isolation(repository):
    day = repository.dates[-3]
    daily = repository.frames["raw.stock_daily"]
    mask = daily.trade_date.eq(day)
    daily.loc[mask, ["open", "high", "low", "close"]] = 10
    adj = repository.frames["raw.stock_adj_factor"]
    adj.loc[adj.trade_date.ge(repository.dates[-10]), "adj_factor"] = 2
    first = build_surge_v2_features(
        repository.frames, repository.observations, repository.dates, day, day
    ).features
    row = first.iloc[0]
    assert row.r20 == 1
    assert row.close_position == 0.5
    assert row.body_ratio == row.upper_wick_ratio == 0
    assert row.atr20_yuan == pytest.approx(row.atr20_ratio * row.close_yuan)
    daily.loc[daily.trade_date.gt(day), "close"] = 900
    adj.loc[adj.trade_date.gt(day), "adj_factor"] = 400
    after = build_surge_v2_features(
        repository.frames, repository.observations, repository.dates, day, day
    ).features
    pd.testing.assert_frame_equal(first, after)


def test_market_window_gap_nonfinite_and_basic_nan(repository):
    repository.frames["raw.stock_daily"] = repository.frames["raw.stock_daily"].loc[
        ~(
            (repository.frames["raw.stock_daily"].trade_date == repository.dates[-30])
            & repository.frames["raw.stock_daily"].ts_code.eq(CODE)
        )
    ]
    repository.frames["raw.stock_daily_basic"]["circ_mv"] = np.inf
    result = build_surge_v2_features(
        repository.frames,
        repository.observations,
        repository.dates,
        repository.dates[-1],
        repository.dates[-1],
    )
    rows = result.features.set_index("ts_code")
    assert not rows.loc[CODE, "rule_eligible"]
    assert "window_gap" in rows.loc[CODE, "reason"]
    assert rows.loc["600001.SH", "rule_eligible"]
    assert rows.log_circ_mv.isna().all()


def mechanism_rows(day=DAYS[0], count=7):
    return pd.DataFrame(
        [
            dict(
                signal_date=day,
                ts_code=f"00000{i}.SZ",
                board="main",
                rule_eligible=True,
                feature_status="ready",
                reason="",
                board_breadth=0.8,
                board_r1=0.01,
                high20_distance=0.1,
                high60_distance=0.1,
                amount_ratio20=2,
                close_position=0.8,
                r1=0.03,
                excess_r5=0.04,
                board_r3_prev=-0.04,
                breakout_prev_high=0.01,
                r20_prev=0.20,
                pullback_amount_ratio=0.5,
                ma5_prev_ge_ma20=True,
                ma20_prev_ge_past=True,
                pullback_r3=-0.03,
                pullback_above_ma20=True,
                breakout_high3=0.01,
                amount_ge_pullback=True,
                atr20_ratio=0.02,
                atr20_yuan=0.2,
                signal_adj_factor=1,
            )
            for i in range(count)
        ]
    )


@pytest.mark.parametrize("recipe", surge_v2_recipes(), ids=lambda value: value.recipe_id)
def test_all_24_recipes_top5_ties_thresholds_and_empty_dates(recipe):
    rows = build_surge_v2_candidates(mechanism_rows(), DAYS[:2])
    rows = rows.loc[rows.recipe_id.eq(recipe.recipe_id)]
    candidates = rows.loc[rows.queue_status.eq("candidate")]
    assert candidates.score.eq(0.5).all()
    assert candidates.loc[candidates.is_top5, "ts_code"].tolist() == [
        f"00000{i}.SZ" for i in range(5)
    ]
    assert candidates.stop_ratio.eq(0.04 if recipe.s == 0 else 0.03).all()
    assert rows.loc[rows.signal_date.eq(DAYS[1]), "queue_status"].tolist() == ["queue_empty"]
    values = mechanism_rows(count=1)
    if recipe.mechanism == "h1":
        values[f"high{(20, 60)[recipe.a]}_distance"] = 0
    elif recipe.mechanism == "h2":
        values["board_r3_prev"] = -0.019
    else:
        values["pullback_r3"] = -0.009
    blocked = build_surge_v2_candidates(values, DAYS[:1])
    assert (
        blocked.loc[blocked.recipe_id.eq(recipe.recipe_id), "queue_status"].eq("queue_empty").all()
    )


def test_percentile_average_rank_and_unknown_score_reason():
    assert percentile(pd.Series([4, 1, 1])).tolist() == [1, 0.25, 0.25]
    assert percentile(pd.Series([4])).iloc[0] == 0.5
    rows = mechanism_rows(count=1)
    rows["excess_r5"] = np.nan
    candidates = build_surge_v2_candidates(rows, DAYS[:1])
    unknown = candidates.loc[candidates.queue_status.eq("score_unknown")]
    assert not unknown.empty and unknown.reason.eq("mechanism_score_or_atr_unknown").all()


@pytest.mark.parametrize(
    "price, expected", [("1.005", 101), (np.inf, None), (-1, None), (None, None)]
)
def test_finite_price_conversion(price, expected):
    assert raw_price_cents(price) == expected


@pytest.mark.parametrize(
    "code, minimum, step", [(CODE, 100, 100), ("300001.SZ", 100, 100), ("688001.SH", 200, 1)]
)
def test_lots_fee_inclusive_maximum_and_planned_risk(code, minimum, step):
    quantity = maximum_quantity(code, 1001, 961, 10, 1_000_000, 10_000)
    buy, fees = cash_flow(1001, quantity, "buy")
    sell, _ = cash_flow(effective_price(961, 10, "sell"), quantity, "sell")
    assert quantity >= minimum and (quantity - minimum) % step == 0
    assert buy <= 1_000_000 and buy - sell <= 10_000
    next_buy, _ = cash_flow(1001, quantity + step, "buy")
    next_sell, _ = cash_flow(effective_price(961, 10, "sell"), quantity + step, "sell")
    assert next_buy > 1_000_000 or next_buy - next_sell > 10_000
    assert fees["commission"] == 500


def test_d1_no_sell_and_dual_touch_main_and_sensitivity():
    sessions = [session(day, high=1100, low=950) for day in DAYS[1:5]]
    main, alternate = replay(sessions), replay(sessions, order="target_first")
    assert main["exit_date"] == DAYS[2].isoformat()
    assert main["exit_reason"] == "stop_touch"
    assert alternate["exit_reason"] == "target_touch"
    assert main["intraday_order_ambiguous"]
    assert main["entry_day_target_touch"]
    assert main["sellable_window_target_touch"]
    assert main["sellable_window_target_touch_known_date"] == DAYS[2]
    assert main["net_return_known_date"] == DAYS[4]
    assert main["net_return"] < 0 < alternate["net_return"]


@pytest.mark.parametrize(
    "open_price,reason",
    [(1030, "gap_outside_frozen_bounds"), (1200, "at_up_limit"), (900, "at_down_limit")],
)
def test_gap_and_limits_reject_without_fake_profit(open_price, reason):
    event = replay([session(DAYS[1], open_price=open_price)])
    assert event["status"] == "not_bought"
    assert event["reason"] == reason
    assert event["net_return"] is None


def test_open_unknown_never_resolved_by_intraday_bar_and_fixed_window_unknown():
    sessions = [
        session(DAYS[1]),
        session(DAYS[2], high=1100, opening="unknown"),
        session(DAYS[3], intraday="unknown"),
        session(DAYS[4]),
    ]
    event = replay(sessions)
    assert event["exit_reason"] == "time_d4_close"
    # 开盘未知的日线不能证明可卖；执行字段有效的 D2 high 仍只是独立标签代理。
    assert event["net_return_known_date"] == DAYS[4]
    incomplete = replay(
        [session(DAYS[1]), session(DAYS[2], intraday="unknown"), session(DAYS[3]), session(DAYS[4])]
    )
    assert incomplete["sellable_window_target_touch"] is None


def test_delayed_exit_actual_known_date_and_no_bar_sale_after_d4():
    sessions = [session(day) for day in DAYS[1:4]] + [
        session(DAYS[4], open_price=900, high=950, low=890, close=900, down=900),
        session(DAYS[5], open_price=900, high=1100, low=890, close=1000, down=900),
        session(DAYS[6]),
    ]
    event = replay(sessions)
    assert event["exit_date"] == DAYS[6].isoformat()
    assert event["exit_reason"] == "delayed_open"
    assert event["net_return_known_date"] == DAYS[6]
    truncated = replay(sessions[:5], calendar=DAYS[:6])
    assert truncated["net_return"] is None and truncated["exit_status"] == "exit_blocked"


def test_corporate_action_retains_buy_and_unknown_cash_and_missing_next_day():
    event = replay(
        [session(DAYS[1]), session(DAYS[2], factor=Decimal(2)), session(DAYS[3]), session(DAYS[4])]
    )
    assert event["entry_status"] == "bought_proxy"
    assert event["status"] == "corporate_action_unknown"
    assert event["quantity"] > 0 and event["net_return"] is None
    pending = replay([], calendar=DAYS[:1])
    assert pending["status"] == "pending" and pending["event_key"]


@pytest.mark.parametrize("cost", [10, 25])
@pytest.mark.parametrize("order", ["stop_first", "target_first"])
@pytest.mark.parametrize("touch", [False, True])
@pytest.mark.parametrize("factor_path", ["stable", "entry_change", "later_change", "missing"])
def test_factor_uncertainty_labels_agree_for_account_event_and_control(
    cost, order, touch, factor_path
):
    factors = {
        "stable": [Decimal(1)] * 4,
        "entry_change": [Decimal(2)] * 4,
        "later_change": [Decimal(1), Decimal(2), Decimal(2), Decimal(2)],
        "missing": [None, Decimal(1), Decimal(1), Decimal(1)],
    }[factor_path]
    sessions = []
    for day, factor in zip(DAYS[1:5], factors, strict=True):
        observed = session(day, high=1100 if touch else 1020, factor=factor)
        observed = replace(
            observed,
            bars={CODE: replace(observed.bars[CODE], up_limit_cents=1000)},
        )
        sessions.append(observed)
    by_date = {observed.session_date: observed for observed in sessions}
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=cost,
        segment_id="synthetic",
        intraday_order=order,
    )
    account = label_surge_v2_account(
        DAYS, result.state, (intent(),), lambda day, code: by_date[day]
    ).iloc[0]
    event = replay(sessions, cost=cost, order=order)
    trades = pd.DataFrame([*result.state.trades, *result.state.positions.values()])
    frozen = pd.DataFrame(
        [
            dict(
                signal_date=DAYS[0],
                recipe_id=intent().recipe_id,
                strategy_ts_code=CODE,
                control_ts_code=CODE,
                board="main",
                matching_status="matched",
                control_atr20_ratio=0.01,
                control_adj_factor=1,
            )
        ]
    )
    control = replay_surge_v2_controls(
        DAYS, trades, frozen, lambda code, day: sessions, intraday_order=order
    ).iloc[0]
    assert event["entry_status"] == "bought_proxy"
    assert any(row["side"] == "buy" for row in result.state.fills)
    for label in ("sellable_window_target_touch", "next_day_close_limit"):
        if factor_path == "stable":
            expected = touch if label == "sellable_window_target_touch" else True
            assert bool(account[label]) is expected
            assert event[label] is expected
            assert bool(control[label]) is expected
            assert account[label + "_known_date"] == event[label + "_known_date"]
            assert control[label + "_known_date"] == event[label + "_known_date"]
        else:
            assert account[label] is None
            assert event[label] is None
            assert control[label] is None
            for record in (account, event, control):
                assert record[label + "_known_date"] is None
    if factor_path != "stable":
        assert event["net_return"] is None
        assert control["net_return"] is None


def test_right_censor_does_not_fabricate_false_or_mature_profit():
    event = replay([session(DAYS[1]), session(DAYS[2], high=1100)], calendar=DAYS[:3])
    assert event["sellable_window_target_touch"] is True
    assert event["net_return"] is None and event["net_return_known_date"] is None


def test_top5_replacement_consumes_only_opening_and_recovery_is_identical():
    codes = ["000001.SZ", "000002.SZ"]
    intents = tuple(intent(code=code, rank=i + 1) for i, code in enumerate(codes))
    opening = session(DAYS[1], codes[0], open_price=1200)
    second = session(DAYS[1], codes[1], high=1100, low=900)
    opening = SurgeV2Session(
        DAYS[1], {**opening.opens, **second.opens}, {**opening.bars, **second.bars}
    )
    sessions = [opening] + [session(day, codes[1]) for day in DAYS[2:6]]
    kwargs = dict(limits=SurgeV2AccountLimits.frozen(), cost_bp=25, segment_id="2020")
    full = run_surge_v2_account(DAYS, intents, sessions, **kwargs)
    assert [row["ts_code"] for row in full.state.fills if row["side"] == "buy"] == [codes[1]]
    assert full.state.fills[0]["trade_date"] == DAYS[1].isoformat()
    saved = run_surge_v2_account(DAYS, intents, sessions[:2], **kwargs).state.to_dict()
    resumed = run_surge_v2_account(
        DAYS,
        intents,
        sessions[2:],
        state=SurgeV2AccountState.from_dict(json.loads(json.dumps(saved))),
        **kwargs,
    )
    assert resumed.state.to_dict() == full.state.to_dict()
    mutated = replace(opening, bars={})
    unknown = run_surge_v2_account(DAYS, intents, [mutated], **kwargs)
    assert unknown.state.fills[0] == full.state.fills[0]
    saved["cash_cents"] += 1
    with pytest.raises(ValueError, match="identity"):
        SurgeV2AccountState.from_dict(saved)


def test_overnight_cash_isolation_and_explicit_risk_and_position_limits():
    restrictive = SurgeV2AccountLimits(
        1_000_000, 1, 1, Decimal(1), Decimal(1), Decimal(1), Decimal(1)
    )
    intents = (intent(), intent(signal=DAYS[1], code="000002.SZ"))
    s2a = session(DAYS[2], high=1100, open_price=1100)
    s2b = session(DAYS[2], "000002.SZ")
    day2 = SurgeV2Session(DAYS[2], {**s2a.opens, **s2b.opens}, {**s2a.bars, **s2b.bars})
    result = run_surge_v2_account(
        DAYS, intents, [session(DAYS[1]), day2], limits=restrictive, cost_bp=10, segment_id="cash"
    )
    assert result.state.cash_cents > 1_000_000
    second = next(row for row in result.state.orders if row.get("ts_code") == "000002.SZ")
    assert second["reason"] == "insufficient_lot_budget"
    assert second["budget_cents"] == second["overnight_budget_cents"] < 100_000
    frozen = run_surge_v2_account(
        DAYS,
        (intent(),),
        [session(DAYS[1])],
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="limits",
    )
    position = frozen.state.positions[CODE]
    assert position["buy_cash_cents"] <= 1_250_000
    stop_cash, _ = cash_flow(
        effective_price(position["stop_cents"], 10, "sell"), position["quantity"], "sell"
    )
    assert position["buy_cash_cents"] - stop_cash <= 50_000
    assert frozen.state.cash_cents + position["buy_cash_cents"] == 5_000_000


def test_nav_stale_and_drawdown_pause_is_permanent():
    limits = SurgeV2AccountLimits(
        1_000_000, 2, 1, Decimal(1), Decimal(1), Decimal(1), Decimal("0.1")
    )
    sessions = [
        session(DAYS[1], low=700, close=700),
        session(DAYS[2], open_price=700, high=800, low=650, close=700, down=600),
        session(DAYS[3], "000002.SZ"),
    ]
    result = run_surge_v2_account(
        DAYS,
        (intent(), intent(DAYS[2], "000002.SZ")),
        sessions,
        limits=limits,
        cost_bp=10,
        segment_id="drawdown",
    )
    assert result.state.paused
    assert result.state.orders[-1]["reason"] == "account_paused_or_equity_unknown"
    stale = run_surge_v2_account(
        DAYS,
        (intent(),),
        [session(DAYS[1]), session(DAYS[2], close=None)],
        limits=limits,
        cost_bp=10,
        segment_id="stale",
    )
    assert stale.state.positions[CODE]["mark_quality"] == "stale_valuation"
    assert stale.state.daily_nav[-1]["nav_cents"] is None


def test_execution_translation_unknown_partition_and_no_bar_fields_in_open(repository):
    day = repository.dates[-1]
    rows = build_surge_v2_execution_rows(repository.frames, repository.observations, day, day)
    streamed = next(execution_sessions([rows], (day,)))
    assert check_v2_open(streamed.opens[CODE], "buy") == ("eligible", "eligible")
    assert not hasattr(streamed.opens[CODE].event, "high_cents")
    repository.observations["raw.stock_suspend"] = repository.observations[
        "raw.stock_suspend"
    ].iloc[:0]
    rows = build_surge_v2_execution_rows(repository.frames, repository.observations, day, day)
    assert rows.opening_suspension_status.eq("unknown").all()


def test_split_calibration_126_market_dates_and_delayed_known_boundary():
    calendar = tuple(pd.bdate_range("2016-01-04", "2026-09-10").date)
    splits = build_surge_v2_splits(calendar)
    cal = splits.loc[splits.segment_id.eq("2020") & splits.role.eq("calibration")]
    assert len(cal) == 126
    assert (cal.d4 < cal.evaluation_start).all()
    train = splits.loc[splits.segment_id.eq("2020") & splits.role.eq("training")]
    assert (train.d4 < cal.signal_date.min()).all()
    day, cutoff = train.signal_date.iloc[-1], train.label_known_strictly_before.iloc[-1]
    events = pd.DataFrame(
        [
            dict(
                signal_date=day,
                net_return=0.1,
                sellable_window_target_touch=True,
                net_return_known_date=cutoff,
                sellable_window_target_touch_known_date=day,
            )
        ]
    )
    assert purge_surge_v2_labels(events, splits, "2020", "training").empty
    events["net_return_known_date"] = train.d4.iloc[-1]
    assert len(purge_surge_v2_labels(events, splits, "2020", "training")) == 1
    assert splits.loc[
        splits.segment_id.eq("final_fit") & splits.role.eq("final_unconsumed"), "signal_date"
    ].min() == date(2026, 3, 11)


def test_matching_order_invariance_board_bins_exclusion_and_missing():
    features = mechanism_rows(count=25)
    features["amount_median20"] = 50_000_000
    features["sigma20"] = 0.02
    features["rule_eligible"] = True
    top = pd.DataFrame([dict(signal_date=DAYS[0], ts_code="000000.SZ", recipe_id="h1")])
    frozen = freeze_surge_v2_controls(features, top)
    assert len(frozen) == 4
    assert "000000.SZ" not in set(frozen.control_ts_code)
    pd.testing.assert_frame_equal(frozen, freeze_surge_v2_controls(features.iloc[::-1], top))
    assert frozen.matching_hash.tolist() == sorted(frozen.matching_hash)
    missing = freeze_surge_v2_controls(features.iloc[:1], top)
    assert missing.matching_status.tolist() == ["matching_missing"]


def test_adverse_bounds_block_resampling_and_no_fake_unbought_control_zero():
    strategy = pd.DataFrame(
        [
            dict(
                entry_date=day,
                signal_date=day,
                ts_code=CODE,
                cost_scenario=25,
                sellable_window_target_touch=None,
            )
            for day in DAYS[:6]
        ]
    )
    controls = pd.DataFrame(
        [
            dict(
                entry_date=day,
                signal_date=day,
                strategy_ts_code=CODE,
                cost_scenario=25,
                entry_status="not_bought",
                sellable_window_target_touch=None,
            )
            for day in DAYS[:6]
        ]
    )
    result = surge_v2_matched_statistics(strategy, controls)
    assert result["adverse_difference"] == -1
    assert result["adverse_interval"] == [-1, -1]
    assert result["control_known_denominator"] == 0
    assert result == surge_v2_matched_statistics(strategy, controls)
    small = surge_v2_matched_statistics(strategy.iloc[:4], controls)
    assert small["adverse_interval"] is None and small["status"] == "insufficient_evidence"


def test_control_replay_uses_strategy_budget_and_own_atr_and_missing_control():
    trade = pd.DataFrame(
        [
            dict(
                signal_date=DAYS[0],
                entry_date=DAYS[1],
                ts_code=CODE,
                recipe_id="h1",
                cost_scenario=25,
                stop_policy="atr",
                buy_budget_cents=500000,
                risk_budget_cents=20000,
            )
        ]
    )
    frozen = pd.DataFrame(
        [
            dict(
                signal_date=DAYS[0],
                recipe_id="h1",
                strategy_ts_code=CODE,
                control_ts_code="000002.SZ",
                board="main",
                matching_status="matched",
                control_atr20_ratio=0.01,
                control_adj_factor=1,
            )
        ]
    )
    events = replay_surge_v2_controls(
        DAYS, trade, frozen, lambda code, day: [session(value, code) for value in DAYS[1:5]]
    )
    assert events.iloc[0].budget_cents == 500000
    assert events.iloc[0].buy_cash_cents <= 500000
    assert events.iloc[0].stop_cents == 983  # 有效买价 1003，独立 ATR 止损下限 2%。
    frozen["matching_status"] = "matching_missing"
    missing = replay_surge_v2_controls(DAYS, trade, frozen, lambda code, day: [])
    assert missing.iloc[0].status == "matching_missing"
    assert pd.isna(missing.iloc[0].sellable_window_target_touch)


def test_company_action_discovered_after_open_sale_retains_equity_obligation():
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        [
            session(DAYS[1]),
            session(DAYS[2], open_price=1100, high=1120, close=1100, factor=Decimal(2)),
        ],
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="corporate",
    )
    assert len(result.state.fills) == 2
    assert result.state.corporate_cash_unknown
    assert result.state.corporate_obligations[0]["quantity"] > 0
    assert result.state.trades[0]["net_return"] is None
    assert result.state.daily_nav[-1]["nav_cents"] is None


def test_two_positions_total_cap_and_one_success_per_day():
    codes = (CODE, "000002.SZ", "000003.SZ")
    intentions = (intent(), intent(DAYS[1], codes[1]), intent(DAYS[2], codes[2]))
    sessions = []
    for day in DAYS[1:4]:
        parts = [session(day, code) for code in codes]
        sessions.append(
            SurgeV2Session(
                day,
                {code: value for part in parts for code, value in part.opens.items()},
                {code: value for part in parts for code, value in part.bars.items()},
            )
        )
    result = run_surge_v2_account(
        DAYS,
        intentions,
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="positions",
    )
    buys = [fill for fill in result.state.fills if fill["side"] == "buy"]
    assert len(buys) == 2 and len({fill["trade_date"] for fill in buys}) == 2
    assert len(result.state.positions) == 2
    assert result.state.orders[-1]["reason"] == "position_limit"
    second = result.state.positions[codes[1]]
    prior_nav = result.state.daily_nav[0]["nav_cents"]
    first_mark = result.state.positions[CODE]["quantity"] * 1000
    assert second["buy_cash_cents"] + first_mark <= int(Decimal(prior_nav) * Decimal("0.50"))


def test_csv_date_roundtrip_preserves_queues_matching_hashes_and_label_purge():
    features = mechanism_rows(count=25)
    features["amount_median20"] = 50_000_000
    features["sigma20"] = 0.02
    queue = build_surge_v2_candidates(features, DAYS[:1])
    date_queue = queue.loc[queue.is_top5.eq(True)]
    expected = freeze_surge_v2_controls(features, date_queue)
    features["signal_date"] = features.signal_date.astype(str)
    date_queue = date_queue.copy()
    date_queue["signal_date"] = date_queue.signal_date.astype(str)
    pd.testing.assert_frame_equal(expected, freeze_surge_v2_controls(features, date_queue))
    pd.testing.assert_frame_equal(queue, build_surge_v2_candidates(features, DAYS[:1]))
    splits = pd.DataFrame(
        [
            dict(
                signal_date=DAYS[0],
                segment_id="2020",
                role="training",
                label_known_strictly_before=DAYS[4],
            )
        ]
    )
    events = pd.DataFrame(
        [
            dict(
                signal_date=str(DAYS[0]),
                net_return=0.1,
                sellable_window_target_touch=True,
                net_return_known_date=str(DAYS[3]),
                sellable_window_target_touch_known_date=str(DAYS[2]),
            )
        ]
    )
    assert len(purge_surge_v2_labels(events, splits, "2020", "training")) == 1
