from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import cast
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

import mystery_quant.model.observation as observation_module
from mystery_quant.config import Settings
from mystery_quant.dataset.artifacts import DatasetArtifactPaths, DatasetArtifactStore
from mystery_quant.model.artifacts import (
    CurrentModel,
    ModelArtifactPaths,
    ModelArtifactStore,
    write_model_json,
)
from mystery_quant.model.contract import (
    BASELINE_RECIPE,
    MODEL_CONTRACT_REVISION,
    feature_contract_fingerprint,
    label_contract_fingerprint,
    parameter_fingerprint,
)
from mystery_quant.model.evaluation import (
    evaluate_saved_rankings,
    paired_bootstrap_lower_bound,
    paired_moving_block_lower_bound,
)
from mystery_quant.model.workflow import ModelWorkflowError
from mystery_quant.selection.dataset_contract import (
    DAILY_COLUMNS,
    FEATURE_COLUMNS,
    HISTORY_COLUMNS,
)

_BEIJING = ZoneInfo("Asia/Shanghai")
_OBSERVATION_DATES = tuple(date(2024, 1, 2) + timedelta(days=index) for index in range(61))
_CODES = ("600002.SH", "600001.SH", "600003.SH")


@dataclass
class MutableClock:
    value: datetime

    def __call__(self) -> datetime:
        return self.value


class FakeObservationModel:
    """Return a deterministic score from one synthetic feature."""

    def __init__(self, backend: FakeObservationBackend) -> None:
        self.backend = backend

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return self.backend.predict(frame)


class FakeObservationBackend:
    """Track observation-only loads and fail if training is attempted."""

    version = "fake-observation-1"

    def __init__(self) -> None:
        self.loaded_paths: list[Path] = []
        self.predict_calls = 0
        self.train_calls = 0
        self.fail_load = False
        self.predict_error: Exception | None = None
        self.predict_barrier: Barrier | None = None

    def load(self, path: Path) -> FakeObservationModel:
        self.loaded_paths.append(path)
        if self.fail_load:
            raise OSError("synthetic model load failure")
        return FakeObservationModel(self)

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        if self.predict_barrier is not None:
            self.predict_barrier.wait(timeout=5)
        if self.predict_error is not None:
            raise self.predict_error
        self.predict_calls += 1
        return frame["return_1d"].to_numpy(dtype="float64")

    def train(self, *args: object, **kwargs: object) -> None:
        del args, kwargs
        self.train_calls += 1
        raise AssertionError("observation workflow must not train")


@dataclass
class ObservationCase:
    settings: Settings
    state: dict[str, object]
    dataset_paths: DatasetArtifactPaths
    model_paths: ModelArtifactPaths
    current: CurrentModel
    backend: FakeObservationBackend
    clock: MutableClock
    workflow: observation_module.ModelObservationWorkflow


