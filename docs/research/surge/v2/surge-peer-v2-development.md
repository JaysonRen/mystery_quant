# surge_peer_v2：详细研究与开发合同

> 制定日期：2026-10-01。合同 ID：`surge_peer_v2`；版本：`research_contract_v1`。
> 当前状态（2026-10-05）：V2-1 至 V2-6 工程接口均已实现并进入已提交源码。真实 audit/build/study 已完成；study 的 864 个规则账户任务齐全，三个机制均无合格候选，模型按合同跳过。正式 study 只读复核已通过，freeze 已发布 no_candidate / insufficient_evidence 停止结果；真实 final 及最终复核未运行。研究尚无通过证据，推荐为 false。完整进度与停止结果见第 19 节。
> 已见结果、失败复盘和污染披露见[研究审计](surge-peer-v2-algorithm-audit.md)。遵守[编码规范](../../../coding-standard.md)、[当前架构](../../../architecture.md)和[协作规则](../../../../AGENTS.md)。

## 1. 目标、身份与停止边界

目标是寻找符合原大涨预期、同时具备含费账户收益证据的短期机制。主板目标为代理买入价的 +8%，创业板与科创板为 +12%；买入日 D1 禁卖，观察 D2—D4 三个可卖交易日。没有新增固定半年收益率承诺，也不能以工程完成保证找到有效策略。

新合同声明 `research_authorized=true`、`research_verdict=pending`、`recommendation_ready=false`、`is_independent_out_of_sample=false`。最终研究结论使用 `historical_proxy_passed`（通过历史代理研究）、`research_rejected`（未通过）、`insufficient_evidence`（证据不足）。工程运行状态与研究结论分别保存。

v1 继续标志、原件和 D3 决策不变。V2-0 交付两份文档，V2-1 交付输入审计，V2-2 交付纯计算与研究构建，V2-3 交付规则研究及条件模型编排；后续代码和真实研究按任务卡分阶段交付。不加入日常 `run`，不安装正式模型指针，不产生当前推荐，不引入新供应商、分钟数据、依赖或通用策略框架。

冻结日期、收益目标、费用、参数表、模型、种子和验收条件后不按结果修改。技术修复需新工程修订身份和合成反例；保存受影响旧产物及差异。最终段已消费后发生实质修复，重算只能标为技术复核，不再声称首次冻结验收。

## 2. 日期、研究折次与标签隔离

### 2.1 首轮固定日期

| 项目 | 合同值 |
| --- | --- |
| raw 历史起点 | 2016-01-04 |
| 研究 raw 截止 | 2026-03-10，含当日 |
| 最后完整研究信号 | 2026-03-04；其 D4 为 2026-03-10 |
| 半年定义 | 自然月区间 `(2026-03-10, 2026-09-10]` |
| 最终账户/信号区间 | 2026-03-11 至 2026-09-10，127 个已观察市场交易日 |
| 最后完整最终信号 | 2026-09-04；其 D4 为 2026-09-10 |
| 首个最终买入机会 | 2026-03-12；不导入 03-10 的信号或前期持仓 |
| 费用场景 | 每边 10bp、25bp，独立重放 |
| 研究/模型/重采样种子 | `20261001`，所有子任务记录派生身份 |

日历使用 repository 的全市场 daily 去重日期，标记 `observed_calendar_only`，不猜节假日、不按个股缺行压缩交易日。T 后第一个至第四个市场交易日分别为 D1—D4。已解决事件若延期退出，收益标签可知日取 `max(D4, actual_exit_date)`；不可把 D4 后的成交用于更早的拟合或校准。

2026-03-05 至 03-10 的数据可以用于历史特征与质量检查，但跨入最终段的标签不构建为研究收益。`build` 读取 raw 的上限必须为 03-10，不能为了月度批次方便读完三月。最终段的特征、标签和账户只允许 `final` 在配方冻结后生成。

首轮 `audit --cutoff` 只接受 `2026-09-10`。数据缺口不能通过自动缩短半年或改截止日解决；后续确需新日期时另立合同版本并披露观察情况。

### 2.2 年度滚动研究

2018、2019、2020、2021、2022、2023、2024、2025 为八个完整年度评价段，按实际市场日切分。2016—2017 是初始特征和训练历史，2026-01-01 至 03-10 是补充段。全部历史进入研究或质量登记，暖启动不足、未知 ST、字段缺失和不可计算日期都保存原因。

每个年度段独立以 5 万元现金开始，首个信号在本段内，最后一日不强制清仓；未退出持仓按估值规则处理。年度末的完整标签不足仍按删失处理。八段是研究选参资料，模型每段只用其起点之前的训练与校准；不能称为独立最终测试。

模型每个评价段的切分按以下顺序自动生成并保存 `splits.csv`：

1. 找出评价起点前，D4 已完成且不跨入评价段的全部信号日期。
2. 最后 126 个成熟市场信号日期作为校准日期；按日历确定，不按该机制是否有候选来凑日期。
3. 训练从可用历史开始，信号日期严格早于校准起点，且收益可知日严格早于校准起点。排除训练标签跨入校准的事件。
4. 校准标签的收益可知日严格早于评价起点；延期退出尚未成熟则保持未知，不补未来成交。
5. 本段权重和校准值全程冻结，不用本段标签在线更新。

2026 年补充段使用同样切分。最终模型重新按 03-11 起点生成训练/126 日校准；其所有标签至多使用 03-10，最终半年内不重新拟合。训练折次属于同一冻结模型配方的时序拟合，不是额外超参数搜索。

## 3. 输入、时点与数据质量

### 3.1 数据访问与单位

上层通过 [repository](../../../../src/mystery_quant/data/repository.py) 读取 raw 和分区观测，只有数据层连接 DuckDB。字段和主键按 [TableSchema](../../../../src/mystery_quant/data/schemas.py)，不复制供应商 schema。按月读取并携带最多 61 个市场日的历史前缀；不创建全历史宽表，不在逐行循环内查询数据库。

| 必要数据 | 消费字段与用途 |
| --- | --- |
| `raw.stock_daily` | 键、open/high/low/close/pre_close/pct_chg/amount/vol；价格、收益、成交和日历 |
| `raw.stock_adj_factor` | 键、adj_factor；历史相对价格与公司行为识别 |
| `raw.stock_daily_basic` | 键、turnover_rate/circ_mv；模型辅助特征 |
| `raw.stock_limit` | 键、pre_close/up_limit/down_limit；使用历史当日限价 |
| `raw.stock_st` | 键、type/type_name；当日风险观测，不用当前名称猜历史 ST |
| `raw.stock_suspend` | 键、suspend_type/suspend_timing；开盘与日内停牌证据 |
| `meta.dataset_partition_observation` | 各分区最新状态、run_id 和行数；证明空响应与缺少观测的差别 |

`stock_basic` 只允许精确日期快照用于报告名称；缺快照显示未知，不用于股票池、行业、上市状态或历史资格。`stock_factor_pro` 首轮不消费，避免依赖未审计的供应商复权因子。没有历史行业、新闻、资金流或分钟输入。

amount 原单位千元，乘 1,000 转元；vol 保留手；pct_chg 与 turnover_rate 除以 100 转小数；circ_mv 乘 10,000 转元。金额和交易价最终用分，股数用整数；费率以 ppm 表示，所有舍入按 `ROUND_HALF_UP`。模型浮点值不提前取整。

信号只使用 T 及以前的历史内容；实际使用须 T 数据完整且北京时间严格晚于 20:00。历史 raw 不具有逐字段当年首次发布时间证明，20:00 是研究假设，不是已验证供应商发布时间。后续执行可行性必须另验数据到达时点。

### 3.2 价格与市场统计

统一记 `T[-k]` 为 T 之前 k 个市场交易日，`T[0]=T`。在计算 T 的特征时，对所有过去 s 使用 `P_s(T)=raw_P_s×adj_factor_s/adj_factor_T`。只消费不晚于 T 的复权因子；不拿最终截止日因子归一化早期特征。比值和均线全部在同一 T 基准下计算，交易使用未复权 raw 价格。

`r_k(T)=C_T(T)/C_T[-k](T)-1`。raw `r1=pct_chg/100` 单独用于日涨跌与板块统计；不把供应商 pct_chg 替换为含公司行为的现金收益。波动率为过去 20 个相邻复权收盘收益的总体标准差（ddof=0）。ATR20 是最近 20 日 true range 的算术平均，true range 为 `max(H-L, abs(H-C_prev), abs(L-C_prev))`，非 Wilder 递推。

板块按代码分主板 `00/60`、创业板 `30`、科创板 `68`。每日板块收益为当日全部 raw 有限 pct_chg 的中位数，包含当时 ST 等股票，不以后验合格池定义市场。市场收益为全部股票的同口径中位数；板块广度为有限日收益中严格大于零的占比。零收益保留分母，缺失不当零。

板块多日收益为对应每日中位数的 `product(1+r)-1`；这是合成板块代理，不是真实指数。个股 k 日超额收益为复权 `r_k` 减同窗口板块代理收益。任何窗口缺少必要市场统计时返回未知，不前向填充。

### 3.3 公共资格与状态

公共资格冻结为：代码在四类支持前缀内；T 有合法 raw 行；T 及此前 60 个市场日的必要 OHLC/adj_factor 连续有效；当日收盘至少 3 元；含 T 的最近 20 日成交额中位数至少 5,000 万元，当日成交额至少 2,000 万元；T 已知非 ST、已知未停牌；当日限价完整且收盘分价严格小于涨停分价。

OHLC 必须正有限且 low≤open/close≤high；因子正有限，量额非负。缺主键或重复键属于输入合同错误；主键合法但缺非键字段，保存 unknown/invalid 和原因，不改 raw。无逐股记录只有在相应分区 `rows_observed` 或 `empty_confirmed` 已知时，才能推断未标 ST/停牌；分区未知则状态未知。

61 日窗口只是量价暖启动，不代表上市年龄已获证实。历史股票池以当日 raw 行为准，保留已退市历史，不用当前存续股票反筛。daily_basic 辅助字段缺失不排除规则资格，模型保存 NaN 并使用 LightGBM 原生缺失处理；主机制或核心价格未知则不可入选。

