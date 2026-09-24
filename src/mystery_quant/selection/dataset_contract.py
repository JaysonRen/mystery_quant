"""Platform dataset columns, source-frame types, and exact price arithmetic."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Final

import pandas as pd

DATASET_CONTRACT_REVISION: Final[int] = 4
SIGNAL_KEY_COLUMNS: Final[tuple[str, ...]] = ("signal_date", "ts_code")
LABEL_COLUMNS: Final[tuple[str, ...]] = (
    "target_normalized_close_gain",
    "target_open_eligible",
    "target_close_sealed",
    "target_effective_limit_up",
    "target_one_price_limit_up",
    "target_relevance",
)
LABEL_GAIN: Final[tuple[int, ...]] = (0, 1, 3, 15)

FEATURE_COLUMNS: Final[tuple[str, ...]] = (
    "is_main_board",
    "is_chinext",
    "is_star_market",
    "return_1d",
    "open_gap_1d",
    "intraday_return_1d",
    "amplitude_1d",
    "close_location_1d",
    "candle_body_ratio_1d",
    "upper_shadow_ratio_1d",
    "lower_shadow_ratio_1d",
    "distance_to_up_limit_1d",
    "distance_to_down_limit_1d",
    "turnover_rate",
    "turnover_rate_free",
    "volume_ratio",
    "log_amount",
    "log_total_mv",
    "log_circ_mv",
    "turnover_rate_rank",
    "return_5d",
    "return_10d",
    "return_20d",
    "return_60d",
    "volatility_5d",
    "volatility_10d",
    "volatility_20d",
    "volatility_60d",
    "amplitude_mean_5d",
    "amplitude_mean_20d",
    "max_return_10d",
    "min_return_10d",
    "drawdown_20d",
    "up_day_ratio_10d",
    "is_close_sealed_1d",
    "is_touched_up_limit_1d",
    "is_one_price_limit_up_1d",
    "limit_up_count_5d",
    "limit_up_count_10d",
    "limit_up_count_20d",
    "limit_up_count_60d",
    "days_since_limit_up",
    "rsi_6",
    "rsi_12",
    "bias_5",
    "bias_10",
    "bias_20",
    "macd_dif_ratio",
    "macd_dea_ratio",
    "macd_hist_ratio",
    "market_return_1d",
    "market_return_5d",
    "market_return_20d",
    "market_up_ratio",
    "market_limit_up_ratio",
    "market_median_turnover",
    "board_return_1d",
    "board_return_5d",
    "board_return_20d",
    "board_up_ratio",
    "board_limit_up_ratio",
    "board_median_turnover",
    "has_factor_snapshot",
    "has_limit_price",
)
DATASET_FEATURE_COLUMNS: Final[tuple[str, ...]] = (*SIGNAL_KEY_COLUMNS, *FEATURE_COLUMNS)
HISTORY_COLUMNS: Final[tuple[str, ...]] = (*DATASET_FEATURE_COLUMNS, *LABEL_COLUMNS)
DAILY_DISPLAY_COLUMNS: Final[tuple[str, ...]] = ("close", "up_limit", "down_limit")
DAILY_COLUMNS: Final[tuple[str, ...]] = (
    *DATASET_FEATURE_COLUMNS,
    *DAILY_DISPLAY_COLUMNS,
)


@dataclass(frozen=True)
class DatasetSourceFrames:
    """Raw frames needed to construct signal-day features and the stock pool.

    Attributes:
        daily: Unadjusted daily bars.
        daily_basic: Daily liquidity and market-value fields.
        adj_factor: Daily adjustment factors.
        stock_limit: Supplier limit-price rows.
        stock_st: Daily ST rows.
        stock_basic: The registered stock-basic snapshot.
        factor_pro: Supplier technical-factor rows.
        stock_suspend: Daily suspension rows used by next-day labels.

    """

    daily: pd.DataFrame
    daily_basic: pd.DataFrame
    adj_factor: pd.DataFrame
    stock_limit: pd.DataFrame
    stock_st: pd.DataFrame
    stock_basic: pd.DataFrame
    factor_pro: pd.DataFrame
    stock_suspend: pd.DataFrame = field(default_factory=pd.DataFrame)


def price_to_cents(value: object) -> int | None:
    """Convert a supplier price to cents with decimal half-up rounding.

    Args:
        value: A scalar supplier price, including a string or numeric value.

    Returns:
        The rounded integer cents, or ``None`` for missing and non-finite input.

    """
    if value is None:
        return None
    try:
        decimal_value = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not decimal_value.is_finite():
        return None
    try:
        cents = (decimal_value * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, OverflowError):
        return None
    return int(cents)


def prices_to_cents(values: pd.Series) -> pd.Series:
    """Convert a price series to nullable cents without repeated Decimal work.

    Args:
        values: Supplier price values.

    Returns:
        A nullable integer series aligned to ``values``.

    """
    # Raw DuckDB prices are already numeric; normalizing every row to a pandas
    # StringArray creates a large temporary allocation on historical batches.
    unique_values = pd.unique(values.dropna())
    converted = {value: price_to_cents(value) for value in unique_values}
    return values.map(converted).astype("Int64")
