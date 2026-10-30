# 文档导航

2026-10-29 最新验收：[收益驱动小账户 V1 软件验收](research/capital-growth/v1/acceptance-20261029.md)完成，原全量1079项通过、唯一文档日期失败定向复验通过，三项静态检查通过；保留原始失败记录。三批主体按[算法](research/capital-growth/v1/algorithm.md)与[开发合同](research/capital-growth/v1/development.md)实现，下一步由用户启动真实compare，详见[运行交接](research/capital-growth/v1/implementation-20261028.md)。真实覆盖、经济决定及夜间实机运行尚未验证。

2026-10-28完成：[项目复盘与低波动 V1 小账户归因](research/low-vol/v1/retrospective-20261028.md)。保存产物成本、集中度、比较分母及“5万—10万元 × 3只/5只”信号时适配核对完成；结论为“证据不足，建议换方向”，不立项低波动持续持仓或连续组合，旧研究结论不改写。

最近完成的独立研究：[A 股低波动中期选股 V1](research/low-vol/v1/development.md)。2026-10-23 [运行验收](research/low-vol/v1/acceptance-20261023.md)完成，1038 项 pytest 通过，48 月、3840 条事件保存产物核验通过；10bp 费后事件均值 −0.12909%，月批次配对增益 +0.30745 个百分点。主方案自身均值非正，研究结束，不启动该研究连续组合；[手动运行交接](research/low-vol/v1/implementation-20261022.md)保留操作记录，无需重复验收。

此前 [adaptive-short V2](research/adaptive-short/v2/adaptive-short-v2-development.md) 第一、二批软件及真实 48 月动态产物已验收，1016 项 pytest 通过；动态结果不支持继续，此版本结束，见[代码交付与运行验收](research/adaptive-short/v2/implementation-20261022.md)。下方 V1 合同与验收保留历史语境，不再作为新研究的公告或全量复验前置条件。

2026-10-21 内存接续验收：1261 项工程通过，310 份输入身份一致；38 月兼容通过，48/48 月已保存。新进程峰值约 826 MiB，来源内容复验完成 116/377 后时间触限；停止记录独立复核通过，累计约 119 分 7 秒。研究仍为 `budget_exceeded`，尚无完整经济结论；严格 probe 保持 `input_limited`。本任务不再恢复，无需重跑完整工程脚本。见[验收与下一步](research/adaptive-short/v1/mechanism-memory-acceptance-20261021.md)。

2026-10-19：[正文补证验收与可行性决定](research/adaptive-short/v1/equity-body-acceptance-20261019.md)记录 1179 项工程通过、292 份身份核验、八份 PDF/文本及目标条款审阅，累计 20 次 HTTP；剩余 136 份正文与完整性证据缺口保留，仍为 input_limited。[开发补充](research/adaptive-short/v1/equity-body-development-20261019.md)、[审计](research/adaptive-short/v1/equity-body-audit-20261019.md)、[机器合同](research/adaptive-short/v1/equity-body-contract-20261019.json)及[交接](research/adaptive-short/v1/equity-body-implementation-20261019.md)保留，不重复完整验收或放行四年研究。

2026-10-18 审阅验收：[有限窗口审阅验收](research/adaptive-short/v1/equity-coverage-review-acceptance-20261018.md)记录 1129 项完整工程通过、285 份身份核验、正式保存证据任务及独立复核。146 条索引可追溯，2 例已知条款、144 条正文未审；新增网络/PDF 为零，研究仍输入受限，具体补证清单已保存，无需重复完整测试。

2026-10-18 后续：[网络核查与采集恢复](research/adaptive-short/v1/equity-public-coverage-recovery-20261018.md)记录固定两股共 146 条索引取回及独立核验、完整沿革 11 次调用；[有限窗口证据审阅任务书](research/adaptive-short/v1/equity-coverage-review-development-20261018.md)明确下一阶段审阅、范围与认证接口。网络故障未复现，权益覆盖仍未知，不启动收益研究。