需要分别保存 `input_status`、`rule_eligible`、`feature_status`、`st_status`、`suspend_status` 和原因。排除资格不等于未来亏损；未知输入不能变成负标签。

## 4. 24 组规则的精确配方

### 4.1 共同定义与排名

`amount_ratio20=A_T/median(A_T[-20]...A_T[-1])`，分母严格排除 T。`close_position=(C-L)/(H-L)`；当 H=L 且 OHLC 全相等时定义为 0.5，其余不合法情形未知。

当日每个配方只在符合机制和公共资格的集合内计算百分位：n>1 时 `PR(x)=(average_rank_ascending(x)-1)/(n-1)`，n=1 时为 0.5。缺少排序项的行不参与评分，保留原因。得分降序、股票代码升序，冻结前五名；不足五名按实际数量。所有排序项仅使用 T 可知信息，不读取标签。

参数索引按下表顺序组合，止损索引 0 为固定、1 为 ATR。配方 ID 为 `h1-a{0|1}-b{0|1}-s{0|1}` 等，共 24 个，不因空样本删掉试验编号。

### 4.2 H1：放量突破后的延续

- 参数 a：前高窗口 L∈{20,60}；参数 b：amount_ratio20 阈值 V∈{1.5,2.0}。
- 突破：`C_T > max(H_T[-L]...H_T[-1])`；比较 T 基准下复权价格，排除 T 本身。
- 确认：raw r1(T)>0，amount_ratio20≥V，close_position≥0.7。
- 市场限制：当日板块广度≥0.35，板块 r1≥−0.02。
- 排名：`[PR(excess_r5)+PR(log(amount_ratio20))+PR(close_position)]/3`。

### 4.3 H2：系统性急跌后的修复

- 参数 a：此前板块三日跌幅阈值 S∈{−0.02,−0.03}；参数 b：五日超额收益阈值 E∈{0,0.02}。
- 冲击：板块 `product(1+board_r1_s)-1≤S`，s 为 T[-3]、T[-2]、T[-1]，不含 T。
- 恢复：T 日 board_r1>0、板块广度≥0.55；个股 raw r1(T)>0 且 `C_T>H_T[-1]`。
- 相对抗跌：excess_r5(T)≥E，个股与板块均使用 T[-5] 至 T 的同一窗口。
- 排名：`[PR(excess_r5)+PR(raw_r1)+PR(close_position)]/3`。

### 4.4 H3：强势股缩量回踩后的再启动

- 参数 a：此前二十日收益 R∈{0.10,0.15}；参数 b：回踩成交额比率 Q∈{0.6,0.8}。
- 先有趋势：`r20_prev=C_T[-1]/C_T[-21]-1≥R`；T[-1] 的 MA5≥MA20，MA20(T[-1])≥MA20(T[-6])。
- 回踩：`C_T[-1]/C_T[-4]-1` 在 [−0.06,−0.01] 内，T[-3] 至 T[-1] 的每个收盘均不低于其当时 MA20。
- 缩量：`pullback_amount_ratio=median(A_T[-3]...A_T[-1])/median(A_T[-23]...A_T[-4])≤Q`，分母为回踩之前 20 日。
- 再启动：`C_T>max(H_T[-3]...H_T[-1])`、raw r1(T)>0、A_T≥前三日成交额中位数。
- 市场限制与 H1 相同；排名为 `[PR(r20_prev)+PR(-pullback_amount_ratio)+PR(close_position)]/3`。

三类机制不会相互合并、轮换或按板块重新选参。H2 不附加 H1 的市场限制，以免将自身修复定义混入其他机制。

### 4.5 两种止损与固定目标

固定止损：主板 0.04，创业板/科创板 0.06。ATR 止损：`clip(1.5×ATR20(T)/C_T, 0.02, board_fixed_stop)`。止损比率在 T 冻结，用于两种成本场景；不按买入后的波动率调整。

目标比率固定 0.08/0.12，期限固定 D4；这两个维度不搜索。目标与止损价分别从各场景的有效买入分价计算并 HALF_UP 到分。两种场景可因此改变股数、触发价和退出路径，必须保存场景差异。

## 5. 固定双输出模型对照

### 5.1 条件触发与特征表

先运行全部 24 组规则账户。每个机制按第 8 节选择至多一个合格规则，再为该规则训练双输出模型；机制没有合格规则则跳过其模型，记录原因。最多三个模型策略版本，不搜索特征、参数、轮数或筛选阈值。

训练候选是所选规则全部 T 日机制合格行，包含 Top5 之外的行；每个 signal_date+ts_code 唯一。标签使用第 6 节独立 10,000 元事件、25bp 场景。分类预测 D2—D4 大涨触价，回归预测实际政策净收益。仅联合已知分类和已解决净收益的行用于训练/校准，其他行保存漏斗。

固定 24 列顺序如下；辅助 basic 缺失为 NaN，禁止均值填补、用未来值补齐或按收益截尾：

| 序号 | 字段 | 公式/单位 |
| ---: | --- | --- |
| 1—4 | `r1,r3,r5,r20` | r1 使用 raw pct_chg 小数；其余复权端点收益 |
| 5—6 | `excess_r5,excess_r20` | 个股复权收益减同窗口板块代理收益 |
| 7—8 | `atr20_ratio,sigma20` | ATR20/C_T；20 个复权日收益标准差 |
| 9—11 | `close_position,body_ratio,upper_wick_ratio` | (C−L)/(H−L)、(C−O)/(H−L)、[H−max(O,C)]/(H−L)；合法平价日分别 0.5/0/0 |
| 12—13 | `ma5_distance,ma20_distance` | C/含 T 的对应均线−1 |
| 14—15 | `high20_distance,high60_distance` | C/max(此前 L 日 H)−1，排除 T |
| 16—17 | `amount_ratio20,pullback_amount_ratio` | 第 4 节的两种成交额比率 |
| 18—19 | `turnover_rate,log_circ_mv` | 换手小数；log(1+流通市值元)，缺失/非法值为 NaN |
| 20—23 | `market_r1,board_r1,board_r3_prev,board_breadth` | 第 3 节市场统计；board_r3_prev 不含 T |
| 24 | `r20_prev` | C_T[-1]/C_T[-21]−1 |

训练样本权重每个信号日等权：当日 n 个联合已知样本，每行权重 1/n，再归一化至训练权重均值 1。校准同样按日等权，不能用大量候选的一日支配偏移量。

### 5.2 固定参数、样本与校准

分类 objective=`binary`，回归 objective=`regression`；两者共同参数：learning_rate=0.03、num_leaves=7、max_depth=3、min_data_in_leaf=200、max_bin=63、lambda_l2=20、seed=20261001、num_threads=4、deterministic=true、force_col_wise=true、verbosity=−1，固定 120 轮。feature_fraction/bagging_fraction=1、bagging_freq=0，不早停、不类别重采样。

每次拟合至少需要 2,000 个联合已知样本、126 个信号日期、50 个正类和 50 个负类。126 日校准窗口至少需要 500 个联合已知样本、40 个实际有样本的信号日期、20 个正类和 20 个负类。这些是本合同的技术最低值，未从 v2 结果选取；任一研究折不足则该模型版本不能替代规则，规则研究仍保留。

分类校准只调整 logit 截距：原概率裁剪至 [1e−6,1−1e−6]，求 b 使校准日等权的 `sigmoid(logit(p)+b)` 均值等于真实命中率。在 [−20,20] 二分 100 次；无可解或非有限输出则模型证据不足。回归偏移 `delta=weighted_mean(y−raw_prediction)`，score=raw_prediction+delta。权重和校准参数记录哈希。

评价时在本机制合格集合中先筛选 score>0，再按校准大涨概率降序、score 降序、代码升序冻结 Top5。没有正分则空仓，不放宽筛选。两种成本场景使用同一冻结队列；模型分数始终是 25bp 独立事件预测，不声称精确预测账户仓位收益。

双输出是两份原生 LightGBM 权重，避免新增库。每个年度、补充段及最终阶段有独立 fit_id 和训练上限；同一配方的多次时序拟合都计入试验账本，不将“最多三个版本”解释为只训练三个权重文件。

## 6. 事件标签、费用和日线执行代理

### 6.1 独立事件与账户交易分开

构建研究标签时，每个机制合格 signal_date+ts_code+stop_policy+cost_scenario 是一个独立事件，预算为 **10,000 元，包含买入费用**。不同信号的事件预算不共享，不用这些事件均值代替账户收益。账户交易按第 7 节真实共享现金和风险预算决定数量，另存交易身份。

股票最小数量沿现有 surge 政策：主板/创业板至少 100 股、步长 100；科创板至少 200 股、其后步长 1。交易使用分价与整数股，数量为满足现金、费用和手数的最大合法值。禁止出现不可支付成交或用零股数解决事件。

两个冲击场景分别计算有效买入价 `round(open×(1+bp/10000))` 与有效卖出价 `round(base_exit×(1−bp/10000))`，单位分。其含冲击价是研究现金流代理，不是交易所申报价；目标触发以 raw 价与从有效买价冻结的门槛比较。不得再在 fee_breakdown 重复扣冲击。

### 6.2 固定费用假设

| 项目 | 冻结费率 |
| --- | --- |
| 买卖佣金 | 成交额 0.03%，每边最低 5 元 |
| 买卖过户费 | 成交额 0.001% |
| 卖出印花税 | 成交额 0.05% |
| 冲击 | 每边 10bp 或 25bp，体现在有效价格；fee impact_ppm=0 |

使用现有 [费用 helper](../../../../src/mystery_quant/strategies/swing_policy.py) 的逐项分舍入。费率是全历史统一研究假设，不代表 2016—2026 每个时期的法定税费或券商实际账单。首轮不据历史税率另开参数搜索；报告必须保留 `fee_basis=fixed_research_assumption`。

买入现金支出为有效价×数量＋买入佣金＋过户费；卖出现金流为有效价×数量−卖出佣金−过户费−印花税；已解决净收益为卖出现金流/买入现金支出−1。

### 6.3 冻结意图、开盘资格与退出顺序

