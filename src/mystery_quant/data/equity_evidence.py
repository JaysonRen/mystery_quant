"""File-only dividend evidence, normalization and verified repository reads."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from mystery_quant.data.exceptions import DataError
from mystery_quant.data.schemas import DIVIDEND_EVIDENCE_SCHEMA as SCHEMA
from mystery_quant.data.source_frames import normalize_source_frame

SAMPLE_CODES = ("000625.SZ", "002117.SZ", "603078.SH", "603348.SH")
COVERAGE = {
    "scope": "fixed_four_stocks_dividend_only_posthoc",
    "all_company_actions_complete": False,
    "absence_proved": False,
    "clear_records": [],
    "cash_and_share_settlement": "not_implemented",
    "historical_signal_input": False,
}


def json_hash(value: Any) -> str:
    """Hash a finite JSON value with a stable representation."""
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()
    ).hexdigest()


def _cell(value: Any) -> Any:
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    raise DataError("unsupported supplier cell type")


def response_packet(frame: pd.DataFrame, code: str, received_at: str) -> dict[str, Any]:
    """Preserve all response columns, row order and duplicates before normalization."""
    if not frame.columns.is_unique or any(not isinstance(c, str) for c in frame.columns):
        raise DataError("invalid supplier column identity")
    return {
        "requested_code": code,
        "received_at": received_at,
        "columns": list(frame.columns),
        "rows": [
            [_cell(value) for value in row] for row in frame.itertuples(index=False, name=None)
        ],
    }


def normalize_packet(packet: dict[str, Any], response_id: str) -> dict[str, Any]:
    """Keep every scheme row and diagnose uncertainty without certifying absence."""
    frame = pd.DataFrame(packet["rows"], columns=packet["columns"])
    typed = frame.copy()
    for name in SCHEMA.date_columns:
        if name in typed:
            typed[name] = typed[name].map(
                lambda value: str(value) if isinstance(value, int) else value
            )
    normalized = normalize_source_frame(typed, SCHEMA)
    original_records = frame.to_dict("records")
    missing = sorted(set(SCHEMA.source_columns) - set(frame.columns))
    records: list[dict[str, Any]] = []
    for index, values in enumerate(normalized.to_dict("records")):
        row = {name: _cell(values[name]) for name in SCHEMA.source_columns}
        issues = []
        for name in SCHEMA.date_columns + SCHEMA.numeric_columns:
            if (
                name in frame
                and _cell(original_records[index][name]) not in (None, "")
                and row[name] is None
            ):
                issues.append("invalid_" + name)
        if row["ts_code"] != packet["requested_code"]:
            issues.append("missing_or_unrequested_code")
        if row["div_proc"] == "实施":
            if row["ex_date"] is None:
                issues.append("missing_ex_date")
            if row["record_date"] is None:
                issues.append("missing_record_date")
        records.append(
            {
                "response_id": response_id,
                "row_index": index,
                "received_at": packet["received_at"],
                "values": row,
                "issues": issues,
            }
        )
    status = "success_empty" if frame.empty else "success_records"
    field_issues = bool(missing or any(row["issues"] for row in records))
    if not frame.empty and field_issues:
        status = "fields_or_dates_insufficient"
    truncated = len(frame) >= 2000
    return {
        "records": records,
        "observation": {
            "ts_code": packet["requested_code"],
            "query_status": status,
            "rows": len(frame),
            "missing_fields": missing,
            "field_status": "insufficient" if field_issues else "available",
            "possible_truncation": truncated,
            "coverage_complete": False,
            "received_at": packet["received_at"],
        },
    }


def build_diagnostics(
    responses: dict[str, dict[str, Any]],
    legacy: list[list[str]],
    calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Audit implemented schemes against the fixed historical register."""
    records, observations = [], []
    for code in SAMPLE_CODES:
        attempts = [row for row in (calls or []) if row["code"] == code]
        if code not in responses:
            observations.append(
                {
                    "ts_code": code,
                    "query_status": "supplier_failed" if attempts else "not_queried",
                    "attempts": len(attempts),
                    "failure_category": attempts[-1].get("category", "interrupted")
                    if attempts
                    else None,
                    "coverage_complete": False,
                }
            )
            continue
        result = normalize_packet(responses[code], code)
        records.extend(result["records"])
        observations.append({**result["observation"], "attempts": len(attempts)})
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in records:
        values = row["values"]
        if (
            values["div_proc"] == "实施"
            and values["ex_date"]
            and values["ts_code"] in SAMPLE_CODES
            and not row["issues"]
        ):
            groups.setdefault((values["ex_date"], values["ts_code"]), []).append(row)
    present, conflicts, duplicates = [], [], []
    terms = (
        "record_date",
        "pay_date",
        "div_listdate",
        "stk_div",
        "stk_bo_rate",
        "stk_co_rate",
        "cash_div",
        "cash_div_tax",
        "base_date",
        "base_share",
    )
    for key, rows in sorted(groups.items()):
        signatures = {json_hash({name: row["values"][name] for name in terms}) for row in rows}
        if len(signatures) > 1:
            conflicts.append({"event": list(key), "row_indices": [r["row_index"] for r in rows]})
        else:
            values = rows[0]["values"]
            if any(
                (values[name] or 0) > 0
                for name in ("stk_div", "stk_bo_rate", "stk_co_rate", "cash_div", "cash_div_tax")
            ):
                present.append(list(key))
            if len(rows) > 1:
                duplicates.append({"event": list(key), "rows": len(rows)})
    old = {tuple(row) for row in legacy if row[1] in SAMPLE_CODES}
    found = {tuple(row) for row in present}
    return {
        "normalized_events": {"records": records},
        "observations": {"queries": observations},
        "coverage": COVERAGE,
        "audit": {
            "known_events": present,
            "legacy_match_scope": "code_and_ex_date_only_legacy_has_no_settlement_terms",
            "matched_legacy": [list(row) for row in sorted(old & found)],
            "unmatched_legacy": [list(row) for row in sorted(old - found)],
            "new_events": [list(row) for row in sorted(found - old)],
            "conflicts": conflicts,
            "duplicates": duplicates,
            "gaps": [
                "dividend_not_all_company_actions",
                "no_absence_evidence",
                "registration_eligibility_not_settled",
                "cash_tax_fractional_shares_not_settled",
                "payment_and_share_arrival_not_settled",
                "unqueried_stocks_and_dates_unknown",
            ],
        },
    }


