# 第三版量化策略开发合同

> 合同ID：`swing_economic_v3`；文档版本：1.0；日期：2026-09-24。
>
> 基线提交：`9ef4876bc4f4ac188f7e26af56db259a0d7dda5c`。
>
> 配套审计：`mystery_quant_v3_audit.md`。两份文件一起交接。
>
> 本文是拟实施的开发合同，不是当前已有CLI的使用说明。凡标注“新增”的命令，在开发验收前均不存在。
>
> 默认只实施V3-0和V3-1。V3-2消耗额外训练/回放资源，必须由V3-1的固定预算门槛决定，不得自动改参数后重试。

## 0. 编程代理首先执行的事项

读取当前`AGENTS.md`、`docs/coding-standard.md`、`docs/architecture.md`以及四份`docs/archive/`归档；检查工作树，保留用户已有修改。与基线SHA有差异时，记录实际SHA及相关diff，不强制回滚。

本任务不是再开发Round2。本机若已有尚未归档的M3/M4真实训练/账户结果，应先核验其manifest并记录，不能因为GitHub归档未列出就删除、覆盖或重复训练。当前已存在的以下能力必须优先复用：

| 已有边界 | 已确认能力 | V3使用方法 |
|---|---|---|
| `data.repository.DataRepository` | raw只读、日期、分区观测 | 仅缺必要成交事件时读取；不绕过repository |
| `factors.swing_features.build_swing_features` | 30列、历史前缀、市场上下文前缀、local eligibility | 读取其已生成CSV，不默认重新计算 |
| `dataset.swing_labels` | fixed_h1/h2/h3及状态、分目标成熟、删失字段 | 只复用身份吻合的fixed_h2目标 |
| `selection.swing_events.build_swing_events` | 统一开收盘事件、停牌聚合、昨收回退 | 供所有账户/诊断共用 |
| `strategies.swing_policy` | EntryPolicy、ExitPolicy、FeeSchedule、整数费用 | 保留；只增加显式fixed_horizon模式 |
| `backtest.engine.run_account` | typed events、连续账户、lazy mapping、政策注入 | 唯一组合成交/NAV权威实现 |
| `selection.swing_audit` | 来源与generation审计 | 复用输入身份信息；不增加第二套raw规范 |
| `model.swing_validation` | 既有统计/校准功能 | 只复用适用的纯统计边界，不复用pair模型校准语义 |
| `model.swing_observation` | 冻结和捕获的既有流程 | 复用文件/时点纪律，不假装Ridge是旧pair模型 |

`model.swing_workflow.train_swing_model`当前读入大features/labels并重复join；V3不得借调用该函数来训练新模型。V3使用一个流式岭回归，不运行旧`linear_pair_v2/lgbm_pair_v2`、旧优化器或Platt训练。

禁止新增依赖、云任务、数据库表、实时供应商、行业历史、财报字段、通知和自动交易。所有派生文件只写独立V3目录。不要恢复归档代码。

## 1. 冻结的策略身份

```yaml
swing_v3:
  contract_id: swing_economic_v3
  enabled: false
  output_root: outputs/short_swing/v3

  reference_generation_id: "20260922T114859477316Z"
  cutoff: "2026-09-04"
  feature_revision: 1
  target_revision: 1
  policy_revision: 1

  model:
    recipe: daily_balanced_ridge_h2_v1
    alpha: 0.01
    fit_sessions: 756
    calibration_a_sessions: 63
    calibration_b_sessions: 126
    evaluation_sessions: 126
    evaluation_folds: 3
    gap_sessions: 4
    top_k: 5

  entry:
    gap_min: -0.02
    gap_max: 0.02
    lot_size: 100
    max_new_positions_per_day: 2
    recycle_same_open_proceeds: false

  exit:
    mode: fixed_horizon
    planned_nights: 2

  portfolio:
    initial_cash_cents: 5000000
    max_positions: 4
    per_position_cash_cap_cents: 1000000
    per_position_nav_fraction: 0.20
    max_entry_exposure_fraction: 0.80
    reserve_nav_fraction: 0.20

  cost:
    mode: current_cost_normalized
    commission_ppm: 300
    minimum_commission_cents: 500
    transfer_ppm: 10
    sell_stamp_ppm: 500
    impact_bps: 10
    stress_impact_bps: [25, 50]
    commission_includes_exchange_and_regulator: true

  evidence:
    calibration_min_entries: 100
    calibration_min_entry_dates: 40
    pilot_min_entries: 60
    evaluation_min_entries: 200
    drawdown_budget: 0.12
    bootstrap_samples: 5000
    bootstrap_block_sessions: 20
    bootstrap_sensitivity_blocks: [10, 40]
    bootstrap_seed: 20260924
    one_sided_alpha: 0.05
    forward_sessions: 120
    forward_min_entries: 200

  resources:
    max_fit_count: 3
    max_account_lineages: 11
    max_memory_mib: 512
    max_sidecar_gib: 2
    run_remaining_folds_by_default: false
    persist_control_full_orders: false
```

以上为策略/资源初值，不是调参范围。资源512 MiB和2 GiB是执行预算，需经本机benchmark验证；超过预算只能显式修订资源计划或停止，不能改变股票池/抽样来偷偷降低使用量。修改资源不会改变经济语义哈希，修改目标/特征/成本等必须改变。

不要把该配置覆盖到旧`swing`合同。建议`config.py`新增一个明确的`SwingV3Settings`及对应字段；使用现有Pydantic机制，不建立插件框架。复用原基础股票池参数时，将实际生效值完整写入V3计划，不依赖未来可能改变的隐式默认值。

## 2. 日期与目标合同

### 2.1 唯一市场日历

使用generation的完整有序`calendar.csv`。其`observed_calendar_only`身份不得改写为权威完整交易所日历。不访问网络补交易日，不用自然日加减，也不压缩为仅有完整标签的日期。

