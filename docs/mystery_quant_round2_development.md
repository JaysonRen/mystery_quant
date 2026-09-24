# mystery_quant 第二轮优化开发合同

> 合同ID：`swing_round2_20260921`\
> 检查基准：`JaysonRen/mystery_quant@cdfe53853a01aa38647afa9bd4265dc874142a9e`\
> 配套审计：`mystery_quant_round2_audit.md`\
> 开发方式：在现有 `swing` 模块内修复并扩展，不创建平行量化平台，不恢复旧涨停合同，不修改raw字段注册，不引入新行情源，不自动下单。\
> 本文是待实施合同，不是已经开发、训练或验收完成的说明。下面标注“新增”的命令必须实施后才可使用。

## 0. 编程代理首先执行的工作

完整阅读当前工作树中的 `AGENTS.md`、`docs/coding-standard.md`、`docs/architecture.md`、本合同及配套审计；读取 `docs/archive` 的三个归档。执行 `git status`，保留已有未提交改动。若HEAD与本合同不同，先记录相关文件差异，不回退用户代码。

本轮最重要的验收不是“曲线变好”，而是：

**同一raw快照与同一经济合同，在不同分批/内存条件下产生相同的资格、特征、信号和标签。**

实施顺序：M0证据固定 → M1计算修复 → M2不变参数重放 → M3固定模型对照 → M4账户验收 → M5冻结观察。

禁止因为修复后的规则亏损而偷偷更改形态、成本、仓位或持有期。也禁止以规则未盈利为由直接终止两个预注册模型的研究：规则是对照，不是模型能否存在价值的逻辑前提。

### 0.1 本轮固定决策

| 项目 | 决策 |
|---|---|
| 原始数据 | 当前8张raw及现有meta，字段仍以`data.schemas.TableSchema`为唯一注册表 |
| 股票板块 | 沪深主板，沿用现有股票代码规则与历史ST排除 |
| 特征 | 保留现有30个模型输入，不扩大到旧64/202/232列 |
| 基础策略 | 修复后的`rule_trend_pullback_v1`保留为对照 |
| 学习候选 | 仅`linear_pair_v2`、`lgbm_pair_v2`，同池、同标签、同账户 |
| 训练池 | 所有基础合格信号，不要求通过原规则形态，不使用旧涨停Top50 |
| 成交 | 下一交易日开盘代理；无分钟数据，不冒称10:00回测 |
| 资金与费用 | 保留原5万元、四槽位、单笔不超1万元、每日最多新买2只及原费用政策 |
| 历史证据 | 旧拒绝结果原样保留；新结果另立generation与实验ID |
| 生产接入 | 不改变旧根命令`mystery-quant run`；仍通过独立`swing`入口 |
| 依赖 | 使用现有numpy/pandas/LightGBM；不默认新增scikit-learn等依赖 |

## 1. M0：证据固定与输入清单

### 1.1 旧实验身份

```text
source_commit=cdfe53853a01aa38647afa9bd4265dc874142a9e
experiment_id=20260921T020953629949Z-research-c99d7849e5ea
dataset_generation=20260920T075659463675Z
contract_hash=c99d7849e5ea3e1da5672e054dcd104fc8b56443fe27dd0aba2585d9bb2b24b2
signal_start=2017-01-03
signal_end=2026-09-04
account_end=2026-09-10
```

核对本机旧实验 `manifest.json`、`metrics.json`、`audit.md` 是否与归档SHA-256一致。保留旧generation、特征、候选、订单、成交和NAV。禁止覆盖或删掉旧失败证据。

旧归档表格的平均日收益差与其代码块相差约10倍。读取原件并输出 `archive_errata.json`，包含原值、字段路径和实际文件hash。只有原件确认后才能增加归档勘误。

### 1.2 输入固定

通过repository读取不可变的数据库快照/只读副本；复制与连接仍放在现有data文件边界内，不由业务模块直接访问DuckDB。无需修改raw schema。

记录 `source_snapshot_id`、实际raw日期上下界、schema指纹、各自然日期分区内容指纹、分区观测、代码提交与工作树diff hash、配置和运行时依赖版本。不要记录token、连接凭据或带凭据URL。

日历仍以现有repository的观测会话为基础，保留 `calendar_quality=observed_calendar_only`。没有独立证据时不能宣称已排除“整个市场一天均缺失”的风险；不按单股行号压缩停牌天数，也不由回测联网猜测节假日。完整交易所日历若已有离线导出，可经现有数据边界登记来源后使用，不新增raw表。

业务输入不能只记录数据集旧指纹，却从另一份当前raw生成账户事件。数据集、标签、账户共用同一输入快照身份；不能做到时记录 `source_identity_mismatch` 并禁止称为同输入归因实验。

上传盘点文件的日期不等于今日数据日期。代码必须查当前repository，不硬编码2026-09-10作为日常最新日。该日期仅用于M2复核旧实验。

### 1.3 语义指纹与运行指纹分开

- `data_semantic_hash`：源schema、排序后的自然主键和实际源值、观测状态、日历序列。
- `feature_semantic_hash`：公式版本、特征列顺序、基础宇宙语义。
- `execution_semantic_hash`：统一事件归一化、费用、跳空、退出及账户政策。
- `model_semantic_hash`：固定配方、目标、日期权重、训练/校准规则。
- `runtime_audit`：批次、内存、耗时、读取次数等。

原始行按自然主键排序，空值采用唯一编码，数值序列化规则固定。按“数据集+逻辑日期分区”计算hash再按固定次序合成，不把物理chunk的hash直接串联当数据内容身份。运行预算变化不应改变数据语义身份。

## 2. 版本迁移

继续在现有源码路径实现，不建立 `v1/`、`v2/` 平行代码树。

对修复的短持有链路登记：
- `SWING_FEATURE_REVISION=2`
- `SWING_LABEL_REVISION=2`
- 新 `execution_semantics_revision=2`
- `feature_formulas_revision=2`

`short_swing_v1` 的经济任务身份和原默认策略参数可保留，但组合合同hash必须变化。旧generation不得被新修复合同加载为兼容数据，旧模型也不得绕过列/目标/语义校验。

