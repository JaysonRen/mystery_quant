# adaptive-short V1 文档

本目录保存 V1 实现、冻结合同及历史验收。后续唯一最新规划见 [V2 开发书](../v2/adaptive-short-v2-development.md)：复权行情代理、公告链路删除及恢复代码已交付，完整 pytest 与真实动态研究待验收，见[V2 交付](../v2/implementation-20261022.md)。下述各时点的“下一步”和两小时永久停止等条件仅解释 V1，不再作为 V2 开发前提；旧运行终态和原件保持不变。

2026-10-21 内存接续验收：1261 项工程通过，310 份输入身份一致；38 月兼容通过，48/48 月已保存。新进程峰值约 826 MiB，来源内容复验完成 116/377 后时间触限；停止记录独立复核通过，累计约 119 分 7 秒。研究仍为 `budget_exceeded`，尚无完整经济结论；严格 probe 保持 `input_limited`。本任务不再恢复，无需重跑完整工程脚本。见[验收与下一步](mechanism-memory-acceptance-20261021.md)。

2026-10-19：[正文补证验收与可行性决定](equity-body-acceptance-20261019.md)：1179 项完整工程通过、292 份身份匹配，八份 PDF 与文本全部取得，目标条款审阅和保存产物复核完成。新增 9 次 HTTP、累计 20 次；旧包保持不变，八条审阅独立叠加，剩余 136 条及全类型完整性仍缺证，四年 probe 未启动。[开发](equity-body-development-20261019.md)及[交接](equity-body-implementation-20261019.md)保留，不重复完整验收。

2026-10-18 审阅验收：1129 项完整工程通过，285 份文件身份匹配；正式保存证据任务与独立复核通过。146 条索引全部可追溯，2 例已知条款、144 条正文未审，未生成全市场 clear；实际文件已被研究证据入口消费核验。研究仍 input_limited，没有启动四年 probe，见[验收及补证清单](equity-coverage-review-acceptance-20261018.md)。

2026-10-18 后续：[网络核查与窗口恢复](equity-public-coverage-recovery-20261018.md)已取回并核验长安 80 条、江化微 66 条索引，各 3 页，两份目标均匹配。原网络故障未复现；新 ID 绑定旧停止与诊断，累计 11 次调用，源码未改、完整验收继续有效。下一步按[有限窗口证据审阅任务书](equity-coverage-review-development-20261018.md)推进，仍为 input_limited，暂无策略收益结果。

2026-10-18：[公开公告覆盖验收与停止记录](equity-public-coverage-acceptance-20261018.md)：1092 项完整工程验收与 278 份输入身份通过核验。正式采集长安第一页连续两次网络传输失败，江化微未请求；保存停止产物及读取链路已核验，70 个已知事件、clear=0。仍为 input_limited，未启动新完整预检或四年 probe；下述旧交接状态保留历史语境。

2026-10-15 后续：取消当前凭据 HTTP 403 的 anns_d 必需依赖，巨潮两份目标公告已真实匹配。HTTP 校验、公开覆盖入口和 probe 文件读取已实现；完整工程验收与正式窗口采集待执行，当前仍 input_limited。见[新版交接](equity-public-coverage-implementation-20261015.md)。

日期：2026-10-13。最小 probe 已实现，修复版本完整工程验收 **960 项通过并核验**。新 ID `adaptive-short-20261013-v1-r2` 的真实预检正常完成，因权益覆盖证据不足停止为 `input_limited`，四年 probe 未启动。旧 ID 工程失败原件保留，尚无新版历史收益结果。实际验收与停止原因见[交接说明](adaptive-short-v1-implementation-20261013.md)。

2026-10-15 早先：[有限窗口权益来源核查](equity-coverage-feasibility-20261015.md)保存首次 anns_d 零行零列响应并停止当时开发。后续复测确认 HTTP 403，当前覆盖 CLI、接入参数和预检修正已由公开公告任务实现，完整验收待执行。

2026-10-14：权益输入本轮完整工程验收 **997 项通过并核验**；真实四股查询一次成功，共 236 行、67 个已知事件，四个旧事件全部匹配。合并后 70 个已知事件、clear=0；新 ID `adaptive-short-20261014-v1-e1` 接入预检正常完成，仍为 `input_limited`，四年 probe 未启动。实际证据与缺口见[权益小样本验收](equity-input-acceptance-20261014.md)。

2026-10-14 后续：权益结算完整工程验收 **1048 项通过并核验**；两例保存来源及合成持仓共 24 行账本复核通过，现金/股份守恒与日程一致。税款扣收缺证保留负债，实际 settlement_verified=false、clear=0、研究仍为 input_limited。见[结算小样本验收](equity-settlement-acceptance-20261014.md)。