信号T、买入T+1、主计划卖出T+3，分别为市场索引`t, t+1, t+3`。辅助h1/h3卖出`t+2,t+4`，只能用于事前登记的描述性期限诊断。

需要交易所日历的完整性断言但现有数据不能支持时，写明日历局限，不通过weekday猜测节假日。

### 2.2 固定h2标签

`target_net_h2_reference`来自本generation的`fixed_h2_return`，必须同时满足：

- 特征、标签自然键为`(signal_date,ts_code)`且唯一；
- entry/fee/price/corporate_action语义与本版参考标签一致；
- `entry_status=entered`；
- `fixed_h2_status=complete`；
- own horizon的`target_available_date=T+3`确在所用历史快照中，且早于下一段开始；
- 值有限，没有把`success_h3`或旧可变退出`net_return`接进来。

**不能直接采用旧政策的`classification_available_date`或`return_available_date`作为h2目标可用日**，它们可能对应另一个期限。已有fixed_h2状态能证明T+3有效时，在V3侧表派生其独立日期。日期元数据不足、身份不符时，只重算受影响的h2键/日期，不默认重建全部标签。

正常且已知未入场：没有回归标签；实际账户没有投入。已知入场但主日期卖出受阻：保留`blocked_at_h2`，不填0收益；按时兑现成功为0，实际经济收益继续等待。价格/事件未知：保留unknown，不填赢家、输家或无交易。尾部未来尚未发生：not_mature，与数据缺失区分。

### 2.3 截止点与尾部

首个计划冻结`cutoff=2026-09-04`，引用当前归档generation的成熟边界。未来重新同步须产生新计划，不自动延长本次评价。

每段信号尾部的固定h2退出需要额外3个市场日，4日隔离为其留出时间。最终账户使用计划冻结的原generation截止日（本快照为2026-09-10）处理尾部，不能为了让亏损仓位最终变正而延长。仍未解决的持仓继续作为开放风险展示。

## 3. V3-0：先做失败损益归因

### 3.1 输入

只读已有目录：

```text
outputs/short_swing/research/
  20260923T175153102793Z-round2-rule-8872082ae354/
```

读取manifest、trial registry、metrics；按`trial_id`定位规则，不假设所有行均属规则。用chunk在读取时过滤其fills/orders/trades/nav。不要把约百MB的随机控制明细concat到内存；不要为几千笔规则交易重新运行200个账户。

若本机产物不存在或SHA不同，输出`evidence_missing`或`source_identity_mismatch`，列出缺失内容；不能据此伪造损益归因。允许使用归档摘要继续撰写诊断，但不可标记“逐笔对账通过”。

### 3.2 最小输出

```text
diagnosis/<run_id>/
  manifest.json
  reconciliation.json
  rule_trade_attribution.csv
  attribution_by_year.csv
  attribution_by_exit_reason.csv
  capital_and_cost.csv
  missing_evidence.csv
  audit.md
```

逐交易ID使用实际买入order ID与对应持仓周期，不单独用ts_code关联所有买卖。重叠、重复或多次持仓必须可区分。公司行动经济单位与raw股数分开。

`rule_trade_attribution.csv`至少：

```text
trade_id, ts_code, signal_date, entry_date, exit_date,
entry_raw_quantity, exit_economic_quantity, gross_pnl_cents,
buy_commission_cents, sell_commission_cents,
transfer_cents, stamp_cents, impact_cents, net_pnl_cents,
holding_nights, exit_reason, corporate_action_proxy,
intraday_contribution, overnight_contribution,
pre_entry_move, attribution_status
```

费用从实际fill保留的费用字段按注册结构读取；不能`eval`字符串。格式未知时精确报错，不猜费用。

无开放持仓的原规则应精确对账到1,237,736分。浮点只用于比例与模型，不用于分币现金。分解价格需要的raw行只能经repository批量读取，用共享事件归一化，且绑定同一消费分区快照。未取得公司行动真实现金流时，归因标为经济代理。

V3-0只说明失败构成。不根据某一年、某退出原因或某股票表现选择性删除历史。

## 4. V3-1数据：一次窄扫描，禁止全表多次join

### 4.1 侧表布局

```text
outputs/short_swing/v3/
  plans/<plan_id>/plan.json
  sidecars/<data_feature_target_hash>/
    manifest.json
    month_index.csv
    YYYY-MM.csv.gz
  diagnosis/<run_id>/
  pilots/<run_id>/
  studies/<run_id>/
  models/<fold_id>/
  observations/<observation_id>/
```

侧表仅从已有features/labels提取最近研究窗及滚动上下文，不回写原generation。按市场日、股票代码稳定排序；月分片具有自然键界限、行数、字节数和内容哈希。月CSV使用gzip level 6流式压缩，每日追加mtime=0且不含文件名的gzip段；读取时顺序解压，哈希及2 GiB预算以压缩后实际文件字节计算。压缩只改变物理布局，不删除行、字段或未知状态。

如果源CSV没有日期索引，首次可能仍需完整顺序扫描；应诚实记录读取字节。只是读取少量列并不代表只读取了少量磁盘字节。后续阶段必须命中侧表索引，不能反复扫描原CSV。

对两个有序CSV采用按日缓冲的merge-join；跨chunk保留不完整的最后一天。第一步检查源键有序性，不能默默对千万行全量sort。有序性不满足时，记录需要有界外部排序的输入修复，不能悄悄消耗无上限内存。

侧表feature和target列必须在接口层分离；预测程序不能接收未来目标列作为可自动发现的特征。

### 4.2 输入白名单

既有features至少读取：

```text
signal_date, ts_code,
return_1d, intraday_return_1d,
amount_ratio_5_20, volatility_20d, turnover_rate, log_circ_mv,
market_return_5d, market_breadth_ma20, market_price_coverage,
local_eligibility_status, local_eligibility_reason,
reference_close_cents, source_quality_flags
```

