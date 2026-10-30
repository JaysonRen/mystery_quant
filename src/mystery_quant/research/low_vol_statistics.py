"""Monthly denominators, paired batch gains and descriptive within-year blocks."""

from decimal import Decimal
from math import ceil
from typing import Any

import numpy as np
import pandas as pd

from mystery_quant.backtest.low_vol import KNOWN_CASH, STATUSES
from mystery_quant.strategies.adaptive_short import proxy_costs


def validate_events(events: pd.DataFrame) -> None:
    """Recompute endpoint costs and reject inconsistent known/unknown labels."""
    if events.event_id.duplicated().any() or not events.status.isin(STATUSES).all():
        raise ValueError("low-vol event identity or state conflict")
    for row in events.to_dict("records"):
        if row["status"] != "proxy_computable":
            if pd.notna(row["cost_adjusted_proxy"]) or pd.notna(row["batch_proxy_contribution"]):
                raise ValueError("unknown or cash event contains a calculated return")
            continue
        expected = proxy_costs(
            int(row["entry_quote_cents"]),
            int(row["exit_quote_cents"]),
            Decimal(str(row["entry_factor"])),
            Decimal(str(row["exit_factor"])),
            int(row["entry_effective_cents"]),
            int(row["exit_effective_cents"]),
            int(row["quantity"]),
            pd.Timestamp(row["entry_date"]).date(),
            pd.Timestamp(row["exit_date"]).date(),
        )
        for key in (
            "price_repair_label",
            "cash_fee_ratio",
            "impact_ratio",
            "cost_adjusted_proxy",
            "entry_notional_cents",
            "cash_fee_estimate_cents",
            "impact_estimate_cents",
            "event_proxy_pnl_yuan",
            "batch_proxy_contribution",
        ):
            if not np.isclose(float(row[key]), expected[key], rtol=1e-12, atol=1e-12):
                raise ValueError("low-vol cost decomposition mismatch")


def _mean(values: pd.Series) -> float | None:
    return float(values.mean()) if len(values) and values.notna().any() else None


def _group(frame: pd.DataFrame) -> dict[str, Any]:
    known = frame.loc[frame.status.eq("proxy_computable")]
    returns = known.cost_adjusted_proxy.astype(float)
    bought = frame.loc[frame.bought.eq(True)]
    return {
        "intents": len(frame),
        "affordable": int(frame.quantity.gt(0).sum()),
        "bought": len(bought),
        "statuses": {status: int(frame.status.eq(status).sum()) for status in STATUSES},
        "computable": len(known),
        "gross_mean": _mean(known.price_repair_label),
        "cash_fee_mean": _mean(known.cash_fee_ratio),
        "impact_mean": _mean(known.impact_ratio),
        "net_mean": _mean(returns),
        "median": float(returns.median()) if len(returns) else None,
        "worst": float(returns.min()) if len(returns) else None,
        "worst_5pct_mean": _mean(returns.nsmallest(max(1, ceil(len(returns) * 0.05)))),
        "event_proxy_pnl_yuan_sum": float(known.event_proxy_pnl_yuan.sum()) if len(known) else None,
        "blocked_exit_events": int(bought.blocked_days.gt(0).sum()),
        "blocked_exit_fraction_of_bought": float(bought.blocked_days.gt(0).mean())
        if len(bought)
        else None,
        "delay_sessions_mean_known_exit": _mean(bought.exit_delay_sessions),
        "delay_sessions_max_known_exit": float(bought.exit_delay_sessions.max())
        if bought.exit_delay_sessions.notna().any()
        else None,
    }


