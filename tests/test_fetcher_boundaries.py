"""Offline protection tests for provider-client and response boundaries."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataConfigurationError, SyncError
from mystery_quant.data.fetcher import DateRequest, TushareFetcher
from mystery_quant.data.provider_client import ValidatedTushareClient, create_tushare_client


class _BrokenProvider:
    def daily(self, **_: object) -> pd.DataFrame:
        raise RuntimeError("token=must-not-leak")


def test_provider_failure_is_redacted_at_fetcher_boundary() -> None:
    with pytest.raises(SyncError, match="provider request failed") as raised:
        TushareFetcher(_BrokenProvider()).fetch_daily(DateRequest(date(2024, 1, 2)))

    assert "must-not-leak" not in str(raised.value)
    assert raised.value.provider_error_category == "permission"


def test_invalid_provider_url_is_rejected_before_sdk_initialization() -> None:
    settings = Settings(
        _env_file=None,
        tushare_token="test-token",
        tushare_api_url="https://user:secret@example.test/api",
    )

    with pytest.raises(DataConfigurationError, match="must not contain credentials"):
        TushareFetcher.from_settings(settings)


class _HTTPResponse:
    def __init__(self, status: int, payload: object) -> None:
        self.status_code = status
        self.payload = payload

    def __bool__(self) -> bool:
        return self.status_code < 400

    def json(self) -> object:
        if isinstance(self.payload, ValueError):
            raise self.payload
        return self.payload


@pytest.mark.parametrize(
    "status,category",
    [
        (401, "permission"),
        (403, "permission"),
        (429, "rate_limit"),
        (408, "transport"),
        (500, "transport"),
        (503, "transport"),
        (404, "invalid_request"),
    ],
)
def test_http_failure_is_not_an_empty_response(status: int, category: str) -> None:
    client = ValidatedTushareClient(
        "SECRET",
        "https://example.test",
        30,
        lambda *a, **k: _HTTPResponse(status, {"msg": "SECRET"}),
    )
    with pytest.raises(SyncError) as caught:
        TushareFetcher(client).fetch_daily(DateRequest(date(2024, 1, 2)))
    assert caught.value.provider_error_category == category
    assert "SECRET" not in str(caught.value)


def test_successful_empty_response_preserves_fields_and_protocol() -> None:
    captured = []

    def post(*args: object, **kwargs: object) -> _HTTPResponse:
        captured.append((args, kwargs))
        return _HTTPResponse(200, {"code": 0, "data": {"fields": ["ts_code"], "items": []}})

    client = ValidatedTushareClient("SECRET", "https://example.test", 30, post)
    result = client.query("dividend", fields="ts_code", ts_code="000625.SZ")
    assert result.empty and list(result.columns) == ["ts_code"]
    assert captured == [
        (
            ("https://example.test/dividend",),
            {
                "json": {
                    "api_name": "dividend",
                    "token": "SECRET",
                    "fields": "ts_code",
                    "params": {"ts_code": "000625.SZ", "ts_type_name": "https://example.test"},
                },
                "timeout": 30,
            },
        )
    ]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"code": False},
        {"code": 0},
        {"code": 0, "data": {"fields": [], "items": []}},
        {"code": 0, "data": {"fields": ["x", "x"], "items": []}},
        {"code": 0, "data": {"fields": ["x"], "items": [[1, 2]]}},
        ValueError("SECRET"),
    ],
)
def test_invalid_success_response_is_an_error(payload: object) -> None:
    client = ValidatedTushareClient(
        "SECRET", "https://example.test", 30, lambda *a, **k: _HTTPResponse(200, payload)
    )
    with pytest.raises(SyncError) as caught:
        client.query("daily")
    assert "SECRET" not in str(caught.value)


def test_application_permission_failure_is_redacted() -> None:
    client = ValidatedTushareClient(
        "SECRET",
        "https://example.test",
        30,
        lambda *a, **k: _HTTPResponse(200, {"code": -1, "msg": "permission SECRET"}),
    )
    with pytest.raises(SyncError) as caught:
        client.query("daily")
    assert caught.value.provider_error_category == "permission"
    assert "SECRET" not in str(caught.value)


def test_factory_validates_each_instance_without_patching_sdk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tushare.pro.client as transport

    captured = []

    def fake_post(*args: object, **kwargs: object) -> _HTTPResponse:
        captured.append((args, kwargs))
        return _HTTPResponse(403, {"code": -1, "msg": "SECRET"})

    original_query = transport.DataApi.query
    monkeypatch.setattr(transport.requests, "post", fake_post)
    first = create_tushare_client(
        Settings(
            _env_file=None, tushare_token="SECRET", tushare_api_url="https://first.example.test"
        )
    )
    second = create_tushare_client(
        Settings(
            _env_file=None, tushare_token="SECRET", tushare_api_url="https://second.example.test"
        )
    )
    for client in (first, second):
        with pytest.raises(SyncError) as caught:
            client.query("daily")
        assert caught.value.provider_error_category == "permission"
    assert transport.DataApi.query is original_query
    assert captured[0][0][0] == "https://first.example.test/daily"
    assert captured[1][0][0] == "https://second.example.test/daily"