2026-10-18：[公开公告覆盖验收与停止记录](research/adaptive-short/v1/equity-public-coverage-acceptance-20261018.md)核验 1092 项完整测试和 278 份输入身份；正式窗口采集在首股第一页两次 transport 失败后停止，第二股未请求。研究 `input_limited`，不重复完整工程验收或启动四年 probe。

先读[编码规范](coding-standard.md)和[当前架构](architecture.md)，项目用法见[项目 README](../README.md)。

2026-10-15 后续：[公开公告开发补充](research/adaptive-short/v1/equity-public-coverage-development-20261015.md)、[审计](research/adaptive-short/v1/equity-public-coverage-audit-20261015.md)和[交接](research/adaptive-short/v1/equity-public-coverage-implementation-20261015.md)替代 anns_d 必需来源任务。公开来源门槛已通过，窗口采集与完整工程验收待执行，研究仍 input_limited。

2026-10-15 早先：[有限窗口权益来源核查](research/adaptive-short/v1/equity-coverage-feasibility-20261015.md)记录首次零行零列响应及当时停止决定。后续复测识别 HTTP 403，公开公告替代实现及最新验收见上述记录；旧原件保留。

| 目录 | 内容 | 阅读入口 |
| --- | --- | --- |
| platform/ | 数据层、数据集、模型合同与验收 | [平台文档](platform/README.md) |
| guides/ | 环境迁移与操作指南 | [使用指南](guides/README.md) |
| research/capital-growth/ | 收益驱动小账户V1合同、实现与人工运行交接；真实研究待运行 | [小账户收益研究](research/capital-growth/README.md) |
| research/surge/ | surge V2 与新精度政策研究 | [surge 研究](research/surge/README.md) |
| research/low-vol/ | 独立低波动中期选股 V1、冻结规则与手动运行 | [低波动研究](research/low-vol/README.md) |
| research/adaptive-short/ | V2 最新开发书、V1 实现与历史验收、全实验复盘 | [adaptive-short 研究](research/adaptive-short/README.md) |
| archive/ | 历史实验、拒绝结果与运行文字原件 | [实验知识索引](archive/README.md) |

当前新精度政策研究已完成 audit/build/study，study 保存产物验收通过，无合格候选；正式 study 只读复核已通过，freeze 已发布 no_candidate / insufficient_evidence，本轮停止，最终段未运行。状态和执行边界以[独立研究合同](research/surge/precision/surge-precision-research-contract-20261007.md)为准。

2026-10-13 [adaptive-short V1](research/adaptive-short/v1/README.md)最小 probe 已实现；[首轮交接](research/adaptive-short/v1/adaptive-short-v1-implementation-20261013.md)记录 960 项完整工程验收通过并核验、真实预检正常完成但权益覆盖不足，四年 probe 未启动。2026-10-14 [权益输入小样本验收](research/adaptive-short/v1/equity-input-acceptance-20261014.md)记录新版本 997 项完整工程验收、真实四股分红采集及接入预检均核验通过；四个旧事件全部匹配，研究仍为 `input_limited`，尚无新版收益结果。冻结规则见[开发补充](research/adaptive-short/v1/equity-input-development-20261014.md)与[审计说明](research/adaptive-short/v1/equity-input-audit-20261014.md)。

新增文档按主题进入对应目录，并更新该目录索引。顶层保留本导航、编码规范和当前架构；已停止实验说明当时的事实，不自动成为当前开发合同。本地研究产物和证据仍位于 outputs/，不随 Git 分发。

2026-10-14 后续：[权益结算验收](research/adaptive-short/v1/equity-settlement-acceptance-20261014.md)记录 1048 项完整验收和两个固定事件的保存来源加合成持仓诊断均通过；24 行账本守恒及日程一致，扣税缺证保留负债，四年 probe 仍未启动。冻结边界见[开发合同](research/adaptive-short/v1/equity-settlement-development-20261014.md)、[审计说明](research/adaptive-short/v1/equity-settlement-audit-20261014.md)及[机器合同](research/adaptive-short/v1/equity-settlement-contract-20261014.json)。
