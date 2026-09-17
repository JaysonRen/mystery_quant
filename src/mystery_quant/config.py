"""Project configuration and path resolution."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import cast

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from mystery_quant.constants import DEFAULT_START_DATE, DEFAULT_TIMEZONE

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.yaml"


class Settings(BaseSettings):
    """Configure raw-data, dataset, model, and research paths."""

    timezone: str = DEFAULT_TIMEZONE
    db_path: Path = Path("data/market.duckdb")
    backup_dir: Path = Path.home() / "mystery_quant_backups"
    dataset_output_dir: Path = Path("outputs/datasets")
    dataset_batch_size: int = 20
    model_output_dir: Path = Path("outputs/models")
    prediction_output_dir: Path = Path("outputs/predictions")
    research_output_dir: Path = Path("outputs/research")
    research_export_batch_days: int = 20
    initial_backfill_date: date = DEFAULT_START_DATE
    final_backfill_date: date | None = None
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
        """Select the precedence of initialization, environment, and file sources.

        Args:
            settings_cls: Settings class being constructed.
            init_settings: Values supplied directly to the constructor.
            env_settings: Values supplied by environment variables.
            dotenv_settings: Values supplied by the project dotenv file.
            file_secret_settings: Values supplied by secret-file settings.

        Returns:
            Configuration sources ordered from highest to lowest precedence.

        """
        yaml_settings = YamlConfigSettingsSource(
            settings_cls,
            yaml_file=SETTINGS_FILE,
            yaml_file_encoding="utf-8",
        )
        return init_settings, env_settings, dotenv_settings, yaml_settings, file_secret_settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load cached runtime settings, including the root dotenv file."""
    return Settings()


def get_local_settings() -> Settings:
    """Load local settings without reading the dotenv file."""
    settings_class = cast(Callable[..., Settings], Settings)
    return settings_class(_env_file=None)


def resolve_project_path(path: Path) -> Path:
    """Resolve a relative path against the project root."""
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


def settings_with_database(settings: Settings, db_path: Path) -> Settings:
    """Return a settings copy pointed at a temporary database."""
    return settings.model_copy(update={"db_path": db_path})


def as_provider_date(value: date) -> str:
    """Format a date for provider request parameters."""
    return value.strftime("%Y%m%d")
