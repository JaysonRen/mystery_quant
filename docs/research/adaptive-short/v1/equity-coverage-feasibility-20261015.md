# adaptive-short V1 有限窗口权益来源核查

日期：2026-10-15。按已确认方案，先检查来源，再决定是否开发覆盖接入。**真实请求返回零行、零列，全部必要字段缺失，来源可用性未确认；研究保持 input_limited，后续覆盖开发未启动。** 没有明确权限拒绝，不能断言缺权限或历史上没有公告。

后续更正：本文件上述结论是首次核查时的证据边界。进一步只读复测确认 anns_d 的三个请求均 HTTP 403、权限类别；SDK 吞掉 HTTP 错误导致首次只见空表。当前服务/凭据无法使用该接口，已取消其必需依赖。新的公开公告来源与开发见[替代任务书](equity-public-coverage-development-20261015.md)，旧原始包未改写。

## 冻结目标与预算

沿[权益结算验收](equity-settlement-acceptance-20261014.md)的缺口，固定两股，不根据响应替换样本。

| 股票 | 持仓覆盖目标 D1—D5 | 来源通过后的计划公告范围 | 实际查询 |
| --- | --- | --- | --- |
| 000625.SZ | 2019-07-24—2019-07-30 | 2019-01-01—2019-07-30，按月 | ann_date=20190720 |
| 603078.SH | 2020-04-29—2020-05-08 | 2020-01-01—2020-05-08，按月 | 未请求 |

首次请求固定为 anns_d，ts_code=000625.SZ，ann_date=20190720，fields=ann_date,ts_code,name,title,url,rec_time。未传分页、日期区间或其他试探参数。[官方接口说明](https://tushare.pro/document/2?doc_id=176)列出这些字段、单次最多 2,000 行及单独权限要求。必须取得合法必要字段并核对已有实施公告，才投入后续 12 个按月请求和接入开发。

累计上限为 900 秒、26 次供应商调用、RSS 2 GiB、产物 100 MiB；请求超时 30 秒，每个请求最多两次尝试，仅暂时性网络或限流错误允许重试。权限拒绝立即停止；成功返回的空表或缺字段不重复试探。本轮来源未通过门槛，不购买权限、不切换来源、不启动后续真实计算。

## 真实结果与原件

保留方案中 ID adaptive-short-equity-coverage-20261014-v1，实际执行日为 2026-10-15。

- 真实供应商调用 **1 次**，经现有 data.fetcher / data.provider_client，返回 DataFrame，未抛出供应商异常。
- 请求沿用配置中的自定义 API 服务，并非直连 Tushare 官方地址；本次结果不能据官方权限说明直接推断该服务的授权。服务身份已冻结，未切换地址或修改凭据。
- 原始响应 columns=[]、rows=[]，缺 ann_date、ts_code、name、title、url 全部五个必要字段，可选 rec_time 亦不存在。
- 查询观测记录成功返回零行；来源状态 fields_insufficient、权限状态 not_confirmed、已知公告匹配 null。零列空响应不能作为字段已验证的 empty_confirmed 覆盖证据。
- execution_status=completed、diagnostic_status=completed、research_conclusion=input_limited；can_start_coverage_development=false、can_start_probe=false、economics_evaluated=false，clear=0。

[冻结请求](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility/request.json)、[查询观测](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility/query-attempts.json)、[原始响应](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility/response.json)和[停止报告](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility/decision.json)已保存。完成目录有五个登记文件及 [manifest](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility/manifest.json)，清单 SHA-256 为 0b8c1fa9d8b0cc417e29f4dd7a3b0b1823a37f925a5da37ec411a8b9956cbbfe。

请求绑定 197 份代码/脚本/配置、核查脚本、两个旧包和发行人 PDF 身份。分红清单 SHA 为 2b87c7c909e057ba87c8291eb422d1da1c01be30a58eb2973ccd926915edcb43；结算清单 SHA 为 c878a19389681d30f43fef6b795b01598131af58ae98265dd6545d632aa5f6e1。旧合同和完成原件未改写。

## 审计与验收

真实请求前用临时 fake 客户端核对权限异常分类、脱敏及固定字段空响应，短检查通过，供应商调用 0 次；不冒充新功能完整验收。[独立保存证据复核](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/feasibility-verified.json)验证全部文件/哈希/大小、请求参数、197 份代码身份、旧来源包和发行人条款，直接从原始响应重算缺字段和停止条件，供应商调用 0 次。

首次核查与独立复核累计监测约 **5 秒**、峰值 RSS 约 **100.5 MiB**、监测产物峰值约 **68 KiB**，未触限。包内 resources 为发布前快照，最终累计值见 [.work/coverage-resources.json](../../../../outputs/adaptive_short_equity_coverage/adaptive-short-equity-coverage-20261014-v1/.work/coverage-resources.json)。工具启动、准备脚本及编辑文档不冒充受监测的数据作业耗时。

活动库/WAL 的存在性、大小及修改时间未变，没有进行全库内容哈希核验。本轮只新增 outputs 核查原件及更新文档，没有修改业务源码、依赖和测试。文档检查 UTF-8、链接及源码一致性；不重新运行完整 pytest。此前 1048 项验收只代表已验收的结算版本。

## 具体缺口和后续条件

来源侧需确认：当前配置的服务是否提供 anns_d 权限、是否交付该历史股票/日期、为何请求必要字段后返回零列空表。先取得合法字段响应并对照已有长安实施公告；没有明确错误类别，不能把权限或历史覆盖选作唯一归因。

来源恢复后，仍须逐股票、日期和事件类型核查现金分红、送转、配股、拆并股、合并/证券转换、退市及其他持仓义务。索引成功、空响应、标题匹配或因子不变均不能生成 clear。查询边界以前公告、窗口内生效的事项及待核正文保持缺口；税负、扣款和未付负债继续分开，不推定已扣税。

首次核查结束时 equity-coverage-sample、probe --equity-coverage、覆盖包读取及预检范围校验尚未实现；后续状态见[公开公告交接](equity-public-coverage-implementation-20261015.md)。原预检 bool(clear) 的范围不足问题已由新实现修正；真实 clear=0，四年 probe 未放行。不得手工补 clear 启动研究。

本轮按输入受限结束，无新的完整验收或长任务命令。下一阶段仅围绕已确认的字段和来源交付缺口；来源、源码或合同改变后使用新身份，不覆盖本次原件。

返回 [V1 索引](README.md)、[项目索引](../README.md)或[文档导航](../../../README.md)。
