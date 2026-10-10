"""Synthetic acceptance coverage for the swing round2 contracts."""

from __future__ import annotations

import warnings
from datetime import date, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd

from mystery_quant.cli.presentation import echo_swing_failure
from mystery_quant.config import Settings
from mystery_quant.dataset.swing_labels import SwingLabelStream, build_swing_labels
from mystery_quant.dataset.swing_workflow import SwingDatasetBuildError
from mystery_quant.model.swing_backend import (
    fit_swing_pair,
    load_swing_pair,
    prepare_swing_training_frame,
    save_swing_pair,
)
from mystery_quant.model.swing_observation import (
    capture_swing_observation,
    evaluate_swing_observation,
    freeze_swing_observation,
)
from mystery_quant.model.swing_validation import (
    PlattCalibration,
    fit_swing_calibration,
    fixed_training_windows,
)
from mystery_quant.model.swing_workflow import _read_labels
from mystery_quant.selection.swing_contract import (
    SWING_MODEL_FEATURE_COLUMNS,
    swing_round2_contract_hash,
    swing_semantic_hashes,
)
from mystery_quant.selection.swing_events import build_swing_events
from mystery_quant.selection.swing_reporting import (
    AccountEvidence,
    build_round2_research_evaluation,
)
from mystery_quant.selection.swing_universe import build_swing_universe
from mystery_quant.strategies.swing_policy import (
    EntryPolicy,
    ExitPolicy,
    FeeSchedule,
    OpenEvent,
    close_exit_reason,
    opening_eligibility,
    prepare_buy,
)
from mystery_quant.utils.progress import ProgressUpdate


def _source(days: int = 140) -> tuple[list[date], dict[str, pd.DataFrame]]:
    sessions = [date(2024, 1, 2) + timedelta(days=index) for index in range(days)]
    daily: list[dict[str, object]] = []
    limits: list[dict[str, object]] = []
    factors: list[dict[str, object]] = []
    for index, session in enumerate(sessions):
        pre_close = 10.0 + index * 0.01
        for code in ("600001.SH", "600002.SH"):
            close = pre_close * 1.002
            daily.append(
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
            limits.append(
                {
                    "ts_code": code,
                    "trade_date": session,
                    "pre_close": pre_close,
                    "up_limit": round(pre_close * 1.10, 2),
                    "down_limit": round(pre_close * 0.90, 2),
                }
            )
            factors.append({"ts_code": code, "trade_date": session, "adj_factor": 1.0})
    return sessions, {
        "daily": pd.DataFrame(daily),
        "limit": pd.DataFrame(limits),
        "factor": pd.DataFrame(factors),
        "empty": pd.DataFrame(columns=["ts_code", "trade_date"]),
    }


def _observations(sessions: list[date]) -> pd.DataFrame:
    return pd.DataFrame({"partition_date": sessions, "observation_status": "empty_confirmed"})


def test_round2_hashes_are_separate_and_data_identity_isolated() -> None:
    first = swing_semantic_hashes(data_identity={"snapshot": "a"})
    second = swing_semantic_hashes(data_identity={"snapshot": "b"})

    assert set(first) == {
        "data_semantic_hash",
        "feature_semantic_hash",
        "execution_semantic_hash",
        "model_semantic_hash",
    }
    assert first["data_semantic_hash"] != second["data_semantic_hash"]
    assert first["feature_semantic_hash"] == second["feature_semantic_hash"]
    assert first["model_semantic_hash"] != (
        "d024c2ed7e33b85dd7a5e0313e871b87bb4850522a69b3b71bf8e7b17068a0b3"
    )
    assert swing_round2_contract_hash() == (
        "16e7514d1a644d2dcbc41ece5f1491a94aa2d3803d0ff39bdea3bf3528535ac6"
    )
    assert (
        swing_round2_contract_hash()
        != "c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2"
    )


def test_history_prefix_makes_windowed_universe_match_full_history() -> None:
    sessions, frames = _source()
    observation = _observations(sessions)
    full = build_swing_universe(
        frames["daily"],
        frames["factor"],
        frames["limit"],
        frames["empty"],
        sessions,
        stock_st_observations=observation,
        minimum_observed_bars=120,
    )
    window_start = 60
    window = sessions[window_start:]
    local = build_swing_universe(
        frames["daily"].loc[frames["daily"]["trade_date"].isin(window)],
        frames["factor"].loc[frames["factor"]["trade_date"].isin(window)],
        frames["limit"].loc[frames["limit"]["trade_date"].isin(window)],
        frames["empty"],
        window,
        stock_st_observations=observation,
        minimum_observed_bars=120,
        history_prefix={"600001.SH": window_start, "600002.SH": window_start},
    )
    expected = full.loc[full["signal_date"].isin(window)].set_index(["signal_date", "ts_code"])
    actual = local.set_index(["signal_date", "ts_code"])
    assert actual["observed_history_count"].equals(expected["observed_history_count"])
    assert actual["eligibility_status"].equals(expected["eligibility_status"])
    assert actual["eligibility_reason"].equals(expected["eligibility_reason"])


def test_event_normalization_is_order_independent_and_falls_back_from_null_limit() -> None:
    session = date(2024, 1, 3)
    daily = pd.DataFrame(
        [
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "open": 10.1,
                "close": 10.2,
                "pre_close": 10.0,
            }
        ]
    )
    limits = pd.DataFrame(
        [
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "pre_close": None,
                "up_limit": 11.0,
                "down_limit": 9.0,
            }
        ]
    )
    factors = pd.DataFrame([{"ts_code": "600001.SH", "trade_date": session, "adj_factor": 1.0}])
    suspensions = pd.DataFrame(
        [
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "suspend_type": "R",
                "suspend_timing": None,
            },
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "suspend_type": "S",
                "suspend_timing": "09:30-11:00",
            },
        ]
    )
    observations = pd.DataFrame(
        {"partition_date": [session], "observation_status": ["rows_observed"]}
    )
    first = build_swing_events(
        daily,
        limits,
        suspensions,
        factors,
        stock_suspend_observations=observations,
        calendar=[session],
    )
    second = build_swing_events(
        daily,
        limits,
        suspensions.iloc[::-1].reset_index(drop=True),
        factors,
        stock_suspend_observations=observations,
        calendar=[session],
    )
    key = (session, "600001.SH")
    assert first.suspension_states[key] is None
    assert second.suspension_states[key] is None
    assert first.openings[key].pre_close_cents == 1_000
    assert not opening_eligibility(first.openings[key], "buy").allowed


