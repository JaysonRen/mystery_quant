"""Read-only next-open research replay for frozen reso candidate plans."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import pandas as pd

from mystery_quant.constants import (
    STOCK_DAILY_DATASET,
    STOCK_LIMIT_DATASET,
    STOCK_ST_DATASET,
    STOCK_SUSPEND_DATASET,
)
from mystery_quant.data.repository import DataRepository
from mystery_quant.strategies.swing_policy import FeeSchedule, fee_breakdown

REQUIRED_DATASETS = (STOCK_LIMIT_DATASET, STOCK_ST_DATASET, STOCK_SUSPEND_DATASET)


def _cents(value: object) -> int | None:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number <= 0:
        return None
    rounded = number * 100
    return int(rounded) if rounded == rounded.to_integral_value() else None


def _observed_dates(repository: DataRepository, dataset: str, start: date, end: date) -> set[date]:
    observations = repository.get_partition_observations(dataset, start, end)
    if observations.empty:
        return set()
    valid = observations["observation_status"].isin(("rows_observed", "empty_confirmed"))
    return set(pd.to_datetime(observations.loc[valid, "partition_date"]).dt.date)


def _replay_one(
    plan: dict[str, Any],
    sessions: tuple[date, ...],
    daily: pd.DataFrame,
    limits: pd.DataFrame,
    st: pd.DataFrame,
    suspended: pd.DataFrame,
    observed: dict[str, set[date]],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ts_code": plan["ts_code"],
        "strategy": plan["strategy"],
        "status": "unmatured",
        "entry_date": None,
        "exit_date": None,
        "net_return": None,
    }
    if len(sessions) < 2:
        return result
    code = str(plan["ts_code"])
    symbol = daily.loc[daily["ts_code"].eq(code)].sort_values("trade_date")
    symbol_limits = limits.loc[limits["ts_code"].eq(code)]
    st_keys = set(zip(st["trade_date"], st["ts_code"], strict=False))
    suspend_keys = set(zip(suspended["trade_date"], suspended["ts_code"], strict=False))
    bars = symbol.set_index("trade_date")
    limit_prices = symbol_limits.set_index("trade_date")
    entry_date = sessions[1]
    if any(entry_date not in observed[dataset] for dataset in REQUIRED_DATASETS):
        result["status"] = "unknown_data"
        return result
    if (entry_date, code) in st_keys or (entry_date, code) in suspend_keys:
        result["status"] = "not_filled"
        return result
    if entry_date not in bars.index or entry_date not in limit_prices.index:
        result["status"] = "unknown_data"
        return result
    entry = bars.loc[entry_date]
    if sessions[0] not in bars.index:
        result["status"] = "unknown_data"
        return result
    signal_close = _cents(bars["close"].loc[sessions[0]])
    entry_reference = _cents(entry["pre_close"])
    if signal_close is None or entry_reference is None or abs(signal_close - entry_reference) > 1:
        result["status"] = "unknown_corporate_action"
        return result
    cap = limit_prices.loc[entry_date]
    opening = _cents(entry["open"])
    upper, lower = _cents(cap["up_limit"]), _cents(cap["down_limit"])
    low, high = _cents(plan["entry_low"]), _cents(plan["entry_high"])
    invalid = _cents(plan["invalid_price"])
    stop = _cents(plan["stop_price"])
    if None in (opening, upper, lower, low, high, invalid, stop):
        result["status"] = "unknown_data"
        return result
    assert opening is not None and upper is not None and lower is not None
    assert low is not None and high is not None and invalid is not None and stop is not None
    if pd.isna(entry["vol"]):
        result["status"] = "unknown_data"
        return result
    if (
        float(entry["vol"]) <= 0
        or opening < low
        or opening > high
        or opening <= invalid
        or opening >= upper
        or opening <= lower
        or (opening * 1002 + 999) // 1000 > high
    ):
        result["status"] = "not_filled"
        return result
    quantity = int(plan["quantity_cap"])
    if quantity < 100 or quantity % 100:
        result["status"] = "unknown_data"
        return result
    result["entry_date"] = entry_date.isoformat()
    fees = FeeSchedule(impact_ppm=2_000)
    paid = opening * quantity
    paid += sum(fee_breakdown(paid, "buy", fees).values())
    previous_close = _cents(entry["close"])
    for age, session in enumerate(sessions[2:], start=1):
        if session not in bars.index or session not in observed[STOCK_LIMIT_DATASET]:
            result["status"] = "unknown_data"
            return result
        bar = bars.loc[session]
        opening = _cents(bar["open"])
        current_close = _cents(bar["close"])
        reference = _cents(bar["pre_close"])
        if previous_close is None or reference is None or abs(previous_close - reference) > 1:
            result["status"] = "unknown_corporate_action"
            return result
        previous_close = current_close
        if session not in observed[STOCK_SUSPEND_DATASET]:
            result["status"] = "unknown_data"
            return result
        if (session, code) in suspend_keys:
            result["status"] = "blocked_exit" if age >= 3 else "unmatured"
            continue
        if session not in limit_prices.index or opening is None or pd.isna(bar["vol"]):
            result["status"] = "unknown_data"
            return result
        down_limit = _cents(limit_prices.loc[session, "down_limit"])
        if down_limit is None:
            result["status"] = "unknown_data"
            return result
        if float(bar["vol"]) <= 0 or opening <= down_limit:
            result["status"] = "blocked_exit" if age >= 3 else "unmatured"
            continue
        if opening > stop and age < 3:
            continue
        proceeds = opening * quantity
        proceeds -= sum(fee_breakdown(proceeds, "sell", fees).values())
        result.update(
            status="filled_closed",
            exit_date=session.isoformat(),
            net_return=round(proceeds / paid - 1, 8),
        )
        return result
    if result["status"] != "blocked_exit":
        result["status"] = "unmatured"
    return result


def replay_candidate_pool(
    repository: DataRepository, as_of: date, through: date, output_root: Path
) -> Path:
    """Replay one frozen plan with observed raw data and explicit unknown states.

    Args:
        repository: Only raw-data access boundary.
        as_of: Plan signal date.
        through: Last session to inspect, no earlier than the signal date.
        output_root: Directory for local derived research reports.

    Returns:
        Path to an independent diagnostic-only replay JSON.
    """
    if through < as_of:
        raise ValueError("through must not precede as_of")
    source = output_root / f"candidate_pool_{as_of.isoformat()}.json"
    report = json.loads(source.read_text(encoding="utf-8"))
    if (
        report.get("as_of") != as_of.isoformat()
        or report.get("strategy_version") != "reso_candidate_pool_p1"
    ):
        raise ValueError("candidate pool identity mismatch")
    sessions = repository.get_trading_dates(as_of, through)
    if not sessions or sessions[0] != as_of:
        raise ValueError("as_of must be an observed trading date")
    start, end = sessions[0], sessions[-1]
    daily = repository.get_raw(STOCK_DAILY_DATASET, start, end)
    limits = repository.get_raw(STOCK_LIMIT_DATASET, start, end)
    st = repository.get_raw(STOCK_ST_DATASET, start, end)
    suspended = repository.get_raw(STOCK_SUSPEND_DATASET, start, end)
    observed = {
        dataset: _observed_dates(repository, dataset, start, end) for dataset in REQUIRED_DATASETS
    }
    for frame in (daily, limits, st, suspended):
        frame["trade_date"] = pd.to_datetime(frame["trade_date"]).dt.date
    results = [
        _replay_one(plan, sessions, daily, limits, st, suspended, observed)
        for plan in report["plan"]
    ]
    output = {
        "as_of": as_of.isoformat(),
        "through": through.isoformat(),
        "mode": "diagnostic_only_open_proxy",
        "execution_assumption": "daily_open_is_not_a_verified_fill",
        "trades": results,
    }
    destination = output_root / f"candidate_replay_{as_of.isoformat()}_{through.isoformat()}.json"
    temporary = destination.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    temporary.replace(destination)
    return destination
