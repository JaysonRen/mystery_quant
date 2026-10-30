# adaptive-short V1 公开公告覆盖开发补充

日期：2026-10-15。替代 anns_d 必需来源方案；原合同与失败原件保留。本轮不购买权限、不修改活动库、不训练模型或启动四年研究。配套[审计说明](equity-public-coverage-audit-20261015.md)、[机器合同](equity-public-coverage-contract-20261015.json)及[交接](equity-public-coverage-implementation-20261015.md)。

## 来源与目标

只读复测中，anns_d 三种查询均 HTTP 403、应用码 -1、权限错误；dividend 对照 HTTP 200、83 行、6 个请求字段。当前凭据无法访问 anns_d，并非证明服务商永远不提供。SDK 把 HTTP 错误吞成空表，provider_client 现按实例校验状态及响应，不修改 SDK 全局对象。原四次只读复测只保留会话工具输出，没有伪造此前已保存的 HTTP 原件。

401/403 归权限、429 归限流、408/5xx 归暂时网络/服务错误，其他 HTTP 错误归无效请求；畸形 JSON、应用错误和非法表结构均不得当成合法空响应。只有 code=0、合法非空字段清单和合法行结构能产生空数据观测。错误脱敏，不输出凭据或原始错误正文；沿当前安装 SDK 已核对的请求协议、地址、ts_type_name 和超时。

替代来源为[巨潮公开公告](https://www.cninfo.com.cn/)。已通过数据层匹配长安 1206465137 与江化微 1207620809，真实请求共 2 次，保存来源在 outputs/adaptive_short_equity_public_coverage/adaptive-short-equity-public-coverage-20261015-v1/source-check。这是已知来源门槛核查，正式历史窗口采集仍须完整工程验收。

## 固定采集与证据口径

| 股票 | 公告列表查询范围 | 持仓窗口 D1—D5 | 固定发行人标识 |
| --- | --- | --- | --- |
| 000625.SZ | 2019-01-01—2019-07-30 | 2019-07-24—2019-07-30 | gssz0000625 |
| 603078.SH | 2020-01-01—2020-05-08 | 2020-04-29—2020-05-08 | 9900030584 |

公开索引全列表查询，每页 30 条、每股最多 6 页，searchkey/category 均为空，不以关键词过滤采集。固定代码和发行人标识取自旧保存索引并绑定真实来源核查。数据层登记独立 TableSchema，不加入八张 raw 清单；HTTP 请求经 data.fetcher/provider_client，不使用 Tushare 密钥，不连接 DuckDB。

原响应、分页总数、hasMore、缺字段、无效日期、重复和冲突分别保留。取全索引仅为本次索引完成；来源总数变化、缺页、重复、冲突、达到页上限均披露。午夜公告时间仅作北京时间日期，不解释为首次发布时间。标题不是条款；优先复用已登记 PDF，其他正文需要列入缺口，不增加自动 PDF 解析。

覆盖按股票/持仓日期/现金分红、送转、配股、拆并股、合并或证券转换、退市及其他义务登记。查询边界以前公告、窗口内生效的事项未知。所有类型尚未证明 absence，clear 恒为空，不用因子不变、空响应或完整索引推定无权益义务。既有分红金额及上市条款继续由已验收包解释，税负/实际扣款/未付负债分开。

## 接口、预算与身份

```powershell
uv run --no-sync mystery-quant research adaptive-short equity-coverage-sample --coverage-id adaptive-short-equity-public-coverage-20261015-v1 --equity-input outputs/adaptive_short_equity/adaptive-short-equity-20261014-v1/sample/manifest.json --settlement-input outputs/adaptive_short_equity_settlement/adaptive-short-equity-settlement-20261014-v1/sample/manifest.json --no-progress
```

支持 --resume、--log-file、--progress/--no-progress，无股票/日期/搜索参数。log-file 只能在该 ID 的 logs 下。CLI 装配，research 编排，数据层抓取/读取/语义审计；特征、候选和开盘筛选不消费事后公告。

累计 900 秒、26 次 HTTP 调用、2 GiB RSS、100 MiB 产物，30 秒请求超时，每页最多两次尝试，仅 transport/rate_limit 重试；拒绝访问即停止。已知来源的 2 次请求计入同一预算，已完成四次服务商只读复测另列，不计入公开来源预算。来源门槛代码与正式采集代码分别冻结，正式阶段校验前阶段包但不要求旧代码等于新代码；共同 .work/coverage-resources.json 累计，不重新计时。

产物在 outputs/adaptive_short_equity_public_coverage/<id>/sample：合同/request、原始 pages、checkpoint、查询观测、索引、覆盖矩阵、缺口、decision/resources 和完整 manifest，.work/sample 原子发布。分页字段不合法的公开响应另存 unclassified-pages，不作为已读取完整页。terms-comparison 保存旧 PDF/供应商条款及目标索引匹配；unresolved-obligations 保留模拟税负和待扣负债，不确认实际结清。完成及触限 ID 拒绝覆盖；恢复校验源码/合同/文档/来源、页哈希和累计请求，调用额度先落盘，未登记原页保留并复用，不再次挑选响应。完整停止报告退出 0，身份冲突 2、工程失败 1、人工中断 130。

probe 新增 --equity-coverage <manifest>，读取完整包并重算覆盖语义、绑定身份。生产预检不再用 bool(clear) 放行；当前文件入口无全市场全类型 clearance 生产能力，局部包始终保持输入受限。完整显式合成证据仅可由离线接口注入测试，局部 clear 不足。未来真实合法 clearance 接入另立合同，不假称本轮已实现。

## 停止与交付

预期完整采集也可 input_limited，工程链路与策略价值分开。本轮交付代码、短检查和一次完整验收脚本，用户完成后由协作者核验再采集正式窗口。不自动换源、扩大窗口、补库、提交或推送。下一阶段只处理报告确认的正文和覆盖缺口；四年 probe 未启动，经济价值尚未评价。
