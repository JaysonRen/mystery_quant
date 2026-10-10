"""Independent frozen input and research contract for surge peer v2."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from mystery_quant.data.schemas import get_table_schema
from mystery_quant.factors.surge_v2_quality import SOURCE_FIELDS as SOURCE_FIELDS
from mystery_quant.selection.surge_v2_spec import RESEARCH_SPECIFICATION
from mystery_quant.strategies.surge_v2_factor_policy import (
    PRECISION_FACTOR_POLICY,
    STRICT_FACTOR_POLICY,
)


class SurgeV2IdentityError(ValueError):
    """A parameter, frozen identity, or destination conflicts with this run."""


def validate_research_id(research_id: str) -> None:
    """Reject path components outside the frozen research ID alphabet."""
    if re.fullmatch(r"[A-Za-z0-9_-]+", research_id) is None:
        raise SurgeV2IdentityError("invalid research ID")


@dataclass(frozen=True)
class SurgeV2Contract:
    """Immutable first-round contract; returned mappings are independent copies."""

    contract_id: str = "surge_peer_v2"
    revision: str = "research_contract_v1"
    engineering_revision: str = "input_audit_v1"
    history_start: date = date(2016, 1, 4)
    research_cutoff: date = date(2026, 3, 10)
    cutoff: date = date(2026, 9, 10)
    seed: int = 20261001
    history_prefix_sessions: int = 61
    execution_profile_json: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize all frozen requirements, including the exact research specification.

        Returns:
            JSON-compatible contract with structured input parameters and the full
            frozen specification for later stages; no runtime documentation read.
        """
        for dataset, fields in SOURCE_FIELDS:
            schema = get_table_schema(dataset)
            if not set(fields).issubset(schema.column_names) or not set(
                schema.key_columns
            ).issubset(fields):
                raise ValueError("surge v2 source registry mismatch")
        value = {
            "contract_id": self.contract_id,
            "revision": self.revision,
            "engineering_revision": self.engineering_revision,
            "history_start": self.history_start.isoformat(),
            "research_cutoff": self.research_cutoff.isoformat(),
            "cutoff": self.cutoff.isoformat(),
            "seed": self.seed,
            "history_prefix_sessions": self.history_prefix_sessions,
            "research_authorized": True,
            "research_verdict": "pending",
            "recommendation_ready": False,
            "is_independent_out_of_sample": False,
            "pollution_disclosure": "previously_observed_historical_windows",
            "calendar_basis": "observed_calendar_only",
            "evidence_basis": "daily_proxy_assumption",
            "signal_availability": "Asia/Shanghai strictly after 20:00; assumption only",
            "fee_basis": "fixed_research_assumption",
            "source_fields": {dataset: list(fields) for dataset, fields in SOURCE_FIELDS},
            "source_keys": {
                dataset: list(get_table_schema(dataset).key_columns) for dataset, _ in SOURCE_FIELDS
            },
            "units": {
                "amount": "yuan = raw * 1000",
                "vol": "hands",
                "pct_chg": "fraction = raw / 100",
                "turnover_rate": "fraction = raw / 100",
                "circ_mv": "yuan = raw * 10000",
                "money": "cents; ROUND_HALF_UP",
                "fees": "ppm",
                "shares": "integer",
            },
            "research_specification": RESEARCH_SPECIFICATION,
            "specification_basis": "V2-0 frozen requirements; status prose records drafting time",
            "parameters": _research_parameters(),
        }

        if self.execution_profile_json is not None:
            profile = json.loads(self.execution_profile_json)
            _validate_execution_profile(profile)
            value["execution_profile"] = profile
            value["revision"] = "research_contract_precision_v1"
            value["pollution_disclosure"] = "post_hoc_execution_revision_on_observed_windows"
        return value

    @property
    def factor_policy(self) -> str:
        """Return the policy bound by the frozen audit contract."""
        return (
            PRECISION_FACTOR_POLICY
            if self.execution_profile_json is not None
            else STRICT_FACTOR_POLICY
        )

    @property
    def known_corporate_events(self) -> frozenset[tuple[date, str]] | None:
        """Return the explicit partial known-event register, or unaudited evidence."""
        if self.execution_profile_json is None:
            return None
        profile = json.loads(self.execution_profile_json)
        _validate_execution_profile(profile)
        return frozenset(
            (date.fromisoformat(row["ex_date"]), row["ts_code"]) for row in profile["known_events"]
        )

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> SurgeV2Contract:
        """Accept only exact historical or explicit precision contracts."""
        profile = value.get("execution_profile")
        result = cls(
            execution_profile_json=json.dumps(profile, sort_keys=True)
            if profile is not None
            else None
        )
        if result.to_dict() != value:
            raise SurgeV2IdentityError("unsupported frozen research contract")
        return result


