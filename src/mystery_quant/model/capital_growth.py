"""Fixed monthly regression recipes, training-only transforms and dated calibration."""

from __future__ import annotations

import ast
import importlib
import tempfile
from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import date, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from mystery_quant.dataset.capital_growth_artifacts import (
    file_hash,
    read_csv,
    read_json,
    seal,
    verify,
    write_csv,
    write_json,
)
from mystery_quant.dataset.capital_growth_cache import GrowthTrainingCache
from mystery_quant.selection.capital_growth_contract import (
    BINARY,
    FEATURES,
    KEYS,
    TZ,
    GrowthContract,
    GrowthError,
    digest,
    recipe_parts,
)

PARAMETERS: dict[str, Any] = {
    "num_leaves": 15,
    "max_depth": 4,
    "learning_rate": 0.03,
    "min_data_in_leaf": 1000,
    "lambda_l2": 10,
    "lambda_l1": 0,
    "max_bin": 63,
    "num_threads": 4,
    "deterministic": True,
    "force_col_wise": True,
    "seed": 20261028,
    "data_random_seed": 20261028,
    "feature_fraction_seed": 20261028,
    "bagging_seed": 20261028,
    "drop_seed": 20261028,
    "extra_seed": 20261028,
    "feature_fraction": 1,
    "bagging_fraction": 1,
    "bagging_freq": 0,
    "verbosity": -1,
}
CONTINUOUS = np.array([name not in BINARY for name in FEATURES])
LEGACY_MODEL_IMPLEMENTATION = "11bad40c6d99246585cd95be5e0339757b30ce1162519eeeb443090f170de351"