def read_equity_evidence(manifest_path: Path) -> dict[str, Any]:
    """Verify the entire completed file package, then recompute its evidence semantics."""
    try:
        path = manifest_path.resolve(strict=True)
        directory = path.parent
        if path.stat().st_size > 1024**2:
            raise ValueError
        artifacts = [p for p in directory.rglob("*") if p.is_file()]
        if sum(p.stat().st_size for p in artifacts) > 100 * 1024**2:
            raise ValueError
        manifest = json.loads(path.read_text("utf-8"))
        if path.name != "manifest.json" or manifest["format"] != "adaptive_short_equity_v1":
            raise ValueError
        files = manifest["files"]
        actual = {p.relative_to(directory).as_posix() for p in artifacts}
        if actual != set(files) | {"manifest.json"}:
            raise ValueError
        for name, expected in files.items():
            item = directory / name
            if item.is_symlink() or not item.resolve().is_relative_to(directory):
                raise ValueError
            content = item.read_bytes()
            if expected != {
                "sha256": hashlib.sha256(content).hexdigest(),
                "bytes": len(content),
                "size": len(content),
            }:
                raise ValueError
        request = json.loads((directory / "request.json").read_text("utf-8"))
        if (
            request["identity"] != manifest["identity"]
            or request["contract"]["codes"] != list(SAMPLE_CODES)
            or request["contract"]["source"] != "tushare.dividend"
            or request["contract"]["fields"] != list(SCHEMA.source_columns)
            or json_hash(request["contract"]) != request["identity"]["contract"]
            or json_hash(request["legacy"]) != request["contract"]["legacy_identity"]
        ):
            raise ValueError
        responses = {
            code: json.loads((directory / "responses" / (code + ".json")).read_text("utf-8"))
            for code in SAMPLE_CODES
            if (directory / "responses" / (code + ".json")).exists()
        }
        if any(packet["requested_code"] != code for code, packet in responses.items()):
            raise ValueError
        legacy = request["legacy"]["present"]
        calls = json.loads((directory / "query-attempts.json").read_text("utf-8"))["calls"]
        if len(calls) > 12 or any(row["code"] not in SAMPLE_CODES for row in calls):
            raise ValueError
        if any(sum(row["code"] == code for row in calls) > 3 for code in SAMPLE_CODES):
            raise ValueError
        diagnostics = build_diagnostics(responses, legacy, calls)
        for name, expected in diagnostics.items():
            if json.loads((directory / (name + ".json")).read_text("utf-8")) != expected:
                raise ValueError
        decision = json.loads((directory / "decision.json").read_text("utf-8"))
        if decision["execution_status"] != "completed" or decision["can_start_probe"]:
            raise ValueError
        return {
            "present": diagnostics["audit"]["known_events"],
            "coverage": diagnostics["coverage"],
            "audit": diagnostics["audit"],
            "identity": {
                "manifest_path": str(path),
                "manifest_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "source_identity": request["identity"],
                "coverage": COVERAGE,
            },
        }
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        raise DataError("equity evidence package verification failed") from exc