def _make_case(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    initial_now: datetime = datetime(2024, 1, 1, 6, tzinfo=UTC),
) -> ObservationCase:
    state: dict[str, object] = {
        "dataset_fingerprint": "d" * 64,
        "schema_fingerprint": "schema-fingerprint",
        "usable_label_dates": [day.isoformat() for day in _OBSERVATION_DATES],
    }
    dataset_paths = DatasetArtifactPaths(tmp_path / "datasets" / "limit_up")
    dataset_paths.root.mkdir(parents=True)
    model_paths = ModelArtifactPaths(tmp_path / "models" / "limit_up")
    run_path = model_paths.run("run-1")
    run_path.mkdir(parents=True)
    model_path = run_path / "model.txt"
    model_path.write_text("synthetic current model\n", encoding="utf-8")
    metadata = {
        "model_contract_revision": MODEL_CONTRACT_REVISION,
        "features": list(FEATURE_COLUMNS),
        "dataset_fingerprint": state["dataset_fingerprint"],
        "dataset_schema_fingerprint": state["schema_fingerprint"],
        "feature_contract_fingerprint": feature_contract_fingerprint(),
        "label_contract_fingerprint": label_contract_fingerprint(),
        "parameter_fingerprint": parameter_fingerprint(BASELINE_RECIPE),
        "recipe": BASELINE_RECIPE.as_dict(),
    }
    metadata_path = run_path / "metadata.json"
    validation_path = run_path / "validation.json"
    write_model_json(metadata_path, metadata)
    write_model_json(validation_path, {"status": "synthetic"})
    pointer = {
        "run_id": "run-1",
        "dataset_fingerprint": metadata["dataset_fingerprint"],
        "dataset_schema_fingerprint": metadata["dataset_schema_fingerprint"],
        "feature_contract_fingerprint": metadata["feature_contract_fingerprint"],
        "label_contract_fingerprint": metadata["label_contract_fingerprint"],
        "parameter_fingerprint": metadata["parameter_fingerprint"],
    }
    write_model_json(model_paths.current, pointer)
    current = CurrentModel(
        "run-1",
        run_path,
        model_path,
        metadata_path,
        validation_path,
        pointer,
        metadata,
    )
    snapshot = type("Snapshot", (), {"state": state})()
    monkeypatch.setattr(
        DatasetArtifactStore,
        "validate_fast",
        lambda self: snapshot,
    )
    monkeypatch.setattr(ModelArtifactStore, "load_current", lambda self: current)
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        dataset_output_dir=tmp_path / "datasets",
        model_output_dir=tmp_path / "models",
        prediction_output_dir=tmp_path / "predictions",
        research_output_dir=tmp_path / "research",
    )
    backend = FakeObservationBackend()
    clock = MutableClock(initial_now)
    workflow = observation_module.ModelObservationWorkflow(
        settings,
        backend=backend,
        now=clock,
    )
    return ObservationCase(
        settings,
        state,
        dataset_paths,
        model_paths,
        current,
        backend,
        clock,
        workflow,
    )


def _freeze(case: ObservationCase) -> tuple[str, Path]:
    result = case.workflow.freeze()
    observation_id = cast(str, result["observation_id"])
    return observation_id, Path(cast(str, result["path"]))


def _daily_frame(
    signal_date: date,
    *,
    codes: tuple[str, ...] = _CODES,
    scores: tuple[float, ...] | None = None,
    days_since: tuple[float | None, ...] | None = None,
    turnover: tuple[float | None, ...] | None = None,
) -> pd.DataFrame:
    actual_scores = scores or tuple(float(index + 1) for index in range(len(codes)))
    actual_days = days_since or tuple(float(index + 1) for index in range(len(codes)))
    actual_turnover = turnover or tuple(float(index + 1) for index in range(len(codes)))
    rows: list[dict[str, object]] = []
    for index, code in enumerate(codes):
        row = {name: 0.0 for name in DAILY_COLUMNS}
        row.update(
            {
                "signal_date": signal_date.isoformat(),
                "ts_code": code,
                "is_main_board": float(code.startswith("60")),
                "is_close_sealed_1d": float(index == 0),
                "is_one_price_limit_up_1d": float(index == 1),
                "return_1d": actual_scores[index],
                "days_since_limit_up": actual_days[index],
                "turnover_rate_free": actual_turnover[index],
                "close": 10.0 + index,
                "up_limit": 11.0 + index,
                "down_limit": 9.0 + index,
            }
        )
        rows.append(row)
    return pd.DataFrame(rows).reindex(columns=list(DAILY_COLUMNS))


def _write_daily(case: ObservationCase, frame: pd.DataFrame) -> None:
    case.dataset_paths.root.mkdir(parents=True, exist_ok=True)
    frame.to_csv(case.dataset_paths.daily, index=False)


