# adaptive-short 研究

独立研究方向：高流动性主板股票短期相对回撤后的修复收益，以及市场转弱时的股票敞口管理。目标是成本后、相同风险预算下的增益；不承诺固定年化或每年盈利。

| 版本 | 当前状态 | 入口 |
| --- | --- | --- |
| V1（2026-10-13） | 960 项完整验收通过并核验；真实预检正常完成，权益证据不足，`input_limited`，四年 probe 未启动 | [V1 文档](v1/README.md) |

入口 `research adaptive-short probe --research-id <id>` 已实现，支持预检与身份匹配后的恢复。定向离线结果、固定 ID 与用户长任务命令见[首轮交接](v1/adaptive-short-v1-implementation-20261013.md)。只有取得继续证据才扩展连续账户；不训练模型、不买新数据、不搜索参数网格、不接入 `run`。

2026-10-14 小范围权益接入新增 `equity-sample --evidence-id <id>` 与 `probe --equity-input <manifest>`，见[开发补充](v1/equity-input-development-20261014.md)和[审计说明](v1/equity-input-audit-20261014.md)。997 项完整工程验收、真实四股样本及新 ID 接入预检已核验；四个旧事件全部匹配，仍因权益覆盖不足停止为 `input_limited`。数据缺口和下一阶段范围见[验收记录](v1/equity-input-acceptance-20261014.md)，四年 probe 未启动。

旧实验事实与停止决定继续保存在[实验知识索引](../../archive/README.md)，不因本项目放宽目标而改写。完整文档入口见[文档导航](../../README.md)。
