"""Freeze a job handoff without opening raw data or starting a research task."""

from __future__ import annotations

from pathlib import Path

from mystery_quant.research.adaptive_short_probe import code_identity
from mystery_quant.research.adaptive_short_runtime import atomic_json
from mystery_quant.selection.adaptive_short_contract import (
    frozen_contract,
    load_registered_evidence,
)


def main() -> None:
    """Record the single approved research ID, sources and scripts for manual jobs."""
    root = Path(__file__).resolve().parents[1]
    handoff = root / "outputs/adaptive_short_v1/adaptive-short-20261013-v1-r2/handoff"
    request = handoff / "frozen-request.json"
    if request.exists():
        raise FileExistsError("frozen handoff refuses overwrite")
    atomic_json(
        request,
        {
            "research_id": "adaptive-short-20261013-v1-r2",
            "contract": frozen_contract(root, load_registered_evidence(root)),
            "code": code_identity(root),
            "raw_identity": "registered_in_preflight",
            "engineering_acceptance": "pending_user_full_checks",
            "real_probe": "not_started",
        },
    )


if __name__ == "__main__":
    main()
