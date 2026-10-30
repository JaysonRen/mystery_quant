"""Frozen capital-growth V1 interfaces; no data access or tunable economics."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")
FEATURES = tuple(
    [
        "return_1d",
        "return_5d",
        "return_10d",
        "return_20d",
        "return_60d",
        "return_120d",
        "relative_return_20d",
        "relative_return_60d",
        "skip5_relative_20d",
        "skip5_relative_60d",
        "ma20_distance",
        "ma60_distance",
        "high120_distance",
        "atr20_ratio",
        "volatility_20d",
        "downside_volatility_20d",
        "drawdown_20d",
        "open_gap_1d",
        "intraday_return_1d",
        "close_location_1d",
        "log_median_amount_20d",
        "amount_ratio_20d",
        "turnover_rate",
        "turnover_rate_free",
        "volume_ratio",
        "illiquidity_20d",
        "log_circ_mv",
        "earnings_yield",
        "book_yield",
        "dividend_yield",
        "is_chinext",
        "is_star",
        "market_return_20d",
        "market_breadth_60d",
        "market_volatility_20d",
        "market_dispersion_20d",
        "board_relative_20d",
        "rsi_12",
        "macd_scaled",
        "turnover_acceleration_20d",
        "missing_turnover_context",
        "missing_circ_mv",
        "missing_earnings_yield",
        "missing_book_yield",
        "missing_dividend_yield",
        "missing_rsi",
        "missing_macd",
        "missing_board_context",
    ]
)
BINARY = ("is_chinext", "is_star", *FEATURES[40:])
CORE = (*FEATURES[:22], FEATURES[25], *FEATURES[30:36])
HORIZONS = (5, 10, 20)
ROUTES = ("trend", "ridge", "lgbm")
CANDIDATES = tuple(f"{route}_h{h}" for route in ROUTES for h in HORIZONS)
CAPITALS = (5_000_000, 10_000_000)  # 所有账户金额均以分保存。
SCENARIOS = ("base", "impact25", "impact50", "commission3", "close_only", "delay1")
SLIPPAGE = dict(zip(SCENARIOS, (1000, 2500, 5000, 1000, 1000, 1000), strict=True))
KEYS = ("signal_date", "ts_code")
SOURCE_FIELDS = {
    "raw.stock_daily": (
        "ts_code",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "amount",
    ),
    "raw.stock_adj_factor": ("ts_code", "trade_date", "adj_factor"),
    "raw.stock_daily_basic": (
        "ts_code",
        "trade_date",
        "turnover_rate",
        "turnover_rate_f",
        "volume_ratio",
        "circ_mv",
        "pe_ttm",
        "pb",
        "dv_ttm",
    ),
    "raw.stock_factor_pro": (
        "ts_code",
        "trade_date",
        "rsi_hfq_12",
        "macd_hfq",
        "close_hfq",
    ),
    "raw.stock_st": ("ts_code", "trade_date"),
    "raw.stock_suspend": ("ts_code", "trade_date", "suspend_type", "suspend_timing"),
    "raw.stock_limit": ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit"),
}


class GrowthError(ValueError):
    """An input, artifact or computation identity conflicts with the contract."""


def digest(value: Any) -> str:
    """Hash a finite canonical JSON identity."""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
    ).hexdigest()


def validate_id(value: str) -> str:
    """Reject unsafe output directory identifiers."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,95}", value):
        raise GrowthError("invalid capital-growth identifier")
    return value


def recipe_parts(value: str) -> tuple[str, int]:
    """Parse a frozen candidate or its liquidity control."""
    if value not in (*CANDIDATES, *(f"liquidity_h{h}" for h in HORIZONS)):
        raise GrowthError("unknown capital-growth recipe")
    route, horizon = value.split("_h")
    return route, int(horizon)


@dataclass(frozen=True)
class GrowthContract:
    """Versioned economics and interfaces, serialized before any research read."""

    contract_id: str = "capital_growth_v1"
    algorithm_revision: int = 1
    feature_revision: int = 1
    label_revision: int = 1
    execution_revision: int = 1
    features: tuple[str, ...] = FEATURES
    candidates: tuple[str, ...] = CANDIDATES
    scenarios: tuple[str, ...] = SCENARIOS
    capitals_cents: tuple[int, ...] = CAPITALS
    compare_start: str = "2020-01-01"
    compare_end: str = "2023-12-31"
    evaluate_start: str = "2024-01-01"
    cutoff: str = "2026-09-10"
    max_positions: int = 5
    max_new_positions: int = 2
    pause_drawdown: float = 0.15
    drawdown_budget: float = 0.20
    portfolio_risk: float = 0.04
    single_risk: float = 0.01
    single_notional: float = 0.25

    def payload(self) -> dict[str, Any]:
        """Return JSON-normalized values and their content hash."""
        result: dict[str, Any] = json.loads(json.dumps(asdict(self)))
        return {**result, "sha256": digest(result)}


@dataclass(frozen=True)
class GrowthPrediction:
    """Calibrated estimates known at one signal date."""

    signal_date: date
    ts_code: str
    recipe_id: str
    horizon: int
    expected_return: float | None
    q10_return: float | None
    calibration_count: int
    calibration_dates: int
    model_id: str


@dataclass(frozen=True)
class GrowthWindowEvent:
    """One observable endpoint; deliberately excludes full-day high/low and features."""

    session_date: date
    phase: Literal["open", "close"]
    ts_code: str
    quote_cents: int | None
    reference_cents: int | None
    up_limit_cents: int | None
    down_limit_cents: int | None
    suspension_status: str
    risk_status: str
    factor: Decimal | None
    evidence_status: str = "observed_proxy"


@dataclass
class GrowthPosition:
    """Proxy units and original entry facts; never a real sell quantity."""

    ts_code: str
    units: Decimal
    entry_quantity: int
    entry_factor: Decimal
    entry_price_cents: int
    entry_date: date
    entry_index: int
    stop_scaled: Decimal
    stop_distance: float
    horizon: int
    entry_cost_cents: int
    age: int = 1
    rank_misses: int = 0
    last_factor: Decimal | None = None
    last_close_cents: int | None = None
    risk_known: bool = True


@dataclass
class GrowthAccountState:
    """A continuous research account and the next safe resume boundary."""

    cash_cents: int
    initial_cents: int
    high_water_cents: int
    positions: dict[str, GrowthPosition] = field(default_factory=dict)
    exit_queue: dict[str, list[str]] = field(default_factory=dict)
    paused: bool = False
    path_unknown: bool = False
    risk_unknown: bool = False
    nav_gap: bool = False
    next_index: int = 0
    last_nav_cents: int | None = None
    last_exposure_cap: float = 0.95
    processed_fill_ids: list[str] = field(default_factory=list)
    unknown_reason: str | None = None


@dataclass(frozen=True)
class GrowthPlan:
    """Frozen overnight alternatives and budgets, with no future price input."""

    signal_date: date
    execution_date: date | None
    account_identity: str
    market_status: str
    drawdown: float | None
    exposure_cap: float
    cash_cents: int
    nav_cents: int | None
    risk_cents: int | None
    ranking_complete: bool
    buys: tuple[dict[str, Any], ...]
    exits: dict[str, list[str]]


@dataclass(frozen=True)
class GrowthDailyResult:
    """Publication dates, mode and limitations for one immutable daily run."""

    as_of: date
    target_session: date | None
    generated_at: datetime
    output_id: str
    market_data_status: str
    account_status: str
    model_status: str
    recommendation_mode: str
    quantity_status: str
    actual_count: int
    deadline_status: str
    reasons: tuple[str, ...]
