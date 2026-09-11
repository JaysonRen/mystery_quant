"""Pure calculations for trading-calendar date boundaries."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

_BEIJING_TIMEZONE = ZoneInfo("Asia/Shanghai")
_DATA_PUBLICATION_CUTOFF = time(20, 0)


def latest_available_trading_date(
    trading_dates: Iterable[date],
    current_time: datetime,
) -> date:
    """Resolve the latest trading date whose closing data should be available.

    Args:
        trading_dates: Open SSE dates available through the current local date.
        current_time: An aware timestamp, converted to Beijing time for the cutoff.

    Returns:
        Today's trading date strictly after 20:00 Beijing time, the preceding
        trading date before that cutoff, or the latest date on a non-trading day.

    Raises:
        ValueError: If the timestamp is naive or the calendar cannot resolve a date.

    """
    if current_time.tzinfo is None or current_time.utcoffset() is None:
        raise ValueError("current time must be timezone-aware")
    beijing_time = current_time.astimezone(_BEIJING_TIMEZONE)
    ordered_dates = tuple(
        value for value in sorted(set(trading_dates)) if value <= beijing_time.date()
    )
    if not ordered_dates:
        raise ValueError("at least one trading date is required")
    latest_date = ordered_dates[-1]
    if latest_date < beijing_time.date() or beijing_time.time() > _DATA_PUBLICATION_CUTOFF:
        return latest_date
    if len(ordered_dates) < 2:
        raise ValueError("a previous trading date is required before the publication cutoff")
    return ordered_dates[-2]


def previous_trading_date(trading_dates: Iterable[date]) -> date:
    """Return the trading date immediately before the latest supplied date.

    Args:
        trading_dates: Open trading dates from one calendar query.

    Returns:
        The second-to-last distinct date in ascending order.

    Raises:
        ValueError: If fewer than two distinct trading dates are supplied.

    """
    ordered_dates = tuple(sorted(set(trading_dates)))
    if len(ordered_dates) < 2:
        raise ValueError("at least two trading dates are required")
    return ordered_dates[-2]
