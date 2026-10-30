"""Independent saved-event review without database access or raw revalidation."""

from __future__ import annotations

import json
import math
import time
from ast import literal_eval
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from mystery_quant.data.lock import SingleWriterLock
from mystery_quant.dataset.artifacts import file_fingerprint, replace_with_sharing_retry
from mystery_quant.research.adaptive_short_mechanism_statistics import (
    mechanism_summary,
    report_text,
)
from mystery_quant.research.adaptive_short_runtime import atomic_json
from mystery_quant.selection.adaptive_short_contract import AdaptiveIdentityError, validate_id
from mystery_quant.strategies.adaptive_short import effective_price, proxy_costs


def read_json(path: Path) -> dict[str, Any]:
    """Read a saved finite JSON object."""
    return dict(json.loads(path.read_text("utf-8-sig")))


def verify_files(directory: Path, files: dict[str, Any]) -> None:
    """Check consumed files, rejecting paths outside their artifact directory."""
    for name, expected in files.items():
        path = (directory / name).resolve()
        if not path.is_relative_to(directory.resolve()) or not path.is_file():
            raise AdaptiveIdentityError("saved artifact missing or path invalid")
        actual = file_fingerprint(path)
        if actual["sha256"] != expected["sha256"] or actual["size"] != expected.get(
            "size", expected.get("bytes")
        ):
            raise AdaptiveIdentityError("saved artifact content changed")


def load_events(path: Path) -> pd.DataFrame:
    """Keep stock codes and JSON-like fee fields intact during CSV decoding."""
    frame = pd.read_csv(path, float_precision="round_trip", dtype={"ts_code": str})
    for column in ("signal_date", "entry_date", "exit_date"):
        frame[column] = pd.to_datetime(frame[column], errors="raise").dt.date
    return frame


def validate_proxy_events(events: pd.DataFrame) -> None:
    """Recalculate each known return and cost; unknown rows must not carry returns."""
    if events.event_id.isna().any() or events.event_id.duplicated().any():
        raise AdaptiveIdentityError("saved event identity duplicated or missing")
    allowed = {
        "proxy_computable",
        "not_bought",
        "entry_unknown",
        "exit_unknown",
        "path_unknown",
        "label_unknown",
        "exit_blocked",
        "right_censored",
    }
    if not events.status.isin(allowed).all():
        raise AdaptiveIdentityError("saved event status invalid")
    if (
        not events.cost_bp.isin([10, 25]).all()
        or not events.variant.isin(["strategy", "liquidity", "ungated"]).all()
        or not (events.quantity.gt(0) & events.quantity.mod(100).eq(0)).all()
    ):
        raise AdaptiveIdentityError("saved cost scenario, variant or quantity invalid")
    unknown = events.loc[~events.status.eq("proxy_computable")]
    if unknown[["cost_adjusted_proxy", "batch_proxy_contribution"]].notna().any().any():
        raise AdaptiveIdentityError("unknown event has fabricated return")
    for row in events.loc[events.status.eq("proxy_computable")].to_dict("records"):
        for side in ("entry", "exit"):
            expected_price = effective_price(
                int(row[side + "_quote_cents"]),
                int(row["cost_bp"]),
                "buy" if side == "entry" else "sell",
            )
            if expected_price != row[side + "_effective_cents"]:
                raise AdaptiveIdentityError("saved effective price disagrees with impact")
        computed = proxy_costs(
            int(row["entry_quote_cents"]),
            int(row["exit_quote_cents"]),
            Decimal(str(row["entry_factor"])),
            Decimal(str(row["exit_factor"])),
            int(row["entry_effective_cents"]),
            int(row["exit_effective_cents"]),
            int(row["quantity"]),
            row["entry_date"],
            row["exit_date"],
        )
        if row["entry_effective_cents"] > row["limit_cents"]:
            raise AdaptiveIdentityError("saved buy exceeded frozen limit")
        for key, value in computed.items():
            if key == "event_proxy_pnl_yuan" and key not in row:
                continue
            actual = row[key]
            if isinstance(value, dict):
                actual = literal_eval(actual) if isinstance(actual, str) else actual
                agrees = value == actual
            elif isinstance(value, (int, float)):
                agrees = math.isclose(value, float(actual), rel_tol=0, abs_tol=1e-12)
            else:
                agrees = value == actual
            if not agrees:
                raise AdaptiveIdentityError("saved cost or return decomposition disagrees")


def _cross_check(events_path: Path, filename: str, events: pd.DataFrame) -> None:
    other = pd.read_csv(
        events_path / filename, float_precision="round_trip", dtype={"ts_code": str}
    )
    if other.event_id.duplicated().any() or set(other.event_id) != set(events.event_id):
        raise AdaptiveIdentityError("saved cross-file event identity mismatch")
    for column in ("signal_date", "entry_date", "exit_date"):
        if column in other:
            other[column] = pd.to_datetime(other[column]).dt.date
    left, right = events.set_index("event_id"), other.set_index("event_id")
    for column in right.columns:
        if column not in left:
            raise AdaptiveIdentityError("saved cross-file column absent from events")
        a, b = left[column], right[column].reindex(left.index)
        if (
            pd.api.types.is_numeric_dtype(a)
            and pd.api.types.is_numeric_dtype(b)
            and not pd.api.types.is_bool_dtype(a)
            and not pd.api.types.is_bool_dtype(b)
        ):
            agree = (a - b).abs().le(1e-12) | (a.isna() & b.isna())
        else:
            agree = a.eq(b) | (a.isna() & b.isna())
        if not agree.all():
            raise AdaptiveIdentityError("saved cross-file values disagree")