以及现有资格复用确实需要的列，不因缺显示名称回扫stock_basic历史。

既有labels至少读取：

```text
signal_date, ts_code, entry_date, entry_status, entry_reason_code,
entry_quantity, entry_price_cents, entry_total_cost_cents,
fixed_h1_return, fixed_h1_status,
fixed_h2_return, fixed_h2_status,
fixed_h3_return, fixed_h3_status,
source_snapshot_id
```

辅助h1/h3独立保留为diagnostic，模型训练读取函数必须明确排除。上述不是要重写raw schema的第二份字段注册表，而是派生CSV消费列白名单。

### 4.3 因子精确公式

对每只股票，按市场日历在所有源行上滚动，再筛当日资格。失去某个交易日时插入内部未知位置，不伪造raw业务行；不能按下一条可见记录跨停牌shift。

```text
r1_today              = return_1d[T]
r1_lag1               = return_1d[T-1]
r1_lag4               = return_1d[T-4]
overnight_1d          = (1+return_1d[T]) / (1+intraday_return_1d[T]) - 1
intraday_mean_5d       = mean(intraday_return_1d[T-4:T])
max_return_20d         = max(return_1d[T-19:T])
turnover_mean_20d      = mean(turnover_rate[T-19:T])
amount_ratio_5_20      = existing value
volatility_20d        = existing value
log_circ_mv            = existing value
market_return_5d       = existing value
market_breadth_ma20    = existing value
```

数组切片说明为“两端含”，不能照搬成错误的Python右开区间。窗口要求完整；换手窗口任何值未知时均值未知，允许可选缺失编码。价格相关必需输入未知则本行标`feature_unavailable`。

持有25个市场日左右的必要因子上下文；已有120历史计数由source feature保留，不从侧表窗口重新累计。市场共同特征直接复用经过前缀修复的已验收值，不在每月重新预热。

前十个输入在**同一T日、local eligible且必需输入完整**的预测母池上`rank(method="average",pct=True)`后映射`2p-1`。可选换手/市值缺失不参与该列排序，其编码为0，并有对应缺失标记。排名母池不依赖entry_status、fixed_h2是否完整或未来ST。

最后两个市场输入用拟合段的日期等权均值和总体标准差标准化；同一日重复股票不能增加该日权重。标准差为0时变换输出0并记录constant，不更换其他指标。校准/评价只能复用拟合段参数。

### 4.4 输出注册表

固定14个模型输入的顺序：

```text
r1_today, r1_lag1, r1_lag4, overnight_1d,
intraday_mean_5d, max_return_20d, turnover_mean_20d,
amount_ratio_5_20, volatility_20d, log_circ_mv,
market_return_5d, market_breadth_ma20,
missing_turnover_mean20, missing_log_circ_mv
```

侧表还包含：

```text
signal_date, ts_code, universe_status, feature_status,
entry_date, planned_exit_date_h2, target_available_date_h2,
entry_status, entry_reason_code, fixed_h2_status,
target_net_h2_reference, entry_quantity, entry_total_cost_cents,
reference_close_cents, source_snapshot_id,
source_generation_id, data_quality_flags
```

缺失原因与入场/目标状态不作模型输入。否则模型可能从回放状态间接读取未来信息。历史显示名称也不作特征。

### 4.5 指纹与可恢复性

至少分开记录：

```text
source_consumed_partitions_hash
source_generation_id
calendar_hash
feature_semantic_hash
target_semantic_hash
execution_semantic_hash
model_semantic_hash
physical_layout_hash
code_commit
worktree_diff_hash
```

资源参数、chunk大小不进入经济语义哈希；影响浮点写出的格式须固定。新增未来分区不应破坏已消费前缀的兼容性，修改已消费值则必须拒绝复用。原子发布月分片，失败保留已验证分片和未发布状态，不覆盖旧有效输出。

## 5. 一个模型：日期等权岭回归

### 5.1 目标与样本mask

以`target_net_h2_reference`拟合绝对净收益。严格mask：

```text
local eligible
AND required feature inputs available at T
AND entry_status == entered
AND fixed_h2_status == complete
AND finite target
AND target_available_date_h2 < next_segment_start
```

保留完整研究母表和分状态计数。mask只影响拟合，不影响评价时对候选/失败/未知事件的保留。

不把目标减去同日横截面平均收益，因为那会把任务改成超额排序；如输出此类诊断须明确不是主目标。不把截面排名称为行业或风格中性。

不winsorize真实亏损标签、不自动删除极端收益以提高均值。疑似输入错误进入来源检查，而不是按结果清洗。

### 5.2 实现

模型输入p=14，增加截距后维度15。拟合目标为审计文件所列目标，alpha=.01，截距不惩罚。

按完整日期累计：

```text
G += Z_d.T @ Z_d / n_d
h += Z_d.T @ y_d / n_d
G /= D
h /= D
beta = solve(G + diag(0, alpha, ..., alpha), h)
```

Gram和h用float64累计。特征缓存允许float32，但明确转换、稳定列顺序及误差容限。不要按物理chunk等权；否则内存大小会改变模型。

无完整训练目标的日期不进入G/h的D分母，但保留在日历与覆盖报告中；不得因此向更早日期扩展固定fit窗。市场标准化用fit窗可知的日期值，不以未来标签完整性挑日期。

三折分别拟合，每折只拟合一次。不调用旧pair分类器，不引入sklearn/scipy新依赖，不使用模型超参数搜索。保存系数、变换参数、有效日期数、每日期样本数、矩阵条件数及残差诊断。

病态输入返回`fit_failed`或精确异常，不能自动换随机种子/正则强度；数学求解实现可用numpy现有方法，但目标函数不得随错误处理改变。

### 5.3 校准A：只修正收益偏差

