"""Frozen forward ranking observations over captured daily universes."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from mystery_quant.config import Settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.dataset.artifacts import DatasetArtifactPaths, DatasetArtifactStore
from mystery_quant.model.artifacts import ModelArtifactPaths, ModelArtifactStore, write_model_json
from mystery_quant.model.backend import LightGBMBackend, RankingBackend
from mystery_quant.model.contract import BOOTSTRAP_SAMPLES, BOOTSTRAP_SEED
from mystery_quant.model.evaluation import (
    evaluate_saved_rankings,
    paired_bootstrap_lower_bound,
    paired_moving_block_lower_bound,
)
from mystery_quant.model.evidence import file_sha256, source_evidence
from mystery_quant.model.workflow import ModelWorkflowError, validate_prediction_contract
from mystery_quant.selection.dataset_contract import FEATURE_COLUMNS, LABEL_COLUMNS
from mystery_quant.utils.adaptive_memory import (
    AdaptiveChunkConfig,
    iter_csv_chunks,
    read_csv_adaptive,
)

OBSERVATION_REVISION = 1
METHODS = ("model", "days_since_limit_up", "turnover_rate_free")
_CAPTURE_FEATURES = (
    "is_main_board",
    "is_chinext",
    "is_star_market",
    "is_close_sealed_1d",
    "is_one_price_limit_up_1d",
)
_BEIJING = ZoneInfo("Asia/Shanghai")


class ModelObservationWorkflow:
    """Freeze, capture and evaluate a research run without changing model pointers.

    Args:
        settings: Project dataset/model/research paths.
        backend: Injectable prediction backend; observations never train.
        now: Injectable aware clock for deterministic offline boundary tests.

    """

    def __init__(
        self,
        settings: Settings,
        *,
        backend: RankingBackend | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        """Initialize observation paths and injectable research boundaries.

        Args:
            settings: Project settings containing dataset, model, and research roots.
            backend: Optional prediction backend; observation never trains it.
            now: Optional timezone-aware clock used for deterministic observation IDs.

        """
        self.dataset_paths = DatasetArtifactPaths(
            resolve_project_path(settings.dataset_output_dir) / "limit_up",
        )
        self.model_paths = ModelArtifactPaths(
            resolve_project_path(settings.model_output_dir) / "limit_up",
        )
        self.root = resolve_project_path(settings.research_output_dir) / "model_observations"
        self.backend = backend or LightGBMBackend()
        self.now = now or (lambda: datetime.now(UTC))

    def freeze(self) -> dict[str, object]:
        """Copy one compatible current model into an immutable research manifest."""
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        current = ModelArtifactStore(self.model_paths).load_current()
        validate_prediction_contract(current.metadata, snapshot.state)
        frozen_at = self._now()
        observation_id = f"{frozen_at:%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:12]}"
        self.root.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".freeze-", dir=self.root))
        try:
            shutil.copy2(current.model_path, staging / "model.txt")
            shutil.copy2(current.metadata_path, staging / "model_metadata.json")
            model_hash = file_sha256(current.model_path)
            if file_sha256(staging / "model.txt") != model_hash:
                raise ModelWorkflowError("model changed during freeze")
            # 加载副本确认接口可用，不借冻结创建新的权重
            self.backend.load(staging / "model.txt")
            manifest = {
                "observation_revision": OBSERVATION_REVISION,
                "observation_id": observation_id,
                "model_run_id": current.run_id,
                "model_sha256": model_hash,
                "metadata_sha256": file_sha256(staging / "model_metadata.json"),
                "frozen_at": frozen_at.isoformat(),
                "freeze_date_beijing": frozen_at.astimezone(_BEIJING).date().isoformat(),
                "features": list(FEATURE_COLUMNS),
                "dataset_fingerprint": snapshot.state["dataset_fingerprint"],
                "source_evidence": source_evidence(),
                "window_days": 60,
                "bootstrap_samples": BOOTSTRAP_SAMPLES,
                "bootstrap_seed": BOOTSTRAP_SEED,
                "block_days": 5,
                "lower_quantile": 0.10,
                "rules": {"days_since_limit_up": "ascending", "turnover_rate_free": "descending"},
                "tie_break": "ts_code_ascending",
                "missing_values": "last",
            }
            write_model_json(staging / "manifest.json", manifest)
            os.rename(staging, self.root / observation_id)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return {
            "status": "frozen",
            "observation_id": observation_id,
            "path": str(self.root / observation_id),
        }

    def capture(self, observation_id: str) -> dict[str, object]:
        """Capture only today's post-close rankings; repeated captures never replace rows."""
        root, manifest = self._load(observation_id)
        now = self._now().astimezone(_BEIJING)
        today = now.date()
        destination = root / "days" / today.isoformat()
        if destination.is_dir():
            return {
                "status": "already_captured",
                "signal_date": today.isoformat(),
                "path": str(destination),
            }
        if today <= date.fromisoformat(str(manifest["freeze_date_beijing"])):
            return self._event(root, "skipped", "before_observation_start", today)
        if now.time() < time(15):
            return self._event(root, "skipped", "before_market_close", today)
        try:
            snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
            window = _observation_window(root, snapshot.state, manifest)
            if len(window) == 60 and today > date.fromisoformat(window[-1]):
                return self._event(root, "skipped", "observation_window_closed", today)
            metadata = _read_object(root / "model_metadata.json")
            validate_prediction_contract(metadata, snapshot.state)
            daily = read_csv_adaptive(
                self.dataset_paths.daily,
                dtype={"ts_code": "string"},
                config=AdaptiveChunkConfig(
                    min_units=2_048,
                    max_units=100_000,
                    initial_units=100_000,
                ),
            )
            if daily.empty:
                return self._event(root, "skipped", "empty_daily", today)
            dates = pd.to_datetime(daily["signal_date"], errors="raise").dt.date
            if not dates.eq(today).all():
                return self._event(root, "skipped", "daily_date_is_not_today", today)
            if daily["ts_code"].isna().any() or daily["ts_code"].duplicated().any():
                raise ModelWorkflowError("captured universe keys are invalid")
            model = self.backend.load(root / "model.txt")
            scores = np.asarray(model.predict(daily.loc[:, list(FEATURE_COLUMNS)]), dtype="float64")
            if scores.shape != (len(daily),) or not np.isfinite(scores).all():
                raise ModelWorkflowError("observation model scores are invalid")
            captured = daily.loc[:, ["signal_date", "ts_code", *_CAPTURE_FEATURES]].copy()
            captured["score"] = scores
            rank_source = daily.assign(score=scores)
            for method, column, ascending in (
                ("model", "score", False),
                ("days_since_limit_up", "days_since_limit_up", True),
                ("turnover_rate_free", "turnover_rate_free", False),
            ):
                ordered = rank_source.sort_values(
                    [column, "ts_code"],
                    ascending=[ascending, True],
                    na_position="last",
                    kind="mergesort",
                )
                ranks = pd.Series(np.arange(1, len(ordered) + 1), index=ordered.index)
                captured[f"{method}_rank"] = ranks.reindex(captured.index)
            return self._save_capture(root, destination, captured, snapshot.state, today)
        except (DataError, OSError, ValueError, KeyError, TypeError) as exc:
            self._event(root, "failed", type(exc).__name__, today)
            raise ModelWorkflowError("observation capture failed") from exc

    def _save_capture(
        self,
        root: Path,
        destination: Path,
        captured: pd.DataFrame,
        state: Mapping[str, object],
        signal_date: date,
    ) -> dict[str, object]:
        destination.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".capture-", dir=destination.parent))
        try:
            captured.sort_values("ts_code").to_csv(staging / "universe.csv", index=False)
            completed = self._now().astimezone(_BEIJING)
            if completed.date() != signal_date or completed.time() < time(15):
                return self._event(root, "skipped", "capture_missed_deadline", signal_date)
            payload = {
                "status": "captured",
                "signal_date": signal_date.isoformat(),
                "captured_at": completed.isoformat(),
                "rows": len(captured),
                "dataset_fingerprint": state["dataset_fingerprint"],
                "universe_sha256": file_sha256(staging / "universe.csv"),
            }
            write_model_json(staging / "capture.json", payload)
            try:
                os.rename(staging, destination)
            except FileExistsError:
                return {"status": "already_captured", "signal_date": signal_date.isoformat()}
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return {**payload, "path": str(destination)}

    def evaluate(self, observation_id: str) -> dict[str, object]:
        """Join later labels to saved ranks and write a new immutable evaluation report."""
        root, manifest = self._load(observation_id)
        snapshot = DatasetArtifactStore(self.dataset_paths).validate_fast()
        validate_prediction_contract(_read_object(root / "model_metadata.json"), snapshot.state)
        window = _observation_window(root, snapshot.state, manifest)
        labels = _read_window_labels(self.dataset_paths.history, window)
        daily: list[dict[str, object]] = []
        for day in window:
            folder = root / "days" / day
            if not folder.is_dir():
                daily.append({"signal_date": day, "status": "missing_capture"})
                continue
            capture = _read_object(folder / "capture.json")
            captured_at = datetime.fromisoformat(str(capture["captured_at"])).astimezone(_BEIJING)
            if (
                str(capture["signal_date"]) != day
                or captured_at.date().isoformat() != day
                or captured_at.time() < time(15)
            ):
                raise ModelWorkflowError("capture timing metadata is invalid")
            if capture["universe_sha256"] != file_sha256(folder / "universe.csv"):
                raise ModelWorkflowError("captured universe fingerprint mismatch")
            frame = read_csv_adaptive(
                folder / "universe.csv",
                dtype={"ts_code": "string"},
                config=AdaptiveChunkConfig(
                    min_units=2_048,
                    max_units=100_000,
                    initial_units=100_000,
                ),
            )
            joined = frame.merge(
                labels, on=["signal_date", "ts_code"], how="left", validate="one_to_one"
            )
            methods = {
                method: evaluate_saved_rankings(joined, f"{method}_rank") for method in METHODS
            }
            paired = all(value["status"] == "evaluated" for value in methods.values())
            daily.append(
                {
                    "signal_date": day,
                    "status": "paired" if paired else "labels_pending",
                    "methods": methods,
                }
            )
        paired_rows = [row for row in daily if row["status"] == "paired"]
        comparisons = _comparisons(paired_rows)
        complete = len(window) == 60 and len(paired_rows) == 60
        decision = _decision(comparisons) if complete else "insufficient_evidence"
        report = {
            "observation_id": observation_id,
            "evaluated_at": self._now().isoformat(),
            "observation_revision": OBSERVATION_REVISION,
            "source_evidence": source_evidence(),
            "dataset_fingerprint": snapshot.state["dataset_fingerprint"],
            "window_dates": window,
            "window_days": len(window),
            "paired_days": len(paired_rows),
            "complete": complete,
            "decision": decision,
            "daily": daily,
            "comparisons": comparisons,
            "summary": _summaries(paired_rows),
            "bootstrap": {
                "samples": BOOTSTRAP_SAMPLES,
                "seed": BOOTSTRAP_SEED,
                "block_days": 5,
                "lower_quantile": 0.10,
                "block_scope": "paired_observation_sequence",
            },
            "interpretation": "historical_opening_gate_proxy_not_execution_or_profit",
        }
        reports = root / "evaluations"
        reports.mkdir(exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".evaluate-", dir=reports))
        destination = reports / f"{self._now():%Y%m%dT%H%M%S%fZ}-{uuid4().hex[:8]}"
        try:
            write_model_json(staging / "report.json", report)
            os.rename(staging, destination)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        return {
            "status": "evaluated",
            "observation_id": observation_id,
            "paired_days": len(paired_rows),
            "window_days": len(window),
            "decision": decision,
            "path": str(destination / "report.json"),
        }

    def _load(self, observation_id: str) -> tuple[Path, dict[str, object]]:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", observation_id):
            raise ModelWorkflowError("invalid observation id")
        root = self.root / observation_id
        manifest = _read_object(root / "manifest.json")
        if manifest.get("observation_revision") != OBSERVATION_REVISION:
            raise ModelWorkflowError("observation revision mismatch")
        if manifest.get("observation_id") != observation_id:
            raise ModelWorkflowError("observation id mismatch")
        if manifest.get("features") != list(FEATURE_COLUMNS):
            raise ModelWorkflowError("observation feature contract mismatch")
        for name, key in (
            ("model.txt", "model_sha256"),
            ("model_metadata.json", "metadata_sha256"),
        ):
            if file_sha256(root / name) != manifest[key]:
                raise ModelWorkflowError("frozen model fingerprint mismatch")
        return root, manifest

    def _now(self) -> datetime:
        now = self.now()
        if now.tzinfo is None:
            raise ModelWorkflowError("observation clock must be timezone aware")
        return now.astimezone(UTC)

    def _event(self, root: Path, status: str, reason: str, day: date) -> dict[str, object]:
        events = root / "events"
        events.mkdir(exist_ok=True)
        payload: dict[str, object] = {
            "status": status,
            "reason": reason,
            "signal_date": day.isoformat(),
            "recorded_at": self._now().isoformat(),
        }
        write_model_json(events / f"{uuid4().hex}.json", payload)
        return payload


