# adaptive-short V1 公开窗口采集恢复与下一步

日期：2026-10-18。本记录接续[首次停止验收](equity-public-coverage-acceptance-20261018.md)，依据用户“继续推进项目开发”的授权完成网络诊断、新身份取数及独立复核。旧停止原件、源码、冻结合同和数据库均未改写。

## 本轮实际推进

当前未检测到 urllib 代理配置，固定公开来源的 DNS 可解析。通过现有 data.provider_client，对同一长安窗口第一页只做一次诊断请求，30 秒超时；1.16 秒取得合法响应，30 条记录、声明总数 80、有后续页。原网络故障没有复现，不能将其归因为代理问题，也没有修改全局代理、证书或绕过访问限制。诊断 ID 为 `adaptive-short-equity-network-20261018-v1`，绑定旧停止清单，见[诊断包](../../../../outputs/adaptive_short_equity_network/adaptive-short-equity-network-20261018-v1/manifest.json)。

随后使用新 ID `adaptive-short-equity-public-coverage-20261018-v2`，继续原定两股、日期、每页 30 条、每股最多六页的全列表查询；没有增加品种、年份、关键词过滤或供应商。复用已有来源核查原件的字节副本，未伪称重复采集。新阶段的[沿革合同](../../../../outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261018-v2/handoff/lineage-contract.json)绑定旧停止包、诊断包、源码、执行脚本、已消耗预算和请求次数。

| 股票 | 固定公告窗口 | 取得页数 | 记录数 | 本次索引读取 | 已知实施公告 |
| --- | --- | ---: | ---: | --- | --- |
| 000625.SZ | 2019-01-01—2019-07-30 | 3 | 80 | 页码连续、总数一致、末页结束 | 1206465137 匹配 |
| 603078.SH | 2020-01-01—2020-05-08 | 3 | 66 | 页码连续、总数一致、末页结束 | 1207620809 匹配 |
| 合计 | 原范围 | 6 | 146 | 未发现重复、冲突或行字段缺口 | 两份均匹配 |

六次新窗口请求均一次成功，没有重试。整个沿革累计 **11 次 HTTP 调用**：来源门槛 2、旧失败 2、本次网络诊断 1、新窗口 6。沿用原总上限 26 次、900 秒、2 GiB RSS 和 100 MiB 产物；核验期间累计约 36 秒、峰值 RSS 约 116.3 MiB，未触限。旧资源余额被传入新阶段，外层沿革预算扣除了此前目录占用，未通过换 ID 重置用量。

新阶段原生 decision 中 `http_calls=8` 只计来源门槛 2 加新窗口 6；全沿革应读[累计结果](../../../../outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261018-v2/handoff/lineage-result.json)的 11，不能把 8 解释成全部历史调用。报告原件没有为此改写。

## 独立核验与真实边界

[正式包](../../../../outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261018-v2/sample/manifest.json)登记 16 份文件，清单 SHA-256 为 `10ea3e42b5c27808cc661f03a716053c408aa8039f0e5d64a9d8cca8e4b5e593`。独立逐文件复核哈希、大小和精确文件集，并从六份原始页复算页数、行数、总数、代码/发行人、公告日期、唯一 ID、目标公告和派生索引；146 行逐项一致。源码及三份原冻结合同仍与完整工程验收一致，没有改动产品代码，1092 项验收继续适用，无须再运行完整 pytest。

数据层读取与研究证据装配核验通过，合并后仍为 70 个已知事件、clear=0。两股的七类公司行为仍未获得完整性证明；索引读取完成不能替代正文审阅、查询边界以前事项、登记资格、到账和扣税证据。新阶段正常停止为 `input_limited`，原因 `public_index_not_full_type_coverage`，不再是网络传输失败。见[独立核验](../../../../outputs/verification/adaptive-short-public-coverage-20261018-v2/development/saved-window-verified.json)。未运行完整输入预检、四年 probe 或策略收益计算。

另外已生成包含全部 146 条的[待审队列](../../../../outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261018-v2/review/manifest.json)：2 条已有部分实施条款、8 条标题提示优先审阅、136 条尚未分类。标题只改变审阅顺序，全部记录均保留，不能据此排除权益事项或授予 clear。没有额外 PDF 下载、自动 PDF 解析或第三方调用。

## 下一步及用户决策边界

下一步按[有限窗口审阅与接入任务书](equity-coverage-review-development-20261018.md)推进：核对全量待审记录、复用已有正文、登记有效日期和范围；先完成两个窗口的证据表达与未知处理，再决定是否具备扩大研究输入的条件。

当前无须用户选择收益参数或重复验收。固定来源的免费小样本核查、离线实现和不超过 30 分钟的作业可由协作者继续执行。若需要付费权限/数据、扩大到全市场或改变严格权益标准，才提交具体成本、范围或口径方案供用户决定；预计超过 30 分钟的作业交付命令由用户运行。不会把网络恢复等同于已经允许四年回测。

返回 [V1 索引](README.md)、[项目索引](../README.md)或[文档导航](../../../README.md)。
