"""Explicit factor evidence policies; precision tolerance never settles equities."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from mystery_quant.strategies.surge_v2_policy import SurgeV2BarEvent

STRICT_FACTOR_POLICY = "strict_factor_v1"
PRECISION_FACTOR_POLICY = "precision_noise_v1"
FactorEvidence = Literal["unchanged", "assumed_precision_noise", "unknown"]


def validate_factor_policy(policy: str) -> None:
    """Reject unsupported execution policy identities."""
    if policy not in (STRICT_FACTOR_POLICY, PRECISION_FACTOR_POLICY):
        raise ValueError("unsupported surge factor policy")


def assess_factor_evidence(
    anchor: Decimal | None, bar: SurgeV2BarEvent | None, policy: str
) -> FactorEvidence:
    """Compare against a fixed signal anchor using only this session's evidence.

    Args:
        anchor: Fixed positive factor; never advanced after an ignored difference.
        bar: Current close evidence, including event and reference-price status.
        policy: Explicit strict or frozen precision-noise execution policy.

    Returns:
        Unchanged, assumed noise, or unknown; never a settlement determination.
    """
    validate_factor_policy(policy)
    current = bar.adj_factor if bar is not None else None
    if any(value is None or not value.is_finite() or value <= 0 for value in (anchor, current)):
        return "unknown"
    assert anchor is not None and current is not None and bar is not None
    if policy == PRECISION_FACTOR_POLICY and bar.corporate_action_status != "clear":
        return "unknown"
    if anchor == current:
        return "unchanged"
    if policy == STRICT_FACTOR_POLICY or bar.reference_price_status != "unchanged":
        return "unknown"
    delta = abs(current - anchor)
    if (
        delta <= Decimal("0.0005")
        and delta / anchor <= Decimal("0.0005")
        and anchor.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        == current.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
    ):
        return "assumed_precision_noise"
    return "unknown"


def factor_window_known(
    anchor: Decimal | None, bars: Sequence[SurgeV2BarEvent | None], policy: str
) -> list[bool]:
    """Keep precision-policy uncertainty sticky throughout an observation window."""
    known = []
    unresolved = False
    for bar in bars:
        valid = assess_factor_evidence(anchor, bar, policy) != "unknown"
        unresolved |= not valid
        known.append(valid and (policy == STRICT_FACTOR_POLICY or not unresolved))
    return known
