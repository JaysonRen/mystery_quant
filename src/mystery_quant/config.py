"""Project configuration and path resolution."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

from mystery_quant.constants import DEFAULT_START_DATE, DEFAULT_TIMEZONE

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.yaml"


class _SwingModel(BaseModel):
    """Strict base for nested swing settings."""

    model_config = ConfigDict(extra="forbid")


class AdaptiveMemorySettings(BaseModel):
    """Runtime-only memory bounds shared by P2 and model data loading."""

    model_config = ConfigDict(extra="forbid")

    reserve_mib: int = Field(default=512, ge=64)
    target_fraction: float = Field(default=0.20, gt=0, le=1)
    min_target_mib: int = Field(default=32, gt=0)
    max_target_mib: int = Field(default=256, gt=0)
    min_csv_rows: int = Field(default=2_048, gt=0)
    max_csv_rows: int = Field(default=100_000, gt=0)
    max_session_batch: int = Field(default=200, gt=0)

    @model_validator(mode="after")
    def validate_bounds(self) -> AdaptiveMemorySettings:
        """Ensure memory target and CSV row bounds are ordered."""
        if self.min_target_mib > self.max_target_mib:
            raise ValueError("memory min_target_mib must not exceed max_target_mib")
        if self.min_csv_rows > self.max_csv_rows:
            raise ValueError("memory min_csv_rows must not exceed max_csv_rows")
        return self


class PlatformModuleSettings(BaseModel):
    """Display name and enabled state of a daily platform stage."""

    model_config = ConfigDict(extra="forbid")

    name: str
    enabled: StrictBool = True


class PlatformModulesSettings(BaseModel):
    """Stages selected for the root daily run command."""

    model_config = ConfigDict(extra="forbid")

    database: PlatformModuleSettings = Field(
        default_factory=lambda: PlatformModuleSettings(name="数据库同步")
    )
    dataset: PlatformModuleSettings = Field(
        default_factory=lambda: PlatformModuleSettings(name="CSV数据集")
    )
    model: PlatformModuleSettings = Field(
        default_factory=lambda: PlatformModuleSettings(name="模型训练或预测")
    )


class SwingUniverseSettings(_SwingModel):
    """Historical eligibility and liquidity settings for the swing universe."""

    board: Literal["main"] = "main"
    minimum_price_cents: int = Field(default=300, gt=0)
    minimum_observed_bars: int = Field(default=120, gt=0)
    median_amount_20_yuan: int = Field(default=50_000_000, ge=0)
    signal_amount_yuan: int = Field(default=20_000_000, ge=0)
    distance_to_upper_min: float = Field(default=0.02, ge=0, le=1)
    market_return_coverage_min: float = Field(default=0.95, ge=0, le=1)


class SwingEntrySettings(_SwingModel):
    """Next-open entry settings."""

    gap_min: float = Field(default=-0.02, ge=-1, le=1)
    gap_max: float = Field(default=0.02, ge=-1, le=1)
    lot_size: int = Field(default=100, gt=0)
    pool_size: int = Field(default=5, gt=0)
    max_new_positions_per_day: int = Field(default=2, gt=0)
    recycle_same_open_proceeds: bool = False

    @model_validator(mode="after")
    def validate_gap_bounds(self) -> SwingEntrySettings:
        """Ensure the configured entry interval is ordered."""
        if self.gap_min > self.gap_max:
            raise ValueError("swing entry gap_min must not exceed gap_max")
        return self


class SwingPortfolioSettings(_SwingModel):
    """Five万元 account limits."""

    initial_cash_cents: int = Field(default=5_000_000, gt=0)
    max_positions: int = Field(default=4, gt=0)
    per_position_cash_cap_cents: int = Field(default=1_000_000, gt=0)
    per_position_nav_fraction: float = Field(default=0.20, gt=0, le=1)
    max_entry_exposure_fraction: float = Field(default=0.80, gt=0, le=1)
    reserve_nav_fraction: float = Field(default=0.20, ge=0, le=1)


class SwingExitSettings(_SwingModel):
    """Fixed close-decision exit policy."""

    policy_id: Literal["swing_123_v1"] = "swing_123_v1"
    close_stop_return: float = -0.025
    close_take_return: float = 0.04
    no_progress_after_one_night: float = 0.0
    maximum_planned_nights: int = Field(default=3, gt=0)


class SwingCostSettings(_SwingModel):
    """Integer fee and impact assumptions."""

    policy_id: Literal["current_cost_normalized_v1"] = "current_cost_normalized_v1"
    commission_ppm: int = Field(default=300, ge=0)
    minimum_commission_cents: int = Field(default=500, ge=0)
    transfer_ppm: int = Field(default=10, ge=0)
    sell_stamp_ppm: int = Field(default=500, ge=0)
    impact_bps: int = Field(default=10, ge=0)
    stress_impact_bps: tuple[int, int] = (25, 50)
    commission_includes_exchange_and_regulator: bool = True

    @model_validator(mode="after")
    def validate_stress_impacts(self) -> SwingCostSettings:
        """Keep stress impacts non-negative and ordered."""
        if any(value < 0 for value in self.stress_impact_bps):
            raise ValueError("swing stress impacts must be non-negative")
        return self


class SwingMarketGateSettings(_SwingModel):
    """Common market gate applied before new entries."""

    breadth_min: float = Field(default=0.35, ge=0, le=1)
    daily_market_return_min: float = Field(default=-0.02, ge=-1, le=1)


class SwingModelSettings(_SwingModel):
    """Registered future model settings kept separate from the old rank model."""

    recipe: Literal[
        "rule_trend_pullback_v1",
        "linear_pair_v1",
        "lgbm_pair_v1",
        "linear_pair_v2",
        "lgbm_pair_v2",
    ] = "linear_pair_v1"
    train_sessions: int = Field(default=756, gt=0)
    early_stop_sessions: int = Field(default=60, gt=0)
    calibration_sessions: int = Field(default=126, gt=0)
    evaluation_sessions: int = Field(default=60, gt=0)
    minimum_gap_sessions: int = Field(default=4, ge=0)
    date_weight_half_life: int = Field(default=252, gt=0)
    probability_min: float = Field(default=0.58, ge=0, le=1)
    expected_net_return_min: float = Field(default=0.003, ge=-1, le=1)
    calibration_q10_min: float = Field(default=-0.04, ge=-1, le=1)
    calibration_min_trades: int = Field(default=200, ge=0)
    calibration_min_signal_dates: int = Field(default=40, ge=0)
    seed: int = 20260917
    lgbm_learning_rate: float = Field(default=0.03, gt=0)
    lgbm_num_leaves: int = Field(default=15, gt=1)
    lgbm_max_depth: int = Field(default=4, gt=0)
    lgbm_min_data_in_leaf: int = Field(default=1000, gt=0)
    lgbm_max_bin: int = Field(default=63, gt=1)
    lgbm_lambda_l1: float = Field(default=0.0, ge=0)
    lgbm_lambda_l2: float = Field(default=10.0, ge=0)
    lgbm_maximum_rounds: int = Field(default=800, gt=0)
    lgbm_early_stopping_rounds: int = Field(default=50, gt=0)
    lgbm_num_threads: int = Field(default=1, gt=0)


class SwingResearchSettings(_SwingModel):
    """Research evidence thresholds and fixed resampling settings."""

    minimum_oof_sessions: int = Field(default=252, gt=0)
    minimum_oof_trades: int = Field(default=200, ge=0)
    drawdown_budget: float = Field(default=0.12, ge=0, le=1)
    random_control_seeds: int = Field(default=200, gt=0)
    bootstrap_samples: int = Field(default=2_000, gt=0)
    bootstrap_block_sessions: int = Field(default=20, gt=0)
    forward_minimum_sessions: int = Field(default=120, gt=0)
    forward_minimum_trades: int = Field(default=200, ge=0)


class SwingSettings(_SwingModel):
    """Configuration for the independent ``short_swing`` profile."""

    enabled: bool = False
    selector: Literal["rule", "linear", "lgbm", "model"] = "rule"
    contract_id: Literal["short_swing_v1", "swing_round2_20260921"] = "short_swing_v1"
    output_root: Path = Path("outputs/short_swing")
    batch_sessions: int = Field(default=20, gt=0)
    first_signal_date: date = date(2017, 1, 1)
    universe: SwingUniverseSettings = Field(default_factory=SwingUniverseSettings)
    entry: SwingEntrySettings = Field(default_factory=SwingEntrySettings)
    portfolio: SwingPortfolioSettings = Field(default_factory=SwingPortfolioSettings)
    exit: SwingExitSettings = Field(default_factory=SwingExitSettings)
    cost: SwingCostSettings = Field(default_factory=SwingCostSettings)
    market_gate: SwingMarketGateSettings = Field(default_factory=SwingMarketGateSettings)
    model: SwingModelSettings = Field(default_factory=SwingModelSettings)
    research: SwingResearchSettings = Field(default_factory=SwingResearchSettings)


class SwingV3ModelSettings(_SwingModel):
    """Fixed three-fold economic-model window and solver settings."""

    recipe: Literal["daily_balanced_ridge_h2_v1"] = "daily_balanced_ridge_h2_v1"
    alpha: float = Field(default=0.01, gt=0)
    fit_sessions: int = Field(default=756, gt=0)
    calibration_a_sessions: int = Field(default=63, gt=0)
    calibration_b_sessions: int = Field(default=126, gt=0)
    evaluation_sessions: int = Field(default=126, gt=0)
    evaluation_folds: int = Field(default=3, gt=0)
    gap_sessions: int = Field(default=4, gt=0)
    top_k: int = Field(default=5, gt=0)


class SwingV3EvidenceSettings(_SwingModel):
    """Pre-registered gates and uncertainty assumptions for the V3 study."""

    calibration_min_entries: int = 100
    calibration_min_entry_dates: int = 40
    pilot_min_entries: int = 60
    evaluation_min_entries: int = 200
    drawdown_budget: float = 0.12
    bootstrap_samples: int = 5000
    bootstrap_block_sessions: int = 20
    bootstrap_sensitivity_blocks: tuple[int, int] = (10, 40)
    bootstrap_seed: int = 20260924
    one_sided_alpha: float = 0.05
    forward_sessions: int = 120
    forward_min_entries: int = 200


class SwingV3Resources(_SwingModel):
    """Physical budgets that do not change the economic plan identity."""

    max_fit_count: int = 3
    max_account_lineages: int = 11
    max_memory_mib: int = 512
    max_sidecar_gib: int = 2
    run_remaining_folds_by_default: bool = False
    persist_control_full_orders: bool = False


class SwingV3Settings(_SwingModel):
    """Independent disabled-by-default V3 study contract."""

    enabled: bool = False
    contract_id: Literal["swing_economic_v3"] = "swing_economic_v3"
    output_root: Path = Path("outputs/short_swing/v3")
    reference_generation_id: str = "20260922T114859477316Z"
    cutoff: date = date(2026, 9, 4)
    feature_revision: int = 1
    target_revision: int = 1
    policy_revision: int = 1
    exit_mode: Literal["fixed_horizon"] = "fixed_horizon"
    model: SwingV3ModelSettings = Field(default_factory=SwingV3ModelSettings)
    universe: SwingUniverseSettings = Field(default_factory=SwingUniverseSettings)
    entry: SwingEntrySettings = Field(default_factory=SwingEntrySettings)
    exit: SwingExitSettings = Field(
        default_factory=lambda: SwingExitSettings(maximum_planned_nights=2)
    )
    portfolio: SwingPortfolioSettings = Field(default_factory=SwingPortfolioSettings)
    cost: SwingCostSettings = Field(default_factory=SwingCostSettings)
    evidence: SwingV3EvidenceSettings = Field(default_factory=SwingV3EvidenceSettings)
    resources: SwingV3Resources = Field(default_factory=SwingV3Resources)


class AdaptiveShortResources(BaseModel):
    """Runtime controls for independent event research; these do not change strategy parameters."""

    model_config = ConfigDict(extra="forbid")
    warn_seconds: int = Field(default=7200, gt=0)
    pause_rss_bytes: int = Field(default=2 * 1024**3, gt=0)
    warn_output_bytes: int = Field(default=1024**3, gt=0)
    pause_disk_free_bytes: int = Field(default=2 * 1024**3, ge=0)


class CapitalGrowthSettings(AdaptiveShortResources):
    """Operational settings only; versioned economics cannot be overridden here."""

    output_root: Path = Path("outputs/capital_growth_v1")
    pause_rss_bytes: int = Field(default=6 * 1024**3, gt=0)
    training_cache_bytes: int = Field(default=1024**3, ge=0)
    account_path: Path | None = None
    registered_recipe: Path | None = None
    batch_days: int = Field(default=20, ge=1, le=20)
    nightly_start: str = "20:05"
    heavy_stop: str = "07:30"
    terminate_by: str = "07:40"
    publish_by: str = "07:55"


class Settings(BaseSettings):
    """Configure raw-data, dataset, model, and research paths."""

    timezone: str = DEFAULT_TIMEZONE
    platform_modules: PlatformModulesSettings = Field(default_factory=PlatformModulesSettings)
    db_path: Path = Path("data/market.duckdb")
    backup_dir: Path = Path.home() / "mystery_quant_backups"
    dataset_output_dir: Path = Path("outputs/datasets")
    dataset_batch_size: int = 20
    model_output_dir: Path = Path("outputs/models")
    prediction_output_dir: Path = Path("outputs/predictions")
    research_output_dir: Path = Path("outputs/research")
    research_export_batch_days: int = 20
    memory: AdaptiveMemorySettings = Field(default_factory=AdaptiveMemorySettings)
    adaptive_short: AdaptiveShortResources = Field(default_factory=AdaptiveShortResources)
    low_vol: AdaptiveShortResources = Field(default_factory=AdaptiveShortResources)
    capital_growth: CapitalGrowthSettings = Field(default_factory=CapitalGrowthSettings)
    swing: SwingSettings = Field(default_factory=SwingSettings)
    swing_v3: SwingV3Settings = Field(default_factory=SwingV3Settings)
    initial_backfill_date: date = DEFAULT_START_DATE
    final_backfill_date: date | None = None
    request_timeout_seconds: float = 30.0
    max_retries: int = 3
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0
    request_interval_seconds: float = 0.5
    dingtalk_webhook: str | None = None
    dingtalk_secret: str | None = None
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
