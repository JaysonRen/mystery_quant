"""Tushare SDK bootstrap and endpoint URL validation."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Protocol, cast
from urllib.parse import urlparse

from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataConfigurationError


class TushareClient(Protocol):
    """Dynamic endpoint interface exposed by the Tushare SDK client."""

    def __getattr__(self, name: str) -> Callable[..., object]:
        """Resolve a provider endpoint by name."""
        ...


def create_tushare_client(settings: Settings) -> TushareClient:
    """Create the SDK client using only the root dotenv token.

    The SDK has implementation-specific initialization failures, so this
    boundary deliberately redacts their details before they leave the data
    layer.
    """
    if not settings.tushare_token:
        raise DataConfigurationError("MQ_TUSHARE_TOKEN is required")
    api_url = validate_api_url(settings.tushare_api_url)
    try:
        tushare = importlib.import_module("tushare")
        pro_api = getattr(tushare, "pro_api", None)
        if not callable(pro_api):
            raise AttributeError
        client = pro_api(settings.tushare_token, timeout=int(settings.request_timeout_seconds))
        if api_url is not None:
            client._DataApi__http_url = api_url
        return cast(TushareClient, client)
    except Exception:
        raise DataConfigurationError("Tushare SDK initialization failed") from None


def validate_api_url(api_url: str | None) -> str | None:
    """Validate an optional absolute HTTP(S) endpoint without credentials."""
    if api_url is None or not api_url.strip():
        return None
    parsed = urlparse(api_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DataConfigurationError("MQ_TUSHARE_API_URL must be an absolute HTTP URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise DataConfigurationError("MQ_TUSHARE_API_URL must not contain credentials")
    return api_url
