"""Identity and feature contract for the ``short_swing_v1`` study."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final

SWING_CONTRACT_ID: Final[str] = "short_swing_v1"
SWING_ROUND2_CONTRACT_ID: Final[str] = "swing_round2_20260921"
SWING_FEATURE_REVISION: Final[int] = 1
SWING_LABEL_REVISION: Final[int] = 2
SWING_ROUND2_FEATURE_REVISION: Final[int] = 2
SWING_ROUND2_LABEL_REVISION: Final[int] = 3
SWING_EXECUTION_ID: Final[str] = "next_open_with_impact_v1"
SWING_ROUND2_EXECUTION_ID: Final[str] = "next_open_with_impact_v2"
SWING_EXIT_POLICY_ID: Final[str] = "swing_123_v1"
SWING_COST_POLICY_ID: Final[str] = "current_cost_normalized_v1"
SWING_PRICE_MODE: Final[str] = "raw_open"
SWING_CORPORATE_ACTION_MODE: Final[str] = "adjusted_value_proxy"

SWING_BASE_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "return_1d",
    "return_3d",
    "return_5d",
    "return_10d",
    "return_20d",
    "open_gap_1d",
    "intraday_return_1d",
    "close_location",
    "upper_shadow_ratio",
    "lower_shadow_ratio",
    "distance_ma5",
    "distance_ma20",
    "ma5_to_ma20",
    "ma20_slope_5d",
    "volatility_20d",
    "atr14_pct",
    "range_5d_pct",
    "distance_high20",
    "amount_ratio_5_20",
    "turnover_rate",
    "log_median_amount20",
    "log_circ_mv",
    "relative_return_5d",
    "relative_return_20d",
    "market_return_1d",
    "market_return_5d",
    "market_breadth_ma20",
    "market_limit_down_ratio",
)
SWING_MISSINGNESS_COLUMNS: Final[tuple[str, ...]] = (
    "missing_turnover_rate",
    "missing_log_circ_mv",
)
SWING_MODEL_FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    *SWING_BASE_FEATURE_COLUMNS,
    *SWING_MISSINGNESS_COLUMNS,
)

# These values are the registered defaults that affect interpretation of data,
# labels, execution, or model results. Runtime paths and switches are excluded.
_DEFAULT_SEMANTIC_PAYLOAD: Final[dict[str, object]] = {
    "contract_id": SWING_CONTRACT_ID,
    "selector": "rule",
    "batch_sessions": 20,
    "first_signal_date": date(2017, 1, 1),
    "feature_revision": SWING_FEATURE_REVISION,
    "label_revision": SWING_LABEL_REVISION,
    "execution_id": SWING_EXECUTION_ID,
    "exit_policy_id": SWING_EXIT_POLICY_ID,
    "cost_policy_id": SWING_COST_POLICY_ID,
    "price_mode": SWING_PRICE_MODE,
    "corporate_action_mode": SWING_CORPORATE_ACTION_MODE,
    "feature_formulas_revision": 1,
    "feature_columns": list(SWING_MODEL_FEATURE_COLUMNS),
    "universe": {
        "board": "main",
        "minimum_price_cents": 300,
        "minimum_observed_bars": 120,
        "median_amount_20_yuan": 50_000_000,
        "signal_amount_yuan": 20_000_000,
        "distance_to_upper_min": 0.02,
        "market_return_coverage_min": 0.95,
    },
    "entry": {
        "gap_min": -0.02,
        "gap_max": 0.02,
        "lot_size": 100,
        "pool_size": 5,
        "max_new_positions_per_day": 2,
        "recycle_same_open_proceeds": False,
    },
    "portfolio": {
        "initial_cash_cents": 5_000_000,
        "max_positions": 4,
        "per_position_cash_cap_cents": 1_000_000,
        "per_position_nav_fraction": 0.20,
        "max_entry_exposure_fraction": 0.80,
        "reserve_nav_fraction": 0.20,
    },
    "exit": {
        "policy_id": SWING_EXIT_POLICY_ID,
        "close_stop_return": -0.025,
        "close_take_return": 0.04,
        "no_progress_after_one_night": 0.0,
        "maximum_planned_nights": 3,
    },
    "cost": {
        "policy_id": SWING_COST_POLICY_ID,
        "commission_ppm": 300,
        "minimum_commission_cents": 500,
        "transfer_ppm": 10,
        "sell_stamp_ppm": 500,
        "impact_ppm": 1_000,
        "stress_impact_ppm": [2_500, 5_000],
        "commission_includes_exchange_and_regulator": True,
    },
    "market_gate": {"breadth_min": 0.35, "daily_market_return_min": -0.02},
    "model": {
        "recipe": "linear_pair_v1",
        "train_sessions": 756,
        "early_stop_sessions": 60,
        "calibration_sessions": 126,
        "evaluation_sessions": 60,
        "minimum_gap_sessions": 4,
        "date_weight_half_life": 252,
        "probability_min": 0.58,
        "expected_net_return_min": 0.003,
        "calibration_q10_min": -0.04,
        "calibration_min_trades": 200,
        "calibration_min_signal_dates": 40,
        "seed": 20260917,
    },
    "research": {
        "minimum_oof_sessions": 252,
        "minimum_oof_trades": 200,
        "drawdown_budget": 0.12,
        "random_control_seeds": 200,
        "bootstrap_samples": 2_000,
        "bootstrap_block_sessions": 20,
        "forward_minimum_sessions": 120,
        "forward_minimum_trades": 200,
    },
}

_NON_SEMANTIC_KEYS: Final[frozenset[str]] = frozenset(
    {
        "enabled",
        "output_root",
        "output_dir",
        "batch_sessions",
        "path",
        "run_id",
        "generated_at",
        "computed_at",
        "captured_at",
        "created_at",
        "updated_at",
        "timestamp",
        "runtime",
        "runtime_at",
        "runtime_timestamp",
        "runtime_date",
        "run_at",
        "run_time",
        "run_timestamp",
        "run_date",
        "run_datetime",
        "observed_at",
        "started_at",
        "finished_at",
        "completed_at",
        "execution_at",
        "execution_timestamp",
        "db_path",
        "database_path",
        "model_path",
        "cache_path",
        "output_path",
    }
)


def _round2_payload(value: object | None = None) -> dict[str, object]:
    """Build the registered round2 semantic payload without changing v1."""
    payload = deepcopy(_DEFAULT_SEMANTIC_PAYLOAD)
    payload["contract_id"] = SWING_ROUND2_CONTRACT_ID
    payload["feature_revision"] = SWING_ROUND2_FEATURE_REVISION
    payload["label_revision"] = SWING_ROUND2_LABEL_REVISION
    payload["execution_id"] = SWING_ROUND2_EXECUTION_ID
    payload["feature_formulas_revision"] = 2
    model = payload.get("model")
    if isinstance(model, dict):
        model["recipe"] = "linear_pair_v2"
        model["calibration_sessions"] = 126
        model["seed"] = 20260921
        model.update(
            {
                "lgbm_learning_rate": 0.03,
                "lgbm_num_leaves": 15,
                "lgbm_max_depth": 4,
                "lgbm_min_data_in_leaf": 1000,
                "lgbm_max_bin": 63,
                "lgbm_lambda_l1": 0.0,
                "lgbm_lambda_l2": 10.0,
                "lgbm_maximum_rounds": 800,
                "lgbm_early_stopping_rounds": 50,
                "lgbm_num_threads": 1,
            }
        )
    research = payload.get("research")
    if isinstance(research, dict):
        research["bootstrap_samples"] = 5_000
    if value is not None:
        override = _as_mapping(value)
        if "swing" in override and isinstance(override["swing"], Mapping):
            override = dict(override["swing"])
        _merge_mapping(payload, _normalize_mapping(override))
    payload["contract_id"] = SWING_ROUND2_CONTRACT_ID
    payload["feature_revision"] = SWING_ROUND2_FEATURE_REVISION
    payload["label_revision"] = SWING_ROUND2_LABEL_REVISION
    payload["execution_id"] = SWING_ROUND2_EXECUTION_ID
    payload["feature_formulas_revision"] = 2
    model = payload.get("model")
    if isinstance(model, dict):
        model["recipe"] = "linear_pair_v2"
        model["calibration_sessions"] = 126
        model["seed"] = 20260921
    return payload


@dataclass(frozen=True)
class SwingContractIdentity:
    """Fixed identity values shared by swing datasets, models, and execution."""

    contract_id: str = SWING_CONTRACT_ID
    feature_revision: int = SWING_FEATURE_REVISION
    label_revision: int = SWING_LABEL_REVISION
    execution_id: str = SWING_EXECUTION_ID
    exit_policy_id: str = SWING_EXIT_POLICY_ID
    cost_policy_id: str = SWING_COST_POLICY_ID
    price_mode: str = SWING_PRICE_MODE
    corporate_action_mode: str = SWING_CORPORATE_ACTION_MODE

    def as_dict(self) -> dict[str, object]:
        """Return the identity as a JSON-compatible mapping."""
        return {
            "contract_id": self.contract_id,
            "feature_revision": self.feature_revision,
            "label_revision": self.label_revision,
            "execution_id": self.execution_id,
            "exit_policy_id": self.exit_policy_id,
            "cost_policy_id": self.cost_policy_id,
            "price_mode": self.price_mode,
            "corporate_action_mode": self.corporate_action_mode,
        }


def swing_contract_identity() -> SwingContractIdentity:
    """Return the registered ``short_swing_v1`` identity."""
    return SwingContractIdentity()


def swing_contract_payload(value: object | None = None) -> dict[str, object]:
    """Return the semantic contract payload, optionally applying settings overrides.

    ``value`` may be a mapping, a Pydantic model, or a ``Settings`` instance. Values
    such as output paths, enable switches, and runtime timestamps are deliberately
    removed before hashing so moving a workspace does not create a new contract.
    """
    payload = deepcopy(_DEFAULT_SEMANTIC_PAYLOAD)
    if value is None:
        return payload
    override = _as_mapping(value)
    if "swing" in override and isinstance(override["swing"], Mapping):
        override = dict(override["swing"])
    override = _normalize_mapping(override)
    model_override = override.get("model")
    if isinstance(model_override, dict):
        override["model"] = {
            key: item for key, item in model_override.items() if not key.startswith("lgbm_")
        }
    _merge_mapping(payload, override)
    return payload


def swing_contract_hash(value: object | None = None) -> str:
    """Return a stable SHA-256 hash for semantic swing contract values."""
    payload = json.dumps(
        swing_contract_payload(value),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def swing_round2_contract_payload(value: object | None = None) -> dict[str, object]:
    """Return the round2 payload while keeping the v1 contract available."""
    return _round2_payload(value)


def swing_round2_contract_hash(value: object | None = None) -> str:
    """Return the stable hash for the round2 swing contract."""
    payload = json.dumps(
        _round2_payload(value),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def swing_semantic_hashes(
    value: object | None = None,
    *,
    data_identity: Mapping[str, object] | None = None,
) -> dict[str, str]:
    """Return independent data, feature, execution, and model identities."""
    payload = _round2_payload(value)
    data_payload = {
        "contract_id": payload["contract_id"],
        "universe": payload["universe"],
        "calendar": payload.get("calendar", {}),
        "source": dict(data_identity or {}),
    }
    feature_payload = {
        "feature_revision": payload["feature_revision"],
        "feature_formulas_revision": payload["feature_formulas_revision"],
        "feature_columns": payload["feature_columns"],
    }
    execution_payload = {
        "execution_id": payload["execution_id"],
        "entry": payload["entry"],
        "portfolio": payload["portfolio"],
        "exit": payload["exit"],
        "cost": payload["cost"],
        "price_mode": payload["price_mode"],
        "corporate_action_mode": payload["corporate_action_mode"],
    }
    model_payload = {
        "model": payload["model"],
        "label_revision": payload["label_revision"],
        "training_semantics_revision": 3,
        "calibration_semantics_revision": 2,
    }
    return {
        "data_semantic_hash": _hash_payload(data_payload),
        "feature_semantic_hash": _hash_payload(feature_payload),
        "execution_semantic_hash": _hash_payload(execution_payload),
        "model_semantic_hash": _hash_payload(model_payload),
    }


def contract_hash(value: object | None = None) -> str:
    """Alias for :func:`swing_contract_hash` used by artifact callers."""
    return swing_contract_hash(value)


def _as_mapping(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return dict(value)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        result = dump(mode="python")
        if isinstance(result, Mapping):
            return dict(result)
    raise TypeError("contract overrides must be a mapping or Pydantic model")


def _normalize_mapping(value: Mapping[str, object]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, item in value.items():
        if key in _NON_SEMANTIC_KEYS:
            continue
        if isinstance(item, Mapping):
            result[key] = _normalize_mapping(item)
        elif isinstance(item, (list, tuple)):
            result[key] = [
                _normalize_mapping(element) if isinstance(element, Mapping) else element
                for element in item
            ]
        else:
            result[key] = item
    cost = result.get("cost")
    if isinstance(cost, dict):
        if "impact_bps" in cost and "impact_ppm" not in cost:
            cost["impact_ppm"] = int(cost.pop("impact_bps")) * 100
        if "stress_impact_bps" in cost and "stress_impact_ppm" not in cost:
            cost["stress_impact_ppm"] = [int(item) * 100 for item in cost.pop("stress_impact_bps")]
    return result


def _merge_mapping(target: dict[str, object], source: Mapping[str, object]) -> None:
    for key, value in source.items():
        current = target.get(key)
        if isinstance(current, dict) and isinstance(value, Mapping):
            _merge_mapping(current, value)
        else:
            target[key] = value


def _json_default(value: object) -> str:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return value.as_posix()
    return str(value)


def _hash_payload(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_default,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "SWING_BASE_FEATURE_COLUMNS",
    "SWING_CONTRACT_ID",
    "SWING_CORPORATE_ACTION_MODE",
    "SWING_COST_POLICY_ID",
    "SWING_EXECUTION_ID",
    "SWING_EXIT_POLICY_ID",
    "SWING_FEATURE_REVISION",
    "SWING_LABEL_REVISION",
    "SWING_MISSINGNESS_COLUMNS",
    "SWING_MODEL_FEATURE_COLUMNS",
    "SWING_PRICE_MODE",
    "SWING_ROUND2_CONTRACT_ID",
    "SWING_ROUND2_EXECUTION_ID",
    "SWING_ROUND2_FEATURE_REVISION",
    "SWING_ROUND2_LABEL_REVISION",
    "SwingContractIdentity",
    "contract_hash",
    "swing_contract_hash",
    "swing_contract_identity",
    "swing_contract_payload",
    "swing_round2_contract_hash",
    "swing_round2_contract_payload",
    "swing_semantic_hashes",
]