现有根 `outputs/short_swing/current.json` 是数据集指针，不是可交易策略指针。保留这个区别。模型、研究、预测各有独立指针，研究被拒绝也可以发布其研究报告，但不能发布生产模型资格。

现有“incremental模式但实际重建”的实现，应在报告中如实分开：
`requested_mode`与`execution_mode=full_rebuild|incremental_append`。
没有实现真正增量前，允许正确的有界全量重建，不能冒称只处理新增数据。

## 3. M1-A：全局历史计数与连续市场序列

### 3.1 当前缺陷必须写成原生失败测试

当前 `_build_frames` 只回看120日，而 `build_swing_universe` 在局部窗口重新 `cumsum`。市场收益再依赖局部合格成员及20日滚动窗口，导致默认20日块前19个输出日冷启动。

先增加失败测试，再修复。不得把预期改成当前错误结果。

### 3.2 推荐实现：股票级计算与市场级计算分开

在 `dataset.swing_workflow` 编排以下有界处理，不复制因子公式到CLI：

**第一步：股票级连续计算。**

从repository实际最早raw日开始扫描，维护每只证券在当前处理日以前的有效历史计数。有效bar定义复用当前 `_valid_ohlc`，不要在本轮换成另一套“有效”标准。

每批只为滚动价格窗口保留需要的历史上下文。当前最长局部窗口为MA20(T-5)和25日完整性要求，因此需要足够25日上下文；历史资格的120根计数必须由前缀状态提供，不能由该上下文的长度冒充。

对新增处理段：
`global_count(t)=count_before_segment + cumulative_valid_bars_in_new_segment(t)`。

重叠读取的warmup行不能再次累计。缺失会话、停牌会话不补造行情。股票从raw实际记录集合出现，不从最新 `stock_basic.list_status` 筛出“幸存证券”。

生成按 `(signal_date, ts_code)` 排序的股票级特征及 `local_eligibility_status/reason`。此时尚不因市场20日未知覆盖本地资格。

**第二步：独立连续市场序列。**

使用第一步的真实历史资格。日期t的市场收益成员来自t-1的本地合格股票；对t日收益只读取不晚于t的价格。保留当前缺失收益贡献与coverage规则，不在正确性修复阶段悄悄更换市场指数定义。

市场1/5/20日收益必须在完整的市场会话序列上滚动一次，不在每个物理信号批中重新开始。市场序列只有每会话少量字段，可独立保存 `market_context.csv`。

市况广度和跌停比例使用同日完整本地合格截面。CSV读取一块恰好切开一天时，必须缓存该日尾部，等完整截面到齐再归约。

**第三步：回填市场特征。**

股票相对5/20日收益、市场字段、市场上下文状态与本地资格按日期连接，形成现有30特征及审计列。最终 `eligibility_status` 可继续表达未知，但同时保留本地状态，便于区分真实不合格和上下文错误。

临时股票级文件置于generation staging，成功发布后清理；不要为单一实现创建通用DAG、调度平台或新数据库。

### 3.3 必须成立的不变量

- 批次1、5、20、60、200与内存自适应结果等价。
- key、整数、布尔、status、reason、rank必须完全一致。
- 数值特征比较固定为 `rtol=1e-10, atol=1e-12, equal_nan=True`；金融分值和现金仍严格整数。
- 跨截面归约按稳定代码顺序执行，保证逻辑内容指纹稳定。
- 同一数据前缀全量运行，与追加未来日期后取相同前缀的特征相同。
- 多年前停牌过、最近25日完整的老股票，历史资格不能因加载窗口重置而改变。
- 改变未来行情不影响过去资格、市场特征和候选；不能把未来名单用于当期截面。
- 真实早期没有足够历史时允许未知，不允许为通过测试填0或反向填充。

## 4. M1-B：统一事件构造与生效配置

### 4.1 单一事件归一化

新增一个有实际调用者的共享模块 `selection/swing_events.py`，只处理传入DataFrame并返回typed events；不访问数据库。`dataset.swing_labels` 和 `selection.swing_workflow` 均调用它。

其输入来自repository，由上层编排；`strategies.swing_policy` 和 `backtest` 只消费事件，不反向依赖selection。

必须统一：
- 价格转分；
- `stk_limit.pre_close`转换无效时再尝试同日`stock_daily.pre_close`；
- ST及停复牌分区已知/未知；
- 同日停复牌多事件；
- 复权因子有效性；
- 开盘事件不携带日高、日低、收盘、全天成交量或成交额。

`dict.get("pre_close", fallback)`不是NULL回退。两边都无效时仍为未知，不填前一天收盘或其他股票价格。

### 4.2 停复牌复合主键

保留 `(ts_code, trade_date, suspend_type)` 原始自然键；先按证券与日期聚合全部事件，再决定开盘状态，禁止直接按二元键`drop_duplicates`。

归一化结果必须对行顺序不敏感。明确覆盖09:30的停牌时段应阻止开盘交易；明确不覆盖09:30的日内停牌不应被当作全天停牌。只有复牌记录且无冲突时按现有官方接口语义处理；无法解释的同日冲突记unknown并记录原始事件集合，不由第一行决定。

这项修复不能顺带把历史未知状态都放行。已有“空分区已确认”和“缺少分区观测”仍要区别。

### 4.3 生效政策必须统一

当前默认阈值与硬编码恰好一致，但可配置参数不能只进入hash。

在 `strategies.swing_policy` 增加小型不可变 `EntryPolicy`、`ExitPolicy`，或复用现有适合的数据结构。将同一个实例传给标签、broker与账户，默认值保持原合同：

```text
entry.gap_min=-0.02
entry.gap_max=0.02
exit.close_stop_return=-0.025
exit.close_take_return=0.04
exit.no_progress_after_one_night=0.0
exit.maximum_planned_nights=3
```

`opening_eligibility`、`prepare_buy`、`close_exit_reason`使用传入政策。默认调用保持行为兼容；不支持的非默认配置必须启动时明确拒绝，不能静默忽略。

在M2中政策仍取以上默认。参数扰动只用于合成测试，不进入收益寻优。

## 5. M1-C：延期标签续算与逐目标成熟

