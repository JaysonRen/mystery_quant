# adaptive-short V1 内存接续验收与时间预算停止

日期：2026-10-21。工程验收通过，真实接续已运行，停止记录独立复核通过。最终研究结论仍为 `budget_exceeded`，没有发布完整机制经济结论。

## 工程验收

用户运行报告：`outputs/verification/adaptive-short-mechanism-memory-20261021/20261021T0313290031340Z/`。Ruff、格式、Mypy、pytest 按顺序通过；pytest 为 **1261 passed in 3613.17s**。四份日志的大小、SHA-256、前后源清单、成功指针及当前 310 份验收输入全部匹配，215 份执行代码与冻结接续输入一致。

验收记录位于新任务 `handoff/engineering-acceptance.json`。本次没有重复运行完整 pytest；后续仅更新结果文档。

## 真实接续结果

| 项目 | 结果 | 证据边界 |
| --- | --- | --- |
| 旧月块兼容 | 38/38 月候选、两成本意图逐项一致 | 旧执行语义另外由已验收离线反例和原代码快照约束 |
| 月块计算 | 48/48 月已保存，新增 2024 年 3—12 月 | 完成月块不等于完整研究验收 |
| raw 内容复验 | 116/377 份完成，尚缺 261 份 | 完成部分未发现不一致；不能推断其余来源一致 |
| 主计算峰值 RSS | 865,607,680 字节，约 825.51 MiB | 新进程低于 2 GiB；旧进程超限峰值单独保留 |
| 主计算额度 | 1632 秒，停止快照约 1633.03 秒 | 时间触限；采样和 Python 中断边界存在约 1 秒延迟 |
| 独立复核 | 7.41 秒，预留上限 60 秒 | 核验父原件、已保存月块文件及停止记录，不是全量收益与统计验收 |
| 累计用量 | 约 7147.46 秒，即 119 分 7.46 秒 | 保守采用停止快照与复核最终快照；仍在原 7200 秒内 |
| 产物额度 | 父目录、新目录、基线与工程报告合计峰值口径约 221.48 MiB | 低于原合计 1 GiB 限额 |
| 终态 | `execution_status=completed`，`research_conclusion=budget_exceeded`，`reason=elapsed` | 零退出码表示停止报告正常保存，不表示策略通过 |

主计算完成全部月份后，转入逐份 raw 切片内容摘要复验；耗时在该阶段触限。当前瓶颈是来源复验，不再是新进程内存。逐切片复验发生重复窗口读取的成本；本次没有降低核验标准或跳过未完成来源。

`source-verification.json` 的 `raw_content_verified=true` 仅描述已完成条目的核验方式；必须同时检查 `verified=116`、`total=377`，不得将这个布尔字段解释为全来源复验完成。

## 证据位置与未完成事项

新任务：`outputs/adaptive_short_mechanism/adaptive-short-mechanism-20261021-v1-m1/`。

- `handoff/continuation-input.json`：冻结父子关系、来源、合同、代码和继承预算。
- `.work/diagnostic/compatibility.json`：38 月兼容结果。
- `.work/diagnostic/checkpoint.json` 与 `blocks/`：48 月保存块。
- `.work/diagnostic/source-verification.json`：116/377 内容复验进度。
- `.work/diagnostic-stop.json`、`.work/diagnostic-resources.json`：时间停止与资源记录。
- `handoff/result-review.json`、`.work/review-resources.json`：独立复核，状态为 `budget_stop_record_verified`，父原件未变。

没有发布最终 `diagnostic/`。工作目录中的指标属于尚未完整验收的中间产物：剩余来源、最终发布、全量收益代理、费用分解、配对统计及决定的独立复算尚未完成。不能据此宣称本机制有优势或已被证伪。严格 probe 继续为 `input_limited`，权益限制、结算缺口和原策略参数保持原合同状态。

## 下一步建议与停止边界

本 ID 已为预算停止终态，不使用 `--resume`，不挪用复核剩余时间，不自动追加额度。原父任务同样保留终态。

下一步应仅研究来源复验的读取与摘要性能，复用 48 个保存月块；先用离线反例证明优化前后切片摘要、缺行及分区观测判定一致，再制定独立的最终来源核验与发布合同。不得先重跑四年信号，不能用数据库元数据一致替代 raw 内容一致，也不能将本次部分复验直接提升为全部通过。

后续真实作业需要另行确定有限预算和新身份；当前没有自动启动新计算、权益补证、模型或连续账户开发。本轮零 HTTP、零回补，不提交或推送。

冻结的[开发补充](mechanism-memory-development-20261021.md)、[审计说明](mechanism-memory-audit-20261021.md)、[机器合同](mechanism-memory-contract-20261021.json)及[原停止验收](mechanism-stop-20261021.md)保留；[交接说明](mechanism-memory-implementation-20261021.md)更新为本次完成状态。
