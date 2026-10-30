# 历史实验与失败经验索引

2026-09-26 的[运行产物清理记录](project-artifact-cleanup-20260926.md)与[380 文件逐项清单](project-artifact-cleanup-20260926-manifest.md)已生成；原有 12 份研究 Markdown 已移入 [runtime-notes](runtime-notes/README.md)。`outputs/` 已由用户手动删除；清单保留删除前哈希，但本机已不能用原件重新核对。

本目录保存当时的假设、合同、运行身份、拒绝原因及证据边界；**不是**当前开发任务列表或策略推荐。以下数字摘自相应日期的归档，未对活动数据库重新计算收益。2026-09-26 只核查了下文列出的部分本地 JSON 是否仍存在；文件存在不能代替哈希、行数或经济复核。每次新研究应从新的假设、时点、冻结指标与停止条件开始，不在拒绝后的样本上调阈值宣称通过。

| 实验 / 证据 | 已核验的历史决定 | 可复用的经验和未完成事项 |
| --- | --- | --- |
| [低波动 V1 归因与小账户复盘](../research/low-vol/v1/retrospective-20261028.md) | 2026-10-23 原研究 `not_supported`；2026-10-28 归因完成，持续持仓候选证据不足，建议换方向 | 费用敏感性不等于新收益；比较基线须披露可负担性与现金差异；名单持续性不等于连续持仓优势，后续适配 5万—10万元、3—5只股票 |
| [旧涨停 v1/v2](limit-up-experiment-history.md) | 命中率与排名改善未稳定转成费后账户收益；旧入口已清理 | 不跨标签或股票池拼接成绩；须以可交易账户和成本检验，而非分类指标晋级 |
| [多因子共振](multi-factor-resonance-failure-lessons.md) | 研究门槛拒绝、缺输入字段的运行失败、因子筛选拒绝是三种不同状态；未做锁定测试 | 保持源数据、模型和研究字段同一身份；工程能运行不等于经济增量或全市场无效 |
| [短持有 CSV 事件研究](experiment-consolidation-20260924.md) / [历史输入合同](short-holding-research-development.md) | 2026-09-15 全历史最终段三条规则的收益与相对随机胜率下界均未同时大于零；停止继续 | 日历与可用时点统一；未知执行、受阻退出、未买入单独计数，不将 CSV 事件统计冒充真实成交 |
| [short_swing_v1 固定规则](short-swing-rule-research-rejection-20260921.md) / [设计审计](mystery_quant_01_design_audit.md) / [P2 合同](mystery_quant_02_development_contract.md) | 201 trial 已完成但规则仅 62 笔，总收益 -2.912380%，25 bp -5.854080%，`research_rejected` | 样本和绝对收益门槛同时审视；保留旧规则为基线，不能依据本次结果搜 seed、期限或阈值 |
| [Round2 M1/M2](swing-round2-m2-rule-research-20260924.md) / [审计](mystery_quant_round2_audit.md) / [历史合同](mystery_quant_round2_development.md) | M1 更正批次、日历、延期退出语义；M2 2,460 笔、基本收益 -75.245280%，25 bp -96.683820%，`research_rejected` | 批次长度不能改变研究样本；相对 199/200 个也亏损的随机账户占优不等于盈利。历史比较并非独立样本外 |
| [Round2 M3](experiment-consolidation-20260924.md) | 固定线性模型和树模型均被校准经济价值门槛拒绝；原树模型一次不收敛，修正求解后仍不盈利 | 区分求解器失败与经济失败；M4 完整账户比较和 M5 前瞻观察无已完成证据，不发布模型指针 |
| [V3 首折](swing-v3-first-fold-insufficient-evidence-20260925.md) / [审计](mystery_quant_v3_audit.md) / [历史合同](mystery_quant_v3_development.md) | V3-1 `completed` 但校准 B 只有 4 笔、2 个入场日，`insufficient_evidence`；评价段与后两折未执行 | 与 V3-0 现金归因属于不同计划 ID；成本、入场前涨幅、规则现金损益须分解，不能把小样本负收益或缺证说成完整策略结论 |
| [revision 4 优化背景](lightgbm_limit_up_optimization.md) / [模型验收](../platform/model-correctness-observation-acceptance.md) | 两次受控优化在内层被拒；后续普通训练不等于候选晋级 | 验证窗口不是独立最终测试；前瞻观察另有冻结与捕获状态，不能由训练完成推断有效 |