def _write_history(
    case: ObservationCase,
    dates: tuple[date, ...],
    *,
    codes: tuple[str, ...] = ("600001.SH", "600002.SH"),
    missing: set[tuple[date, str]] | None = None,
) -> None:
    omitted = missing or set()
    records: list[dict[str, object]] = []
    for day_index, signal_date in enumerate(dates):
        for code_index, code in enumerate(codes):
            if (signal_date, code) in omitted:
                continue
            row = {name: 0.0 for name in HISTORY_COLUMNS}
            positive = code_index == 0
            row.update(
                {
                    "signal_date": signal_date.isoformat(),
                    "ts_code": code,
                    "target_normalized_close_gain": float(positive),
                    "target_open_eligible": positive,
                    "target_close_sealed": positive,
                    "target_effective_limit_up": positive,
                    "target_one_price_limit_up": False,
                    "target_relevance": 3 if positive else 1,
                    "return_1d": float(day_index),
                }
            )
            records.append(row)
    pd.DataFrame(records).reindex(columns=list(HISTORY_COLUMNS)).to_csv(
        case.dataset_paths.history,
        index=False,
    )


def _write_captured_day(root: Path, case: ObservationCase, signal_date: date) -> None:
    rows = pd.DataFrame(
        [
            {
                "signal_date": signal_date.isoformat(),
                "ts_code": "600001.SH",
                "is_main_board": 1.0,
                "is_chinext": 0.0,
                "is_star_market": 0.0,
                "is_close_sealed_1d": 1.0,
                "is_one_price_limit_up_1d": 0.0,
                "score": 2.0,
                "model_rank": 1,
                "days_since_limit_up_rank": 2,
                "turnover_rate_free_rank": 1,
            },
            {
                "signal_date": signal_date.isoformat(),
                "ts_code": "600002.SH",
                "is_main_board": 1.0,
                "is_chinext": 0.0,
                "is_star_market": 0.0,
                "is_close_sealed_1d": 0.0,
                "is_one_price_limit_up_1d": 1.0,
                "score": 1.0,
                "model_rank": 2,
                "days_since_limit_up_rank": 1,
                "turnover_rate_free_rank": 2,
            },
        ]
    )
    folder = root / "days" / signal_date.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    universe = folder / "universe.csv"
    rows.to_csv(universe, index=False)
    captured_at = datetime(
        signal_date.year,
        signal_date.month,
        signal_date.day,
        15,
        tzinfo=_BEIJING,
    )
    write_model_json(
        folder / "capture.json",
        {
            "status": "captured",
            "signal_date": signal_date.isoformat(),
            "captured_at": captured_at.isoformat(),
            "rows": len(rows.index),
            "dataset_fingerprint": case.state["dataset_fingerprint"],
            "universe_sha256": observation_module.file_sha256(universe),
        },
    )


def _metrics_frame() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for day_index, signal_date in enumerate(("2024-01-02", "2024-01-03")):
        for code_index, code in enumerate(("600001.SH", "600002.SH", "300001.SZ")):
            is_positive = (day_index == 0 and code_index == 0) or (
                day_index == 1 and code_index == 1
            )
            is_eligible = (day_index == 0 and code_index < 2) or (
                day_index == 1 and code_index == 1
            )
            rows.append(
                {
                    "signal_date": signal_date,
                    "ts_code": code,
                    "is_main_board": code_index < 2,
                    "is_chinext": code_index == 2,
                    "is_star_market": False,
                    "is_close_sealed_1d": code_index == 0,
                    "is_one_price_limit_up_1d": code_index == 1,
                    "model_rank": code_index + 1,
                    "days_since_limit_up_rank": 3 - code_index,
                    "turnover_rate_free_rank": code_index + 1,
                    "target_normalized_close_gain": float(is_positive),
                    "target_open_eligible": is_eligible,
                    "target_close_sealed": (
                        (day_index == 0 and code_index == 0) or (day_index == 1 and code_index == 1)
                    ),
                    "target_effective_limit_up": is_positive,
                    "target_one_price_limit_up": code_index == 1,
                    "target_relevance": 3 if is_positive else 1,
                }
            )
    return pd.DataFrame(rows)