T 冻结排名和止损。D1 仅从开盘事件读取 open/pre_close、当日限价、开盘停牌和风险证据；gap 为 open/pre_close−1，必须在 [−0.02,0.02] 内。开盘位于或超出任一限价、已知 ST/开盘停牌则拒绝；证据缺失为 entry_unknown。不能用当天 high/low/close、全天成交量或最终盈亏判断能否买入。

日内停牌的披露时点无法由 daily 证明。能从现有 suspend_timing 判断开盘状态时按该证据代理；无法判断则未知。成交后发现日内执行信息缺失，保留事件与持仓，不回头删除已记录买入。

开盘事件保存 evidence_as_of 与 evidence_basis。历史当日限价、ST 和定时停牌记录若没有真实发布时间，只能标记 `daily_proxy_assumption`，不得宣称其当年盘前发布时间已验证；能明确仅在盘后获知的记录不能用于当日开盘决策。公司行为的盘后发现应阻断后续未证实的现金/权益核算，不用盘后因子变化重新筛掉当天已冻结的买入意图。

持仓日内按以下顺序处理：

1. D1 只登记收盘估值和描述性入场日触价；任何止盈/止损都不能卖出新买股份。
2. D2 起先处理实际开盘：开盘≤止损则以开盘为退出基价；开盘≥目标则以开盘为退出基价。开盘卖出先检查已知停牌、下限价与公司行为。
3. 开盘未触发时，再消费独立的当日日线 bar 事件。单独触及止损用止损价，单独触及目标用目标价；同时触及则主代理先止损，并标记 intraday_order_ambiguous。
4. 当天开盘/日内停牌证据不足，或日线无法证明对应卖出可行时，保留 exit_unknown/exit_blocked。止损或时间卖出基价≤当日跌停价时视为受阻；不得按跌停价自动解决。
5. D4 无较早退出则使用预先安排的尾盘卖出代理，基价为 D4 close；该计划在入场时已定，不是看完 D4 再决定。仍须检查尾盘执行证据与限价。
6. D4 受阻后保留仓位与原退出意图，之后每个已观察交易日尝试开盘退出。延期只因受阻，不能解释为主动延长持有期；延期收益不得回填为原 D4 标签已知。

日线触价不证明挂单先后或排队成交。另重放同日双触价先止盈敏感性，保持同一信号队列和政策，报告其账户路径；它不是新的可选配方，也不能用于选优。主代理不能声称是严格损失下界。两种顺序结论相反时降为证据不足。

已有 [OpenEvent 与政策](../../../../src/mystery_quant/strategies/swing_policy.py)保留开盘字段边界。新增 v2 日线 bar 事件由执行入口在开盘决策完成后消费，不向 OpenEvent 增加当天高低收；不改变旧 [run_account](../../../../src/mystery_quant/backtest/engine.py) 的含义。

### 6.4 标签和状态

至少保存 `entry_day_target_touch`、`sellable_window_target_touch`、`target_before_stop_proxy`、`next_day_close_limit`、`intraday_order_ambiguous`、`net_return` 及每项可知日。

可卖窗口触价独立观察 D2—D4：任何已知日 high 达标则 true；只有完整三个可卖日都有效且未触及才是 false；否则 unknown。即使政策已提前退出，也观察固定窗口并明确该标签不是实际获利。政策止盈代理仅由 target_gap/target_touch 退出原因确定，与独立触价分别报告。

| 执行状态 | 数值与处理 |
| --- | --- |
| `resolved_proxy` | 已知入场和退出代理现金流，保存净收益 |
| `not_bought` / `insufficient_lot_budget` | 已知未买入；净收益空，不伪造成零收益交易 |
| `entry_unknown` | 资格或入场证据未知；净收益空 |
| `exit_blocked` / `exit_unknown` | 已买未解决，继续占仓和估值；净收益空 |
| `corporate_action_unknown` | 不能确定真实股份或现金权益；净收益空，保留买入记录和持仓 |
| `right_censored` | 数据末端没有完整观察或退出；净收益/标签按各自可知状态保存 |
| `pending` | 缺少下一市场日，尚未执行意图；不猜成交 |

入场至实际退出/末端之间发现 adj_factor 变化时，不按因子放大股份、编造分红或用复权价格交易；登记公司行为未知。退出之后的公司行为不影响已退出交易现金流；固定触价窗口的标签仍按其自身观察范围检查。JSON 未知为 null，CSV 未知为空，布尔 false 不能代表 unknown。

## 7. 共享资金账户与风险控制

### 7.1 冻结账户限制

| 项目 | 值与口径 |
| --- | --- |
| 初始资金 | 50,000 元现金；无融资、利息或新增资金 |
| 同时持仓 | 最多 2 只，未知/受阻仓位也占用名额 |
| 每日新仓 | 最多成功买入 1 只；已有持仓不加仓 |
| 单仓投入 | 买入现金支出含费用≤前一收盘 NAV 的 25% |
| 总投入 | 既有持仓前一收盘标记价值＋本次含费支出≤前一收盘 NAV 的 50%；约束买入时点，不因涨价强制卖出 |
| 单笔计划风险 | 按触发止损价及该场景卖出费用/冲击估算，≤前一收盘 NAV 的 1% |
| 回撤停止 | 收盘 NAV 相对历史峰值回撤达到 10%，本次运行永久停止新开仓，继续退出和估值 |
| 同日资金回用 | 当天所有卖出资金只能从下一交易日起供新买入使用；新仓仅使用隔夜现金 |

这些值必须显式传入 v2 类型，不能采用现有 AccountLimits 的四仓、20%、80%、每日两仓默认值。无已知有效前一日 NAV 时停止新仓，不用未来估值补资格。单仓和风险限制取更紧者，保证现金非负。

对数量 q 的计划风险定义为 `buy_cash(q)−sell_cash_at_stop(q)`，包括两边费用和冲击。取满足现金、单仓、总投入、风险和手数的最大数量；不足最小手数则记录拒绝。止损估算不保证跳空、跌停或停牌时的实际损失上限。

### 7.2 冻结队列与日内现金流

T 日 Top5 队列在 D1 按 rank 升序尝试。已持有、已知开盘拒绝、未知入场或预算不足都记录状态，再尝试下一名；只依据开盘已知信息，最多一个成功新仓。队列外不递补，不按当日高低收重新排名。

这一点是 v2 的明确新政策：v1 报告中的“不递补”保留为历史事实。各规则与模型使用相同 v2 执行器，改变执行政策不冒充旧策略收益修复。

先处理既有开盘退出，再处理新买入；买入预算仍不增加当日卖出现金。之后处理日线代理退出，最后计收盘 NAV 和回撤。账本必须保存成交、费用、现金变化、被冻结但未消费的隔夜买入预算、拒绝原因和逐日仓位。

### 7.3 估值、尾部与硬限制

NAV 为现金＋实际记录股数×当日 raw 收盘价；mark_quality 分 current、stale_valuation、unknown。缺收盘时可展示最后已知 raw 标记，但标记 stale，不释放仓位；股份/权益未知时不能声称真实 NAV 已解决。

半年末未退出且当前估值已知的正常持仓可以计入 NAV，同时列示未实现盈亏、占仓和未成熟标签。未知估值或公司行为可能改变收益/回撤门槛时，结论为证据不足。D4 受阻的旧仓不能因换年度、评价段结束或报告发布被当成卖出。

分别输出每个年度段、补充段和最终半年完整账户。年度独立启动不把前段期末仓位转移到下一段，也不把其估值现金化为成交记录。最终指标是半年总收益和日线最大回撤；不以短窗口年化收益作验收门槛。

## 8. 研究选择、匹配基准和最终验收

### 8.1 研究期选择顺序

规则合格要求：八个完整年度证据齐全；25bp 年度收益至少五段>0；10bp 与 25bp 年度收益中位数各自>0；所有年度段两种成本最大回撤≤10%。未知路径可能改变条件时，记录证据不足，不删除该段。现金空仓段收益为真实账户零，不能算盈利段。

每个机制在合格规则中按以下次序选一个：25bp 八年收益中位数降序、2026 补充段 25bp 收益降序、八年汇总可卖触价命中率降序、八年最大回撤升序、recipe_id 升序。任一必要排序指标未知且无法确定赢家时，该机制不选出候选。

模型版本必须自身满足同样年度门槛，且对所选规则在相同八段的 25bp 收益中位数严格提高、汇总可卖触价命中率不下降，才替代规则。命中率按各自已买且标签已知事件汇总，并同时报告不同分母；未知可改变比较时不替代。未达到替代条件仍保留规则，不改模型参数。

三个机制留下的规则/模型按同一排序选出唯一最终配方。补充段只参与明确的第二排序项，不再另设选优窗口。没有候选则 `freeze_status=no_candidate`，结论按失败或缺证归因，结束本轮；不运行 `final`。

### 8.2 匹配基准

基准评估的是相同信号时点和股票风险条件下的**可卖窗口大涨概率**，不冒充账户收益基准。账户绝对收益另与不计息现金比较。

每个 T 先用全部公共合格股，在各板块内按过去 20 日成交额中位数、sigma20 各分五组；按值升序、代码升序稳定排名，分组为 `floor(5×(rank−1)/n)`，最大组号 4。与实际策略入选股匹配相同 board、liquidity_bin、volatility_bin，排除本策略 T 日 Top5 股票。

在匹配池按 SHA-256(`20261001|T|strategy_ts_code|control_ts_code`) 升序固定选最多 10 股，哈希并列按代码。选择在 T 冻结，不查看 D1 或收益；不扩展分组、不换种子、不以结果补选。池为空保留 matching_missing。

只有策略实际买入后，该组进入账户成交对应的基准统计。每个控制独立重放同一 gap、目标、止损类别、D1 禁卖和 D4 期限，用该策略交易的买入预算上限及相同前一 NAV 风险上限决定股数；ATR 类别采用控制自身 T 日 ATR。控制不共享组合资金，不将十股事件均值称为可交易账户。

控制的未买入、未知和触价分母均保存。已知未买入不产生虚构零收益，也不进入已买触价分母；已买且触价已知的控制形成该日期的基准命中率。缺少有效匹配或未知控制不能悄悄删去策略买入日期。

### 8.3 五日块置信区间