def _read_object(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ModelWorkflowError("observation artifact must be an object")
    return cast(dict[str, object], value)


def _window_dates(state: Mapping[str, object], manifest: Mapping[str, object]) -> list[str]:
    dates = state.get("usable_label_dates")
    if not isinstance(dates, list):
        raise ModelWorkflowError("usable label dates are missing")
    return sorted({str(day) for day in dates if str(day) > str(manifest["freeze_date_beijing"])})[
        :60
    ]


def _observation_window(
    root: Path,
    state: Mapping[str, object],
    manifest: Mapping[str, object],
) -> list[str]:
    path = root / "window.json"
    if path.is_file():
        payload = _read_object(path)
        return cast(list[str], payload["dates"])
    dates = _window_dates(state, manifest)
    if len(dates) == 60:
        # 满六十日后固定边界，后来缺失或修订标签也不向后延长观察
        handle, name = tempfile.mkstemp(prefix=".window-", dir=root)
        os.close(handle)
        temporary = Path(name)
        try:
            write_model_json(temporary, {"dates": dates})
            if not path.exists():
                os.rename(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return dates


def _read_window_labels(history: Path, window: list[str]) -> pd.DataFrame:
    columns = ["signal_date", "ts_code", *LABEL_COLUMNS]
    if not window:
        return pd.DataFrame(columns=columns)
    selected: list[pd.DataFrame] = []
    for chunk in iter_csv_chunks(
        history,
        usecols=columns,
        dtype={"ts_code": "string"},
        config=AdaptiveChunkConfig(
            min_units=2_048,
            max_units=100_000,
            initial_units=100_000,
        ),
    ):
        dates = chunk["signal_date"].astype(str)
        if dates.gt(window[-1]).all():
            break
        rows = chunk.loc[dates.isin(window)]
        if not rows.empty:
            selected.append(rows)
    return pd.concat(selected, ignore_index=True) if selected else pd.DataFrame(columns=columns)


def _method_daily(rows: list[dict[str, object]], method: str) -> list[dict[str, object]]:
    result: list[dict[str, object]] = []
    for row in rows:
        methods = cast(dict[str, dict[str, object]], row["methods"])
        result.extend(cast(list[dict[str, object]], methods[method]["daily"]))
    return result


def _comparisons(rows: list[dict[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    model = _method_daily(rows, "model")
    metric = "opening_gate_precision_at_10"
    for rule in METHODS[1:]:
        reference = _method_daily(rows, rule)
        deltas = [
            _number(a[metric]) - _number(b[metric]) for a, b in zip(model, reference, strict=True)
        ]
        result[rule] = {
            "paired_days": len(deltas),
            "mean_delta": float(np.mean(deltas)) if deltas else None,
            "daily_lower_bound": paired_bootstrap_lower_bound(model, reference, metric)
            if deltas
            else None,
            "block_lower_bound": paired_moving_block_lower_bound(deltas),
            "reverse_daily_lower_bound": paired_bootstrap_lower_bound(reference, model, metric)
            if deltas
            else None,
            "reverse_block_lower_bound": paired_moving_block_lower_bound(
                -value for value in deltas
            ),
            "daily_deltas": [
                {"signal_date": row["signal_date"], "delta": delta}
                for row, delta in zip(rows, deltas, strict=True)
            ],
        }
    return result


def _decision(comparisons: dict[str, object]) -> str:
    values = [cast(dict[str, object], value) for value in comparisons.values()]
    if all(
        _number(value[key]) > 0
        for value in values
        for key in ("mean_delta", "daily_lower_bound", "block_lower_bound")
    ):
        return "retain_model_complexity"
    if all(
        _number(value[key]) > 0
        for value in values
        for key in ("reverse_daily_lower_bound", "reverse_block_lower_bound")
    ) and all(_number(value["mean_delta"]) < 0 for value in values):
        return "stop_complex_model_investment"
    return "insufficient_evidence"


def _summaries(rows: list[dict[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for method in METHODS:
        daily = _method_daily(rows, method)
        if not daily:
            result[method] = {"days": 0}
            continue
        total_hits = sum(int(_number(row["top50_hits"])) for row in daily)
        positives = sum(int(_number(row["positive_candidates"])) for row in daily)
        summary: dict[str, object] = {
            "days": len(daily),
            "opening_gate_precision_at_10": float(
                np.mean([_number(row["opening_gate_precision_at_10"]) for row in daily])
            ),
            "precision_at_10_daily_mean": float(
                np.mean([_number(row["precision_at_10"]) for row in daily])
            ),
            "top50_recall_daily_mean": float(
                np.mean([_number(row["top50_recall"]) for row in daily])
            ),
            "top50_recall_pooled": total_hits / positives if positives else 0.0,
            "top50_hits": total_hits,
            "known_positive_candidates": positives,
            "opening_gate_hits": sum(int(_number(row["opening_gate_hits"])) for row in daily),
            "opening_gate_candidates": sum(
                int(_number(row["opening_gate_candidates"])) for row in daily
            ),
            "zero_selection_days": sum(
                int(_number(row["opening_gate_zero_selection"])) for row in daily
            ),
            "recall_scope": "see_per_day_label_coverage",
        }
        for board in ("main_board", "growth_board"):
            hits = sum(int(_number(row[f"{board}_top50_hits"])) for row in daily)
            positives = sum(int(_number(row[f"{board}_positive_candidates"])) for row in daily)
            summary[f"{board}_top50_hits"] = hits
            summary[f"{board}_known_positive_candidates"] = positives
            summary[f"{board}_top50_candidates"] = sum(
                int(_number(row[f"{board}_top50_candidates"])) for row in daily
            )
            summary[f"{board}_top50_recall_pooled"] = hits / positives if positives else 0.0
            summary[f"{board}_top50_recall_daily_mean"] = float(
                np.mean([_number(row[f"{board}_top50_recall"]) for row in daily])
            )
        summary["ineligible_sealed_top10_ratio_daily_mean"] = float(
            np.mean([_number(row["ineligible_sealed_top10_ratio"]) for row in daily])
        )
        result[method] = summary
    return result


def _number(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ModelWorkflowError("observation metric must be numeric")
    return float(value)
