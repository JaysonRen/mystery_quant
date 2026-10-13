# surge 微小因子政策独立研究合同（2026-10-07）

状态：合同冻结，编排及900项标准全套检查验收通过；真实audit于2026-10-07完成、2026-10-08保存产物验收通过，覆盖为gaps_recorded。真实build于2026-10-09完成并通过保存产物验收，真实study于2026-10-10完成并通过保存产物验收，无候选；正式study复核已通过，freeze于2026-10-12发布no_candidate / insufficient_evidence，本轮研究已停止、2026-10-13收尾验收通过，最终段未运行。研究ID：surge-precision-20261007-v1。机器合同：[research-contract.json](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/research-contract.json)。执行政策precision_noise_v1，规则依据[执行合同](surge-factor-precision-contract-20261007.md)。用户已授权新政策与其交易/统计连锁修改，真实长任务由用户执行、助手验收。

## 研究目的与证据边界

本轮固定问题：在原信号、配方、研究日期、成本与选择门槛全部保持时，统一处理微小因子精度噪声后，原规则仍否因收益或证据不足停止。不是利用已见结果搜索阈值；不承诺收益提高。历史已经观察，所有报告须披露post_hoc_execution_revision_on_observed_windows，不能称为独立未见样本验证或可交易结论。

旧surge-v2-20261003-095226-644c0491及audit/build/study/review/freeze原件保留，停止no_candidate/insufficient_evidence不改写。新政策使用新ID、全新父链和源码身份。活动库只读，不进行供应商采集、真实回补或数据库替换。

## 冻结研究参数

机器合同包含完整原研究参数和规格。历史开始2016-01-04，研究读取截止2026-03-10，审计截止2026-09-10；初始历史2016—2017，八年度2018—2025，研究补充2026-01-01—03-10。24配方、9段、10/25bp两成本、stop_first/target_first两触价顺序，共864个规则账户任务；随机种子20261001。资金、仓位、风险、费用、成熟日期、匹配统计、模型参数和所有门槛按机器合同逐项冻结，禁止因缺证或收益失败更改。

规则未合格则条件模型skipped；候选选择必须经只读study复核重算，再freeze正式发布唯一候选或no_candidate。no_candidate是本轮合法完成，不能为补齐流程运行final。若唯一候选合法冻结，最终段才可运行2026-03-11—09-10、127交易日、四场景，按原联合门槛复核；此前最终段未运行不代表本轮自动获准final。

## 新执行假设及输入身份

容差、固定信号锚点、真实事件优先、参考价要求、累计漂移及缺证保留均来自执行合同；盘后判断不反向过滤开盘意图。独立标签、共享账户、匹配控制及复核继承同一audit合同，政策版本进入恢复身份。

7个已知发行人事件按股票/除权日期精确登记，公告PDF原件SHA-256和URL冻结进机器合同，事件清单canonical JSON哈希也冻结。原件先按旧登记manifest逐文件核验，本次来源清单见[evidence-inputs.json](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/evidence-inputs.json)。清单覆盖已确认事件，不宣称全市场事件穷尽；新政策明确采用partial_known_events_assumption_not_absence_proof。不在清单内的微小变化按容差假设处理，不能写成已证明没有公司行为。超过容差、参考价调整或缺证均保留未知。

已知真实事件只作盘后义务/标签缺证判断，不作为历史开盘筛选公告输入；首次公开版本未核验事实仍披露。不计算分红税、新增股或到账。100个原发行人证据任务不因此自动解除未知；112个原微小变化任务也不保证全部恢复已知NAV，账户路径改变后还可能遇到新的缺证。

原raw因子、价格和特征不舍入或回写。机器合同仅在audit通过--execution-contract显式登记；后续build/study/review/freeze/final继承并验证audit/contract.json的登记哈希，不能中途换清单或容差。未知/非正/非有限因子保持未知。

## 手动作业与停止/恢复

先执行outputs/verification/surge-precision-workflow-20261007/run-checks.ps1，完成四阶段标准全套检查，由助手核验日志与运行前后源码身份。889项属于此前接口版源码，不能直接验收本次新增编排。

之后真实审计使用新ID及handoff/research-contract.json，真实构建继承该合同；各阶段独占新日志，退出码非0停止。audit/build/study仅在未完成且代码、合同、来源与已完成块身份一致时允许显式--resume；已完成目录不能覆盖，review/freeze不支持resume。长任务由用户执行，助手逐阶段核验再推进下游；真实命令放在同一handoff目录，不复用旧ID脚本。

