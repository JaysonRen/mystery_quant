"""Counterexamples for explicit precision policy and its shared execution paths."""

from dataclasses import replace
from decimal import Decimal

import pandas as pd
import pytest
from test_surge_v2_computation import CODE, DAYS, intent, session

from mystery_quant.backtest.surge_v2_account import SurgeV2AccountState, run_surge_v2_account
from mystery_quant.dataset.surge_v2_events import execution_sessions
from mystery_quant.dataset.surge_v2_labels import replay_surge_v2_event
from mystery_quant.research.surge_v2_metrics import label_surge_v2_account
from mystery_quant.research.surge_v2_review import _exit_checks, _verify_controls
from mystery_quant.research.surge_v2_statistics import replay_surge_v2_controls
from mystery_quant.strategies.surge_v2_factor_policy import (
    PRECISION_FACTOR_POLICY,
    STRICT_FACTOR_POLICY,
    assess_factor_evidence,
    factor_window_known,
)
from mystery_quant.strategies.surge_v2_policy import SurgeV2AccountLimits


def annotated(
    day, factor="1.0001", *, code=CODE, corporate="clear", reference="unchanged", **kwargs
):
    value = session(day, code=code, factor=Decimal(factor), **kwargs)
    return replace(
        value,
        bars={
            code: replace(
                value.bars[code],
                corporate_action_status=corporate,
                reference_price_status=reference,
            )
        },
    )


@pytest.mark.parametrize(
    "anchor,current",
    [
        ("8.1283", "8.128"),
        ("1.0069", "1.007"),
        ("1.1", "1.1001"),
        ("3.8646", "3.865"),
        ("7.1529", "7.153"),
        ("1.0063", "1.006"),
    ],
)
def test_six_saved_precision_patterns_have_explicit_assumption_status(anchor, current):
    bar = annotated(DAYS[1], current).bars[CODE]
    assert (
        assess_factor_evidence(Decimal(anchor), bar, PRECISION_FACTOR_POLICY)
        == "assumed_precision_noise"
    )
    assert assess_factor_evidence(Decimal(anchor), bar, STRICT_FACTOR_POLICY) == "unknown"


@pytest.mark.parametrize(
    "anchor,current,expected",
    [
        ("3.0006", "3.0011", "assumed_precision_noise"),
        ("3.0006", "3.0011001", "unknown"),
        ("0.1", "0.10005", "assumed_precision_noise"),
        ("0.1", "0.10005001", "unknown"),
        ("1.00049", "1.00051", "unknown"),
    ],
)
def test_absolute_relative_and_rounding_boundaries(anchor, current, expected):
    assert (
        assess_factor_evidence(
            Decimal(anchor), annotated(DAYS[1], current).bars[CODE], PRECISION_FACTOR_POLICY
        )
        == expected
    )


@pytest.mark.parametrize(
    "value", [None, Decimal(0), Decimal(-1), Decimal("NaN"), Decimal("Infinity")]
)
def test_invalid_factor_never_becomes_known(value):
    bar = replace(annotated(DAYS[1]).bars[CODE], adj_factor=value)
    assert assess_factor_evidence(Decimal(1), bar, PRECISION_FACTOR_POLICY) == "unknown"
    assert (
        assess_factor_evidence(value, annotated(DAYS[1]).bars[CODE], PRECISION_FACTOR_POLICY)
        == "unknown"
    )


@pytest.mark.parametrize(
    "corporate,reference",
    [
        ("present", "unchanged"),
        ("unknown", "unchanged"),
        ("clear", "changed"),
        ("clear", "unknown"),
    ],
)
def test_event_or_reference_missing_overrides_small_difference(corporate, reference):
    bar = annotated(DAYS[1], corporate=corporate, reference=reference).bars[CODE]
    assert assess_factor_evidence(Decimal(1), bar, PRECISION_FACTOR_POLICY) == "unknown"


def test_known_real_event_overrides_even_equal_factor():
    bar = annotated(DAYS[1], "1", corporate="present").bars[CODE]
    assert assess_factor_evidence(Decimal(1), bar, PRECISION_FACTOR_POLICY) == "unknown"