def test_freeze_records_fingerprints_and_failed_freeze_cleans_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))

    assert manifest["observation_id"] == observation_id
    assert manifest["features"] == list(FEATURE_COLUMNS)
    assert manifest["model_sha256"] == observation_module.file_sha256(root / "model.txt")
    assert manifest["metadata_sha256"] == observation_module.file_sha256(
        root / "model_metadata.json"
    )
    assert manifest["freeze_date_beijing"] == "2024-01-01"
    assert "tushare_token" not in json.dumps(manifest)
    assert "tushare_api_url" not in json.dumps(manifest)

    failed_case = _make_case(tmp_path / "failed", monkeypatch)
    failed_case.backend.fail_load = True
    with pytest.raises(OSError, match="synthetic model load failure"):
        failed_case.workflow.freeze()
    observation_root = failed_case.workflow.root
    assert not list(observation_root.glob(".freeze-*"))
    assert not list(observation_root.glob("20*"))


def test_frozen_copy_isolated_from_current_and_ids_reject_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    original_frozen_model = (root / "model.txt").read_text(encoding="utf-8")
    case.current.model_path.write_text("replacement current model\n", encoding="utf-8")
    case.current.metadata_path.write_text("replacement metadata\n", encoding="utf-8")
    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)
    _write_daily(case, _daily_frame(date(2024, 1, 2), scores=(1.0, 2.0, 3.0)))

    result = case.workflow.capture(observation_id)

    assert result["status"] == "captured"
    assert case.backend.loaded_paths[-1] == root / "model.txt"
    assert (root / "model.txt").read_text(encoding="utf-8") == original_frozen_model
    assert case.current.model_path.read_text(encoding="utf-8") == "replacement current model\n"
    with pytest.raises(ModelWorkflowError, match="invalid observation id"):
        case.workflow.capture("../outside")
    with pytest.raises(ModelWorkflowError, match="invalid observation id"):
        case.workflow.evaluate("nested/observation")

    (root / "model.txt").write_text("tampered frozen model\n", encoding="utf-8")
    with pytest.raises(ModelWorkflowError, match="frozen model fingerprint mismatch"):
        case.workflow.capture(observation_id)


def test_capture_uses_beijing_15_clock_boundary_and_is_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, _ = _freeze(case)
    signal_date = date(2024, 1, 2)
    _write_daily(case, _daily_frame(signal_date, scores=(1.0, 1.0, 1.0)))

    case.clock.value = datetime(2024, 1, 2, 6, 59, 59, tzinfo=UTC)
    before_close = case.workflow.capture(observation_id)
    assert before_close == {
        "status": "skipped",
        "reason": "before_market_close",
        "signal_date": "2024-01-02",
        "recorded_at": "2024-01-02T06:59:59+00:00",
    }
    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)
    captured = case.workflow.capture(observation_id)
    repeated = case.workflow.capture(observation_id)

    assert captured["status"] == "captured"
    assert captured["signal_date"] == "2024-01-02"
    assert repeated["status"] == "already_captured"
    assert len(list(case.workflow.root.glob(f"{observation_id}/days/*"))) == 1


