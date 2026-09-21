# short_swing_v1 规则基线研究拒绝归档

> 状态：已归档。本文固化一次完整 P2 历史研究的决策证据，不是模型合同、交易授权或新的调参目标。

## 1. 归档结论

`short_swing_v1` 规则选择器完成了合同范围内的全历史回放，但未达到研究晋级门槛，结论为 `research_rejected`。这不是程序运行失败：命令返回 `status=completed`，201 个 trial 和完整账户报告均已原子发布。

规则基线保留为当前研究对照，不训练模型、不创建模型权重、不更新模型 `current.json`，也不接入日常 profile 或自动交易。相对随机对照的优势只作为诊断信息，不能把绝对亏损改写成通过。

## 2. 运行身份

| 字段 | 值 |
| --- | --- |
| 研究命令 | `uv run --no-sync mystery-quant swing research --start-date 2017-01-03 --end-date 2026-09-04 --suite core` |
| 研究实验 | `20260921T020953629949Z-research-c99d7849e5ea` |
| 运行状态 | `completed` |
| 研究结论 | `research_rejected` |
| 合同 ID | `short_swing_v1` |
| 合同哈希 | `c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2` |
| 数据集 generation | `20260920T075659463675Z` |
| 信号区间 | `2017-01-03` 至 `2026-09-04` |
| 账户日历区间 | `2017-01-03` 至 `2026-09-10` |
| 规则选择器 | `rule_trend_pullback_v1` |
| 随机对照 | `random_control_v1`，固定 200 个 seed |
| 日历质量 | `observed_calendar_only` |
| 模型状态 | `deferred_p3` |

研究产物位于被忽略的本机目录，不作为 Git 交付物：

```text
outputs/short_swing/research/20260921T020953629949Z-research-c99d7849e5ea/
```

## 3. 关键结果

| 指标 | 基线结果 | 合同要求/说明 |
| --- | ---: | --- |
| 研究会话数 | 2354 | 至少 252；通过 |
| 完成交易数 | 62 | 至少 200；不通过 |
| 最终净值 | 48,543.81 元 | 初始 50,000 元 |
| 基线总收益 | -2.912380% | 必须为正；不通过 |
| CAGR | -0.315906% | 采用 252 日年化 |
| 最大回撤 | -6.599596% | 预算 12%；通过 |
| 规则跑赢随机对照 | 191 / 200（95.5%） | 诊断项，不是绝对收益门槛 |
| 随机对照总收益均值 | -8.619279% | 仅作相对位置参考 |
| 规则对现金平均日收益差 | -0.00000121898 | 20 日 bootstrap 下界为负 |

成本压力情景如下：

| 冲击假设 | 完成交易数 | 总收益 | 最大回撤 |
| ---: | ---: | ---: | ---: |
| 25 bp | 60 | -5.854080% | -8.764282% |
| 50 bp | 61 | -10.650740% | -12.721040% |

固定移动块 bootstrap 使用 2000 次、20 日主块，10/40 日为敏感性检查。规则对现金的 20 日主块结果为：

```text
paired_session_count = 2354
mean_daily_difference = -1.2189756603551625e-05
one_sided_95_lower_bound = -3.990904602270694e-05
```

规则相对随机对照均值的 20 日下界为正，但随机对照自身总收益均值为负，且规则绝对总收益仍为负；该相对结果不构成晋级依据。

## 4. 拒绝原因与基线处理

本次报告记录的拒绝原因为：

1. `rule_not_net_profitable`：基线费后总收益为负。
2. `insufficient_oof_trades`：62 笔完成交易低于 200 笔门槛。
3. `rule_vs_cash_uncertainty_lower_bound_non_positive`：规则相对现金的移动块不确定性下界为负。
4. `stress_25bp_not_net_profitable`：25 bp 成本压力下总收益仍为负。

以下状态保持不变：

- 保留 `rule_trend_pullback_v1` 作为规则基线和后续比较基准。
- 没有 `outputs/short_swing/models/` 或模型 `current.json`；P3 仍为 `deferred`。
- 不从相对随机对照优势推导盈利能力，不按本次结果继续搜索阈值、费用或持有期。
- 不把本次回放称为无偏样本外成绩，也不把它当作前瞻观察或自动交易授权。

## 5. 证据清单

| 文件 | 用途 | SHA-256 |
| --- | --- | --- |
| `manifest.json` | 实验身份、合同、数据 generation、trial 数和结论 | `23713527ffc3c11413a7231a7fa9fd8c70bb20eabfd68656bd5b03166730f732` |
| `metrics.json` | 规则、随机对照、压力情景和 bootstrap 明细 | `801bfa97165490177ea2eee7a937b6d331e729b52d08618735a97d1ce445b55e` |
| `audit.md` | 人工审核摘要和执行边界 | `79f3631730aa6f0094ce914a6f74498e064ae3cd457006a5094b52816cca51b1` |

产物行数核对：`trial_registry.csv` 201 行、`candidate_intents.csv` 36,180 行、`orders.csv` 49,010 行、`fills.csv` 25,660 行、`trades.csv` 12,830 行、`nav.csv` 473,154 行；`folds.csv` 和 `oof_predictions.csv` 按 P2 规则研究合同为空文件，仅保留表头。

本归档对应的开发合同为[short_swing_v1 开发合同](../mystery_quant_02_development_contract.md)。后续若重新开启 P3，必须另行形成固定候选合同和审批记录，不能把本次拒绝结果当作调参授权。
