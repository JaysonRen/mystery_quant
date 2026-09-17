"""Frozen short-holding research identity and independent output records."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pandas as pd

CONTRACT_REVISION = 1
PERIODS = (
    ("diagnosis", "2017-01-01", "2022-12-31"),
    ("verification", "2023-01-01", "2024-12-31"),
    ("final", "2025-01-01", "2026-09-10"),
)


def research_contract() -> dict[str, object]:
    """Return the frozen, non-optimized first-round research assumptions."""
    return {
        "revision": CONTRACT_REVISION,
        "frozen_at": "2026-09-15",
        "data_cutoff": "2026-09-10",
        "periods": PERIODS,
        "primary": {"holding_days": 2, "group": "front5", "cost_rate": 0.003},
        "auxiliary_holding_days": [1, 3],
        "cost_rates": [0.001, 0.003, 0.005],
        "entry_premiums": [0.0, 0.0025, 0.005],
        "rules": ["turnover_rate_free", "limit_up_count_10d", "equal_rank", "random"],
        "random_seed": 20260915,
        "universe": (
            "observed SH/SZ A-share daily rows; positive close and "
            "published positive limits; confirmed non-ST only"
        ),
        "unknown_st": (
            "retained in universe audit, excluded from primary ranking; never assumed non-ST"
        ),
        "security_snapshot": (
            "no current status or listing-age filter; retain delisted historical rows"
        ),
        "new_stock": (
            "no age threshold; incomplete 10-session factor remains unknown and ranks last"
        ),
        "limit_count": (
            "10 market sessions including T; missing bars/quotes unknown; no suspension compression"
        ),
        "absence": (
            "latest successful partition audit permits negative event "
            "inference; raw positive events retained"
        ),
        "suspension": (
            "S with blank timing is full-day; intraday S is not "
            "full-day; unknown types stay unknown"
        ),
        "calendar": (
            "explicit frozen raw daily market dates; not an "
            "independently verified exchange calendar"
        ),
        "boundary": "all horizons use common T+4 boundary exclusion",
        "continuation": {
            "primary_mean_net_return_lower_95": "> 0",
            "primary_win_lift_vs_random_lower_95": "> 0",
            "verification_and_final_direction": (
                "positive in both; missing stages mean insufficient evidence"
            ),
            "resampling": (
                "paired moving blocks of 5 market sessions; 1000 replicates; seed 20260915"
            ),
            "required_sensitivities": (
                "50bp, +25/+50bp entry, incomplete-as-nonhit reported without deletion"
            ),
            "decision": "manual research decision; no automatic promotion",
        },
        "limitations": [
            "final period previously explored; not unseen holdout",
            "retrospective raw snapshots, not historical ingestion-time proof",
            "no portfolio, orders, annualization or model training",
        ],
    }


def file_identity(path: Path) -> dict[str, object]:
    """Hash a file in bounded memory without reading configuration or secrets."""
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"name": path.name, "bytes": path.stat().st_size, "sha256": digest}


def write_record(path: Path, values: object) -> None:
    """Write UTF-8 JSON research metadata; caller supplies nonsecret values only."""
    path.write_text(
        json.dumps(values, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
    )


def new_research_directory(root: Path, prefix: str) -> Path:
    """Create an independent outputs-only run directory without replacing old results."""
    root = root.resolve()
    if not root.is_relative_to(Path("outputs").resolve()):
        raise ValueError("research output must be inside outputs")
    name = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:8]
    destination = root / f"{prefix}-{name}"
    destination.mkdir(parents=True, exist_ok=False)
    return destination


def write_contract_files(destination: Path) -> None:
    """Save the frozen assumptions and interval CSV alongside research input files."""
    write_record(destination / "contract.json", research_contract())
    pd.DataFrame(PERIODS, columns=["period", "start_date", "end_date"]).to_csv(
        destination / "periods.csv", index=False
    )


def source_identities() -> list[dict[str, object]]:
    """Fingerprint only research and directly used source modules, never .env."""
    root = Path(__file__).resolve().parents[1]
    paths = sorted((root / "research").glob("*.py"))
    paths += [
        root / "factors" / "platform_features.py",
        root / "data" / "repository.py",
        root / "data" / "repository_queries.py",
        root / "selection" / "dataset_contract.py",
    ]
    return [{**file_identity(path), "name": path.relative_to(root).as_posix()} for path in paths]
