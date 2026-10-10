"""Minimal offline checks for frozen V3 planning and ledger attribution."""

from __future__ import annotations

import csv
import gzip
import json
from datetime import date
from pathlib import Path
from typing import cast

import numpy as np
import pandas as pd
import pytest

from mystery_quant.backtest.context import CandidateIntent
from mystery_quant.config import SwingV3Settings
from mystery_quant.data.repository import DataRepository
from mystery_quant.factors.swing_v3_features import MODEL_COLUMNS, SOURCE_COLUMNS
from mystery_quant.model.swing_v3 import calibrate_v3_bias, fit_v3_ridge
from mystery_quant.research.swing_v3_evidence import diagnose_v3_rule
from mystery_quant.selection.swing_audit import (
    swing_observation_fingerprint,
    swing_partition_fingerprints,
)
from mystery_quant.selection.swing_v3_contract import create_v3_plan
from mystery_quant.selection.swing_v3_pilot import _account_evidence, _replay, run_v3_pilot
from mystery_quant.selection.swing_v3_workflow import (
    LABEL_COLUMNS,
    _daily_groups,
    prepare_v3_sidecar,
)
from mystery_quant.strategies.swing import select_economic_v3
from mystery_quant.strategies.swing_policy import ExitPolicy, close_exit_reason
from mystery_quant.utils.progress import ProgressUpdate