### 5.1 标签扫描不再以信号批的T+4为总终点

特征构建与标签路径解耦。标签按冻结源快照的全局日历递进，入场事件创建影子持仓，收盘政策产生次日退出意图，受阻继续保留pending。到数据截止仍未退出则右删失。

批大小只能控制读取和输出，不得改变某个事件能看见的最终as-of范围。不同日期的重叠影子持仓是独立标签，不受真实5万元账户槽位限制。

初版可采用按日期推进的pending字典；常见未延期路径可向量化。不要为所有股票信号复制完整未来行情，更不能每个标签单独查询DuckDB。

### 5.2 保留原列，增加明确的成熟与审计字段

原 `SWING_LABEL_COLUMNS` 保留并升版，增加：

| 字段 | 含义 |
|---|---|
| `classification_available_date` | `success_h3`可用于拟合的日期；本合同统一保守取T+4数据已知日 |
| `return_available_date` | 最终实际退出收益可知日；未退出为NA |
| `deadline_execution_status` | T+4时的complete/blocked/unknown，不被之后的状态覆盖 |
| `entry_reason_code` | 入场拒绝或未知的具体原因，不能被`del reason`丢掉 |
| `right_censored` | 截至本次as-of仍未完成实际退出 |
| `last_observed_date` | 该标签路径最后被检查的全局日期 |
| `source_snapshot_id` | 标签实际消费的输入快照 |

`label_available_at`旧总字段不能再决定两个目标的共同资格。保留作兼容展示时取已知字段的保守信息边界，模型必须显式使用逐头字段。

历史raw不能还原当时真实发布时间，继续写 `availability_assumption=eod_reconstruction`。不要给历史标签伪造精确抓取时间。

### 5.3 分类和收益真值

- 已知入场、T+4前已按政策退出：分类为净回款是否大于总买入成本。
- 已知入场、截至T+4明确因限价或停牌无法退出：分类为0，即未按时兑现。
- 截止日路径证据未知：分类NA，不能因为后来盈利而改成当时成功。
- 未入场：分类不当作0；保留拒绝/未知，不进入“给定可入场”的分类训练。
- 实际T+5/T+30退出：收益在实际退出时成熟；类别的截止日状态仍保留。
- 未退出：`net_return=NA`，持仓仍在，不用0收益、不强行平仓、不从候选记录消失。
- 最终收益仍用 `net_sell_proceeds / total_buy_cost - 1`，费用及整数手完全复用账户政策。

固定1/2/3夜诊断列仍按预定开盘计算，不取未来最高价。其期限不可用于事后挑选主政策。

### 5.4 原生标签—账户等价测试

单股票、单次候选、足够现金、无组合限额冲突时，标签和 `run_account` 的：
入场状态、数量、全部费用、首次退出决策日、计划日、实际日、延期日数及最终净收益必须一致。

组合账户与标签数量可能因账户NAV预算不同而不同；这属于已知资金约束，不应硬称完全逐笔等价。等价测试使用相同标准预算，组合研究另报差异。

## 6. M1-D：研究漏斗和计算证据

### 6.1 新增 `funnel_daily.csv`

按完整日期输出下列顺序累计计数；另外可输出单条件失败数，但不得把相互重叠的失败数相加当总数：

```text
raw_signal_rows
supported_board_rows
valid_required_price_rows
risk_known_clear_rows
normal_limit_regime_rows
sufficient_global_history_rows
complete_required_window_rows
liquidity_pass_rows
distance_limit_pass_rows
local_eligible_rows
market_context_known_rows
market_gate_pass_rows
selector_pass_rows
top5_intents
next_open_enterable_intents
next_open_unknown_intents
budget_admitted_entries
filled_entries
completed_exits
pending_known_blocked
pending_unknown_execution
```

同时记录：
`physical_batch_id`、`offset_in_batch`、`market_context_unknown_count`、`observed_history_count`摘要、每个缺失源的具体原因。

批次列只作诊断，永远不是模型特征或筛选条件。检查旧候选/未知是否集中在批末；输出事实，不预先假设全由同一缺陷造成。

### 6.2 差异报告

`batch_equivalence.json`包含用相同快照、相同语义合同产生的各分批对比：
key集合差异、每列最大误差、status差异、候选集合/排序差异、标签成熟差异及首个最小复现样本。

`generation_diff.csv`按日期比较旧/新generation的本地资格、市场上下文、候选与成交数量。区分源输入变化、特征修复、事件归一化、规则和费用变化；M2后两项应为零。

## 7. M2：同参数复核原规则

复核使用原研究信号区间2017-01-03至2026-09-04，并固定账户日历至2026-09-10。这个固定日期仅用于旧实验对照，不能替代后续模型研究的显式as-of。

保留以下经济配置，不从失败结果反推新阈值。下方是 `swing` 节点内的配置片段，不是可覆盖整个settings.yaml的完整文件；未列的宇宙和规则配置沿用原值：

```yaml
entry:
  gap_min: -0.02
  gap_max: 0.02
  lot_size: 100
  pool_size: 5
  max_new_positions_per_day: 2
  recycle_same_open_proceeds: false
portfolio:
  initial_cash_cents: 5000000
  max_positions: 4
  per_position_cash_cap_cents: 1000000
  per_position_nav_fraction: 0.20
  max_entry_exposure_fraction: 0.80
  reserve_nav_fraction: 0.20
cost:
  commission_ppm: 300
  minimum_commission_cents: 500
  transfer_ppm: 10
  sell_stamp_ppm: 500
  impact_bps: 10
  stress_impact_bps: [25, 50]
```

形态规则继续使用现有 `score_trend_pullback/select_trend_pullback`，不改四个等权百分位或形态边界。市场门控仍为广度至少0.35、市场单日收益至少-0.02。

随机种子仍为200个，依同日候选数量与现有流动性/波动分层生成，固定可复现。不要把200个随机账户当200个可优化策略。

所有情景重放账户，而不是从基本收益简单减去固定百分比：费用会改变整数手、资金与后续可入场数量。保留基本、25、50bp结果以及成交数量变化。

M2是同参数回顾性复核，不冒称模型OOF。第12节的公平OOS规则对照要在模型窗口确定后单独生成。

