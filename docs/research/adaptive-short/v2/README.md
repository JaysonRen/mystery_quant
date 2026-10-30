# adaptive-short V2 文档

更新：2026-10-22。第一、二批已验收，1016 项 pytest 通过，真实 48 月动态研究完成；见[代码交付与运行验收](implementation-20261022.md)。

唯一最新开发书为[复权代理研究与简化验收](adaptive-short-v2-development.md)，统一目标、规则、接口、删除清单、验收和后续开发顺序。采用复权行情代理，已删除公告权益链路；保留现有选股、仓位及动态退出规则。

48 月固定期限复核及原动态退出研究均为 `not_supported`。当前版本研究结束，第三批连续模拟组合不启动；保留代码与原件，后续研究另立独立假设。

2026-10-22 [亏损归因与下一策略假设建议](../../../../outputs/adaptive_short_v2/adaptive-short-v2-attribution-20261022/report.md)已完成：动态退出在 996 笔严格配对事件中改善约 1.07 个百分点，配对动态均值仍负；全部动态样本中的亏损跨年份和市场状态。现有证据不足以推荐明确的新改动，建议换方向。该报告是探索性复盘，不改变软件验收与 V2 结束结论；[机器汇总](../../../../outputs/adaptive_short_v2/adaptive-short-v2-attribution-20261022/summary.json)及[复现脚本](../../../../outputs/adaptive_short_v2/adaptive-short-v2-attribution-20261022/analyze.py)随报告保存。

[V1 文档](../v1/README.md)保留历史合同和验收事实，其公告补证、全量重复复验、永久预算停止等要求不再作为 V2 的前置条件。旧任务终态不改写，旧产物不自动升级为 V2 通过。

返回[研究索引](../README.md)或[文档导航](../../../README.md)。