点估计报告策略和控制各自已知命中率、配对日期均值差、原始/配对分母和所有缺口。正式统计按实际买入日期排序，每日最多一个策略新仓，因此配对单位为买入日期。

为处理未知，另计算不利边界：策略已买但触价未知计入命中率下界的分母、暂作未命中；控制已买但触价未知和入场是否发生未知，按可能买入且命中计算上界。某日全部控制已知未买入或无匹配时，基准上界取 1，并标记缺少可比证据。这只是验收边界，不给未知事件写 false 或数值收益。

当日不利差为“策略触价下界−匹配控制触价上界”。使用 NumPy PCG64(seed=20261001)，从连续 **5 个买入日期**的非循环块中均匀有放回抽取，拼到原日期数并截断；不要求这些买入日期是相邻市场日。共 2,000 次，每次计算日期等权平均差。双侧 95% 区间为 2.5%/97.5% 分位数，线性插值；下界必须严格>0。

同时输出仅已知配对数据区间与不利边界区间，正式验收使用后者。区间不足、无法建立可解释边界或未知可能反转结论时，判为证据不足。该区间支持固定历史比较，不能消除已见窗口污染或证明未来成交。

### 8.4 最终半年联合门槛

| 门槛 | 要求与分母 |
| --- | --- |
| 账户收益 | 10bp/25bp 分别严格>0；含所有现金、已知持仓估值和费用 |
| 最大回撤 | 两种场景各自≤10%，依据完整逐日 NAV |
| 已解决交易 | 两种场景各自≥50，必须有已知买卖现金流 |
| 买入日期 | 各场景上述已解决交易涉及≥40 个不同 entry_date |
| 大涨次数 | 各场景已解决交易中 sellable_window_target_touch=true 的数量≥10 |
| 相对优势 | 两种场景各自命中率高于匹配基准，五日块不利边界 95% 区间下界>0 |
| 执行敏感性 | 双触价另一顺序不反转联合验收结论；不用于选择结果 |
| 可判定性 | 来源、现金和状态守恒；缺口不改变上述条件，否则证据不足 |

样本条件不足、区间包含零或缺口不可判定，结论为 insufficient_evidence。具备可判定证据但收益、回撤或相对优势明确不满足时为 research_rejected。全部满足才是 historical_proxy_passed；recommendation_ready 始终 false。

最终 `final` 只消费唯一冻结配方及固定训练上限，不能计算其余配方的最终段收益供替换。完成后 `review` 只复核已保存输出，不重训、不查看其他策略最终收益。通过后的未来观察另立合同；失败或缺证也保存报告并结束。

## 9. 工程接口、产物与可恢复运行

### 9.1 现有边界与新增接口

V2-1 已提供 `SurgeV2Contract`、`audit_surge_v2_inputs` 及 CLI audit；V2-2 已实现纯计算与 CLI build；V2-3 已提供 `fit_surge_v2_models`、`run_surge_v2_study` 及 CLI study。V2-4 已提供 study 只读复核与冻结，V2-5 已提供 run_surge_v2_final，V2-6 已提供 review_surge_v2_final，不更改 v1 常量与语义。冻结合同同时保存结构化参数与 V2-0 第 1—9 节原文快照；快照中的接口状态属于制定时点，不表示当前运行状态。

| 所在层 | 职责/类型（阶段状态见正文） | 输入与输出边界 |
| --- | --- | --- |
| selection | `SurgeV2Contract`、时序切分、冻结队列 | 纯配置与日历；合同 JSON、splits、候选；不访问数据库 |
| dataset | `audit_surge_v2_inputs`、`build_surge_v2_dataset` | 注入 DataRepository；按月字段/观测校验、源摘要、CSV；只读 raw |
| factors | v2 特征和质量计算 | 已验证 raw 帧与日历→24 列特征和有效性；无模型/账户依赖 |
| strategies/dataset | `SurgeV2BarEvent`、v2 政策与独立事件标签 | 冻结参数、typed open/bar→事件与标签；费用复用现有 helper |
| backtest | `run_surge_v2_account` | 冻结候选、开盘/后续日线事件→订单、成交、现金账、NAV；不读数据库 |
| model | `fit_surge_v2_models` | 研究 CSV、切分与固定参数→原生权重、校准和冻结预测 |
| research | `run_surge_v2_study`、`freeze_surge_v2_recipe`、`run_surge_v2_final`、`review_surge_v2` | 显式产物身份→研究、冻结、单配方最终段、只读审核 |
| CLI | `research surge-v2` 子命令 | 参数校验、工作流装配、进度、日志和退出码；不复制计算 |

公共长工作流保留可选关键字 `progress: ProgressCallback | None = None`，库调用不强制 UI；CLI 的手动作业统一装配监控。拟合回调使用 LightGBM 每轮结束事件，不为 tqdm 新增训练依赖。

优先复用 repository、fee_breakdown、现有账本类型和 [进度事件](../../../../src/mystery_quant/utils/progress.py)、[CLI 展示器](../../../../src/mystery_quant/cli/presentation.py)。v2 分价/手数政策与日线执行器独立于 v1；不从 v1 私有常量导入新的可调合同。

### 9.2 目录与最低产物

所有派生文件位于 `outputs/surge_peer_v2/<research_id>/`。ID 仅接受字母、数字、下划线、连字符，禁止路径分隔与 `..`；不接受外部 output_root。日志也位于本次运行 `logs/`，不会提交 Git。

| 目录 | 最低内容 |
| --- | --- |
| `audit/` | contract.json、manifest.json、calendar.csv、source_summary.csv、coverage.csv、source_hashes.csv；字段/分区/暖启动/时点披露 |
| `build/` | manifest.json、splits.csv；months 下研究特征、quality、24 组候选和独立 events CSV.gz；研究日期截止≤03-10 |
| `study/` | manifest.json、trial_ledger.csv、rule_summary.csv、model_summary.csv、selection.json；各配方/折次/场景账本、NAV、匹配控制、权重和校准 |
| `freeze/` | manifest.json、frozen_recipe.json、selection_audit.md；选中模型的最终研究期重拟合权重及校准，或 no_candidate 决策 |
| `final/` | manifest.json、metrics.json、audit.md；唯一配方的最终 features、predictions/candidates、events、controls、orders、fills、cash_ledger、positions、daily_nav、bootstrap 和敏感性输出 |
| `review/study/`、`review/final/` | 各自 manifest.json、verification.json、audit.md；只读源/输出身份、计数与结论核验，阶段间互不覆盖 |
| `logs/` | 每次调用独立 `<stage>-<attempt_id>.log` |
| `.work/` | 失败/中断保留的阶段检查点；不作为已完成研究结果消费 |

事件标签主键为 signal_date+ts_code+stop_policy+cost_scenario，来源和合同版本另列；配方候选通过键引用事件。账户交易带 recipe_id、segment_id、cost_scenario、order_id/trade_id 和买入/退出日期，不把账户和独立事件按“同一收益”合并。

核心表保存：

- 候选：T、股票、机制、配方、score、rank、feature_status、冻结时间/身份；包含空队列日期。
- 事件：预算、数量、有效价、各项费用、entry/exit 状态与原因、标签及可知日；未知不补零。
- 账户：意图、订单尝试、成交、费用、现金变化、占仓、mark_quality、NAV、峰值、回撤、暂停新仓标志。
- 试验账本：全部 24 个规则和条件触发/跳过模型，配方、折次、训练/校准日期、样本、父来源、代码哈希、运行状态和研究结论；失败与空样本也登记。
- 匹配/统计：分组、控制排序哈希、T 冻结成员、尝试状态、日期差、已知与不利边界、块长度、次数、种子、区间、最终分母。

### 9.3 来源链与发布

audit 按数据表、消费字段、主键排序、月份/分段建立规范化内容 SHA-256。数值非有限转显式 null，日期 ISO，UTF-8 JSON 行按固定字段顺序编码；分区观测单独哈希。覆盖整个固定历史与最终区间的源摘要可以读取最终 raw 以校验身份，但不生成最终特征、标签或策略指标。

`source_root_sha256` 是排序的消费字段/块摘要及分区观测摘要清单的 SHA-256，不能称为数据库全文件哈希。保存库路径、文件大小/时间和 WAL 是否存在等非敏感身份；audit 前后或后续重读出现变化时，重新校验消费块，内容不符即停止，不自动回补。全历史源身份核查属于手动作业。

每份阶段 manifest 至少记录 contract_id/revision、research_id、cutoff、contract_sha256、source_root_sha256、相关代码哈希、父 manifest 路径及 SHA-256、开始/完成时间、execution_status、evidence_level、research_verdict 和输出文件大小/SHA-256。manifest 不将自身纳入文件哈希形成循环；父阶段引用它的文件哈希。

frozen_recipe.json 保存唯一 recipe_id、全部参数、排序、执行/账户/费用、特征顺序、模型与校准身份、切分和最终门槛。freeze manifest 记录 `freeze_status` 和 `frozen_recipe_sha256`。final 启动前核验完整父链，且 `--frozen-sha256` 与文件、manifest 三者一致；只读消费冻结模型，不能在 final 中改权重。

阶段先在同级临时目录写齐并校验，再发布最终目录；已有已完成阶段拒绝覆盖。逐月检查点先写临时块再原子发布，记录对应源/合同/代码/父哈希。异常不留下貌似完成的阶段 manifest；保留 `.work` 的可恢复身份和已完成块，临时半块不作为 checkpoint。

`--resume` 只用于 audit/build/study/final 的未完成同一语义运行，必须校验全部身份，仅跳过已确认完整块。账户恢复需要精确保存现金、全部持仓/订单、日历索引、峰值、暂停状态和隔夜预算，重放结果应等于不间断运行。模型训练中断在下一次从该未完成 fit 的第 1 轮重做；完整权重校验后才跳过。final 完成后不能以 resume 再运行另一配方。

### 9.4 日志、进度和退出码

CLI 复用 WorkflowProgressReporter，Loguru 控制台 sink 经 tqdm.write。阶段至少覆盖源校验、月份、候选/标签、规则配方×段×场景、模型 fit/轮次、回放交易日、匹配/重采样和发布。ProgressUpdate 包含 task/stage/completed/total/unit/detail；成功完成工作单元后才计数，恢复计数从已校验块开始，不能提前显示完成。