M2的输出状态分为：
`calculation_failed`、`research_rejected`、`insufficient_evidence`、`research_supported`。
计算修复通过不代表经济研究通过；反之，漂亮收益不能豁免计算错误。

## 8. M3：训练池、特征和两个固定模型

### 8.1 特征列严格固定

```text
return_1d
return_3d
return_5d
return_10d
return_20d
open_gap_1d
intraday_return_1d
close_location
upper_shadow_ratio
lower_shadow_ratio
distance_ma5
distance_ma20
ma5_to_ma20
ma20_slope_5d
volatility_20d
atr14_pct
range_5d_pct
distance_high20
amount_ratio_5_20
turnover_rate
log_median_amount20
log_circ_mv
relative_return_5d
relative_return_20d
market_return_1d
market_return_5d
market_breadth_ma20
market_limit_down_ratio
missing_turnover_rate
missing_log_circ_mv
```

列顺序取现有 `SWING_MODEL_FEATURE_COLUMNS`，上表用于审查，代码不得维护第二套会漂移的特征注册表。

禁止输入：任何target、T+1开盘/价格、未来执行状态、实际退出日、batch id、当前股票名称/行业、未来是否仍上市、原规则是否通过、数据集记录顺序。

股票池为修复后的基础合格且T日市场风险门控通过的行。模型不再要求原规则形态通过。训练的已知入场筛选属于目标条件，不允许拿未来入场可行性提前删除T日的预测候选。

### 8.2 样本权重

每个头独立按其有效样本形成日期权重。某日总权重为 `2 ** (-age_sessions / 252)`，再均分给该日该头的有效证券。股票更多的日期不会因此权重更大。

训练器接收权重时归一到均值1；自写优化目标使用 `sum(w * loss) / sum(w)`。在元数据中记录归一方式。早停和校准也按日期平衡，不用股票行数冒充独立会话数。

### 8.3 `linear_pair_v2`

预处理只在拟合集上拟合：
可空的换手和流通市值使用拟合集加权中位数填补，保留现有缺失标记；其余核心特征不具备业务有效值的行在宇宙阶段归为unknown，不进行全列盲填。

连续变量按拟合集加权均值/标准差标准化，零方差列置0；标准化后裁剪到[-8,8]。缺失标记保持0/1，不标准化。保存预处理参数。

分类头最小化：
`weighted_log_loss + 0.1/2 * ||beta||²`，截距不惩罚。

收益头最小化：
`weighted_squared_error/2 + 0.01/2 * ||beta||²`，截距不惩罚；收益目标不随意截尾，否则不能再称同一个费后收益目标。

使用numpy稳定求解。岭回归用加权正规方程与线性求解；逻辑回归使用有界迭代、稳定sigmoid/logaddexp和带回溯的Newton/IRLS，最多100步，梯度无穷范数阈值1e-7。不收敛记录运行失败，不把最后一个任意向量发布为成功模型。

不因为规则亏损而增加交互特征。线性模型的局限由树模型承担对照，不在失败后临时扩展基函数。

### 8.4 `lgbm_pair_v2`

使用仓库现有原生LightGBM依赖，不调用旧涨停LambdaRank训练入口。

```yaml
common:
  boosting_type: gbdt
  learning_rate: 0.03
  num_leaves: 15
  max_depth: 4
  min_data_in_leaf: 1000
  max_bin: 63
  feature_fraction: 1.0
  bagging_fraction: 1.0
  bagging_freq: 0
  lambda_l1: 0.0
  lambda_l2: 10.0
  deterministic: true
  force_col_wise: true
  seed: 20260921
classification:
  objective: binary
  metric: binary_logloss
regression:
  objective: regression
  metric: l2
training:
  maximum_rounds: 800
  early_stopping_rounds: 50
```

后端将common与对应head合并为实际LightGBM参数，training部分仅作为训练控制，不把`maximum_rounds`等自定义键误传给Booster。每个新配置项必须在Settings中显式声明、校验并由代码消费，不能被`extra=ignore`静默丢弃。

`num_threads`来自运行预算并记录。禁止运行时硬件配置覆盖树深度、叶子数、正则或目标。禁止负样本下采样、`scale_pos_weight`、SMOTE或事后挑随机种子。

分箱只能来自当前折拟合集；早停/校准/OOS不能参与Dataset分箱。两个头独立保存最佳迭代、实际生效参数和训练行掩码hash。二者使用同一日期合同但不要求有效行完全相同。

本轮没有超参数搜索；每折最多两配方×两目标=4次正式拟合，不能暗中展开网格。

## 9. 标签有效性与删失控制

### 9.1 拟合掩码

分类：
`基础资格有效 AND 次日已知入场 AND success_h3已知 AND classification_available_date < 当前拟合截止边界`。

收益：
`基础资格有效 AND 次日已知入场 AND 实际退出完成 AND return_available_date < 当前拟合截止边界`。

不使用 `labels.dropna()`过滤全部字段。没有完成未来固定期限诊断不应删除已经有效的政策分类或收益样本。

### 9.2 收益估计名称

回归输出为 `mu_net_resolved`，表示以已解决历史交易训练得到的收益投影。不能声称它自动解决了延期或缺失引起的选择偏差。

必须同时输出分类标签未知、收益右删失和迟延完成的数量、日期分布、原始模型预测分位分布。看不见的长期亏损不能被消失在训练报告之外。

### 9.3 校准群组的保守价值核对

对于模型在校准期事前排出的Top5影子候选，先按统一开盘规则判断是否已知入场。所有已知入场事件都进入保守价值分母：

- 截至校准截止已实际退出：使用其`net_return`。
- 已入场但最终收益仍未解决：分析下界
  `loss_floor = -1 - minimum_sell_commission_cents / entry_total_cost_cents`。
- 未知是否入场：不伪造交易，单独列数及原因，不与“已知未入场”合并。
- 下界列名为`calibration_value_lower_bound`，不是`net_return`，不用于训练、不生成fill、不冲减账户现金。

上述下界利用本合同现金做多、无融资和每笔只有实际成交才收费的边界；若新增融资、保管费或其他持续费用，本下界不再适用，必须另修合同。

