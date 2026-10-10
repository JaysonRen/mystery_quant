# 实验结论与本机清理归档（2026-09-24）

> 本文件是决策和清理清单，不是权重、raw 数据或逐笔交易的备份。下列时间、指针和大小均为 2026-09-24 本机检查快照；迁移后应重新读取实际状态文件。保留的失败研究不能被解释为实盘有效。

## 实验总览

| 研究 | 身份与原始证据 | 已知结果 | 保留的经验 |
| --- | --- | --- | --- |
| 旧涨停 v1/v2、打板和收益账户 | [历史档案](limit-up-experiment-history.md) | 分类/排序命中改善并未稳定转化为费后账户收益；复杂候选没有证明超过强基线；旧实验已清场 | 不跨股票池/标签修订拼接成绩，不以命中率或单一盈利区间替代费用、账户与不确定性验证 |
| 多因子共振 | [失败经验](multi-factor-resonance-failure-lessons.md) | 验证样本不足、研究输入缺字段、Top50 因子族不足分别导致拒绝或运行失败；锁定测试未执行 | 区分运行失败和研究拒绝；发现集筛选不能替代可交易的增量比较 |
| 独立 short-holding CSV 研究 | `outputs/research/short_holding_runs/run-20260915T073809169830Z-ead04ca0/uncertainty.json`；[合同](short-holding-research-development.md) | 5 日块最终段的 `turnover_rate_free`、`limit_up_count_10d`、`equal_rank` 平均收益下界依次为 `-0.0132457755`、`-0.0014934259`、`-0.0129211929`；相对随机胜率下界依次为 `-0.0961988124`、`-0.0349965239`、`-0.0705681818`。均不满足两个下界同时为正的继续条件 | CSV 事件研究与 swing typed-event 账户是不同实验；未知、未买入、退出受阻不能当已完成亏损，也不把历史 CSV 结果发布为交易建议 |
| `short_swing_v1` 固定规则 | [旧规则拒绝档案](short-swing-rule-research-rejection-20260921.md)；`20260921T020953629949Z-research-c99d7849e5ea` | 62 笔完成交易、总收益 `-2.912380%`、25 bp 为 `-5.854080%`、相对现金下界非正，`research_rejected` | 样本不足与亏损共同阻止晋级；不按结果调 seed、阈值或持有期；旧 generation `20260920T075659463675Z` 不删除 |
| Round2 M1 数据/执行修复 | [开发合同](mystery_quant_round2_development.md)；正式 generation `20260922T114859477316Z`；输入审计 `20260923T053248166175Z` | 特征/标签各 `10,161,507` 行；六类已消费 raw 分区逐项匹配；未执行与另一同快照 generation 的全量产物等价比对 | 跨批次历史资格、连续市场窗口、延期退出与右删失必须统一；动态内存分块是运行能力，不是收益改善证据 |
| Round2 M2 固定规则 | [M2 完整档案](swing-round2-m2-rule-research-20260924.md)；`20260923T175153102793Z-round2-rule-8872082ae354` | 2,460 笔完成交易；基本账户 `-75.245280%`，最大回撤 `-75.540211%`，25 bp 为 `-96.683820%`；`research_rejected` | 规则跑赢 199/200 个也亏损的随机账户不能替代正绝对收益；保留完整账户和成本压力原件 |
| Round2 M3 线性/树模型 | 见下节模型运行 ID 和校准原件 | 两个固定配方都被校准价值门槛拒绝；未发布模型 `current.json`，M4 五组账户比较和 M5 前瞻观察均没有本机已完成证据 | 求解器收敛修复与标签分块 dtype 修复只是代码正确性；不能据此将负收益的模型改判通过 |

平台 revision 4 的两份优化报告 `20260909T123443523488Z-1203733a8c44`、`20260910T211524442864Z-1203733a8c44` 均在内层拒绝；后续普通训练不是受控候选晋级，详见[模型验收记录](../platform/model-correctness-observation-acceptance.md)。本表不宣称平台当前模型交易盈利。

