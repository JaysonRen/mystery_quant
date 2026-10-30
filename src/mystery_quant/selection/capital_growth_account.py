"""Manual broker CSV ingestion; suggestions never become assumed real fills."""

from __future__ import annotations

import hashlib
import io
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast

import pandas as pd

from mystery_quant.dataset.capital_growth_artifacts import read_json, write_json
from mystery_quant.selection.capital_growth_contract import TZ, GrowthError, validate_id

ACCOUNT_COLUMNS = {
    "account": (
        "account_id",
        "as_of_date",
        "captured_at",
        "cash_total_yuan",
        "cash_available_yuan",
        "reported_nav_yuan",
        "net_external_flow_yuan",
        "reconcile_note",
        "risk_action",
    ),
    "positions": (
        "ts_code",
        "quantity",
        "sellable_quantity",
        "cost_price_yuan",
        "first_entry_date",
    ),
    "fills": (
        "fill_id",
        "order_id",
        "executed_at",
        "ts_code",
        "side",
        "quantity",
        "price_yuan",
        "commission_yuan",
        "transfer_fee_yuan",
        "stamp_tax_yuan",
    ),
    "orders": (
        "order_id",
        "ts_code",
        "side",
        "submitted_at",
        "limit_price_yuan",
        "remaining_quantity",
        "reserved_cash_yuan",
        "status",
    ),
}


def create_account_template(directory: Path, account_id: str, as_of: date) -> Path:
    """Create empty broker input forms without inventing assets or overwriting facts."""
    validate_id(account_id)
    directory.mkdir(parents=True, exist_ok=False)
    for name, columns in ACCOUNT_COLUMNS.items():
        rows = []
        if name == "account":
            row = dict.fromkeys(columns, "")
            row.update(account_id=account_id, as_of_date=as_of.isoformat(), risk_action="none")
            rows.append(row)
        pd.DataFrame(rows, columns=columns).to_csv(
            directory / f"{name}.csv", index=False, encoding="utf-8-sig"
        )
    return directory


def money(value: str, *, missing: bool = False) -> int | None:
    """Parse exact yuan amounts; missing actual fees remain unknown."""
    if missing and not value:
        return None
    number = Decimal(value)
    scaled = number * 100
    if not number.is_finite() or scaled != scaled.to_integral_value():
        raise GrowthError("amount must be finite whole cents")
    return int(scaled)


def integer(value: str) -> int:
    """Reject fractional, signed-negative and nonfinite quantities."""
    number = Decimal(value)
    if not number.is_finite() or number < 0 or number != number.to_integral_value():
        raise GrowthError("invalid integer quantity")
    return int(number)


