"""Date-paired price-label diagnostics, with explicit subset and unknown scopes."""

from __future__ import annotations

import json
from datetime import date
from typing import Any, cast

import pandas as pd

from mystery_quant.research.adaptive_short_statistics import interval
from mystery_quant.selection.adaptive_short_contract import COSTS, VARIANTS


def _groups(frame: pd.DataFrame, column: str) -> dict[str, Any]:
    if frame.empty:
        return {}
    result = frame.groupby(column, dropna=False).cost_adjusted_proxy.agg(["count", "mean", "sum"])
    return {
        str(key): {
            "events": int(row["count"]),
            "proxy_mean": float(row["mean"]),
            "proxy_sum_not_account_pnl": float(row["sum"]),
        }
        for key, row in result.iterrows()
    }


def mechanism_summary(
    events: pd.DataFrame, dates: tuple[date, ...], unknown_dates: set[date]
) -> dict[str, Any]:
    """Use every planned date; do not turn an unresolved exit into a cash zero."""
    if len(set(dates)) != len(dates) or tuple(sorted(dates)) != dates:
        raise ValueError("mechanism summary dates unordered or duplicated")
    if not events.empty and events.event_id.duplicated().any():
        raise ValueError("mechanism event identity duplicated")
    if not unknown_dates.issubset(set(dates)):
        raise ValueError("unknown date outside signal calendar")
    scenarios: dict[str, Any] = {}
    batches: list[dict[str, Any]] = []
    for bp in COSTS:
        variants: dict[str, Any] = {}
        date_values: dict[str, dict[date, float | None]] = {}
        for variant in VARIANTS:
            rows = events.loc[events.cost_bp.eq(bp) & events.variant.eq(variant)]
            known = rows.loc[rows.status.eq("proxy_computable")].copy()
            known["year"] = known.signal_date.map(lambda value: value.year)
            values: dict[date, float | None] = {
                day: None if day in unknown_dates else 0.0 for day in dates
            }
            for day, group in rows.groupby("signal_date"):
                if day not in values:
                    raise ValueError("mechanism event outside signal calendar")
                values[cast(date, day)] = (
                    None
                    if day in unknown_dates
                    or not group.status.isin(["proxy_computable", "not_bought"]).all()
                    else float(group.batch_proxy_contribution.fillna(0).sum())
                )
            daily = pd.DataFrame({"signal_date": dates, "return_sum": 0.0, "count": 0.0})
            sums = known.groupby("signal_date").cost_adjusted_proxy.agg(["sum", "count"])
            daily["return_sum"] = daily.signal_date.map(sums["sum"]).fillna(0)
            daily["count"] = daily.signal_date.map(sums["count"]).fillna(0)
            changed = known.loc[known.factor_changed.eq(True)]
            labels = rows.loc[rows.price_label_status.eq("known")]
            variants[variant] = {
                "intents": len(rows),
                "status_counts": rows.status.value_counts().to_dict(),
                "computable": len(known),
                "entry_dates": int(known.entry_date.nunique()),
                "event_proxy_mean": float(known.cost_adjusted_proxy.mean()) if len(known) else None,
                "event_proxy_interval": interval(daily, "return_sum", "count"),
                "event_interval_scope": "known_subset",
                "price_labels_known": len(labels),
                "price_repair_mean": float(labels.price_repair_label.mean())
                if len(labels)
                else None,
                "unknown_batch_dates": sum(v is None for v in values.values()),
                "sample_reference_met": len(known) >= 100 and known.entry_date.nunique() >= 30,
                "all_signal_dates": len(dates),
                "missing_distribution": {
                    column: {
                        str(key): group.status.value_counts().to_dict()
                        for key, group in rows.assign(
                            year=rows.signal_date.map(lambda d: d.year)
                        ).groupby(column, dropna=False)
                    }
                    for column in ("year", "signal_state", "factor_changed")
                },
                "omitted_dates": [
                    {
                        "signal_date": day.isoformat(),
                        "reasons": (["signal_input_unknown"] if day in unknown_dates else [])
                        + sorted(
                            set(rows.loc[rows.signal_date.eq(day), "status"])
                            - {"proxy_computable", "not_bought"}
                        ),
                    }
                    for day, value in values.items()
                    if value is None
                ],
                "active_batch_dates": int(rows.signal_date.nunique()),
                "known_subset_direction": (
                    "positive" if known.cost_adjusted_proxy.mean() > 0 else "nonpositive"
                )
                if len(known)
                else "unavailable",
                "factor_changed_subset": {
                    "events": len(changed),
                    "event_proxy_mean": float(changed.cost_adjusted_proxy.mean())
                    if len(changed)
                    else None,
                },
                "annual": _groups(known, "year"),
                "market_state": _groups(known, "signal_state"),
                "factor_change_groups": _groups(known, "factor_changed"),
                "stock_concentration": _groups(known, "ts_code"),
                "date_concentration": _groups(known, "signal_date"),
            }
            date_values[variant] = values
            batches.extend(
                {
                    "signal_date": day.isoformat(),
                    "cost_bp": bp,
                    "variant": variant,
                    "independent_batch_proxy": value,
                }
                for day, value in values.items()
            )
        differences = []
        for day in dates:
            strategy, liquidity = date_values["strategy"][day], date_values["liquidity"][day]
            differences.append(
                None if strategy is None or liquidity is None else strategy - liquidity
            )
        paired = pd.DataFrame({"signal_date": dates, "delta": pd.Series(differences, dtype=float)})
        variants["matched"] = {
            "date_excess_mean": float(paired.delta.mean()) if paired.delta.notna().any() else None,
            "interval": interval(paired, "delta"),
            "known_dates": int(paired.delta.notna().sum()),
            "all_dates": len(dates),
            "omitted_dates": [
                day.isoformat()
                for day, value in zip(dates, differences, strict=True)
                if value is None
            ],
            "scope": "complete" if paired.delta.notna().all() else "known_subset",
        }
        scenarios[str(bp)] = variants
    base = scenarios["10"]
    primary = base["strategy"]
    complete = bool(dates) and all(
        scenario[variant]["unknown_batch_dates"] == 0
        for scenario in scenarios.values()
        for variant in VARIANTS
    )
    economic = [primary["event_proxy_mean"], base["matched"]["date_excess_mean"]]
    if any(value is not None and value <= 0 for value in economic):
        conclusion = "not_supported"
    elif all(value is not None and value > 0 for value in economic):
        conclusion = "promising_in_proxy_scope"
    else:
        conclusion = "not_evaluable"
    identities: dict[str, dict[str, Any]] = {}
    for bp in COSTS:
        rows = events.loc[events.cost_bp.eq(bp)]
        identities[str(bp)] = {
            "intent_ids": sorted(rows.event_id.str.rsplit("-", n=1).str[0].tolist()),
            "quantities_and_statuses": sorted(
                (
                    str(r.signal_date),
                    str(r.ts_code),
                    str(r.variant),
                    int(cast(Any, r.quantity)),
                    str(r.status),
                )
                for r in rows.itertuples()
            ),
        }
    return {
        "cost_scenarios": scenarios,
        "date_batches": batches,
        "research_conclusion": conclusion,
        "coverage_complete": complete,
        "research_basis": "adjusted_price_proxy",
        "coverage": {
            "signal_dates": len(dates),
            "intents": len(events),
            "status_counts": events.status.value_counts().to_dict(),
            "signal_unknown_dates": [day.isoformat() for day in sorted(unknown_dates)],
        },
        "cash_control": 0.0,
        "cash_control_is_observed_account": False,
        "cost_comparison": {
            "identical_intent_sets": identities["10"]["intent_ids"]
            == identities["25"]["intent_ids"],
            "identical_quantities_and_statuses": identities["10"]["quantities_and_statuses"]
            == identities["25"]["quantities_and_statuses"],
            "difference_is_not_pure_fee_attribution": True,
        },
        "price_label_is_not_settled_return": True,
        "history_seen_before": True,
        "unknown_bounds": "not_available",
        "continuous_account_implemented": False,
        "recommendation_ready": False,
    }