| 文档 | 用途 |
| --- | --- |
| [内存接续验收与时间停止](mechanism-memory-acceptance-20261021.md) | 1261 项工程通过、38 月兼容、48 月保存、116/377 来源复验及下一步边界 |
| [正文补证验收与可行性决定](equity-body-acceptance-20261019.md) | 1179 项工程核验、八份正文与页码条款、20 次累计调用、136 份剩余正文和严格覆盖缺口 |
| [优先正文开发](equity-body-development-20261019.md) / [审计](equity-body-audit-20261019.md) / [机器合同](equity-body-contract-20261019.json) / [交接](equity-body-implementation-20261019.md) | 固定八份正文、来源/工具身份、累计预算和恢复、一次完整验收及真实任务顺序 |
| [网络核查与窗口恢复](equity-public-coverage-recovery-20261018.md) | 新 ID、146 条原页核验、11 次累计调用、全量待审队列和决策边界 |
| [有限窗口证据审阅任务书](equity-coverage-review-development-20261018.md) | 固定输入、条款与适用范围、生产认证接口、预算及停止条件 |
| [审阅审计](equity-coverage-review-audit-20261018.md) / [机器合同](equity-coverage-review-contract-20261018.json) / [交接与命令](equity-coverage-review-implementation-20261018.md) | 逐条状态、来源与条款核验、范围缺口、完整验收及正式作业顺序 |
| [有限窗口审阅验收](equity-coverage-review-acceptance-20261018.md) | 1129 项工程核验、146 条原页复核、两例条款与未付义务、144 条具体正文缺口 |
| [公开公告覆盖验收](equity-public-coverage-acceptance-20261018.md) | 1092 项工程核验、真实窗口网络失败停止、保存产物复核及明确缺口 |
| [公开公告开发补充](equity-public-coverage-development-20261015.md) | 替代 anns_d、HTTP 校验、固定公开来源、分页与预算、probe 证据边界 |
| [公开公告审计](equity-public-coverage-audit-20261015.md) | HTTP/分页/恢复反例、覆盖未知、真实门槛与保存原件独立核验 |
| [公开公告机器合同](equity-public-coverage-contract-20261015.json) | 固定两股窗口、页数、请求、费用负债与累计预算 |
| [公开公告交接](equity-public-coverage-implementation-20261015.md) | 当前实现及待验收、用户完整检查脚本和协作者短任务 |
| [有限窗口权益来源核查](equity-coverage-feasibility-20261015.md) | 一次真实 anns_d 请求、零行零列缺字段、来源门槛停止及后续数据缺口 |
| [全面复盘](retrospective-20261013.md) | 旧实验事实、证据层级、成本复算、目标与失败原因 |
| [开发合同](adaptive-short-v1-development.md) | 唯一机制、公式、信号与执行时点、风险、费用、接口和资源预算 |
| [审计合同](adaptive-short-v1-audit.md) | 独立审计、离线反例、日期块区间、缺证处理和决策模板 |
| [开发交付与作业交接](adaptive-short-v1-implementation-20261013.md) | 实现边界、定向验收、冻结 ID、完整检查及四年任务命令 |
| [权益输入开发补充](equity-input-development-20261014.md) | 固定四股、请求/字段、预算、文件证据、probe 接入与新作业交接 |
| [权益输入审计说明](equity-input-audit-20261014.md) | 原始复算、覆盖未知、匹配/冲突、离线反例与真实报告模板 |
| [权益输入小样本验收](equity-input-acceptance-20261014.md) | 997 项工程验收、真实四股记录、清单与接入预检复核、已确认缺口 |
| [权益结算开发合同](equity-settlement-development-20261014.md) | 固定两例、登记资格、应收/到账代理、上市、税负和覆盖边界 |
| [权益结算审计](equity-settlement-audit-20261014.md) | 现金/股份守恒、未知与恢复反例、来源层级和验收方法 |
| [权益结算机器合同](equity-settlement-contract-20261014.json) | 唯一参数、公告 SHA、固定模拟日程及累计预算 |
| [权益结算交接](equity-settlement-implementation-20261014.md) | 新入口实现、完整工程验收命令与保存来源样本交接 |
| [权益结算验收](equity-settlement-acceptance-20261014.md) | 1048 项工程验收、保存来源核验、24 行账本复核及剩余缺口 |

核对 V1 历史时先读复盘，再按当时开发合同与审计合同解释实现及研究原件。独立事件诊断不能替代连续账户风险评价；旧配方的经济、输入和预算停止事实不改写。

V1 当时最小真实验证固定四年、一个配方及固定对照，预算 2 小时；这是历史运行约束，不是 V2 的时间硬门槛。后续开发、检查与运行安排以 V2 开发书为准。

返回[项目索引](../README.md)或[文档导航](../../../README.md)。历史失败结论见[实验知识索引](../../../archive/README.md)。