def test_delayed_exit_keeps_deadline_classification_and_resolved_return() -> None:
    sessions = [date(2024, 1, 2) + timedelta(days=index) for index in range(7)]
    daily_rows = []
    limit_rows = []
    factor_rows = []
    suspend_rows = []
    for index, session in enumerate(sessions):
        daily_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "open": 10.0,
                "high": 10.1,
                "low": 9.9,
                "close": 10.0,
                "pre_close": 10.0,
            }
        )
        limit_rows.append(
            {
                "ts_code": "600001.SH",
                "trade_date": session,
                "pre_close": 10.0,
                "up_limit": 11.0,
                "down_limit": 9.0,
            }
        )
        factor_rows.append({"ts_code": "600001.SH", "trade_date": session, "adj_factor": 1.0})
        if 2 <= index <= 4:
            suspend_rows.append(
                {
                    "ts_code": "600001.SH",
                    "trade_date": session,
                    "suspend_type": "S",
                    "suspend_timing": "09:30-15:00",
                }
            )
    observations = _observations(sessions)
    labels = build_swing_labels(
        pd.DataFrame([{"signal_date": sessions[0], "ts_code": "600001.SH"}]),
        pd.DataFrame(daily_rows),
        pd.DataFrame(limit_rows),
        pd.DataFrame(suspend_rows),
        pd.DataFrame(factor_rows),
        sessions,
        stock_suspend_observations=observations,
        stock_st_observations=observations,
        as_of_date=sessions[-1],
    )
    row = labels.iloc[0]
    assert row["deadline_execution_status"] == "blocked"
    assert row["classification_status"] == "late_exit"
    assert row["success_h3"] == 0
    assert row["return_status"] == "complete"
    assert row["delayed_exit_sessions"] > 0