## M3 固定模型结果

三个运行都使用 Round2 合同 `8872082ae3548fdcd0f0cac68423dea3cf2049770adc79c8183ea45e123c74fd`、30 个注册特征和同一训练数据；元数据记录分类头 `930,623` 行、收益头 `930,618` 行、校准 `83` 个信号日。原件目录均为 `outputs/short_swing/models/<recipe>/<run_id>/`。

| 配方 / run ID | 校准状态及关键证据 | 结论 |
| --- | --- | --- |
| `linear_pair_v2` / `20260924T015315302450Z-linear_pair_v2-8872082ae354` | `311` 笔已知入场、`104` 笔入场未知；已解决费后收益均值/保守下界 `-0.005104712581314947`，q10 `-0.0529208005257956`；`calibration_rejected` | `research_rejected`，不发布模型 |
| `lgbm_pair_v2` / `20260924T022201176560Z-lgbm_pair_v2-8872082ae354` | `407` 笔已知入场；原求解器 `calibration_rejected_non_converged`，价值下界为 `null`；当时模型语义哈希 `d024c2ed7e33b85dd7a5e0313e871b87bb4850522a69b3b71bf8e7b17068a0b3` | 运行完成但校准不收敛，不能发布或当作有效价值估计 |
| `lgbm_pair_v2` / `20260924T031624416281Z-lgbm_pair_v2-8872082ae354` | 修复后 `probability_a=0`、`probability_b=-0.6670475196817285`；`407` 笔已知入场、`8` 笔入场未知；收益均值/保守下界 `-0.0034447346132368667`，q10 `-0.038714662435239`；模型语义哈希 `3d2e3af118214c0481c3b350303824c5ee16f41b73ae7998fe2d3781666eaf27` | 求解收敛但经济门槛仍不通过，`research_rejected` |

三份 `calibration.json` SHA-256（按表中顺序）：

```text
d0763cd1fbb88df3dbbb0beec174d6cdbf17e1140a609886260782da3fe548ba
1dc007f2e95d6a451dde87756c03c59132f1faaf396be75ac639892358973bb7
5e5ba1ada0cc3d0d6c86c13fb41f1f741dcbc4ee4406569f6b77c9f03b885407
```

不能把旧轮的 `non_converged` 与新轮的负经济价值混成一个原因。代码提交 `9ef4876` 修复校准边界收敛和标签日期分块读取的 pandas mixed-type 警告；它不改变旧研究原件。M3 只完成了固定配方训练/校准，尚无五组连续账户、25/50 bp 压力、99% 配对区块检验或 120 日前瞻结果。M4/M5 不因训练命令返回 `completed` 而自动具备通过资格。

## 清理范围与精确清单

