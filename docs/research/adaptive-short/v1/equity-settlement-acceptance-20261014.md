# adaptive-short V1 权益结算小样本验收

日期：2026-10-14。按[开发合同](equity-settlement-development-20261014.md)、[机器合同](equity-settlement-contract-20261014.json)和[审计说明](equity-settlement-audit-20261014.md)完成完整工程验收及保存来源诊断。**链路验收通过，实际权益结算仍未确认，研究为 input_limited，四年 probe 未启动。** 本轮没有修改源码或冻结合同。

## 完整工程验收

用户报告位于 [20261014T1046491869811Z](../../../../outputs/verification/adaptive-short-equity-settlement-20261014/20261014T1046491869811Z/summary.json)。Ruff、格式检查、Mypy、完整 pytest 按顺序退出码均为 0；**1048 项通过，pytest 耗时 2631.12 秒（43 分 51 秒）**。

270 份源码、测试、脚本、配置及合同的运行前、运行后、summary 与当前工作区清单一致；四份日志的 SHA-256 和大小一致。[工程复核](../../../../outputs/verification/adaptive-short-equity-settlement-20261014/development/engineering-verified.json)已保存。本次不重复运行完整 pytest。

## 保存来源诊断与独立复核

独立 ID 为 adaptive-short-equity-settlement-20261014-v1。运行前冻结请求、来源、两份 PDF 原件、供应商包、197 份源码/脚本/配置身份；合同 SHA-256 为 dd986f79e3a4d6117526d87f6ab16bb870e78160aa3e27c4baa1b0dac698a6a7。来源、文件和转录条款校验通过，两例输入缺口均为空。使用已保存真实供应商及发行人来源，加合成单批次持仓；不是券商实际持仓或结算流水。

命令正常退出，完整发布到 [sample](../../../../outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/sample/manifest.json)，包含 10 个登记文件及 manifest。完整文件集、SHA-256、大小、冻结请求、当前源码及来源全部一致。清单 SHA-256 为 c878a19389681d30f43fef6b795b01598131af58ae98265dd6545d632aa5f6e1。

| 模拟案例（登记数量 1,000 股） | 毛现金 | 现金到账代理 | 已计算税负 | 已扣税款代理 | 新增股份 | 结算状态 |
| --- | --- | --- | --- | --- | --- | --- |
| 000625.SZ / 2019-07-26 | 18 元 | 18 元 | 3.60 元 | 0 | 0 | 扣税日期缺证，未结清 |
| 603078.SH / 2020-05-06 | 100 元 | 100 元 | 20 元 | 0 | 300 股 | 扣税日期缺证，未结清 |

独立核查直接从原始响应列与行读取实施记录、登记日、派息日、税前现金和送转比例，复算金额及股份；没有调用结算计算函数复算账本。逐行检查两例共 24 行 before_open / after_open / close 状态，核对登记数量、现金应收与到账守恒、股份应收/可卖/已卖守恒以及税负减已扣等于负债。

长安 7 月 26 日开盘现金到账代理为 0，收盘为 18 元；江化微 5 月 6 日开盘为 0，收盘为 100 元。江化微 5 月 6 日新增股份仍是应收，不可卖；5 月 7 日开盘新增 300 股按公告上市日程成为可卖代理。模拟最终股份已经出售，但欠税义务仍保留。两例 net_return=null、settlement_verified=false，未输出账户收益。

[独立复核记录](../../../../outputs/verification/adaptive-short-equity-settlement-20261014/development/saved-sample-verified.json)保存逐案例检查和来源身份；[一次性复核脚本](../../../../outputs/verification/adaptive-short-equity-settlement-20261014/development/verify_saved_sample.py)仅在 outputs，不改变业务源码。

## 资源与停止决定

累计最终监测耗时 **1.32 秒**、进程树峰值 RSS 约 **107.4 MiB**，目录约 **0.154 MiB**；预算未触限，供应商调用 **0 次**。sample/resources 为发布过程中快照，最终累计资源以 [.work/sample-resources.json](../../../../outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/.work/sample-resources.json)为准。工具启动墙钟约 9.8 秒，未把发布前快照当成最终耗时。

活动库与 WAL 在前后检查中的存在性、大小和修改时间一致；没有数据库写入。此处仅核对本地资产元数据，不冒充全库内容哈希核验。

停止决定为 execution_status=completed、diagnostic_status=completed、research_conclusion=input_limited；两例 unresolved、clear=0、实际已结清账户=0、can_start_probe=false、economics_evaluated=false。退出码 0 只表示完整报告发布，不能理解为策略通过或取得可交易收益。

## 已确认缺口与下一步

数据读取、来源校验及两例模拟权益计算已经可用，剩余问题是持仓窗口内全类型公司行为覆盖，以及登记/到账/扣税证据或适用于历史代理的明确负债政策。另有零碎股、其他持有期限和未查询股票/日期尚未覆盖；不能因两例完成就把未登记日期补成 clear。

[data-gaps](../../../../outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/sample/data-gaps.json)已给出下一阶段所需输入。下一阶段应先确定有限股票与日期窗口的覆盖证据来源、事件类型和可验证声明，再决定具体采集与接入范围；扣税日期缺证应继续保留负债，不能为了启动研究自动记为已扣或免税。本轮不自动追加采集、开发、税务泛化或四年研究。

本轮无需用户再运行验收或样本命令。旧 ID、原件与冻结合同保留；后续源码或合同改变，应使用新身份。

返回 [V1 索引](README.md)、[项目索引](../README.md)或[文档导航](../../../README.md)。
