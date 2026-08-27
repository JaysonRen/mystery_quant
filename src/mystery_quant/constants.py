"""Raw-only data-layer constants."""

from __future__ import annotations

from datetime import date
from typing import Final

DEFAULT_TIMEZONE: Final[str] = "Asia/Shanghai"
DEFAULT_START_DATE: Final[date] = date(2016, 1, 1)
DEFAULT_END_DATE: Final[date] = date(2026, 8, 21)

STOCK_BASIC_DATASET: Final[str] = "raw.stock_basic"
STOCK_DAILY_DATASET: Final[str] = "raw.stock_daily"
STOCK_DAILY_BASIC_DATASET: Final[str] = "raw.stock_daily_basic"
STOCK_ADJ_FACTOR_DATASET: Final[str] = "raw.stock_adj_factor"
STOCK_ST_DATASET: Final[str] = "raw.stock_st"
STOCK_SUSPEND_DATASET: Final[str] = "raw.stock_suspend"
STOCK_LIMIT_DATASET: Final[str] = "raw.stock_limit"
STOCK_FACTOR_PRO_DATASET: Final[str] = "raw.stock_factor_pro"

SYNC_RUN_DATASET: Final[str] = "meta.sync_run"
SYNC_CHECKPOINT_DATASET: Final[str] = "meta.sync_checkpoint"
DATASET_PARTITION_OBSERVATION_DATASET: Final[str] = "meta.dataset_partition_observation"

STOCK_BASIC_PAGE_SIZE: Final[int] = 6000
STOCK_DAILY_PAGE_SIZE: Final[int] = 6000
STOCK_DAILY_BASIC_PAGE_SIZE: Final[int] = 6000
STOCK_ADJ_FACTOR_PAGE_SIZE: Final[int] = 6000
STOCK_ST_PAGE_SIZE: Final[int] = 1000
STOCK_SUSPEND_PAGE_SIZE: Final[int] = 1000
# 官方 stk_limit 单次最多返回 5800 行，支持 offset 分页。
STOCK_LIMIT_PAGE_SIZE: Final[int] = 5800
STOCK_FACTOR_PRO_PAGE_SIZE: Final[int] = 10000
STOCK_FACTOR_PRO_MIN_REQUEST_INTERVAL_SECONDS: Final[float] = 2.0

STATUS_RUNNING: Final[str] = "running"
STATUS_SUCCEEDED: Final[str] = "succeeded"
STATUS_FAILED: Final[str] = "failed"

OBSERVATION_ROWS_OBSERVED: Final[str] = "rows_observed"
OBSERVATION_EMPTY_CONFIRMED: Final[str] = "empty_confirmed"
OBSERVATION_FAILED: Final[str] = "failed"

OBSERVATION_STATUSES: Final[tuple[str, ...]] = (
    OBSERVATION_ROWS_OBSERVED,
    OBSERVATION_EMPTY_CONFIRMED,
    OBSERVATION_FAILED,
)

SCOPE_ALL: Final[str] = "all"

RAW_DATASETS: Final[tuple[str, ...]] = (
    STOCK_BASIC_DATASET,
    STOCK_DAILY_DATASET,
    STOCK_DAILY_BASIC_DATASET,
    STOCK_ADJ_FACTOR_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_FACTOR_PRO_DATASET,
)
META_DATASETS: Final[tuple[str, ...]] = (
    SYNC_RUN_DATASET,
    SYNC_CHECKPOINT_DATASET,
    DATASET_PARTITION_OBSERVATION_DATASET,
)
