"""Offline protection tests for provider-client and response boundaries."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.data.exceptions import DataConfigurationError, SyncError
from mystery_quant.data.fetcher import DateRequest, TushareFetcher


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
