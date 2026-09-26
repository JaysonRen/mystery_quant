"""Synthetic checks for frozen surge rule ranks and status-complete summaries."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from mystery_quant.dataset.surge_labels import build_surge_labels
from mystery_quant.factors.surge_features import SurgeFeatureResult
from mystery_quant.research.surge_probe import (
    freeze_surge_rule_candidates,
    summarize_surge_rule_probe,
)
from mystery_quant.strategies.surge_policy import SurgeLabelContract


@pytest.fixture
def market() -> tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]]:
    calendar = tuple(pd.bdate_range("2024-06-03", periods=30).date)
    signal = calendar[25]
    codes = [f"{number:06d}.SZ" for number in range(1, 9)]
    rows = []
    quality = []
    daily = []
    factor = []
    limit = []
    status = []
    for code in codes:
        number = int(code[:6])
        rows.append(
            {
                "signal_date": signal,
                "ts_code": code,
                "board": 0,
                "r1": 0.01,
                "r5": 0.02,
                "distance_ma20": 0.01,
                "distance_high20": -0.02,
                "range_ratio": 0.8,
                "close_location": 0.7,
                "peer_r3": 0.03,
                "peer_breadth": 0.65,
                "peer_acceleration": number / 100,
                "peer_amount_ratio": 1.2,
                "peer_minus_self": number / 100,
                "peer_weight_mean": 0.8,
            }
        )
        quality.append(
            {
                "signal_date": signal,
                "ts_code": code,
                "feature_name": "peer_r3",
                "valid_peer_count": 20,
            }
        )
        for day in calendar:
            daily.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "close": 10.0,
                    "high": 10.3,
                    "amount": 60_000.0,
                }
            )
            factor.append({"trade_date": day, "ts_code": code, "adj_factor": 1.0})
            limit.append({"trade_date": day, "ts_code": code, "up_limit": 11.5, "down_limit": 9.0})
            status.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "st_status": "not_marked",
                    "suspend_status": "not_marked",
                }
            )
    return (
        calendar,
        signal,
        pd.DataFrame(rows),
        pd.DataFrame(quality),
        {
            "daily": pd.DataFrame(daily),
            "adj_factor": pd.DataFrame(factor),
            "stock_limit": pd.DataFrame(limit),
            "status": pd.DataFrame(status),
        },
    )


def _freeze(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
    revision: str = "calculation_revision",
):
    calendar, signal, features, quality, raw = market
    return freeze_surge_rule_candidates(
        SurgeFeatureResult(features, quality, revision), raw, calendar, (signal,), revision
    )


def test_pattern_percentiles_and_code_ties_are_frozen(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    calendar, signal, features, quality, raw = market
    features.loc[features["ts_code"].eq("000008.SZ"), "peer_breadth"] = 0.5
    original = _freeze(market)
    changed = {name: frame.copy() for name, frame in raw.items()}
    changed["daily"].loc[changed["daily"]["trade_date"] > signal, "close"] = 900
    later = freeze_surge_rule_candidates(
        SurgeFeatureResult(features, quality, "calculation_revision"),
        changed,
        calendar,
        (signal,),
    )
    pd.testing.assert_frame_equal(original.candidates, later.candidates)
    assert original.funnel.iloc[0][["eligible", "box", "pattern", "context"]].tolist() == [
        8,
        8,
        8,
        7,
    ]
    shape = original.candidates.loc[original.candidates["recipe"].eq("shape_only")]
    assert shape["ts_code"].tolist() == [f"{number:06d}.SZ" for number in range(1, 6)]
    peer = original.candidates.loc[original.candidates["recipe"].eq("peer_diffusion")]
    assert peer.iloc[0]["ts_code"] == "000007.SZ"
    assert peer.iloc[0]["full_score"] == pytest.approx(
        0.30 * (7 / 8) + 0.25 * (5 / 8) + 0.15 * (4.5 / 8) + 0.15 * (7 / 8) + 0.15 * (4.5 / 8)
    )
    assert len(original.label_candidates()) < len(original.candidates)


def test_repair_uses_previous_market_day_and_board_boundaries(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    calendar, _signal, features, _quality, raw = market
    code = "000001.SZ"
    features.loc[features["ts_code"].eq(code), "distance_high20"] = -0.10
    raw["daily"].loc[
        raw["daily"]["ts_code"].eq(code) & raw["daily"]["trade_date"].eq(calendar[24]),
        ["close", "high"],
    ] = [9.0, 9.3]
    frozen = _freeze(market)
    row = frozen.qualification.set_index("ts_code").loc[code]
    assert row["is_repair"] and row["is_pattern"]
    raw["daily"].loc[
        raw["daily"]["ts_code"].eq(code) & raw["daily"]["trade_date"].eq(calendar[24]),
        "high",
    ] = 10.2
    assert not _freeze(market).qualification.set_index("ts_code").loc[code, "is_repair"]
    raw["daily"].loc[
        raw["daily"]["ts_code"].eq(code) & raw["daily"]["trade_date"].eq(calendar[24]),
        "high",
    ] = np.nan
    assert (
        _freeze(market).qualification.set_index("ts_code").loc[code, "pattern_reason"]
        == "pattern_input_unknown"
    )
    features.loc[features["ts_code"].eq("000002.SZ"), ["board", "distance_high20"]] = [1, -0.07]
    assert _freeze(market).qualification.set_index("ts_code").loc["000002.SZ", "is_box"]


def test_missing_session_unknown_status_and_amount_units(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    calendar, signal, features, _quality, raw = market
    raw["daily"] = raw["daily"].loc[
        ~(raw["daily"]["ts_code"].eq("000001.SZ") & raw["daily"]["trade_date"].eq(calendar[20]))
    ]
    raw["status"].loc[
        raw["status"]["ts_code"].eq("000002.SZ") & raw["status"]["trade_date"].eq(signal),
        "st_status",
    ] = "unknown"
    raw["daily"].loc[
        raw["daily"]["ts_code"].eq("000003.SZ") & raw["daily"]["trade_date"].eq(signal),
        "amount",
    ] = 19_999.0
    features.loc[features["ts_code"].eq("000004.SZ"), "r1"] = -0.001
    result = _freeze(market).qualification.set_index("ts_code")
    assert result.loc["000001.SZ", "rule_reason"] == "amount20_unknown"
    assert result.loc["000002.SZ", "rule_status"] == "unknown"
    assert result.loc["000003.SZ", "rule_reason"] == "amount_below_floor"
    assert result.loc["000004.SZ", "rule_reason"] == "r1_outside_rule_range"
    raw["stock_limit"].loc[
        raw["stock_limit"]["ts_code"].eq("000005.SZ") & raw["stock_limit"]["trade_date"].eq(signal),
        "down_limit",
    ] = np.nan
    assert (
        _freeze(market).qualification.set_index("ts_code").loc["000005.SZ", "rule_reason"]
        == "down_limit_unknown"
    )


def test_literal_keeps_missing_score_but_revision_excludes_it(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    _, _, features, _, _ = market
    features.loc[
        features["ts_code"].isin(["000004.SZ", "000005.SZ", "000006.SZ", "000007.SZ", "000008.SZ"]),
        "peer_acceleration",
    ] = np.nan
    literal = _freeze(market, "literal")
    revised = _freeze(market)
    literal_peer = literal.candidates.loc[literal.candidates["recipe"].eq("peer_diffusion")]
    revised_peer = revised.candidates.loc[revised.candidates["recipe"].eq("peer_diffusion")]
    assert len(literal_peer) == 5
    assert len(revised_peer) == 3
    assert pd.isna(literal_peer.iloc[-1]["score"])


def test_empty_candidate_day_retains_zero_funnel(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    _, _, features, _, _ = market
    features["r1"] = -0.01
    frozen = _freeze(market)
    assert frozen.candidates.empty
    assert frozen.label_candidates().empty
    assert frozen.funnel.iloc[0][["pattern", "context", "shape_top5", "peer_top5"]].eq(0).all()
    events = pd.DataFrame(
        columns=[
            "signal_date",
            "ts_code",
            "calculation_revision",
            "cost_scenario",
            "entry_status",
            "exit_status",
            "net_return",
        ]
    )
    summary = summarize_surge_rule_probe(frozen, events)
    assert summary.linked_events.empty
    assert summary.metrics["signals"].eq(0).all()


def test_revision_identity_and_real_label_interface(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    calendar, signal, features, quality, raw = market
    with pytest.raises(ValueError, match="feature and rule calculation revisions differ"):
        freeze_surge_rule_candidates(
            SurgeFeatureResult(features, quality, "literal"), raw, calendar, (signal,)
        )
    frozen = _freeze(market)
    bars = (
        raw["daily"]
        .loc[raw["daily"]["trade_date"].ge(signal)]
        .rename(columns={"trade_date": "session_date"})
    )
    bars = (
        bars.merge(
            raw["adj_factor"].rename(columns={"trade_date": "session_date"}),
            on=["session_date", "ts_code"],
        )
        .merge(
            raw["stock_limit"].rename(columns={"trade_date": "session_date"}),
            on=["session_date", "ts_code"],
        )
        .merge(
            raw["status"].rename(columns={"trade_date": "session_date"}),
            on=["session_date", "ts_code"],
        )
    )
    bars = bars.assign(open=10.0, low=9.8, pre_close=10.0, suspend_type=None, suspend_timing=None)
    events = build_surge_labels(frozen.label_candidates(), bars, calendar, SurgeLabelContract())
    summary = summarize_surge_rule_probe(frozen, events)
    assert set(summary.linked_events["cost_scenario"]) == {"10bp", "25bp"}
    assert not summary.linked_events["outcome"].eq("label_missing").any()
    assert (
        summary.metrics.loc[
            summary.metrics["recipe"].eq("shape_only") & summary.metrics["rank_group"].eq("Top5"),
            "signals",
        ]
        .eq(5)
        .all()
    )


def test_literal_summary_requires_both_resolved_scenarios(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    frozen = _freeze(market, "literal")
    first = frozen.label_candidates().iloc[0]
    events = pd.DataFrame(
        [
            {
                "signal_date": first.signal_date,
                "ts_code": first.ts_code,
                "calculation_revision": "literal",
                "cost_scenario": scenario,
                "entry_status": "bought_proxy",
                "exit_status": "resolved_proxy" if scenario == "10bp" else "exit_limit_blocked",
                "net_return": 0.02 if scenario == "10bp" else np.nan,
            }
            for scenario in ("10bp", "25bp")
        ]
    )
    summary = summarize_surge_rule_probe(frozen, events)
    ten = summary.linked_events.loc[
        summary.linked_events["ts_code"].eq(first.ts_code)
        & summary.linked_events["cost_scenario"].eq("10bp")
    ]
    assert set(ten["outcome"]) == {"unpaired_resolved"}
    ten_metrics = summary.metrics.loc[summary.metrics["cost_scenario"].eq("10bp")]
    assert ten_metrics["resolved_count"].eq(0).all()


def test_scenario_summary_keeps_top1_and_every_state(
    market: tuple[tuple[date, ...], date, pd.DataFrame, pd.DataFrame, dict[str, pd.DataFrame]],
) -> None:
    frozen = _freeze(market)
    labels = frozen.label_candidates()
    first = frozen.candidates.loc[frozen.candidates["recipe"].eq("shape_only")].iloc[0]
    events = []
    for row in labels.itertuples(index=False):
        for scenario in (10, 25):
            not_bought = row.ts_code == first["ts_code"]
            events.append(
                {
                    "signal_date": row.signal_date,
                    "ts_code": row.ts_code,
                    "cost_scenario": f"{scenario}bp",
                    "calculation_revision": "calculation_revision",
                    "entry_status": "not_bought" if not_bought else "bought_proxy",
                    "exit_status": "not_bought"
                    if not_bought
                    else ("exit_limit_blocked" if scenario == 25 else "resolved_proxy"),
                    "net_return": np.nan if not_bought or scenario == 25 else 0.02,
                }
            )
    summary = summarize_surge_rule_probe(frozen, pd.DataFrame(events))
    top1 = summary.metrics.loc[
        summary.metrics["recipe"].eq("shape_only")
        & summary.metrics["rank_group"].eq("Top1")
        & summary.metrics["cost_scenario"].eq("10bp")
    ].iloc[0]
    assert top1["signals"] == 1
    assert top1["not_bought_count"] == 1
    assert top1["resolved_count"] == 0
    assert pd.isna(top1["mean_net_return"])
    for row in summary.metrics.itertuples(index=False):
        assert row.signals == sum(
            (
                row.resolved_count,
                row.not_bought_count,
                row.insufficient_lot_budget_count,
                row.entry_unknown_count,
                row.exit_unknown_count,
                row.exit_blocked_count,
                row.pending_count,
                row.right_censored_count,
                row.corporate_action_unknown_count,
                row.label_missing_count,
                row.unpaired_resolved_count,
                row.other_status_count,
            )
        )
    assert (
        summary.linked_events.loc[summary.linked_events["cost_scenario"].eq("25bp"), "net_return"]
        .isna()
        .all()
    )
    event_frame = pd.DataFrame(events)
    missing = event_frame.loc[
        ~(event_frame["ts_code"].eq(first["ts_code"]) & event_frame["cost_scenario"].eq("25bp"))
    ]
    incomplete = summarize_surge_rule_probe(frozen, missing)
    top1_stress = incomplete.metrics.loc[
        incomplete.metrics["recipe"].eq("shape_only")
        & incomplete.metrics["rank_group"].eq("Top1")
        & incomplete.metrics["cost_scenario"].eq("25bp")
    ].iloc[0]
    assert top1_stress["signals"] == 1
    assert top1_stress["label_missing_count"] == 1