def timestamp(value: str) -> datetime:
    """Require an explicit timezone for manual capture and execution timestamps."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise GrowthError("timestamp requires timezone")
    return parsed.astimezone(TZ)


def _code(value: str) -> None:
    import re

    if not re.fullmatch(r"(?:00\d{4}|30\d{4})\.SZ|(?:60\d{4}|68\d{4})\.SH", value):
        raise GrowthError("unsupported stock code")


def load_account(
    directory: Path,
    run_dir: Path,
    as_of: date,
    accepted_root: Path,
    quotes: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Capture four original CSVs and validate against the last accepted snapshot.

    Returns facts plus errors. Only ``accept_account`` may update an accepted pointer,
    after current quotes have also been checked.
    """
    result: dict[str, Any] = {
        "status": "unavailable",
        "errors": [],
        "deviations": [],
        "sources": {},
        "positions": [],
        "fills": [],
        "orders": [],
        "fees_complete": True,
    }
    originals = run_dir / "account-input"
    originals.mkdir(parents=True, exist_ok=True)
    tables: dict[str, list[dict[str, str]]] = {}
    try:
        for name, columns in ACCOUNT_COLUMNS.items():
            payload = (directory / f"{name}.csv").read_bytes()
            (originals / f"{name}.csv").write_bytes(payload)
            result["sources"][name] = {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
            frame = pd.read_csv(
                io.StringIO(payload.decode("utf-8-sig")), dtype=str, keep_default_na=False
            )
            if tuple(frame.columns) != columns:
                raise GrowthError("manual CSV column mismatch")
            tables[name] = cast(list[dict[str, str]], frame.to_dict("records"))
        if len(tables["account"]) != 1:
            raise GrowthError("manual account must contain one row")
        account = tables["account"][0]
        account_id = validate_id(account["account_id"])
        previous_path = accepted_root / account_id / "accepted" / "current.json"
        previous = read_json(previous_path) if previous_path.exists() else None
        day = date.fromisoformat(account["as_of_date"])
        captured = timestamp(account["captured_at"])
        if day != as_of or captured < datetime.combine(day, time(15), TZ):
            raise GrowthError("manual account stale or inconsistent")
        total, available, nav, external = (
            money(account[k])
            for k in (
                "cash_total_yuan",
                "cash_available_yuan",
                "reported_nav_yuan",
                "net_external_flow_yuan",
            )
        )
        assert (
            total is not None and available is not None and nav is not None and external is not None
        )
        if not 0 <= available <= total or nav < total or nav <= 0:
            raise GrowthError("invalid manual cash or NAV")
        action, note = account["risk_action"], account["reconcile_note"]
        if action not in ("none", "keep_paused", "resume_after_review"):
            raise GrowthError("invalid manual risk action")
        if action == "resume_after_review" and not note.strip():
            raise GrowthError("risk review reason required")
        positions: dict[str, dict[str, Any]] = {}
        for source in tables["positions"]:
            code = source["ts_code"]
            _code(code)
            if code in positions:
                raise GrowthError("duplicate manual position")
            q, sellable = integer(source["quantity"]), integer(source["sellable_quantity"])
            if sellable > q or date.fromisoformat(source["first_entry_date"]) > day:
                raise GrowthError("invalid manual position availability")
            cost = money(source["cost_price_yuan"])
            if cost is None or cost < 0:
                raise GrowthError("invalid manual cost price")
            positions[code] = {
                **source,
                "quantity": q,
                "sellable_quantity": sellable,
                "cost_price_cents": cost,
                "next_sellable_quantity": sellable,
            }
        if len([p for p in positions.values() if p["quantity"] > 0]) > 5:
            result["deviations"].append("more_than_five_positions")
        fills: dict[str, dict[str, Any]] = {}
        for source in tables["fills"]:
            code = source["ts_code"]
            _code(code)
            if not source["fill_id"] or source["side"] not in ("buy", "sell"):
                raise GrowthError("invalid manual fill")
            executed = timestamp(source["executed_at"])
            if executed.date() > day or executed > captured:
                raise GrowthError("future manual fill")
            clock = executed.strftime("%H:%M")
            if not ("09:30" <= clock <= "10:30" or "14:00" <= clock <= "15:00"):
                result["deviations"].append("fill_outside_windows")
            q = integer(source["quantity"])
            price = money(source["price_yuan"])
            costs = [
                money(source[k], missing=True)
                for k in ("commission_yuan", "transfer_fee_yuan", "stamp_tax_yuan")
            ]
            if q <= 0 or price is None or price <= 0 or any(c is not None and c < 0 for c in costs):
                raise GrowthError("invalid manual fill amounts")
            result["fees_complete"] &= all(c is not None for c in costs)
            row = {**source, "quantity": q, "price_cents": price, "fee_cents": costs}
            if source["fill_id"] in fills and fills[source["fill_id"]] != row:
                raise GrowthError("conflicting duplicate fill id")
            fills[source["fill_id"]] = row
        orders: dict[str, dict[str, Any]] = {}
        for source in tables["orders"]:
            _code(source["ts_code"])
            if source["side"] not in ("buy", "sell") or source["status"] not in (
                "open",
                "partial",
                "pending_cancel",
                "cancelled",
                "filled",
                "rejected",
            ):
                raise GrowthError("invalid manual order status")
            if not source["order_id"] or source["order_id"] in orders:
                raise GrowthError("duplicate manual order id")
            submitted = timestamp(source["submitted_at"])
            if submitted.date() > day or submitted > captured:
                raise GrowthError("future manual order")
            remaining = integer(source["remaining_quantity"])
            reserved = money(source["reserved_cash_yuan"])
            limit = money(source["limit_price_yuan"])
            if reserved is None or reserved < 0 or limit is None or limit <= 0:
                raise GrowthError("invalid reserved cash")
            orders[source["order_id"]] = {
                **source,
                "remaining_quantity": remaining,
                "reserved_cash_cents": reserved,
                "limit_cents": limit,
            }
        for fill_row in fills.values():
            linked = orders.get(fill_row["order_id"]) or (
                previous.get("known_orders", {}).get(fill_row["order_id"]) if previous else None
            )
            if linked is None:
                raise GrowthError("manual fill order confirmation missing")
            if linked["ts_code"] != fill_row["ts_code"] or linked["side"] != fill_row["side"]:
                raise GrowthError("manual fill order conflict")
        reserved = sum(
            o["reserved_cash_cents"]
            for o in orders.values()
            if o["status"] in ("open", "partial", "pending_cancel")
        )
        if reserved > total - available + 1:
            raise GrowthError("order reserves exceed broker cash freeze")
        adjustments: dict[str, Any] = {}
        known_fills = dict(previous.get("known_fills", {})) if previous else {}
        fee_correction = 0
        fee_columns = {"commission_yuan", "transfer_fee_yuan", "stamp_tax_yuan", "fee_cents"}
        for fill_id, fill_row in fills.items():
            if fill_id in known_fills and known_fills[fill_id] != fill_row:
                old = known_fills[fill_id]
                if any(old[k] != v for k, v in fill_row.items() if k not in fee_columns):
                    raise GrowthError("accepted fill facts changed")
                if (
                    any(old[k] and old[k] != fill_row[k] for k in fee_columns - {"fee_cents"})
                    and not note
                ):
                    raise GrowthError("fee correction requires a reconciliation note")
                fee_correction += sum(c or 0 for c in fill_row["fee_cents"]) - sum(
                    c or 0 for c in old["fee_cents"]
                )
        if previous:
            if previous["as_of_date"] > day.isoformat():
                raise GrowthError("manual snapshot predates accepted state")
            if (
                previous["as_of_date"] == day.isoformat()
                and previous["sources"] == result["sources"]
            ):
                result["idempotent"] = True
            # 同日更正不得重复计入上次已接受的净入金。
            flow_delta = (
                external - previous.get("net_external_flow_cents", 0)
                if previous["as_of_date"] == day.isoformat()
                else external
            )
            expected_cash = int(previous["cash_total_cents"]) + flow_delta - fee_correction
            expected_quantities = {p["ts_code"]: p["quantity"] for p in previous["positions"]}
            for fill_id, fill_row in fills.items():
                if fill_id in known_fills:
                    continue
                if (
                    timestamp(fill_row["executed_at"]) <= timestamp(previous["captured_at"])
                    and not note.strip()
                ):
                    raise GrowthError("unexplained earlier fill")
                sign = 1 if fill_row["side"] == "buy" else -1
                expected_quantities[fill_row["ts_code"]] = (
                    expected_quantities.get(fill_row["ts_code"], 0) + sign * fill_row["quantity"]
                )
                if any(c is None for c in fill_row["fee_cents"]):
                    result["deviations"].append("actual_fees_unknown")
                expected_cash -= sign * fill_row["quantity"] * fill_row["price_cents"]
                expected_cash -= sum(c or 0 for c in fill_row["fee_cents"])
            actual_quantities = {c: p["quantity"] for c, p in positions.items()}
            changes = {
                c: [expected_quantities.get(c, 0), actual_quantities.get(c, 0)]
                for c in expected_quantities.keys() | actual_quantities.keys()
                if expected_quantities.get(c, 0) != actual_quantities.get(c, 0)
            }
            if abs(expected_cash - total) > 1 or changes:
                adjustments = {
                    "expected_cash": expected_cash,
                    "actual_cash": total,
                    "quantity_changes": changes,
                    "note": note,
                }
                if not note.strip():
                    result["errors"].append("reconciliation_required")
        for code, position in positions.items():
            today_buys = sum(
                f["quantity"]
                for f in fills.values()
                if f["ts_code"] == code
                and f["side"] == "buy"
                and timestamp(f["executed_at"]).date() == day
            )
            position["next_sellable_quantity"] = min(
                position["quantity"], position["sellable_quantity"] + today_buys
            )
        calculated = None
        if quotes is not None:
            if any(c not in quotes for c, p in positions.items() if p["quantity"]):
                result["errors"].append("holding_quote_missing")
            else:
                calculated = total + sum(
                    p["quantity"] * quotes.get(c, 0) for c, p in positions.items()
                )
                if abs(calculated - nav) > 1:
                    result["errors"].append("reported_nav_conflict")
        else:
            result["errors"].append("holding_quote_unchecked")
        same_day = bool(previous and day.isoformat() == previous["as_of_date"])
        if same_day and previous:
            base_nav = int(previous.get("risk_base_nav_cents", previous["reported_nav_cents"]))
            base_unit = Decimal(previous.get("risk_base_unit_nav", previous["unit_nav"]))
            flow_offset = int(previous.get("risk_day_flow_offset_cents", 0))
        else:
            base_nav = int(previous["reported_nav_cents"]) if previous else nav
            base_unit = Decimal(previous["unit_nav"]) if previous else Decimal(1)
            flow_offset = 0 if previous else external
        unit_nav = base_unit * Decimal(nav - external + flow_offset) / Decimal(base_nav)
        if unit_nav <= 0:
            raise GrowthError("nonpositive flow-adjusted unit nav")
        high = max(Decimal(previous["high_unit_nav"]) if previous else unit_nav, unit_nav)
        stage_high = max(
            Decimal(previous.get("stage_high_unit_nav", str(high))) if previous else high, unit_nav
        )
        cumulative_dd = float(1 - unit_nav / high)
        stage_dd = float(1 - unit_nav / stage_high)
        paused = (
            bool(previous and previous.get("paused")) or stage_dd >= 0.15 or action == "keep_paused"
        )
        risk_stage = int(previous.get("risk_stage", 1)) if previous else 1
        if action == "resume_after_review" and not result.get("idempotent"):
            stage_high, stage_dd, paused = unit_nav, 0, False
            risk_stage += 1
        known_fills.update(fills)
        result["fees_complete"] = all(
            all(c is not None for c in f["fee_cents"]) for f in known_fills.values()
        )
        known_orders = dict(previous.get("known_orders", {})) if previous else {}
        known_orders.update(orders)
        result.update(
            account_id=account_id,
            as_of_date=day.isoformat(),
            captured_at=captured.isoformat(),
            cash_total_cents=total,
            cash_available_cents=available,
            reported_nav_cents=nav,
            calculated_nav_cents=calculated,
            net_external_flow_cents=external,
            positions=list(positions.values()),
            fills=list(fills.values()),
            orders=list(orders.values()),
            known_fills=known_fills,
            known_orders=known_orders,
            fee_correction_cents=fee_correction,
            adjustments=adjustments,
            unit_nav=str(unit_nav),
            risk_base_nav_cents=base_nav,
            risk_base_unit_nav=str(base_unit),
            risk_day_flow_offset_cents=flow_offset,
            high_unit_nav=str(high),
            stage_high_unit_nav=str(stage_high),
            cumulative_drawdown=cumulative_dd,
            stage_drawdown=stage_dd,
            risk_stage=risk_stage,
            paused=paused,
            risk_action=action,
            reconcile_note=note,
            history_status="since_first_snapshot_only",
            flow_timing="between_snapshots_end_of_day",
            previous_state=previous.get("policy_state") if previous else None,
            previous_policy_date=previous.get("policy_date") if previous else None,
            policy_rank_before=previous.get("policy_rank_before", {}) if previous else {},
        )
        result["status"] = "valid" if not result["errors"] else "reconciliation_required"
    except (OSError, ValueError, InvalidOperation, KeyError, TypeError) as exc:
        result["errors"].append("manual_input_invalid:" + type(exc).__name__)
    write_json(run_dir / "account-validation.json", result)
    return result


def accept_account(value: dict[str, Any], accepted_root: Path, run_id: str) -> None:
    """Install only a fully checked snapshot, retaining previous versions."""
    if value["status"] != "valid" or value.get("idempotent"):
        return
    directory = accepted_root / validate_id(value["account_id"]) / "accepted"
    snapshot = directory / (validate_id(run_id) + ".json")
    if snapshot.exists():
        raise GrowthError("accepted snapshot already exists")
    write_json(snapshot, value)
    write_json(directory / "current.json", value)
