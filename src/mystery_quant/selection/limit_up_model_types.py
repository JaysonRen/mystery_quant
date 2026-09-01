"""Configuration and result value objects for the v1 model workflow."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mystery_quant.selection.limit_up_hardware import HardwareProfile
from mystery_quant.selection.limit_up_metrics import RankingMetrics, TradeMetrics
from mystery_quant.selection.limit_up_portfolio import (
    DEFAULT_EXECUTION_COSTS,
    STAGGERED_SLOTS,
    ExecutionCosts,
    ExecutionMode,
)
from mystery_quant.selection.limit_up_split_types import PreparedSplits, TrainMode

__all__ = (
    "ExecutionCosts",
    "ExecutionMode",
    "OverwriteDecision",
    "PredictResult",
    "TrainConfig",
    "TrainResult",
)


@dataclass(frozen=True)
class TrainConfig:
    """Filesystem and split settings for one training run."""

    history_path: Path
    output_dir: Path
    train_end: date
    valid_end: date
    weekly: bool
    quick: bool
    top_k: int
    weekly_valid_days: int
    max_positions: int = 3
    account_capital_cny: float = 50_000.0
    execution_costs: ExecutionCosts = DEFAULT_EXECUTION_COSTS
    full: bool = False
    booster_params: dict[str, object] | None = None
    num_boost_round: int | None = None
    early_stopping_rounds: int | None = None
    show_progress: bool = True
    hardware_profile: str = "auto"
    hardware: HardwareProfile | None = None
    recipe: str = "rank_v1"
    prepared_splits: PreparedSplits | None = None
    execution_mode: ExecutionMode = STAGGERED_SLOTS


@dataclass(frozen=True)
class OverwriteDecision:
    """Posterior comparison between a new model and the saved current model."""

    accepted: bool
    reason: str
    new_precision_at_k: float
    old_precision_at_k: float | None
    new_hit_rate_at_k: float
    old_hit_rate_at_k: float | None
    precision_delta_lower_bound: float | None = None
    new_basket_win_rate: float | None = None
    old_basket_win_rate: float | None = None
    net_return_delta_lower_bound: float | None = None

    def as_dict(self) -> dict[str, object]:
        """Return JSON-serializable overwrite fields."""
        return {
            "accepted": self.accepted,
            "reason": self.reason,
            "new_precision_at_k": self.new_precision_at_k,
            "old_precision_at_k": self.old_precision_at_k,
            "new_hit_rate_at_k": self.new_hit_rate_at_k,
            "old_hit_rate_at_k": self.old_hit_rate_at_k,
            "precision_delta_lower_bound": self.precision_delta_lower_bound,
            "new_basket_win_rate": self.new_basket_win_rate,
            "old_basket_win_rate": self.old_basket_win_rate,
            "net_return_delta_lower_bound": self.net_return_delta_lower_bound,
        }


@dataclass(frozen=True)
class TrainResult:
    """Summary of one training run and the artifact that was written."""

    mode: TrainMode
    overwrite: OverwriteDecision
    train_rows: int
    train_positives: int
    valid_rows: int
    valid_positives: int
    test_rows: int
    test_positives: int
    best_iteration: int
    valid_metrics: RankingMetrics
    test_metrics: RankingMetrics | None
    valid_trade_metrics: TradeMetrics
    test_trade_metrics: TradeMetrics | None
    valid_auc: float | None
    valid_average_precision: float | None
    model_path: Path
    meta_path: Path
    feature_importance_top20: tuple[tuple[str, float], ...]
    hardware_name: str
    available_ram_bytes: int
    num_threads: int
    max_bin: int
    num_leaves: int
    train_rows_full: int
    negative_per_positive: int | None
    refit_performed: bool
    full: bool
    elapsed_seconds: float


@dataclass(frozen=True)
class PredictResult:
    """Summary of one daily Top-k export."""

    signal_date: date | None
    rows: int
    selected_rows: int
    actionable_rows: int
    output_path: Path
    codes: tuple[str, ...]