Loguru 记录 research_id、attempt_id、合同/来源/冻结身份、阶段开始、完成单位、阶段耗时、总耗时、输出路径及脱敏错误码/异常类型。长时间读数和写块期间展示活动状态与已完成分块；不能把未知百分比填成 100%。不打印 token、配置全集、任意异常正文、局部变量或输入整行。

`--log-file` 为必填手动作业接口，仅允许本 run 的 logs 下，父目录创建后独占打开，已有日志拒绝覆盖。回收本次文件 sink，不移除其他调用持有的 sink；正常、异常和 Ctrl+C 都关闭进度条及流。成功发布返回 0；工程错误返回 1；参数/身份冲突返回 2；人工中断返回 130。策略未通过或证据不足若报告完整保存，仍返回 0，必须读取 research_verdict，不能用退出码替代研究通过。

## 10. 实现任务卡与验收门槛

### V2-0：审计和合同

- 本轮只新增本开发合同和研究审计。读取保存证据与中短 metadata，核对字段、历史状态、日期和公式。
- 完成标准：两份文件互链、收益目标与 24 组预算一致、待实现接口醒目标记、作业分工与停止条件完整。
- 不运行真实构建/训练/回测，不修改旧产物；标准检查和 393 项测试引用历史身份，不能记为本轮重新通过。

### V2-1：输入与来源身份

- 实现层：selection 的专用合同、dataset 的 v2 读数工作流，CLI audit 入口；复用 DataRepository，不在 research/model 直接连库。
- 输入：固定日期、注册 raw、分区观测；输出：audit 目录与来源链、calendar、coverage 和质量漏斗。
- fake 验收：临时 DuckDB 的主键/重复键、空响应/缺观测、ST 早期无行、未知停牌、历史股票池、精确快照、源内容变化与 cutoff 拒绝。
- 交付：离线通过后提供全历史 audit 命令，由用户手动运行；逐股覆盖未完成前不得声称输入验收通过。

### V2-2：特征、标签与账户代理

- 实现层：factors/strategies/dataset 的 v2 专用计算，backtest 的独立日线代理入口；账本可复用，旧 engine/v1 行为保持兼容。
- 输出：研究月度 features/quality/events/candidates，固定 splits，含费账户、匹配控制与统计纯函数；不消费最终段标签。
- fake 验收：手算 H1/H2/H3、端点/ATR/百分位、平价日、单位、未来扰动、跨边界标签、gap、D1 禁卖、跳空/双触价/跌停/延期、公司行为、预算与现金守恒、未知估值和期末持仓。
- 关键验证：即使先卖后买，也不能使用当天卖出资金；Top5 开盘递补只能使用开盘字段；单仓/总投入/1% 风险和 10% 暂停在边界值正确。
- 交付：可控合成验收由代理执行；完整 build 手动运行。源码进入日常流程前必须确认研究未自动加入 run。

### V2-3：24 组研究与条件模型

- 实现层：model 固定双输出，research 的 study 编排与试验账本，CLI study。
- 输出：全部规则/模型/跳过原因、八年度和补充段结果、模型校准/权重、账户/控制指标与 selection.json。
- fake 验收：24 个 ID 恰好一次；日期等权、训练/校准清除交叉标签、最低样本、校准截距/偏移、冻结筛选、并列排序；没有规则合格时不训练模型。
- 小样本 LightGBM 验证参数和训练语义，禁止用真实权重替代合成验收；完整 study 统一手动运行。
- 停止：来源或计数不守恒即工程失败；规则全不合格/缺证时保存结果，不追加搜索。

### V2-4：选择与冻结

- 实现 deterministic freeze：核验 study，按第 8 节排序；最多一个最终配方，或 no_candidate。
- 模型被选中时，在固定研究边界重拟合双权重并校准后冻结；该拟合若预计超过 10 分钟或无法估计，由用户运行 freeze 命令。选择和身份复核可由代理执行。
- fake 验收：规则/模型替代条件、全部并列次序、未知不能决定赢家、父链不一致、已有目录、最终模型禁止读 03-11 以后标签。
- 完成标准：冻结文件与模型哈希可独立核验；no_candidate 运行不创建可供 final 消费的假配方。

### V2-5：最终半年

- final 验证冻结 SHA 后，经 dataset 生成最终段数据，模型或规则仅预测唯一配方，重放两成本和双触价敏感性，写联合结论。
- fake 验收：只消费一个配方、训练权重不变、127 日边界、09-04 成熟/之后删失、缺下一交易日、期末不清仓、统计零样本、现金暂停和未知不利边界。
- 完整最终段命令由用户手动运行。首次已完成 final 不覆盖、不换候选重试。

### V2-6：只读复核与最终审计

- review 仅消费保存的 manifest/CSV/JSON/权重身份；核对来源链、冻结排名、订单/成交/现金/NAV、状态漏斗和门槛重算。
- 使用仓位数/交易数/日期数等明确分母；不同成本先分别报告，再配对共同交易并记录独有状态，不将差值叫纯手续费贡献。
- 更新独立结果 audit.md，保留 v1 历史原件。通过也只进入待制定的未来观察阶段；没有自动推荐、模型晋级或清理。
- 中短只读复核代理执行；全文件哈希或大规模指标重算预计超过 10 分钟/无法估计时提供手动 review 命令。

### 后续功能修改标准检查

按下面顺序执行；中短离线作业由代理完成，预计超限的全套作业提供带日志和退出码检查的手动命令，并分别记录。

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

不新增只复述实现的测试。需要行为反例证明时点、状态、现金或恢复正确性；进度启用/关闭的业务输出应一致。功能实现时同步 README 用法和当前架构入口，但不把本合同的计划接口提前描述为现有功能。

## 11. 手动作业接口与 PowerShell 命令

### 11.1 分工和 CLI 合同

**预计超过 10 分钟，或无法可靠估计耗时的作业，由用户手动运行；中短、可控离线作业可由开发代理直接执行。** 全历史扫描、构建、24 组研究、模型拟合默认手动。完整 final 提供手动命令。检查点和结果只核验，不自动触发下一研究阶段。

所有长研究命令默认开启 tqdm 和 Loguru，不能因缺 `--progress` 静默关闭。后续若新测试套件预计超限，也交付进程级 tqdm/Loguru 的手动包装命令，不能直接启动并等待超时；应用研究命令的监控按第 9.4 节验收。

**`audit/build/study/review --scope study/freeze/final/review --scope final` 已实现。** 不执行真实长任务；按 audit→人工复核→build→人工复核→study→review study→freeze→final→review final 分阶段手动运行。各阶段支持 `--progress/--no-progress`，默认开启进度。

| 子命令 | 输入/选项 | 发布目录与前置条件 |
| --- | --- | --- |
| `audit` | `--research-id`、`--cutoff 2026-09-10`、`--log-file`、可选 `--resume` | audit；只读扫描，冻结合同、日历、消费块来源 |
| `build` | `--research-id`、`--log-file`、可选 `--resume` | build；audit 完成且源身份匹配，仅研究段 |
| `study` | `--research-id`、`--log-file`、可选 `--resume` | study；build 已验收，固定规则和条件模型 |
| `freeze` | `--research-id`、`--log-file` | freeze；study 已只读复核；必要时重拟合最终研究期模型，原子冻结 |
| `final` | `--research-id`、`--frozen-sha256`、`--log-file`、可选 `--resume` | final；freeze_status=frozen，三方冻结 SHA 一致 |
| `review` | `--research-id`、`--scope study或final`、`--log-file` | review/对应 scope；只读复核已完成阶段，不触发新研究 |

audit 的 ID 创建日志根后仍可运行；拒绝的是已完成 audit 目录，而非含本次 logs 的运行根。其他命令必须检查 audit/contract 和父 manifest。CLI 自身重新检查消费文件、代码和冻结身份，PowerShell 检查只是前置提示。

### 11.2 建立唯一运行身份和阶段函数

在仓库根目录 PowerShell 运行下列准备代码。保留输出的 research_id；每个阶段只单独调用，不把 final 与研究串成无人检查的流水线。

```powershell
Set-Location -LiteralPath 'G:\02. Project Folder\mystery_quant'
$ErrorActionPreference = 'Stop'
$researchId = 'surge-v2-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
$runDir = Join-Path 'outputs/surge_peer_v2' $researchId
$logDir = Join-Path $runDir 'logs'
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
Write-Host ('research_id=' + $researchId)

# 先确认 audit 接口存在；其余阶段须等待对应代码交付。
& uv run --no-sync mystery-quant research surge-v2 --help
if ($LASTEXITCODE -ne 0) { throw 'surge-v2 CLI 尚未就绪；停止运行。' }

function Invoke-SurgeV2Stage {
    param(
        [Parameter(Mandatory = $true)]
        [ValidateSet('audit', 'build', 'study', 'freeze', 'final', 'review')]
        [string]$Stage,
        [ValidateSet('study', 'final')]
        [string]$Scope = 'final',
        [switch]$Resume
    )
    if ($Resume -and $Stage -notin @('audit', 'build', 'study', 'final')) {
        throw '该阶段不支持 --resume。'
    }
    $auditManifest = Join-Path $runDir 'audit/manifest.json'
    if ($Stage -ne 'audit') {
        if (-not (Test-Path -LiteralPath $auditManifest -PathType Leaf)) {
            throw '缺少已完成 audit manifest。'
        }
        $auditIdentity = Get-Content -LiteralPath $auditManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($auditIdentity.research_id -cne $researchId -or
            $auditIdentity.contract_id -cne 'surge_peer_v2' -or
            $auditIdentity.cutoff -cne '2026-09-10' -or
            $auditIdentity.execution_status -cne 'completed') {
            throw 'audit 身份或完成状态不匹配。'
        }
        $contractPath = Join-Path $runDir 'audit/contract.json'
        $actualContractHash = (Get-FileHash -LiteralPath $contractPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualContractHash -cne $auditIdentity.contract_sha256) {
            throw '合同文件 SHA-256 不匹配。'
        }
    }
    $attemptId = (Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    $logPath = Join-Path $logDir ($Stage + '-' + $attemptId + '.log')
    if (Test-Path -LiteralPath $logPath) { throw '日志路径已存在。' }
    $surgeArgs = @('run', '--no-sync', 'mystery-quant', 'research', 'surge-v2', $Stage,
        '--research-id', $researchId, '--log-file', $logPath)
    if ($Stage -eq 'audit') { $surgeArgs += @('--cutoff', '2026-09-10') }
    if ($Stage -eq 'review') { $surgeArgs += @('--scope', $Scope) }
    if ($Resume) { $surgeArgs += '--resume' }
    if ($Stage -eq 'final') {
        $freezeManifest = Join-Path $runDir 'freeze/manifest.json'
        $freezeIdentity = Get-Content -LiteralPath $freezeManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($freezeIdentity.research_id -cne $researchId -or
            $freezeIdentity.freeze_status -cne 'frozen' -or
            $freezeIdentity.contract_sha256 -cne $auditIdentity.contract_sha256 -or
            $freezeIdentity.source_root_sha256 -cne $auditIdentity.source_root_sha256) {
            throw '没有身份一致的唯一冻结配方；停止 final。'
        }
        $frozenPath = Join-Path $runDir 'freeze/frozen_recipe.json'
        $actualFrozenHash = (Get-FileHash -LiteralPath $frozenPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualFrozenHash -cne $freezeIdentity.frozen_recipe_sha256) {
            throw '冻结配方 SHA-256 不匹配。'
        }
        $surgeArgs += @('--frozen-sha256', $actualFrozenHash)
    }
    & uv @surgeArgs
    $stageExitCode = $LASTEXITCODE
    Write-Host ('stage=' + $Stage + ' exit_code=' + $stageExitCode + ' log=' + $logPath)
    if ($stageExitCode -ne 0) { throw ('阶段失败或中断，exit_code=' + $stageExitCode) }
}
```

