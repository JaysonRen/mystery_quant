"""Offline acceptance of the short-holding event research specification."""

import json

import pandas as pd
import pytest

from mystery_quant.research.execution import evaluate_short_holding
from mystery_quant.research.reporting import paired_block_intervals, summarize_groups
from mystery_quant.research.rules import select_research_rules
from mystery_quant.research.workflow import isolate_research_periods, run_short_holding_research


def _case():
    candidates = pd.DataFrame(
        {"signal_date": [pd.Timestamp("2024-01-05")], "ts_code": ["000001.SZ"], "rank": [1]}
    )
    prices = pd.DataFrame(
        {
            "trade_date": pd.bdate_range("2024-01-05", periods=5),
            "ts_code": ["000001.SZ"] * 5,
            "open": [10] * 5,
            "close": [10.0, 10, 12, 13, 14],
            "adj_factor": [1] * 5,
            "up_limit": [20.0] * 5,
            "down_limit": [5] * 5,
            "is_full_day_suspended": [False] * 5,
        }
    )
    return candidates, prices


def test_adjustment_and_exact_cost_formula():
    candidates, prices = _case()
    prices.loc[3, "close"] = 6.5
    prices.loc[3, "adj_factor"] = 2
    event = evaluate_short_holding(candidates, prices).iloc[0]
    expected = 1.3 * 0.9995 * 0.999 / (1.0005 * 1.001) - 1
    assert event.status == "completed"
    assert event.net_return == pytest.approx(expected)
    assert event.book_net_return == event.net_return


@pytest.mark.parametrize(
    "column,value,status",
    [
        ("up_limit", 10, "not_bought"),
        ("is_full_day_suspended", True, "not_bought"),
        ("is_full_day_suspended", None, "unknown_entry"),
        ("up_limit", None, "unknown_entry"),
        ("adj_factor", None, "unknown_exit"),
    ],
)
def test_entry_evidence_and_missing_adjustment(column, value, status):
    candidates, prices = _case()
    prices[column] = prices[column].astype(object)
    prices.loc[1, column] = value
    event = evaluate_short_holding(candidates, prices).iloc[0]
    assert event.status == status
    assert pd.isna(event.net_return)
    assert pd.isna(event.is_win)


@pytest.mark.parametrize("column,value", [("down_limit", 13), ("is_full_day_suspended", True)])
def test_blocked_exit_keeps_book_return_without_deferral(column, value):
    candidates, prices = _case()
    prices.loc[3, column] = value
    event = evaluate_short_holding(candidates, prices).iloc[0]
    assert event.status == "exit_blocked"
    assert event.exit_date == prices.trade_date.iloc[3]
    assert event.book_net_return > 0
    assert pd.isna(event.net_return)


def test_intraday_suspension_does_not_imply_full_day_suspension():
    candidates, prices = _case()
    prices["suspend_timing"] = "10:00-10:30"
    assert evaluate_short_holding(candidates, prices).status.iloc[0] == "completed"


def test_price_stress_does_not_refill_and_can_block_entry():
    candidates, prices = _case()
    prices.loc[1, "up_limit"] = 10.04
    assert (
        evaluate_short_holding(candidates, prices, entry_premium=0.0025).status.iloc[0]
        == "completed"
    )
    stressed = evaluate_short_holding(candidates, prices, entry_premium=0.005)
    assert len(stressed) == 1
    assert stressed.status.iloc[0] == "not_bought"


def test_rules_missing_last_equal_percentiles_and_shuffle_invariance():
    frame = pd.DataFrame(
        {
            "signal_date": [20240105] * 3,
            "ts_code": ["000003.SZ", "000002.SZ", "000001.SZ"],
            "turnover_rate_free": [None, 1, 3],
            "limit_up_count_10d": [None, 3, 1],
        }
    )
    selections = select_research_rules(frame)
    assert selections["equal_rank"].ts_code.tolist() == ["000001.SZ", "000002.SZ", "000003.SZ"]
    assert selections["limit_up_count_10d"].ts_code.iloc[0] == "000002.SZ"
    shuffled = select_research_rules(frame.iloc[::-1])
    pd.testing.assert_frame_equal(selections["random"], shuffled["random"])