def _csv(path: Path, columns: list[str], rows: list[list[object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def test_v3_market_windows_and_physical_identity(tmp_path: Path) -> None:
    generation = tmp_path / "datasets" / "old" / "generations" / "example"
    generation.mkdir(parents=True)
    _csv(
        generation / "calendar.csv",
        ["session_date"],
        [[date.fromordinal(735000 + 2 * i).isoformat()] for i in range(14)],
    )
    (generation / "manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "generation_id": "example",
                "calendar_path": "calendar.csv",
                "contract_hash": "old",
                "source_fingerprints": {},
            }
        ),
        encoding="utf-8",
    )
    (generation / "state.json").write_text(
        json.dumps({"source_snapshot_id": "snapshot"}), encoding="utf-8"
    )
    config = SwingV3Settings(
        model={
            "fit_sessions": 3,
            "calibration_a_sessions": 1,
            "calibration_b_sessions": 1,
            "evaluation_sessions": 2,
            "evaluation_folds": 3,
            "gap_sessions": 1,
        }
    )
    cutoff = date.fromordinal(735026)
    first = create_v3_plan(config, tmp_path, "example", cutoff)
    plan = json.loads(first.read_text(encoding="utf-8"))
    assert plan["folds"][0]["fit"]["end_index_exclusive"] == 3
    assert plan["folds"][0]["evaluation"]["start_index"] == 8
    assert plan["folds"][2]["evaluation"]["end"] == cutoff.isoformat()
    modified = config.model_copy(
        update={"resources": config.resources.model_copy(update={"max_memory_mib": 256})}
    )
    assert create_v3_plan(modified, tmp_path, "example", cutoff) == first


def test_v3_cash_attribution_uses_orders_and_integer_fees(tmp_path: Path) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "plan_id": "one",
                "identity": {
                    "source": {
                        "generation_id": "g",
                        "source_snapshot_id": "s",
                        "contract_hash": "c",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    run = tmp_path / "research"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps(
            {
                "experiment_id": "synthetic",
                "dataset_generation_id": "g",
                "source_snapshot_id": "s",
                "contract_hash": "c",
                "suite": "round2-rule",
            }
        ),
        encoding="utf-8",
    )
    (run / "metrics.json").write_text("{}", encoding="utf-8")
    _csv(
        run / "trial_registry.csv",
        ["trial_id", "selector_id"],
        [["rule", "rule_trend_pullback_v1"], ["random", "random_control_v1"]],
    )
    _csv(
        run / "orders.csv",
        ["trial_id", "order_id", "ts_code", "side", "signal_date", "status", "reason_code"],
        [
            ["rule", "buy-1", "000001.SZ", "buy", "2020-01-02", "filled", ""],
            ["rule", "sell-1", "000001.SZ", "sell", "2020-01-02", "filled", "time_exit"],
            ["random", "random-1", "000001.SZ", "buy", "2020-01-02", "filled", ""],
        ],
    )
    fees = json.dumps({"commission": 500, "transfer": 10, "impact": 100, "stamp": 0})
    sell_fees = json.dumps({"commission": 500, "transfer": 10, "impact": 100, "stamp": 500})
    _csv(
        run / "fills.csv",
        [
            "trial_id",
            "order_id",
            "execution_date",
            "ts_code",
            "side",
            "quantity",
            "economic_quantity",
            "notional_cents",
            "fees",
            "cash_delta_cents",
        ],
        [
            ["rule", "buy-1", "2020-01-03", "000001.SZ", "buy", 100, 100, 100000, fees, -100610],
            [
                "rule",
                "sell-1",
                "2020-01-07",
                "000001.SZ",
                "sell",
                100,
                100,
                110000,
                sell_fees,
                108890,
            ],
            [
                "random",
                "random-1",
                "2020-01-03",
                "000001.SZ",
                "buy",
                100,
                100,
                100000,
                fees,
                -100610,
            ],
        ],
    )
    _csv(
        run / "trades.csv",
        [
            "trial_id",
            "ts_code",
            "signal_date",
            "entry_date",
            "exit_date",
            "entry_cost_cents",
            "exit_proceeds_cents",
            "holding_nights",
            "corporate_action_proxy",
        ],
        [["rule", "000001.SZ", "2020-01-02", "2020-01-03", "2020-01-07", 100610, 108890, 2, False]],
    )
    _csv(
        run / "nav.csv",
        ["trial_id", "cash_cents", "nav_cents"],
        [["rule", 5000000, 5000000], ["rule", 5008280, 5008280], ["random", 0, 0]],
    )
    result = diagnose_v3_rule(plan, run, tmp_path / "v3")
    reconciled = json.loads((result / "reconciliation.json").read_text(encoding="utf-8"))
    assert reconciled["final_nav_cents"] == 5008280
    assert reconciled["trade_count"] == 1
    with (result / "rule_trade_attribution.csv").open(encoding="utf-8", newline="") as stream:
        trade = next(csv.DictReader(stream))
    assert trade["net_pnl_cents"] == "8280"
    assert trade["trade_id"] == "buy-1"
    assert trade["attribution_status"] == "price_path_evidence_missing"

    calendar = [date(2020, 1, 2), date(2020, 1, 3), date(2020, 1, 6), date(2020, 1, 7)]
    code = "000001.SZ"
    generation = tmp_path / "generation"
    generation.mkdir()
    _csv(generation / "calendar.csv", ["session_date"], [[day] for day in calendar])
    daily = pd.DataFrame(
        [
            {"trade_date": day, "ts_code": code, "open": opened, "close": closed, "pre_close": 10.0}
            for day, opened, closed in zip(
                calendar, [10, 10, 10.6, 11], [10, 10.5, 10.8, 11.2], strict=True
            )
        ]
    )
    limits = pd.DataFrame(
        [
            {
                "trade_date": day,
                "ts_code": code,
                "pre_close": 10.0,
                "up_limit": 12.0,
                "down_limit": 8.0,
            }
            for day in calendar
        ]
    )
    factors = pd.DataFrame(
        [{"trade_date": day, "ts_code": code, "adj_factor": 1.0} for day in calendar]
    )
    empty = pd.DataFrame(columns=["trade_date", "ts_code"])
    observations = pd.DataFrame(
        [{"partition_date": day, "observation_status": "empty_confirmed"} for day in calendar]
    )
    frames = {
        "raw.stock_daily": daily,
        "raw.stock_limit": limits,
        "raw.stock_adj_factor": factors,
        "raw.stock_st": empty,
        "raw.stock_suspend": empty,
    }
    state = {
        "source_start_date": calendar[0].isoformat(),
        "source_end_date": calendar[-1].isoformat(),
        "source_partition_hashes": {
            dataset: swing_partition_fingerprints(frame) for dataset, frame in frames.items()
        },
        "source_fingerprints": {
            f"observation::{dataset}": swing_observation_fingerprint(observations)
            for dataset in ("raw.stock_st", "raw.stock_suspend")
        },
    }
    (generation / "state.json").write_text(json.dumps(state), encoding="utf-8")
    plan_data = json.loads(plan.read_text(encoding="utf-8"))
    plan_data["generation_path"] = str(generation)
    plan.write_text(json.dumps(plan_data), encoding="utf-8")

    class FakeRepository:
        def get_raw(self, dataset: str, start_date: date, end_date: date) -> pd.DataFrame:
            frame = frames[dataset]
            return frame.loc[frame["trade_date"].between(start_date, end_date)].copy()

        def get_partition_observations(
            self, dataset: str, start_date: date, end_date: date
        ) -> pd.DataFrame:
            return observations.loc[
                observations["partition_date"].between(start_date, end_date)
            ].copy()

    diagnose_updates: list[ProgressUpdate] = []
    complete = diagnose_v3_rule(
        plan,
        run,
        tmp_path / "v3",
        cast(DataRepository, FakeRepository()),
        progress_callback=diagnose_updates.append,
    )
    assert any(
        update.stage == "diagnose-raw" and update.completed == update.total
        for update in diagnose_updates
    )
    assert any(
        update.stage == "trades" and update.completed == update.total for update in diagnose_updates
    )
    with (complete / "rule_trade_attribution.csv").open(encoding="utf-8", newline="") as stream:
        decomposition = next(csv.DictReader(stream))
    # (10.5-10)+(10.8-10.6)=0.7；11 到 11.2 已是卖出后行情。
    assert float(decomposition["intraday_contribution"]) == pytest.approx(0.07)
    assert float(decomposition["overnight_contribution"]) == pytest.approx(0.03)
    assert decomposition["attribution_status"] == "complete"


def test_v3_sidecar_keeps_missing_sessions_and_unlabeled_ranking(tmp_path: Path) -> None:
    generation = tmp_path / "datasets" / "old" / "generations" / "example"
    generation.mkdir(parents=True)
    calendar = [date.fromordinal(735000 + i).isoformat() for i in range(40)]
    _csv(generation / "calendar.csv", ["session_date"], [[day] for day in calendar])
    feature_rows, label_rows = [], []
    for index, day in enumerate(calendar):
        for code in ("000001.SZ", "000002.SZ"):
            if index == 21 and code == "000002.SZ":
                continue
            feature = dict.fromkeys(SOURCE_COLUMNS, "")
            feature.update(
                {
                    "signal_date": day,
                    "ts_code": code,
                    "return_1d": ".01",
                    "intraday_return_1d": ".005",
                    "turnover_rate": ".02",
                    "amount_ratio_5_20": "1",
                    "volatility_20d": ".1",
                    "log_circ_mv": "20",
                    "market_return_5d": ".01",
                    "market_breadth_ma20": ".5",
                    "local_eligibility_status": "eligible",
                }
            )
            feature_rows.append([feature[column] for column in SOURCE_COLUMNS])
            label = dict.fromkeys(LABEL_COLUMNS, "")
            label.update(
                {
                    "signal_date": day,
                    "ts_code": code,
                    "entry_status": "entered",
                    "fixed_h2_status": "complete",
                    "fixed_h2_return": ".03",
                    "source_snapshot_id": "snapshot",
                }
            )
            if index == 20 and code == "000002.SZ":
                label["fixed_h2_status"] = "unknown"
                label["fixed_h2_return"] = ""
            label_rows.append([label[column] for column in LABEL_COLUMNS])
    _csv(generation / "features.csv", list(SOURCE_COLUMNS), feature_rows)
    _csv(generation / "labels.csv", list(LABEL_COLUMNS), label_rows)
    (generation / "manifest.json").write_text(
        json.dumps(
            {
                "status": "completed",
                "generation_id": "example",
                "calendar_path": "calendar.csv",
                "features_path": "features.csv",
                "labels_path": "labels.csv",
                "contract_hash": "old",
                "source_fingerprints": {},
            }
        ),
        encoding="utf-8",
    )
    (generation / "state.json").write_text(
        json.dumps({"source_snapshot_id": "snapshot"}), encoding="utf-8"
    )
    config = SwingV3Settings(
        model={
            "fit_sessions": 3,
            "calibration_a_sessions": 1,
            "calibration_b_sessions": 1,
            "evaluation_sessions": 2,
            "evaluation_folds": 3,
            "gap_sessions": 1,
        }
    )
    plan = create_v3_plan(config, tmp_path, "example", date.fromisoformat(calendar[-1]))
    prepare_updates: list[ProgressUpdate] = []
    sidecar = prepare_v3_sidecar(plan, tmp_path / "v3", progress_callback=prepare_updates.append)
    assert prepare_updates[-1].completed == prepare_updates[-1].total
    shards = list(sidecar.glob("????-??.csv.gz"))
    rows = []
    for shard in shards:
        with gzip.open(shard, "rt", encoding="utf-8") as stream:
            rows.extend(csv.DictReader(stream))
    manifest = json.loads((sidecar / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["sidecar_write_bytes"] == sum(shard.stat().st_size for shard in shards)
    plain_bytes = 0
    for shard in shards:
        with gzip.open(shard, "rb") as stream:
            plain_bytes += len(stream.read())
    assert manifest["sidecar_write_bytes"] < plain_bytes
    assert manifest["sidecar_compression"] == "gzip-member-per-session-level6-mtime0"
    repeated = prepare_v3_sidecar(plan, tmp_path / "v3_repeat")
    assert [(shard.name, shard.read_bytes()) for shard in shards] == [
        (shard.name, (repeated / shard.name).read_bytes()) for shard in shards
    ]
    missing = next(
        row for row in rows if row["signal_date"] == calendar[22] and row["ts_code"] == "000002.SZ"
    )
    assert missing["feature_status"] == "feature_unavailable"
    assert missing["r1_lag1"] == "0"
    assert missing["planned_exit_date_h2"] == calendar[25]
    unlabeled = next(
        row for row in rows if row["signal_date"] == calendar[20] and row["ts_code"] == "000002.SZ"
    )
    assert unlabeled["feature_status"] == "available"
    assert unlabeled["target_net_h2_reference"] == ""
    assert unlabeled["r1_today"] != "0"
    assert prepare_v3_sidecar(plan, tmp_path / "v3") == sidecar
    pilot_updates: list[ProgressUpdate] = []
    result = run_v3_pilot(
        plan,
        tmp_path / "v3",
        cast(DataRepository, object()),
        progress_callback=pilot_updates.append,
    )
    assert {"fit-1", "fit-2", "fit-3", "calibration-a"} <= {
        update.stage for update in pilot_updates
    }
    assert [update for update in pilot_updates if update.stage == "calibration-a"][
        -1
    ].completed == 1
    report = json.loads((result / "result.json").read_text(encoding="utf-8"))
    assert report["research_decision"] == "insufficient_evidence"
    assert report["reason"] == "insufficient_calibration_a"
    assert report["sidecar_read_bytes"] > 0
    assert report["peak_rss_bytes"] > 0
    assert report["account_lineage_count"] == 0
    assert not result.with_name(f".{result.name}.tmp").exists()


def test_v3_daily_csv_groups_ignore_chunk_boundaries(tmp_path: Path) -> None:
    path = tmp_path / "features.csv"
    _csv(
        path,
        ["signal_date", "ts_code"],
        [["2020-01-02", f"{index:06d}.SZ"] for index in range(9)] + [["2020-01-03", "000010.SZ"]],
    )
    groups = [
        [
            (day, frame["ts_code"].tolist())
            for day, frame in _daily_groups(path, ("signal_date", "ts_code"), [0], chunk_rows=size)
        ]
        for size in (1, 20, 200)
    ]
    assert groups[0] == groups[1] == groups[2]
    compressed = path.with_suffix(".csv.gz")
    raw = path.read_bytes()
    boundary = raw.index(b"2020-01-03")
    with gzip.open(compressed, "wb") as stream:
        stream.write(raw[:boundary])
    with gzip.open(compressed, "ab") as stream:
        stream.write(raw[boundary:])
    consumed = [0]
    from_gzip = [
        (day, frame["ts_code"].tolist())
        for day, frame in _daily_groups(
            compressed, ("signal_date", "ts_code"), consumed, chunk_rows=1
        )
    ]
    assert from_gzip == groups[0]
    assert consumed[0] == compressed.stat().st_size


def test_v3_ridge_uses_equal_dates_and_explicit_feature_columns() -> None:
    days = []
    for day, values in (("2020-01-02", [(0.0, 0.0), (1.0, 0.1)]), ("2020-01-03", [(1.0, 0.2)])):
        rows = []
        for index, (signal, target) in enumerate(values):
            row = dict.fromkeys(MODEL_COLUMNS, 0.0)
            row.update(
                {
                    "signal_date": day,
                    "ts_code": f"{index:06d}.SZ",
                    "r1_today": signal,
                    "market_return_5d": 0.01,
                    "market_breadth_ma20": 0.5,
                    "universe_status": "eligible",
                    "feature_status": "available",
                    "entry_status": "entered",
                    "fixed_h2_status": "complete",
                    "target_available_date_h2": "2020-01-06",
                    "target_net_h2_reference": target,
                    "future_label_not_a_feature": 1e8,
                }
            )
            rows.append(row)
        days.append(pd.DataFrame(rows))
    model = fit_v3_ridge(lambda: iter(days), next_segment_start="2020-01-07")
    z = np.asarray([[1, 0], [1, 1], [1, 1]], dtype=float)
    gram = ((z[:2].T @ z[:2]) / 2 + z[2:].T @ z[2:]) / 2
    response = ((z[:2].T @ np.array([0, 0.1])) / 2 + z[2:].T @ np.array([0.2])) / 2
    expected = np.linalg.solve(gram + np.diag([0, 0.01]), response)
    assert model.coefficients[:2] == pytest.approx(expected)
    repeated = [
        pd.concat([day, day.assign(ts_code="999999.SZ")], ignore_index=True) for day in days
    ]
    assert fit_v3_ridge(
        lambda: iter(repeated), next_segment_start="2020-01-07"
    ).coefficients == pytest.approx(model.coefficients)
    assert model.predict(days[0]) == pytest.approx(expected[0] + expected[1] * np.array([0, 1]))
    delta, entries, dates = calibrate_v3_bias(days, model)
    assert (entries, dates) == (3, 2)
    assert np.isfinite(delta)
    disabled = select_economic_v3(days[0], calibration_supported=False)
    assert disabled.empty and "reason_code" in disabled.columns


def test_v3_replay_verifies_raw_and_exits_on_t_plus_three(tmp_path: Path) -> None:
    calendar = [date.fromordinal(735000 + index) for index in range(5)]
    code = "000001.SZ"
    daily = pd.DataFrame(
        [
            {
                "trade_date": day,
                "ts_code": code,
                "open": 11.0 if index == 3 else 10.0,
                "close": 10.0,
                "pre_close": 10.0,
            }
            for index, day in enumerate(calendar)
        ]
    )
    limits = pd.DataFrame(
        [
            {
                "trade_date": day,
                "ts_code": code,
                "pre_close": 10.0,
                "up_limit": 12.0,
                "down_limit": 8.0,
            }
            for day in calendar
        ]
    )
    factors = pd.DataFrame(
        [{"trade_date": day, "ts_code": code, "adj_factor": 1.0} for day in calendar]
    )
    empty = pd.DataFrame(columns=["trade_date", "ts_code"])
    observations = pd.DataFrame(
        [{"partition_date": day, "observation_status": "empty_confirmed"} for day in calendar]
    )
    frames = {
        "raw.stock_daily": daily,
        "raw.stock_limit": limits,
        "raw.stock_adj_factor": factors,
        "raw.stock_st": empty,
        "raw.stock_suspend": empty,
    }

    class FakeRepository:
        def get_raw(self, dataset: str, start_date: date, end_date: date) -> pd.DataFrame:
            frame = frames[dataset]
            return frame.loc[frame["trade_date"].between(start_date, end_date)].copy()

        def get_partition_observations(
            self, dataset: str, start_date: date, end_date: date
        ) -> pd.DataFrame:
            return observations.loc[
                observations["partition_date"].between(start_date, end_date)
            ].copy()

    generation = tmp_path / "generation"
    generation.mkdir()
    state = {
        "source_start_date": calendar[0].isoformat(),
        "source_end_date": calendar[-1].isoformat(),
        "source_partition_hashes": {
            dataset: swing_partition_fingerprints(frame) for dataset, frame in frames.items()
        },
        "source_fingerprints": {
            f"observation::{dataset}": swing_observation_fingerprint(observations)
            for dataset in ("raw.stock_st", "raw.stock_suspend")
        },
    }
    (generation / "state.json").write_text(json.dumps(state), encoding="utf-8")
    candidate = CandidateIntent(calendar[0], code, 1)
    result = _replay(
        cast(DataRepository, FakeRepository()), generation, calendar, [candidate], SwingV3Settings()
    )
    assert [fill.execution_date for fill in result.fills] == [calendar[1], calendar[3]]
    assert _account_evidence(result, SwingV3Settings())["on_time_net_wins"] == 1


@pytest.mark.parametrize(
    "age,gross,expected", [(0, -0.5, None), (1, 0.5, "time_exit"), (1, None, "time_exit")]
)
def test_fixed_horizon_ignores_close_thresholds(
    age: int, gross: float | None, expected: str | None
) -> None:
    assert (
        close_exit_reason(age, gross, ExitPolicy(mode="fixed_horizon", maximum_planned_nights=2))
        == expected
    )
    assert close_exit_reason(0, -0.5) == "close_stop"
