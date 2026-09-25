# swing_economic_v3 首折证据不足归档（2026-09-25）

> 运行状态：`completed`；研究决策：`insufficient_evidence`，原因 `insufficient_calibration_b`。这是按冻结门槛完成后的停止结果，不是命令故障、策略通过或统计意义上的盈利能力判定。

## 结论与边界

V3-1 的压缩侧表及第一折拟合、校准 A、校准 B 已发布。校准 A 达到样本门槛；校准 B 的实际政策只在 2 个入场日成交 4 笔，低于至少 40 日、100 笔的要求，且校准账户净亏损。`pilot_continue=false`；第一折评价段、后两折、V3-2、前瞻观察及模型晋级均未执行。不得按本次结果降低正收益筛选门槛、改变费用或退出期限、重选模型，亦不得将 4 笔观察到的亏损写成可靠的全历史策略效果估计。

此前 V3-0 规则现金归因在**另一份计划** `2ff5867c2d71aa20` 下完成；压缩布局变更后，V3-1 的新计划为 `d8fdf1e5930a4eb1`。两者使用同一 Round2 数据 generation 和规则实验，但诊断 manifest 的 `plan_id` 并非新计划 ID。本文分别保存两份证据，不把它们称为同计划的完整 V3-0/V3-1 链路。旧规则研究本身的 `research_rejected` 结论见[Round2 M2 归档](swing-round2-m2-rule-research-20260924.md)。

## 冻结身份

| 项目 | 记录值 |
| --- | --- |
| 合同与研究计划 | `swing_economic_v3`；`d8fdf1e5930a4eb1` |
| 代码提交 | `ceff19437d6293ba93abce5b56d83f68b3fe8d34`；计划记录的工作树差异哈希为 SHA-256 空内容值 |
| 数据 generation | `20260922T114859477316Z` |
| 来源快照 | `9afbf4928357d37f92b256e288d6a46ec60a3a23546e3dbb8ca7cec8c81cffe1` |
| 研究截止信号日 | `2026-09-04` |
| 压缩侧表 | `d8fdf1e5930a4eb17199fa9a`；`69` 个 `YYYY-MM.csv.gz` 分片 |
| 试运行目录 | `d8fdf1e5930a4eb1-fold1` |
| 物理预算 | 侧表最多 2 GiB，进程峰值 RSS 最多 512 MiB |

计划保存于 `outputs/short_swing/v3/plans/d8fdf1e5930a4eb1/plan.json`。侧表与试运行分别保存在 `outputs/short_swing/v3/sidecars/d8fdf1e5930a4eb17199fa9a/`、`outputs/short_swing/v3/pilots/d8fdf1e5930a4eb1-fold1/`。这些本地产物被 Git 忽略；本文记录哈希和结论，**不构成逐笔交易或压缩侧表的备份**。

## 实际执行与门槛

| 阶段 | 持久化结果 | 冻结条件与决定 |
| --- | --- | --- |
| 侧表 | `completed`；保留 6,681,568 行，其中 `available` 6,529,117 行、`feature_unavailable` 152,451 行 | 69 个分片均有大小与 SHA-256，`month_index.csv` 和 manifest 汇总一致 |
| 侧表资源 | 写入 410,228,085 压缩字节；峰值 RSS 262,959,104 字节；用时 781.37 秒 | 低于 2 GiB / 512 MiB 预算；源顺序读取 11,080,040,448 字节，无多次源全表扫描 |
| 拟合 | 756 个日期、1,010,456 个训练样本；拟合次数 1；矩阵条件数 168.74 | 单一日期等权岭回归，不是新模型搜索；不代表交易效果 |
| 校准 A | `delta=-0.004849218717778379`；225 笔已知事件、59 个入场日 | 通过至少 100 笔、40 日的数值校准门槛 |
| 校准 B | 4 笔已知买入、2 个入场日；4 笔按时卖出；按时费用后盈利 0 笔 | 不足至少 100 笔、40 日；胜率 bootstrap 下界为 `null`，不能按零或过半代替 |
| 校准 B 账户 | 初始 50,000.00 元，最终 48,892.34 元；收益 -2.21532%，最大回撤 -2.21532% | 收益必须大于零；现金平均日收益单侧下界 `-0.0005194075234533015`，也不通过大于零门槛 |
| 后续 | `pilot_continue=false`；`account_lineage_count=1`；没有评价段账户文件 | 按合同停止，不运行第一折评价和后两折 |