def _interval(
    batches: pd.DataFrame, numerator: str, denominator: str | None = None
) -> dict[str, Any]:
    """Resample calendar positions, retaining missing months inside each year."""
    rng = np.random.default_rng(20261022)
    top, bottom = np.zeros(2000), np.zeros(2000)
    for _, group in batches.groupby("year", sort=True):
        group = group.sort_values("month")
        n = len(group)
        width = min(3, n)
        starts = rng.integers(0, n - width + 1, size=(2000, ceil(n / width)))
        indices = (starts[:, :, None] + np.arange(width)).reshape(2000, -1)[:, :n]
        values = group[numerator].to_numpy(dtype=float)[indices]
        weights = (
            group[denominator].to_numpy(dtype=float)[indices]
            if denominator
            else np.ones_like(values)
        )
        valid = np.isfinite(values) & np.isfinite(weights) & (weights > 0)
        top += np.where(valid, values, 0).sum(axis=1)
        bottom += np.where(valid, weights, 0).sum(axis=1)
    samples = top[bottom > 0] / bottom[bottom > 0]
    return {
        "low": float(np.quantile(samples, 0.025)) if len(samples) else None,
        "high": float(np.quantile(samples, 0.975)) if len(samples) else None,
        "valid_resamples": len(samples),
        "resamples": 2000,
        "block_months": 3,
        "seed": 20261022,
    }