### 11.3 按阶段交接

第一步，全历史来源/覆盖扫描；完成后先核验 audit，不自动回补缺口：

```powershell
Invoke-SurgeV2Stage -Stage audit
```

第二步，研究段构建；仅在 V2-2 离线验收、audit 复核完成后执行：

```powershell
Invoke-SurgeV2Stage -Stage build
```

第三步，build 完成并人工复核后运行固定预算研究，完成后提交 research_id、退出码和日志给代理核对；study 只读复核在 V2-4 提前交付；此处执行 scope study：

```powershell
Invoke-SurgeV2Stage -Stage study
Invoke-SurgeV2Stage -Stage review -Scope study
```

第四步，选择和冻结；规则身份冻结可由代理执行，包含模型重拟合或耗时不明时由用户手动执行。CLI 必须消费通过的 review/study/verification.json，工程核验失败不能冻结：

```powershell
Invoke-SurgeV2Stage -Stage freeze
$freezeDecision = Get-Content -LiteralPath (Join-Path $runDir 'freeze/manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('freeze_status=' + $freezeDecision.freeze_status)
# no_candidate 表示本轮停止；不要继续 final 或调整参数。
```

第五步，只有 freeze_status=frozen 时才运行唯一配方最终半年，然后执行最终只读复核；真实任务由用户手动运行：

```powershell
Invoke-SurgeV2Stage -Stage final
Invoke-SurgeV2Stage -Stage review -Scope final
$finalMetrics = Get-Content -LiteralPath (Join-Path $runDir 'final/metrics.json') -Raw -Encoding UTF8 | ConvertFrom-Json
Write-Host ('research_verdict=' + $finalMetrics.research_verdict)
Write-Host ('recommendation_ready=' + $finalMetrics.recommendation_ready)
```

中断恢复先重新载入上述函数，并使用原 ID，不生成新 researchId、不复用日志。以下示例中的 ID 必须替换成自己保存的 ID：

```powershell
$researchId = 'surge-v2-原运行ID'
$runDir = Join-Path 'outputs/surge_peer_v2' $researchId
$logDir = Join-Path $runDir 'logs'
# 只对对应未完成阶段使用；CLI 会验证 checkpoint 和身份。
Invoke-SurgeV2Stage -Stage build -Resume
```

最后提供 research_id、阶段、退出码和日志相对路径供复核。退出码 0 仅表示运行完成，是否符合目标必须读取 verdict 和审核报告。

## 12. V2-0 文档验收与交付记录

V2-0 当轮核对两份新文档的 UTF-8、相对链接、Markdown 代码块、保存汇总与验证 JSON 的数字、公式窗口长度、日期成熟边界、24 组组合、CLI 计划身份及现有分层/监控接口。PowerShell 代码块只做语法解析，不执行其中未来命令。

V2-0 的真实证据引用 v1 已保存结果和用户 2026-09-30 手动工程复核。当时 repository 的短只读查询只确认日期边界、交易日及分区观测，不称为全历史逐股覆盖验收。旧 393 项测试为历史通过记录；V2-0 纯文档不重跑四项功能检查或真实诊断。

V2-0 交付分别报告：新增审计/开发合同；文档核验；引用的真实历史证据；当时待实现的 V2-1 至 V2-6。当前没有 v2 策略收益或有效性结论。派生证据只留 outputs；未经本次明确要求不 commit 或 push。

> 第 13—18 节为各阶段交付时点记录；其中“未运行”“尚未实现”和测试数量只描述当时状态。2026-10-05 的运行状态以第 19 节及其链接原件为准。

## 13. V2-1 输入审计交付

入口：`research surge-v2 audit --research-id ID --cutoff 2026-09-10 --log-file PATH [--resume] [--no-progress]`。仅允许本次 run 的 logs 路径，已有日志和已完成 audit 拒绝覆盖；未完成目录须显式 resume。

每月输出 quality/coverage/funnel，审计根输出合同、日历、源摘要、块哈希、覆盖汇总和 disclosures。逐股质量以当日 daily 行为准；61 个市场日窗口不按个股缺行压缩，基础信息仅精确快照名称，ST/停牌无记录须有已知分区观测才推断 clear。原始非键缺失和非法值记录并继续，缺键/重复键/schema 冲突停止。source_root_sha256 是消费字段及分区观测块清单哈希，不是数据库文件哈希。

工程发布为 completed，覆盖不足为 gaps_recorded，research_verdict 始终 pending。日历核对固定边界、127 个最终市场日和两个 D4 日期，不推测缺失交易日；扫描完成不能等同供应商验收。冻结来源/代码/日历和块文件身份变化时拒绝恢复；发布仅复制完整校验产物，失败半块保留在 .work。

真实全历史 audit 尚未执行。离线验收使用 fake repository、合成数据和临时 DuckDB，真实输入验收须用户运行第 11 节 audit 命令后单独复核。后续阶段及研究有效性仍待交付。

历史全套 pytest 耗时 559 秒，加上新增 V2-1 离线测试预计超过 10 分钟。按第 11.1 节，代理执行三项静态检查及 V2-1/受影响模块离线回归；完整 pytest 通过 `scripts/check_surge_v2.py` 手动包装器交付，命令见 README。包装器按标准顺序执行四项检查，提供 tqdm 进程活动、Loguru 阶段日志和退出码，不执行任何真实研究阶段。

2026-10-01 离线结果：`ruff check .`、`ruff format --check .`、`mypy src` 按顺序通过；`pytest tests/test_surge_v2_inputs.py tests/test_surge_data.py tests/test_repository_contracts.py tests/test_cli_contracts.py` 为 **50 项通过，168.85 秒**，其中 V2-1 新增 28 项。覆盖缺键/重复键/schema、非法非键值、精确快照、历史股票池、市场日窗口、来源哈希、全日期合成扫描、连续/恢复一致、半块/孤块、来源变更、日志路径与退出码、进度开关及既有入口兼容。文档 UTF-8/相对链接、PowerShell 示例语法和 audit CLI 帮助已核对。完整 pytest 仍待上述手动命令运行，不将 50 项回归记为全套通过。

## 14. V2-2 纯计算与研究构建交付

V2-1 发布提交为 `e2ab5a934485fac14e10ae52968d8b8777a63cef`，已推送 `origin/surge-peer-v1-engineering-closeout`，同时发布此前的文档提交 `6293b27`；远端无分叉，未强制推送。以上 50 项和三项静态检查是该发布时点的验收事实。V2-2 改动保留工作树，供审阅后另行发布。

新增纯入口：`factors.surge_v2_features.build_surge_v2_features`、`selection.surge_v2_rules.build_surge_v2_candidates/build_surge_v2_splits/purge_surge_v2_labels`、`dataset.surge_v2_labels.replay_surge_v2_event`、`backtest.surge_v2_account.run_surge_v2_account`，以及 `research.surge_v2_statistics` 的匹配冻结、控制重放和统计函数。公共模型特征顺序固定为第 5.1 节 24 列，辅助字段缺失保留 NaN；公共资格、三种机制、24 配方、Top5 与空队列都留档。

独立事件预算一万元，按 10/25bp 分别计算分价、股数及含费现金流。D1 禁卖；D2—D4 先开盘再日线，双触价支持固定两种敏感性顺序；D4 延期只尝试后续开盘。未知开盘不能用日线补成已知退出，公司行为不能用复权因子改变股份。开盘出售后盘后才发现权益不明时保留成交代理事实、未知权益义务及未知 NAV。可卖窗口标签继续观察原 D2—D4，政策净收益成熟日不得早于 D4 或实际延期退出日。

共享账户显式传入五万元、两仓、每日一个新仓、25%/50% 投入、1% 计划风险及 10% 永久暂停限制。开盘递补只消费冻结 Top5 和开盘字段；隔夜预算在任何当日卖出前冻结。输出现金/费用、订单、成交、仓位、NAV 和未解决权益义务；恢复状态含现金、全部义务、日历索引、峰值、暂停和隔夜预算，并校验内容摘要。匹配池按 T 的板块及两项五分箱冻结；控制用策略实际买入预算/风险和自己的 ATR。未知策略标签取不利 0、未知控制取不利 1，已知未买入不补负标签；重采样固定五个实际买入日期、2,000 次及种子 20261001，保留未知日期的位置。

