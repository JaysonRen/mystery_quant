"""Synthetic graph and fixed feature checks for surge task three."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from mystery_quant.factors.surge_features import (
    MODEL_COLUMNS,
    SurgeFeatureContract,
    build_peer_graph,
    build_surge_features,
)


@pytest.fixture
def market() -> tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]]:
    calendar = tuple(pd.bdate_range("2024-01-01", "2024-07-10").date)
    codes = [f"{number:06d}.SZ" for number in range(1, 49)]
    daily_rows = []
    factor_rows = []
    basic_rows = []
    limit_rows = []
    status_rows = []
    for position, day in enumerate(calendar):
        wave = np.sin(position * 0.37)
        for index, code in enumerate(codes):
            price = 10.0 + index / 100
            daily_rows.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "open": price,
                    "high": price + 0.3,
                    "low": price - 0.2,
                    "close": price,
                    "pre_close": price,
                    "pct_chg": wave if index < 24 else -wave,
                    "amount": 60_000.0,
                }
            )
            factor_rows.append({"trade_date": day, "ts_code": code, "adj_factor": 1.0})
            basic_rows.append(
                {"trade_date": day, "ts_code": code, "turnover_rate": 3.2, "circ_mv": 100_000.0}
            )
            limit_rows.append(
                {"trade_date": day, "ts_code": code, "up_limit": price + 1, "down_limit": price - 1}
            )
            status_rows.append(
                {
                    "trade_date": day,
                    "ts_code": code,
                    "st_status": "not_marked",
                    "suspend_status": "not_marked",
                }
            )
    frames = {
        "daily": pd.DataFrame(daily_rows),
        "adj_factor": pd.DataFrame(factor_rows),
        "daily_basic": pd.DataFrame(basic_rows),
        "stock_limit": pd.DataFrame(limit_rows),
        "status": pd.DataFrame(status_rows),
    }
    return calendar, frames, dict.fromkeys(codes, 0)


def _graph(
    calendar: tuple[date, ...],
    frames: dict[str, pd.DataFrame],
    boards: dict[str, int],
    revision: str = "calculation_revision",
) -> pd.DataFrame:
    history = frames["daily"].merge(frames["status"], on=["trade_date", "ts_code"])
    return build_peer_graph(
        history, boards, date(2024, 7, 5), SurgeFeatureContract(calendar, revision=revision)
    )


def test_true_month_start_and_tie_order_are_stable(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards)
    history = frames["daily"].merge(frames["status"], on=["trade_date", "ts_code"])
    midmonth = build_peer_graph(history, boards, date(2024, 7, 9), SurgeFeatureContract(calendar))
    pd.testing.assert_frame_equal(graph, midmonth)
    first_july = next(day for day in calendar if day.month == 7)
    assert set(graph["graph_asof"]) == {max(day for day in calendar if day < first_july)}
    assert not (graph["ts_code"] == graph["peer_code"]).any()
    assert graph.groupby("ts_code").size().max() <= 20
    assert graph["correlation"].gt(0).all()
    first = graph.loc[graph["ts_code"].eq("000001.SZ"), "peer_code"].tolist()
    assert first == [f"{number:06d}.SZ" for number in range(2, 22)]


def test_fixed_columns_and_future_perturbation(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards)
    signal = next(day for day in calendar if day.month == 7)
    contract = SurgeFeatureContract(calendar, (signal,))
    original = build_surge_features(frames, calendar, graph, contract)
    assert original.revision == "calculation_revision"
    changed = {name: frame.copy() for name, frame in frames.items()}
    changed["daily"].loc[changed["daily"]["trade_date"] > signal, "close"] = 900
    after = build_surge_features(changed, calendar, graph, contract)
    pd.testing.assert_frame_equal(original.features, after.features)
    assert tuple(original.features.columns[-25:]) == MODEL_COLUMNS
    assert original.features["r1"].notna().all()
    assert original.features["amount_ratio"].eq(1).all()
    assert original.features["turnover_rate"].eq(3.2).all()
    assert original.features["log_circ_mv"].iloc[0] == pytest.approx(np.log(100_000))


def test_input_status_blocks_unknown_and_invalid_candidates(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    signal = next(day for day in calendar if day.month == 7)
    statuses = pd.DataFrame(
        {
            "signal_date": [signal] * 48,
            "ts_code": [f"{number:06d}.SZ" for number in range(1, 49)],
            "input_status": ["invalid", "unknown", *(["valid"] * 46)],
            "missing_reason": ["ohlc_inconsistent", "daily_missing", *([""] * 46)],
        }
    )
    contract = SurgeFeatureContract(calendar, (signal,))
    graph = _graph(calendar, frames, boards)
    result = build_surge_features(frames, calendar, graph, contract, statuses)
    rows = result.features.set_index("ts_code")
    for code, state, detail in (
        ("000001.SZ", "invalid", "ohlc_inconsistent"),
        ("000002.SZ", "unknown", "daily_missing"),
    ):
        assert rows.loc[code, "eligibility_status"] == "unknown"
        assert rows.loc[code, "eligibility_reason"] == f"input_{state}"
        assert rows.loc[code, "source_quality_flags"] == f"{state}:{detail}"
    assert rows.loc["000003.SZ", "source_quality_flags"] == ""
    assert tuple(result.features.columns[-25:]) == MODEL_COLUMNS

    for altered, message in (
        (statuses.drop(index=0), "does not cover"),
        (pd.concat([statuses, statuses.iloc[[0]]]), "duplicate"),
        (statuses.assign(input_status=["bad", *(["valid"] * 47)]), "unknown surge"),
        (statuses.drop(columns="missing_reason"), "incomplete"),
    ):
        with pytest.raises(ValueError, match=message):
            build_surge_features(frames, calendar, graph, contract, altered)


def test_literal_graph_matches_float32_argpartition_order(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards, "literal")
    first_july = next(day for day in calendar if day.month == 7)
    window = calendar[calendar.index(first_july) - 120 : calendar.index(first_july)]
    history = frames["daily"].loc[frames["daily"]["trade_date"].isin(window)].copy()
    history["r1"] = history["pct_chg"] / 100
    history["residual"] = history["r1"] - history.groupby("trade_date")["r1"].transform("median")
    wide = history.pivot(index="trade_date", columns="ts_code", values="residual")
    nodes = sorted(boards)
    matrix = wide.loc[list(window), nodes].to_numpy(dtype=np.float32, copy=True).T
    matrix -= matrix.mean(axis=1, keepdims=True)
    matrix /= np.sqrt(np.sum(matrix * matrix, axis=1, keepdims=True))
    correlations = matrix[0] @ matrix.T
    correlations[0] = -np.inf
    selected = np.argpartition(-correlations, 19)[:20]
    expected = [
        nodes[index]
        for index in sorted(selected, key=lambda index: -float(correlations[index]))
        if correlations[index] > 0
    ]
    actual = graph.loc[graph["ts_code"].eq(nodes[0]), "peer_code"].tolist()
    assert actual == expected


def test_literal_qualification_only_requires_r3_peer_count(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    signal = next(day for day in calendar if day.month == 7)
    literal_graph = _graph(calendar, frames, boards, "literal")
    target = "000001.SZ"
    peers = literal_graph.loc[literal_graph["ts_code"].eq(target), "peer_code"].head(11)
    frames["daily"].loc[
        frames["daily"]["trade_date"].eq(signal) & frames["daily"]["ts_code"].isin(peers),
        "amount",
    ] = np.nan
    literal = build_surge_features(
        frames, calendar, literal_graph, SurgeFeatureContract(calendar, (signal,), "literal")
    )
    revised = build_surge_features(
        frames,
        calendar,
        _graph(calendar, frames, boards),
        SurgeFeatureContract(calendar, (signal,)),
    )
    assert literal.revision == "literal"
    assert literal.features.set_index("ts_code").loc[target, "eligibility_status"] == "eligible"
    revised_row = revised.features.set_index("ts_code").loc[target]
    assert revised_row["eligibility_status"] == "unknown"
    assert revised_row["eligibility_reason"] == "peer_evidence_insufficient"


def test_missing_down_limit_is_unknown(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    signal = next(day for day in calendar if day.month == 7)
    frames["stock_limit"].loc[
        frames["stock_limit"]["trade_date"].eq(signal)
        & frames["stock_limit"]["ts_code"].eq("000001.SZ"),
        "down_limit",
    ] = np.nan
    result = build_surge_features(
        frames,
        calendar,
        _graph(calendar, frames, boards),
        SurgeFeatureContract(calendar, (signal,)),
    )
    row = result.features.set_index("ts_code").loc["000001.SZ"]
    assert row["eligibility_status"] == "unknown"
    assert row["eligibility_reason"] == "down_limit_unknown"


def test_missing_neighbor_amount_renormalizes_only_that_feature(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards)
    signal = next(day for day in calendar if day.month == 7)
    target = graph.iloc[0]["ts_code"]
    missing_peer = graph.loc[graph["ts_code"].eq(target), "peer_code"].iloc[0]
    frames["daily"].loc[
        frames["daily"]["trade_date"].eq(signal) & frames["daily"]["ts_code"].eq(missing_peer),
        "amount",
    ] = np.nan
    revised = build_surge_features(
        frames, calendar, graph, SurgeFeatureContract(calendar, (signal,))
    )
    literal_graph = _graph(calendar, frames, boards, "literal")
    literal = build_surge_features(
        frames,
        calendar,
        literal_graph,
        SurgeFeatureContract(calendar, (signal,), "literal"),
    )
    revised_row = revised.features.set_index("ts_code").loc[target]
    literal_row = literal.features.set_index("ts_code").loc[target]
    assert revised_row["peer_amount_ratio"] == pytest.approx(1)
    assert literal_row["peer_amount_ratio"] < 1
    quality = revised.feature_quality.loc[
        revised.feature_quality["ts_code"].eq(target)
        & revised.feature_quality["feature_name"].eq("peer_amount_ratio")
    ]
    assert quality.iloc[0]["valid_peer_count"] >= 10


def test_missing_market_session_does_not_compress_rolling_window(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards)
    signal = next(day for day in calendar if day.month == 7)
    missing_day = calendar[calendar.index(signal) - 5]
    code = "000001.SZ"
    frames["daily"] = frames["daily"].loc[
        ~(frames["daily"]["trade_date"].eq(missing_day) & frames["daily"]["ts_code"].eq(code))
    ]
    result = build_surge_features(
        frames, calendar, graph, SurgeFeatureContract(calendar, (signal,))
    )
    row = result.features.set_index("ts_code").loc[code]
    assert pd.isna(row["amount_ratio"])
    assert pd.isna(row["distance_ma20"])
    assert pd.notna(row["r3"])


def test_graph_excludes_missing_history_and_unknown_st(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    history = frames["daily"].merge(frames["status"], on=["trade_date", "ts_code"])
    first_july = next(day for day in calendar if day.month == 7)
    cutoff = max(day for day in calendar if day < first_july)
    missing_code = "000001.SZ"
    unknown_code = "000002.SZ"
    history = history.loc[
        ~(history["trade_date"].eq(calendar[50]) & history["ts_code"].eq(missing_code))
    ].copy()
    history.loc[
        history["trade_date"].eq(cutoff) & history["ts_code"].eq(unknown_code),
        "st_status",
    ] = "unknown"
    graph = build_peer_graph(history, boards, first_july, SurgeFeatureContract(calendar))
    assert missing_code not in set(graph["ts_code"])
    assert unknown_code not in set(graph["ts_code"])
    assert missing_code not in set(graph["peer_code"])
    assert unknown_code not in set(graph["peer_code"])
    result = build_surge_features(
        frames, calendar, graph, SurgeFeatureContract(calendar, (first_july,))
    )
    assert result.features.set_index("ts_code").loc[unknown_code, "eligibility_status"] == "unknown"


def test_known_ineligibility_and_unknown_observation_are_separate(
    market: tuple[tuple[date, ...], dict[str, pd.DataFrame], dict[str, int]],
) -> None:
    calendar, frames, boards = market
    graph = _graph(calendar, frames, boards)
    signal = next(day for day in calendar if day.month == 7)
    frames["daily"].loc[
        frames["daily"]["trade_date"].eq(signal) & frames["daily"]["ts_code"].eq("000001.SZ"),
        "close",
    ] = 2.5
    frames["status"].loc[
        frames["status"]["trade_date"].eq(signal) & frames["status"]["ts_code"].eq("000002.SZ"),
        "st_status",
    ] = "unknown"
    frames["status"].loc[
        frames["status"]["trade_date"].eq(signal) & frames["status"]["ts_code"].eq("000003.SZ"),
        "st_status",
    ] = "marked"
    result = build_surge_features(
        frames, calendar, graph, SurgeFeatureContract(calendar, (signal,))
    )
    rows = result.features.set_index("ts_code")
    assert rows.loc["000001.SZ", "eligibility_status"] == "ineligible"
    assert rows.loc["000001.SZ", "eligibility_reason"] == "daily_price_below_floor"
    assert rows.loc["000002.SZ", "eligibility_status"] == "unknown"
    assert rows.loc["000003.SZ", "eligibility_status"] == "ineligible"
