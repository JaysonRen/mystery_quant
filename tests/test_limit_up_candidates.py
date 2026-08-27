"""Limit-up candidate and target contract tests."""

from __future__ import annotations

from datetime import date

import pandas as pd

from mystery_quant.selection.limit_up_candidates import (
    TARGET_COLUMN,
    attach_next_limit_up_target,
    select_limit_up_candidates,
)


def _daily(rows: list[tuple[object, ...]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["ts_code", "trade_date", "open", "high", "low", "close", "pre_close"],
    )


def _limits(rows: list[tuple[object, ...]]) -> pd.DataFrame:
    return pd.DataFrame(
        rows,
        columns=["ts_code", "trade_date", "up_limit", "down_limit"],
    )


def _empty_st() -> pd.DataFrame:
    return pd.DataFrame(columns=["ts_code", "trade_date"])


def test_candidate_boundaries_exclude_untradable_rows() -> None:
    signal_date = date(2020, 1, 2)
    daily = _daily(
        [
            ("600001.SH", signal_date, 10.30, 11.0, 10.1, 11.0, 10.0),
            ("600002.SH", signal_date, 10.301, 11.0, 10.1, 11.0, 10.0),
            ("600003.SH", signal_date, 10.0, 11.0, 10.0, 10.9, 10.0),
            ("600004.SH", signal_date, 11.0, 11.0, 11.0, 11.0, 10.0),
            ("600005.SH", signal_date, None, 11.0, 10.0, 11.0, 10.0),
        ]
    )
    limits = _limits([(code, signal_date, 11.0, 9.0) for code in daily["ts_code"]])

    result = select_limit_up_candidates(
        daily,
        limits,
        _empty_st(),
        st_coverage_start=date(2019, 1, 1),
    )

    assert list(result["ts_code"]) == ["600001.SH"]


def test_candidate_excludes_authoritative_and_early_proxy_st() -> None:
    daily = _daily(
        [
            ("600001.SH", date(2016, 1, 4), 9.9, 10.5, 9.8, 10.5, 10.0),
            ("600002.SH", date(2016, 1, 4), 10.0, 11.0, 9.9, 11.0, 10.0),
            ("600003.SH", date(2016, 8, 9), 10.0, 11.0, 9.9, 11.0, 10.0),
            ("600004.SH", date(2016, 8, 9), 10.0, 11.0, 9.9, 11.0, 10.0),
        ]
    )
    limits = _limits(
        [
            ("600001.SH", date(2016, 1, 4), 10.5, 9.5),
            ("600002.SH", date(2016, 1, 4), 11.0, 9.0),
            ("600003.SH", date(2016, 8, 9), 11.0, 9.0),
            ("600004.SH", date(2016, 8, 9), 11.0, 9.0),
        ]
    )
    stock_st = pd.DataFrame([("600003.SH", date(2016, 8, 9))], columns=["ts_code", "trade_date"])

    result = select_limit_up_candidates(
        daily,
        limits,
        stock_st,
        st_coverage_start=date(2016, 8, 9),
    )

    assert set(result["ts_code"]) == {"600002.SH", "600004.SH"}


def test_target_uses_next_global_session_and_preserves_unknown() -> None:
    candidates = pd.DataFrame(
        [
            ("600001.SH", date(2020, 1, 3)),
            ("600002.SH", date(2020, 1, 3)),
            ("600003.SH", date(2020, 1, 3)),
            ("600001.SH", date(2020, 1, 6)),
        ],
        columns=["ts_code", "trade_date"],
    )
    future_daily = pd.DataFrame(
        [
            ("600001.SH", date(2020, 1, 6), 11.0),
            ("600002.SH", date(2020, 1, 6), 10.5),
            ("600003.SH", date(2020, 1, 6), 11.0),
        ],
        columns=["ts_code", "trade_date", "close"],
    )
    future_limit = pd.DataFrame(
        [
            ("600001.SH", date(2020, 1, 6), 11.0),
            ("600002.SH", date(2020, 1, 6), 11.0),
        ],
        columns=["ts_code", "trade_date", "up_limit"],
    )

    result = attach_next_limit_up_target(
        candidates,
        future_daily,
        future_limit,
        [date(2020, 1, 3), date(2020, 1, 6)],
    ).set_index(["ts_code", "trade_date"])

    assert result.loc[("600001.SH", pd.Timestamp("2020-01-03")), TARGET_COLUMN] == 1
    assert result.loc[("600002.SH", pd.Timestamp("2020-01-03")), TARGET_COLUMN] == 0
    assert pd.isna(result.loc[("600003.SH", pd.Timestamp("2020-01-03")), TARGET_COLUMN])
    assert pd.isna(result.loc[("600001.SH", pd.Timestamp("2020-01-06")), TARGET_COLUMN])
    assert str(result[TARGET_COLUMN].dtype) == "Int8"