执行结果：九个目录已从项目移出，位于同盘隔离目录 `D:\Project\mystery_quant-cleanup-20260924\`。其中八个验收目录在隔离目录下保留原目录名，原 `outputs/models/limit_up/cache/.model-data-ce9g82th/` 被移为 `models-limit_up-cache-.model-data-ce9g82th/`。永久删除操作未获执行环境允许，因此**这不是磁盘空间回收**；原始文件均可从隔离目录移回。迁移项目时不要把该隔离目录误当成仍在使用的 `outputs/`。确需释放空间应另行人工核对后清空隔离目录。四个已有未提交模型模块和三个未跟踪 `docs/tmp-*` 文档均未改动。

移动前检查：`main` 分支工作树中四个已有模型模块和三个未跟踪 `docs/tmp-*` 是用户本地内容，全部保留；未发现正在运行的 `python`/`uv` 进程。下表目录的**原路径**均位于仓库根目录的 `outputs/` 下，不在任何正式 `outputs/short_swing/` 或平台 `outputs/models/limit_up/current.json` 指针路径内。字节数是移动前文件长度之和；除标出的摘要文件外，不对大型 CSV 声称已计算 SHA-256。

目录内部文件全集：验收副本除额外列明者外，仅含根 `current.json` 与 `datasets/c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2/generations/<下表 generation>/` 下的 `calendar.csv`、`daily.csv`、`features.csv`、`labels.csv`、`market_context.csv`、`source_summary.json`、`state.json`（合计 8 个文件）；这些目录不含权重。独立验收指针只引用各自目录内 generation，不引用正式根。

| 待清理的精确相对目录 | generation / 文件差异 | 文件数 | 字节数 |
| --- | --- | ---: | ---: |
| `outputs/short_swing_acceptance_20260918T004244Z/` | 无文件，保留 3 层空子目录 | 0 | 0 |
| `outputs/short_swing_acceptance_adaptive_20260918T015007Z/` | 仅 `.lock`（50 字节） | 1 | 50 |
| `outputs/short_swing_acceptance_adaptive_20260918T023000Z/` | `20260918T025554483647Z` | 8 | 702,608,249 |
| `outputs/short_swing_acceptance_smoke_20260918T000000Z/` | `20260918T061249450483Z` | 8 | 101,727,874 |
| `outputs/short_swing_acceptance_spill_fix_smoke_20260918T000000Z/` | `20260918T063815575853Z` | 8 | 101,686,626 |
| `outputs/short_swing_acceptance_spill_smoke_20260918T000000Z/` | 无文件，保留 3 层空子目录 | 0 | 0 |
| `outputs/short_swing_full_acceptance_20260918T071021Z/` | `20260918T120139417706Z`，另含根 `full_readonly_acceptance_summary.json`（2,865 字节） | 9 | 9,840,816,269 |
| `outputs/short_swing_full_acceptance_after_label_window_fix_20260919T000000Z/` | `20260919T144456599208Z` | 8 | 9,851,813,824 |
| `outputs/models/limit_up/cache/.model-data-ce9g82th/` | 仅 `train.csv`（2026-09-07 临时文本；不在已安装指纹缓存内） | 1 | 6,419,687,068 |

合计 **43 个文件、27,018,339,960 字节**。首次 full 验收摘要文件 SHA-256 为 `4f4ce98b9d4cdf3b9732f5410ad2ac9d16138efd780d5bb675d994799d8d66c3`；其记载特征与标签各 `10,161,507` 行、`database_unchanged=true`、`staging_spill_removed=true`、用时 `17,509.39` 秒。该摘要的 `raw` 加载行数为重叠窗口的累计读取量，不是库中唯一行数。清理的是这些专用验收和临时目录，**不**清理其正式继任 generation；删除后这些副本的逐行内容不可由本文恢复，重做需原输入快照与代码。

## 保留与迁移边界

- 保留 `data/market.duckdb`、仓库外备份、`.env`（只在可信本机保管，不写入文档/Git）、`uv.lock`、源码和配置。
- 保留 `outputs/datasets/limit_up/`、`outputs/models/limit_up/current.json` 及全部已安装权重/运行目录、`outputs/research/model_observations/`；旧指针和新平台指针分开核对。
- 保留正式 `outputs/short_swing/` 全部内容，包括旧 `c99d...` generation、Round2 `8872...` generation、两份规则研究、三次模型校准及审计；`outputs/short_swing/current.json` 是旧数据集指针，Round2 数据集指针在其合同目录下，不能相互替换。
- 保留其它 `outputs/research/`、预测、历史平台缓存和未跟踪临时文档，因本次没有证据证明它们可安全丢弃或无需迁移。迁移方案见[迁移清单](../guides/portable-setup.md)。

此归档只记录截至归档日期的证据和显式隔离对象；后续 Git 交付仅包含源码与文档，不自动触发原始库同步、全历史构建、训练、M4 或 M5。
