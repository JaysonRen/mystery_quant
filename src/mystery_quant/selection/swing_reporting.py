"""Acceptance reporting for the independent short-swing research suite."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from math import ceil
from typing import cast

import numpy as np

from mystery_quant.backtest.context import AccountRunResult
from mystery_quant.backtest.metrics import account_metrics
from mystery_quant.config import SwingResearchSettings


@dataclass(frozen=True)
class AccountEvidence:
    """Small immutable account summary retained across trial replays."""

    metrics: dict[str, object]
    daily_returns: dict[date, float]
    observed_sessions: int


def capture_account_evidence(result: AccountRunResult) -> AccountEvidence:
    """Extract the research fields needed after an account replay finishes."""
    return AccountEvidence(
        metrics=account_metrics(result).as_dict(),
        daily_returns=_daily_returns(result),
        observed_sessions=len(result.nav_history),
    )


def build_research_evaluation(
    accounts: Mapping[str, AccountEvidence],
    stress_accounts: Mapping[int, Mapping[str, AccountEvidence]],
    settings: SwingResearchSettings,
    *,
    bootstrap_seed: int = 20260917,
) -> dict[str, object]:
    """Build fixed P2 acceptance gates and paired account comparisons.

    The rule account is evaluated against cash and the date-matched mean of all
    fixed random controls. Moving-block resampling is deterministic and uses
    the model seed only as a stable research seed; it does not select a trial.
    """
    rule = accounts.get("rule")
    if rule is None:
        raise ValueError("research accounts must contain the rule account")

    rule_metrics = rule.metrics
    rule_returns = rule.daily_returns
    random_accounts = {
        trial_id: account
        for trial_id, account in accounts.items()
        if trial_id.startswith("random-")
    }
    random_metrics = {trial_id: account.metrics for trial_id, account in random_accounts.items()}
    random_returns = {
        trial_id: account.daily_returns for trial_id, account in random_accounts.items()
    }
    random_total_returns = [
        value
        for metrics in random_metrics.values()
        if (value := _finite_number(metrics.get("total_return"))) is not None
    ]
    rule_total_return = _finite_number(rule_metrics.get("total_return"))
    rule_beats_count = sum(
        rule_total_return is not None and rule_total_return > value
        for value in random_total_returns
    )

    random_mean_returns = _mean_return_series(random_returns)
    cash_values = tuple(rule_returns.values())
    random_values = tuple(
        rule_returns[session] - random_mean_returns[session]
        for session in sorted(set(rule_returns).intersection(random_mean_returns))
    )
    comparisons = {
        "rule_vs_cash": _comparison_report(cash_values, settings, bootstrap_seed),
        "rule_vs_random_mean": _comparison_report(random_values, settings, bootstrap_seed),
    }

    cost_stress = {
        str(impact_bps): _stress_report(
            trial_accounts,
            rule_trial_id="rule",
        )
        for impact_bps, trial_accounts in sorted(stress_accounts.items())
    }
    primary_bootstrap = _primary_bootstrap(comparisons["rule_vs_cash"], settings)
    completed_trade_count = _integer_metric(rule_metrics, "closed_position_count")
    observed_sessions = rule.observed_sessions
    max_drawdown = _finite_number(rule_metrics.get("max_drawdown"))

    reasons: list[str] = []
    hard_rejection = False
    insufficient = False
    if completed_trade_count == 0 and rule_total_return in (None, 0.0):
        reasons.append("no_completed_trades")
        insufficient = True
    elif rule_total_return is None:
        reasons.append("rule_return_unavailable")
        insufficient = True
    elif rule_total_return <= 0:
        reasons.append("rule_not_net_profitable")
        hard_rejection = True
    if observed_sessions < settings.minimum_oof_sessions:
        reasons.append("insufficient_oof_sessions")
        insufficient = True
    if completed_trade_count < settings.minimum_oof_trades:
        reasons.append("insufficient_oof_trades")
        insufficient = True
    if max_drawdown is None:
        reasons.append("drawdown_unavailable")
        insufficient = True
    elif abs(max_drawdown) > settings.drawdown_budget:
        reasons.append("drawdown_budget_exceeded")
        hard_rejection = True
    if primary_bootstrap.get("status") != "computed":
        reasons.append("bootstrap_insufficient_sessions")
        insufficient = True
    elif (
        bootstrap_lower := _finite_number(primary_bootstrap.get("one_sided_95_lower_bound"))
    ) is not None and bootstrap_lower <= 0:
        reasons.append("rule_vs_cash_uncertainty_lower_bound_non_positive")
        insufficient = True

    stress_25 = cost_stress.get("25")
    if stress_25 is None:
        reasons.append("stress_25bp_unavailable")
        insufficient = True
    else:
        stress_rule_metrics = _mapping_value(stress_25, "rule_metrics")
        stress_return = _finite_number(stress_rule_metrics.get("total_return"))
        stress_trades = _integer_metric(stress_rule_metrics, "closed_position_count")
        if stress_trades == 0:
            reasons.append("stress_25bp_insufficient_trades")
            insufficient = True
        elif stress_return is None:
            reasons.append("stress_25bp_return_unavailable")
            insufficient = True
        elif stress_return <= 0:
            reasons.append("stress_25bp_not_net_profitable")
            hard_rejection = True

    if hard_rejection:
        decision = "research_rejected"
    elif insufficient:
        decision = "insufficient_evidence"
    else:
        decision = "research_passed"

    return {
        "decision": decision,
        "reasons": list(dict.fromkeys(reasons)),
        "gates": {
            "minimum_oof_sessions": {
                "required": settings.minimum_oof_sessions,
                "observed": observed_sessions,
                "passed": observed_sessions >= settings.minimum_oof_sessions,
            },
            "minimum_oof_trades": {
                "required": settings.minimum_oof_trades,
                "observed": completed_trade_count,
                "passed": completed_trade_count >= settings.minimum_oof_trades,
            },
            "rule_net_profitable": {
                "observed": rule_total_return,
                "passed": rule_total_return is not None and rule_total_return > 0,
            },
            "drawdown_budget": {
                "required_max_abs": settings.drawdown_budget,
                "observed": abs(max_drawdown) if max_drawdown is not None else None,
                "passed": max_drawdown is not None
                and abs(max_drawdown) <= settings.drawdown_budget,
            },
            "stress_25bp_net_profitable": _stress_gate(stress_25),
            "rule_vs_cash_bootstrap": primary_bootstrap,
        },
        "rule": {
            "metrics": rule_metrics,
            "completed_trade_count": completed_trade_count,
            "observed_sessions": observed_sessions,
            "daily_return_count": len(cash_values),
        },
        "random_control": {
            "trial_count": len(random_accounts),
            "rule_beats_count": rule_beats_count,
            "rule_beats_fraction": (
                rule_beats_count / len(random_total_returns) if random_total_returns else None
            ),
            "total_return_summary": _distribution_summary(random_total_returns),
            "metrics": random_metrics,
        },
        "comparisons": comparisons,
        "cost_stress": cost_stress,
    }


def build_round2_research_evaluation(
    accounts: Mapping[str, AccountEvidence],
    stress_accounts: Mapping[int, Mapping[str, AccountEvidence]],
    settings: SwingResearchSettings,
    *,
    bootstrap_seed: int = 20260921,
) -> dict[str, object]:
    """Evaluate the predeclared five round2 account comparisons.

    Missing model accounts are recorded as unavailable. They are never
    replaced by the rule account or by a fallback model, so a partial run can
    publish diagnostic evidence without publishing research support.
    """
    names = ("rule", "linear", "tree")
    available = {name: accounts[name] for name in names if name in accounts}
    comparisons: dict[str, object] = {}
    for name in names:
        account = available.get(name)
        if account is not None:
            comparisons[f"{name}_vs_cash"] = _round2_comparison(
                account.daily_returns.values(), settings, bootstrap_seed
            )
    rule = available.get("rule")
    if rule is not None:
        for name in ("linear", "tree"):
            model = available.get(name)
            if model is None:
                continue
            values = _paired_difference(model.daily_returns, rule.daily_returns)
            comparisons[f"{name}_vs_rule"] = _round2_comparison(values, settings, bootstrap_seed)

    gates: dict[str, object] = {}
    reasons: list[str] = []
    hard_rejection = False
    insufficient = False
    for name in names:
        account = available.get(name)
        if account is None:
            reasons.append(f"{name}_account_unavailable")
            insufficient = True
            continue
        gate = _round2_account_gate(
            name,
            account,
            comparisons,
            stress_accounts,
            settings,
        )
        gates[name] = gate
        if gate["hard_rejection"]:
            hard_rejection = True
        if gate["insufficient"]:
            insufficient = True
        reasons.extend(cast(list[str], gate["reasons"]))
    if hard_rejection:
        decision = "research_rejected"
    elif insufficient:
        decision = "insufficient_evidence"
    else:
        decision = "research_supported"
    return {
        "decision": decision,
        "reasons": list(dict.fromkeys(reasons)),
        "comparisons": comparisons,
        "gates": gates,
        "available_accounts": sorted(available),
        "required_accounts": list(names),
        "bootstrap": {
            "samples": settings.bootstrap_samples,
            "primary_block_sessions": 20,
            "sensitivity_blocks": [10, 40],
            "seed": bootstrap_seed,
            "formal_lower_bound": "one_sided_99_lower_bound",
        },
    }


def _round2_account_gate(
    name: str,
    account: AccountEvidence,
    comparisons: Mapping[str, object],
    stress_accounts: Mapping[int, Mapping[str, AccountEvidence]],
    settings: SwingResearchSettings,
) -> dict[str, object]:
    metrics = account.metrics
    reasons: list[str] = []
    hard_rejection = False
    insufficient = False
    total_return = _finite_number(metrics.get("total_return"))
    trades = _integer_metric(metrics, "closed_position_count")
    drawdown = _finite_number(metrics.get("max_drawdown"))
    if total_return is None:
        reasons.append(f"{name}_return_unavailable")
        insufficient = True
    elif total_return <= 0:
        reasons.append(f"{name}_not_net_profitable")
        hard_rejection = True
    if account.observed_sessions < settings.minimum_oof_sessions:
        reasons.append(f"{name}_insufficient_oos_sessions")
        insufficient = True
    if trades < settings.minimum_oof_trades:
        reasons.append(f"{name}_insufficient_completed_trades")
        insufficient = True
    if drawdown is None:
        reasons.append(f"{name}_drawdown_unavailable")
        insufficient = True
    elif abs(drawdown) > settings.drawdown_budget:
        reasons.append(f"{name}_drawdown_budget_exceeded")
        hard_rejection = True
    cash = _bootstrap_gate(comparisons.get(f"{name}_vs_cash"))
    if cash is None:
        reasons.append(f"{name}_vs_cash_bootstrap_unavailable")
        insufficient = True
    elif cash <= 0:
        reasons.append(f"{name}_vs_cash_99_lower_bound_non_positive")
        insufficient = True
    if name in {"linear", "tree"}:
        delta = _bootstrap_gate(comparisons.get(f"{name}_vs_rule"))
        if delta is None:
            reasons.append(f"{name}_vs_rule_bootstrap_unavailable")
            insufficient = True
        elif delta <= 0:
            reasons.append(f"{name}_vs_rule_99_lower_bound_non_positive")
            insufficient = True
    stress = stress_accounts.get(25, {}).get(name)
    stress_return = _finite_number(stress.metrics.get("total_return")) if stress else None
    if stress is None:
        reasons.append(f"{name}_stress_25bp_unavailable")
        insufficient = True
    elif stress_return is None:
        reasons.append(f"{name}_stress_25bp_return_unavailable")
        insufficient = True
    elif stress_return <= 0:
        reasons.append(f"{name}_stress_25bp_not_net_profitable")
        hard_rejection = True
    return {
        "passed": not reasons,
        "reasons": reasons,
        "hard_rejection": hard_rejection,
        "insufficient": insufficient,
        "metrics": metrics,
        "observed_sessions": account.observed_sessions,
        "completed_trade_count": trades,
    }


def _round2_comparison(
    values: Iterable[float],
    settings: SwingResearchSettings,
    seed: int,
) -> dict[str, object]:
    report = _comparison_report(values, settings, seed)
    bootstrap = report.get("bootstrap")
    if isinstance(bootstrap, Mapping):
        report["formal_bootstrap"] = bootstrap.get("20")
    return report


def _paired_difference(
    left: Mapping[date, float], right: Mapping[date, float]
) -> tuple[float, ...]:
    return tuple(left[session] - right[session] for session in sorted(set(left) & set(right)))


def _bootstrap_gate(comparison: object) -> float | None:
    if not isinstance(comparison, Mapping):
        return None
    value = comparison.get("formal_bootstrap")
    if not isinstance(value, Mapping) or value.get("status") != "computed":
        return None
    return _finite_number(value.get("one_sided_99_lower_bound"))


def _daily_returns(result: AccountRunResult) -> dict[date, float]:
    values: dict[date, float] = {}
    # 不删除缺口后把不相邻的市场日拼成连续 bootstrap 区块。
    if any(snapshot.nav_quality != "current" for snapshot in result.nav_history):
        return values
    previous_nav = result.state.initial_cash_cents
    for snapshot in result.nav_history:
        if previous_nav <= 0 or snapshot.nav_cents <= 0:
            break
        values[snapshot.session_date] = snapshot.nav_cents / previous_nav - 1.0
        previous_nav = snapshot.nav_cents
    return values


def _mean_return_series(series: Mapping[str, Mapping[date, float]]) -> dict[date, float]:
    by_date: dict[date, list[float]] = {}
    for values in series.values():
        for session, value in values.items():
            by_date.setdefault(session, []).append(value)
    return {session: float(np.mean(values)) for session, values in by_date.items()}


def _comparison_report(
    values: Iterable[float],
    settings: SwingResearchSettings,
    bootstrap_seed: int,
) -> dict[str, object]:
    samples = tuple(values)
    blocks = tuple(dict.fromkeys((settings.bootstrap_block_sessions, 10, 40)))
    return {
        "paired_session_count": len(samples),
        "mean_daily_difference": float(np.mean(samples)) if samples else None,
        "bootstrap": {
            str(block): _moving_block_bootstrap(
                samples,
                block_sessions=block,
                samples=settings.bootstrap_samples,
                seed=bootstrap_seed + block,
            )
            for block in blocks
        },
    }


def _moving_block_bootstrap(
    values: Iterable[float],
    *,
    block_sessions: int,
    samples: int,
    seed: int,
) -> dict[str, object]:
    array = np.asarray(tuple(values), dtype="float64")
    if block_sessions <= 0 or samples <= 0:
        raise ValueError("bootstrap settings must be positive")
    if array.size < block_sessions:
        return {
            "status": "insufficient_sessions",
            "paired_session_count": int(array.size),
            "block_sessions": block_sessions,
            "bootstrap_samples": samples,
        }
    block_count = ceil(array.size / block_sessions)
    generator = np.random.default_rng(seed)
    starts = generator.integers(
        0,
        array.size - block_sessions + 1,
        size=(samples, block_count),
    )
    indices = (starts[:, :, None] + np.arange(block_sessions)).reshape(samples, -1)
    means = array[indices[:, : array.size]].mean(axis=1)
    return {
        "status": "computed",
        "paired_session_count": int(array.size),
        "block_sessions": block_sessions,
        "bootstrap_samples": samples,
        "mean_daily_difference": float(array.mean()),
        "one_sided_95_lower_bound": float(np.quantile(means, 0.05)),
        "one_sided_99_lower_bound": float(np.quantile(means, 0.01)),
        "two_sided_90_lower_bound": float(np.quantile(means, 0.05)),
        "two_sided_90_upper_bound": float(np.quantile(means, 0.95)),
        "seed": seed,
    }


def _stress_report(
    accounts: Mapping[str, AccountEvidence],
    *,
    rule_trial_id: str,
) -> dict[str, object]:
    rule = accounts.get(rule_trial_id)
    if rule is None:
        raise ValueError("stress accounts must contain the rule account")
    random_returns = [
        value
        for trial_id, account in accounts.items()
        if trial_id.startswith("random-")
        if (value := _finite_number(account.metrics.get("total_return"))) is not None
    ]
    return {
        "rule_metrics": rule.metrics,
        "random_total_return_summary": _distribution_summary(random_returns),
    }


def _stress_gate(stress: object) -> dict[str, object]:
    if not isinstance(stress, Mapping):
        return {"observed": None, "passed": False}
    metrics = stress.get("rule_metrics")
    if not isinstance(metrics, Mapping):
        return {"observed": None, "passed": False}
    value = _finite_number(metrics.get("total_return"))
    trades = _integer_metric(metrics, "closed_position_count")
    return {
        "observed": value,
        "completed_trade_count": trades,
        "passed": trades > 0 and value is not None and value > 0,
    }


def _primary_bootstrap(
    comparison: object,
    settings: SwingResearchSettings,
) -> Mapping[str, object]:
    if not isinstance(comparison, Mapping):
        return {"status": "unavailable"}
    bootstrap = comparison.get("bootstrap")
    if not isinstance(bootstrap, Mapping):
        return {"status": "unavailable"}
    value = bootstrap.get(str(settings.bootstrap_block_sessions))
    return value if isinstance(value, Mapping) else {"status": "unavailable"}


def _distribution_summary(values: Iterable[float]) -> dict[str, object]:
    array = np.asarray(tuple(values), dtype="float64")
    if not array.size:
        return {
            "count": 0,
            "mean": None,
            "median": None,
            "q10": None,
            "q90": None,
            "min": None,
            "max": None,
        }
    return {
        "count": int(array.size),
        "mean": float(array.mean()),
        "median": float(np.median(array)),
        "q10": float(np.quantile(array, 0.10)),
        "q90": float(np.quantile(array, 0.90)),
        "min": float(array.min()),
        "max": float(array.max()),
    }


def _finite_number(value: object) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if np.isfinite(result) else None


def _integer_metric(metrics: Mapping[str, object], key: str) -> int:
    value = metrics.get(key, 0)
    return int(value) if isinstance(value, (int, np.integer)) else 0


def _mapping_value(value: object, key: str) -> Mapping[str, object]:
    result = value.get(key) if isinstance(value, Mapping) else None
    return result if isinstance(result, Mapping) else {}


__all__ = [
    "AccountEvidence",
    "build_research_evaluation",
    "build_round2_research_evaluation",
    "capture_account_evidence",
]