按日期先平均，再对日期等权平均，得到校准群组保守均值；同样分布计算保守q10。该计算是一项群组风险筛查，不是单只股票置信区间或无偏期望估计。

若未解决事件足以使保守均值不正，不发布模型可入场候选。研究继续输出完整影子诊断，不降低损失假设来挽救结果。

## 10. 固定时间切分

### 10.1 窗口

本轮模型使用：
- 拟合F：756会话
- 早停E：60会话
- 校准C：126会话
- 外层评价O：60会话
- 各相邻阶段之间4个信号会话隔离

校准从旧配置60日改为126日，原因是少量Top5影子候选的校准样本容量，不是因看到新收益后挑出的最优窗口。至少200条已知分类影子入场、至少40个不同信号日才可发布校准概率。

给定O首日索引 `p`，区间使用Python半开约定：

```text
O = [p, p+60)
C = [p-130, p-4)       #126
E = [p-194, p-134)     #60
F = [p-954, p-198)     #756
```

四段中间分别留4日。O每次前进60会话，生成不重叠的时间隔离预测。没有足够历史时不缩短756日拟合来补成绩；记录最早可评价日期。

### 10.2 信息边界

F样本标签只允许使用E开始前已知的信息；
E早停指标只允许使用C开始前已知的信息；
C校准只允许使用O开始前已知的信息。
`label_available_date`必须严格小于对应下一阶段首日，按实际global calendar检查；晚退出不因“已隔离4天”就变成可用。

预处理和分箱仅拟合F。树模型用E早停，线性模型不利用E调整正则参数。完成早停后不再把E/C悄悄加入重训练来改变校准输入模型。

校准及其冻结发布可以在O之前完成，但F/E/C的值、样本掩码、模型文件和参数均需固定记录，确保O的任何收益不会影响预测。

### 10.3 对照与连续资金

规则与随机对照必须在同一组OOS信号会话上生成，并使用相同账户起点、日历尾部和费用。保留原规则2017—2026全区间报告作为另一张表，不与较短模型OOS曲线直接相减。

把所有OOS候选按时间拼接，运行**一条连续5万元账户**，不在每个60日折重新充值、清仓或归零持仓。旧折建仓可延续到新折；不因新模型换权重被迫提前卖出。

## 11. 校准与候选发布

### 11.1 校准候选与概率

在C中，使用F/E已冻结的模型，按每个信号日：
先保留基础合格与风险门控通过行，再按原始预测 `mu_net_resolved` 降序，原始分类概率降序，代码升序，得到最多5只固定候选。此步骤不依赖C的未来真值。

对这些候选的已知入场、已知分类结果做Platt校准：
`p_cal = sigmoid(a * logit(clip(p_raw, 1e-6, 1-1e-6)) + b)`。
约束`a >= 0`，采用日期平衡权重与固定弱正则 `0.001*((a-1)**2+b**2)/2`。保存收敛状态；不收敛不发布。

收益头只做一个加法截距校正：
`delta = 日期平衡平均(net_return - mu_raw)`，样本限C中截至O前已解决的影子入场。
`mu_net_resolved_cal = mu_raw + delta`。
不拟合多分箱收益曲线，不搜索阈值。

至少200条已知分类、200条已解决收益、且各自至少40个信号日才发布完整双头候选。它们是影子事件数量，不是组合账户成交数。样本不足记`insufficient_calibration_evidence`，输出只读诊断，不能伪造概率或把min200改低。

校准报告包括可靠性图的固定五个概率区间、每区间日期数和事件数、Brier、log loss及保守价值统计。不能仅因为Brier变小就宣称全部校准改善。

### 11.2 O与日常候选顺序

O使用完全相同的“先原始分数Top5、后门槛”顺序，**不从Top5以外替补**，确保与校准群组一致：

1. 基础合格与T日市场门控；
2. 原始收益降序、原始概率降序、代码升序，冻结Top5；
3. 校准证据充分且保守群组均值>0、保守q10>=-0.04；
4. 单只`p_success_h3_given_entry >= 0.58`，且`mu_net_resolved_cal >= 0.003`；
5. 保留通过的子集，0只也是合法输出，不凑满5只。

次日账户按固定子集排名依序处理开盘门控、已有持仓、当日最多2只、现金与槽位；可以继续检查该固定子集的下一只，但不得回到T日全市场补选。T+1开盘价格只决定订单是否可做，不回写T日特征或排名。

原规则保持其既有排序与Top5流程，不让模型改变规则基线。

### 11.3 预测列

在现有 `_PREDICTION_COLUMNS` 基础上升版，明确增加/替换：
`p_success_h3_given_entry`、`mu_net_resolved_cal`、
`calibration_shadow_entries`、`calibration_resolved_entries`、
`calibration_signal_days`、`calibration_value_lower_bound_mean`、
`calibration_value_lower_bound_q10`、
`source_snapshot_id`、`feature_revision`、`model_run_id`、
`estimate_scope="conditional_entry_and_resolved_return_projection"`。

旧`expected_net_return`展示列如保留必须明确别名与条件，不能与真实无条件期望混淆。没有专门的分位数模型时，不输出虚构的单股q10/q90；群组q10使用群组字段。

`reference_close_cents`从T日已知特征填入；`indicative_quantity`注明按T日参考价计算，不是未来成交数量。名称只用可说明快照日的展示信息，不能参与历史筛选。

## 12. M4：账户、统计与研究决策

### 12.1 复用现有账户，不另起收益模拟器

复用：
`backtest.engine.run_account`、`backtest.context`、`backtest.broker`、
`account_metrics`与现有研究报告边界。

保持开盘顺序：
以前一收盘NAV和隔夜现金确定新买预算 → 尝试已有待卖订单 → 不重复使用同开盘卖出资金 → 处理昨日固定候选 → 收盘估值与下一开盘退出决策。

收盘政策不读取次日价格，开盘资格不读取全天高低收量。T+1买入最早T+2卖出。明确受阻的退出继续占用名额与风险暴露。

### 12.2 账户必须额外输出

