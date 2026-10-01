"""Independent frozen input and research contract for surge peer v2."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from mystery_quant.data.schemas import get_table_schema
from mystery_quant.selection.surge_v2_spec import RESEARCH_SPECIFICATION

SOURCE_FIELDS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "raw.stock_daily",
        (
            "ts_code",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "pct_chg",
            "amount",
            "vol",
        ),
    ),
    ("raw.stock_adj_factor", ("ts_code", "trade_date", "adj_factor")),
    ("raw.stock_daily_basic", ("ts_code", "trade_date", "turnover_rate", "circ_mv")),
    ("raw.stock_limit", ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit")),
    ("raw.stock_st", ("ts_code", "trade_date", "type", "type_name")),
    ("raw.stock_suspend", ("ts_code", "trade_date", "suspend_type", "suspend_timing")),
    ("raw.stock_basic", ("ts_code", "snapshot_date", "name")),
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
        return {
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
