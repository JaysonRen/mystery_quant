# surge 精度政策研究：最终收尾验收（2026-10-13）

本轮 `surge-precision-20261007-v1` 已完成真实 audit、build、study、正式 study 只读复核和 freeze。**停止结果为 `no_candidate / insufficient_evidence`，没有策略通过证据，推荐仍为 false。** 最终半年与最终复核未运行，因没有合法冻结候选而不适用。

本合同属于已见历史区间上的事后执行假设修订，不能解释为独立未见样本验证。原研究 `surge-v2-20261003-095226-644c0491` 的合同、原件和停止结果不改写。

## 完整验收进度

| 阶段 | 真实运行与验收证据 | 当前结论 |
| --- | --- | --- |
| 合同及工程接口 | 独立合同已冻结；900 项标准全套检查已验收 | 工程完成，研究参数未放宽 |
| audit | 2026-10-07 完成；523 个登记文件验收匹配 | 输入审计通过；覆盖仍为 gaps_recorded |
| build | 2026-10-09 完成；739 个文件、123 个月、861 个研究来源分块匹配 | 构建完成；研究读取截止 2026-03-10 |
| study | 2026-10-10 完成；12965 个文件、864 个唯一规则账户任务匹配 | 748 个 NAV 已知、116 个未知；无候选 |
| 条件模型 | 三个机制均 skipped/no_qualified_rule | 符合合同，未触发训练 |
| study 正式只读复核 | 2026-10-10 21:38:49 完成，耗时约 11 小时 58 分钟；verification_passed=true，findings=[] | 来源、账本、标签、控制统计及选择复核通过 |
| freeze | 2026-10-12 18:31:26 完成，耗时约 1 小时 31 分钟 | 正式发布 no_candidate，归因为 insufficient_evidence |
| final 及最终复核 | 未运行，没有 frozen_recipe.json 或冻结配方 SHA | 本轮停止，不补跑最终段 |
| 归因与文档收尾 | 864 个任务新旧比较、年度/成本/触价顺序覆盖及 116 个未知账户归因已有保存记录；本次统一当前状态 | 本轮研究收尾验收完成，剩余输入问题另立工作项 |

本次对正式 review 与 freeze 各 2 个登记文件核对大小与 SHA-256，核验 audit/build/study/review 父 manifest 引用、合同身份、27 个 freeze 源码文件，并从保存汇总重新核验选择与停止归因。没有重新读取活动库内容或再次计算全套账户；audit/build/study 的逐文件完整性采用此前验收与本次匹配的父 manifest 身份。真实 review 与 freeze 已按其工作流核对消费来源。

## 收益结论

24 个配方中，20 个因 `annual_nav_unknown` 缺少足够证据，4 个因 `annual_gate_failed` 被拒绝；没有任何机制规则通过，因此模型按合同跳过。

下表是 stop_first 下年度 NAV 完整的配方。收益中位数取 2018—2025 八个独立年度账户；每年重置初始资金，不是连续复利或 CAGR。最大年度回撤取相关八年度、两成本账户中的最大值。未知账户不形成已知盈亏结论。

| 配方 | 10bp 年度收益中位数 | 25bp 年度收益中位数 | 25bp 盈利年度 | 最大年度回撤 |
| --- | ---: | ---: | ---: | ---: |
| h1-a1-b0-s0 | −9.43% | −9.56% | 0/8 | 11.69% |
| h1-a1-b0-s1 | −9.69% | −9.74% | 0/8 | 12.07% |
| h3-a1-b0-s0/s1 | −0.98% | −2.17% | 2/8 | 10.36% |

新轮 96 个原未知账户变为已知，没有旧已知账户变为未知。两轮包含精度政策、真实事件优先及标签一致性修订，因此这不是只改变一个容差参数的因果对照。工程扩大了可核验范围，但没有带来策略盈利证据。

## 剩余证据与停止语义

116 个未知账户中，100 个的首次 NAV 未知日与冻结登记的 7 个发行人事件匹配；另 16 个涉及 `002409.SZ / 2021-05-28` 和 `002268.SZ / 2021-07-16`，各 8 个任务，成因未正式判定。已知事件日期匹配不是现金、税费或股份结算完成的证据；原政策没有实现权益结算，未知状态仍保留。

机器产物保留 `research_verdict=pending`，这是现有 review/freeze 接口的原始字段，不能据此把本轮解释为等待继续回测。**停止决策以 `freeze_status=no_candidate`、`decision_attribution=insufficient_evidence` 和空冻结配方为准。** 不改写原件来补齐状态字符串，`recommendation_ready=false` 始终保留。

后续先把剩余 16 个账户所涉事件的因子、参考价、公司行为与公开证据纳入独立输入核查工作项；真实权益资格及结算若需实现，另行冻结执行合同和合成反例。新增来源、执行假设或策略假设都须独立合同，不能用调整收益、回撤、样本门槛促成候选。

策略研究方向应优先形成新的独立假设，再冻结输入、时点、费用、评价及停止标准。本轮结果不支持直接进入 final，也不支持以这些失败年度反复调参后声称策略通过。

## 原件与验收记录

- [机器停止决策](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/freeze/decision.json)
- [正式 study 复核](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/review/study/verification.json)
- [本次 freeze 验收记录](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/freeze-acceptance-20261013/verification.json)
- [study 验收、收益及完整任务比较](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/study-acceptance-20261010/report.md)
- [116 个未知账户的首次事件归因](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/closure-readiness-20261010/report.md)
- [独立研究合同及历史交接](surge-precision-research-contract-20261007.md)

outputs 中的研究原件是本地资产，不随 Git 分发。本次只新增验收记录与修正文档状态，不修改源码、数据库、执行参数或研究原件。