def test_front_back_and_conservative_statistics_are_separate():
    candidates, prices = _case()
    front = evaluate_short_holding(candidates, prices)
    back = front.assign(rank=6, ts_code="300001.SZ", status="exit_blocked", net_return=float("nan"))
    groups = summarize_groups(pd.concat([front, back], ignore_index=True))
    overall = groups.loc[groups.dimension.eq("all")].set_index("group")
    assert overall.loc["front5", "win_rate"] == 1
    assert pd.isna(overall.loc["back5", "win_rate"])
    assert overall.loc["top10", "conservative_win_rate"] == 0.5
    assert overall.loc["back5", "exit_blocked_count"] == 1
    assert "growth" in groups.value.tolist()


def test_paired_block_intervals_use_dates_and_keep_missing_sessions():
    dates = pd.bdate_range("2024-01-01", periods=12)
    candidate = pd.DataFrame(
        {"signal_date": dates, "net_return": [0.1] * 12, "is_win": [True] * 12}
    )
    reference = candidate.assign(net_return=-0.1, is_win=False)
    result = paired_block_intervals(candidate, reference, dates, samples=50)
    assert result["status"] == "estimated"
    assert result["mean_return_lower"] == pytest.approx(0.1)
    assert result["win_rate_lift_lower"] == 1
    assert result == paired_block_intervals(candidate, reference, dates, samples=50)
    short = paired_block_intervals(candidate.iloc[:2], reference.iloc[:2], dates[:2])
    assert short["status"] == "insufficient_dates"


def test_period_boundary_uses_t_plus_four_for_every_horizon(tmp_path):
    candidates, prices = _case()
    selected = pd.concat([candidates, candidates.assign(signal_date=prices.trade_date.iloc[1])])
    periods = tmp_path / "periods.csv"
    pd.DataFrame({"period": ["check"], "start_date": [20240105], "end_date": [20240111]}).to_csv(
        periods, index=False
    )
    included, excluded = isolate_research_periods(selected, prices, periods)
    assert len(included) == len(excluded) == 1
    assert included.signal_date.iloc[0] == pd.Timestamp("2024-01-05")
    assert excluded.exclusion_reason.iloc[0] == "boundary_or_unknown_exit"


def test_rule_workflow_publishes_scenarios_without_picking_winner(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates, prices = _case()
    features = candidates.assign(turnover_rate_free=2, limit_up_count_10d=1)
    feature_path, price_path = tmp_path / "features.csv", tmp_path / "prices.csv"
    features.to_csv(feature_path, index=False)
    prices.to_csv(price_path, index=False)
    output = run_short_holding_research(
        feature_path, price_path, tmp_path / "outputs" / "rules", use_rules=True
    )
    selected = pd.read_csv(output / "selected.csv")
    assert selected.method.nunique() == 4
    groups = pd.read_csv(output / "groups.csv")
    assert set(groups.cost_rate) == {0.001, 0.003, 0.005}
    assert set(groups.entry_premium) == {0, 0.0025, 0.005}
    assert set(groups.holding_days) == {1, 2, 3}
    assert set(groups["group"]) == {"top10", "front5", "back5"}
    summary = json.loads((output / "summary.json").read_text())
    assert len(summary) == 12
    assert (output / "excluded.csv").exists()
    uncertainty = json.loads((output / "uncertainty.json").read_text())
    assert len(uncertainty) == 3
    assert all(value["status"] == "insufficient_dates" for value in uncertainty.values())


def test_incomplete_combined_rule_ranks_after_complete_scores():
    frame = pd.DataFrame(
        {
            "signal_date": [20240105] * 3,
            "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ"],
            "turnover_rate_free": [1, 2, 100],
            "limit_up_count_10d": [1, 2, None],
        }
    )
    selected = select_research_rules(frame)["equal_rank"]
    assert selected.ts_code.tolist() == ["000002.SZ", "000001.SZ", "000003.SZ"]
