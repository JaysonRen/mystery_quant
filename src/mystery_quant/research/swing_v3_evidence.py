"""Reconcile an existing rule account from its persisted orders and fills."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from datetime import UTC, date, datetime
from itertools import pairwise
from pathlib import Path
from typing import BinaryIO, cast

import pandas as pd
from loguru import logger

from mystery_quant.data.repository import DataRepository
from mystery_quant.selection.swing_v3_pilot import iter_verified_v3_events
from mystery_quant.utils.progress import ProgressCallback, ProgressUpdate

_TRADE_COLUMNS = (
    "trade_id",
    "ts_code",
    "signal_date",
    "entry_date",
    "exit_date",
    "entry_raw_quantity",
    "exit_economic_quantity",
    "gross_pnl_cents",
    "buy_commission_cents",
    "sell_commission_cents",
    "transfer_cents",
    "stamp_cents",
    "impact_cents",
    "net_pnl_cents",
    "holding_nights",
    "exit_reason",
    "corporate_action_proxy",
    "intraday_contribution",
    "overnight_contribution",
    "pre_entry_move",
    "attribution_status",
)


def _rule_rows(
    path: Path, *, trial: str = "rule", progress_callback: ProgressCallback | None = None
) -> list[dict[str, str]]:
    """Filter the persisted rule trial as CSV is read, without loading controls."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if "trial_id" not in (reader.fieldnames or []):
            raise ValueError(f"missing trial_id in {path.name}")
        rows: list[dict[str, str]] = []
        size = path.stat().st_size
        for count, row in enumerate(reader, 1):
            if row["trial_id"] == trial:
                rows.append(row)
            if progress_callback is not None and count % 10_000 == 0:
                progress_callback(
                    ProgressUpdate(
                        "swing-v3-diagnose",
                        path.stem,
                        min(cast(BinaryIO, stream.buffer).tell(), size),
                        max(size, 1),
                        "byte",
                    )
                )
        if progress_callback is not None:
            progress_callback(
                ProgressUpdate("swing-v3-diagnose", path.stem, max(size, 1), max(size, 1), "byte")
            )
        return rows


