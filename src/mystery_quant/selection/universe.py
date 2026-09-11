"""Signal-day stock-pool selection for the platform dataset."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import numpy as np
import pandas as pd

from mystery_quant.data.stock_universe import TARGET_STOCK_CODE_PATTERN
from mystery_quant.selection.dataset_contract import SIGNAL_KEY_COLUMNS, prices_to_cents

_LIMIT_PRICE_COLUMNS = ("pre_close", "up_limit", "down_limit")


def select_eligible_signals(
    daily: pd.DataFrame,
    stock_limit: pd.DataFrame,
    stock_st: pd.DataFrame,
    stock_basic: pd.DataFrame,
    trading_dates: Sequence[date],
) -> pd.DataFrame:
    """Return eligible ``(signal_date, ts_code)`` rows in stable order.

    Args:
        daily: Raw daily bars used as the signal-date universe.
        stock_limit: Raw supplier limit-price rows for signal dates.
        stock_st: Daily ST rows; any matching row excludes that signal.
        stock_basic: The registered snapshot, used only for ``list_date``.
        trading_dates: Ordered or unordered SSE trading dates for listing rules.

    Returns:
        A two-column frame with ``signal_date`` and ``ts_code``.

    """
    if "ts_code" not in daily.columns or "trade_date" not in daily.columns:
        return _empty_signals()

    base = daily.loc[:, ["ts_code", "trade_date"]].copy()
    base["ts_code"] = base["ts_code"].astype("string").str.strip()
    base["signal_date"] = pd.to_datetime(base.pop("trade_date"), errors="coerce").dt.date
    base = base.loc[
        base["ts_code"].str.fullmatch(TARGET_STOCK_CODE_PATTERN, na=False)
        & base["signal_date"].notna()
    ].drop_duplicates(["ts_code", "signal_date"])
    if base.empty:
        return _empty_signals()

    limits = _prepare_limit_frame(stock_limit, daily)
    if limits.empty:
        return _empty_signals()
    base = base.merge(limits, on=["ts_code", "signal_date"], how="inner", validate="one_to_one")

    price_cents = {name: prices_to_cents(base[name]) for name in _LIMIT_PRICE_COLUMNS}
    has_valid_limit = (
        price_cents["pre_close"].gt(0)
        & price_cents["up_limit"].gt(price_cents["pre_close"])
        & price_cents["down_limit"].gt(0)
        & price_cents["down_limit"].lt(price_cents["pre_close"])
    )
    is_five_percent = _is_approximately_five_percent_limit(
        price_cents["pre_close"], price_cents["up_limit"]
    )
    base = base.loc[has_valid_limit.fillna(False) & is_five_percent.eq(False)].copy()
    if base.empty:
        return _empty_signals()

    st_keys = _prepare_key_frame(stock_st, "trade_date")
    if not st_keys.empty:
        st_keys = st_keys.loc[:, ["ts_code", "trade_date"]].rename(
            columns={"trade_date": "signal_date"}
        )
        st_keys = st_keys.drop_duplicates()
        base = base.merge(
            st_keys.assign(_is_st=True),
            on=["ts_code", "signal_date"],
            how="left",
            validate="one_to_one",
        )
        base = base.loc[~base["_is_st"].eq(True)].copy()
    if base.empty:
        return _empty_signals()

    basic = _prepare_basic_frame(stock_basic)
    if not basic.empty:
        base = base.merge(basic, on="ts_code", how="left", validate="many_to_one")
        base = base.loc[~_is_initial_no_limit_period(base, trading_dates)].copy()

    return (
        base.loc[:, ["signal_date", "ts_code"]]
        .drop_duplicates()
        .sort_values(["signal_date", "ts_code"], kind="mergesort")
        .reset_index(drop=True)
    )


def _prepare_limit_frame(frame: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    required = {"ts_code", "trade_date", *_LIMIT_PRICE_COLUMNS}
    if not required.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date", *_LIMIT_PRICE_COLUMNS])
    result = _prepare_key_frame(frame, "trade_date")
    result = result.rename(columns={"trade_date": "signal_date"})
    result = result.loc[:, ["ts_code", "signal_date", *_LIMIT_PRICE_COLUMNS]].drop_duplicates(
        ["ts_code", "signal_date"]
    )
    daily_pre_close = _prepare_daily_pre_close(daily)
    if not daily_pre_close.empty:
        result = result.merge(
            daily_pre_close,
            on=["ts_code", "signal_date"],
            how="left",
            validate="one_to_one",
        )
        # stk_limit 重复的昨收价偶尔为空，使用同日 daily 的原始昨收价判断涨停制度。
        result["pre_close"] = result["pre_close"].combine_first(result.pop("daily_pre_close"))
    return result


def _prepare_daily_pre_close(frame: pd.DataFrame) -> pd.DataFrame:
    if not {"ts_code", "trade_date", "pre_close"}.issubset(frame.columns):
        return pd.DataFrame(columns=["ts_code", "signal_date", "daily_pre_close"])
    result = _prepare_key_frame(frame, "trade_date")
    result = result.loc[:, ["ts_code", "trade_date", "pre_close"]].rename(
        columns={"trade_date": "signal_date", "pre_close": "daily_pre_close"}
    )
    return result.drop_duplicates(["ts_code", "signal_date"])


def _prepare_key_frame(frame: pd.DataFrame, date_column: str) -> pd.DataFrame:
    if "ts_code" not in frame.columns or date_column not in frame.columns:
        return pd.DataFrame(columns=["ts_code", date_column])
    result = frame.copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result[date_column] = pd.to_datetime(result[date_column], errors="coerce").dt.date
    return result.loc[result["ts_code"].notna() & result[date_column].notna()]


def _prepare_basic_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if "ts_code" not in frame.columns or "list_date" not in frame.columns:
        return pd.DataFrame(columns=["ts_code", "list_date"])
    result = frame.loc[:, ["ts_code", "list_date"]].copy()
    result["ts_code"] = result["ts_code"].astype("string").str.strip()
    result["list_date"] = pd.to_datetime(result["list_date"], errors="coerce").dt.date
    return result.drop_duplicates("ts_code")


def _is_approximately_five_percent_limit(
    pre_close_cents: pd.Series,
    up_limit_cents: pd.Series,
) -> pd.Series:
    expected = (pre_close_cents * 105 + 50) // 100
    return (
        pre_close_cents.notna() & up_limit_cents.notna() & (up_limit_cents - expected).abs().le(1)
    ).fillna(False)


def _is_initial_no_limit_period(frame: pd.DataFrame, trading_dates: Sequence[date]) -> pd.Series:
    if "list_date" not in frame.columns:
        return pd.Series(False, index=frame.index, dtype="bool")
    calendar = np.array(sorted(set(trading_dates)), dtype="datetime64[ns]")
    if calendar.size == 0:
        return pd.Series(False, index=frame.index, dtype="bool")

    signal_values = pd.to_datetime(frame["signal_date"], errors="coerce").to_numpy(
        dtype="datetime64[ns]"
    )
    list_values = pd.to_datetime(frame["list_date"], errors="coerce").to_numpy(
        dtype="datetime64[ns]"
    )
    signal_valid = ~np.isnat(signal_values)
    list_valid = ~np.isnat(list_values)
    not_yet_listed = list_valid & signal_valid & (signal_values < list_values)
    listing_in_scope = list_valid & (list_values >= calendar[0])

    signal_positions = np.searchsorted(calendar, signal_values, side="left")
    list_positions = np.full(len(frame), -1, dtype=np.int64)
    valid_indices = np.flatnonzero(list_valid)
    list_positions[valid_indices] = np.searchsorted(
        calendar, list_values[valid_indices], side="left"
    )

    codes = frame["ts_code"].astype("string")
    wide_board = codes.str.startswith(("30", "68"), na=False).to_numpy()
    allowed_sessions = np.where(wide_board, 5, 1)
    sessions_since_listing = signal_positions - list_positions + 1
    return pd.Series(
        listing_in_scope
        & signal_valid
        & ~not_yet_listed
        & (sessions_since_listing > 0)
        & (sessions_since_listing <= allowed_sessions),
        index=frame.index,
        dtype="bool",
    )


def _empty_signals() -> pd.DataFrame:
    return pd.DataFrame(columns=list(SIGNAL_KEY_COLUMNS))