## 证据与清理边界

各实验的 run ID、哈希、样本数、成本压力和局限由表内原档保存。[2026-09-24 汇总](experiment-consolidation-20260924.md)还记录了当时隔离目录的准确清理清单，不把它误称为已释放空间。归档文档只能保存摘要；复算需要重新构建当时的 `outputs/` 原件及输入快照。2026-09-26 删除前只读确认过 V3 的 `plan.json`、侧表 `manifest.json`、首折 `result.json`，短持有 `uncertainty.json` 和 Round2 线性模型 `calibration.json`；当时未检查全部运行目录，也未重新核对存储的 SHA-256。这些文件现已随 `outputs/` 删除。

2026-09-26 当时将第一版设计审计、P2 合同、短持有冻结合同、Round2 两份合同、V3 两份合同和旧优化背景共八份文档从 `docs/` 移入本目录，保留原文与历史提交。`docs/` 顶层保留当前架构、编码规范、平台数据/模型合同、数据与模型验收记录、CPU 缓存技术说明及迁移清单。历史合同里的「待实施」「下一阶段」与当时命令只是时间点记录，实际能力以当前 CLI 和源码为准。本次唯一从版本库删除的文件是 `scripts/.gitkeep`：该目录没有实际脚本，占位内容仍可从 Git 历史恢复；没有删除实验报告或业务代码。

不清理活动库、`.env`、`outputs/` 的正式 generation、研究报告、模型权重、指针或归档引用的原件。只有在核实具体目录已无指针或审计依赖、记录精确清单及原始哈希，并明确可以失去逐行复核能力时，才考虑后续删除。新经济研究需另立假设和继续/停止标准；不得用已有拒绝结果反向选参数。

## surge 历史材料与当前文档入口

V1 历史文档集中于[surge-v1](surge-v1/README.md)。原 V2 停止合同及后续接口诊断见[V2 文档](../research/surge/v2/README.md)；新精度政策研究见[当前研究](../research/surge/precision/README.md)。平台规范和指南现按主题分类，完整目录见[文档导航](../README.md)。原 runtime-notes 文字原件保持原位置与内容，已有归档中的日期、旧路径和清理事实仍是历史记录。

## 新精度政策研究停止（2026-10-13验收）

surge-precision-20261007-v1完成真实研究、正式study复核及freeze，停止为no_candidate / insufficient_evidence；748个NAV已知、116个未知，20个配方缺证、4个年度门槛失败，最终段未运行。新政策未提供盈利证据；未知权益不补值，不据失败结果调门槛。完整结果与可复用经验见[收尾验收](../research/surge/precision/surge-precision-acceptance-20261013.md)。

## 全面复盘与独立新机制（2026-10-13）

[全面复盘](../research/adaptive-short/v1/retrospective-20261013.md)汇总旧实验、核对现存 surge 原件并分解代表交易成本；已删除的旧原件仍仅采用本目录归档数字。结论区分目标错配、毛收益不足、费用消耗和输入/样本缺证，不把放宽门槛解释为旧策略已成功。

[adaptive-short V1](../research/adaptive-short/v1/README.md)另立短期相对回撤修复假设，最小 probe 已实现，完整工程验收与真实预检已核验；2026-10-14 权益样本接入阶段 997 项验收通过，两例独立权益结算阶段 1048 项验收及保存来源核查通过。税款扣收及全类型覆盖仍缺证，四年 probe 未启动。历史合同、原件和停止条件继续保留；新版不恢复旧失败实验，不把已见历史称为独立未见样本。
