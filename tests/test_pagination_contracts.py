"""Offline protection tests for raw pagination boundaries."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from mystery_quant.constants import STOCK_DAILY_DATASET
from mystery_quant.data.exceptions import PaginationError, SyncError
from mystery_quant.data.pagination import fetch_page
from mystery_quant.data.pagination_core import fetch_with_retries
from mystery_quant.data.schemas import get_table_schema


def _daily_page(*codes: str) -> pd.DataFrame:
    schema = get_table_schema(STOCK_DAILY_DATASET)
    rows = [
        [
            code,
            date(2024, 1, 2),
            10.0,
            11.0,
            9.0,
            10.5,
            10.0,
            0.5,
            5.0,
            100.0,
            1_000.0,
        ]
        for code in codes
    ]
    return pd.DataFrame(rows, columns=list(schema.column_names))


def _identity_retry(fetcher, request):
    return fetcher(request)


def test_page_cursor_uses_raw_rows_before_stock_filtering() -> None:
    page = _daily_page("600001.SH", "430001.BJ")
    seen_digests: set[str] = set()

    result = fetch_page(
        STOCK_DAILY_DATASET,
        offset=7,
        page_size=1,
        short_page_is_final=True,
        oversized_page_is_final=True,
        request_factory=lambda offset: offset,
        page_fetcher=lambda _: page,
        retry_fetcher=_identity_retry,
        seen_digests=seen_digests,
    )

    assert result.rows_received == 2
    assert result.rows_filtered == 1
    assert result.next_offset == 9
    assert result.complete is True
    assert tuple(result.frame["ts_code"]) == ("600001.SH",)


def test_repeated_non_empty_page_is_rejected() -> None:
    page = _daily_page("600001.SH")
    seen_digests: set[str] = set()
    arguments = dict(
        dataset=STOCK_DAILY_DATASET,
        offset=0,
        page_size=2,
        short_page_is_final=False,
        oversized_page_is_final=False,
        request_factory=lambda offset: offset,
        page_fetcher=lambda _: page,
        retry_fetcher=_identity_retry,
        seen_digests=seen_digests,
    )

    fetch_page(**arguments)
    with pytest.raises(PaginationError, match="repeated pagination page"):
        fetch_page(**arguments)


def test_retry_policy_is_bounded_and_keeps_backoff_and_request_spacing() -> None:
    page = _daily_page("600001.SH")
    attempts = 0
    sleeps: list[float] = []

    def fetch(_: object) -> pd.DataFrame:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise SyncError("temporary provider failure", provider_error_category="rate_limit")
        return page

    result = fetch_with_retries(
        fetch,
        object(),
        max_retries=1,
        backoff_base_seconds=0.5,
        backoff_max_seconds=2.0,
        request_interval_seconds=0.25,
        sleep_fn=sleeps.append,
    )

    assert result.equals(page)
    assert attempts == 2
    assert sleeps == [0.5, 0.25, 0.25]
