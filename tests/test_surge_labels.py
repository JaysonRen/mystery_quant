"""Synthetic four-session event tests for the frozen surge research contract."""

from __future__ import annotations

import pandas as pd
import pytest

from mystery_quant.dataset.surge_labels import build_surge_labels
from mystery_quant.strategies.surge_policy import SurgeLabelContract

DATES = tuple(pd.bdate_range("2024-01-02", periods=5).date)


def _candidate(code: str = "000001.SZ") -> pd.DataFrame:
    return pd.DataFrame(
        [{"signal_date": DATES[0], "ts_code": code, "rank": 1, "signal_adj_factor": 1.0}]
    )


def _bars(code: str = "000001.SZ") -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "session_date": day,
                "ts_code": code,
                "open": 10.0,
                "high": 10.3,
                "low": 9.8,
                "close": 10.0,
                "pre_close": 10.0,
                "up_limit": 11.0,
                "down_limit": 9.0,
                "adj_factor": 1.0,
                "st_status": "not_marked",
                "suspend_status": "not_marked",
                "suspend_type": None,
                "suspend_timing": None,
            }
            for day in DATES
        ]
    )


def _events(bars: pd.DataFrame, revision: str = "calculation_revision") -> pd.DataFrame:
    return build_surge_labels(
        _candidate(str(bars.iloc[0]["ts_code"])), bars, DATES, SurgeLabelContract(revision)
    )


def test_d1_target_is_observed_but_not_sold() -> None:
    bars = _bars()
    bars.loc[1, "high"] = 11.0
    bars.loc[2, "high"] = 10.4
    events = _events(bars)
    assert events["entry_day_target_touch"].all()
    assert not events["target_before_stop_proxy"].any()
    assert set(events["exit_date"]) == {DATES[4]}
    assert set(events["exit_reason"]) == {"d4_close"}


def test_d2_gap_stop_uses_worse_open_and_double_touch_is_flagged() -> None:
    bars = _bars()
    bars.loc[2, ["open", "low", "high", "close"]] = [9.2, 9.1, 11.0, 9.5]
    events = _events(bars)
    assert set(events["exit_reason"]) == {"stop_gap"}
    assert not events["intraday_order_ambiguous"].any()
    assert (events["exit_price"] < 9.2).all()
    assert (events["net_return"] < 0).all()


def test_d2_intraday_double_touch_is_ambiguous() -> None:
    bars = _bars()
    bars.loc[2, ["open", "low", "high", "close"]] = [10.0, 9.1, 11.0, 9.5]
    events = _events(bars)
    assert events["intraday_order_ambiguous"].all()
    assert set(events["exit_reason"]) == {"stop_touch"}


def test_d4_suspension_blocks_exit_and_resumption_is_revision_only() -> None:
    bars = _bars()
    bars.loc[4, ["suspend_status", "suspend_type", "suspend_timing"]] = [
        "marked",
        "S",
        "09:30-15:00",
    ]
    blocked = _events(bars)
    assert set(blocked["exit_status"]) == {"exit_limit_blocked"}
    assert blocked["net_return"].isna().all()
    bars.loc[4, "suspend_type"] = "R"
    revision = _events(bars)
    literal = _events(bars, "literal")
    assert set(revision["exit_status"]) == {"resolved_proxy"}
    assert set(literal["exit_status"]) == {"exit_limit_blocked"}


def test_missing_observation_and_missing_existing_bar_are_unknown() -> None:
    bars = _bars()
    bars.loc[1, "suspend_status"] = "unknown"
    assert set(_events(bars)["entry_status"]) == {"entry_unknown"}
    bars = _bars().drop(index=2)
    events = _events(bars)
    assert set(events["exit_status"]) == {"exit_unknown"}
    assert events["net_return"].isna().all()


def test_intraday_suspension_keeps_exit_unknown() -> None:
    bars = _bars()
    bars.loc[2, ["suspend_status", "suspend_type", "suspend_timing"]] = [
        "marked",
        "S",
        "13:00-15:00",
    ]
    events = _events(bars)
    assert set(events["exit_status"]) == {"exit_unknown"}
    assert set(events["exit_reason"]) == {"intraday_suspension"}


def test_corporate_action_after_exit_only_affects_literal() -> None:
    bars = _bars()
    bars.loc[2, ["high", "close"]] = [11.0, 10.8]
    bars.loc[4, "adj_factor"] = 1.1
    revision = _events(bars)
    literal = _events(bars, "literal")
    assert set(revision["exit_status"]) == {"resolved_proxy"}
    assert set(literal["exit_status"]) == {"corporate_action_unknown"}


def test_corporate_action_before_exit_has_no_proxy_return() -> None:
    bars = _bars()
    bars.loc[2, "adj_factor"] = 1.1
    events = _events(bars)
    assert set(events["exit_status"]) == {"corporate_action_unknown"}
    assert events["net_return"].isna().all()
    assert events["entry_day_target_touch"].isna().all()


def test_natural_tail_is_pending_not_zero_return() -> None:
    events = build_surge_labels(_candidate(), _bars(), DATES[:3], SurgeLabelContract())
    assert set(events["exit_status"]) == {"pending_label"}
    assert events["net_return"].isna().all()


def test_scenarios_are_independent_and_fees_are_once() -> None:
    bars = _bars()
    bars.loc[2, ["high", "close"]] = [11.0, 10.8]
    events = _events(bars)
    ten = events.loc[events["cost_scenario"] == "10bp"].iloc[0]
    twenty_five = events.loc[events["cost_scenario"] == "25bp"].iloc[0]
    assert ten["net_return"] > twenty_five["net_return"]
    assert ten["net_return_10bp"] == ten["net_return"]
    assert pd.isna(ten["net_return_25bp"])
    assert ten["quantity"] == 900
    assert ten["buy_cost"] == pytest.approx(9014.09)
    assert ten["fill_kind"] == "ohlc_proxy"


def test_scenarios_can_exit_on_different_days() -> None:
    bars = _bars()
    bars.loc[2, ["high", "close"]] = [10.82, 10.7]
    events = _events(bars)
    ten = events.loc[events["cost_scenario"] == "10bp"].iloc[0]
    twenty_five = events.loc[events["cost_scenario"] == "25bp"].iloc[0]
    assert ten["exit_reason"] == "target_touch"
    assert ten["exit_date"] == DATES[2]
    assert twenty_five["exit_reason"] == "d4_close"
    assert twenty_five["exit_date"] == DATES[4]


def test_board_lot_and_signal_rank_are_preserved() -> None:
    bars = _bars("688001.SH")
    events = _events(bars)
    assert (events["quantity"] >= 200).all()
    assert set(events["rank"]) == {1}
    assert set(events["entry_date"]) == {DATES[1]}