研究期build/study不读取03-10之后的消费输入；audit可以核验全历史来源身份但不能让最终段价格进入特征或候选。工程核验失败保留发现项，停止冻结；收益失败或证据不足正常发布停止结果，推荐始终false。真实任务启动时冻结源码身份，代码再变更不得继续旧作业恢复。

## 验收产物

工程：参数/清单篡改和恢复冲突拒绝、临时数据完整阶段链、事件优先、账户/标签/控制/复核一致性、现有严格流程回归。真实：audit来源与覆盖漏斗、build登记文件与研究读取截止、study864任务与现金/NAV/标签/选择、只读review、freeze及完整归因。输入身份验证与业务验收分别记录。

长任务耗时以旧运行作参考：audit分钟至小时、build数小时、study约一天以上、study review可能十余小时，均可能因机器负载变化。未运行前不登记通过，不用合成测试替代真实供应商或活动库验收。当前没有新的收益结论。

## 2026-10-07全套验收及真实审计交接

本节记录当时交接；当前进度见下方2026-10-08验收。

900项pytest通过（48分52秒，覆盖率84%），四阶段退出码0；7份运行文件、240项输入身份匹配。交接机器合同、脚本及7组公告来源也通过核验。正式记录见[全套验收](../../../../outputs/verification/surge-precision-workflow-20261007/acceptance-20261007/report.md)。真实audit命令：& ./outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/run-stage.ps1 -Stage audit。首次不加Resume，完成后由助手验收再交接build。

## 2026-10-08真实audit验收及build交接

真实audit耗时3001秒，用户报告退出码0。523个登记文件、903个来源分块、129个月度检查点、19个audit源码文件、10份公告来源输入均匹配；合同与handoff一致，2598日观测日历及最终区间127日通过。当前库文件元数据匹配，本次未重新查询活动库消费内容；build将核对截至2026-03-10的研究消费来源。

输入缺口共6978条字段日期统计行，涉及涨跌停、停牌时段非键字段及少量daily_basic覆盖；日线与复权因子未报告缺口。按既定合同保留缺证推进。完整边界及进度见[真实audit验收](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/audit-acceptance-20261008/report.md)。build脚本只读预检通过，真实build未开始；首次执行& ./outputs/surge_peer_v2/surge-precision-20261007-v1/handoff/run-stage.ps1 -Stage build，预计数小时，不加Resume。新一轮尚无收益结论。

## 2026-10-09真实build验收及study交接

真实build耗时约6小时11分钟，739个登记文件、123个月、861个研究来源分块及20个源码文件均核验通过；audit父链、冻结合同、研究前缀摘要匹配，所有保存月度表日期及标签已知日期不超过2026-03-10。覆盖继续gaps_recorded。完整记录见[build验收](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/build-acceptance-20261009/report.md)。study预检通过，真实study未开始；首次执行handoff/run-stage.ps1 -Stage study，不加Resume，预计约一天。当前尚无新一轮账户收益结果。上节build交接记录为历史状态。

## 2026-10-10真实study验收及正式复核交接

真实study约15小时21分钟完成。12965个study登记文件、864个唯一规则任务及23个源码文件身份匹配；748个NAV已知、116个未知，20个配方年度NAV缺证、4个年度门槛失败，3机制模型按合同跳过。选择重算为no_candidate，研究与freeze仍pending，不能启动final。详细收益、任务比较及验收边界见[study保存产物验收](../../../../outputs/surge_peer_v2/surge-precision-20261007-v1/reports/study-acceptance-20261010/report.md)。下一项review --scope study，预计十余小时，使用该验收目录run-review.ps1；正式复核通过后才freeze发布停止结果。上述audit/build/study交接为当时历史状态。

## 2026-10-13正式停止结果验收

正式study复核于2026-10-10 21:38:49完成，verification_passed=true、findings=[]；freeze于2026-10-12 18:31:26发布no_candidate / insufficient_evidence，无冻结配方。本次文件、父链、合同、27个源码身份及保存选择重算核验通过。本轮收尾完成，收益没有通过证据，最终段不适用；机器产物research_verdict=pending保持原样，停止以freeze字段为准。完整进度、收益与剩余输入问题见[收尾验收](surge-precision-acceptance-20261013.md)。本合同以上各日期交接记录说明当时状态。
