"""Frozen first low-volatility hypothesis; no parameter search."""

from datetime import date
from typing import Any

YEARS = (2018, 2020, 2022, 2024)
CUTOFF = date(2026, 9, 10)
COSTS = (10, 25)
VARIANTS = ("low_vol", "liquidity")


def frozen_contract() -> dict[str, Any]:
    """Keep economic rules distinct from resource controls and report wording."""
    return {
        "version": "low_vol_v1",
        "years": list(YEARS),
        "cutoff": CUTOFF.isoformat(),
        "history_seen_before": True,
        "research_basis": "adjusted_price_proxy",
        "signal": "last_repository_market_date_of_month",
        "universe": "historical_daily_00xxxx.SZ_60xxxx.SH",
        "close_min_yuan": 3,
        "amount_window": 20,
        "amount_min_observations": 15,
        "amount_median_min_yuan": 50_000_000,
        "return_window": 126,
        "return_min_observations": 100,
        "ddof": 1,
        "valid_return": (
            "adjacent_market_dates_positive_prices_factors_and_current_amount_no_known_suspension"
        ),
        "top_n": 20,
        "tie_break": "code_ascending",
        "batch_cash_yuan": 100_000,
        "slot_cash_yuan": 5000,
        "lot": 100,
        "limit_ratio": "1.01_floor_cents",
        "quantity": "maximum_lot_including_T_known_buy_fees_at_frozen_limit",
        "entry": "T+1_open",
        "exit": "T+21_open_retry_to_cutoff",
        "cost_bp": list(COSTS),
        "variants": list(VARIANTS),
        "cash_return": 0,
        "bootstrap": {
            "block_months": 3,
            "samples": 2000,
            "seed": 20261022,
            "scope": "moving_blocks_within_each_year_keep_missing_month_positions",
        },
        "decision": "10bp_net_event_mean_and_equal_month_paired_excess_positive",
        "no_parameter_search": True,
    }
