"""Fixed-endpoint V2 entry sharing monthly infrastructure with dynamic research."""

from __future__ import annotations

from typing import Any

from mystery_quant.data.repository import DataRepository
from mystery_quant.research.adaptive_short_probe import run_adaptive_short


def run_mechanism(repository: DataRepository, research_id: str, **kwargs: Any) -> dict[str, Any]:
    """Run fixed D1/D5 evaluation without enabling legacy continuation contracts."""
    return run_adaptive_short(repository, research_id, research_mode="fixed_d1_d5", **kwargs)