def test_streaming_labels_match_one_shot_across_batches() -> None:
    sessions, frames = _source(days=18)
    observations = _observations(sessions)
    suspensions = pd.DataFrame(
        [
            {
                "ts_code": "600001.SH",
                "trade_date": sessions[index],
                "suspend_type": "S",
                "suspend_timing": "09:30-15:00",
            }
            for index in (5, 6, 7)
        ]
    )
    signals = pd.DataFrame(
        [
            {"signal_date": session, "ts_code": code}
            for session in sessions[:-1]
            for code in ("600001.SH", "600002.SH")
        ]
    )
    expected = build_swing_labels(
        signals,
        frames["daily"],
        frames["limit"],
        suspensions,
        frames["factor"],
        sessions,
        stock_st=frames["empty"],
        stock_st_observations=observations,
        stock_suspend_observations=observations,
        as_of_date=sessions[-1],
        source_snapshot_id="stream-id",
    )
    stream = SwingLabelStream(
        sessions,
        as_of_date=sessions[-1],
        source_snapshot_id="stream-id",
        stock_st_observations=observations,
        stock_suspend_observations=observations,
    )
    parts: list[pd.DataFrame] = []
    for offset in range(0, len(sessions), 4):
        batch = sessions[offset : offset + 4]
        signal_mask = signals["signal_date"].isin(batch)
        parts.append(
            stream.advance(
                batch,
                signals.loc[signal_mask],
                frames["daily"].loc[frames["daily"]["trade_date"].isin(batch)],
                frames["limit"].loc[frames["limit"]["trade_date"].isin(batch)],
                suspensions.loc[suspensions["trade_date"].isin(batch)],
                frames["factor"].loc[frames["factor"]["trade_date"].isin(batch)],
                stock_st=frames["empty"],
            )
        )
    parts.append(stream.finish())
    actual = pd.concat(parts, ignore_index=True)
    keys = ["signal_date", "ts_code"]
    expected = expected.sort_values(keys, kind="mergesort").reset_index(drop=True)
    actual = actual.sort_values(keys, kind="mergesort").reset_index(drop=True)
    pd.testing.assert_frame_equal(actual, expected, check_dtype=False)


def test_entry_and_exit_policy_values_are_consumed_by_execution_helpers() -> None:
    event = OpenEvent(
        session_date=date(2024, 1, 2),
        ts_code="600001.SH",
        open_cents=1_015,
        pre_close_cents=1_000,
        up_limit_cents=1_100,
        down_limit_cents=900,
        evidence_status="known",
        adj_factor=Decimal("1"),
    )
    strict = EntryPolicy(gap_min=-0.01, gap_max=0.01)
    assert not opening_eligibility(event, "buy", strict).allowed
    assert prepare_buy(event, 100_000, FeeSchedule(), 100, strict) is None
    assert close_exit_reason(1, 0.01, ExitPolicy(no_progress_after_one_night=0.02)) == (
        "no_progress"
    )