已实现PnL、逐项费用、平均及分位持仓暴露、在市天数、入场/退出日期、实际持有夜数、延期会话数、未知估值、公司行动代理占比、最大单日损失、年度/完整12月块表现。

年底和OOS折边界不强制平仓。研究结束仍持仓时保留mark-to-market NAV与保守stress NAV，不以“只算已完成交易”隐藏尾部损失。未知估值没有可辩护处理时，不给出可交易通过结论。

### 12.3 随机对照和成本压力

规则及每个模型分别生成同日同数量随机候选对照，复用流动性/波动分层及种子0—199。对照采样不读取未来入场资格或收益，账户再应用相同开盘门控。

主成本10bp/边，压力25和50bp/边，其他税费佣金不变。压力重新计算整数手及整条账户路径，不从最终收益做机械减法。0冲击最多作为归因诊断，不能替代主报告。

### 12.4 固定统计家族

本轮主要比较共5项：
- 修复规则对现金；
- 线性模型对现金；
- 树模型对现金；
- 线性模型对修复规则；
- 树模型对修复规则。

按同日NAV收益差执行配对移动块bootstrap：5,000次，20会话主块，10/40会话仅为敏感性；种子20260921。保留全部现金空仓日，不能只bootstrap有交易的股票行。

描述性报告给出单侧95%下界；正式研究支持要求对应比较的单侧99%下界>0，作为5项比较的预声明Bonferroni处理。该处理不消除历史反复研究和数据版本偏差，不能称为完全无偏证据。

### 12.5 研究支持门槛

对规则或模型，均要求：
- 计算与输入一致性验收通过；
- 至少252个OOS会话、200笔实际完成交易；
- 基本成本连续账户总收益>0，最大回撤不超过12%；
- 25bp成本压力下总收益>0；
- 对现金的正式下界>0；
- 50bp、年度分段、未完成持仓及不确定估值完整披露，不能隐藏；
- 通过后仍只能进入冻结观察，不能自动称为实盘有效。

模型还要求对修复规则的正式增量下界>0。若规则自身满足绝对经济条件、而模型没有增量，优先保留规则，不为使用机器学习而强上模型。若只有某模型满足全部条件，可提名该模型。

两个模型都满足时，预先固定以“对规则增量的99%下界更高”为研究提名依据；完全相同时选线性。该比较仍属于已暴露历史上的选择，必须由新的前瞻观察确认，不能再称其历史为未选中过的独立成绩。

任何关键门槛失败都写清原因，不能只输出一个布尔值。`insufficient_evidence`不是程序异常，报告应照常原子发布。

## 13. M5：冻结观察与人工交易日志

冻结对象是一个通过研究筛查的规则或模型政策；在 `freeze_manifest.json` 记录代码、全部语义hash、配方、阈值、源截止日、模型文件hash及北京时间冻结时刻。

首个合格前瞻信号日必须严格晚于冻结日，且预测在其后续交易结果发生前已真实捕获。历史生成的预测不能补记成当日已存在。

前瞻至少120个新会话且200笔完成交易。计划不足则保持同一政策继续积累；不滚动修改阈值来维持候选量。模型可按预注册60会话节奏重训，但仅使用当时可知历史，配方/流程不变，并记录每次权重身份；不得把“冻结政策”误写成权重永远不更新。

新增手工导入日志只写outputs：
`signal_id, decision_at, accepted, rejection_reason, actual_buy_time, actual_buy_price, actual_quantity, actual_sell_time, actual_sell_price, actual_fees`。

分别输出机器开盘代理账户、人工选择差异、真实成交价差和费用差异。没有真实10:00报价时，不能把“加25bp”写成已验证的10:00执行模型。

## 14. 路径级修改清单

| 已有/新增路径 | 改动范围 |
|---|---|
| `selection/swing_contract.py` | 升版，区分数据/执行/模型语义和运行参数，登记固定配方 |
| `dataset/swing_workflow.py` | 前缀计数、股票/市场分步计算、标签独立扫描、真实执行模式与原子generation |
| `selection/swing_universe.py` | 接收可信历史前缀/预计算计数；保留本地资格与原因 |
| `factors/swing_features.py` | 股票局部公式复用；市场序列独立计算与回填，不在批内重置 |
| `selection/swing_events.py`（新增） | 唯一事件归一化，保留停复牌复合键；不访问repository |
| `dataset/swing_labels.py` | 跨批pending，逐头成熟，分类截止状态、删失与原因列 |
| `strategies/swing_policy.py` | 生效的不可变入场/退出政策；保持默认经济行为 |
| `backtest/broker.py`、`backtest/engine.py`、`backtest/context.py` | 传递同一政策、必要的有界事件输入和输出回调；不复制选股模型 |
| `selection/swing_workflow.py` | 统一事件源、漏斗、同参数重放、模型候选与连续OOS账户 |
| `selection/swing_reporting.py` | 现金/规则配对检验、分样本与成本归因，不把技术修复当盈利 |
| `model/swing_backend.py`（新增） | 两个固定双头配方；复用已有可靠文件/模型工具但不复用涨停目标 |
| `model/swing_validation.py`（新增） | 日期窗口、逐头掩码、校准和预测合同 |
| `model/swing_workflow.py`（新增） | 固定折编排、训练与只读预测产物，禁止隐式调优 |
| `cli/swing_workflows.py` | 注册少量明确命令、参数及展示，不写算法 |
| `config.py`、`config/settings.yaml` | 固定参数、运行资源、兼容性；不添加无效配置项 |
| `tests/`现有相关文件与必要新增文件 | 原生不变量、事件一致性、模型时点、连续账户及CLI |
| `AGENTS.md`、`docs/coding-standard.md`、`docs/architecture.md` | 同步新状态、边界和验收；保留旧涨停链路的独立身份 |

新模块是具体职责边界，不要进一步拆成只有一个实现的多层插件框架。若项目当前已有相同职责模块，优先扩展或复用，不重复创建。

`research short-holding` 的旧独立研究采用收盘退出代理，不是本合同的开盘账户。不要为省事把模型评价接到这个不同口径的入口。

## 15. 有界资源和原子产物

修复后覆盖会增加，先测量再优化，但必须避免明显的全量复制：

