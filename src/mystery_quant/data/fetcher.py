"""Tushare access and raw-schema normalization."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from mystery_quant.config import Settings, as_provider_date
from mystery_quant.constants import (
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_ADJ_FACTOR_PAGE_SIZE,
    STOCK_BASIC_DATASET,
    STOCK_BASIC_PAGE_SIZE,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_DAILY_BASIC_PAGE_SIZE,
    STOCK_DAILY_DATASET,
    STOCK_DAILY_PAGE_SIZE,
    STOCK_FACTOR_PRO_DATASET,
    STOCK_FACTOR_PRO_PAGE_SIZE,
    STOCK_LIMIT_DATASET,
    STOCK_LIMIT_PAGE_SIZE,
    STOCK_ST_DATASET,
    STOCK_ST_PAGE_SIZE,
    STOCK_SUSPEND_DATASET,
    STOCK_SUSPEND_PAGE_SIZE,
)
from mystery_quant.data.exceptions import (
    DataConfigurationError,
    SyncError,
    classify_provider_exception,
)
from mystery_quant.data.provider_client import TushareClient, create_tushare_client
from mystery_quant.data.schemas import DIVIDEND_EVIDENCE_SCHEMA, get_table_schema
from mystery_quant.data.source_frames import normalize_source_frame


@dataclass(frozen=True)
class StockBasicRequest:
    """A paginated stock-basic snapshot request."""

    snapshot_date: date
    list_status: str
    offset: int = 0
    limit: int | None = None


@dataclass(frozen=True)
class DateRequest:
    """A paginated natural-day request."""

    trade_date: date
    offset: int = 0
    limit: int | None = None


class TushareFetcher:
    """Convert Tushare responses to the registered raw schemas."""

    def __init__(self, client: TushareClient) -> None:
        """Initialize a fetcher around a Tushare-compatible client.

        Args:
            client: SDK client exposing endpoint methods that return DataFrames.

        """
        self.client = client

    @classmethod
    def from_settings(cls, settings: Settings) -> TushareFetcher:
        """Create a fetcher using the configured provider token and endpoint."""
        return cls(create_tushare_client(settings))

    def fetch_stock_basic(self, request: StockBasicRequest) -> pd.DataFrame:
        """Fetch and normalize one paginated stock-basic snapshot page."""
        schema = get_table_schema(STOCK_BASIC_DATASET)
        response = self._call(
            "stock_basic",
            fields=schema.request_fields,
            list_status=request.list_status,
            offset=request.offset,
            limit=(request.limit if request.limit is not None else STOCK_BASIC_PAGE_SIZE),
        )
        result = normalize_source_frame(response, schema)
        result.insert(
            schema.column_names.index("snapshot_date"), "snapshot_date", request.snapshot_date
        )
        return result.loc[:, list(schema.column_names)]

    def fetch_daily(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one daily-bar page."""
        return self._fetch_date(STOCK_DAILY_DATASET, "daily", request)

    def fetch_daily_basic(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one daily-basic page."""
        return self._fetch_date(STOCK_DAILY_BASIC_DATASET, "daily_basic", request)

    def fetch_adj_factor(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one adjustment-factor page."""
        return self._fetch_date(STOCK_ADJ_FACTOR_DATASET, "adj_factor", request)

    def fetch_stock_st(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one stock-status page."""
        return self._fetch_date(STOCK_ST_DATASET, "stock_st", request)

    def fetch_suspend(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one suspension page."""
        return self._fetch_date(STOCK_SUSPEND_DATASET, "suspend_d", request)

    def fetch_limit(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one price-limit page."""
        return self._fetch_date(STOCK_LIMIT_DATASET, "stk_limit", request)

    def fetch_factor_pro(self, request: DateRequest) -> pd.DataFrame:
        """Fetch and normalize one factor-pro page."""
        return self._fetch_date(STOCK_FACTOR_PRO_DATASET, "stk_factor_pro", request)

    def fetch_dividend_evidence(self, ts_code: str) -> pd.DataFrame:
        """Preserve the response before normalization; no unsupported pagination."""
        return self._call(
            "dividend", ts_code=ts_code, fields=DIVIDEND_EVIDENCE_SCHEMA.request_fields
        )

    def fetch_open_trade_dates(self, start_date: date, end_date: date) -> tuple[date, ...]:
        """Return SSE open dates for synchronization planning without persisting them."""
        response = self._call(
            "trade_cal",
            exchange="SSE",
            start_date=as_provider_date(start_date),
            end_date=as_provider_date(end_date),
            fields="cal_date,is_open",
        )
        if not {"cal_date", "is_open"}.issubset(response.columns):
            raise SyncError(
                "trading calendar response columns are invalid",
                provider_error_category="provider",
            )
        calendar_dates = pd.to_datetime(
            response["cal_date"], errors="coerce", format="mixed"
        ).dt.date
        open_dates = calendar_dates.loc[pd.to_numeric(response["is_open"], errors="coerce").eq(1)]
        result = tuple(
            sorted({value for value in open_dates.dropna().tolist() if isinstance(value, date)})
        )
        if not result:
            raise SyncError("trading calendar has no open date", provider_error_category="provider")
        return result

    def _fetch_date(self, dataset: str, method_name: str, request: DateRequest) -> pd.DataFrame:
        schema = get_table_schema(dataset)
        response = self._call(
            method_name,
            trade_date=as_provider_date(request.trade_date),
            fields=schema.request_fields,
            offset=request.offset,
            limit=request.limit if request.limit is not None else _page_size_for(dataset),
        )
        return normalize_source_frame(response, schema)

    def _call(self, method_name: str, **params: object) -> pd.DataFrame:
        """Call a supplier method and expose only a redacted sync error."""
        method = getattr(self.client, method_name, None)
        if not callable(method):
            raise SyncError("provider interface is unavailable", provider_error_category="provider")
        try:
            response = method(**params)
        except Exception as exc:
            raise SyncError(
                "provider request failed",
                provider_error_category=classify_provider_exception(exc),
            ) from None
        if not isinstance(response, pd.DataFrame):
            raise SyncError("provider response type is invalid", provider_error_category="provider")
        return response


_PAGE_SIZES: dict[str, int] = {
    STOCK_DAILY_DATASET: STOCK_DAILY_PAGE_SIZE,
    STOCK_DAILY_BASIC_DATASET: STOCK_DAILY_BASIC_PAGE_SIZE,
    STOCK_ADJ_FACTOR_DATASET: STOCK_ADJ_FACTOR_PAGE_SIZE,
    STOCK_ST_DATASET: STOCK_ST_PAGE_SIZE,
    STOCK_SUSPEND_DATASET: STOCK_SUSPEND_PAGE_SIZE,
    STOCK_LIMIT_DATASET: STOCK_LIMIT_PAGE_SIZE,
    STOCK_FACTOR_PRO_DATASET: STOCK_FACTOR_PRO_PAGE_SIZE,
}


def _page_size_for(dataset: str) -> int:
    """Return the configured endpoint page size."""
    try:
        return _PAGE_SIZES[dataset]
    except KeyError as exc:
        raise DataConfigurationError("raw endpoint page size is not configured") from exc
