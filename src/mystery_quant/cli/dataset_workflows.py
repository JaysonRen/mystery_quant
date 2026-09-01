"""Unified limit-up dataset CLI workflow."""

from __future__ import annotations

import typer

from mystery_quant.cli.presentation import (
    echo_dataset_failure,
    echo_dataset_result,
    echo_v2_dataset_result,
)
from mystery_quant.config import get_settings, resolve_project_path
from mystery_quant.data.exceptions import DataError
from mystery_quant.data.repository import DuckDBRepository
from mystery_quant.data.storage import DuckDBStorage
from mystery_quant.selection.limit_up_dataset import DATASET_VERSION
from mystery_quant.selection.limit_up_v2 import DATASET_VERSION as V2_DATASET_VERSION
from mystery_quant.selection.limit_up_v2_workflow import build_dataset as build_v2_dataset
from mystery_quant.selection.limit_up_workflow import LimitUpDatasetWorkflow


def register_dataset_workflow_commands(dataset_app: typer.Typer) -> None:
    """Register the canonical derived-dataset command."""

    @dataset_app.command("build")
    def build_dataset_command() -> None:
        """Update history_dataset.csv and rebuild daily.csv."""
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        output_dir = resolve_project_path(settings.dataset_output_dir) / DATASET_VERSION
        try:
            result = LimitUpDatasetWorkflow(
                repository,
                batch_size=settings.dataset_batch_size,
                buy_commission_rate=settings.trade_buy_commission_rate,
                sell_commission_rate=settings.trade_sell_commission_rate,
                sell_stamp_tax_rate=settings.trade_sell_stamp_tax_rate,
                transfer_fee_rate=settings.trade_transfer_fee_rate,
                holding_trading_days=settings.model_holding_trading_days,
                target_net_return=settings.model_target_net_return,
                show_progress=True,
            ).run(output_dir)
        except (DataError, OSError, ValueError) as exc:
            echo_dataset_failure(exc)
            raise typer.Exit(code=1) from exc
        echo_dataset_result(result)

    @dataset_app.command("build-v2")
    def build_v2_dataset_command() -> None:
        """Rebuild the pure T+1 effective-limit-up ranking dataset."""
        settings = get_settings()
        repository = DuckDBRepository(DuckDBStorage.from_settings(settings))
        output_dir = resolve_project_path(settings.dataset_output_dir) / V2_DATASET_VERSION
        shared_cache_dir = (
            resolve_project_path(settings.model_output_dir) / DATASET_VERSION / "cache"
        )
        try:
            result = build_v2_dataset(
                repository,
                output_dir,
                batch_size=settings.dataset_batch_size,
                shared_cache_dir=shared_cache_dir,
            )
        except (DataError, OSError, ValueError) as exc:
            echo_dataset_failure(exc)
            raise typer.Exit(code=1) from exc
        echo_v2_dataset_result(result, output_dir)
