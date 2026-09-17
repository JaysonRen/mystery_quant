"""Verified export-to-evaluation entry point retaining independent run evidence."""

from __future__ import annotations

import json
from pathlib import Path
from time import perf_counter

from mystery_quant.research.artifacts import (
    file_identity,
    new_research_directory,
    source_identities,
    write_record,
)
from mystery_quant.research.workflow import run_short_holding_research


def evaluate_export(input_dir: Path, output_root: Path) -> Path:
    """Verify an exported bundle and evaluate fixed rules into a fresh run directory.

    Args:
        input_dir: Successful repository export with file identities and contract.
        output_root: Outputs-only parent for unique runs.

    Returns:
        Independent run directory containing immutable input identities and reports.
        No input, database, model or previous run is modified.

    Raises:
        ValueError: Incomplete export or changed input files.
        OSError: Missing input or output failure.
    """
    started = perf_counter()
    manifest = json.loads((input_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "succeeded":
        raise ValueError("research export is not complete")
    identities = manifest.get("files", [])
    required = {"features.csv", "prices.csv", "calendar.csv", "periods.csv", "contract.json"}
    if not required.issubset({item["name"] for item in identities}):
        raise ValueError("research export is missing required identities")
    for item in identities:
        name = item["name"]
        if Path(name).name != name or file_identity(input_dir / name) != item:
            raise ValueError("research export file identity mismatch")
    destination = new_research_directory(output_root, "run")
    record: dict[str, object] = {
        "status": "running",
        "inputs": identities,
        "export_manifest": file_identity(input_dir / "manifest.json"),
        "source_code": source_identities(),
    }
    write_record(destination / "run.json", record)
    (destination / "contract.json").write_bytes((input_dir / "contract.json").read_bytes())
    try:
        run_short_holding_research(
            input_dir / "features.csv",
            input_dir / "prices.csv",
            destination,
            use_rules=True,
            periods_csv=input_dir / "periods.csv",
            calendar_csv=input_dir / "calendar.csv",
        )
        record.update(
            status="succeeded",
            elapsed_seconds=perf_counter() - started,
            outputs=[
                file_identity(path)
                for path in sorted(destination.iterdir())
                if path.name != "run.json"
            ],
        )
        write_record(destination / "run.json", record)
    except Exception as exc:
        # 仅记录自身失败类型，防止把不完整报告当作已验收运行
        record.update(
            status="failed", error_type=type(exc).__name__, elapsed_seconds=perf_counter() - started
        )
        write_record(destination / "run.json", record)
        raise
    return destination
