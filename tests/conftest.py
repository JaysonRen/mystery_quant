"""Keep offline acceptance tests independent of local credentials."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest

from mystery_quant.config import Settings, get_settings


@pytest.fixture(autouse=True)
def offline_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Disable implicit dotenv loading and inherited project environment settings."""
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in tuple(os.environ):
        if name.startswith("MQ_"):
            monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