`dataset.surge_v2_build.build_surge_v2_dataset` 和 CLI `research surge-v2 build --research-id ID --log-file PATH [--resume] [--no-progress]` 消费已完成 audit。raw 及观测读取严格止于 2026-03-10；三月研究前缀由 audit 单独登记摘要，build 不为验证来源读取最终段。audit/build 各记自身代码身份，build 不比较当前 audit 源码与历史 audit 的代码身份；但父合同、manifest、产物、日历和研究源变化停止。月份完整块原子安装后才计数，阶段完整后才发布 build。

build 保存 `manifest.json`、`splits.csv` 和各月 features/quality/candidates/execution/events 压缩 CSV。同一股票/日期/止损/成本的独立标签复用事件键，避免 24 配方重复计算；每个信号月共享最多一年的窄执行事件，不构建全历史 raw 宽表。年度末和研究末端保持删失，延期标签须通过实际可知日的训练/校准边界筛选；最终段只登记日期切分元数据。

V2-2 交付时真实 audit/build 未运行；先按第 11 节或 README 的 audit 命令完成并复核，再手动 build。工程完成不代表覆盖通过或策略通过；`research_verdict=pending`、`recommendation_ready=false`。当时完整 study、模型训练、freeze、final、review 留待后续阶段；当前 V2-3 状态见第 15 节，研究不加入日常 run。

2026-10-01 离线验收：三项静态检查按标准顺序通过（255 个格式文件、159 个 source 类型检查文件）。六个相关测试模块共 **121 项不同反例/回归分批通过**：先运行 117 项（186.62 秒）；发布前父产物复验后重跑 build 的 15 项（69.27 秒）；新增合同/发布时父产物/两仓上限 3 项（11.34 秒）；CSV 日期往返修复后定向 7 项（11.77 秒）；补齐来源、月份和耗时日志后再验发布/连续恢复/CLI 3 项（33.25 秒）。重跑项不计为新增测试。回归命令使用 `--no-cov`，只关闭覆盖率采集，不连接真实供应商或活动数据库。

已核对 README、架构、编码规范和两份 v2 文档的 UTF-8/相对链接及代码边界，新增 PowerShell 示例通过语法解析，build CLI 帮助与退出码通过验收。V2-1 的 50 项历史验收事实保留，当前回归不称为全套 pytest；全套仍使用 README 的 `scripts/check_surge_v2.py` 手动监控命令。

## 15. V2-3 规则研究与条件双模型交付

新增 `research.surge_v2_study.run_surge_v2_study` 与 CLI `research surge-v2 study --research-id ID --log-file PATH [--resume] [--no-progress]`。先验证已完成 audit/build 的合同、父 manifest、日历、文件哈希及研究源；raw 验证上限严格为 2026-03-10。study 自身代码身份独立登记，新增 study 不以历史父阶段代码差异要求重新扫描；父产物或消费源改变则停止。

全部 24 组规则登记后，分别运行八年度及补充段、两种成本和两种双触价顺序，共 864 个规则账户任务。每段独立五万元起步，保留现金空仓的真实零收益、未知 NAV 和期末持仓。账户标签按实际买入价、目标价和股数计算；控制事件使用实际预算/风险上限，两触价场景分别重放。资格依据第 8.1 节年度门槛，排序依次比较全部冻结指标；后项未知且前项已经确定赢家时可选择，无法确定赢家时保留证据不足。

`model.surge_v2.fit_surge_v2_models` 只消费派生表，对每个机制所选规则的全部合格候选拟合，包括 Top5 外样本。只用联合已知的 25bp 独立事件标签，严格按 splits 和实际可知日清除跨界标签。固定 24 列、原生 NaN、日期等权、参数/种子与 120 轮；训练/校准最低样本不提供放宽选项。固定 logit 截距二分及残差偏移后，先筛 score>0，再按校准概率、score、代码冻结 Top5，两成本共用队列。必要折不足、校准不可解或预测非有限时不能替代规则；替代还须年度门槛、25bp 中位数严格改善及已知命中率不下降。

study 发布 manifest、trial_ledger、rule_summary、model_summary、account_summary 和 selection.json，以及 accounts/fits 下完整账户、标签、匹配、控制、统计、原生双权重与校准。试验账本记录父 manifest 与本阶段代码摘要。selection 保存机制选择、资格、排序指标、模型替代及建议身份；`freeze_status=pending`、`research_verdict=pending`、`recommendation_ready=false`，不产生正式冻结。

检查点记录完整账户日、控制事件组和已完成 fit，完整块原子安装后才计数。JSON 恢复后的列顺序不影响压缩 CSV 身份；来源、父产物、代码、日历、块文件或检查点内容冲突时拒绝恢复。未完成 fit 从第 1 轮重做，完整双权重哈希有效才跳过；发布前再核对父链及运行期来源变化，失败不安装完成目录。已有完成目录和日志拒绝覆盖；独占日志、进度开关、脱敏、资源关闭与退出码 0/1/2/130 沿用现有 CLI。

真实 audit/build/study 尚未运行；分阶段命令与日志监控见 README 和第 11 节。真实 build/study 均须等待前阶段完成并人工复核；此为 V2-3 交付时状态；V2-4 冻结与提前完成的 study 复核见第 16 节，final 及其复核仍未实现。V2-2 和本轮改动保留工作树，没有自动提交、推送、读取真实研究权重或写入活动库/正式指针。

2026-10-01 工程验收：`ruff check .`、`ruff format --check .`、`mypy src` 按标准顺序通过（261 个格式文件、163 个 source 文件）。八个相关模块先完成 **164 项离线回归，448.90 秒**；折次切分记录、原生 LightGBM 异常脱敏和完整权重篡改反例补齐后，model/study 两模块 **44 项通过，259.87 秒**；评价标签扰动隔离及合同固定参数再验 **2 项通过，4.15 秒**；补齐匹配/重采样进度和试验账本 pending 状态后，标准静态检查与持仓/控制恢复、双权重复用、异常清理 **8 项定向复验通过，74.54 秒**。以上共 **166 项不同反例/回归分批通过**，重复运行不计新增；关闭覆盖率采集仅为控制离线运行耗时。

study 合成项目覆盖 24 个规则完整登记、单年度四场景编排、账户日/持仓/控制恢复与连续产物字节一致、无合格规则零训练、半块不计数、父链/来源/代码/日历/检查点/双权重冲突、发布期变更停止、CLI 退出码/清理/脱敏与进度开关。八年度资格与全部排序使用可控合成汇总表验证；模型用 fake LightGBM 和 2,016 训练/520 校准行的临时合成样本验证参数、原生 NaN、120 轮回调、日期等权、样本边界、延迟成熟、校准、保存加载及冻结 Top5。未执行真实 864 任务研究，不将这些离线结果描述为真实策略证据。

README、架构、编码规范和两份 v2 文档的 UTF-8、相对链接与当前源码边界已交叉核对；V2 PowerShell 命令通过语法解析，CLI help 只登记 audit/build/study。完整 pytest 继续由 README 的 `scripts/check_surge_v2.py` 按四项标准顺序手动监控，不记为全套通过。


## 16. V2-4 选择冻结与 study 只读复核交付

新增 `research.surge_v2_review.review_surge_v2_study` 与 `research.surge_v2_freeze.freeze_surge_v2_recipe`；CLI 注册 `review --scope study` 和 `freeze`，不支持 resume，拒绝 scope final。沿用 research_contract_v1，分别记录独立工程代码身份；新增阶段不要求历史父阶段改用当前源码。

复核只读取已发布 audit/build/study，来源验证止于 2026-03-10。默认检查 24 个规则及 864 个规则账户任务，条件模型任务和跳过原因另核对；从保存状态、订单、成交、现金、持仓、NAV、标签、控制记录重算统计、年度资格、排序和替代，不调用训练或账户重放。核验固定特征顺序、原生权重参数、样本漏斗、校准和预测。有效研究失败或缺证可通过工程复核；身份损坏停止发布，工程发现项记录 verification_passed=false，禁止冻结。

冻结消费通过且父身份匹配的复核，并重新计算选择；规则保存完整参数，模型使用唯一 final_fit 重拟合固定双输出。训练与校准仅消费 build 派生表及截至研究截止已知的联合标签，最终段不预测、不参与拟合。拟合或校准失败登记 no_candidate，不退回规则或换候选。冻结配方包含合同、排序、执行/账户/费用政策、特征顺序、切分、父身份、双权重及校准哈希；manifest 保存冻结文件 SHA-256。没有候选时不生成冻结配方。研究结论保持 pending，recommendation_ready=false。

两个阶段使用阶段锁、独立诊断临时目录，写齐且哈希有效后原子发布；发布前复验父链、日历、消费源和自身代码。中断拟合保留诊断，下次从第一轮重做。已有完成目录拒绝覆盖。退出码沿用 0/1/2/130：有效 no_candidate 为 0，复核工程失败为 1，身份/参数冲突为 2，中断为 130。

真实 audit→build→study→review study→freeze 命令与日志监控见 README 和第 11 节。各阶段需等待上阶段完成并复核；真实模型重拟合由用户手动运行。freeze_status=no_candidate 时本轮停止；V2-4 交付时 final、review --scope final 尚未实现；当前 final 与最终复核均已实现，见第 17—18 节。不写活动数据库、正式指针或权重，不自动 commit/push。

2026-10-02 工程验收：`ruff check .`、`ruff format --check .`、`mypy src` 按标准顺序通过（264 个格式文件，165 个 source 文件）。V2-4 共 **50 项不同离线反例分批通过**：完整父链集成核验 24 个规则、单年度 96 个规则账户任务，禁止训练和账户重放，并验证 no_candidate 冻结、父链/来源/复核篡改与中断；另有 49 项定向验收，覆盖规则冻结、唯一模型 final_fit、拟合不足不回退、最终段扰动、实际成熟日、双权重及校准、现金/NAV/费用/账户限制、退出政策、控制未买入原因、默认 864 任务预算缺项、发布前代码/父产物冲突、CLI 路径/日志/完成目录/退出码/脱敏/资源关闭。49 项定向复验耗时 12.98 秒；重复执行不计新增。

