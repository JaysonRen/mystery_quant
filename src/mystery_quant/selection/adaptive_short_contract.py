"""Frozen inputs and evidence identity for the independent adaptive-short probe."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any

from mystery_quant.strategies.adaptive_short import INITIAL_CENTS as INITIAL_CENTS

YEARS = (2018, 2020, 2022, 2024)
CUTOFF = date(2026, 9, 10)

COSTS = (10, 25)
VARIANTS = ("strategy", "liquidity", "ungated")
SOURCE_FIELDS = {
    "raw.stock_daily": (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "pct_chg",
        "amount",
    ),
    "raw.stock_adj_factor": ("ts_code", "trade_date", "adj_factor"),
    "raw.stock_limit": ("ts_code", "trade_date", "up_limit", "down_limit"),
    "raw.stock_st": ("ts_code", "trade_date", "type"),
    "raw.stock_suspend": ("ts_code", "trade_date", "suspend_type", "suspend_timing"),
}


class AdaptiveIdentityError(ValueError):
    """A frozen input or completed artifact conflicts with this invocation."""


def digest(value: Any) -> str:
    """Hash finite canonical JSON without exposing configuration secrets."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def validate_id(value: str) -> None:
    """Reject path traversal before creating files or opening the database."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value):
        raise AdaptiveIdentityError("invalid adaptive-short research id")


def frozen_contract() -> dict[str, Any]:
    """Freeze V2 computation rules without documentation or announcement gates."""
    return {
        "contract_id": "adaptive_short_v2",
        "revision": 1,
        "years": YEARS,
        "cutoff": CUTOFF.isoformat(),
        "initial_cash_cents": INITIAL_CENTS,
        "cost_bp": COSTS,
        "variants": VARIANTS,
        "history_seen_before": True,
        "execution_evidence": "daily_open_proxy",
        "recommendation_ready": False,
        "parameters": {
            "price_min_yuan": 3,
            "amount_median20_min_yuan": 50_000_000,
            "history_sessions": 61,
            "top_n": 10,
            "max_intents_per_date": 2,
            "single_nav_ratio": "0.20",
            "planned_risk_ratio": "0.005",
            "state_caps": {"strong": "0.80", "neutral": "0.40", "weak": "0"},
            "stop": "clip(2*simple_ATR20/close,0.02,0.06)",
            "buy_limit_ratio": "1.01",
            "exit": "close_decision_next_open;D4_close_to_D5_open;T+1",
            "candidate": "e3<0;e20_prev>=0;e3_ascending;code_ascending",
            "fee_policy": "300ppm_min500c;transfer20_to10_20220429;stamp1000_to500_20230828",
            "factor_policy": "adjusted_price_proxy",
            "market": {
                "proxy": "compound_daily_mainboard_median_pct_chg",
                "sma_sessions": 20,
                "breadth_sessions": 5,
                "strong_breadth_min": "0.55",
                "weak_breadth_max": "0.45",
                "proxy_equal_sma": "neutral",
                "ungated_cap": "0.80",
            },
            "holding": {
                "entry_age": "D1",
                "planned_last_exit": "D5_open",
                "pending_exit_sticky": True,
                "event_states": [
                    "entry_unknown",
                    "label_unknown",
                    "path_unknown",
                    "exit_unknown",
                    "proxy_computable",
                    "exit_blocked",
                    "right_censored",
                    "not_bought",
                ],
                "stop_basis": "close_t*factor_t/factor_entry",
            },
            "diagnostic_batch": "independent_initial_cash_per_signal_date_no_shared_account",
            "continue_condition": ["base_proxy_mean>0", "paired_date_excess>0"],
            "statistics": {"block_days": 20, "resamples": 2000, "seed": 20261013},
            "sample_reference": {
                "computable_events": 100,
                "entry_dates": 30,
                "software_gate": False,
            },
        },
        "source_fields": SOURCE_FIELDS,
    }