- raw按日期分块通过repository读取；同一快照事件可复用，不为每个seed扫描一次DuckDB。
- 按完整日期处理截面，跨CSV块保留尾部；不要把一个交易日分成两次排名。
- 每个trial顺序执行并写出明细，已写明细不在Python列表永久堆积。
- bootstrap只需会话收益矩阵，不需要同时保存全部账户对象。
- 模型训练仅读取当前折必要列与日期，使用现有有界缓存工具；两个头可顺序运行。
- 单次读取预算变更必须通过等价性测试，不能重现“省内存改变信号”的问题。
- 每个generation/实验先写同目录临时路径，完成manifest校验后原子发布；失败保留可诊断信息，不破坏旧current。

输出建议保持：

```text
outputs/short_swing/
  current.json                          # 数据集指针
  datasets/<data_contract_hash>/generations/<generation>/
    features.csv
    labels.csv
    daily.csv
    calendar.csv
    market_context.csv
    source_summary.json
    state.json
  audits/<audit_id>/
    input_manifest.json
    batch_equivalence.json
    funnel_daily.csv
    generation_diff.csv
    archive_errata.json
  models/<recipe>/<model_run_id>/
    metadata.json
    preprocess.json
    calibration.json
    classifier.*
    regressor.*
  research/<experiment_id>/
    manifest.json
    trial_registry.csv
    folds.csv
    oof_predictions.csv
    candidate_intents.csv
    orders.csv
    fills.csv
    trades.csv
    nav.csv
    funnel_daily.csv
    censoring_report.csv
    metrics.json
    audit.md
  observations/<observation_id>/
    freeze_manifest.json
    captures/
    manual_decisions.csv
```

不把原始token、全部数据库、庞大缓存或带凭据链接提交到Git。可以将小型脱敏归档和hash清单提交，但本轮用户请求仅为方案文件，不等于授权助手推送仓库。

## 16. CLI合同

现有命令继续可用，其原行为与参数按当前实现兼容：

```text
uv run --no-sync mystery-quant swing research --start-date 2017-01-03 --end-date 2026-09-04 --suite core
```

以下为**拟新增或扩展接口，不是当前已可运行命令**：

```text
mystery-quant swing audit-inputs --generation <id> --compare-generation <old_id>
mystery-quant swing research --suite model-pair --start-date <date> --end-date <date>
mystery-quant swing train --recipe <linear_pair_v2|lgbm_pair_v2> --cutoff <date>
mystery-quant swing predict --selector model --model-run-id <id> --as-of-date <date> --mode research
mystery-quant swing observe freeze --policy-run-id <id>
mystery-quant swing observe capture --observation-id <id> --as-of-date <date>
mystery-quant swing observe evaluate --observation-id <id> --as-of-date <date>
```

参数名称与Typer现有风格统一，CLI只能做装配。`--suite model-pair`严格枚举两个固定配方；不得接收任意参数网格。`predict`缺少兼容模型不得临时训练。

`audit-inputs`默认只读；完整真实重建由显式`swing build`触发。开发者以当前 `swing build --help` 对齐已有参数，不伪造未实现的旧命令选项。

## 17. 验收矩阵

以下均是**开发后必须执行的测试**，不是本次已通过记录。

| ID | 场景 | 必须证明 |
|---|---|---|
| T01 | 完整行情，批次1/5/20/60/200 | 资格、市场20日、候选与标签一致 |
| T02 | 内存预算及CSV块改变 | 同一日期截面不被拆分排名，内容语义不变 |
| T03 | 上市多年，早期停牌、近期25日完整 | 历史计数来自全局，不是加载窗口 |
| T04 | 新上市、真实历史不足120根 | 保持不合格，不利用未来补足 |
| T05 | 追加未来行情、改变未来股票集合 | 过去特征与资格不变 |
| T06 | T+4跌停，T+5可卖 | 分类按截止失败，收益T+5成熟；各批一致 |
| T07 | 延期至T+30、截至样本末仍未解决 | pending跨批续算，右删失不删行 |
| T08 | 标签/账户单股同预算 | 日期、数量、费用、最终收益一致 |
| T09 | limit昨收存在但NULL；daily昨收有效 | 两路径采用同一回退；双缺失仍unknown |
| T10 | 同日S/R及不同停牌时段，输入乱序 | 不丢复合主键，顺序不改变结果 |
| T11 | 改配置但同一合成价路径 | 实际判定跟随政策或明确拒绝，不仅hash变化 |
| T12 | 开盘事件隔离 | 不读取当天高低收量；T+1不能卖新买仓位 |
| T13 | 旧代/新代合同、特征顺序不同 | 兼容校验拒绝，不能静默加载 |
| T14 | raw分块不同、值相同 | 源逻辑hash相同，runtime不同 |
| T15 | raw值发生变化但旧数据集未更新 | 输入身份不一致被报告，不复用旧指纹背书 |
| T16 | 分类已成熟，收益延期未成熟 | 两个头有不同掩码；分类不被总dropna删除 |
| T17 | 延期收益日期跨拟合/校准边界 | 不因固定4日间隔而提前可用 |
| T18 | 改OOS标签与未来行情 | 拟合、分箱、早停、校准参数不变 |
| T19 | 改股票行数而日期数不变 | 日期权重总量遵守合同 |
| T20 | Platt不收敛/只有单类/样本不足 | 明确无可发布校准，不伪造概率 |
| T21 | 校准未解决交易 | 纳入保守价值分母，不写假fill或假训练收益 |
| T22 | Top5有人未过概率门槛 | 不从第6名替补；未来开盘不重排T分数 |
| T23 | 折边界有持仓 | 账户不归零、不充值、不强卖 |
| T24 | 最低佣金、整数手、现金不足 | 买入总支出不超预算；费用不双计 |
| T25 | 10/25/50bp | 全账户重新执行，可不同股数与交易数 |
| T26 | 统计重复单位 | 按会话移动块配对，含空仓日，不按股票独立抽样 |
| T27 | 五项主要假设 | 固定99%门槛，不选择性只报通过项 |
| T28 | 负收益/证据不足/计算失败 | 三种状态分开，报告可正常发布 |
| T29 | 批次运行中断/原子发布失败 | 旧generation/current不损坏 |
| T30 | 冻结后回填历史预测 | 不被计入真正前瞻会话 |
| T31 | 10:00人工成交与开盘代理 | 两账户分开，不将估计滑点当真实报价 |
| T32 | 公司行动因子变化 | 标为经济价值代理，不凭空生成分红现金与实际送股 |