兼容回归：双模型 23 项，study/CLI 36 项（264.36 秒），输入/构建/纯计算/repository/v1 数据 107 项（222.48 秒），均通过。本轮合计 **216 项不同离线验收分批通过**；关闭覆盖采集仅用于控制耗时，不称为全套 pytest。模型使用 fake LightGBM 与临时合成原生 LightGBM 权重，未消费真实研究权重。默认 864 任务预算通过缺项反例核验，完整集成仅跑单年度 96 任务，不称为真实八年度研究验收。

README、架构、编码规范和两份 v2 文档的 UTF-8、相对链接已交叉核对；V2 PowerShell 示例仅做语法解析，CLI help 仅注册已实现的五阶段。全套 pytest 继续用 README 的 `scripts/check_surge_v2.py` 手动监控；真实 audit/build/study/review/freeze 未运行，工程通过不代表研究通过。


## 17. V2-5 唯一冻结配方最终半年回测交付

新增 run_surge_v2_final 及 `research surge-v2 final --research-id ID --frozen-sha256 SHA --log-file PATH [--resume] [--no-progress]`。启动前核验完整父链、通过的 study 复核、冻结合同、配方及双权重、日历和来源；参数、manifest、冻结文件 SHA 三方一致，no_candidate 禁止启动。final 单独记录 final_evaluation_v1 与当前代码身份，不要求历史阶段改用新代码。

dataset 经 repository 读取审计月份及最多 61 个市场日历史前缀，来源内容和分区观测对照 audit；03 月完整摘要用于身份核验，实际输出自 03-11 开始，09 月读数止于 09-10。候选函数新增可选单配方入口，默认研究仍为 24 组；final 只生成唯一基础规则，完整特征池用于控制匹配。模型只加载冻结 final_fit 双权重与校准做预测，所有成本共用 Top5，不训练或再校准。

四场景独立五万元账户，复用现有执行、日线标签、控制任务及五日块统计；不导入 03-10 信号或持仓。期末不强制清仓，尾部及延期标签按实际成熟日保留未知。纯门槛入口分别记录收益、回撤、已解决联合已知交易、买入日期、命中次数和统计分母；明确失败、样本/区间/输入缺证及全部通过分别记录 research_rejected、insufficient_evidence、historical_proxy_passed。另一触价顺序联合结论不同时为证据不足，不用于换配方。必要输入、特征窗口或 ST/停牌状态未知的最终记录保守登记缺证，不删去缺口后宣称通过；名称缺失和模型辅助列 NaN 不单独阻止验收。推荐始终 false，final_review_status=pending。

final 发布 manifest、metrics、audit、frozen_identity、source_hashes、逐月 features/quality/execution/candidates（模型另有 predictions）及四场景账户、labels、matching、controls、统计。`.work/final/` 保存有内容校验的检查点、完整月块、账户状态和控制任务；半块不计完成，恢复必须显式 resume 并核验全部身份。阶段锁、发布前再核验来源及父产物、完整产物原子安装，已有完成 final 拒绝覆盖。工程完成的失败/缺证结论返回 0，异常/身份冲突/中断沿用 1/2/130。真实 final 由用户在真实前置阶段复核且冻结成功后手动运行，命令与监控见 README 和第 11 节；V2-5 交付时最终只读复核尚未实现，当前 V2-6 见第 18 节。

本轮仅 fake repository、合成日历/行情/父产物及临时权重离线验收；真实研究和全套 pytest 未运行，不 commit/push，不写活动库或正式指针。

2026-10-02 工程验收：ruff check、ruff format --check、mypy src 按标准顺序通过（268 个格式文件、168 个 source 文件）。V2-5 **56 项不同离线用例分批通过**：55 项最终复验耗时 366.54 秒，另一个末日无下一市场日的反例耗时 9.83 秒；重复运行不计新增。覆盖唯一候选、127 个合成市场日、首个买入日、尾部删失/期末持仓、四场景、门槛等号及未知、敏感性、冻结模型零训练与权重不变、父链/来源/代码/检查点/日志冲突、半块与账户日恢复、进度开关、资源关闭及路径越界。父链集成使用真实 audit/build/freeze 实现，并明确使用合成 study/review 证据，不称为真实研究复核。

输入/构建/纯计算/repository/v1 数据的 **107 项兼容回归通过，293.35 秒**。其他兼容批次结果在本轮结束时补充；全套 pytest 继续用 README 的 scripts/check_surge_v2.py 手动监控。文档 UTF-8、相对链接、V2 PowerShell 示例语法及 CLI 六阶段注册已核对，未执行这些真实阶段命令。


## 18. V2-6 最终回测只读复核与审计收尾

新增 research.surge_v2_final_review.review_surge_v2_final，CLI review 支持 scope study/final，返回类型化工程复核状态与重算研究结论。final 复核从已完成 manifest 获取冻结 SHA；不提供 resume，不训练、不加载模型预测、不重新生成特征或候选、不重放账户，也不计算其他策略最终收益。

核验 audit→build→study→review study→freeze→final 全链、合同、父产物、冻结 SHA、权重、日历及全部文件身份；经 repository 逐月比对 audit 与 final 消费字段/分区观测，raw 上限 2026-09-10。复核独立记录 final_review_v1 与代码身份，历史阶段不要求改用当前代码。

核对七个月块和四场景，依据保存特征检查唯一配方资格、百分位/模型正 score 排序与 Top5、空队列日期、固定校准应用及特征顺序。核验账本、开盘资格、实际成交阈值、费用、现金/NAV/估值、账户限制、延期退出和标签可知日，重算账户汇总、冻结匹配池、控制记录统计、五日块不利区间与联合门槛。按触价顺序配对两成本共同交易，保留独有交易、数量差异及未知收益；不把差值称为纯手续费贡献。

review/final 独立发布 manifest.json、verification.json、metrics.json、cost_pairs.csv、audit.md；verification 保存父身份、发现项、状态漏斗、工程状态及重算结论。有效研究拒绝或缺证可通过工程复核；业务核验失败保存 verification_passed=false，研究认可状态 pending，退出码 1；身份损坏或运行中变化停止并不发布完成阶段，退出码 2；中断 130；工程核验通过为 0。原 final 与权重不改写，推荐始终 false，历史代理通过也只支持另立未来观察合同。

阶段锁 .review-final.lock、每次独立临时目录、发布前复验全链/来源/日历/代码及原子安装沿用现有边界；完成目录拒绝覆盖。中断保留诊断，下次新日志从头复核。真实分阶段命令与日志监控见 README、第 11 节；真实前置产物尚未完成，真实复核未运行。

2026-10-02 工程验收：ruff check、ruff format --check、mypy src 按标准顺序通过（270 个格式文件、169 个 source 文件）。V2-6 **64 项不同离线用例分批通过**：55 项复验耗时 267.17 秒；状态校验和、模型非正 score 空队列、CLI 冲突及路径越界的 7 项耗时 46.98 秒；模型保存预测校准/权重身份与完整父链的 2 项耗时 266.40 秒。此前重复执行不计新增。父链集成使用真实 audit/build/freeze/final 实现与 fake repository，study/review study 证据明确为合成，不描述为真实研究复核。

冻结与 CLI 的 **64 项兼容回归通过，324.63 秒**；最终联合门槛/敏感性/日历/未知/空仓及 CLI 的 **26 项回归通过，15.53 秒**。本轮合计 **154 项不同离线用例分批通过**；全套 pytest 尚未执行，继续提供 README 的 scripts/check_surge_v2.py 手动监控命令。文档 UTF-8、相对链接及 V2 PowerShell 示例语法已核对（README 8 段、开发合同 7 段），仅解析示例，未执行真实命令。真实收益、真实来源覆盖与真实最终复核仍须分阶段手动运行后另行记录，不自动 commit/push。


### study 检查点修复与恢复（2026-10-04）

修复沿用 `study_dual_output_v2`，完整源码 SHA-256 仍参与身份核验。NAV 中 NumPy 标量转换为 JSON 原生值，未知保持 null；恢复后的列顺序不改变 CSV 身份。每日检查点先写唯一临时文件再原子替换，完整任务块发布后才计数。Windows 错误 5、32、33 使用有上限的重试，失败保留正式文件与诊断原件；CSV 条件字段使用可空布尔类型。

旧代码中断工作目录已保留到独立 diagnostics，不以修复代码直接恢复旧身份。同一研究 ID 保留 audit/build，重新开始 study；后续同身份中断可显式 resume。该次 study 已于 2026-10-05 04:22 完成。详情见[当前架构](../../../architecture.md#study-检查点修复与恢复2026-10-04)及[用法](../../../../README.md#study-检查点修复与恢复2026-10-04)。

## 19. 2026-10-05 真实研究验收与收尾

研究 ID：`surge-v2-20261003-095226-644c0491`。真实 audit/build/study 分别于 10-03 10:44、10-03 18:31、10-05 04:22 完成（北京时间）。audit 和 build 的覆盖状态为 gaps_recorded，不能描述为输入无缺口；研究构建与 study 读取上限为 2026-03-10。

864 个账户任务覆盖 24 配方 × 八年度及补充段 × 两成本 × 两触价顺序，无重复或缺项。652 个 NAV 完整、212 个未知。22 个配方因 annual_nav_unknown 缺证，h3-a1-b0-s0/s1 因年度门槛失败；三类模型按 no_qualified_rule 跳过。study 建议为 no_candidate，正式停止由下述 freeze 决策登记。

212 个未知账户均存在因子变化未核验权益的持仓，去重后为 13 组股票/首次未知日期。全量归因逐项核对发布 build execution 的因子；因子变化不证明具体股份或分红，也不能排除供应商精度/修订影响。当前没有由这些未知记录直接证明的工程错误，不能用复权价格结清权益或删除未知账户。

正式 study 复核于 2026-10-05 22:27 完成，退出码 0、verification_passed=true、findings=[]；freeze 于同日 23:58 完成，退出码 0，发布 no_candidate、decision_attribution=insufficient_evidence，不生成冻结配方。本轮研究停止，真实 final 与最终复核未运行。完整验收进度及原件见[本轮验收](surge-peer-v2-acceptance-20261005.md)。现有阶段接口无需新增，final 仅适用于存在合法唯一冻结配方的运行。
