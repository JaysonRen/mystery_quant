"""Pure supplier-page validation, filtering, and retry mechanics."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from time import sleep
from typing import TypeVar

import pandas as pd

from mystery_quant.data.exceptions import PaginationError, SyncError
from mystery_quant.data.schemas import get_table_schema
from mystery_quant.data.stock_universe import filter_target_stock_rows

RequestT = TypeVar("RequestT")
PageFetcher = Callable[[RequestT], pd.DataFrame]
RequestFactory = Callable[[int], RequestT]
RetryFetcher = Callable[[PageFetcher[RequestT], RequestT], pd.DataFrame]
SleepFunction = Callable[[float], None]


@dataclass(frozen=True)
class FetchedPage:
    """A validated page and the cursor needed for the next request."""

    frame: pd.DataFrame
    rows_received: int
    rows_filtered: int
    next_offset: int
    complete: bool


def fetch_page(
    dataset: str,
    offset: int,
    page_size: int,
    short_page_is_final: bool,
    oversized_page_is_final: bool,
    request_factory: RequestFactory[RequestT],
    page_fetcher: PageFetcher[RequestT],
    retry_fetcher: RetryFetcher[RequestT],
    seen_digests: set[str],
) -> FetchedPage:
    """Fetch, validate, and classify one raw endpoint page.

    The supplier row count is intentionally captured before stock-universe
    filtering so a filtered row still advances the supplier offset.
    """
    raw_page = retry_fetcher(page_fetcher, request_factory(offset))
    _validate_page(dataset, raw_page)
    _record_page_digest(raw_page, seen_digests)
    rows_received = len(raw_page.index)
    if raw_page.empty:
        return FetchedPage(raw_page, 0, 0, offset, True)
    filtered = filter_target_stock_rows(raw_page)
    next_offset = offset + rows_received
    complete = short_page_is_final and (
        rows_received < page_size or (oversized_page_is_final and rows_received > page_size)
    )
    return FetchedPage(
        filtered.frame,
        rows_received,
        filtered.rows_filtered,
        next_offset,
        complete,
    )


def fetch_with_retries(
    page_fetcher: PageFetcher[RequestT],
    request: RequestT,
    *,
    max_retries: int,
    backoff_base_seconds: float,
    backoff_max_seconds: float,
    request_interval_seconds: float,
    sleep_fn: SleepFunction = sleep,
) -> pd.DataFrame:
    """Fetch one page with bounded backoff and request spacing.

    ``sleep_fn`` is injected so offline tests can verify timing without
    waiting. The interval is applied after every attempt, including the last
    failed attempt, matching the supplier pacing contract.
    """
    last_error: SyncError | OSError | TimeoutError | None = None
    for attempt in range(max_retries + 1):
        try:
            return page_fetcher(request)
        except (SyncError, OSError, TimeoutError) as exc:
            last_error = exc
            if attempt < max_retries:
                delay = min(
                    backoff_base_seconds * (2**attempt),
                    backoff_max_seconds,
                )
                if delay > 0:
                    sleep_fn(delay)
        finally:
            if request_interval_seconds > 0:
                sleep_fn(request_interval_seconds)
    category = last_error.provider_error_category if isinstance(last_error, SyncError) else None
    raise SyncError(
        "provider request failed after retries", provider_error_category=category
    ) from None


def _validate_page(dataset: str, page: object) -> None:
    """Require a DataFrame with the registered supplier column order."""
    if not isinstance(page, pd.DataFrame):
        raise SyncError("provider response type is invalid", provider_error_category="provider")
    if tuple(str(column) for column in page.columns) != get_table_schema(dataset).column_names:
        raise SyncError("provider response columns are invalid", provider_error_category="provider")


def _record_page_digest(page: pd.DataFrame, seen_digests: set[str]) -> None:
    """Reject a repeated non-empty page before it can repeat an offset."""
    if page.empty:
        return
    try:
        payload = pd.util.hash_pandas_object(page, index=True).to_numpy().tobytes()
    except (TypeError, ValueError) as exc:
        raise PaginationError("page digest could not be calculated") from exc
    digest = hashlib.sha256(payload).hexdigest()
    if digest in seen_digests:
        raise PaginationError("repeated pagination page")
    seen_digests.add(digest)