def test_capture_excludes_freeze_day_rejects_backfill_and_closes_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    _write_daily(case, _daily_frame(date(2024, 1, 1)))
    case.clock.value = datetime(2024, 1, 1, 7, tzinfo=UTC)
    freeze_day = case.workflow.capture(observation_id)
    assert freeze_day["reason"] == "before_observation_start"

    old_date = date(2024, 1, 2)
    case.clock.value = datetime(2024, 1, 3, 7, tzinfo=UTC)
    _write_daily(case, _daily_frame(old_date))
    backfill = case.workflow.capture(observation_id)
    assert backfill["reason"] == "daily_date_is_not_today"
    assert not (root / "days" / "2024-01-03").exists()

    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)
    _write_daily(case, pd.DataFrame(columns=list(DAILY_COLUMNS)))
    empty = case.workflow.capture(observation_id)
    assert empty["reason"] == "empty_daily"
    last_window_date = _OBSERVATION_DATES[59]
    closed_date = last_window_date + timedelta(days=1)
    case.clock.value = datetime(
        closed_date.year,
        closed_date.month,
        closed_date.day,
        7,
        tzinfo=UTC,
    )
    _write_daily(case, _daily_frame(closed_date))
    closed = case.workflow.capture(observation_id)
    assert closed["reason"] == "observation_window_closed"


def test_capture_saves_three_stable_rankings_with_missing_values_and_small_pool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    day = date(2024, 1, 2)
    _write_daily(
        case,
        _daily_frame(
            day,
            scores=(1.0, 1.0, 1.0),
            days_since=(2.0, None, 1.0),
            turnover=(0.2, None, 0.2),
        ),
    )
    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)

    result = case.workflow.capture(observation_id)
    saved = pd.read_csv(Path(cast(str, result["path"])) / "universe.csv")

    assert len(saved.index) == 3
    assert saved["ts_code"].tolist() == ["600001.SH", "600002.SH", "600003.SH"]
    assert saved["model_rank"].tolist() == [1, 2, 3]
    assert saved["days_since_limit_up_rank"].tolist() == [3, 2, 1]
    assert saved["turnover_rate_free_rank"].tolist() == [3, 1, 2]
    for column in ("model_rank", "days_since_limit_up_rank", "turnover_rate_free_rank"):
        assert sorted(saved[column].tolist()) == [1, 2, 3]
    assert result["rows"] < 50
    assert (root / "days" / "2024-01-02" / "capture.json").is_file()


def test_capture_failure_event_is_sanitized_and_does_not_leak_exception_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    case.backend.predict_error = OSError("secret-token-and-provider-url")
    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)
    _write_daily(case, _daily_frame(date(2024, 1, 2)))

    with pytest.raises(ModelWorkflowError, match="observation capture failed"):
        case.workflow.capture(observation_id)

    events = list((root / "events").glob("*.json"))
    assert len(events) == 1
    event_text = events[0].read_text(encoding="utf-8")
    event = json.loads(event_text)
    assert event["status"] == "failed"
    assert event["reason"] == "OSError"
    assert "secret-token-and-provider-url" not in event_text


def test_concurrent_capture_installs_at_most_one_daily_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    case.state["usable_label_dates"] = ["2024-01-02"]
    case.clock.value = datetime(2024, 1, 2, 7, tzinfo=UTC)
    case.backend.predict_barrier = Barrier(2)
    _write_daily(case, _daily_frame(date(2024, 1, 2)))

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: case.workflow.capture(observation_id), range(2)))

    statuses = sorted(str(result["status"]) for result in results)
    assert statuses == ["already_captured", "captured"]
    assert len([path for path in (root / "days").iterdir() if path.is_dir()]) == 1