校准A 63日使用已冻结拟合模型，对每日完整母池排序取未经预测正值门槛筛选的Top5。只用已知正常入场且按时退出的参考事件估计：

```text
delta = mean_over_dates(mean_over_known_events(actual_h2_return - raw_prediction))
```

有事件的日期才进入δ均值；必须至少40个此类日期和100个完整参考事件，否则`insufficient_calibration_a`，不写可用模型指针。这是额外的数值稳定要求，不得在失败后放宽。

此δ有正常执行条件性，记录未知/受阻占比；不声称其处理了所有执行偏差。校准A不选择TopK、alpha或盈利门槛。

### 5.4 校准B：验证实际候选政策，不再拟合参数

校准B 126日：

1. 每日按`raw_prediction + delta`降序取最多5个正值，代码升序破并列；
2. 以既定EntryPolicy、固定两夜ExitPolicy、实际整数费用，在独立5万元校准账户回放；
3. 记录真实校准入场数、入场日期、完成/按时成功/延期/未知，输出账户收益和日期块证据；
4. 至少100笔已知入场、40个入场日；按时费用后盈利率不利口径LCB>0.5；对现金平均日收益差LCB>0；总收益>0；MDD<=12%；
5. 未通过时该折后续评价空仓；不重新拟合δ、不改选股阈值、不临时用单因子对照替代。

校准账户每折独立起点仅用于“该时点的政策证据”；**正式三块评价账户不能每折重置**。不把校准收益拼入正式评价收益。

概率不通过但均值通过，也不能标记高概率策略成功。数值求解收敛与经济门槛是不同字段。

## 6. 主选择器与账户合同

### 6.1 选择器

建议在`strategies/swing.py`增加纯函数：

```python
def select_economic_v3(
    predictions: pd.DataFrame,
    *,
    calibration_supported: bool,
    top_k: int = 5,
) -> pd.DataFrame:
    ...
```

输入只含T时点已知键、预测净收益、资格、固定模型ID；无未来标签/开盘结果。`calibration_supported=False`返回有schema的空候选与原因。不在日常预测时训练或拟合δ。

候选为最多5个，不保证实际买2个。账户按冻结排名尝试最多前5个可执行候选，已持仓、资金不足、开盘不合格等照原引擎记录；只在既有五个中顺序尝试，不扫描第六名补单。

### 6.2 fixed_horizon政策修改

在现有`ExitPolicy`增加末尾字段：

```text
mode: Literal["close_threshold", "fixed_horizon"] = "close_threshold"
```

旧模式行为逐项不变。V3显式`mode="fixed_horizon", maximum_planned_nights=2`：

- age为市场索引差：买入当天0，下一交易日1；
- age>=1的收盘安排下一交易日开盘退出；
- 不触发旧close_stop、close_take、no_progress；
- 该计划退出不依赖当天收盘是否盈利；收盘价格缺失也不能把已固定的退出日无限延后；
- 买入当天不会卖出；已存在退出意图按原引擎持续重试；
- 未知与跌停/停牌造成的不成交分别保留。

不得用极大止盈止损阈值来“近似关闭”。价格标记、陈旧估值等风险处理继续保留，但不要把未知收盘自动变成额外的早退交易政策。

保持旧hash兼容：新增默认mode不得悄悄改变旧合同已发布语义；旧合同序列化仍用既定字段，V3在独立execution hash中明确写mode。增加回归快照测试，不重写归档中的旧hash。

### 6.3 费用和现金

沿用同一个FeeSchedule与prepare_buy/prepare_sell，不另写主生产费用函数。所有金额分币、价格分币，四舍五入规则与旧合同一致。

冲击作为既有模型中的货币摩擦，不再把价格额外乘滑点造成重复扣费。基本10 bp/边与压力25/50 bp/边互不混用。完整压力回放可能改变整数手及以后成交数量，必须重放而不是从总收益减一个常数。

参考1万元回归收益不能代替实际账户按NAV缩减后的成本。报告同时给参考标签表现与真实账户表现，晋级以后者为准。

期末未解决持仓不能强卖在最后收盘价。开放仓位在NAV中保留经济价值/陈旧标记；另外做全部未解决仓位按零值的压力展示，明确这是压力而不是成交。

## 7. 切分和反泄漏合同

半开区间规则见附录函数。共1,335日的最小实例：

| 折 | fit | cal A | cal B | evaluation |
|---|---|---|---|---|
| 1 | [0,756) | [760,823) | [827,953) | [957,1083) |
| 2 | [126,882) | [886,949) | [953,1079) | [1083,1209) |
| 3 | [252,1008) | [1012,1075) | [1079,1205) | [1209,1335) |

所有区间为市场信号日位置，不是自然日。完整历史多于1,335日时平移到cutoff结束，先在plan写出真实日期再执行。不得依据日收益挑选起点。

每个样本单独检查目标可用日。归一化仅fit，δ仅calA，启用判断仅calB，evaluation禁止参与任何参数选择。后折使用前折已过去的数据不构成未来泄漏，但不允许重算/替换先前保存的预测。

第一评价块可作为经济预算早停；若停止，文件保留该失败/不足，不再从剩余评价中挑一段“更合适”的时期。该设计是顺序研究，报告必须保留选择过程，不能夸称无偏总体显著性。

计划及模型报告必须记录fit_end、calibration_a_end、calibration_b_end、model_age_sessions。当前窗口使每块开始时fit末日距预测约201个交易日，不能把calB结束或最新数据日期标成fit结束。该关系稳定性假设接受首折的经济检验，禁止运行失败后临时缩短校准窗或加入新重训周期。

正式评价账户在折边界承接持仓与未执行订单。新折拒绝开仓不妨碍旧仓按原规则退出。不得为每折5万元后平均收益，也不得把独立标签收益复利冒充该账户。

## 8. 先验诊断与控制组

### 8.1 仅两条描述性方向

