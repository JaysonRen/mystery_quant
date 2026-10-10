# surge_peer_v2：2026-10-05 真实研究验收

研究 ID：`surge-v2-20261003-095226-644c0491`。合同为 `research_contract_v1`，保留既定日期、规则、费用、种子和门槛。本文区分工程完整性、研究有效性和最终段消费状态。正式 study 复核于 2026-10-05 22:27 完成并通过；freeze 于同日 23:58 发布 no_candidate，decision_attribution=insufficient_evidence。本轮研究已按合同停止，工程复核通过，研究缺证，最终半年策略评价未运行，推荐保持 false。

## 完整进度

| 阶段 | 合同要求 | 工程与真实产物 | 验收状态 |
| --- | --- | --- | --- |
| V2-0 合同与审计文档 | 固定假设、日期、费用、24 组规则及停止条件 | 已交付；损坏文字及历史状态说明已修订 | 状态、历史记录与源码一致 |
| V2-1 输入审计 | 来源身份、日历、逐股覆盖及质量漏斗 | 10-03 10:44 完成；523 个登记文件 | 保存文件核验通过，覆盖为 gaps_recorded |
| V2-2 研究数据构建 | 时点隔离、特征与标签、含费执行及控制输入 | 10-03 18:31 完成；739 个登记文件；raw 上限 03-10 | 保存文件核验通过，保留数据缺口；账本与标签核验见 study 复核 |
| V2-3 规则研究 | 24 配方 × 9 段 × 2 成本 × 2 触价顺序 | 10-05 04:22 完成；864 个唯一账户任务 | 任务齐全，无合格规则 |
| V2-3 条件模型 | 仅在机制规则合格后训练 | 三机制均 skipped/no_qualified_rule | 符合条件触发合同 |
| V2-4 study 只读复核 | 核验来源、账本、标签时点、统计及选择 | 10-05 22:27 完成；真实来源、864 个账户及选择重算 | 退出码 0，verification_passed=true，findings=[] |
| V2-4 freeze | 唯一候选或正式 no_candidate | 10-05 23:58 完成；无冻结配方、无模型重拟合 | 退出码 0，no_candidate / insufficient_evidence，正式停止 |
| V2-5 最终半年回测 | 唯一冻结配方、127 日及四场景 | 接口与离线验收已交付，真实 final 未运行 | 当前无合法冻结配方，不进入最终段 |
| V2-6 最终复核 | 独立核验 final、统计及联合门槛 | 接口与离线验收已交付，真实 review/final 未运行 | 不适用于当前无候选运行 |
| 全量归因与文档 | 覆盖全部任务、保留旧证据、统一当前状态 | 独立报告覆盖 864 个账户、四场景与未知权益；文档损坏和过时状态已修订 | 已完成，保留旧部分快照 |

## 工程核验与研究结果

audit/build/study 共 14,227 个登记文件的大小与 SHA-256 已核验通过，父 manifest 引用匹配；study 保存的源码哈希与验收时源码一致。864 个账户键无重复，八年度及补充段各 96 个任务，两触价顺序各 432 个任务。

652 个 NAV 完整，212 个未知。22 个规则因 annual_nav_unknown 证据不足；h3-a1-b0-s0/s1 因 annual_gate_failed 被拒绝，其 25bp 八年收益中位数约 −2.17%、盈利年度 2/8、最大回撤约 10.36%。三个机制均无候选，模型不训练符合合同。

212 个未知账户对应 13 组去重股票/首次未知日期，全部已结合保存持仓与发布 build execution 核对因子变化。该结果不证明具体公司行为、股份或分红；很小的因子变化也可能需要供应商精度或修订证据。当前没有据此确认的工程错误。既定合同缺少结清这些权益的输入，执行器保持 corporate_action_unknown 属于保守处理，不能补零或删除未知账户。

八年度 10bp 先止损场景有 4,855 个已成熟交易出现记录，跨配方重复，不能当作独立样本。两成本 NAV 均完整的年度配对为 138 组，25bp−10bp 收益差中位数约 −0.81 个百分点；60 组买入集合不同，28 组高成本结果更高，因此差值不是纯手续费贡献。四场景、触价顺序及权益事件明细见全量报告。

正式 study 复核耗时 45,464.23 秒（约 12 小时 38 分钟），含发布前来源复查；通过工程核验不表示规则合格或研究通过。复核确认的选择仍为三个机制 no_candidate，research_verdict=pending、recommendation_ready=false。

freeze 耗时 5,429.41 秒（约 1 小时 30 分钟），完成真实来源和父链复验后原子发布。review/study 与 freeze 各两个登记文件的大小、SHA-256 和父 manifest 引用均已核验；归因报告 11 个登记文件及 study/build 父身份也通过核验。

## 检查记录与证据边界

2026-10-05 前一轮检查：ruff check、ruff format --check（271 个文件）、mypy src（169 个源文件）通过；计算/序列化 83 项及检查点/替换/恢复 17 项离线测试通过。该轮启动的全套 pytest 提前停止，不记为通过。

保存检查日志分别记录 10-03 和 10-04 的四项标准检查及全套 pytest 退出码为 0；这些是历史运行证据，不冒充本轮重新通过。本次实现没有修改业务源码、公共 API、模型权重或活动库，也不运行供应商回补、训练或账户重放。文档改动核对 UTF-8、相对链接与源码边界；本轮未新增业务源码，不重复触发全套 pytest。

正式来源与业务核验以 review/study/verification.json 为准，停止归因以 freeze/decision.json 为准。study/review/freeze 的 research_verdict 按现有接口保持 pending；freeze 的 decision_attribution 才是无候选停止归因，不能写成最终半年 verdict 已完成。

## 原件与后续边界

- [开发合同](surge-peer-v2-development.md)、[研究审计](surge-peer-v2-algorithm-audit.md)。
- [正式 study 复核](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/review/study/verification.json)、[复核日志](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/logs/review-study-9729a3ba885c48418ae87c04caf9d963.log)。
- [正式停止决策](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/freeze/decision.json)、[freeze 日志](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/logs/freeze-1bfb75c298b849b69ced3a064f31ce7d.log)。
- [study 选择](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/study/selection.json)。
- [全量归因报告](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/reports/full-attribution-20261005/report.md)、[未知权益明细](../../../../outputs/surge_peer_v2/surge-v2-20261003-095226-644c0491/reports/full-attribution-20261005/unknown_equity_events.csv)。

正式复核和无候选停止登记均已完成；本轮没有需要继续补跑的阶段。最终段不为补齐流程而运行，不调整参数或门槛。

若继续研究，依次完成：

1. 以 equity_event_registry.csv 的 13 组事件核对股票、日期、因子精度/修订及公司行为原始证据，先区分输入限制和工程错误。当前不据因子变化直接确认工程错误。
2. 只有确认工程错误才提出具体技术修订、影响文件和合成反例；新增输入或执行假设另立独立合同，冻结输入时点、费用、评价门槛及停止条件。
3. 新合同完成后才决定新的 audit/build/study 和复核范围；不改本研究原件，不沿用已拒绝规则的正面叙述，也不根据本轮失败调整门槛。

推荐保持 false；该后续研究尚未启动。

2026-10-06 更新：已启动独立权益输入诊断并准备用户执行的定点因子采集命令，尚未启动新的策略研究或修改原停止结果。进度、收益快照与证据分级见[权益后续诊断](surge-peer-v2-equity-followup-20261006.md)。
