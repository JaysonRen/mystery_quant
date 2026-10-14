"""Explicit, read-only replay of the frozen surge rule and model windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import date
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from loguru import logger

from mystery_quant.constants import (
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_ROWS_OBSERVED,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository, DuckDBRepository
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.dataset.surge_labels import build_surge_labels
from mystery_quant.dataset.surge_workflow import _frame_hash, prepare_surge_month
from mystery_quant.factors.surge_features import (
    MODEL_COLUMNS,
    SurgeFeatureContract,
    build_peer_graph,
    build_surge_features,
)
from mystery_quant.model.surge_backend import (
    SurgeModelContract,
    SurgeModelSplit,
    fit_surge_ablation,
)
from mystery_quant.research.surge_probe import (
    freeze_surge_rule_candidates,
    summarize_surge_rule_probe,
)
from mystery_quant.strategies.surge_policy import SurgeLabelContract

_DATASETS = (
    STOCK_DAILY_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
_AUDIT_SHA = {
    "rule-probe": "393c3e11ea916f49e18dfc0a406c3f903e85b21ae557abc0b12bb72cc10f6514",
    "model-probe": "287f9c8726b6b0650ec0c3878f90883376ef73ec7f7c3b405ab11839a235d261",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(
        json.dumps(
            _json_clean(payload), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False
        )
        + "\n",
        encoding="utf-8",
    )


def _json_clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_clean(item) for item in value]
    if isinstance(value, (float, np.floating)) and not np.isfinite(value):
        return None
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _write_csv(path: Path, frame: pd.DataFrame) -> dict[str, Any]:
    path.parent.mkdir(parents=True, exist_ok=True)
    compression: dict[str, Any] | None = (
        {"method": "gzip", "mtime": 0} if path.suffix == ".gz" else None
    )
    frame.to_csv(path, index=False, compression=compression)
    return {"rows": len(frame), "bytes": path.stat().st_size, "sha256": _sha256(path)}


def _new_mode_dir(run_id: str, mode: Literal["original", "revision"]) -> Path:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id) is None:
        raise ValueError("run_id must contain only letters, digits, underscore, or hyphen")
    path = Path("outputs") / "surge_peer_v1" / run_id / mode
    if path.exists():
        raise FileExistsError(f"surge replay output already exists: {path}")
    return path


def _environment() -> dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "dependencies": {name: version(name) for name in ("duckdb", "numpy", "pandas", "lightgbm")},
    }


def _code_identity(project_root: Path) -> dict[str, Any]:
    paths = (
        "src/mystery_quant/dataset/surge_workflow.py",
        "src/mystery_quant/factors/surge_features.py",
        "src/mystery_quant/dataset/surge_labels.py",
        "src/mystery_quant/research/surge_probe.py",
        "src/mystery_quant/model/surge_backend.py",
        "src/mystery_quant/research/surge_replay.py",
    )
    commit = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=project_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "commit": commit.stdout.strip() if commit.returncode == 0 else None,
        "content_hashes": {name: _sha256(project_root / name) for name in paths},
    }


def _audit_script(document: str, name: str) -> str:
    expression = (
        r"<!-- BEGIN:" + re.escape(name) + r" -->\n"
        r"```python\n(.*?)^```\n"
        r"<!-- END:" + re.escape(name) + r" -->"
    )
    match = re.search(expression, document, flags=re.MULTILINE | re.DOTALL)
    if match is None:
        raise ValueError(f"missing embedded surge probe: {name}")
    code = match.group(1)
    compile(code, name, "exec")
    if hashlib.sha256(code.encode("utf-8")).hexdigest() != _AUDIT_SHA[name]:
        raise ValueError(f"embedded surge probe hash changed: {name}")
    return code


def run_surge_original(output_dir: Path, *, project_root: Path) -> dict[str, Any]:
    """Run the two immutable audit scripts and save their unmodified console output.

    Args:
        output_dir: New directory dedicated to the original-script evidence.
        project_root: Repository root containing the audit document and active DB.

    Returns:
        Script identities and output-file checksums; no engineering claims.
    """
    output_dir.mkdir(parents=True, exist_ok=False)
    document = (
        project_root / "docs" / "archive" / "surge-v1" / "surge-peer-v1-algorithm-audit.md"
    ).read_text(encoding="utf-8")
    scripts = {name: _audit_script(document, name) for name in _AUDIT_SHA}
    db_path = project_root / "data" / "market.duckdb"
    if not db_path.is_file():
        raise FileNotFoundError("active research database is absent")
    manifest: dict[str, Any] = {
        "mode": "original",
        "evidence_level": "same_recipe_read_only_replay",
        "recommendation_ready": False,
        "continue_full_build": False,
        "database_bytes": db_path.stat().st_size,
        "database_sha256": _sha256(db_path),
        "known_limitations": [
            "audit scripts print aggregates but do not save trade-level rows",
            "database file hash is the original replay input identity, not a historical snapshot",
        ],
        "environment": _environment(),
        "scripts": {},
    }
    for name, code in scripts.items():
        log_path = output_dir / f"{name}.log"
        with log_path.open("w", encoding="utf-8", newline="\n") as stream:
            result = subprocess.run(
                [sys.executable, "-B", "-"],
                input=code,
                text=True,
                stdout=stream,
                stderr=subprocess.STDOUT,
                cwd=project_root,
                check=False,
            )
        manifest["scripts"][name] = {
            "script_sha256": _AUDIT_SHA[name],
            "exit_code": result.returncode,
            "log_sha256": _sha256(log_path),
            "log_bytes": log_path.stat().st_size,
        }
        _write_json(output_dir / "manifest.json", manifest)
        if result.returncode:
            raise RuntimeError(f"original surge probe failed: {name}")
    if _sha256(db_path) != manifest["database_sha256"]:
        raise ValueError("active research database changed during original replay")
    manifest["execution_status"] = "completed"
    _write_json(output_dir / "manifest.json", manifest)
    return manifest


def _source_snapshot(
    repository: DataRepository, start: date, end: date
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame], dict[str, Any]]:
    raw: dict[str, pd.DataFrame] = {}
    observations: dict[str, pd.DataFrame] = {}
    identity: dict[str, Any] = {"bounds": [start.isoformat(), end.isoformat()], "datasets": {}}
    observation_schema = get_table_schema("meta.dataset_partition_observation")
    for dataset in _DATASETS:
        schema = get_table_schema(dataset)
        frame = repository.get_raw(dataset, start, end)
        if (
            tuple(frame.columns) != schema.column_names
            or frame.loc[:, list(schema.key_columns)].isna().any().any()
            or frame.duplicated(list(schema.key_columns)).any()
        ):
            raise ValueError(f"surge replay raw contract differs: {dataset}")
        audit = repository.get_partition_observations(dataset, start, end)
        if (
            tuple(audit.columns) != observation_schema.column_names
            or audit.duplicated(["dataset", "partition_date"]).any()
        ):
            raise ValueError(f"surge replay observation contract differs: {dataset}")
        raw[dataset] = frame
        observations[dataset] = audit
        identity["datasets"][dataset] = {
            "rows": len(frame),
            "columns": list(schema.column_names),
            "content_hash": _frame_hash(frame, schema.column_names, schema.key_columns),
            "observation_rows": len(audit),
            "observation_columns": list(observation_schema.column_names),
            "observation_hash": _frame_hash(
                audit, observation_schema.column_names, ("dataset", "partition_date", "run_id")
            ),
            "observation_run_ids": sorted(audit["run_id"].dropna().astype(str).unique().tolist()),
        }
    return raw, observations, identity


def _dated(frame: pd.DataFrame, field: str = "trade_date") -> pd.DataFrame:
    result = frame.copy()
    result[field] = pd.to_datetime(result[field]).dt.date
    return result


def _normalized_status(
    daily: pd.DataFrame, raw: dict[str, pd.DataFrame], observations: dict[str, pd.DataFrame]
) -> pd.DataFrame:
    keys = _dated(daily)[["trade_date", "ts_code"]].copy()
    for dataset, field in (
        (STOCK_ST_DATASET, "st_status"),
        (STOCK_SUSPEND_DATASET, "suspend_status"),
    ):
        records = _dated(raw[dataset])
        audit = _dated(observations[dataset], "partition_date")
        confirmed = set(
            audit.loc[
                audit["observation_status"].isin(
                    (OBSERVATION_ROWS_OBSERVED, OBSERVATION_EMPTY_CONFIRMED)
                ),
                "partition_date",
            ]
        )
        marked = pd.MultiIndex.from_frame(records[["trade_date", "ts_code"]])
        current = pd.MultiIndex.from_frame(keys[["trade_date", "ts_code"]])
        keys[field] = np.select(
            [current.isin(marked), keys["trade_date"].isin(confirmed)],
            ["marked", "not_marked"],
            default="unknown",
        )
    suspensions = _dated(raw[STOCK_SUSPEND_DATASET])
    unique = suspensions.drop_duplicates(["trade_date", "ts_code"], keep=False)
    keys = keys.merge(
        unique[["trade_date", "ts_code", "suspend_type", "suspend_timing"]],
        on=["trade_date", "ts_code"],
        how="left",
        validate="one_to_one",
    )
    duplicate = pd.MultiIndex.from_frame(
        suspensions.loc[
            suspensions.duplicated(["trade_date", "ts_code"], keep=False),
            ["trade_date", "ts_code"],
        ]
    )
    keys.loc[
        pd.MultiIndex.from_frame(keys[["trade_date", "ts_code"]]).isin(duplicate), "suspend_status"
    ] = "unknown"
    return keys


def _signals(calendar: tuple[date, ...]) -> tuple[set[date], set[date]]:
    rule = {
        day
        for day in calendar
        if day.year in (2021, 2023, 2025) and date(day.year, 1, 1) <= day <= date(day.year, 3, 31)
    }
    year = [day for day in calendar if day.year == 2023]
    model = {day for index, day in enumerate(year) if index % 5 == 0 and day < date(2023, 9, 22)}
    model.update(day for day in year if date(2023, 10, 1) <= day <= date(2023, 12, 22))
    model.update(day for day in calendar if date(2024, 1, 1) <= day <= date(2024, 3, 29))
    required = (
        ("2021 rule quarter", date(2021, 1, 1), date(2021, 3, 31)),
        ("2023 rule quarter", date(2023, 1, 1), date(2023, 3, 31)),
        ("2025 rule quarter", date(2025, 1, 1), date(2025, 3, 31)),
        ("2023 calibration", date(2023, 10, 1), date(2023, 12, 22)),
        ("2024 model test", date(2024, 1, 1), date(2024, 3, 29)),
    )
    for name, first, last in required:
        if not any(first <= day <= last for day in calendar):
            raise ValueError(f"insufficient observed market calendar for {name}")
    if not any(day.year == 2023 and day < date(2023, 9, 22) for day in model):
        raise ValueError("insufficient observed market calendar for 2023 model training")
    return rule, model


def _month_groups(days: set[date]) -> list[tuple[date, tuple[date, ...]]]:
    groups: dict[tuple[int, int], list[date]] = {}
    for day in sorted(days):
        groups.setdefault((day.year, day.month), []).append(day)
    return [(date(year, month, 1), tuple(group)) for (year, month), group in groups.items()]


def _board(code: str) -> int | None:
    if (code.endswith(".SZ") and code.startswith("00")) or (
        code.endswith(".SH") and code.startswith("60")
    ):
        return 0
    if code.endswith(".SZ") and code.startswith("30"):
        return 1
    if code.endswith(".SH") and code.startswith("68"):
        return 2
    return None


def run_surge_revision(
    repository: DataRepository, output_dir: Path, *, source_file: Path | None = None
) -> dict[str, Any]:
    """Replay only the frozen rule/model dates from a read-only raw repository.

    Args:
        repository: Read-only registered raw and observation access.
        output_dir: New directory for derived evidence, never an existing run.
        source_file: Optional database file to hash before and after the full replay.

    Returns:
        Output manifest with per-month source hashes and file identities.
    """
    output_dir.mkdir(parents=True, exist_ok=False)
    source_file_hash = _sha256(source_file) if source_file is not None else None
    calendar = repository.get_trading_dates()
    if tuple(sorted(set(calendar))) != calendar:
        raise ValueError("observed market calendar is not ordered and unique")
    rule_days, model_days = _signals(calendar)
    manifest: dict[str, Any] = {
        "mode": "revision",
        "calculation_revision": "calculation_revision",
        "evidence_level": "same_recipe_date_truncated_replay",
        "recommendation_ready": False,
        "continue_full_build": False,
        "environment": _environment(),
        "code": _code_identity(Path.cwd()),
        "database_sha256": source_file_hash,
        "known_limitations": [
            "daily OHLC fills are research proxies, not actual executions",
            "current raw database cannot reconstruct every historical supplier knowledge timestamp",
        ],
        "calendar_hash": hashlib.sha256(
            "\n".join(day.isoformat() for day in calendar).encode("ascii")
        ).hexdigest(),
        "months": {},
        "files": {},
    }
    manifest["files"]["calendar.csv"] = _write_csv(
        output_dir / "calendar.csv",
        pd.DataFrame(
            {
                "session_date": calendar,
                "session_index": range(len(calendar)),
                "calendar_source": STOCK_DAILY_DATASET,
                "calendar_quality": "observed_calendar_only",
            }
        ),
    )
    model_features: list[pd.DataFrame] = []
    model_events: list[pd.DataFrame] = []
    for month, days in _month_groups(rule_days | model_days):
        month_name = month.strftime("%Y-%m")
        logger.info("surge revision month {}", month_name)
        month_dir = output_dir / "months" / month_name
        contract_dir = month_dir / "contract"
        identity = prepare_surge_month(repository, month, days[0], days[-1], contract_dir)
        input_status = pd.read_csv(contract_dir / "input_status.csv", dtype={"ts_code": str})
        input_status["signal_date"] = pd.to_datetime(input_status["signal_date"]).dt.date
        if input_status.duplicated(["signal_date", "ts_code"]).any():
            raise ValueError(f"duplicate surge input status key in {month_name}")
        if not input_status["signal_date"].between(days[0], days[-1]).all():
            raise ValueError(f"surge input status outside signal block in {month_name}")
        for name in ("input_status.csv", "source_identity.json"):
            path = contract_dir / name
            record: dict[str, Any] = {"bytes": path.stat().st_size, "sha256": _sha256(path)}
            if name == "input_status.csv":
                record["rows"] = identity["status_rows"]
            manifest["files"][str(path.relative_to(output_dir))] = record
        first = date.fromisoformat(identity["source_bounds"][0])
        last_position = calendar.index(days[-1])
        tail = calendar[min(last_position + 4, len(calendar) - 1)]
        month_calendar = tuple(day for day in calendar if first <= day <= tail)
        raw, observations, snapshot = _source_snapshot(repository, first, tail)
        dated_raw = {name: _dated(frame) for name, frame in raw.items()}
        daily = dated_raw[STOCK_DAILY_DATASET]
        signal_bars = daily.loc[daily["trade_date"].isin(days), ["trade_date", "ts_code"]]
        status_keys = input_status[["signal_date", "ts_code"]].rename(
            columns={"signal_date": "trade_date"}
        )
        if (
            not pd.MultiIndex.from_frame(signal_bars)
            .isin(pd.MultiIndex.from_frame(status_keys))
            .all()
        ):
            raise ValueError(f"surge input status does not cover daily bars in {month_name}")
        status = _normalized_status(daily, raw, observations)
        history = daily.merge(
            status[["trade_date", "ts_code", "st_status"]],
            on=["trade_date", "ts_code"],
            validate="one_to_one",
        )
        boards = {
            code: board
            for code in daily["ts_code"].unique()
            if (board := _board(str(code))) is not None
        }
        graph = build_peer_graph(
            history,
            boards,
            days[0],
            SurgeFeatureContract(month_calendar, revision="calculation_revision"),
        )
        feature_raw = {
            "daily": daily,
            "adj_factor": dated_raw[STOCK_ADJ_FACTOR_DATASET],
            "daily_basic": dated_raw[STOCK_DAILY_BASIC_DATASET],
            "stock_limit": dated_raw[STOCK_LIMIT_DATASET],
            "status": status,
        }
        features = build_surge_features(
            feature_raw,
            month_calendar,
            graph,
            SurgeFeatureContract(month_calendar, days, "calculation_revision"),
            input_status,
        )
        features_with_revision = features.features.copy()
        features_with_revision.insert(
            len(features_with_revision.columns) - len(MODEL_COLUMNS),
            "calculation_revision",
            features.revision,
        )
        selected_rule = tuple(day for day in days if day in rule_days)
        frozen = freeze_surge_rule_candidates(
            features,
            {
                "daily": daily,
                "adj_factor": feature_raw["adj_factor"],
                "stock_limit": feature_raw["stock_limit"],
                "status": status,
            },
            month_calendar,
            selected_rule,
            "calculation_revision",
        )
        selected_model = features_with_revision.loc[
            features_with_revision["signal_date"].isin(model_days)
            & features_with_revision["eligibility_status"].eq("eligible")
        ].copy()
        signal_factors = feature_raw["adj_factor"].rename(columns={"trade_date": "signal_date"})[
            ["signal_date", "ts_code", "adj_factor"]
        ]
        model_candidates = (
            selected_model[["signal_date", "ts_code"]]
            .merge(signal_factors, on=["signal_date", "ts_code"], how="left", validate="one_to_one")
            .rename(columns={"adj_factor": "signal_adj_factor"})
        )
        model_candidates["rank"] = 1
        candidates = pd.concat(
            [frozen.label_candidates(), model_candidates], ignore_index=True
        ).drop_duplicates(["signal_date", "ts_code"])
        bars = (
            daily.rename(columns={"trade_date": "session_date"})
            .merge(
                feature_raw["adj_factor"].rename(columns={"trade_date": "session_date"}),
                on=["session_date", "ts_code"],
                how="left",
                validate="one_to_one",
            )
            .merge(
                feature_raw["stock_limit"].rename(columns={"trade_date": "session_date"}),
                on=["session_date", "ts_code"],
                how="left",
                validate="one_to_one",
                suffixes=("", "_limit"),
            )
            .merge(
                status.rename(columns={"trade_date": "session_date"}),
                on=["session_date", "ts_code"],
                how="left",
                validate="one_to_one",
            )
        )
        events = build_surge_labels(
            candidates,
            bars,
            month_calendar,
            SurgeLabelContract(revision="calculation_revision"),
        )
        rule_summary = summarize_surge_rule_probe(frozen, events)
        status_counts = rule_summary.metrics.filter(regex="_count$").sum(axis=1)
        if not status_counts.eq(rule_summary.metrics["signals"]).all():
            raise ValueError(f"surge rule outcome counts do not balance in {month_name}")
        _, _, verification = _source_snapshot(repository, first, tail)
        if verification != snapshot:
            raise ValueError(f"surge source changed while processing {month_name}")
        month_files = {
            "edges": graph,
            "features": features_with_revision,
            "feature_quality": features.feature_quality,
            "rule_candidates": frozen.candidates,
            "rule_funnel": frozen.funnel,
            "rule_events": rule_summary.linked_events,
            "rule_metrics": rule_summary.metrics,
            "events": events,
        }
        for name, frame in month_files.items():
            path = month_dir / f"{name}.csv.gz"
            manifest["files"][str(path.relative_to(output_dir))] = _write_csv(path, frame)
        manifest["months"][month_name] = {
            "input_source_hash": identity["source_hash"],
            "consumed_source": snapshot,
            "rule_signal_dates": len(selected_rule),
            "model_signal_dates": sum(day in model_days for day in days),
        }
        if not selected_model.empty:
            model_features.append(selected_model)
            model_events.append(events.loc[events["signal_date"].isin(model_days)].copy())
        _write_json(output_dir / "manifest.json", manifest)
    feature_path = output_dir / "model_features.csv.gz"
    event_path = output_dir / "model_events.csv.gz"
    model_feature_frame = (
        pd.concat(model_features, ignore_index=True)
        if model_features
        else pd.DataFrame(
            columns=[
                "signal_date",
                "ts_code",
                "eligibility_status",
                "calculation_revision",
                *MODEL_COLUMNS,
            ]
        )
    )
    model_event_frame = (
        pd.concat(model_events, ignore_index=True)
        if model_events
        else pd.DataFrame(columns=list(events.columns))
    )
    manifest["files"][feature_path.name] = _write_csv(feature_path, model_feature_frame)
    manifest["files"][event_path.name] = _write_csv(event_path, model_event_frame)
    result = fit_surge_ablation(
        feature_path,
        event_path,
        SurgeModelSplit(calendar),
        SurgeModelContract("calculation_revision"),
    )
    predictions_path = output_dir / "predictions.csv.gz"
    manifest["files"][predictions_path.name] = _write_csv(predictions_path, result.predictions)
    evaluation_path = output_dir / "model_evaluation.csv.gz"
    manifest["files"][evaluation_path.name] = _write_csv(evaluation_path, result.evaluation)
    calibration = {"recipes": result.calibration.to_dict("records")}
    _write_json(output_dir / "calibration.json", calibration)
    manifest["files"]["calibration.json"] = {
        "bytes": (output_dir / "calibration.json").stat().st_size,
        "sha256": _sha256(output_dir / "calibration.json"),
    }
    manifest["execution_status"] = "completed"
    if source_file is not None and _sha256(source_file) != source_file_hash:
        raise ValueError("active research database changed during surge revision replay")
    _write_json(output_dir / "manifest.json", manifest)
    return manifest


def main() -> None:
    """Run one explicit replay mode; never modify the active database."""
    parser = argparse.ArgumentParser(description="Read-only frozen surge replay")
    parser.add_argument("--mode", choices=("original", "revision"), required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--database", type=Path, default=Path("data/market.duckdb"))
    args = parser.parse_args()
    mode_dir = _new_mode_dir(args.run_id, args.mode)
    if args.mode == "original":
        if args.database != Path("data/market.duckdb"):
            raise ValueError("original audit scripts require the repository default database path")
        run_surge_original(mode_dir, project_root=Path.cwd())
    else:
        run_surge_revision(
            DuckDBRepository(DuckDBStorage(args.database)), mode_dir, source_file=args.database
        )


if __name__ == "__main__":
    main()