完成业务修改后依次记录实际命令、退出码和失败定位：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

先使用合成事件、fake repository和临时文件。真实数据库只读重建及全历史研究另行显式执行，不把离线测试通过写成真实行情已盈利。

## 18. 交付检查与新归档要求

每阶段输出：
代码/工作树身份、生效配置、输入快照、实际执行命令、状态、未执行项及下一阶段是否具备输入条件。

新研究归档至少包含：
原始覆盖、全漏斗、各年度交易数、持续账户基本/压力收益、删失与未知、家族检验、对照公平性、代码和数据hash。旧失败文件不删除，新文件显式引用其身份并说明本轮是计算修复还是新模型假设。

**开发完成不等于研究通过；研究通过不等于实盘通过。** 本轮必须能明确回答：过去的稀疏性是否来自批次错误、修复后规则是否仍亏损、两个模型是否有费用后增量，以及这种增量能否在新数据和人工执行中保留。

## 附录A：本次已运行的简化机制复现

下列程序是源码关键机制的简化复现，不导入项目原生模块，不读DuckDB，不计算真实股票收益。等价版本在本次文档制作中运行，19项断言通过。用途是帮助开发者理解为何必须增加T01–T07，不能用它替代原生验收。

```python
"""Reduced reproduction of inspected batch/history/market-window semantics.
This is synthetic mechanism evidence, not a native repository integration test.
"""

from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import pandas as pd

N = 500
OUTPUT = np.arange(200, 400)
PRICES = 10.0 * np.exp(np.arange(N) * 0.001)


def market_series(start: int, stop: int, prefix_count: int = 0) -> pd.DataFrame:
    # Mirrors universe local cumsum >= 120, followed by previous eligible
    # membership for daily market returns and min_periods=20 compounding.
    p = pd.Series(PRICES[start:stop], index=np.arange(start, stop))
    count = pd.Series(np.arange(1, len(p) + 1) + prefix_count, index=p.index)
    local_eligible = count >= 120
    previous_member = local_eligible.shift(1, fill_value=False)
    r1 = p.pct_change(fill_method=None).where(previous_member)
    r20 = (1.0 + r1).rolling(20, min_periods=20).apply(np.prod, raw=True) - 1.0
    return pd.DataFrame({"count": count, "r20": r20})


def run(block_size: int, repair: bool) -> dict:
    pieces = []
    for offset in range(0, len(OUTPUT), block_size):
        dates = OUTPUT[offset : offset + block_size]
        start = int(dates[0]) - 120
        frame = market_series(start, int(dates[-1]) + 5, prefix_count=start if repair else 0)
        pieces.append(frame.loc[dates])
    result = pd.concat(pieces)
    return {
        "valid_days": int(result.r20.notna().sum()),
        "unknown_days": int(result.r20.isna().sum()),
        "result": result,
    }


reference = market_series(0, N).loc[OUTPUT]
summary = []
checks = 0
for block in (1, 5, 20, 60, 200):
    old = run(block, False)
    fixed = run(block, True)
    assert fixed["result"]["r20"].notna().all()
    checks += 1
    assert np.allclose(fixed["result"]["r20"], reference["r20"])
    checks += 1
    assert fixed["result"]["count"].equals(reference["count"])
    checks += 1
    summary.append(
        {
            "batch_sessions": block,
            "signal_days": len(OUTPUT),
            "old_valid_market20_days": old["valid_days"],
            "old_unknown_market20_days": old["unknown_days"],
            "prefix_preserved_valid_days": fixed["valid_days"],
        }
    )
assert run(20, False)["valid_days"] == 10
checks += 1
assert run(1, False)["valid_days"] == 0
checks += 1
first_block = market_series(80, 224).loc[np.arange(200, 220)]
assert first_block["r20"].first_valid_index() == 219
checks += 1
# A delayed exit at T+5 is outside the previous block's T+4 horizon,
# but can be inside a later-start block's last-signal +4 horizon.
signal, actual_exit = 200, 205
assert signal + 4 < actual_exit <= (signal + 19) + 4
checks += 1
out = {
    "evidence_type": "reduced_synthetic_mechanism_reproduction",
    "not_executed": ["native repository modules", "active DuckDB", "historical strategy returns"],
    "source_commit": "cdfe53853a01aa38647afa9bd4265dc874142a9e",
    "checks_passed": checks,
    "cases": summary,
    "first_valid_position_within_default_20_day_block": 20,
}
Path("mechanism_evidence.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps(out, indent=2))
```

## 附录B：关键证据定位

统一提交：`cdfe53853a01aa38647afa9bd4265dc874142a9e`。

- 失败身份与数字：`docs/archive/short-swing-rule-research-rejection-20260921.md`。
- 批次窗口：`dataset/swing_workflow.py::_build_frames`。
- 局部历史重置：`selection/swing_universe.py::build_swing_universe`。
- 市场序列预热：`factors/swing_features.py::_calculate_market_features`。
- 延期截止与成熟：`dataset/swing_labels.py::_policy_exit/_label_one/_success_h3`。
- NULL回退差异：标签`_EventSource.opening`与研究`_build_market_events`。
- 复合键丢失：标签`_keyed_rows`与`data/schemas.py::STOCK_SUSPEND_SCHEMA`。
- 生效政策：`strategies/swing_policy.py::opening_eligibility/close_exit_reason`及`config/settings.yaml`。
- 账户顺序：`backtest/engine.py::run_account`。
- 数据边界：用户盘点文件及当前`data/schemas.py`；盘点不是活动库最新日期证明。

工具方法核验：LightGBM官方Parameters、scikit-learn官方Probability calibration；资料地址和交易制度核验见配套审计资料索引。本文新增模型配方、正则系数、时间窗口和研究门槛是预注册设计，不是从外部文献或本库实验中证明最优的参数。
