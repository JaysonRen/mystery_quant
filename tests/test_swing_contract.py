from pathlib import Path

import pytest
from pydantic import ValidationError

from mystery_quant.config import SwingSettings, get_local_settings
from mystery_quant.selection.swing_contract import (
    SWING_BASE_FEATURE_COLUMNS,
    SWING_CONTRACT_ID,
    SWING_CORPORATE_ACTION_MODE,
    SWING_COST_POLICY_ID,
    SWING_EXECUTION_ID,
    SWING_EXIT_POLICY_ID,
    SWING_FEATURE_REVISION,
    SWING_LABEL_REVISION,
    SWING_MISSINGNESS_COLUMNS,
    SWING_PRICE_MODE,
    swing_contract_hash,
    swing_contract_identity,
)


def test_swing_identity_and_feature_order_are_fixed() -> None:
    identity = swing_contract_identity().as_dict()

    assert identity == {
        "contract_id": SWING_CONTRACT_ID,
        "feature_revision": SWING_FEATURE_REVISION,
        "label_revision": SWING_LABEL_REVISION,
        "execution_id": SWING_EXECUTION_ID,
        "exit_policy_id": SWING_EXIT_POLICY_ID,
        "cost_policy_id": SWING_COST_POLICY_ID,
        "price_mode": SWING_PRICE_MODE,
        "corporate_action_mode": SWING_CORPORATE_ACTION_MODE,
    }
    assert len(SWING_BASE_FEATURE_COLUMNS) == 28
    assert len(set(SWING_BASE_FEATURE_COLUMNS)) == 28
    assert SWING_MISSINGNESS_COLUMNS == (
        "missing_turnover_rate",
        "missing_log_circ_mv",
    )


def test_contract_hash_is_stable_and_excludes_operational_values() -> None:
    baseline = swing_contract_hash()
    settings = SwingSettings(enabled=True, output_root=Path("elsewhere"))

    assert baseline == swing_contract_hash()
    assert baseline == swing_contract_hash(settings)
    assert baseline == swing_contract_hash(
        {"enabled": True, "output_root": "elsewhere", "batch_sessions": 1}
    )
    assert baseline == swing_contract_hash(
        {"runtime_at": "2026-09-17T12:00:00Z", "model_path": "weights.bin"}
    )
    assert baseline == swing_contract_hash({"run_date": "2026-09-17", "execution_at": "now"})
    assert baseline != swing_contract_hash({"entry": {"gap_min": -0.03}})
    assert baseline != swing_contract_hash({"cost": {"impact_bps": 20}})
    assert baseline != swing_contract_hash({"first_signal_date": "2018-01-01"})


def test_swing_settings_defaults_and_nested_unknown_fields_are_strict() -> None:
    settings = get_local_settings().swing

    assert settings.enabled is False
    assert settings.entry.gap_min == pytest.approx(-0.02)
    assert settings.portfolio.initial_cash_cents == 5_000_000
    assert settings.cost.impact_bps == 10
    assert settings.model.expected_net_return_min == pytest.approx(0.003)

    with pytest.raises(ValidationError):
        SwingSettings.model_validate({"entry": {"not_a_contract_field": 1}})


def test_new_business_modules_do_not_cross_into_provider_or_database_layers() -> None:
    root = Path(__file__).parents[1] / "src" / "mystery_quant"
    modules = [
        root / "selection" / "swing_contract.py",
        root / "strategies" / "swing_policy.py",
        *sorted((root / "backtest").glob("*.py")),
    ]

    for module in modules:
        source = module.read_text(encoding="utf-8").casefold()
        assert "tushare" not in source
        assert "duckdb" not in source