def _write_csv(path: Path, columns: tuple[str, ...], rows: list[dict[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def _fees(row: dict[str, str]) -> dict[str, int]:
    value = json.loads(row["fees"])
    if not isinstance(value, dict) or set(value) != {"commission", "transfer", "stamp", "impact"}:
        raise ValueError("fill fees have an unsupported structure")
    if any(type(amount) is not int or amount < 0 for amount in value.values()):
        raise ValueError("fill fees must contain non-negative integer cents")
    return value


def diagnose_v3_rule(
    plan_file: Path,
    research_run: Path,
    output_root: Path,
    repository: DataRepository | None = None,
    *,
    progress_callback: ProgressCallback | None = None,
) -> Path:
    """Publish a checked cash attribution of a frozen rule run.

    Price-path components remain explicitly unknown until source events with
    matching consumed partitions are available. A missing run produces an
    evidence report rather than invented trades.
    """
    plan = json.loads(plan_file.read_text(encoding="utf-8"))
    logger.info("swing-v3 diagnose started plan_id={}", plan["plan_id"])
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    destination = output_root / "diagnosis" / run_id
    staging = destination.with_name(f".{run_id}.tmp")
    staging.mkdir(parents=True, exist_ok=False)
    missing: list[dict[str, object]] = []
    entries: list[dict[str, object]] = []
    reconciliation: dict[str, object] = {"status": "evidence_missing"}
    manifest: dict[str, object] = {
        "plan_id": plan["plan_id"],
        "research_run": str(research_run),
        "run_id": run_id,
    }
    required = (
        "manifest.json",
        "metrics.json",
        "trial_registry.csv",
        "fills.csv",
        "orders.csv",
        "trades.csv",
        "nav.csv",
    )
    for name in required:
        if not (research_run / name).is_file():
            missing.append({"evidence": name, "reason": "source_file_missing"})
    if not missing:
        source = json.loads((research_run / "manifest.json").read_text(encoding="utf-8"))
        expected = plan["identity"]["source"]
        if (
            source.get("dataset_generation_id") != expected["generation_id"]
            or source.get("source_snapshot_id") != expected["source_snapshot_id"]
            or source.get("contract_hash") != expected["contract_hash"]
            or source.get("suite") != "round2-rule"
        ):
            missing.append({"evidence": "manifest.json", "reason": "source_identity_mismatch"})
        else:
            registry = _rule_rows(
                research_run / "trial_registry.csv", progress_callback=progress_callback
            )
            if len(registry) != 1 or registry[0]["selector_id"] != "rule_trend_pullback_v1":
                raise ValueError("rule trial is missing or ambiguous")
            orders = {
                row["order_id"]: row
                for row in _rule_rows(
                    research_run / "orders.csv", progress_callback=progress_callback
                )
            }
            fills = _rule_rows(research_run / "fills.csv", progress_callback=progress_callback)
            trades = _rule_rows(research_run / "trades.csv", progress_callback=progress_callback)
            nav = _rule_rows(research_run / "nav.csv", progress_callback=progress_callback)
            logger.info("swing-v3 diagnose reconciling rule trades count={}", len(trades))
            if not nav or len(fills) != len({row["order_id"] for row in fills}):
                raise ValueError("rule fills or NAV are missing or duplicated")
            by_key: dict[tuple[str, str, str, str], list[dict[str, str]]] = defaultdict(list)
            for fill in fills:
                order = orders.get(fill["order_id"])
                if order is None or order["status"] != "filled" or order["side"] != fill["side"]:
                    raise ValueError("fill has no matching filled order")
                by_key[
                    (fill["ts_code"], order["signal_date"], fill["execution_date"], fill["side"])
                ].append(fill)
            used: set[str] = set()
            for trade in trades:
                buy_key = (trade["ts_code"], trade["signal_date"], trade["entry_date"], "buy")
                sell_key = (trade["ts_code"], trade["signal_date"], trade["exit_date"], "sell")
                buys, sells = by_key[buy_key], by_key[sell_key]
                if len(buys) != 1 or len(sells) != 1:
                    raise ValueError("trade cannot be paired to unique buy and sell order IDs")
                buy, sell = buys[0], sells[0]
                if buy["order_id"] in used or sell["order_id"] in used:
                    raise ValueError("fill is assigned to multiple holding periods")
                used.update((buy["order_id"], sell["order_id"]))
                buy_fees, sell_fees = _fees(buy), _fees(sell)
                gross = int(sell["notional_cents"]) - int(buy["notional_cents"])
                net = int(buy["cash_delta_cents"]) + int(sell["cash_delta_cents"])
                fees_total = sum(buy_fees.values()) + sum(sell_fees.values())
                if (
                    gross - fees_total != net
                    or int(trade["exit_proceeds_cents"]) - int(trade["entry_cost_cents"]) != net
                ):
                    raise ValueError("trade cash and fill fees disagree")
                entries.append(
                    {
                        "trade_id": buy["order_id"],
                        "ts_code": trade["ts_code"],
                        "signal_date": trade["signal_date"],
                        "entry_date": trade["entry_date"],
                        "exit_date": trade["exit_date"],
                        "entry_raw_quantity": int(buy["quantity"]),
                        "exit_economic_quantity": sell["economic_quantity"],
                        "gross_pnl_cents": gross,
                        "buy_commission_cents": buy_fees["commission"],
                        "sell_commission_cents": sell_fees["commission"],
                        "transfer_cents": buy_fees["transfer"] + sell_fees["transfer"],
                        "stamp_cents": buy_fees["stamp"] + sell_fees["stamp"],
                        "impact_cents": buy_fees["impact"] + sell_fees["impact"],
                        "net_pnl_cents": net,
                        "holding_nights": trade["holding_nights"],
                        "exit_reason": orders[sell["order_id"]]["reason_code"],
                        "corporate_action_proxy": trade["corporate_action_proxy"],
                        "intraday_contribution": "",
                        "overnight_contribution": "",
                        "pre_entry_move": "",
                        "attribution_status": "price_path_evidence_missing",
                    }
                )
            cash_delta = sum(int(row["cash_delta_cents"]) for row in fills)
            first, last = nav[0], nav[-1]
            initial_cash = int(first["cash_cents"])
            final_cash, final_nav = int(last["cash_cents"]), int(last["nav_cents"])
            unresolved = len(fills) - len(used)
            if initial_cash + cash_delta != final_cash or (
                unresolved == 0 and final_cash != final_nav
            ):
                raise ValueError("cash ledger does not reconcile to final NAV")
            expected_nav = (
                1_237_736
                if source["experiment_id"] == "20260923T175153102793Z-round2-rule-8872082ae354"
                else None
            )
            if expected_nav is not None and final_nav != expected_nav:
                raise ValueError("archived rule final NAV disagrees")
            reconciliation = {
                "status": "cash_reconciled",
                "initial_cash_cents": initial_cash,
                "fill_cash_delta_cents": cash_delta,
                "final_cash_cents": final_cash,
                "final_nav_cents": final_nav,
                "unpaired_fills": unresolved,
                "trade_count": len(entries),
                "price_decomposition_status": "evidence_missing",
            }
            if repository is None:
                missing.append(
                    {
                        "evidence": "consumed raw price and adjustment events",
                        "reason": "price_path_evidence_missing",
                    }
                )
            elif entries:
                _decompose_price_path(entries, plan, repository, missing, progress_callback)
                reconciliation["price_decomposition_status"] = (
                    "complete" if not missing else "evidence_missing"
                )
            manifest["source_sha256"] = {
                name: hashlib.sha256((research_run / name).read_bytes()).hexdigest()
                for name in ("manifest.json", "metrics.json", "trial_registry.csv")
            }
    _write_csv(staging / "rule_trade_attribution.csv", _TRADE_COLUMNS, entries)
    for name, key in (
        ("attribution_by_year.csv", "entry_date"),
        ("attribution_by_exit_reason.csv", "exit_reason"),
    ):
        totals: dict[str, dict[str, int]] = defaultdict(
            lambda: {"trades": 0, "gross_pnl_cents": 0, "net_pnl_cents": 0}
        )
        for entry in entries:
            group = str(entry[key])[:4] if key == "entry_date" else str(entry[key])
            totals[group]["trades"] += 1
            totals[group]["gross_pnl_cents"] += cast(int, entry["gross_pnl_cents"])
            totals[group]["net_pnl_cents"] += cast(int, entry["net_pnl_cents"])
        _write_csv(
            staging / name,
            (key, "trades", "gross_pnl_cents", "net_pnl_cents"),
            [{key: group, **amounts} for group, amounts in sorted(totals.items())],
        )
    _write_csv(
        staging / "capital_and_cost.csv",
        (
            "trade_id",
            "buy_commission_cents",
            "sell_commission_cents",
            "transfer_cents",
            "stamp_cents",
            "impact_cents",
            "net_pnl_cents",
        ),
        entries,
    )
    _write_csv(staging / "missing_evidence.csv", ("evidence", "reason"), missing)
    manifest.update(
        {
            "execution_status": "completed",
            "research_decision": "not_evaluated",
            "attribution_status": "partial" if missing else "complete",
        }
    )
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (staging / "reconciliation.json").write_text(
        json.dumps(reconciliation, indent=2) + "\n", encoding="utf-8"
    )
    (staging / "audit.md").write_text(
        "# V3 rule attribution\n\n"
        "Cash/fee reconciliation uses rule fills and order IDs. "
        "Price-path decomposition requires matching consumed raw events "
        "and is not asserted here.\n",
        encoding="utf-8",
    )
    staging.replace(destination)
    logger.info("swing-v3 diagnose published trades={} missing={}", len(entries), len(missing))
    return destination


def _decompose_price_path(
    entries: list[dict[str, object]],
    plan: dict[str, object],
    repository: DataRepository,
    missing: list[dict[str, object]],
    progress_callback: ProgressCallback | None = None,
) -> None:
    """Use shared normalized raw events for realized holding-period ratios."""
    generation = Path(cast(str, plan["generation_path"]))
    full_calendar = pd.read_csv(generation / "calendar.csv", usecols=["session_date"], dtype=str)[
        "session_date"
    ].tolist()
    positions = {day: index for index, day in enumerate(full_calendar)}
    first = min(str(entry["signal_date"]) for entry in entries)
    last = max(str(entry["exit_date"]) for entry in entries)
    if first not in positions or last not in positions:
        raise ValueError("trade attribution dates are absent from the generation calendar")
    active_dates = [
        date.fromisoformat(day) for day in full_calendar[positions[first] : positions[last] + 1]
    ]
    needed: dict[date, set[str]] = defaultdict(set)
    for entry in entries:
        code = str(entry["ts_code"])
        start, end = str(entry["entry_date"]), str(entry["exit_date"])
        if start not in positions or end not in positions or positions[start] >= positions[end]:
            raise ValueError("trade entry and exit must follow the frozen calendar")
        needed[date.fromisoformat(str(entry["signal_date"]))].add(code)
        for day in full_calendar[positions[start] : positions[end] + 1]:
            needed[date.fromisoformat(day)].add(code)
    openings = {}
    closings = {}
    for events in iter_verified_v3_events(
        repository,
        generation,
        active_dates,
        set().union(*needed.values()),
        progress_callback=progress_callback,
        progress_stage="diagnose-raw",
    ):
        openings.update(
            {key: value for key, value in events.openings.items() if key[1] in needed[key[0]]}
        )
        closings.update(
            {key: value for key, value in events.closings.items() if key[1] in needed[key[0]]}
        )

    def price(event: object, field: str) -> float | None:
        raw = getattr(event, field, None)
        factor = getattr(event, "adj_factor", None)
        if raw is None or factor is None:
            return None
        value = float(raw) * float(factor)
        return value if value > 0 else None

    for entry in entries:
        code = str(entry["ts_code"])
        entry_day = str(entry["entry_date"])
        exit_day = str(entry["exit_date"])
        signal = date.fromisoformat(str(entry["signal_date"]))
        path = [
            date.fromisoformat(day)
            for day in full_calendar[positions[entry_day] : positions[exit_day] + 1]
        ]
        buy_open = price(openings.get((path[0], code)), "open_cents")
        signal_close = price(closings.get((signal, code)), "close_cents")
        if buy_open is None or signal_close is None:
            missing.append(
                {"evidence": str(entry["trade_id"]), "reason": "missing_entry_price_path"}
            )
            continue
        intraday = overnight = 0.0
        for current, following in pairwise(path):
            open_today = price(openings.get((current, code)), "open_cents")
            close_today = price(closings.get((current, code)), "close_cents")
            open_next = price(openings.get((following, code)), "open_cents")
            if open_today is None or close_today is None or open_next is None:
                missing.append(
                    {"evidence": str(entry["trade_id"]), "reason": "missing_holding_price_path"}
                )
                break
            intraday += close_today - open_today
            overnight += open_next - close_today
        else:
            exit_open = price(openings.get((path[-1], code)), "open_cents")
            exit_close = price(closings.get((path[-1], code)), "close_cents")
            if exit_open is None or exit_close is None:
                missing.append(
                    {"evidence": str(entry["trade_id"]), "reason": "missing_exit_price_path"}
                )
                continue
            intraday += exit_close - exit_open
            entry["intraday_contribution"] = intraday / buy_open
            entry["overnight_contribution"] = overnight / buy_open
            entry["pre_entry_move"] = buy_open / signal_close - 1
            entry["attribution_status"] = (
                "economic_proxy" if entry["corporate_action_proxy"] == "True" else "complete"
            )