在第一折fit段作低成本诊断，不读取评价目标以决定其公式：

```text
lag_response_probe = -0.5 * (pct_rank(r1_lag1) + pct_rank(r1_lag4))
low_max_probe       = -pct_rank(max_return_20d)
```

统一同日母池、Top5、T+1入场、T+3退出、10 bp参考费用。报告多头本身的收益、入场率、按时成功率和缺失，不用高减低多空收益代替。h1/h3可描述性展示，不选择最优。

这两条不是可晋级候选，不搜索阈值，不报告“挑中胜者”的显著性；它们都失败也不从数学上证明岭回归必失败。是否投入下一阶段由主模型首折的预算门槛决定。

### 8.2 同日匹配控制

每个T日，按主模型的**意图数**在同一T母池中选控制；排除当日主模型名单，按主名单排序依次贪心匹配，已用控制不再重复：

```text
distance = mean(abs(rank_feature_candidate - rank_feature_reference))
```

匹配特征为同日`log_median_amount20`、`volatility_20d`、`log_circ_mv`的百分位。该控制需要额外读取`log_median_amount20`，但不纳入主模型14列。缺规模时只用其余两项并记录；两项也不齐则该对无可比控制，不能未来补齐。并列按ts_code升序。

控制股未来是否赚钱、是否成功买入不得参与匹配。相同意图数不等于相同成交数；控制独立账户产生的实际差异必须披露。不再生成200个随机seed。

### 8.3 最多11条账户谱系

一条“谱系”可以分块续跑，但只有一个资金初值和连续现金路径：

1. 三折各自校准B基本账户：3条；
2. V3三块连续评价，基本/25/50 bp：3条；
3. 匹配控制，基本/25 bp：2条；
4. 原规则＋固定两夜、原规则＋旧退出、V3候选＋旧退出：3条，仅基本费用。

合计11。后面三条仅用于归因，不能从2×2表中择优改成正式策略。旧归档能提供同窗口同语义的原规则路径时复用，不要求重跑。

首折基本账户是正式基本谱系的前缀，不额外运行一个相同的“验证账户”。未获预算门槛支持时，不执行剩余谱系。完整明细优先保存主策略，控制默认只存可核对摘要和日NAV；用户显式要求才写所有订单。

## 9. 统计、门槛与未知执行

### 9.1 统一日期块

账户每日收益来自全部市场会话NAV，包括空仓日。主块20日、5,000次，固定seed；比较策略/控制时用同一重采样索引。10/40日仅敏感性，不选择最有利块长。

兑现率基于每个入场日聚合：

```text
known_entries[d]
on_time_net_wins[d]
known_deadline_failures[d]
unknown_deadline_outcomes[d]
```

块重采样后以成功总数/入场总数求比例，不先算每日胜率再不加权平均。信息未知在不利口径分子不计成功、分母计入已知入场；实际结果仍保留unknown标签。大量bootstrap重采样无入场时，返回insufficient_evidence，不填0.5或1。

### 9.2 指标与动作

校准B：100入场、40入场日期、净收益>0、现金差LCB>0、按时净盈利率LCB>0.5、MDD<=12%。

首折预算：至少60已知入场、基本净收益>0、MDD<=12%；其他完整诊断必须发布。过少交易为不足，不是改门槛的理由。

最终：200已知入场；基本净收益>0；相对现金、相对匹配控制的日期块LCB均>0；按时费后盈利率LCB>0.5；MDD<=12%；25 bp完整账户净收益>0。50 bp、10/40日统计、分年及集中度全部披露。

这些是共同要求，不是从多个检验中“任何一个通过即可”；只有一个预注册主模型，不使用两个先验probe的结果挑选最终模型。仍须说明历史反复使用与顺序停止使本研究不是无偏的新策略发现试验。

### 9.3 执行不确定性

模型只对正常执行参考目标拟合，评估必须完整保留以下事件：

| 情形 | 回归训练 | 按时成功 | 实际账户 |
|---|---|---|---|
| 已知未买入 | 不使用 | 不属于已知入场分母 | 无资金投入，保留原因 |
| 已买入且T+3正常卖出 | 可使用 | 费后>0为1，否则0 | 实际现金损益 |
| 已买入，T+3跌停/停牌 | 不把未知收益填0 | 0（未按时兑现） | 延期，继续占资 |
| 已买入，T+3信息未知 | 不使用 | unknown；不利口径按不成功 | 未解决持仓/估值风险 |
| 入场本身未知 | 不使用 | 独立未知意图，不冒充未买 | 原引擎未知/跳过，并披露反事实风险 |
| 数据尾部尚未发生 | 不使用 | not_mature | 期末持仓保留 |

研究报告至少同时给“正常代理结果”和“不利执行敏感性”：已知未解决持仓按零经济价值；未知入场意图按其事前计划预算全损的附加货币冲击展示，金额不得隐去。后者是刻意严苛的反事实敏感性，**不是实际成交、真实标签、紧的数学界限或统计置信区间**，不能写入主cash ledger。

如果正常结果通过而这些未解释事件足以推翻经济结论，状态为`execution_inconclusive`，不发布可用策略。可以补核原事件证据，但不得删除相关股票或把未知当作无交易来晋级。单点未知不阻断raw同步，也不要求整个数据库必须完美。

## 10. 新增CLI与阶段状态

新增独立子组`mystery-quant swing v3`，旧`swing`命令与根级`run`不变。下列命令必须在实施后才可用：

