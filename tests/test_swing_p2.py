"""Offline acceptance tests for the short-swing P2 data and rule layer."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import mystery_quant.dataset.swing_workflow as swing_workflow
from mystery_quant.config import Settings
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.dataset.swing_labels import SWING_LABEL_COLUMNS, build_swing_labels
from mystery_quant.dataset.swing_workflow import SwingDatasetBuildError, SwingDatasetWorkflow
from mystery_quant.factors.swing_features import (
    SWING_FEATURE_COLUMNS,
    build_swing_features,
)
from mystery_quant.selection.swing_contract import SWING_MODEL_FEATURE_COLUMNS
from mystery_quant.selection.swing_universe import build_swing_universe
from mystery_quant.strategies.swing import (
    select_random_control,
    select_random_controls_for_date,
    select_trend_pullback,
)


def _source_frames(days: int = 130) -> tuple[list[date], dict[str, pd.DataFrame]]:
    sessions = [date(2024, 1, 1) + timedelta(days=index) for index in range(days)]
    daily_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    limit_rows: list[dict[str, object]] = []
    adj_rows: list[dict[str, object]] = []
    for index, session in enumerate(sessions):
        pre_close = 10.0 + index * 0.01
        for code in ("600001.SH", "600002.SH"):
            close = pre_close * 1.002
            daily_rows.append(
                {
                    "ts_code": code,
                    "trade_date": session,
                    "open": pre_close,
                    "high": close + 0.1,
                    "low": pre_close - 0.1,
                    "close": close,
                    "pre_close": pre_close,
                    "amount": 60_000.0,
                }
            )
            basic_rows.append(
                {
                    "ts_code": code,
                    "trade_date": session,
                    "turnover_rate": 2.0,
                    "circ_mv": 800_000.0,
                }
            )
            limit_rows.append(
                {
                    "ts_code": code,
                    "trade_date": session,
                    "pre_close": pre_close,
                    "up_limit": round(pre_close * 1.10, 2),
                    "down_limit": round(pre_close * 0.90, 2),
                }
            )
            adj_rows.append({"ts_code": code, "trade_date": session, "adj_factor": 1.0})
    empty_events = pd.DataFrame(columns=["ts_code", "trade_date"])
    return sessions, {
        STOCK_DAILY_DATASET: pd.DataFrame(daily_rows),
        STOCK_DAILY_BASIC_DATASET: pd.DataFrame(basic_rows),
        STOCK_LIMIT_DATASET: pd.DataFrame(limit_rows),
        STOCK_ADJ_FACTOR_DATASET: pd.DataFrame(adj_rows),
        STOCK_ST_DATASET: empty_events,
        STOCK_SUSPEND_DATASET: empty_events,
    }


def _empty_observations(sessions: list[date]) -> pd.DataFrame:
    return pd.DataFrame(
        {"partition_date": sessions, "observation_status": ["empty_confirmed"] * len(sessions)}
    )


def test_swing_universe_keeps_reasons_and_requires_status_evidence() -> None:
    sessions, frames = _source_frames()
    observations = _empty_observations(sessions)
    universe = build_swing_universe(
        frames[STOCK_DAILY_DATASET],
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_LIMIT_DATASET],
        frames[STOCK_ST_DATASET],
        sessions,
        stock_st_observations=observations,
    )

    latest = universe.loc[universe["signal_date"].eq(sessions[-1])]
    assert latest["eligibility_status"].tolist() == ["eligible", "eligible"]
    assert latest["observed_history_count"].tolist() == [130, 130]

    without_evidence = build_swing_universe(
        frames[STOCK_DAILY_DATASET],
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_LIMIT_DATASET],
        frames[STOCK_ST_DATASET],
        sessions,
    )
    assert set(without_evidence["eligibility_reason"]) == {"risk_status_unknown"}


def test_swing_universe_uses_closed_two_percent_cents_boundary() -> None:
    sessions, frames = _source_frames()
    observations = _empty_observations(sessions)
    daily = frames[STOCK_DAILY_DATASET].copy()
    latest = daily["trade_date"].eq(sessions[-1]) & daily["ts_code"].eq("600001.SH")
    daily.loc[latest, ["open", "high", "low", "close", "pre_close"]] = [
        500.0,
        510.0,
        490.0,
        500.0,
        463.64,
    ]
    limits = frames[STOCK_LIMIT_DATASET].copy()
    latest_limit = limits["trade_date"].eq(sessions[-1]) & limits["ts_code"].eq("600001.SH")
    limits.loc[latest_limit, ["pre_close", "up_limit", "down_limit"]] = [
        463.64,
        510.0,
        417.28,
    ]
    boundary = build_swing_universe(
        daily,
        frames[STOCK_ADJ_FACTOR_DATASET],
        limits,
        frames[STOCK_ST_DATASET],
        sessions,
        stock_st_observations=observations,
    )
    row = boundary.loc[
        (boundary["signal_date"] == sessions[-1]) & (boundary["ts_code"] == "600001.SH")
    ].iloc[0]
    assert row["eligibility_status"] == "eligible"

    daily.loc[latest, ["open", "high", "low", "close"]] = [
        500.01,
        510.0,
        490.0,
        500.01,
    ]
    below_boundary = build_swing_universe(
        daily,
        frames[STOCK_ADJ_FACTOR_DATASET],
        limits,
        frames[STOCK_ST_DATASET],
        sessions,
        stock_st_observations=observations,
    )
    row = below_boundary.loc[
        (below_boundary["signal_date"] == sessions[-1]) & (below_boundary["ts_code"] == "600001.SH")
    ].iloc[0]
    assert row["eligibility_reason"] == "too_close_to_upper_limit"


def test_swing_universe_requires_the_full_ma20_slope_window() -> None:
    sessions, frames = _source_frames()
    observations = _empty_observations(sessions)
    daily = frames[STOCK_DAILY_DATASET].copy()
    missing_date = sessions[-1 - 24]
    missing = daily["trade_date"].eq(missing_date) & daily["ts_code"].eq("600001.SH")
    daily = daily.loc[~missing].copy()

    universe = build_swing_universe(
        daily,
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_LIMIT_DATASET],
        frames[STOCK_ST_DATASET],
        sessions,
        stock_st_observations=observations,
    )
    row = universe.loc[
        (universe["signal_date"] == sessions[-1]) & (universe["ts_code"] == "600001.SH")
    ].iloc[0]
    assert row["eligibility_reason"] == "incomplete_required_window"


def test_swing_features_have_fixed_order_and_are_truncated_at_signal_date() -> None:
    sessions, frames = _source_frames()
    observations = _empty_observations(sessions)
    before = build_swing_features(
        frames[STOCK_DAILY_DATASET],
        frames[STOCK_DAILY_BASIC_DATASET],
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_LIMIT_DATASET],
        sessions,
        stock_st=frames[STOCK_ST_DATASET],
        stock_st_observations=observations,
    )
    target = before.loc[
        (before["signal_date"] == sessions[100]) & (before["ts_code"] == "600001.SH")
    ].iloc[0]
    assert tuple(before.columns[2:32]) == SWING_MODEL_FEATURE_COLUMNS
    assert tuple(before.columns) == SWING_FEATURE_COLUMNS

    changed = {name: frame.copy() for name, frame in frames.items()}
    future = changed[STOCK_DAILY_DATASET]["trade_date"] > sessions[100]
    changed[STOCK_DAILY_DATASET].loc[future, "close"] = 999.0
    changed[STOCK_DAILY_DATASET].loc[future, "high"] = 1000.0
    after = build_swing_features(
        changed[STOCK_DAILY_DATASET],
        changed[STOCK_DAILY_BASIC_DATASET],
        changed[STOCK_ADJ_FACTOR_DATASET],
        changed[STOCK_LIMIT_DATASET],
        sessions,
        stock_st=changed[STOCK_ST_DATASET],
        stock_st_observations=observations,
    )
    changed_target = after.loc[
        (after["signal_date"] == sessions[100]) & (after["ts_code"] == "600001.SH")
    ].iloc[0]
    for column in SWING_MODEL_FEATURE_COLUMNS:
        if pd.isna(target[column]):
            assert pd.isna(changed_target[column])
        else:
            assert changed_target[column] == target[column]


def test_swing_features_prefer_limit_reference_close_for_open_gap() -> None:
    sessions, frames = _source_frames()
    observations = _empty_observations(sessions)
    daily = frames[STOCK_DAILY_DATASET].copy()
    target = daily["trade_date"].eq(sessions[-1]) & daily["ts_code"].eq("600001.SH")
    daily.loc[target, "pre_close"] = daily.loc[target, "pre_close"] * 2
    features = build_swing_features(
        daily,
        frames[STOCK_DAILY_BASIC_DATASET],
        frames[STOCK_ADJ_FACTOR_DATASET],
        frames[STOCK_LIMIT_DATASET],
        sessions,
        stock_st=frames[STOCK_ST_DATASET],
        stock_st_observations=observations,
    )
    row = features.loc[
        (features["signal_date"] == sessions[-1]) & (features["ts_code"] == "600001.SH")
    ].iloc[0]
    assert row["open_gap_1d"] == 0


def test_trend_pullback_ranks_full_universe_before_filter() -> None:
    signal_date = date(2024, 1, 8)
    rows = [
        {
            "signal_date": signal_date,
            "ts_code": code,
            "eligibility_status": "eligible",
            "relative_return_20d": relative,
            "distance_ma5": -0.01,
            "close_location": 0.7,
            "volatility_20d": 0.02,
            "distance_ma20": 0.03,
            "ma20_slope_5d": 0.01,
            "return_20d": 0.05,
            "return_3d": -0.02,
            "atr14_pct": 0.03,
            "market_breadth_ma20": 0.5,
            "market_return_1d": 0.0,
        }
        for code, relative in (("600001.SH", 0.8), ("600002.SH", 0.5), ("600003.SH", 0.2))
    ]
    selected = select_trend_pullback(pd.DataFrame(rows))
    assert selected["ts_code"].tolist() == ["600001.SH", "600002.SH", "600003.SH"]
    assert selected["score"].tolist() == sorted(selected["score"], reverse=True)


def test_random_control_is_seeded_and_matches_reference_intention_count() -> None:
    signal_date = date(2024, 1, 8)
    frame = pd.DataFrame(
        [
            {
                "signal_date": signal_date,
                "ts_code": f"60000{index}.SH",
                "eligibility_status": "eligible",
                "market_breadth_ma20": 0.5,
                "market_return_1d": 0.0,
                "log_median_amount20": 17.0 + index,
                "volatility_20d": 0.01 + index / 100,
            }
            for index in range(1, 7)
        ]
    )
    reference = frame.iloc[:3].loc[:, ["signal_date", "ts_code"]]
    first = select_random_control(frame, seed=17, reference_candidates=reference)
    second = select_random_control(frame, seed=17, reference_candidates=reference)
    assert first.equals(second)
    assert len(first.index) == 3
    assert first["ts_code"].nunique() == 3


def test_multi_seed_random_controls_match_individual_seed_draws() -> None:
    signal_date = date(2024, 1, 8)
    frame = pd.DataFrame(
        [
            {
                "signal_date": signal_date,
                "ts_code": f"60000{index}.SH",
                "eligibility_status": "eligible",
                "market_breadth_ma20": 0.5,
                "market_return_1d": 0.0,
                "log_median_amount20": 17.0 + index,
                "volatility_20d": 0.01 + index / 100,
            }
            for index in range(1, 7)
        ]
    )
    seeds = (0, 17, 199)
    batch = select_random_controls_for_date(
        frame,
        generators={seed: np.random.default_rng(seed) for seed in seeds},
        target_count=3,
    )

    for seed in seeds:
        expected = select_random_control(
            frame,
            seed=seed,
            reference_candidates=frame.iloc[:3].loc[:, ["signal_date", "ts_code"]],
        )
        pd.testing.assert_frame_equal(batch[seed], expected)


def _label_frames() -> tuple[list[date], pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    sessions = [date(2024, 2, 1) + timedelta(days=index) for index in range(7)]
    closes = [10.0, 10.0, 9.7, 9.0, 9.0, 10.0, 10.0]
    opens = [10.0, 10.0, 10.0, 9.0, 9.0, 10.0, 10.0]
    daily = pd.DataFrame(
        [
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "open": open_price,
                "high": max(open_price, close) + 0.1,
                "low": min(open_price, close) - 0.1,
                "close": close,
                "pre_close": 10.0,
            }
            for session, open_price, close in zip(sessions, opens, closes, strict=True)
        ]
    )
    limits = pd.DataFrame(
        {
            "ts_code": ["600001.SH"] * len(sessions),
            "trade_date": sessions,
            "pre_close": [10.0] * len(sessions),
            "up_limit": [11.0] * len(sessions),
            "down_limit": [9.0] * len(sessions),
        }
    )
    factors = pd.DataFrame(
        {"ts_code": ["600001.SH"] * len(sessions), "trade_date": sessions, "adj_factor": [1.0] * 7}
    )
    empty = pd.DataFrame(columns=["ts_code", "trade_date"])
    return sessions, daily, limits, factors, empty


def test_swing_labels_reuse_fee_kernel_and_keep_delayed_exit() -> None:
    sessions, daily, limits, factors, empty = _label_frames()
    observations = _empty_observations(sessions)
    labels = build_swing_labels(
        pd.DataFrame({"signal_date": [sessions[0]], "ts_code": ["600001.SH"]}),
        daily,
        limits,
        empty,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    )
    row = labels.iloc[0]
    assert tuple(labels.columns) == SWING_LABEL_COLUMNS
    assert row["entry_quantity"] == 900
    assert row["entry_total_cost_cents"] == 901_409
    assert row["actual_exit_date"] == sessions[5]
    assert row["success_h3"] == 0
    assert row["actual_holding_nights"] == 4
    assert row["delayed_exit_sessions"] == 2
    assert row["fixed_h2_status"] == "blocked"


def test_swing_labels_compare_success_with_cost_and_wait_for_h3_maturity() -> None:
    sessions, daily, limits, factors, empty = _label_frames()
    observations = _empty_observations(sessions)
    signal = pd.DataFrame({"signal_date": [sessions[0]], "ts_code": ["600001.SH"]})

    early = build_swing_labels(
        signal,
        daily,
        limits,
        empty,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
        as_of_date=sessions[3],
    ).iloc[0]
    assert pd.isna(early["success_h3"])
    assert early["classification_status"] == "not_mature"

    losing = build_swing_labels(
        signal,
        daily,
        limits,
        empty,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    ).iloc[0]
    assert losing["success_h3"] == 0


def test_swing_labels_make_known_non_entry_available_after_h3() -> None:
    sessions, daily, limits, factors, empty = _label_frames()
    daily = daily.copy()
    entry = daily["trade_date"].eq(sessions[1])
    daily.loc[entry, ["open", "high", "low", "close"]] = [9.0, 9.0, 9.0, 9.0]
    observations = _empty_observations(sessions)
    row = build_swing_labels(
        pd.DataFrame({"signal_date": [sessions[0]], "ts_code": ["600001.SH"]}),
        daily,
        limits,
        empty,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    ).iloc[0]
    assert row["entry_status"] == "blocked"
    assert row["label_available_at"] == sessions[1]
    assert row["nominal_h3_deadline"] == sessions[4]


def test_swing_labels_keep_malformed_suspend_timing_unknown() -> None:
    sessions, daily, limits, factors, empty = _label_frames()
    suspension = pd.DataFrame(
        {
            "ts_code": ["600001.SH"],
            "trade_date": [sessions[1]],
            "suspend_type": ["S"],
            "suspend_timing": ["09:30-10:00,15:00-09:30"],
        }
    )
    observations = _empty_observations(sessions)
    row = build_swing_labels(
        pd.DataFrame({"signal_date": [sessions[0]], "ts_code": ["600001.SH"]}),
        daily,
        limits,
        suspension,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    ).iloc[0]
    assert row["entry_status"] == "unknown"
    assert bool(row["execution_uncertain"])


def test_swing_labels_mark_adjustment_factor_proxy_without_changing_raw_entry() -> None:
    sessions, daily, limits, factors, empty = _label_frames()
    factors = factors.copy()
    factors.loc[factors["trade_date"] == sessions[5], "adj_factor"] = 2.0
    observations = _empty_observations(sessions)
    labels = build_swing_labels(
        pd.DataFrame({"signal_date": [sessions[0]], "ts_code": ["600001.SH"]}),
        daily,
        limits,
        empty,
        factors,
        sessions,
        stock_st=empty,
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    )
    row = labels.iloc[0]
    assert row["entry_quantity"] == 900
    assert bool(row["corporate_action_proxy"])


class _SwingRepository:
    def __init__(self, sessions: list[date], frames: dict[str, pd.DataFrame]) -> None:
        self.sessions = sessions
        self.frames = frames
        self.raw_calls: list[tuple[str, date, date]] = []

    def get_date_bounds(self, dataset: str) -> tuple[date | None, date | None]:
        del dataset
        return self.sessions[0], self.sessions[-1]

    def get_trading_dates(
        self, start_date: date | None = None, end_date: date | None = None
    ) -> tuple[date, ...]:
        return tuple(
            session
            for session in self.sessions
            if (start_date is None or session >= start_date)
            and (end_date is None or session <= end_date)
        )

    def get_raw(
        self,
        dataset: str,
        start_date: date,
        end_date: date,
        ts_code: str | None = None,
    ) -> pd.DataFrame:
        del ts_code
        self.raw_calls.append((dataset, start_date, end_date))
        frame = self.frames[dataset].copy()
        values = pd.to_datetime(frame["trade_date"]).dt.date
        return frame.loc[values.ge(start_date) & values.le(end_date)].reset_index(drop=True)

    def get_partition_observations(
        self, dataset: str, start_date: date, end_date: date
    ) -> pd.DataFrame:
        del dataset
        return _empty_observations(
            [session for session in self.sessions if start_date <= session <= end_date]
        )


def test_swing_workflow_publishes_one_atomic_generation(tmp_path: Path) -> None:
    sessions, frames = _source_frames()
    settings = Settings(
        _env_file=None,
        swing={"output_root": tmp_path / "short_swing", "first_signal_date": sessions[0]},
    )
    repository = _SwingRepository(sessions, frames)
    progress = []
    result = SwingDatasetWorkflow(repository, settings).build(
        fresh=True,
        progress_callback=progress.append,
    )

    assert {update.stage for update in progress} >= {"features", "labels", "label-write"}
    for stage in ("features", "labels", "label-write"):
        updates = [update for update in progress if update.stage == stage]
        assert updates[-1].completed == updates[-1].total

    assert result.features_path.exists()
    assert result.labels_path.exists()
    assert result.daily_path.exists()
    assert result.calendar_path.exists()
    assert result.market_context_path.exists()
    assert result.source_summary_path.exists()
    assert (result.state_path.parent / "manifest.json").exists()
    pointer = json.loads((result.root / "current.json").read_text(encoding="utf-8"))
    assert pointer["generation_id"] == result.generation_id
    state = json.loads(result.state_path.read_text(encoding="utf-8"))
    assert state["contract_id"] == "short_swing_v1"
    assert state["features_rows"] == result.features_rows
    assert state["labels_rows"] == result.labels_rows
    assert state["fee_schedule"]["impact_ppm"] == 1_000
    assert state["batch_sessions"] == 20
    positions = {session: index for index, session in enumerate(sessions)}
    assert all(
        positions[end] - positions[start] < settings.memory.max_session_batch
        for _, start, end in repository.raw_calls
    )
    assert state["chunking"]["algorithm"] == "adaptive_available_memory"
    assert state["chunking"]["signal_blocks"] >= 1
    assert state["chunking"]["signal_blocks"] > 1
    pending_dates = {key.split("|", 1)[0] for key in state["pending_label_keys"]}
    natural_tail_dates = {session.isoformat() for session in sessions[-4:]}
    assert pending_dates <= natural_tail_dates
    relative_features = result.features_path.relative_to(result.root)
    assert relative_features.parts[:3] == (
        "datasets",
        state["contract_hash"],
        "generations",
    )
    summary = json.loads(result.source_summary_path.read_text(encoding="utf-8"))
    assert summary["datasets"][STOCK_ST_DATASET]["rows"] == 0
    assert summary["partition_observations"][STOCK_ST_DATASET]["rows"] == len(sessions)
    assert f"observation::{STOCK_ST_DATASET}" in state["source_fingerprints"]
    calendar = pd.read_csv(result.calendar_path)
    assert calendar["calendar_quality"].unique().tolist() == ["observed_calendar_only"]

    second = SwingDatasetWorkflow(_SwingRepository(sessions, frames), settings).build()
    assert second.mode == "incremental"
    assert second.generation_id != result.generation_id


def test_swing_workflow_keeps_previous_pointer_when_publish_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sessions, frames = _source_frames()
    settings = Settings(
        _env_file=None,
        swing={"output_root": tmp_path / "short_swing", "first_signal_date": sessions[0]},
    )
    workflow = SwingDatasetWorkflow(_SwingRepository(sessions, frames), settings)
    workflow.build(fresh=True)
    pointer_path = workflow.root / "current.json"
    previous_pointer = pointer_path.read_bytes()

    def fail_publish(path: Path, payload: dict[str, object]) -> None:
        del path, payload
        raise OSError("synthetic publish failure")

    monkeypatch.setattr(swing_workflow, "_write_json_atomic", fail_publish)
    with pytest.raises(SwingDatasetBuildError):
        workflow.build()
    assert pointer_path.read_bytes() == previous_pointer