def test_saved_rankings_keep_top50_label_denominator_and_unknowns_pending() -> None:
    frame = _metrics_frame()
    report = evaluate_saved_rankings(frame, "model_rank")
    model = cast(dict[str, object], report["model"])
    daily = cast(list[dict[str, object]], report["daily"])

    assert report["status"] == "evaluated"
    assert report["known_label_candidates"] == 6
    assert report["label_coverage"] == 1.0
    assert report["recall_scope"] == "complete_universe"
    assert model["precision_at_1"] == 0.5
    assert model["precision_at_3"] == pytest.approx(2 / 6)
    assert model["top50_recall"] == 1.0
    assert model["opening_gate_precision_at_10"] == 0.75
    assert model["opening_gate_hits"] == 2
    assert model["opening_gate_candidates"] == 3
    assert model["main_board_top50_candidates"] == 4
    assert model["main_board_top50_hits"] == 2
    assert model["main_board_positive_candidates"] == 2
    assert model["growth_board_top50_candidates"] == 2
    assert model["growth_board_top50_hits"] == 0
    assert len(daily) == 2

    for column in (
        "model_rank",
        "days_since_limit_up_rank",
        "turnover_rate_free_rank",
    ):
        method = evaluate_saved_rankings(frame, column)
        assert method["status"] == "evaluated"

    pending = frame.copy()
    pending.loc[pending["model_rank"] == 1, "target_relevance"] = np.nan
    assert evaluate_saved_rankings(pending, "model_rank") == {
        "status": "labels_pending",
        "reason": "selected_top50_labels_unknown",
    }

    outside = pd.concat([frame.iloc[:3].copy()] * 17, ignore_index=True).iloc[:51].copy()
    outside["signal_date"] = "2024-01-02"
    outside["ts_code"] = [f"600{index:03d}.SH" for index in range(51)]
    outside["model_rank"] = np.arange(1, 52)
    outside.loc[outside["model_rank"] == 51, "target_relevance"] = np.nan
    outside["target_effective_limit_up"] = outside["target_effective_limit_up"].astype("object")
    outside.loc[outside["model_rank"] == 51, "target_effective_limit_up"] = np.nan
    outside_report = evaluate_saved_rankings(outside, "model_rank")
    assert outside_report["status"] == "evaluated"
    assert outside_report["known_label_candidates"] == 50
    assert outside_report["label_coverage"] == pytest.approx(50 / 51)
    assert outside_report["recall_scope"] == "known_labels_only"
    outside_model = cast(dict[str, object], outside_report["model"])
    assert outside_model["positive_candidates"] == 17


@pytest.mark.parametrize(
    ("length", "is_short"),
    ((0, True), (1, True), (4, True), (5, False), (6, False), (60, False)),
)
def test_moving_block_bootstrap_has_fixed_seed_and_short_sample_rule(
    length: int,
    is_short: bool,
) -> None:
    values = np.ones(length, dtype="float64")
    first = paired_moving_block_lower_bound(values)
    second = paired_moving_block_lower_bound(values)

    assert (first is None) is is_short
    assert first == second
    if not is_short:
        assert first == 1.0


def test_paired_bootstrap_and_decision_rules_cover_positive_negative_and_split_cases() -> None:
    dates = [f"2024-01-{index:02d}" for index in range(1, 7)]
    candidate = [{"signal_date": day, "metric": 1.0} for day in dates]
    baseline = [{"signal_date": day, "metric": 0.0} for day in dates]
    positive = paired_bootstrap_lower_bound(candidate, baseline, "metric")
    repeat = paired_bootstrap_lower_bound(candidate, baseline, "metric")
    negative = paired_bootstrap_lower_bound(baseline, candidate, "metric")
    assert positive == repeat == 1.0
    assert negative == -1.0

    def comparison(
        mean: float,
        daily: float,
        block: float,
        reverse_daily: float,
        reverse_block: float,
    ) -> dict[str, object]:
        return {
            "mean_delta": mean,
            "daily_lower_bound": daily,
            "block_lower_bound": block,
            "reverse_daily_lower_bound": reverse_daily,
            "reverse_block_lower_bound": reverse_block,
        }

    assert (
        observation_module._decision(
            {"days": comparison(1, 1, 1, -1, -1), "turnover": comparison(2, 1, 1, -1, -1)}
        )
        == "retain_model_complexity"
    )
    assert (
        observation_module._decision(
            {"days": comparison(-1, -1, -1, 1, 1), "turnover": comparison(-2, 1, 1, 0, 1)}
        )
        == "insufficient_evidence"
    )
    assert (
        observation_module._decision(
            {"days": comparison(-1, -1, -1, 1, 1), "turnover": comparison(-2, 1, 1, -1, 1)}
        )
        == "insufficient_evidence"
    )
    assert (
        observation_module._decision(
            {"days": comparison(-1, -1, -1, 1, 1), "turnover": comparison(-2, -1, -1, 1, 1)}
        )
        == "stop_complex_model_investment"
    )
    assert (
        observation_module._decision(
            {"days": comparison(1, 0, 1, -1, -1), "turnover": comparison(1, 1, 1, -1, -1)}
        )
        == "insufficient_evidence"
    )