def implementation_identity() -> str:
    """Bind model, features and contract computation while ignoring prose and comments."""
    root = Path(__file__).resolve().parents[1]

    def normalized(name: str) -> str:
        tree = ast.parse((root / name).read_text("utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                node.body = node.body[1:]
        return ast.dump(tree, include_attributes=False)

    return digest(
        {
            name: normalized(name)
            for name in (
                "model/capital_growth.py",
                "factors/capital_growth.py",
                "selection/capital_growth_contract.py",
            )
        }
    )


class GrowthFitUnavailable(GrowthError):
    """The fixed fold has insufficient dated evidence; no fallback recipe is allowed."""


def monthly_split(calendar: tuple[date, ...], first: date) -> dict[str, tuple[date, ...]]:
    """Allocate fixed market dates before inspecting row or label availability."""
    i = calendar.index(first)
    calibration_start = max(0, i - 147)
    training_end = max(0, calibration_start - 21)
    return {
        "training": calendar[max(0, training_end - 756) : training_end],
        "gap_before_calibration": calendar[training_end:calibration_start],
        "calibration": calendar[calibration_start : max(0, i - 21)],
        "gap_before_evaluation": calendar[max(0, i - 21) : i],
    }


def weighted_quantile(values: NDArray[np.float64], weights: NDArray[np.float64], q: float) -> float:
    """Use the first sorted observation whose cumulative weight reaches q."""
    valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
    if not valid.any() or not 0 <= q <= 1:
        raise GrowthFitUnavailable("weighted quantile has no finite samples")
    x, w = values[valid], weights[valid]
    order = np.argsort(x, kind="stable")
    cumulative = np.cumsum(w[order])
    index = min(len(order) - 1, int(np.searchsorted(cumulative, q * cumulative[-1], side="left")))
    return float(x[order[index]])


def date_weights(dates: pd.Series) -> NDArray[np.float64]:
    """Give each available signal date equal weight and normalize row mean to one."""
    counts = dates.groupby(dates).transform("size").to_numpy(dtype=float)
    if not len(counts) or dates.isna().any():
        raise GrowthFitUnavailable("dated samples required")
    weights = 1 / counts
    return np.asarray(weights / weights.mean(), dtype=np.float64)


class GrowthTrainingData:
    """Stream authoritative feature/label blocks with eligibility and known-date filtering."""

    def __init__(
        self,
        blocks: Path,
        check: Callable[[], None] = lambda: None,
        *,
        cache_root: Path | None = None,
        cache_bytes: int = 1024**3,
    ) -> None:
        self.blocks, self.check = blocks, check
        self.runtime = getattr(check, "__self__", None)
        self.count_cache: OrderedDict[str, dict[date, int]] = OrderedDict()
        self.cache = (
            GrowthTrainingCache(
                blocks,
                cache_root or blocks.parent / ".training-cache",
                cache_bytes,
                check,
                getattr(self.runtime, "count", lambda name, amount: None),
            )
            if cache_bytes
            else None
        )

    def close(self) -> None:
        """Close disposable mapped files before publishing a stage."""
        if self.cache:
            self.cache.close()
        self.count_cache.clear()

    def date_counts(self, days: tuple[date, ...], horizon: int, before: date) -> dict[date, int]:
        """Reuse mature date denominators across Ridge/LightGBM on the identical dated fold."""
        key = digest(
            {
                "days": [d.isoformat() for d in days],
                "horizon": horizon,
                "before": before.isoformat(),
                "inputs": {
                    m: file_hash(self.blocks / m / "input/manifest.json")
                    for m in sorted({d.strftime("%Y-%m") for d in days})
                },
            }
        )
        if key in self.count_cache:
            self.count_cache.move_to_end(key)
            getattr(self.runtime, "count", lambda name: None)("training_count_hits")
            return dict(self.count_cache[key])
        counts: dict[date, int] = {}
        for frame in self.frames(days, horizon, before):
            good = frame.loc[np.isfinite(frame.price_return)]
            counts.update(good.groupby("signal_date").size().to_dict())
        self.count_cache[key] = counts
        while len(self.count_cache) > 3:
            self.count_cache.popitem(last=False)
        return dict(counts)

    def context(self, **values: Any) -> None:
        """Expose model-head progress to an optional resource observer."""
        callback = getattr(self.runtime, "set_context", None)
        if callback:
            callback(**values)

    def phase(self, name: str) -> Any:
        """Use the optional observer without imposing it on offline training sources."""
        callback = getattr(self.runtime, "phase", None)
        return callback(name) if callback else nullcontext()

    def frames(
        self, days: tuple[date, ...], horizon: int, known_before: date
    ) -> Iterator[pd.DataFrame]:
        """Return complete eligible cross sections, retaining unknown targets for ranking."""
        allowed = set(days)
        for month in sorted({d.strftime("%Y-%m") for d in days}):
            self.check()
            if self.cache:
                with self.phase("training_input"):
                    frame = self.cache.frame(month, days, horizon, known_before)
                yield frame
                del frame
                continue
            root = self.blocks / month / "input"
            features = read_csv(root / "features.csv.gz")
            validate_features(features)
            quality = read_csv(root / "quality.csv.gz")
            eligible = quality.loc[quality.eligible.eq(True), list(KEYS)]
            features = features.loc[features.signal_date.isin(allowed)].merge(
                eligible,
                on=list(KEYS),
                validate="one_to_one",
            )
            labels = read_csv(root / "labels.csv.gz")
            labels = labels.loc[
                labels.horizon.eq(horizon), [*KEYS, "price_return", "label_known_date"]
            ]
            frame = features.merge(labels, on=list(KEYS), how="left", validate="one_to_one")
            known = frame.label_known_date.notna() & frame.label_known_date.lt(known_before)
            frame.loc[~known, "price_return"] = np.nan
            yield frame


def validate_features(frame: pd.DataFrame) -> None:
    """Reject future label columns and any incompatible feature order at inference."""
    if tuple(frame.columns) != (*KEYS, *FEATURES) or frame.duplicated(list(KEYS)).any():
        raise GrowthError("incompatible feature columns or duplicate keys")
    if np.isinf(frame[list(FEATURES)].to_numpy(dtype=float)).any():
        raise GrowthError("nonfinite model input")


def rule_scores(frame: pd.DataFrame, route: str) -> NDArray[np.float64]:
    """Rank on the full eligible daily cross section before associating mature labels."""
    result = pd.Series(np.nan, index=frame.index, dtype=float)
    for _, group in frame.groupby("signal_date", sort=False):
        if route == "liquidity":
            raw = group.log_median_amount_20d
        else:
            raw = (
                group[["skip5_relative_20d", "skip5_relative_60d", "high120_distance"]]
                .rank(
                    pct=True,
                    method="average",
                )
                .mean(axis=1)
            )
        result.loc[group.index] = raw.rank(pct=True, method="average")
    return np.asarray(result.to_numpy(dtype=float), dtype=np.float64)


@dataclass
class GrowthModel:
    """One immutable route/horizon and calibration package."""

    recipe_id: str
    model_id: str
    metadata: dict[str, Any]
    preprocessing: dict[str, Any] = field(default_factory=dict)
    coefficients: list[float] = field(default_factory=list)
    heads: list[Any] = field(default_factory=list)
    calibration: dict[str, Any] = field(default_factory=dict)

    def raw(self, frame: pd.DataFrame) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """Predict using registered inputs only."""
        validate_features(frame)
        if frame.empty:
            return np.empty(0, dtype=float), np.empty(0, dtype=float)
        route, _ = recipe_parts(self.recipe_id)
        x = frame[list(FEATURES)].to_numpy(dtype=float)
        if route in ("trend", "liquidity"):
            score = rule_scores(frame, route)
            return score, score
        if route == "ridge":
            transformed = transform(x, self.preprocessing)
            mean = np.column_stack((np.ones(len(x)), transformed)) @ np.asarray(self.coefficients)
            return np.asarray(mean, dtype=float), np.asarray(mean, dtype=float)
        return (
            np.asarray(self.heads[0].predict(x, num_threads=4), dtype=float),
            np.asarray(self.heads[1].predict(x, num_threads=4), dtype=float),
        )

    def predict(self, frame: pd.DataFrame) -> pd.DataFrame:
        """Apply frozen calibration without consuming future target fields."""
        mean, lower = self.raw(frame)
        if not np.isfinite(mean).all() or not np.isfinite(lower).all():
            raise GrowthError("nonfinite model output")
        route, h = recipe_parts(self.recipe_id)
        result = frame[list(KEYS)].copy()
        result["raw_prediction"], result["raw_q10"] = mean, lower
        if route in ("trend", "liquidity"):
            groups = np.minimum(9, np.floor(mean * 10)).astype(int)
            estimates = [self.calibration["groups"][str(g)] for g in groups]
            result["expected_return"] = [v["mean"] for v in estimates]
            result["q10_return"] = [v["q10"] for v in estimates]
            result["calibration_count"] = [v["count"] for v in estimates]
            result["calibration_dates"] = [v["dates"] for v in estimates]
            result["calibration_source"] = [v["source"] for v in estimates]
        else:
            result["expected_return"] = mean + self.calibration["mean_offset"]
            result["q10_return"] = lower + self.calibration["q10_offset"]
            result["calibration_count"] = self.calibration["count"]
            result["calibration_dates"] = self.calibration["dates"]
            result["calibration_source"] = "residual"
        result["recipe_id"], result["horizon"], result["model_id"] = (
            self.recipe_id,
            h,
            self.model_id,
        )
        return result


def transform(x: NDArray[np.float64], preprocessing: dict[str, Any]) -> NDArray[np.float64]:
    """Impute from fit-only medians, standardize continuous columns and clip to eight."""
    x = np.where(np.isfinite(x), x, np.asarray(preprocessing["medians"]))
    x[:, CONTINUOUS] = np.clip(
        (x[:, CONTINUOUS] - np.asarray(preprocessing["means"])[CONTINUOUS])
        / np.asarray(preprocessing["scales"])[CONTINUOUS],
        -8,
        8,
    )
    return x


def _fit_numeric(
    model: GrowthModel,
    data: GrowthTrainingData,
    days: tuple[date, ...],
    horizon: int,
    known_before: date,
    scratch: Path,
) -> None:
    count_dates = getattr(data, "date_counts", None)
    counts: dict[date, int] = {}
    if count_dates:
        counts = count_dates(days, horizon, known_before)
    else:
        for frame in data.frames(days, horizon, known_before):
            good = frame.loc[np.isfinite(frame.price_return)]
            counts.update(good.groupby("signal_date").size().to_dict())
    if len(counts) < 504:
        raise GrowthFitUnavailable("fewer than 504 known training dates")
    n = sum(counts.values())
    model.metadata.update(
        training_dates_available=len(counts),
        training_rows=n,
        training_date_counts={d.isoformat(): c for d, c in counts.items()},
    )
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="growth-fit-", dir=scratch) as temporary:
        root = Path(temporary)
        x = np.memmap(root / "x.bin", mode="w+", dtype="float64", shape=(n, len(FEATURES)))
        y = np.memmap(root / "y.bin", mode="w+", dtype="float64", shape=(n,))
        w = np.memmap(root / "w.bin", mode="w+", dtype="float64", shape=(n,))
        try:
            offset = 0
            for frame in data.frames(days, horizon, known_before):
                good = frame.loc[np.isfinite(frame.price_return)]
                end = offset + len(good)
                x[offset:end] = good[list(FEATURES)].to_numpy(dtype=float)
                y[offset:end] = good.price_return.to_numpy(dtype=float)
                w[offset:end] = np.asarray(
                    [n / (len(counts) * counts[d]) for d in good.signal_date]
                )
                offset = end
            route, _ = recipe_parts(model.recipe_id)
            if route == "ridge":
                medians, empty_columns = [], []
                for j, name in enumerate(FEATURES):
                    data.check()
                    finite = np.isfinite(x[:, j])
                    if finite.any():
                        median = weighted_quantile(np.asarray(x[:, j]), np.asarray(w), 0.5)
                    else:
                        median = 0
                        empty_columns.append(name)
                    medians.append(median)
                first, second = np.zeros(len(FEATURES)), np.zeros(len(FEATURES))
                for lo in range(0, n, 8192):
                    data.check()
                    batch = np.where(np.isfinite(x[lo : lo + 8192]), x[lo : lo + 8192], medians)
                    weights = w[lo : lo + 8192]
                    first += (batch * weights[:, None]).sum(axis=0)
                    second += (batch * batch * weights[:, None]).sum(axis=0)
                means = first / n
                scales = np.sqrt(np.maximum(0, second / n - means * means))
                scales[scales <= 1e-12] = 1
                model.preprocessing = dict(
                    medians=medians,
                    means=means.tolist(),
                    scales=scales.tolist(),
                    all_missing=empty_columns,
                )
                gram, response = np.zeros((49, 49)), np.zeros(49)
                for lo in range(0, n, 8192):
                    data.check()
                    batch = transform(np.asarray(x[lo : lo + 8192]), model.preprocessing)
                    design = np.column_stack((np.ones(len(batch)), batch))
                    weights = np.asarray(w[lo : lo + 8192]) / n
                    gram += design.T @ (design * weights[:, None])
                    response += design.T @ (np.asarray(y[lo : lo + 8192]) * weights)
                coefficients = np.linalg.solve(gram + np.diag([0, *([1] * 48)]), response)
                if not np.isfinite(coefficients).all():
                    raise GrowthError("nonfinite ridge coefficients")
                model.coefficients = coefficients.tolist()
            else:
                lgb = importlib.import_module("lightgbm")
                dataset = lgb.Dataset(
                    x,
                    label=y,
                    weight=w,
                    feature_name=list(FEATURES),
                    params=PARAMETERS,
                    free_raw_data=True,
                )
                dataset.construct()
                for objective in ("regression_l2", "quantile"):
                    context = getattr(data, "context", lambda **values: None)
                    context(model_head=objective)
                    data.check()
                    parameters = {**PARAMETERS, "objective": objective}
                    if objective == "quantile":
                        parameters["alpha"] = 0.1

                    def check_iteration(environment: Any) -> None:
                        data.check()

                    head = lgb.train(
                        parameters, dataset, num_boost_round=300, callbacks=[check_iteration]
                    )
                    head.free_dataset()
                    model.heads.append(head)
                del dataset
        finally:
            for array in (x, y, w):
                array.flush()
                cast(Any, array)._mmap.close()


def _calibrate(model: GrowthModel, frames: Iterator[pd.DataFrame]) -> pd.DataFrame:
    rows = []
    for frame in frames:
        if frame.empty:
            continue
        mean, lower = model.raw(frame[[*KEYS, *FEATURES]])
        part = frame[[*KEYS, "price_return", "label_known_date"]].copy()
        part["raw_prediction"], part["raw_q10"] = mean, lower
        rows.append(part)
    if not rows:
        raise GrowthFitUnavailable("no calibration cross sections")
    evidence = pd.concat(rows, ignore_index=True)
    model.calibration, count, dates = calibration_from_evidence(model.recipe_id, evidence)
    model.metadata.update(calibration_rows=count, calibration_dates_available=dates)
    return evidence


def calibration_from_evidence(
    recipe_id: str, evidence: pd.DataFrame
) -> tuple[dict[str, Any], int, int]:
    """Recompute calibration solely from saved raw predictions and mature targets."""
    samples = evidence.loc[
        np.isfinite(evidence.price_return)
        & np.isfinite(evidence.raw_prediction)
        & np.isfinite(evidence.raw_q10)
    ].copy()
    if samples.empty:
        raise GrowthFitUnavailable("no known calibration targets")
    w = date_weights(samples.signal_date)
    samples["calibration_weight"] = w
    y = samples.price_return.to_numpy(dtype=float)
    route, _ = recipe_parts(recipe_id)
    if route in ("trend", "liquidity"):
        samples["group"] = np.minimum(9, np.floor(samples.raw_prediction * 10)).astype(int)
        groups = {}
        for group in range(10):
            selected = samples.loc[samples.group.eq(group)]
            source = "group"
            if selected.empty:
                selected, source = samples, "pooled"
            # 组内重归一化原有的日期等权，不重新按组内行数分配日期权重。
            weights = selected.calibration_weight.to_numpy(dtype=float)
            target = selected.price_return.to_numpy(dtype=float)
            groups[str(group)] = dict(
                mean=float(np.average(target, weights=weights)),
                q10=weighted_quantile(target, weights, 0.1),
                count=len(selected),
                dates=selected.signal_date.nunique(),
                source=source,
            )
        calibration: dict[str, Any] = {"groups": groups}
    else:
        calibration = dict(
            mean_offset=float(
                np.average(y - samples.raw_prediction.to_numpy(dtype=float), weights=w)
            ),
            q10_offset=weighted_quantile(y - samples.raw_q10.to_numpy(dtype=float), w, 0.1),
            count=len(samples),
            dates=samples.signal_date.nunique(),
        )
    return calibration, len(samples), int(samples.signal_date.nunique())


def fit_month(
    data: GrowthTrainingData,
    calendar: tuple[date, ...],
    first: date,
    recipe_id: str,
    directory: Path,
    input_identity: str,
) -> GrowthModel:
    """Fit and calibrate exactly one monthly recipe, publishing only complete weights."""
    route, horizon = recipe_parts(recipe_id)
    split = monthly_split(calendar, first)
    calibration_days = split["calibration"]
    if len(calibration_days) != 126 or len(split["gap_before_evaluation"]) != 21:
        raise GrowthFitUnavailable("incomplete fixed calibration window")
    metadata = {
        "contract": GrowthContract().payload(),
        "recipe_id": recipe_id,
        "evaluation_start": first.isoformat(),
        "input_identity": input_identity,
        "split": {k: [d.isoformat() for d in v] for k, v in split.items()},
        "dependencies": {p: version(p) for p in ("numpy", "pandas", "lightgbm")},
        "parameters": PARAMETERS if route == "lgbm" else {"alpha": 1} if route == "ridge" else {},
        "num_boost_round": 300 if route == "lgbm" else 0,
        "seed": 20261028,
        "implementation_identity": implementation_identity(),
    }
    model = GrowthModel(recipe_id, digest(metadata)[:32], metadata)
    phase = getattr(data, "phase", lambda name: nullcontext())
    if route in ("ridge", "lgbm"):
        with phase("fit"):
            _fit_numeric(
                model, data, split["training"], horizon, calibration_days[0], directory.parent
            )
    with phase("calibration"):
        evidence = _calibrate(model, data.frames(calibration_days, horizon, first))
    data.check()
    if directory.exists():
        raise GrowthError("model directory already exists")
    directory.mkdir(parents=True)
    write_csv(directory / "calibration.csv.gz", evidence)
    for i, head in enumerate(model.heads):
        head.save_model(str(directory / f"head-{i}.txt"))
    head_hashes = [file_hash(directory / f"head-{i}.txt") for i in range(len(model.heads))]
    identity = {
        "metadata": metadata,
        "preprocessing": model.preprocessing,
        "coefficients": model.coefficients,
        "calibration": model.calibration,
        "head_hashes": head_hashes,
    }
    model.model_id = digest(identity)[:32]
    write_json(
        directory / "model.json",
        {
            "model_id": model.model_id,
            "metadata": metadata,
            "preprocessing": model.preprocessing,
            "coefficients": model.coefficients,
            "calibration": model.calibration,
            "completed_at": datetime.now(TZ),
            "head_hashes": head_hashes,
        },
    )
    seal(directory)
    return model


def load_model(
    directory: Path,
    *,
    recipe_id: str | None = None,
    compatible_implementations: tuple[str, ...] = (),
) -> GrowthModel:
    """Reject half-written or incompatible model packages before loading native weights."""
    verify(directory)
    payload = read_json(directory / "model.json")
    metadata = payload["metadata"]
    if any(value != LEGACY_MODEL_IMPLEMENTATION for value in compatible_implementations):
        raise GrowthError("unregistered model compatibility identity")
    if (
        metadata.get("implementation_identity")
        not in (
            implementation_identity(),
            *compatible_implementations,
        )
        or payload["model_id"]
        != digest(
            {
                key: payload[key]
                for key in (
                    "metadata",
                    "preprocessing",
                    "coefficients",
                    "calibration",
                    "head_hashes",
                )
            }
        )[:32]
    ):
        raise GrowthError("model computation or weight identity mismatch")
    if metadata["contract"] != GrowthContract().payload():
        raise GrowthError("model contract mismatch")
    if any(metadata["dependencies"][p] != version(p) for p in ("numpy", "pandas", "lightgbm")):
        raise GrowthError("model dependency mismatch")
    if recipe_id is not None and recipe_id != metadata["recipe_id"]:
        raise GrowthError("model recipe mismatch")
    model = GrowthModel(
        metadata["recipe_id"],
        payload["model_id"],
        metadata,
        payload["preprocessing"],
        payload["coefficients"],
        [],
        payload["calibration"],
    )
    if recipe_parts(model.recipe_id)[0] == "lgbm":
        if len(payload["head_hashes"]) != 2:
            raise GrowthError("both model heads required")
        if payload["head_hashes"] != [file_hash(directory / f"head-{i}.txt") for i in range(2)]:
            raise GrowthError("native model head identity mismatch")
        lgb = importlib.import_module("lightgbm")
        model.heads = [lgb.Booster(model_file=str(directory / f"head-{i}.txt")) for i in range(2)]
    return model
