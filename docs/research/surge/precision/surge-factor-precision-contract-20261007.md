# surge 因子微小变化执行合同（2026-10-07）

状态：用户已确认，执行规则冻结；precision_noise_v1。本合同授权离线工程实现，不是已运行的新策略研究。旧研究surge-v2-20261003-095226-644c0491及其no_candidate/insufficient_evidence、原收益保留。微小因子变化按研究精度噪声假设处理，不要求用户逐例取得供应商解释，不声称成因已由供应商证明。

## 固定执行规则

使用Decimal、ROUND_HALF_UP。只有正数有限因子、绝对差≤0.0005、相对差≤0.0005（5bp）、保留三位小数相同三项同时满足，且没有已登记真实公司行为、相邻市场日参考价未调整，才忽略差异并记assumed_precision_noise。精确相等记unchanged，其他缺证或变化记unknown。阈值不得按收益调整。

参考价比较使用当前pre_close_cents与紧邻前一市场日原close_cents，缺行、跨停牌/覆盖间隙或缺价格均为unknown，不能把有缺口的最近一条当成昨天。参考价为已有整数分代理，不宣称证明不存在小额公司行为。真实已登记分红/转增等事件优先，即使因子完全相等也保留权益未知；未完成独立事件登记时corporate_action_status=unknown，不能默认放行。事件清单明确为空只表示在该调用提供的清单中没有已知事件，是新研究假设，不是事件不存在证明。

容差基准固定为冻结信号因子，忽略后不逐日移动基准。任何首次缺证或超过阈值导致权益未知后，持仓与标签观察窗口不能因因子后来恢复而重新变成已知。不存在已完成权益结算后重置基准的分支；完整权益结算仍未实现。

买入意图、开盘决策和日线证据分离。事件清单和参考价比较只注入日线事件；不能用当日收盘因子或后一日恢复反向取消已冻结的开盘买入。开盘卖出后日线发现真实/未知权益，保留成交、现金及未解义务。数值噪声分支只避免未知触发，不推算现金、分红、新股或税负。

## 接口与身份

strategies.surge_v2_factor_policy提供统一assess_factor_evidence和窗口判断。run_surge_v2_account及replay_surge_v2_event显式factor_policy参数默认为strict_factor_v1；匹配控制继承策略交易的政策并拒绝混用，标签继承账户政策，复核检查政策及固定锚点。

日线事件增加corporate_action_status与reference_price_status，默认缺证。execution_sessions可显式传入known_corporate_events，按原保存execution字段计算相邻日参考价，不改raw或特征原值。账户保存factor_policy；持仓、成交终态及历史保留factor_anchor、last_factor、factor_evidence_status。政策进入账户身份，恢复拒绝切换政策或丢失锚点，标签复算核对锚点与冻结意图一致。

当前V2真实研究CLI及编排仍采用严格默认，本轮只交付显式新政策的执行接口及离线一致性。源码身份已变化，现有旧ID不得resume、重新review/freeze；新政策正式研究须新合同、新ID和合法父链。新研究还须记录事件清单哈希、适用区间和缺证处理，不能在全局入口偷偷替换旧合同。

## 合成验收与长任务

新增35项反例覆盖6组真实数值模式、绝对/相对/三位舍入边界、缺因子、真实事件、累计漂移、恢复、锚点篡改、开盘买卖事实、控制政策混用、跨分片参考价与缺日，以及两成本×两触价顺序下账户/独立事件/控制/只读复核一致性。原执行与标签测试同时回归；标准Ruff、format、mypy、pytest按顺序执行。

长任务由用户运行：outputs/verification/surge-factor-precision-20261007/run-checks.ps1。每次创建独占目录，登记源码、测试、配置、本合同及脚本身份，前后身份不同或任何阶段非0即失败。全套完成后助手核对日志和哈希。本合同初次发布时全套尚未完成，854项是上一源码身份历史验收。2026-10-07已完成正式验收：889项pytest通过，46分56秒、覆盖率84%，四阶段退出码0；7份运行文件及236项输入身份匹配。见[全套验收](../../../../outputs/verification/surge-factor-precision-20261007/acceptance-20261007/report.md)。

工程全套验收后收敛新研究输入和运行合同，准备新ID的audit/build/study命令交用户执行。当前没有新的真实收益、模型或final结果。重复使用已见研究区间须披露事后执行修订，不声称独立未见样本验证；沿用研究收益、回撤、样本门槛必须逐项冻结。

## 独立真实研究的后续结果（2026-10-13）

本合同规则已在独立ID surge-precision-20261007-v1完成audit/build/study、正式复核与freeze。工程复核通过，研究停止为no_candidate / insufficient_evidence；没有收益通过证据或最终段结果。完整事实见[收尾验收](surge-precision-acceptance-20261013.md)。以上接口初次交付和长任务段落保留当时状态。