def test_evaluate_uses_first_60_label_days_three_method_pairs_and_is_immutable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    observation_id, root = _freeze(case)
    _write_history(case, _OBSERVATION_DATES)
    for signal_date in _OBSERVATION_DATES[:60]:
        _write_captured_day(root, case, signal_date)
    before_dataset = {
        path.relative_to(case.dataset_paths.root).as_posix(): path.read_bytes()
        for path in case.dataset_paths.root.rglob("*")
        if path.is_file()
    }
    before_current = {
        path.relative_to(case.model_paths.root).as_posix(): path.read_bytes()
        for path in case.model_paths.root.rglob("*")
        if path.is_file()
    }
    case.backend.loaded_paths.clear()
    case.backend.predict_calls = 0

    first = case.workflow.evaluate(observation_id)
    first_report_path = Path(cast(str, first["path"]))
    first_report_bytes = first_report_path.read_bytes()
    report = json.loads(first_report_path.read_text(encoding="utf-8"))

    assert first["status"] == "evaluated"
    assert first["paired_days"] == 60
    assert first["window_days"] == 60
    assert report["complete"] is True
    assert report["window_dates"] == [day.isoformat() for day in _OBSERVATION_DATES[:60]]
    assert report["window_dates"][-1] != _OBSERVATION_DATES[60].isoformat()
    assert all(day["status"] == "paired" for day in report["daily"])
    assert all(
        set(cast(dict[str, object], day["methods"]))
        == {"model", "days_since_limit_up", "turnover_rate_free"}
        for day in report["daily"]
    )
    assert report["decision"] == "insufficient_evidence"
    assert report["bootstrap"]["seed"] == 20260905
    assert report["bootstrap"]["samples"] == 10_000
    assert case.backend.loaded_paths == []
    assert case.backend.predict_calls == 0
    assert case.backend.train_calls == 0
    assert before_dataset == {
        path.relative_to(case.dataset_paths.root).as_posix(): path.read_bytes()
        for path in case.dataset_paths.root.rglob("*")
        if path.is_file()
    }
    assert before_current == {
        path.relative_to(case.model_paths.root).as_posix(): path.read_bytes()
        for path in case.model_paths.root.rglob("*")
        if path.is_file()
    }

    second = case.workflow.evaluate(observation_id)
    second_report_path = Path(cast(str, second["path"]))
    assert second_report_path != first_report_path
    assert first_report_path.read_bytes() == first_report_bytes
    assert len(list((root / "evaluations").glob("*/report.json"))) == 2


def test_evaluate_keeps_single_day_pending_when_a_selected_label_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = _make_case(tmp_path, monkeypatch)
    case.state["usable_label_dates"] = ["2024-01-02"]
    observation_id, root = _freeze(case)
    _write_captured_day(root, case, date(2024, 1, 2))
    _write_history(
        case,
        (date(2024, 1, 2),),
        missing={(date(2024, 1, 2), "600001.SH")},
    )

    result = case.workflow.evaluate(observation_id)
    report = json.loads(Path(cast(str, result["path"])).read_text(encoding="utf-8"))

    assert result["paired_days"] == 0
    assert report["complete"] is False
    assert report["daily"][0]["status"] == "labels_pending"
    assert report["daily"][0]["methods"]["model"]["status"] == "labels_pending"