```powershell
# 只读计划：绑定generation、真实市场日期窗、经济参数、资源估算，不训练
uv run --no-sync mystery-quant swing v3 plan --generation 20260922T114859477316Z --cutoff 2026-09-04

# PLAN.json使用上一命令真实返回路径；不要手工猜hash目录
uv run --no-sync mystery-quant swing v3 diagnose --plan PLAN.json --research-run outputs/short_swing/research/20260923T175153102793Z-round2-rule-8872082ae354

# 单次窄表制作；不会调用原swing build --fresh
uv run --no-sync mystery-quant swing v3 prepare --plan PLAN.json

# 第一折fit、calA、calB和首折评价；失败/不足不自动扩展
uv run --no-sync mystery-quant swing v3 pilot --plan PLAN.json

# 必须读取同plan的pilot决策，支持则跑余下两折和固定谱系
uv run --no-sync mystery-quant swing v3 evaluate --plan PLAN.json

# 只有回顾性经济支持才允许建立研究观察；不自动交易
uv run --no-sync mystery-quant swing v3 freeze --study STUDY.json
uv run --no-sync mystery-quant swing v3 capture --observation OBSERVATION.json
uv run --no-sync mystery-quant swing v3 evaluate-forward --observation OBSERVATION.json
```

`PLAN.json`等是需替换的真实产物路径占位符，不是当前已有文件。路径缺失时明确失败，禁止默认改用“最近一个看起来可用的”产物。

状态分成两维：

```text
execution_status:
  completed | failed | resource_stopped

research_decision:
  not_evaluated | insufficient_evidence | rejected
  | execution_inconclusive | supported_for_forward
```

文档性证据缺失可作为`reason=evidence_missing`而非假交易。归档研究拒绝应退出码0并明确decision；运行/合同失败退出码非0。禁止根据exit0自动晋级。

模型文件写入不代表模型可用；只有同study的决策支持才写V3研究候选指针，不改旧模型`current.json`。前瞻也不自动发布交易授权。

## 11. 工程修改清单

优先小范围实现，不建立新的量化框架：

| 文件 | 修改内容 |
|---|---|
| `config.py`、`config/settings.yaml` | 独立V3设置，严格字段，资源/经济参数分开 |
| `selection/swing_v3_contract.py`（新增） | 固定输入/目标/产物列、计划及语义身份 |
| `factors/swing_v3_features.py`（新增） | 有界日历滚动、截面变换；不读数据库 |
| `model/swing_v3.py`（新增） | 日期等权Ridge、训练期变换、δ、保存加载 |
| `selection/swing_v3_workflow.py`（新增） | 顺序侧表、计划、pilot/evaluate编排、候选与指针；算法不复制到CLI |
| `research/swing_v3_evidence.py`（新增） | 已有fill归因、配对统计、谱系报告与不确定性；复用适用统计函数 |
| `cli/swing_v3_workflows.py`（新增） | 新子组薄装配；现有注册点添加一处调用 |
| `strategies/swing.py` | 新纯候选选择函数，旧规则完全保留 |
| `strategies/swing_policy.py` | 增加fixed_horizon模式与旧模式回归 |
| `backtest/engine.py` | 仅在确需支持跨块恢复时增加小型公共会话推进边界；不复制撮合/NAV |
| `AGENTS.md`、架构、编码规范、README | 对齐新增独立边界和默认阶段，保留旧流程说明 |

不应因为文档列出文件就创建空壳类。现有工作流中可复用的公共边界优先沿用；需要把原私有函数作为跨模块依赖时，先收口成小公共函数并加回归，而不是从新模块调用旧私有实现。

`run_account`现在已经接受EntryPolicy/ExitPolicy和lazy事件映射。连续评价优先一次输入所有已冻结候选回放；若pilot前缀恢复需要保存AccountState，必须序列化现金、持仓、pending订单、日序号和下一order ID并作等价测试。不能重置资金或重复执行首折。选择“一次重放整个最终主账户”时，其额外一次读取/回放必须计入预算并记录，不谎称已复用前缀。

## 12. 资源预算及产物质量

计划阶段先用同schema小样本估计每行/每日期空间；资源约束不参与选股。交易日或股票不得因分块目标缩小而被随机丢弃。

必须记录：

```text
wall_seconds, peak_rss_bytes,
source_read_bytes, source_full_scan_count,
sidecar_read_bytes, sidecar_write_bytes,
fit_count, account_lineage_count, cache_hits,
source_rows_seen, rows_retained, rows_by_status
```

训练充分统计量15×15，不需要保存全市场dense训练矩阵；侧表不把source quality等长文本重复为每个模型fold文件。控制组默认不输出巨量fills/orders；主策略保留足够逐笔证据。

内存超限不能静默改为负类下采样；磁盘超限不能删除失败实验；重试不能无限次。已完成月份与拟合统计的恢复必须同identity，否则从该阶段安全重来。

更新CLI/报告时区分“空候选的经济拒绝”与“日期过期/来源缺失/模型未支持”。不能仅给出一个空CSV让人工猜原因。

## 13. 候选与前瞻字段

`candidates.csv`至少：

```text
signal_date, generated_at, source_data_date,
ts_code, rank, model_id, plan_id, source_snapshot_id,
predicted_net_h2_reference, reference_budget_cents,
planned_entry_offset, planned_exit_signal_offset,
calibration_b_start, calibration_b_end,
policy_known_entries, policy_entry_dates,
policy_on_time_win_rate, policy_win_rate_lcb,
policy_net_return_lcb, probability_scope,
eligibility_reason, feature_flags, execution_warning
```

`planned_entry_offset=1`，`planned_exit_signal_offset=3`。明确两个offset均相对信号日；不能把“持有2夜”写成相对信号日2。

`probability_scope="calibration_policy_group_not_single_stock"`。缺少证据时概率字段为空，不输出0、50%或按名次换算的概率。模型系数贡献只是预测分解，不称为因果解释。

捕获必须在当日数据完成后、下一交易日入场前完成。记录Asia/Shanghai时间；错过不能补写为当天前瞻。每天原始池0–5全部保留，人工购买/未购买独立记录：

```text
signal_date, ts_code, review_time, review_decision, review_reason,
quote_time, quoted_price, actual_fill_time, actual_fill_price,
actual_quantity, actual_fees, actual_exit_time, actual_exit_price
```