def report_text(metrics: dict[str, Any], mode: str, sources: dict[str, Any]) -> str:
    """Render economic direction separately from run status and coverage."""
    descriptions = {
        "not_supported": "当前可评价范围不支持扩大研究",
        "promising_in_proxy_scope": "代理范围内值得继续,须结合覆盖与样本判断",
        "not_evaluable": "无法完整评价",
    }
    lines = [
        "# adaptive-short V2 研究报告",
        "",
        f"研究模式:{mode};收益口径:adjusted_price_proxy。",
        f"经济方向:{descriptions[metrics['research_conclusion']]}。",
        "",
        "| 成本 | 方案 | 意图 | 可计算 | 入场日 | 事件费后均值 | 未知批次日期 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for bp, scenario in metrics["cost_scenarios"].items():
        for variant in VARIANTS:
            value = scenario[variant]
            mean = value["event_proxy_mean"]
            text = f"{mean:.4%}" if mean is not None else "不可计算"
            lines.append(
                f"| {bp}bp | {variant} | {value['intents']} | {value['computable']} | "
                f"{value['entry_dates']} | {text} | {value['unknown_batch_dates']} |"
            )
        pair = scenario["matched"]
        excess = pair["date_excess_mean"]
        text = f"{excess:.4%}" if excess is not None else "不可计算"
        lines.extend(
            [
                "",
                f"{bp}bp 日期配对增益:{text};共同已知日期 "
                f"{pair['known_dates']}/{pair['all_dates']};95%区间 {pair['interval']}。",
                "",
            ]
        )
    lines.extend(
        [
            "完整状态分母、年度/市场状态/因子变化缺失分组、遗漏日期和样本参考见 metrics.json。",
            "未知不填零;可计算子集不能外推为完整账户收益。100 笔/30 日仅作样本参考。",
            "复权收益不重复增加分红现金或送转股份;成本使用冻结数量近似。",
            "到账时点、分红税、配股义务及可卖股份与实际账户可能不同,未核验实际结清。",
            "独立事件没有连续资金约束,不计算年化收益、账户回撤或净值。",
            "来源核验范围:"
            + json.dumps(
                {key: value for key, value in sources.items() if key != "consumed_files"},
                ensure_ascii=False,
                sort_keys=True,
            ),
            "",
        ]
    )
    return "\n".join(lines)