def _model_frames(rows: int = 20) -> tuple[pd.DataFrame, pd.DataFrame]:
    rng = np.random.default_rng(7)
    dates = [date(2024, 1, 2) + timedelta(days=index // 2) for index in range(rows)]
    features = pd.DataFrame(
        rng.normal(size=(rows, len(SWING_MODEL_FEATURE_COLUMNS))),
        columns=SWING_MODEL_FEATURE_COLUMNS,
    )
    features["signal_date"] = dates
    features["ts_code"] = [f"600{index:03d}.SH" for index in range(rows)]
    features["eligibility_status"] = "eligible"
    labels = pd.DataFrame(
        {
            "signal_date": dates,
            "ts_code": features["ts_code"],
            "entry_status": "entered",
            "success_h3": [index % 2 for index in range(rows)],
            "net_return": rng.normal(0.01, 0.01, rows),
            "classification_available_date": [value + timedelta(days=4) for value in dates],
            "return_available_date": [value + timedelta(days=5) for value in dates],
        }
    )
    return features, labels


def test_fixed_training_windows_deduplicates_signal_dates() -> None:
    sessions = [date(2020, 1, 1) + timedelta(days=index) for index in range(1_100)]
    repeated_rows = [session for session in sessions for _ in range(100)]

    windows = fixed_training_windows(repeated_rows)

    assert {name: len(values) for name, values in windows.items()} == {
        "fit": 756,
        "early_stop": 60,
        "calibration": 126,
        "evaluation": 60,
    }
    assert all(len(values) == len(set(values)) for values in windows.values())
    assert windows["fit"][-1] + timedelta(days=5) == windows["early_stop"][0]
    assert windows["early_stop"][-1] + timedelta(days=5) == windows["calibration"][0]
    assert windows["calibration"][-1] + timedelta(days=5) == windows["evaluation"][0]


def test_fixed_training_windows_require_all_sessions_and_gaps() -> None:
    sessions = [date(2020, 1, 1) + timedelta(days=index) for index in range(1_013)]

    windows = fixed_training_windows(sessions)

    assert all(not values for values in windows.values())


def test_linear_pair_v2_has_two_heads_and_round_trips(tmp_path) -> None:
    features, labels = _model_frames()
    progress: list[ProgressUpdate] = []
    joined, class_mask, return_mask, signal_dates, _ = prepare_swing_training_frame(
        features,
        labels,
        cutoff=date(2025, 1, 1),
    )
    model = fit_swing_pair(
        joined,
        class_mask,
        return_mask,
        signal_dates,
        recipe="linear_pair_v2",
        progress_callback=progress.append,
    )
    head_progress = [update.completed for update in progress if update.stage == "model-heads"]
    assert head_progress == [1, 2]
    probabilities, returns = model.predict(features)
    assert np.isfinite(probabilities).all()
    assert np.isfinite(returns).all()
    save_swing_pair(model, tmp_path / "model")
    loaded = load_swing_pair(tmp_path / "model")
    loaded_probabilities, loaded_returns = loaded.predict(features)
    assert np.allclose(probabilities, loaded_probabilities)
    assert np.allclose(returns, loaded_returns)


def test_lgbm_pair_v2_reports_head_progress() -> None:
    features, labels = _model_frames()
    joined, class_mask, return_mask, signal_dates, _ = prepare_swing_training_frame(
        features,
        labels,
        cutoff=date(2025, 1, 1),
    )
    progress: list[ProgressUpdate] = []

    model = fit_swing_pair(
        joined,
        class_mask,
        return_mask,
        signal_dates,
        recipe="lgbm_pair_v2",
        maximum_rounds=3,
        early_stopping_rounds=2,
        num_leaves=3,
        min_data_in_leaf=2,
        progress_callback=progress.append,
    )

    assert model.recipe == "lgbm_pair_v2"
    assert [update.completed for update in progress if update.stage == "model-heads"] == [1, 2]


def test_calibration_marks_unresolved_entries_with_conservative_floor() -> None:
    result = fit_swing_calibration(
        [0.6, 0.7, 0.8],
        [1, 0, 1],
        [0.01, 0.02, 0.03],
        [0.02, 0.01, pd.NA],
        [date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4)],
        min_trades=2,
        min_signal_dates=2,
        entry_total_cost_cents=[100_000, 100_000, 100_000],
    )
    assert result.status == "calibration_rejected"
    assert result.calibration_value_lower_bound is not None
    assert result.calibration_value_lower_bound < 0


def test_platt_calibration_converges_at_nonnegative_slope_boundary() -> None:
    days = [date(2024, 1, 2) + timedelta(days=index) for index in range(20)]
    result = fit_swing_calibration(
        [0.1, 0.9] * 10,
        [1, 0] * 10,
        [0.01] * 20,
        [0.01] * 20,
        days,
        min_trades=10,
        min_signal_dates=10,
    )

    assert result.status == "calibration_supported"
    assert result.probability_a == 0.0
    assert np.allclose(result.probability(np.array([0.1, 0.9])), 0.5, atol=1e-5)
    assert result.calibration_value_lower_bound is not None
    assert result.calibration_value_lower_bound > 0


def test_platt_calibration_keeps_negative_value_rejected_after_convergence() -> None:
    days = [date(2024, 1, 2) + timedelta(days=index) for index in range(20)]
    result = fit_swing_calibration(
        [0.1, 0.9] * 10,
        [1, 0] * 10,
        [-0.01] * 20,
        [-0.01] * 20,
        days,
        min_trades=10,
        min_signal_dates=10,
    )

    assert result.status == "calibration_rejected"
    assert result.probability_a == 0.0
    assert result.calibration_value_lower_bound is not None
    assert result.calibration_value_lower_bound < 0


def test_platt_calibration_converges_with_positive_slope() -> None:
    days = [date(2024, 1, 2) + timedelta(days=index) for index in range(40)]
    result = fit_swing_calibration(
        [0.2, 0.4, 0.6, 0.8] * 10,
        [0, 0, 1, 1] * 10,
        [0.01] * 40,
        [0.01] * 40,
        days,
        min_trades=20,
        min_signal_dates=20,
    )

    assert result.status == "calibration_supported"
    assert result.probability_a > 0
    assert result.probability(np.array([0.2]))[0] < result.probability(np.array([0.8]))[0]


def test_platt_calibration_clips_probabilities_at_contract_limit() -> None:
    calibration = PlattCalibration(1.0, 0.0, 0.0, 0, 0, None, None, None, "calibration_supported")
    values = calibration.probability(np.array([0.0, 0.5, 1.0]))

    assert np.allclose(values, [1e-6, 0.5, 1 - 1e-6])


def test_round2_label_reader_keeps_nullable_dates_stable_across_chunks(tmp_path) -> None:
    dates = (
        "entry_date",
        "first_exit_decision_date",
        "planned_exit_date",
        "actual_exit_date",
        "nominal_h3_deadline",
        "classification_available_date",
        "return_available_date",
        "label_information_date",
        "label_available_at",
    )
    labels = pd.DataFrame(
        {
            "signal_date": ["2024-01-02"] * 4,
            "ts_code": ["000001.SZ", "000002.SZ", "000003.SZ", "000004.SZ"],
            **{column: [None, None, "2024-01-03", None] for column in dates},
            "success_h3": [None, None, 1.0, None],
        }
    )
    path = tmp_path / "labels.csv"
    labels.to_csv(path, index=False)
    settings = Settings(_env_file=None, memory={"min_csv_rows": 2, "max_csv_rows": 2})

    with warnings.catch_warnings():
        warnings.simplefilter("error", pd.errors.DtypeWarning)
        actual = _read_labels(path, settings)

    assert len(actual) == 4
    assert actual["ts_code"].tolist() == labels["ts_code"].tolist()
    assert all(str(actual[column].dtype) == "string" for column in dates)
    assert all(pd.isna(actual[column].iloc[0]) for column in dates)
    assert all(actual[column].iloc[2] == "2024-01-03" for column in dates)
    assert (
        pd.to_datetime(actual["classification_available_date"], errors="coerce").notna().sum() == 1
    )


def test_round2_report_has_five_predeclared_comparisons() -> None:
    sessions = [date(2024, 1, 2) + timedelta(days=index) for index in range(60)]
    values = {session: 0.001 for session in sessions}
    rule_evidence = AccountEvidence(
        metrics={"total_return": 0.1, "closed_position_count": 3, "max_drawdown": -0.02},
        daily_returns=values,
        observed_sessions=len(sessions),
    )
    linear_evidence = AccountEvidence(
        metrics=rule_evidence.metrics,
        daily_returns={session: 0.002 for session in sessions},
        observed_sessions=len(sessions),
    )
    tree_evidence = AccountEvidence(
        metrics=rule_evidence.metrics,
        daily_returns={session: 0.003 for session in sessions},
        observed_sessions=len(sessions),
    )
    settings = Settings(
        _env_file=None,
        swing={
            "research": {
                "minimum_oof_sessions": 1,
                "minimum_oof_trades": 1,
                "bootstrap_samples": 30,
            }
        },
    ).swing.research
    result = build_round2_research_evaluation(
        {"rule": rule_evidence, "linear": linear_evidence, "tree": tree_evidence},
        {
            25: {
                "rule": rule_evidence,
                "linear": linear_evidence,
                "tree": tree_evidence,
            }
        },
        settings,
    )
    assert set(result["comparisons"]) == {
        "rule_vs_cash",
        "linear_vs_cash",
        "tree_vs_cash",
        "linear_vs_rule",
        "tree_vs_rule",
    }
    assert result["decision"] == "research_supported"


def test_observation_freeze_capture_evaluate_is_atomic_and_explicit(tmp_path) -> None:
    settings = Settings(
        _env_file=None,
        swing={
            "contract_id": "swing_round2_20260921",
            "output_root": tmp_path / "short_swing",
        },
    )
    root = settings.swing.output_root
    contract_hash = swing_round2_contract_hash(settings)
    dataset_root = root / "datasets" / contract_hash
    generation_root = dataset_root / "generations" / "g"
    base_date = date.today() + timedelta(days=10)
    generation_root.mkdir(parents=True)
    (generation_root / "state.json").write_text(
        '{"contract_hash": "' + contract_hash + '", "generation_id": "g"}\n',
        encoding="utf-8",
    )
    pd.DataFrame(
        {"session_date": [base_date.isoformat(), (base_date + timedelta(days=1)).isoformat()]}
    ).to_csv(generation_root / "calendar.csv", index=False)
    (dataset_root / "current.json").write_text(
        '{"contract_hash": "'
        + contract_hash
        + '", "generation_id": "g", "generation_path": "datasets/'
        + contract_hash
        + '/generations/g"}\n',
        encoding="utf-8",
    )
    frozen = freeze_swing_observation(settings, policy_run_id="policy-1")
    observation_id = str(frozen["observation_id"])
    captured = capture_swing_observation(
        settings,
        observation_id=observation_id,
        as_of_date=base_date,
    )
    evaluated = evaluate_swing_observation(
        settings,
        observation_id=observation_id,
        as_of_date=base_date + timedelta(days=1),
    )
    assert captured["status"] == "captured"
    assert evaluated["status"] == "insufficient_evidence"


def test_swing_build_failure_exposes_stage_and_cause(capsys) -> None:
    cause = ValueError("invalid source window")
    error = SwingDatasetBuildError("swing dataset generation failed", stage="build_frames")
    error.__cause__ = cause

    echo_swing_failure("build", error)

    output = capsys.readouterr().err
    assert "error_type=SwingDatasetBuildError" in output
    assert "stage=build_frames" in output
    assert "cause_type=ValueError" in output
    assert "reason=invalid source window" in output
