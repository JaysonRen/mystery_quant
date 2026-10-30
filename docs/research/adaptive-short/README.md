# adaptive-short 研究

本研究最后版本开发书为 [V2](v2/adaptive-short-v2-development.md)，保存结果复核、公告删除与动态代理已验收；1016 项 pytest 通过，真实 48 月动态结果不支持继续，此版本研究结束。结果见[代码交付与验收](v2/implementation-20261022.md)。下一独立假设进入[低波动中期选股 V1](../low-vol/v1/development.md)，不改变 V2 结论。下方 V1 记录只解释历史，旧终态不改写。

2026-10-21 内存接续验收：1261 项工程通过，310 份输入身份一致；38 月兼容通过，48/48 月已保存。新进程峰值约 826 MiB，来源内容复验完成 116/377 后时间触限；停止记录独立复核通过，累计约 119 分 7 秒。研究仍为 `budget_exceeded`，尚无完整经济结论；严格 probe 保持 `input_limited`。本任务不再恢复，无需重跑完整工程脚本。见[验收与下一步](v1/mechanism-memory-acceptance-20261021.md)。

2026-10-19：[优先正文补证验收](v1/equity-body-acceptance-20261019.md)完成 1179 项完整检查和 292 份身份核验，取得八份 PDF/文本并审阅目标条款，累计 20 次 HTTP。保存产物复核通过；剩余 136 份正文及严格覆盖证据不足，仍为 input_limited，四年研究未启动。[开发](v1/equity-body-development-20261019.md)与[交接](v1/equity-body-implementation-20261019.md)保留，无需重复完整检查。

2026-10-18 审阅验收：1129 项完整工程通过，285 份文件身份匹配；正式保存证据任务及独立复核已完成。146 条索引可追溯，2 例已知条款与 144 条正文缺口分别保存，仍为 input_limited；结果与具体补证清单见[验收记录](v1/equity-coverage-review-acceptance-20261018.md)，四年 probe 未启动。

2026-10-18 后续：[网络核查与窗口恢复](v1/equity-public-coverage-recovery-20261018.md)已核验两股 146 条索引，累计沿革 11 次调用，原失败包保留。当时进入[有限窗口证据审阅与接入](v1/equity-coverage-review-development-20261018.md)，全类型覆盖及生产认证仍未完成，四年 probe 未启动。

2026-10-18：[公开公告覆盖验收](v1/equity-public-coverage-acceptance-20261018.md)核验 1092 项完整测试与 278 份输入。正式采集长安第一页两次 transport 失败后停止，江化微未请求；产物读取已核验，仍为 input_limited。此前交接中的待执行状态以本次停止记录补充，不重复完整验收。

2026-10-15 后续：[公开公告覆盖交接](v1/equity-public-coverage-implementation-20261015.md)已实现 HTTP 错误识别修复、公开索引文件采集和 probe 读取。取消 anns_d 必需依赖，巨潮两份目标公告来源核查通过；完整工程验收及正式窗口采集待执行，四年 probe 未启动。

独立研究方向：高流动性主板股票短期相对回撤后的修复收益，以及市场转弱时的股票敞口管理。目标是成本后、相同风险预算下的增益；不承诺固定年化或每年盈利。

2026-10-15 早先的[有限窗口权益来源核查](v1/equity-coverage-feasibility-20261015.md)已保存首次真实请求和独立复核，当时因来源未确认而停止。后续 HTTP 403 复测及公开公告替代任务见上述交接，旧原件保留。

| 版本 | 当前状态 | 入口 |
| --- | --- | --- |
| V2（2026-10-21） | 保存结果复核完成；公告删除、动态代理和恢复代码交付，完整与真实研究验收待运行 | [V2 开发书](v2/adaptive-short-v2-development.md) |
| V1（2026-10-13） | 最新工程 1261 项通过；八份正文已审阅，严格 probe 仍 `input_limited`；独立机制诊断保存 48 月，来源复验未齐，`budget_exceeded` | [V1 文档](v1/README.md) |

入口 `research adaptive-short probe --research-id <id>` 已实现，支持预检与身份匹配后的恢复。当前结果与用户长任务命令见[V2 交付](v2/implementation-20261022.md)。只有取得继续证据才扩展连续账户；不训练模型、不买新数据、不搜索参数网格、不接入 `run`。

2026-10-14 小范围权益接入新增 `equity-sample --evidence-id <id>` 与 `probe --equity-input <manifest>`，见[开发补充](v1/equity-input-development-20261014.md)和[审计说明](v1/equity-input-audit-20261014.md)。997 项完整工程验收、真实四股样本及新 ID 接入预检已核验；四个旧事件全部匹配，仍因权益覆盖不足停止为 `input_limited`。数据缺口和下一阶段范围见[验收记录](v1/equity-input-acceptance-20261014.md)，四年 probe 未启动。

本日后续权益结算独立诊断已完成：1048 项完整验收通过并核验，两例保存真实来源加合成持仓共 24 行账本核验通过；税款扣收缺证保留负债，实际已结清账户和 clear 均为 0。见[结算小样本验收](v1/equity-settlement-acceptance-20261014.md)，四年 probe 仍未启动。

旧实验事实与停止决定继续保存在[实验知识索引](../../archive/README.md)，不因本项目放宽目标而改写。完整文档入口见[文档导航](../../README.md)。