这些是用户的实际操作日志，不代表新增分钟行情供应商。日线不足以重建10点，开盘代理与实际成交分别报告。

前瞻120日固定窗口，原冻结模型、变换、δ和政策启用状态不变；不在观察过程中滚动再训练。样本不足以达到200已知入场时记证据不足，不为了达标延长窗口。滚动更新政策已经在回顾性部分定义，未来要改为持续更新的前瞻另行冻结更新规则。

## 14. 待实施的仓库原生验收

以下均为**待执行要求**，不是本次已通过的仓库测试。只用合成数据、临时文件和fake repository；大业务任务另由用户显式运行。

| 编号 | 必须证明的性质 |
|---|---|
| N01 | V3不改变旧合同hash、旧EntryPolicy/ExitPolicy结果和旧CLI注册 |
| N02 | 2026-07-06之后10%带宽但有ST记录仍不可买 |
| N03 | 停复牌复合主键不丢行；已存在共享事件函数不被复制 |
| N04 | T+3为h2日期；周末节假日不用自然日推断 |
| N05 | 股票少一天行情时lag/rolling不跨缺口取最近可见行 |
| N06 | 每批1/20/200日的侧表语义一致；已有历史与市场前缀不重置 |
| N07 | CSV任意chunk切断同一日期，排名及日期等权结果一致 |
| N08 | 改动T之后所有价格/标签不改变T的特征和候选 |
| N09 | T日存在但未来标签不完整的股票仍在T排名母池 |
| N10 | 可选缺失为中性编码＋标记；必需缺失不能伪造数值 |
| N11 | 市场均值/标准差只由fit日期决定；同日重复股票不改参数 |
| N12 | overnight公式与同口径复权经济价格比一致 |
| N13 | stock_basic当前行业/名称不参与历史选择 |
| N14 | fixed_h2只使用自身状态/成熟日，不错接h3政策字段 |
| N15 | 已买入但T+3受阻不能消失在研究分母中 |
| N16 | 流式Ridge等于一次性加权闭式解；截距无惩罚 |
| N17 | 重复同一天全部股票不改变该日期总权重 |
| N18 | 预测/校准输入不能自动发现target列 |
| N19 | calA只拟合δ，calB只判政策支持；eval不回流 |
| N20 | calB不足/亏损/概率不足，后续空仓且不更换模型 |
| N21 | fixed_horizon在age1收盘安排卖出，不触发旧阈值 |
| N22 | 买入当天不能卖出；跌停/停牌延迟保持资金占用 |
| N23 | 5万元、整数手、最低佣金、现金储备精确；费用不重复扣 |
| N24 | 压力情景完整重放，不能机械减总收益 |
| N25 | 三折账户连续；恢复的pending与order ID不重复 |
| N26 | 控制匹配只用T信息；不是按未来成交/收益挑股票 |
| N27 | bootstrap用完整市场日历和同一配对索引 |
| N28 | 胜率按总成功/总入场聚合；全空重采样返回不足 |
| N29 | unknown与not_mature、blocked分别输出；不利敏感性不入主现金账 |
| N30 | 归因fill现金之和与NAV相等；成本加回不冒充零成本回测 |
| N31 | 已消费分区变化拒绝复用；仅新未来分区不破坏历史前缀 |
| N32 | 资源/分块变化不改语义hash；alpha/退出/费用变化必须改 |
| N33 | 输出半途失败不覆盖旧有效产物；恢复不会重复训练/交易 |
| N34 | 新计划默认不执行后两折，不触发旧train/optimize/build --fresh |
| N35 | 冻结后不能补写历史候选；日志时间和source日期明确 |
| N36 | 输出政策组概率而非逐股概率；过期数据与无机会原因分开 |

完成相关开发后依项目规范记录真实命令与退出码：