校准 B 的账户按 129 个日历会话记录 NAV：8 笔已成交订单为 4 买 4 卖，另有 6 笔买入因当日新增仓位上限被拒绝；无未知订单、阻塞退出或未平仓。成交现金变动合计 `-110,766` 分，与 `5,000,000 - 110,766 = 4,889,234` 分的最终现金及 NAV 一致。试运行侧表读取 725,106,391 字节、源 CSV 读取 0 字节、峰值 RSS 257,794,048 字节、用时 258.11 秒。小样本实际亏损是已观察事实，研究决策仍应按报告记为 `insufficient_evidence`，不能改称已完成的评价拒绝。

## 关联的 V3-0 诊断

旧计划 `2ff5867c2d71aa20` 的诊断目录为 `outputs/short_swing/v3/diagnosis/20260925T053419835079Z/`；其 `execution_status=completed`、`attribution_status=complete`、`research_decision=not_evaluated`。已有 Round2 固定规则实验的 2,460 笔交易与现金/NAV 对账：毛损益 `+1,277,980` 分，费用与冲击合计 `5,040,244` 分，净损益 `-3,762,264` 分；初始 `5,000,000` 分，最终现金及 NAV `1,237,736` 分，未配对成交为零。价格分解中 2,408 笔标记 `complete`，52 笔仅能标记 `economic_proxy`（公司行为现金流未独立取得），缺失证据表无业务行。诊断解释的是原规则失败构成，不是 V3 模型的校准 B 或同计划前瞻验证。

## 原始证据索引

以下 SHA-256 于 2026-09-25 从本机已发布的小型产物独立读取；月分片逐文件哈希存放于原始侧表 manifest，不在 Git 中重复收录。若这些本地文件被清理，本文只能验证曾经记录的身份与摘要，不能还原 CSV 内容。

| 相对 `outputs/short_swing/v3/` 的路径 | 字节 | SHA-256 |
| --- | ---: | --- |
| `plans/d8fdf1e5930a4eb1/plan.json` | 6,944 | `bed725d434636cb2957ef4565675efc2d902073fe7d6c1504675e302fdef4e0c` |
| `sidecars/d8fdf1e5930a4eb17199fa9a/manifest.json` | 14,951 | `ae03bb67e3be8394eb12f04698fb5732930fdbd3279ef60f46f831495ec9eacc` |
| `sidecars/d8fdf1e5930a4eb17199fa9a/month_index.csv` | 7,170 | `5e397a7ceb0e5bb7cda64051c992e3f8252533d5199addefd70a5c114e6623f6` |
| `pilots/d8fdf1e5930a4eb1-fold1/result.json` | 45,214 | `51fab783b12399becfde99eecef6f6895ad51cd7e373bc8fb5d181db0560736e` |
| `pilots/d8fdf1e5930a4eb1-fold1/calibration_b_orders.csv` | 1,869 | `ba1804757015796ad99e53f7f4a7189d3767d1d68ff22f1831e6c7a3edb0c163` |
| `pilots/d8fdf1e5930a4eb1-fold1/calibration_b_fills.csv` | 1,407 | `ffe2961be5442c6cc83e580f294de00dc062fed9dfc5c2a7625bb1ff967f30e8` |
| `pilots/d8fdf1e5930a4eb1-fold1/calibration_b_nav.csv` | 7,179 | `6c2551e50cccc32624bee5779e75c451094ab44c4fb634cc64760511dc1af5bc` |
| `diagnosis/20260925T053419835079Z/manifest.json` | 595 | `ec7a987214cf56a86c7725bad7be62b20a7459213580916773ca4ca3d6ab1dff` |
| `diagnosis/20260925T053419835079Z/reconciliation.json` | 265 | `7593a8666e0cc380da320100d2ef818e867c74dc3cdc9b1d0faf95937742f1d0` |
| `diagnosis/20260925T053419835079Z/rule_trade_attribution.csv` | 496,559 | `bdd4452b28f7c7630553fe97ad6f825df4b76a70b2857a789045b45f5e4c45a1` |

旧的 `outputs/short_swing/v3/sidecars/.2ff5867c2d71aa20eeb87235.tmp/` 是超过原 2 GiB 预算后保留的未发布 CSV，不是本次压缩侧表，也不作为有效研究输入。本次归档不删除它或任何正式 generation、研究产物和数据库。若未来提出新经济合同，应从独立假设与数据时点重新注册；本次负面和不足证据不能用反向调参抹去。
