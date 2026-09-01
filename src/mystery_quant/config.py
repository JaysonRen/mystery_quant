"""项目配置。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from mystery_quant.constants import DEFAULT_END_DATE, DEFAULT_START_DATE, DEFAULT_TIMEZONE

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.yaml"


class Settings(BaseSettings):
    """raw-only 数据同步和存储配置。"""

    timezone: str = DEFAULT_TIMEZONE
    db_path: Path = Path("data/market.duckdb")
    backup_dir: Path = Path.home() / "mystery_quant_backups"
    dataset_output_dir: Path = Path("outputs/datasets")
    dataset_batch_size: int = 20
    model_output_dir: Path = Path("outputs/models")
    prediction_output_dir: Path = Path("outputs/predictions")
    model_train_end: date = date(2023, 12, 31)
    model_valid_end: date = date(2024, 12, 31)
    model_weekly_valid_days: int = 20
    model_top_k: int = 10
    model_max_positions: int = 3
    model_execution_mode: Literal["staggered_slots"] = "staggered_slots"
    model_holding_trading_days: int = 3
    model_target_net_return: float = 0.05
    account_capital_cny: float = 50_000.0
    model_hardware_profile: str = "auto"
    trade_buy_commission_rate: float = 0.0003
    trade_sell_commission_rate: float = 0.0003
    trade_min_commission_cny: float = 5.0
    trade_sell_stamp_tax_rate: float = 0.001
    trade_transfer_fee_rate: float = 0.00001
    initial_backfill_date: date = DEFAULT_START_DATE
    final_backfill_date: date = DEFAULT_END_DATE
    request_timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0
    request_interval_seconds: float = 0.5
    tushare_token: str | None = None
    tushare_api_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        env_prefix="MQ_",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """设置初始化参数、环境变量、dotenv 和 YAML 的优先级。"""
        yaml_settings = YamlConfigSettingsSource(
            settings_cls,
            yaml_file=SETTINGS_FILE,
            yaml_file_encoding="utf-8",
        )
        return init_settings, env_settings, dotenv_settings, yaml_settings, file_secret_settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """读取带根目录 dotenv 的运行配置。"""
    return Settings()


def get_local_settings() -> Settings:
    """读取不加载 dotenv 的本地配置。"""
    settings_class = cast(Callable[..., Settings], Settings)
    return settings_class(_env_file=None)


def resolve_project_path(path: Path) -> Path:
    """将相对项目路径解析为绝对路径。"""
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


def settings_with_database(settings: Settings, db_path: Path) -> Settings:
    """为临时数据库复制配置，保留原始配置对象不变。"""
    return settings.model_copy(update={"db_path": db_path})


def as_provider_date(value: date) -> str:
    """格式化供应商日期参数。"""
    return value.strftime("%Y%m%d")