@pytest.mark.parametrize("cost", [10, 25])
@pytest.mark.parametrize("order", ["stop_first", "target_first"])
def test_shared_independent_control_and_readonly_review_agree(cost, order):
    sessions = [annotated(day) for day in DAYS[1:5]]
    limits = SurgeV2AccountLimits(1000000, 1, 1, Decimal(1), Decimal(1), Decimal(1), Decimal(1))
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=limits,
        cost_bp=cost,
        segment_id="test",
        intraday_order=order,
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    assert len(result.state.trades) == 1
    trade = result.state.trades[0]
    assert trade["status"] == "resolved_proxy"
    assert trade["factor_anchor"] == "1"
    assert trade["factor_evidence_status"] == "assumed_precision_noise"
    shared = label_surge_v2_account(
        DAYS, result.state, (intent(),), lambda day, code: sessions[DAYS.index(day) - 1]
    ).iloc[0]
    event = replay_surge_v2_event(
        DAYS,
        intent(),
        sessions,
        cost_bp=cost,
        budget_cents=1000000,
        risk_budget_cents=trade["risk_budget_cents"],
        intraday_order=order,
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    controls = pd.DataFrame(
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
    controlled = replay_surge_v2_controls(
        DAYS, pd.DataFrame([trade]), controls, lambda code, day: sessions, intraday_order=order
    ).iloc[0]
    for field in (
        "net_return",
        "net_return_known_date",
        "sellable_window_target_touch",
        "sellable_window_target_touch_known_date",
        "entry_day_target_touch",
        "next_day_close_limit",
    ):
        assert shared[field] == event[field] == controlled[field]
    by_day = {s.session_date: s for s in sessions}
    _exit_checks(
        result.state,
        DAYS,
        {**by_day, **{day: session(day) for day in DAYS if day not in by_day}},
        cost,
        order,
    )
    controlled = controlled.copy()
    controlled["segment_id"] = "test"
    controlled["factor_anchor"] = float(controlled["factor_anchor"])
    _verify_controls(
        pd.DataFrame([shared]),
        controls,
        pd.DataFrame([controlled]),
        cost,
        "test",
        intent().recipe_id,
        order,
        DAYS,
        {**by_day, **{day: session(day) for day in DAYS if day not in by_day}},
    )


def test_fixed_anchor_cumulative_drift_and_unknown_stays_unknown():
    bars = [
        annotated(DAYS[i + 1], f).bars[CODE]
        for i, f in enumerate(("1.0001", "1.0004", "1.0006", "1"))
    ]
    assert factor_window_known(Decimal(1), bars, PRECISION_FACTOR_POLICY) == [
        True,
        True,
        False,
        False,
    ]
    sessions = [replace(session(bar.session_date), bars={CODE: bar}) for bar in bars]
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="drift",
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    assert result.state.positions[CODE]["corporate_action_unknown"]
    assert result.state.positions[CODE]["factor_anchor"] == "1"
    assert result.state.daily_nav[-1]["nav_cents"] is None
    shared = label_surge_v2_account(
        DAYS, result.state, (intent(),), lambda day, code: sessions[DAYS.index(day) - 1]
    ).iloc[0]
    assert shared.sellable_window_target_touch is None


def test_precision_resume_matches_full_and_rejects_policy_switch():
    sessions = [annotated(day) for day in DAYS[1:5]]
    kwargs = dict(
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="resume",
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    full = run_surge_v2_account(DAYS, (intent(),), sessions, **kwargs)
    partial = run_surge_v2_account(DAYS, (intent(),), sessions[:2], **kwargs)
    restored = SurgeV2AccountState.from_dict(partial.state.to_dict())
    resumed = run_surge_v2_account(DAYS, (intent(),), sessions[2:], state=restored, **kwargs)
    assert full.state.to_dict() == resumed.state.to_dict()
    with pytest.raises(ValueError, match="checkpoint identity"):
        run_surge_v2_account(
            DAYS,
            (intent(),),
            sessions[2:],
            state=restored,
            **{**kwargs, "factor_policy": STRICT_FACTOR_POLICY},
        )


@pytest.mark.parametrize("corporate", ["clear", "present"])
def test_open_sale_fact_preserved_with_after_close_factor_evidence(corporate):
    sessions = [
        annotated(DAYS[1], "1"),
        annotated(DAYS[2], corporate=corporate, open_price=1100, high=1120, close=1100),
    ]
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="open-sale",
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    assert [r["side"] for r in result.state.fills] == ["buy", "sell"]
    assert result.state.corporate_cash_unknown == (corporate == "present")
    assert (result.state.trades[0]["net_return"] is None) == (corporate == "present")


def test_unknown_policy_is_rejected():
    with pytest.raises(ValueError, match="unsupported"):
        assess_factor_evidence(Decimal(1), annotated(DAYS[1]).bars[CODE], "automatic")


def test_adapter_reference_history_crosses_frames_and_event_evidence_is_close_only():
    rows = pd.DataFrame(
        [
            dict(
                trade_date=day,
                ts_code=CODE,
                open_cents=1000,
                pre_close_cents=1000,
                high_cents=1020,
                low_cents=980,
                close_cents=1000,
                up_limit_cents=1200,
                down_limit_cents=900,
                adj_factor="1.0001",
                st_status="clear",
                opening_suspension_status="clear",
                intraday_execution_status="clear",
                open_evidence_as_of=str(day),
                bar_evidence_as_of=str(day),
                evidence_basis="daily_proxy_assumption",
            )
            for day in DAYS[:3]
        ]
    )
    streams = list(
        execution_sessions(
            [rows.iloc[:1], rows.iloc[1:]],
            DAYS[:3],
            known_corporate_events=frozenset({(DAYS[2], CODE)}),
        )
    )
    assert streams[0].bars[CODE].reference_price_status == "unknown"
    assert streams[1].bars[CODE].reference_price_status == "unchanged"
    assert streams[2].bars[CODE].corporate_action_status == "present"
    assert streams[2].opens[CODE].corporate_action_status == "clear"
    default = list(execution_sessions([rows], DAYS[:3]))
    assert default[1].bars[CODE].corporate_action_status == "unknown"
    gap = list(
        execution_sessions([rows.iloc[[0, 2]]], DAYS[:3], known_corporate_events=frozenset())
    )
    assert gap[2].bars[CODE].reference_price_status == "unknown"


@pytest.mark.parametrize("factor", ["1", "1.0001"])
def test_real_entry_day_event_keeps_buy_fact_and_unknown_cash(factor):
    sessions = [annotated(DAYS[1], factor, corporate="present")]
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="real-event",
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    assert len(result.state.fills) == 1
    assert result.state.fills[0]["side"] == "buy"
    assert result.state.positions[CODE]["corporate_action_unknown"]
    assert result.state.daily_nav[-1]["nav_cents"] is None


def test_frozen_anchor_cannot_be_replaced_for_label_recomputation():
    sessions = [annotated(day) for day in DAYS[1:5]]
    result = run_surge_v2_account(
        DAYS,
        (intent(),),
        sessions,
        limits=SurgeV2AccountLimits.frozen(),
        cost_bp=10,
        segment_id="anchor",
        factor_policy=PRECISION_FACTOR_POLICY,
    )
    result.state.trades[0]["factor_anchor"] = "1.0001"
    with pytest.raises(ValueError, match="frozen factor anchor"):
        label_surge_v2_account(
            DAYS, result.state, (intent(),), lambda day, code: sessions[DAYS.index(day) - 1]
        )


def test_control_policy_mixing_is_rejected_before_replay():
    trades = pd.DataFrame(
        [{"factor_policy": PRECISION_FACTOR_POLICY}, {"factor_policy": STRICT_FACTOR_POLICY}]
    )
    with pytest.raises(ValueError, match="policies differ"):
        replay_surge_v2_controls(DAYS, trades, pd.DataFrame(), lambda code, day: [])