def summarize(
    events: pd.DataFrame, months: list[dict[str, Any]]
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Unknown events remove a full batch from pairing, never from event denominators."""
    scenarios, records = {}, []
    for bp in (10, 25):
        subset = events.loc[events.cost_bp.eq(bp)]
        scenario: dict[str, Any] = {}
        for variant in ("low_vol", "liquidity"):
            frame = subset.loc[subset.variant.eq(variant)]
            scenario[variant] = _group(frame)
            scenario[variant]["by_year"] = {
                str(year): _group(
                    frame.loc[frame.signal_date.astype(str).str.startswith(str(year))]
                )
                for year in sorted({m["year"] for m in months})
            }
        batch_rows = []
        for month in months:
            record: dict[str, Any] = {
                "cost_bp": bp,
                "month": month["month"],
                "year": month["year"],
                "signal_date": month["signal_date"],
            }
            for variant in ("low_vol", "liquidity"):
                frame = subset.loc[
                    subset.variant.eq(variant)
                    & subset.signal_date.astype(str).eq(str(month["signal_date"]))
                ]
                known = frame.loc[frame.status.eq("proxy_computable")]
                complete = (
                    month["selection_known"]
                    and frame.status.isin((*KNOWN_CASH, "proxy_computable")).all()
                )
                record[variant + "_batch"] = (
                    float(known.batch_proxy_contribution.sum()) if complete else None
                )
                record[variant + "_known_event_sum"] = float(known.cost_adjusted_proxy.sum())
                record[variant + "_known_events"] = len(known)
                record[variant + "_intents"] = len(frame)
                record[variant + "_unknown_events"] = int(
                    (~frame.status.isin((*KNOWN_CASH, "proxy_computable"))).sum()
                )
            a, b = record["low_vol_batch"], record["liquidity_batch"]
            record["paired_excess"] = a - b if a is not None and b is not None else None
            batch_rows.append(record)
        batches = pd.DataFrame(batch_rows)
        paired = batches.loc[batches.paired_excess.notna()]
        scenario["paired"] = {
            "known_dates": len(paired),
            "planned_months": len(months),
            "mean_excess": _mean(paired.paired_excess),
            "low_vol_batch_mean": _mean(paired.low_vol_batch),
            "liquidity_batch_mean": _mean(paired.liquidity_batch),
            "dates": paired.signal_date.tolist(),
            "interval": _interval(batches, "paired_excess"),
            "by_year": {
                str(year): {
                    "known_dates": int(paired.year.eq(year).sum()),
                    "mean_excess": _mean(paired.loc[paired.year.eq(year), "paired_excess"]),
                }
                for year in sorted({m["year"] for m in months})
            },
        }
        for variant in ("low_vol", "liquidity"):
            scenario[variant]["known_batch_dates"] = int(batches[variant + "_batch"].notna().sum())
            scenario[variant]["net_mean_interval"] = _interval(
                batches, variant + "_known_event_sum", variant + "_known_events"
            )
        scenarios[str(bp)] = scenario
        records.extend(batch_rows)
    main = scenarios["10"]
    indicators = [main["low_vol"]["net_mean"], main["paired"]["mean_excess"]]
    conclusion = (
        "not_supported"
        if any(value is not None and value <= 0 for value in indicators)
        else "not_evaluable"
        if any(value is None for value in indicators)
        else "promising_in_proxy_scope"
    )
    metrics = {
        "research_conclusion": conclusion,
        "research_basis": "adjusted_price_proxy",
        "history_seen_before": True,
        "cash_return": 0,
        "cost_scenarios": scenarios,
        "coverage": {
            "planned_months": len(months),
            "signal_dates": sum(m["signal_date"] is not None for m in months),
            "selection_known_months": sum(m["selection_known"] for m in months),
            "intents_all_costs": len(events),
            "months": months,
        },
        "evidence_note": "样本与区间仅提示证据强弱; 已见历史, 非独立样本外。",
    }
    return metrics, pd.DataFrame(records)


def report_text(metrics: dict[str, Any]) -> str:
    """Render the decision without equating software completion to profitability."""
    lines = [
        "# A 股低波动中期选股 V1",
        "",
        f"研究结论: `{metrics['research_conclusion']}`。软件完成不代表策略有效。",
        "",
        "固定 126 日低波动排名、前 20 名、T+1 买入及 T+21 开盘退出; 全部为已见历史。",
        "复权价格代理不代表实际结清; 分红税、到账时间、股份变化和固定数量成本均存在近似。",
        "未成交和不可负担的名额保持现金; 未知事件不填零, 包含未知的整月不进入批次配对。",
        "事件均值与月批次收益分别解释; 代理损益合计不是账户盈亏, 尾部统计不是账户最大回撤。",
        "",
        f"计划月份 {metrics['coverage']['planned_months']}; "
        f"选择范围已知月份 {metrics['coverage']['selection_known_months']}。",
        "",
        "| 冲击 | 方案 | 可计算/意图 | 费前均值 | 现金费用 | 冲击损耗 | 费后均值 | 最差5%均值 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    def pct(value: float | None) -> str:
        return "未知" if value is None else f"{value:.3%}"

    for bp, scenario in metrics["cost_scenarios"].items():
        for variant in ("low_vol", "liquidity"):
            row = scenario[variant]
            lines.append(
                f"| {bp}bp | {variant} | {row['computable']}/{row['intents']} | "
                + " | ".join(
                    pct(row[k])
                    for k in (
                        "gross_mean",
                        "cash_fee_mean",
                        "impact_mean",
                        "net_mean",
                        "worst_5pct_mean",
                    )
                )
                + " |"
            )
        pair = scenario["paired"]
        lines.extend(
            [
                "",
                f"{bp}bp: 共同已知月份 {pair['known_dates']}, "
                f"等权月批次基线增益 {pct(pair['mean_excess'])}; "
                f"描述性区间 [{pct(pair['interval']['low'])}, {pct(pair['interval']['high'])}]。",
                "",
            ]
        )
        for variant in ("low_vol", "liquidity"):
            row = scenario[variant]
            lines.extend(
                [
                    f"{bp}bp {variant}: 收益中位数 {pct(row['median'])}, "
                    f"最差 {pct(row['worst'])}, 受阻退出占买入事件 "
                    f"{pct(row['blocked_exit_fraction_of_bought'])}。",
                    f"已观察退出的平均/最大延迟市场日: "
                    f"{row['delay_sessions_mean_known_exit']}/{row['delay_sessions_max_known_exit']}。",
                    f"完整状态分母: {row['statuses']}。",
                    "逐年费后事件均值: "
                    + "; ".join(
                        f"{year}={pct(group['net_mean'])} ({group['computable']} 笔)"
                        for year, group in row["by_year"].items()
                    ),
                    "",
                ]
            )
    lines.extend(
        [
            "主判断只使用 20 日、10bp 费后事件均值及月批次配对增益; "
            "任一有效指标非正即结束此版本, 不调参数翻案。",
            "结果为正也须结合覆盖与尾部风险决定是否另行冻结验证; 本批不开发连续组合。",
            "区间采用各年份内连续三个月块、2000 次重采样, 缺失月份位置保留, 不跨年拼接。",
            "逐年收益、全部状态、月度资格分母及延迟天数见 metrics.json; "
            "逐月配对见 date-batches.csv.gz。",
            "消费时记录来源内容摘要, 发布验证保存产物和统计, 不重复全量 raw。"
            "时间戳仅提示来源变化。",
        ]
    )
    return "\n".join(lines) + "\n"
