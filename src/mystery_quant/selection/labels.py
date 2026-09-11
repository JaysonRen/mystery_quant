"""Next-session labels for the platform dataset."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from itertools import pairwise

import numpy as np
import pandas as pd

from mystery_quant.selection.dataset_contract import (
    LABEL_COLUMNS,
    SIGNAL_KEY_COLUMNS,
    prices_to_cents,
)


def attach_next_day_labels(
    signal_rows: pd.DataFrame,
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_suspend: pd.DataFrame,
    trading_dates: Sequence[date],
) -> pd.DataFrame:
    """Attach nullable labels from the next SSE trading day.

    Args:
        signal_rows: Signal keys with ``signal_date`` and ``ts_code`` columns.
        daily: Daily bars that include possible next-session observations.
        stock_limit: Limit-price rows that include possible next-session observations.
        stock_suspend: Suspension rows; a matching row means suspended.
        trading_dates: Ordered or unordered SSE trading dates.

    Returns:
        Signal keys followed by the registered nullable label columns.

    """
    if not set(SIGNAL_KEY_COLUMNS).issubset(signal_rows.columns):
        return _empty_labeled()

    signals = signal_rows.loc[:, list(SIGNAL_KEY_COLUMNS)].copy()
    signals["ts_code"] = signals["ts_code"].astype("string").str.strip()
    signals["signal_date"] = pd.to_datetime(signals["signal_date"], errors="coerce").dt.date
    signals = signals.dropna(subset=list(SIGNAL_KEY_COLUMNS)).drop_duplicates()
    if signals.empty:
        return _empty_labeled()

    calendar = sorted(set(trading_dates))
    next_dates = dict(pairwise(calendar))
    signals["_label_date"] = signals["signal_date"].map(next_dates)

    labelled = signals.merge(
        _prepare_daily(daily),
        on=["ts_code", "_label_date"],
        how="left",
        validate="one_to_one",
    ).merge(
        _prepare_limit(stock_limit),
        on=["ts_code", "_label_date"],
        how="left",
        validate="one_to_one",
    )
    suspension = _prepare_suspend(stock_suspend)
    if not suspension.empty:
        labelled = labelled.merge(
            suspension,
            on=["ts_code", "_label_date"],
            how="left",
            validate="one_to_one",
        )
    else:
        labelled["_is_suspended"] = False

    return _calculate_labels(labelled)


def _prepare_daily(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ("ts_code", "trade_date", "open", "high", "low", "close", "pre_close", "vol")
    if not set(columns).issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "_label_date", *columns[2:]])
    result = frame.loc[:, list(columns)].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["_label_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    return result.dropna(subset=["ts_code", "_label_date"]).drop_duplicates(
        ["ts_code", "_label_date"]
    )


def _prepare_limit(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ("ts_code", "trade_date", "up_limit")
    if not set(columns).issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "_label_date", "up_limit"])
    result = frame.loc[:, list(columns)].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["_label_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    return result.dropna(subset=["ts_code", "_label_date"]).drop_duplicates(
        ["ts_code", "_label_date"]
    )


def _prepare_suspend(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ("ts_code", "trade_date")
    if not set(columns).issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "_label_date", "_is_suspended"])
    result = frame.loc[:, list(columns)].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["_label_date"] = pd.to_datetime(result.pop("trade_date"), errors="coerce").dt.date
    return (
        result.dropna(subset=["ts_code", "_label_date"])
        .drop_duplicates()
        .assign(_is_suspended=True)
    )


def _calculate_labels(frame: pd.DataFrame) -> pd.DataFrame:
    index = frame.index
    price_cents = {
        name: prices_to_cents(frame[name])
        for name in ("open", "high", "low", "close", "pre_close", "up_limit")
    }
    prices = {
        name: pd.to_numeric(frame[name], errors="coerce").replace([np.inf, -np.inf], np.nan)
        for name in ("open", "high", "low", "close", "pre_close", "up_limit")
    }
    positive = {name: values.gt(0) for name, values in prices.items()}
    volume = pd.to_numeric(frame["vol"], errors="coerce").replace([np.inf, -np.inf], np.nan)

    complete_open = (
        positive["open"]
        & positive["high"]
        & positive["low"]
        & positive["close"]
        & positive["pre_close"]
        & positive["up_limit"]
        & volume.notna()
    )
    complete_close = positive["close"] & positive["pre_close"] & positive["up_limit"]

    normalized_gain = pd.Series(pd.NA, index=index, dtype="Float64")
    denominator = (prices["up_limit"] / prices["pre_close"] - 1).replace([np.inf, -np.inf], np.nan)
    numerator = (prices["close"] / prices["pre_close"] - 1).replace([np.inf, -np.inf], np.nan)
    valid_gain = complete_close & denominator.gt(0)
    normalized_gain.loc[valid_gain] = (
        (numerator[valid_gain] / denominator[valid_gain])
        .replace([np.inf, -np.inf], np.nan)
        .astype("Float64")
    )

    open_eligible = pd.Series(pd.NA, index=index, dtype="boolean")
    open_eligible.loc[complete_open] = (
        frame.loc[complete_open, "_is_suspended"].fillna(False).eq(False)
        & volume.loc[complete_open].gt(0)
        & (
            price_cents["open"].loc[complete_open] * 100
            <= price_cents["pre_close"].loc[complete_open] * 103
        )
    )

    close_sealed = pd.Series(pd.NA, index=index, dtype="boolean")
    close_sealed.loc[complete_close] = (
        price_cents["close"].loc[complete_close] == price_cents["up_limit"].loc[complete_close]
    )

    complete_one_price = (
        positive["open"]
        & positive["high"]
        & positive["low"]
        & positive["close"]
        & positive["up_limit"]
    )
    one_price_limit_up = pd.Series(pd.NA, index=index, dtype="boolean")
    one_price_limit_up.loc[complete_one_price] = (
        (
            price_cents["open"].loc[complete_one_price]
            == price_cents["up_limit"].loc[complete_one_price]
        )
        & (
            price_cents["high"].loc[complete_one_price]
            == price_cents["up_limit"].loc[complete_one_price]
        )
        & (
            price_cents["low"].loc[complete_one_price]
            == price_cents["up_limit"].loc[complete_one_price]
        )
        & (
            price_cents["close"].loc[complete_one_price]
            == price_cents["up_limit"].loc[complete_one_price]
        )
    )

    effective_limit_up = _combine_boolean(open_eligible, close_sealed)
    relevance = _build_relevance(normalized_gain, open_eligible, effective_limit_up)

    result = pd.DataFrame(index=index)
    result["signal_date"] = frame["signal_date"]
    result["ts_code"] = frame["ts_code"]
    result["target_normalized_close_gain"] = normalized_gain
    result["target_open_eligible"] = open_eligible
    result["target_close_sealed"] = close_sealed
    result["target_effective_limit_up"] = effective_limit_up
    result["target_one_price_limit_up"] = one_price_limit_up
    result["target_relevance"] = relevance
    return (
        result.loc[:, [*SIGNAL_KEY_COLUMNS, *LABEL_COLUMNS]]
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def _combine_boolean(left: pd.Series, right: pd.Series) -> pd.Series:
    result = pd.Series(pd.NA, index=left.index, dtype="boolean")
    known = left.notna() & right.notna()
    result.loc[known] = left.loc[known] & right.loc[known]
    return result


def _build_relevance(
    normalized_gain: pd.Series,
    open_eligible: pd.Series,
    effective_limit_up: pd.Series,
) -> pd.Series:
    result = pd.Series(pd.NA, index=normalized_gain.index, dtype="Int64")
    known = normalized_gain.notna() & open_eligible.notna() & effective_limit_up.notna()
    result.loc[known & effective_limit_up.fillna(False)] = 3
    result.loc[
        known
        & ~effective_limit_up.fillna(False)
        & open_eligible.fillna(False)
        & (normalized_gain >= 0.8)
    ] = 2
    result.loc[known & open_eligible.fillna(False) & (normalized_gain >= 0.5) & result.isna()] = 1
    result.loc[known & result.isna()] = 0
    return result


def _empty_labeled() -> pd.DataFrame:
    result = pd.DataFrame(columns=[*SIGNAL_KEY_COLUMNS, *LABEL_COLUMNS])
    result["target_normalized_close_gain"] = pd.Series(dtype="Float64")
    result["target_open_eligible"] = pd.Series(dtype="boolean")
    result["target_close_sealed"] = pd.Series(dtype="boolean")
    result["target_effective_limit_up"] = pd.Series(dtype="boolean")
    result["target_one_price_limit_up"] = pd.Series(dtype="boolean")
    result["target_relevance"] = pd.Series(dtype="Int64")
    return result.loc[:, [*SIGNAL_KEY_COLUMNS, *LABEL_COLUMNS]]