def run_saved_review(source_run: Path, research_id: str, *, project_root: Path) -> dict[str, Any]:
    """Publish a fresh economic report, leaving the stopped source task untouched."""
    validate_id(research_id)
    started = time.monotonic()
    source = source_run.resolve()
    choices = (source, source / ".work/diagnostic", source / "diagnostic")
    work = next((p for p in choices if (p / "checkpoint.json").is_file()), None)
    if work is None:
        raise AdaptiveIdentityError("saved diagnostic checkpoint not found")
    root = project_root / "outputs/adaptive_short_v2" / research_id
    destination, staging = root / "review", root / ".work/review"
    if root.resolve().is_relative_to(source) or source.is_relative_to(root.resolve()):
        raise AdaptiveIdentityError("review output overlaps source")
    with SingleWriterLock(root / "research.lock"):
        if destination.exists() or staging.exists():
            raise AdaptiveIdentityError("saved review refuses overwrite; use a fresh research id")
        state = read_json(work / "checkpoint.json")
        market_files = {"market-cache.csv.gz": state["market"]["files"]["market-cache.csv.gz"]}
        verify_files(work, market_files)
        market = pd.read_csv(work / "market-cache.csv.gz", usecols=["trade_date"])
        calendar = tuple(pd.to_datetime(market.trade_date).dt.date)
        if len(set(calendar)) != len(calendar) or tuple(sorted(calendar)) != calendar:
            raise AdaptiveIdentityError("saved market calendar invalid")
        positions = {day: index for index, day in enumerate(calendar)}
        frames: list[pd.DataFrame] = []
        dates: list[date] = []
        unknown: set[date] = set()
        consumed: dict[str, Any] = {"market": market_files}
        filenames = (
            "events.csv.gz",
            "intents.csv.gz",
            "labels.csv.gz",
            "execution-constraints.csv.gz",
            "cost-proxies.csv.gz",
        )
        for name, block in sorted(state["blocks"].items()):
            folder = work / "blocks" / name
            if not folder.resolve().is_relative_to((work / "blocks").resolve()):
                raise AdaptiveIdentityError("saved block path invalid")
            files = {filename: block["files"][filename] for filename in filenames}
            verify_files(folder, files)
            frame = load_events(folder / "events.csv.gz")
            if len(frame) != block["events"]:
                raise AdaptiveIdentityError("saved block event count mismatch")
            block_dates = tuple(date.fromisoformat(day) for day in block["signal_dates"])
            if any(day.strftime("%Y-%m") != name for day in block_dates):
                raise AdaptiveIdentityError("saved block signal dates mismatch")
            if not frame.signal_date.isin(block_dates).all():
                raise AdaptiveIdentityError("saved event outside block signal dates")
            for row in frame.to_dict("records"):
                offset = positions[row["signal_date"]]
                if pd.notna(row["entry_date"]) and row["entry_date"] != calendar[offset + 1]:
                    raise AdaptiveIdentityError("saved D1 label date mismatch")
                if pd.notna(row["exit_date"]) and row["exit_date"] != calendar[offset + 5]:
                    raise AdaptiveIdentityError("saved D5 label date mismatch")
                if row["price_label_status"] == "known":
                    gross = float(
                        Decimal(str(row["exit_quote_cents"]))
                        * Decimal(str(row["exit_factor"]))
                        / (
                            Decimal(str(row["entry_quote_cents"]))
                            * Decimal(str(row["entry_factor"]))
                        )
                        - 1
                    )
                    if not math.isclose(gross, row["price_repair_label"], rel_tol=0, abs_tol=1e-12):
                        raise AdaptiveIdentityError("saved price label mismatch")
            for filename in filenames[1:]:
                _cross_check(folder, filename, frame)
            frames.append(frame)
            dates.extend(block_dates)
            unknown.update(date.fromisoformat(day) for day in block["unknown_dates"])
            consumed[name] = files
        events = pd.concat(frames, ignore_index=True)
        validate_proxy_events(events)
        metrics = mechanism_summary(events, tuple(sorted(dates)), unknown)
        verification = read_json(work / "source-verification.json")
        sources = {
            "review_kind": "saved_artifacts_only",
            "raw_revalidated_this_review": False,
            "legacy_sources_verified": verification["verified"],
            "legacy_sources_total": verification["total"],
            "months": len(frames),
            "consumed_files": consumed,
            "legacy_terminal_state_unchanged": True,
            "source_run": str(source),
            "source_checkpoint": file_fingerprint(work / "checkpoint.json"),
            "source_verification_record": file_fingerprint(work / "source-verification.json"),
        }
        staging.mkdir(parents=True)
        pd.DataFrame(metrics.pop("date_batches")).to_csv(staging / "date-batches.csv", index=False)
        atomic_json(staging / "metrics.json", metrics)
        atomic_json(staging / "sources.json", sources)
        (staging / "report.md").write_text(
            report_text(metrics, "固定 D1—D5 保存产物复核", sources), "utf-8"
        )
        decision = {
            "execution_status": "completed",
            "research_mode": "fixed_d1_d5_saved_review",
            "research_basis": "adjusted_price_proxy",
            "contract_version": "adaptive_short_v2",
            "research_conclusion": metrics["research_conclusion"],
            "months": len(frames),
            "events": len(events),
            "elapsed_seconds": time.monotonic() - started,
        }
        atomic_json(staging / "decision.json", decision)
        atomic_json(
            staging / "manifest.json",
            {"files": {path.name: file_fingerprint(path) for path in staging.iterdir()}},
        )
        replace_with_sharing_retry(staging, destination)
        return {**decision, "output_dir": str(destination)}
