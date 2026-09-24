"""Point-in-time eligibility for the ``short_swing_v1`` universe."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from itertools import pairwise
from typing import Final, cast

import numpy as np
import pandas as pd

from mystery_quant.data.stock_universe import TARGET_STOCK_CODE_PATTERN
from mystery_quant.selection.dataset_contract import prices_to_cents

SWING_UNIVERSE_COLUMNS: Final[tuple[str, ...]] = (
    "signal_date",
    "ts_code",
    "eligibility_status",
    "eligibility_reason",
    "reference_close_cents",
    "reference_up_limit_cents",
    "reference_down_limit_cents",
    "observed_history_count",
    "source_quality_flags",
)

_SUCCESSFUL_OBSERVATION_STATUSES: Final[frozenset[str]] = frozenset(
    {"rows_observed", "empty_confirmed"}
)
# The longest required feature window is MA20(T-5), which reaches T-24.
_WINDOW_SESSIONS: Final[int] = 25


def build_swing_universe(
    daily: pd.DataFrame,
    adj_factor: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_st: pd.DataFrame,
    calendar: Sequence[date],
    *,
    daily_basic: pd.DataFrame | None = None,
    stock_st_observations: pd.DataFrame | None = None,
    observations: pd.DataFrame | None = None,
    minimum_price_cents: int = 300,
    minimum_observed_bars: int = 120,
    median_amount_20_yuan: int = 50_000_000,
    signal_amount_yuan: int = 20_000_000,
    distance_to_upper_min: float = 0.02,
    history_prefix: Mapping[str, int] | None = None,
) -> pd.DataFrame:
    """Build all signal-day eligibility records in stable key order.

    Args:
        daily: Raw daily bars.  Rows with malformed prices remain in the result
            with an exclusion reason.
        adj_factor: Daily adjustment factors used to verify the required price
            window.
        stock_limit: Actual daily upper and lower limits.
        stock_st: Historical ST/risk rows.
        calendar: Strictly increasing market-session dates.
        daily_basic: Optional raw liquidity rows.  ``amount`` is read from
            ``daily`` because it is already a required daily field.
        stock_st_observations: Latest partition observations for ``stock_st``.
            A missing observation is deliberately treated as unknown.
        observations: Alias for ``stock_st_observations``.

    Returns:
        One row per valid raw daily key, including ineligible and unknown rows.
        The returned schema is suitable for joining into ``features.csv``.

    Raises:
        ValueError: If the calendar or threshold values are invalid.
    """
    sessions = _validate_calendar(calendar)
    _validate_thresholds(
        minimum_price_cents,
        minimum_observed_bars,
        median_amount_20_yuan,
        signal_amount_yuan,
        distance_to_upper_min,
    )
    if stock_st_observations is None:
        stock_st_observations = observations

    base = _prepare_daily(daily, sessions)
    if base.empty:
        return _empty_universe()

    limits = _prepare_limits(stock_limit, daily)
    factors = _prepare_factor(adj_factor)
    base = base.merge(limits, on=["ts_code", "signal_date"], how="left", validate="one_to_one")
    base["pre_close"] = base["limit_pre_close"].combine_first(base["pre_close"])
    base = base.drop(columns=["limit_pre_close"])
    base = base.merge(factors, on=["ts_code", "signal_date"], how="left", validate="one_to_one")

    # A complete calendar grid prevents a suspended stock from turning 20 market
    # sessions into 20 arbitrary rows from that stock.
    grid = _calendar_grid(base, sessions)
    grid = grid.merge(
        base[
            [
                "ts_code",
                "signal_date",
                "open",
                "high",
                "low",
                "close",
                "amount",
                "adj_factor",
            ]
        ],
        on=["ts_code", "signal_date"],
        how="left",
        validate="one_to_one",
    )
    grid["_valid_bar"] = _valid_ohlc(grid)
    grid["_valid_adjusted_bar"] = grid["_valid_bar"] & _positive(grid["adj_factor"])
    grid["_amount_yuan"] = _positive_numeric(grid["amount"]) * 1000.0
    grid["_median_amount20"] = _group_rolling(grid, "_amount_yuan", 20, "median")
    cumulative_history = grid.groupby("ts_code", sort=False)["_valid_bar"].cumsum()
    if history_prefix:
        prefix = grid["ts_code"].map(history_prefix).fillna(0).astype("int64")
        grid["_history_count"] = prefix + cumulative_history
    else:
        grid["_history_count"] = cumulative_history
    grid["_window_complete"] = (
        _group_rolling(grid, "_valid_adjusted_bar", _WINDOW_SESSIONS, "sum") == _WINDOW_SESSIONS
    )

    current = base.merge(
        grid[
            [
                "ts_code",
                "signal_date",
                "_median_amount20",
                "_history_count",
                "_window_complete",
            ]
        ],
        on=["ts_code", "signal_date"],
        how="left",
        validate="one_to_one",
    )
    current["reference_close_cents"] = prices_to_cents(current["close"])
    current["reference_up_limit_cents"] = prices_to_cents(current["up_limit"])
    current["reference_down_limit_cents"] = prices_to_cents(current["down_limit"])
    current["pre_close_cents"] = prices_to_cents(current["pre_close"])

    st_state = _risk_states(
        current[["ts_code", "signal_date"]],
        stock_st,
        stock_st_observations,
    )
    current["_risk_present"] = st_state["present"].to_numpy()
    current["_risk_known"] = st_state["known"].to_numpy()
    current["_normal_limit_regime"] = _normal_limit_regime(current)
    current["_distance_from_upper"] = _distance_from_upper(current)

    status = pd.Series("ineligible", index=current.index, dtype="string")
    reason = pd.Series("invalid_required_price", index=current.index, dtype="string")

    valid_code = current["ts_code"].str.fullmatch(TARGET_STOCK_CODE_PATTERN, na=False)
    main_board = valid_code & current["ts_code"].str.startswith(("00", "60"), na=False)
    status.loc[~main_board] = "ineligible"
    reason.loc[~main_board] = "unsupported_board"

    valid_required = _valid_ohlc(current) & _positive(current["adj_factor"])
    valid_required &= _valid_limit_prices(current)
    valid_required &= current["reference_close_cents"].ge(minimum_price_cents).fillna(False)
    mask = main_board & ~valid_required
    reason.loc[mask] = "invalid_required_price"

    risk_present = current["_risk_present"].fillna(False)
    risk_unknown = main_board & valid_required & ~current["_risk_known"].fillna(False)
    mask = main_board & valid_required & risk_present
    reason.loc[mask] = "risk_status_present"
    status.loc[risk_unknown] = "unknown"
    reason.loc[risk_unknown] = "risk_status_unknown"

    usable = main_board & valid_required & ~risk_present & current["_risk_known"].fillna(False)
    mask = usable & ~current["_normal_limit_regime"].fillna(False)
    reason.loc[mask] = "unsupported_limit_regime"

    history_short = current["_history_count"].lt(minimum_observed_bars).fillna(True)
    mask = usable & current["_normal_limit_regime"].fillna(False) & history_short
    reason.loc[mask] = "insufficient_observed_history"

    window_missing = ~current["_window_complete"].fillna(False)
    mask = usable & current["_normal_limit_regime"].fillna(False) & ~history_short & window_missing
    reason.loc[mask] = "incomplete_required_window"

    liquidity_missing = current["_median_amount20"].isna()
    liquidity_low = current["_median_amount20"].lt(median_amount_20_yuan).fillna(False)
    signal_amount = _positive_numeric(current["amount"]) * 1000.0
    signal_low = signal_amount.lt(signal_amount_yuan).fillna(True)
    mask = (
        usable
        & current["_normal_limit_regime"].fillna(False)
        & ~history_short
        & ~window_missing
        & (liquidity_missing | liquidity_low | signal_low)
    )
    reason.loc[mask] = "insufficient_liquidity"

    too_close = _too_close_to_upper(current, distance_to_upper_min)
    mask = (
        usable
        & current["_normal_limit_regime"].fillna(False)
        & ~history_short
        & ~window_missing
        & ~(liquidity_missing | liquidity_low | signal_low)
        & too_close
    )
    reason.loc[mask] = "too_close_to_upper_limit"

    eligible = (
        usable
        & current["_normal_limit_regime"].fillna(False)
        & ~history_short
        & ~window_missing
        & ~(liquidity_missing | liquidity_low | signal_low)
        & ~too_close
    )
    status.loc[eligible] = "eligible"
    reason.loc[eligible] = "eligible"

    current["eligibility_status"] = status
    current["eligibility_reason"] = reason
    current["observed_history_count"] = current["_history_count"].fillna(0).astype("int64")
    current["source_quality_flags"] = _quality_flags(current)
    result = current.loc[:, ["signal_date", "ts_code"]].copy()
    result = pd.concat(
        [
            result,
            current.loc[
                :,
                [
                    "eligibility_status",
                    "eligibility_reason",
                    "reference_close_cents",
                    "reference_up_limit_cents",
                    "reference_down_limit_cents",
                    "observed_history_count",
                    "source_quality_flags",
                ],
            ],
        ],
        axis=1,
    )
    return (
        result.reindex(columns=list(SWING_UNIVERSE_COLUMNS))
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def _prepare_daily(frame: pd.DataFrame, calendar: tuple[date, ...]) -> pd.DataFrame:
    required = {"ts_code", "trade_date"}
    if not required.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date"])
    columns = ["ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "amount"]
    result = frame.reindex(columns=[column for column in columns if column in frame.columns]).copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    result = result.loc[result["signal_date"].isin(calendar) & result["ts_code"].notna()].copy()
    for column in ("open", "high", "low", "close", "pre_close", "amount"):
        if column not in result.columns:
            result[column] = np.nan
        result[column] = pd.to_numeric(result[column], errors="coerce").replace(
            [np.inf, -np.inf], np.nan
        )
    return result.drop_duplicates(["ts_code", "signal_date"]).reset_index(drop=True)


def _prepare_limits(frame: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    columns = ("ts_code", "trade_date", "pre_close", "up_limit", "down_limit")
    if not {"ts_code", "trade_date"}.issubset(frame.columns):
        result = pd.DataFrame(
            columns=["ts_code", "signal_date", "limit_pre_close", "up_limit", "down_limit"]
        )
    else:
        result = frame.reindex(
            columns=[column for column in columns if column in frame.columns]
        ).copy()
        result["ts_code"] = result["ts_code"].astype("string").str.strip()
        result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
        result = result.rename(columns={"pre_close": "limit_pre_close"})
        for column in ("limit_pre_close", "up_limit", "down_limit"):
            if column not in result.columns:
                result[column] = np.nan
            result[column] = pd.to_numeric(result[column], errors="coerce").replace(
                [np.inf, -np.inf], np.nan
            )
        result = result.drop_duplicates(["ts_code", "signal_date"])
    if {"ts_code", "trade_date", "pre_close"}.issubset(daily.columns):
        fallback = daily.loc[:, ["ts_code", "trade_date", "pre_close"]].copy()
        fallback["ts_code"] = fallback["ts_code"].astype("string").str.strip()
        fallback["signal_date"] = pd.to_datetime(
            fallback.pop("trade_date"), errors="coerce"
        ).dt.date
        fallback = fallback.rename(columns={"pre_close": "daily_pre_close"})
        fallback["daily_pre_close"] = pd.to_numeric(fallback["daily_pre_close"], errors="coerce")
        fallback = fallback.drop_duplicates(["ts_code", "signal_date"])
        result = result.merge(fallback, on=["ts_code", "signal_date"], how="outer")
        result["limit_pre_close"] = result["limit_pre_close"].combine_first(
            result.pop("daily_pre_close")
        )
    return result.reindex(
        columns=["ts_code", "signal_date", "limit_pre_close", "up_limit", "down_limit"]
    )


def _prepare_factor(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"ts_code", "trade_date", "adj_factor"}.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date", "adj_factor"])
    result = frame.loc[:, ["ts_code", "trade_date", "adj_factor"]].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["signal_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    result["adj_factor"] = pd.to_numeric(result["adj_factor"], errors="coerce").replace(
        [np.inf, -np.inf], np.nan
    )
    return result.drop_duplicates(["ts_code", "signal_date"])


def _calendar_grid(base: pd.DataFrame, calendar: tuple[date, ...]) -> pd.DataFrame:
    codes = base["ts_code"].dropna().drop_duplicates().tolist()
    return pd.MultiIndex.from_product([codes, calendar], names=["ts_code", "signal_date"]).to_frame(
        index=False
    )


def _risk_states(
    keys: pd.DataFrame,
    events: pd.DataFrame,
    observations: pd.DataFrame | None,
) -> pd.DataFrame:
    result = pd.DataFrame(index=keys.index)
    result["present"] = False
    result["known"] = False
    if observations is not None and not observations.empty:
        evidence = _latest_observations(observations)
        successful = evidence.loc[
            evidence["observation_status"].isin(_SUCCESSFUL_OBSERVATION_STATUSES),
            "partition_date",
        ]
        known_dates = set(pd.to_datetime(successful, errors="coerce").dt.date.dropna())
        result.loc[keys["signal_date"].isin(known_dates), "known"] = True
    if events.empty or not {"ts_code", "trade_date"}.issubset(events.columns):
        return result
    event_keys = events.loc[:, ["ts_code", "trade_date"]].copy()
    event_keys["ts_code"] = event_keys["ts_code"].astype("string").str.strip()
    event_keys["signal_date"] = pd.to_datetime(
        event_keys.pop("trade_date"), errors="coerce"
    ).dt.date
    event_keys = event_keys.dropna(subset=["ts_code", "signal_date"]).drop_duplicates()
    present = keys.merge(
        event_keys.assign(_present=True),
        on=["ts_code", "signal_date"],
        how="left",
        validate="one_to_one",
    )["_present"].fillna(False)
    result["present"] = present.to_numpy(dtype=bool)
    result.loc[result["present"], "known"] = True
    return result


def _latest_observations(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"partition_date", "observation_status"}.issubset(frame.columns):
        return pd.DataFrame(columns=["partition_date", "observation_status"])
    result = frame.loc[
        :,
        [
            "partition_date",
            "observation_status",
            *(["observed_at"] if "observed_at" in frame.columns else []),
            *(["run_id"] if "run_id" in frame.columns else []),
        ],
    ].copy()
    result["partition_date"] = pd.to_datetime(result["partition_date"], errors="coerce").dt.date
    if "observed_at" in result.columns:
        result["observed_at"] = pd.to_datetime(result["observed_at"], errors="coerce")
    sort_columns = ["partition_date"]
    ascending = [True]
    for column in ("observed_at", "run_id"):
        if column in result.columns:
            sort_columns.append(column)
            ascending.append(True)
    return (
        result.dropna(subset=["partition_date"])
        .sort_values(
            sort_columns,
            ascending=ascending,
            na_position="first",
            kind="mergesort",
        )
        .drop_duplicates("partition_date", keep="last")
    )


def _normal_limit_regime(frame: pd.DataFrame) -> pd.Series:
    pre = frame["pre_close_cents"]
    up = frame["reference_up_limit_cents"]
    down = frame["reference_down_limit_cents"]
    valid = pre.notna() & up.notna() & down.notna()
    expected_up = (pre * 110 + 50) // 100
    expected_down = (pre * 90 + 50) // 100
    result = pd.Series(False, index=frame.index, dtype="boolean")
    result.loc[valid] = (up.loc[valid] - expected_up.loc[valid]).abs().le(1) & (
        down.loc[valid] - expected_down.loc[valid]
    ).abs().le(1)
    return result


def _distance_from_upper(frame: pd.DataFrame) -> pd.Series:
    close = frame["reference_close_cents"]
    up = frame["reference_up_limit_cents"]
    valid = close.gt(0) & up.gt(0)
    result = pd.Series(np.nan, index=frame.index, dtype="float64")
    result.loc[valid] = (up.loc[valid] - close.loc[valid]) / close.loc[valid]
    return result


def _too_close_to_upper(frame: pd.DataFrame, threshold: float) -> pd.Series:
    """Compare the default two-percent boundary with integer cents exactly."""
    close = frame["reference_close_cents"]
    up = frame["reference_up_limit_cents"]
    valid = close.gt(0) & up.gt(0)
    result = pd.Series(True, index=frame.index, dtype="boolean")
    if threshold == 0.02:
        result.loc[valid] = (up.loc[valid] - close.loc[valid]) * 100 < close.loc[valid] * 2
    else:
        result.loc[valid] = ((up.loc[valid] - close.loc[valid]) / close.loc[valid]) < threshold
    return result


def _valid_limit_prices(frame: pd.DataFrame) -> pd.Series:
    pre = frame["pre_close_cents"]
    up = frame["reference_up_limit_cents"]
    down = frame["reference_down_limit_cents"]
    return (pre.gt(0) & up.gt(pre) & down.gt(0) & down.lt(pre)).fillna(False)


def _valid_ohlc(frame: pd.DataFrame) -> pd.Series:
    values = frame.reindex(columns=["open", "high", "low", "close"]).apply(
        pd.to_numeric, errors="coerce"
    )
    finite = np.isfinite(values.to_numpy(dtype="float64", na_value=np.nan)).all(axis=1)
    positive = values.gt(0).all(axis=1)
    shape = values["low"].le(values[["open", "close"]].min(axis=1)) & values["high"].ge(
        values[["open", "close"]].max(axis=1)
    )
    return cast(pd.Series, pd.Series(finite, index=frame.index) & positive & shape)


def _positive(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce")
    return cast(pd.Series, values.gt(0) & np.isfinite(values))


def _positive_numeric(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").replace([np.inf, -np.inf], np.nan)
    return values.where(values.gt(0))


def _group_rolling(frame: pd.DataFrame, column: str, window: int, reducer: str) -> pd.Series:
    return frame.groupby("ts_code", sort=False)[column].transform(
        lambda values: values.rolling(window, min_periods=window).aggregate(reducer)
    )


def _quality_flags(frame: pd.DataFrame) -> pd.Series:
    values = pd.Series("", index=frame.index, dtype="string")
    values.loc[~frame["_risk_known"].fillna(False)] = "stock_st_observation_unknown"
    return values


def _validate_calendar(calendar: Sequence[date]) -> tuple[date, ...]:
    sessions = tuple(calendar)
    if any(not isinstance(value, date) for value in sessions):
        raise ValueError("calendar must contain dates")
    if any(left >= right for left, right in pairwise(sessions)):
        raise ValueError("calendar must be strictly increasing")
    return sessions


def _validate_thresholds(
    minimum_price_cents: int,
    minimum_observed_bars: int,
    median_amount_20_yuan: int,
    signal_amount_yuan: int,
    distance_to_upper_min: float,
) -> None:
    if any(
        type(value) is not int or value < 0
        for value in (
            minimum_price_cents,
            minimum_observed_bars,
            median_amount_20_yuan,
            signal_amount_yuan,
        )
    ):
        raise ValueError("universe integer thresholds must be non-negative integers")
    if not np.isfinite(distance_to_upper_min) or not 0 <= distance_to_upper_min <= 1:
        raise ValueError("distance_to_upper_min must be in [0, 1]")


def _empty_universe() -> pd.DataFrame:
    return pd.DataFrame(columns=list(SWING_UNIVERSE_COLUMNS))


__all__ = ["SWING_UNIVERSE_COLUMNS", "build_swing_universe"]