```powershell
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

测试代码存在、提交标题写“修复完成”或历史5项通过，都不能替代本次结果。若用户将验收交由另一代理，记录未执行项，不代签通过。

## 15. 阶段交付与停止条件

**V3-0完成**：来源能核验、规则逐笔对账、损益分解及不能解释的部分清楚。结果可以是“毛收益也为负”；不得为了继续项目而把它解释为仅费用问题。

**V3-1完成**：侧表正确、原生定向测试完成、第一折fit/calA/calB/评价按冻结口径输出。第一折不满足预算门槛立即停止后续消费，不改为第二个模型。

**V3-2完成**：单一模型三块连续账户、固定控制、费用压力与不确定性全部发布。支持时只允许建立研究前瞻；失败保持rejected，不自动覆盖指针。

**V3-3完成**：120日真实捕获及人工10点执行差异报告。只有开盘代理好、真实执行差，不得发布“满足用户交易习惯”的结论。

每次归档必须记录经济假设、使用数据、代码身份、全部已试变体、实际资源和拒绝理由。归档原始小manifest和关键摘要，保留大产物校验信息；不再次删除唯一证据后只剩口头结论。

## 16. 附录：已经做过数学检查的最小参考

以下代码是数学/日期参考，不是可直接替换仓库的成品模块；生产实现复用仓库费用边界，不维护两套费用。输入daily_blocks必须每块含**完整的一个交易日**，不能用CSV物理chunk冒充。

本次对该参考及相关性质实际执行了31项合成检查；没有执行上面的N01—N36仓库原生测试，没有访问活动数据库。

```python
"""Small mathematical reference; not a replacement for repository workflows."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Iterable
import numpy as np

@dataclass(frozen=True)
class Window:
    fit: tuple[int, int]
    calibration_a: tuple[int, int]
    calibration_b: tuple[int, int]
    evaluation: tuple[int, int]

def fixed_windows(
    session_count: int, fit: int = 756, calibration_a: int = 63,
    calibration_b: int = 126, gap: int = 4, evaluation: int = 126,
    folds: int = 3,
) -> tuple[Window, ...]:
    """Return half-open market-session intervals, not calendar-day intervals."""
    if any(type(v) is not int or v <= 0 for v in
           (session_count, fit, calibration_a, calibration_b, gap, evaluation, folds)):
        raise ValueError("window lengths must be positive integers")
    required = fit + calibration_a + calibration_b + 3 * gap + folds * evaluation
    if session_count < required:
        raise ValueError("insufficient fixed-calendar history")
    first_evaluation = session_count - folds * evaluation
    result = []
    for fold in range(folds):
        evaluation_start = first_evaluation + fold * evaluation
        b_end = evaluation_start - gap
        b_start = b_end - calibration_b
        a_end = b_start - gap
        a_start = a_end - calibration_a
        fit_end = a_start - gap
        result.append(Window(
            (fit_end - fit, fit_end), (a_start, a_end),
            (b_start, b_end), (evaluation_start, evaluation_start + evaluation)))
    return tuple(result)

def fees_cents(notional: int, side: str, impact_bps: int = 10) -> dict[str, int]:
    """Frozen normalized research assumptions, not universal broker fees."""
    if type(notional) is not int or notional < 0 or side not in {"buy", "sell"}:
        raise ValueError("invalid fee input")
    if type(impact_bps) is not int or impact_bps < 0:
        raise ValueError("invalid impact")
    if notional == 0:
        return dict(commission=0, transfer=0, stamp=0, impact=0)
    def rounded(ppm: int) -> int:
        return (notional * ppm + 500_000) // 1_000_000
    return dict(commission=max(500, rounded(300)), transfer=rounded(10),
                stamp=rounded(500) if side == "sell" else 0,
                impact=rounded(impact_bps * 100))

def affordable_shares(price: int, budget: int, impact_bps: int = 10) -> int:
    """Buy quantity in 100-share lots; both arguments use cents."""
    if type(price) is not int or price <= 0 or type(budget) is not int or budget < 0:
        raise ValueError("invalid budget")
    low, high = 0, budget // (100 * price)
    while low < high:
        mid = (low + high + 1) // 2
        value = mid * 100 * price
        if value + sum(fees_cents(value, "buy", impact_bps).values()) <= budget:
            low = mid
        else:
            high = mid - 1
    return 100 * low

def two_night_components(open1: float, close1: float, open2: float,
                         close2: float, open3: float) -> tuple[float, float, float]:
    """Additive adjusted-unit decomposition of O(T+1) to O(T+3)."""
    values = np.asarray([open1, close1, open2, close2, open3], dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("positive finite adjusted prices required")
    daytime = ((close1 - open1) + (close2 - open2)) / open1
    overnight = ((open2 - close1) + (open3 - close2)) / open1
    total = open3 / open1 - 1
    return float(daytime), float(overnight), float(total)

def daily_weighted_ridge(
    daily_blocks: Iterable[tuple[np.ndarray, np.ndarray]], alpha: float = .01
) -> np.ndarray:
    """One block is a COMPLETE signal date; x already has frozen transformations."""
    if not np.isfinite(alpha) or alpha <= 0:
        raise ValueError("positive regularization required")
    gram = rhs = None
    dimensions = None
    days = 0
    for raw_x, raw_y in daily_blocks:
        x, y = np.asarray(raw_x, dtype=float), np.asarray(raw_y, dtype=float)
        if x.ndim != 2 or y.ndim != 1 or x.shape[0] != len(y) or len(y) == 0:
            raise ValueError("nonempty aligned blocks required")
        if not np.isfinite(x).all() or not np.isfinite(y).all():
            raise ValueError("nonfinite input")
        if dimensions is None:
            dimensions = x.shape[1]
            gram, rhs = np.zeros((dimensions + 1, dimensions + 1)), np.zeros(dimensions + 1)
        if x.shape[1] != dimensions:
            raise ValueError("feature dimension changed")
        design = np.column_stack((np.ones(len(y)), x))
        gram += design.T @ design / len(y)
        rhs += design.T @ y / len(y)
        days += 1
    if days == 0 or gram is None or rhs is None:
        raise ValueError("no training dates")
    penalty = np.eye(len(rhs)) * alpha
    penalty[0, 0] = 0
    return np.linalg.solve(gram / days + penalty, rhs / days)
```

### 本次数学检查范围

31项检查涵盖：零金额、分币买卖费用、900股可负担性、最低佣金、成本非线性、压力单调性、非法输入拒绝、两夜分解及缩放不变、三折区间和4日隔离、h2成熟边界、历史不足拒绝、流式与批量Ridge等价、日期顺序/同日样本重复不变、截距不惩罚、非有限值拒绝、多空盈利不推出多头盈利、未来日不影响当日排名、固定退出不是未来最优退出。

这些检查只能验证所列数学性质；它们不验证真实A股先验有效、真实标签实现无误或策略盈利。

## 17. 来源与追溯

经济论据、论文原文范围与官方规则出处见配套审计第4、12节。本开发文件的alpha、窗口、预算和门槛为冻结设计值，没有从文献中获得“最优值”认证。

关键仓库依据：
`docs/archive/swing-round2-m2-rule-research-20260924.md`；
`src/mystery_quant/factors/swing_features.py`；
`src/mystery_quant/dataset/swing_labels.py`；
`src/mystery_quant/selection/swing_events.py`；
`src/mystery_quant/model/swing_workflow.py`；
`src/mystery_quant/model/swing_validation.py`；
`src/mystery_quant/strategies/swing_policy.py`；
`src/mystery_quant/backtest/engine.py`；
`src/mystery_quant/cli/swing_workflows.py`。

以上均以基线提交为准。没有把仓库之外的券商接口、分钟数据或最新行业表纳入任务。

**验收核心：计算正确、证据完整、经济不成立时及时停止。禁止把开发完成当作策略有效。**
