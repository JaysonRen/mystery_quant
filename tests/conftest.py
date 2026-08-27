"""raw-only 离线测试 fixtures。"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from mystery_quant.config import Settings
from mystery_quant.data.storage import DuckDBStorage


class FakeTushareClient:
    """按接口队列返回 DataFrame 或抛出预置异常。"""

    def __init__(self, responses: Mapping[str, Sequence[object]]) -> None:
        self.responses = {name: list(values) for name, values in responses.items()}
        self.calls: list[tuple[str, dict[str, object]]] = []

    def stock_basic(self, **params: object) -> object:
        return self._next("stock_basic", params)

    def daily(self, **params: object) -> object:
        return self._next("daily", params)

    def daily_basic(self, **params: object) -> object:
        return self._next("daily_basic", params)

    def adj_factor(self, **params: object) -> object:
        return self._next("adj_factor", params)

    def stock_st(self, **params: object) -> object:
        return self._next("stock_st", params)

    def suspend_d(self, **params: object) -> object:
        return self._next("suspend_d", params)

    def stk_limit(self, **params: object) -> object:
        return self._next("stk_limit", params)

    def stk_factor_pro(self, **params: object) -> object:
        return self._next("stk_factor_pro", params)

    def trade_cal(self, **params: object) -> object:
        return self._next("trade_cal", params)

    def _next(self, name: str, params: dict[str, object]) -> object:
        self.calls.append((name, params))
        queue = self.responses.setdefault(name, [])
        if not queue:
            return pd.DataFrame()
        response = queue.pop(0)
        if isinstance(response, BaseException):
            raise response
        if not isinstance(response, pd.DataFrame):
            return response
        return response.copy()


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "market.duckdb",
        backup_dir=tmp_path / "backups",
        initial_backfill_date=date(2020, 1, 1),
        final_backfill_date=date(2020, 1, 3),
        max_retries=0,
        request_interval_seconds=0,
        backoff_base_seconds=0,
        backoff_max_seconds=0,
    )


@pytest.fixture
def storage(test_settings: Settings) -> DuckDBStorage:
    result = DuckDBStorage.from_settings(test_settings)
    result.initialize()
    return result
