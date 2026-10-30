"""Tushare SDK bootstrap and endpoint URL validation."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from functools import partial
from typing import Any, Protocol
from urllib.parse import urlparse

import pandas as pd

from mystery_quant.config import Settings
from mystery_quant.data.exceptions import (
    DataConfigurationError,
    ProviderErrorCategory,
    SyncError,
    classify_provider_exception,
)


class TushareClient(Protocol):
    """Dynamic endpoint interface exposed by the Tushare SDK client."""

    def __getattr__(self, name: str) -> Callable[..., object]:
        """Resolve a provider endpoint by name."""
        ...


def check_http_status(status: int) -> None:
    """Reject HTTP failures before an SDK can convert them into empty data."""
    if 200 <= status < 300:
        return
    category: ProviderErrorCategory = (
        "permission"
        if status in (401, 403)
        else "rate_limit"
        if status == 429
        else "transport"
        if status == 408 or status >= 500
        else "invalid_request"
    )
    raise SyncError(f"provider HTTP failure status={status}", provider_error_category=category)


class ValidatedTushareClient:
    """Use the installed SDK's wire protocol with per-instance response validation.

    Transport is injectable for offline tests. Neither the SDK nor its global
    requests module is patched, and credentials never enter an error message.
    """

    def __init__(self, token: str, api_url: str, timeout: int, post: Callable[..., Any]) -> None:
        self._token = token
        self._api_url = api_url
        self._timeout = timeout
        self._post = post

    def __getattr__(self, name: str) -> Callable[..., object]:
        return partial(self.query, name)

    def query(self, api_name: str, fields: str = "", **params: object) -> pd.DataFrame:
        """Validate status, application errors and shape before returning source rows."""
        if not api_name.replace("_", "").isalnum():
            raise SyncError("invalid provider interface", provider_error_category="invalid_request")
        # 当前安装的 SDK 对自定义服务使用此路径和 ts_type_name，保持现有协议。
        params.setdefault("ts_type_name", self._api_url)
        try:
            response = self._post(
                f"{self._api_url}/{api_name}",
                json={
                    "api_name": api_name,
                    "token": self._token,
                    "params": params,
                    "fields": fields,
                },
                timeout=self._timeout,
            )
            check_http_status(int(response.status_code))
            payload = response.json()
        except SyncError:
            raise
        except Exception as exc:
            raise SyncError(
                "provider transport or JSON failure",
                provider_error_category=classify_provider_exception(exc),
            ) from None
        if not isinstance(payload, dict) or type(payload.get("code")) is not int:
            raise SyncError("invalid provider envelope", provider_error_category="provider")
        if payload["code"] != 0:
            message = payload.get("msg")
            category = classify_provider_exception(
                RuntimeError(message if isinstance(message, str) else "")
            )
            raise SyncError(
                "provider application failure", provider_error_category=category
            ) from None
        data = payload.get("data")
        if not isinstance(data, dict):
            raise SyncError("invalid provider data", provider_error_category="provider")
        columns, items = data.get("fields"), data.get("items")
        if (
            not isinstance(columns, list)
            or not columns
            or any(not isinstance(c, str) for c in columns)
            or len(set(columns)) != len(columns)
            or not isinstance(items, list)
            or any(not isinstance(row, list) or len(row) != len(columns) for row in items)
        ):
            raise SyncError("invalid provider table", provider_error_category="provider")
        return pd.DataFrame(items, columns=columns)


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
        endpoint = api_url or validate_api_url(getattr(client, "_DataApi__http_url", None))
        if not endpoint:
            raise AttributeError
        sdk_transport = importlib.import_module("tushare.pro.client").requests
        return ValidatedTushareClient(
            settings.tushare_token,
            endpoint,
            int(settings.request_timeout_seconds),
            sdk_transport.post,
        )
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