def _validate_execution_profile(profile: dict[str, Any]) -> None:
    """Validate exact precision rules and explicit known-event source identities."""
    rules = {
        "policy": PRECISION_FACTOR_POLICY,
        "absolute_tolerance": "0.0005",
        "relative_tolerance": "0.0005",
        "rounding": "ROUND_HALF_UP_3dp",
        "anchor": "fixed_signal_factor",
        "known_event_precedence": True,
        "reference_price_required": "adjacent_market_close_equals_pre_close_cents",
        "event_register_scope": "partial_known_events_assumption_not_absence_proof",
        "unknown_policy": "retain_unknown_no_settlement",
        "event_evidence_use": "close_obligation_only_not_open_selection",
    }
    if not isinstance(profile, dict) or set(profile) != set(rules) | {
        "known_events",
        "event_register_sha256",
    }:
        raise SurgeV2IdentityError("precision execution profile fields differ")
    if any(profile[key] != expected for key, expected in rules.items()):
        raise SurgeV2IdentityError("precision execution rules differ")
    rows = profile["known_events"]
    if not isinstance(rows, list):
        raise SurgeV2IdentityError("known event register must be a list")
    identities = []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "ts_code",
            "ex_date",
            "source",
            "source_sha256",
        }:
            raise SurgeV2IdentityError("known event source fields differ")
        if (
            not isinstance(row["ts_code"], str)
            or re.fullmatch(r"[0-9]{6}\.(SZ|SH)", row["ts_code"]) is None
        ):
            raise SurgeV2IdentityError("known event stock identity invalid")
        day = date.fromisoformat(row["ex_date"])
        if not date(2016, 1, 4) <= day <= date(2026, 9, 10):
            raise SurgeV2IdentityError("known event date outside frozen history")
        if (
            not isinstance(row["source"], str)
            or not row["source"].startswith("https://")
            or not isinstance(row["source_sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", row["source_sha256"]) is None
        ):
            raise SurgeV2IdentityError("known event source identity missing")
        identities.append((row["ex_date"], row["ts_code"]))
    if identities != sorted(set(identities)):
        raise SurgeV2IdentityError("known events must be unique and sorted")
    digest = hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if profile["event_register_sha256"] != digest:
        raise SurgeV2IdentityError("known event register identity differs")


def _research_parameters() -> dict[str, Any]:
    """Return fresh structured copies of the frozen downstream parameters."""
    return {
        "segments": {
            "annual_years": list(range(2018, 2026)),
            "initial_history": ["2016-01-04", "2017-12-31"],
            "supplement": ["2026-01-01", "2026-03-10"],
            "final": ["2026-03-11", "2026-09-10"],
            "last_complete_research_signal": "2026-03-04",
            "last_complete_final_signal": "2026-09-04",
            "first_final_entry": "2026-03-12",
            "final_sessions": 127,
            "calibration_mature_signal_dates": 126,
        },
        "eligibility": {
            "continuous_sessions": 61,
            "min_close_yuan": 3,
            "amount_median20_yuan": 50000000,
            "amount_today_yuan": 20000000,
            "known_non_st": True,
            "known_not_suspended": True,
            "close_strictly_below_up_limit": True,
        },
        "rules": {
            "h1": {"a": [20, 60], "b": [1.5, 2.0], "close_position_min": 0.7},
            "h2": {"a": [-0.02, -0.03], "b": [0, 0.02], "breadth_min": 0.55},
            "h3": {"a": [0.10, 0.15], "b": [0.6, 0.8], "pullback": [-0.06, -0.01]},
            "h1_h3_market": {"breadth_min": 0.35, "board_r1_min": -0.02},
            "stop_indices": ["fixed", "atr"],
            "recipe_count": 24,
            "top_n": 5,
            "target": {"main": 0.08, "growth_star": 0.12},
            "fixed_stop": {"main": 0.04, "growth_star": 0.06},
            "atr_stop": {"multiplier": 1.5, "min": 0.02, "max": "board_fixed_stop"},
        },
        "model": {
            "feature_columns": [
                "r1",
                "r3",
                "r5",
                "r20",
                "excess_r5",
                "excess_r20",
                "atr20_ratio",
                "sigma20",
                "close_position",
                "body_ratio",
                "upper_wick_ratio",
                "ma5_distance",
                "ma20_distance",
                "high20_distance",
                "high60_distance",
                "amount_ratio20",
                "pullback_amount_ratio",
                "turnover_rate",
                "log_circ_mv",
                "market_r1",
                "board_r1",
                "board_r3_prev",
                "board_breadth",
                "r20_prev",
            ],
            "objectives": ["binary", "regression"],
            "num_boost_round": 120,
            "params": {
                "learning_rate": 0.03,
                "num_leaves": 7,
                "max_depth": 3,
                "min_data_in_leaf": 200,
                "max_bin": 63,
                "lambda_l2": 20,
                "seed": 20261001,
                "num_threads": 4,
                "deterministic": True,
                "force_col_wise": True,
                "verbosity": -1,
                "feature_fraction": 1,
                "bagging_fraction": 1,
                "bagging_freq": 0,
            },
            "training_min": {"rows": 2000, "dates": 126, "positive": 50, "negative": 50},
            "calibration_min": {"rows": 500, "dates": 40, "positive": 20, "negative": 20},
            "probability_clip": [1e-6, 1 - 1e-6],
            "logit_intercept_bounds": [-20, 20],
            "bisection_iterations": 100,
            "sample_weights": "signal_date_equal_weight",
            "regression_calibration": "weighted_mean_residual",
            "score_strict_min": 0,
            "max_model_strategy_versions": 3,
        },
        "execution": {
            "event_budget_cents": 1000000,
            "gap_bounds": [-0.02, 0.02],
            "entry_day_sell_allowed": False,
            "sellable_days": [2, 3, 4],
            "expiry_day": 4,
            "main_intraday_order": "stop_first",
            "sensitivity_intraday_order": "target_first",
            "cash_reuse": "next_session",
            "main_growth_lot": [100, 100],
            "star_lot": [200, 1],
            "commission_ppm": 300,
            "min_commission_cents": 500,
            "transfer_ppm": 10,
            "sell_stamp_ppm": 500,
            "impact_bp_scenarios": [10, 25],
            "fee_impact_ppm": 0,
        },
        "account": {
            "initial_cash_cents": 5000000,
            "max_positions": 2,
            "max_new_positions_per_day": 1,
            "max_single_investment_ratio": 0.25,
            "max_total_investment_ratio": 0.50,
            "max_planned_risk_ratio": 0.01,
            "permanent_drawdown_pause": 0.10,
            "force_end_liquidation": False,
        },
        "selection": {
            "required_annual_segments": 8,
            "positive_25bp_years_min": 5,
            "annual_return_medians_strict_min": 0,
            "annual_drawdown_max": 0.10,
            "ranking": [
                "annual_25bp_return_median_desc",
                "supplement_25bp_return_desc",
                "pooled_sellable_touch_rate_desc",
                "annual_max_drawdown_asc",
                "recipe_id_asc",
            ],
            "model_replace": "strictly_improved_25bp_median_and_non_decreased_touch_rate",
            "max_final_recipes": 1,
        },
        "matching": {
            "liquidity_bins": 5,
            "volatility_bins": 5,
            "max_controls": 10,
            "seed": 20261001,
            "exclude": "strategy_T_top5",
        },
        "bootstrap": {
            "generator": "PCG64",
            "seed": 20261001,
            "block_entry_dates": 5,
            "circular": False,
            "resamples": 2000,
            "quantiles": [0.025, 0.975],
            "quantile_method": "linear",
            "acceptance": "adverse_bound_lower_gt_zero",
        },
        "final_acceptance": {
            "each_cost_return_strict_min": 0,
            "each_cost_drawdown_max": 0.10,
            "resolved_trades_min": 50,
            "resolved_entry_dates_min": 40,
            "resolved_target_touches_min": 10,
            "sensitivity_must_not_reverse": True,
            "unknown_must_not_change_verdict": True,
        },
    }
