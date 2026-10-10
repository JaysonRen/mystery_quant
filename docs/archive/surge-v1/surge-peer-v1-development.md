# surge_peer_v1：四日潜在大涨研究开发与复现合同

> 初版日期：2026-09-26；进度核对：2026-09-29。读者：开发者及人工复核者。
>
> 配套文件：[算法详细审计](surge-peer-v1-algorithm-audit.md)；后续任务入口：[收尾与下一轮诊断路线图](surge-peer-v1-next-development.md)。
>
> **当前状态：先导诊断为负，停止扩大构建、训练和推荐开发。**
> 任务 1—5 已有源码和离线测试文件；任务 6 已完成现有产物支持的汇总对账，逐键差异仍缺原型逐笔证据；任务 7 未启动。
> 2026-09-28 `status-fix-20260928-194626` 已完成状态传递修复后的同配方只读复现与报告验收；工程交付、离线测试和真实数据结果仍须分开报告。
> 2026-09-29 文档收尾：任务 6 汇总已交付，原型逐键缺口登记后结束当前追补；后续先诊断已保存产物，不调整 v1 经济参数或自动启动任务 7。
> 2026-09-29 后续诊断：D1/D2 已对保存产物完成只读诊断；D3 决定结束当前研究。见[诊断决策](surge-peer-v1-diagnostic-decision.md)。

## 0. 给开发智能体的执行指令

以下是后续核对现有复现证据及处理剩余报告工作的约束；不是自动启动新的真实实验或账户开发的授权：

> 先阅读 AGENTS.md、docs/coding-standard.md、docs/architecture.md、本文件和配套审计。
> 查看工作树，保留所有已有改动。先报告当前任务卡、输入、输出和允许修改的文件，再做这一张卡。
> 本轮目标是复现并审计已冻结的研究，不是搜出一条赚钱曲线。
> 原实验的完整脚本在配套审计附录，先区分“原样复现”和“正确性修订”，禁止混写结果。
> 不自行改变股票池、参数、标签、日期、费用、模型、随机种子或持有期限。
> 不把缺失、未买入、受阻退出、公司行为未知或尾部未成熟标签填成零收益。
> 不用今天的行业、上市状态或存续股票列表筛选历史样本。
> 每张卡先通过 fake/合成/临时文件测试，再报告已实现、已测试、真实证据、剩余缺口四项。
> 当前仅核对已保存的同配方复现证据及报告缺口；任务 7 为冻结设计，禁止自动实施。
> 复现为负或证据不足时保存结果并停止。技术错误可以修正，但必须保留原结果、新版本和差异归因。
> 不自动运行全历史构建、完整训练、模型晋级、根级 run、真实回补、通知、交易、commit 或 push。

优先级：用户本次明确指令 > [协作规则](../../../AGENTS.md)、[编码规范](../../coding-standard.md)和[当前架构](../../architecture.md) > 本文件的实现约定。旧实验只作为[经验索引](../README.md)，不得自动继承其阈值或后续阶段。

### 0.1 三种状态必须分开

| 对象 | 当前事实 | 开发者如何处理 |
| --- | --- | --- |
| 原始诊断 `probe_20260926_literal` | 当时只在内存运行；2026-09-27 两轮 `original` 原样复现保存了脚本身份和 stdout，仍无逐笔原型 CSV 或权重 | 保留原诊断口径，不以工程修订数字覆盖 |
| 审计后的 `surge_peer_v1` 实现合同 | 任务 1—5 已实现并有离线测试文件；9 月 28 日的状态传递修复后复现已验收，任务 6 的汇总报告已交付，逐键原型差异仍缺证据 | 使用独立 `calculation_revision` 身份，按配套审计核对真实证据与缺口 |
| 账户及人工候选功能 | 只有第 9 节设计 | 当前停止，不能因测试通过而自动开发或发布 |

审计提出的缺失权重、费用预算、场景状态、并列邻居等问题，不是已经测量出的收益改善。任何修订都先给出技术原因和合成反例，之后才允许做同配方对照；不通过改变经济条件来修复负收益。

## 1. 目标、时间轴与固定参数

目标是研究“历史联动群出现扩散时，尚未过热的个股能否在买入后的短期内兑现大涨”。这里的联动群是统计邻居，不是真实行业或资金流。快速回本不作为收益承诺或验收假设。

| 参数 | 冻结值 |
| --- | --- |
| 股票范围 | 沪深 `00/60` 主板、`30` 创业板、`68` 科创板；不加板块配额 |
| 信号时点 | T 日数据完整且北京时间严格晚于 20:00；历史重放使用明确的 T |
| 买入时点 | T+1 开盘代理；真实使用时为人工确认成交 |
| 持有计数 | D1=T+1，D2=T+2，D3=T+3，D4=T+4；均为市场交易日 |
| 大涨目标 | 主板从实际或代理买入价上涨 8%；双创上涨 12% |
| 止损触发线 | 主板 -4%；双创 -6% |
| 最早卖出 | D2；D1 即使触及目标或止损也不能卖出本次新买股份 |
| 时间退出 | D4 预先安排尾盘卖出；无论此前是否大涨，都不延长计划 |
| 开盘 gap | `open(D1) / pre_close(D1) - 1 ∈ [-0.02, 0.02]` |
| 研究排名 | Top1 和 Top5 均报告；不从结果中挑一个作为赢家 |
| 研究正收益筛选 | 校准后预期的 25bp 场景净收益严格大于 0 |
| 下一日涨停 | 指 D2 收盘达到当日供应商涨停价；仅为独立描述指标 |
| 当前推进决定 | `continue_full_build=false`，`recommendation_ready=false` |

“未来三天”在此解释为买入之后的三个可卖日 D2—D4；不能把信号日到买入前的涨幅算作利润。D4 受阻并不意味着已经卖出：继续保留持仓、资金占用、延期状态和估值质量。

## 2. 数据边界、单位与来源身份

正式读取经 [data.repository](../../../src/mystery_quant/data/repository.py)，字段和主键以 [TableSchema](../../../src/mystery_quant/data/schemas.py) 为准。不新增 raw 表、不访问新供应商接口、不要求用户事先准备 prices.csv。

### 2.1 字段消费合同

| 表 | 本轮需要的字段 | 用途、单位与限制 |
| --- | --- | --- |
| `raw.stock_daily` | `ts_code,trade_date,open,high,low,close,pre_close,pct_chg,amount,vol` | 价格为元；`pct_chg/100` 转小数；`amount×1000` 为元；vol 为手，本轮不作为模型列 |
| `raw.stock_adj_factor` | `ts_code,trade_date,adj_factor` | 必须为正有限值；用于历史相对收益及公司行为标记，不能据此编造真实现金分红 |
| `raw.stock_daily_basic` | `ts_code,trade_date,turnover_rate,circ_mv` | turnover_rate 保留百分数点；circ_mv 为万元，特征取其自然对数 |
| `raw.stock_limit` | `ts_code,trade_date,pre_close,up_limit,down_limit` | 价格为元；使用实际日期的供应商上下限，不用固定 9.5% 猜涨停 |
| `raw.stock_st` | `ts_code,trade_date,type,type_name` | 风险记录；无行只有在对应分区成功观测后才可解释为未标记 |
| `raw.stock_suspend` | `ts_code,trade_date,suspend_type,suspend_timing` | 日内暂停、全天暂停与复牌必须区分；原脚本的“任意记录即排除”单独保留 |
| `raw.stock_basic` | `ts_code,snapshot_date,name,industry,market,list_status,list_date,delist_date` | 仅作有效快照日期的解释；不进入 25 列模型，不以当前存续状态筛历史 |
| `raw.stock_factor_pro` | 本轮不消费 | 已有供应商技术指标不能自动追加到本轮特征 |
| 分区观测 | `dataset,partition_date,run_id,observation_status,rows_received,rows_written,observed_at` | repository 返回每个日期最新观测；区分成功、确认空、未知和失败 |
| 同步元数据 | 各数据集 checkpoint、最新 run 身份 | 记录输入来源；不因历史曾失败而覆盖当前成功状态，也不只凭 checkpoint 推断完整覆盖 |

`stock_limit.pre_close` 在数据库中有缺失。原脚本的 gap 使用 daily.pre_close；复现必须保留此选择。工程版若发现两张表前收盘价冲突，记录差异而不是静默切换来源。

当前 2016—2026 数据不含历史行业成分、行业指数日线、概念归属、财报公告时点、新闻、资金流、Level2、分钟或分笔。六个 industry 快照只能使用实际存在的快照日；没有快照的日期显示 `industry_unavailable`，不向历史回填或自动向后续日期延用。

### 2.2 时间、缺失与身份规则

1. 日历来自全市场 daily 的去重排序日期，标记 `observed_calendar_only`；个股缺行不压缩日历、不前向填充收益。
2. 按完整市场网格计算窗口。窗口 `T-20:T` 指交易日索引，不是个股最近 21 行。
3. 特征只消费日期不晚于 T 的数据。标签单独读取到 T+4；仅自然尾部不足四日属于 `pending_label`。
4. 无对应交易日的未来日期不能用“下一工作日”猜测。当前数据止于 2026-09-10，不能生成今天可交易的推荐。
5. 历史行业、供应商修订前版本、开盘前 ST/停牌公告时间未完整保存。基于当前数据库回放只能声称日期截断，不能声称完整供应商知识时点可复现。
6. 源表主键重复、关键价格非正/非有限、OHLC 次序矛盾应记录为错误或未知；不得静默保留任意重复行。
7. 新的复现产物使用新 run_id；相同输入不覆盖旧目录。不写活动模型 current.json。

未来持久化复现至少记录以下身份字段。原诊断没有保存这些完整产物，不能事后声称已存在：

| 字段 | 定义 |
| --- | --- |
| `contract_id,calculation_revision,run_id` | 固定合同、计算修订与本次唯一身份 |
| `execution_status,evidence_level,continue_full_build,recommendation_ready` | 程序状态、证据级别及两个推进标志 |
| `source_bounds,source_row_counts,source_columns` | 实际消费日期、行数、字段顺序 |
| `calendar_hash,partition_observation_hash` | 已消费日历、最新分区观测的有序内容摘要 |
| `source_content_hashes` | 分表、分块按主键排序后内容 SHA-256；不可用数据库 mtime 代替 |
| `code_commit,code_content_hash,script_sha256,parameters_hash` | 源码、原脚本、规范化参数 JSON 的身份 |
| `python_version,dependency_versions` | 完整环境；不要把未记录的历史 Python 补成当前版本 |
| `input_paths,output_paths,output_hashes` | 路径相对 output_root；输出逐文件哈希、字节与行数 |
| `known_limitations,correction_diff` | 原脚本简化、修订原因及受影响键；无修订时为空列表 |

摘要 JSON 用 UTF-8、排序键、禁止 NaN/Infinity；日期用 ISO 格式。数值缺失保存 null；按主键、固定列顺序序列化后再哈希。原始和修订运行的元数据不得互相替换。

## 3. 基础资格和联动图

### 3.1 统一记号

`O,H,L,C,PC` 为原始 OHLC 和 daily.pre_close，`F` 为复权因子，`A=C×F`，`AH=H×F`。比例默认用小数，1%=0.01。

`b(i)`：主板 0、创业板 1、科创板 2。研究窗口全部在 2020 年创业板交易制度调整之后；不能将本轮阈值假设直接扩展到未经审计的早期完整历史。

`mean_k(X,T)` 和 `median_k(X,T)` 包含 T，要求连续 k 个市场日有效；`prevmean_k(X,T)` 使用 T-k 至 T-1。跨股票均值/中位数只对当日有限值计算，不以当前 stock_basic 股票列表决定样本。

### 3.2 月度图冻结

设 m 为目标月第一个市场交易日：

1. 图窗口为 m-120 至 m-1，禁止包含 m。处理中途开始的月，也必须定位真正月初，不能把分块首日当月初。
2. `r(i,s)=pct_chg(i,s)/100`，`residual(i,s)=r(i,s)-median(r(j,s):b(j)=b(i))`。板块中位数使用当日 raw 中全部有限收益，包括当时 ST 等股票；不使用事后合格池。
3. 节点要求：120 日 residual 全部有限、总体标准差大于 1e-6、m-1 收盘至少 3 元、m-1 的 20 日成交额中位数至少 5,000 万元、m-1 未标 ST。
4. 每个节点时间序列减其窗口均值并按平方和开方归一化；两列点积为 Pearson 相关性。剔除自身和非正相关，保留最多 20 个邻居。
5. 原脚本归一化矩阵和相关性使用 float32，采用 argpartition 取前 20。工程版需按 `(-correlation,ts_code)` 确定并列边界，不能依赖 argpartition 的并列返回顺序；这是计算修订，须单独对比原图。
6. 关系是有向邻居列表，允许邻居重叠；不是互斥行业聚类，不引入社区发现或新的图算法。
7. 邻居、相关性、图截止日冻结到本月结束。当前日只更新邻居可用性与群体统计，不用未来收益重建当月图。

计算时每批处理 256 个目标节点，与全部有效节点的历史向量相乘，取邻居后丢弃相关矩阵块；只保存 O(20N) 条边，不持久化 N×N 矩阵。复用同月图，不能每日重算或在逐股票循环中查询数据库。

相关权重为正相关系数本身。工程版每个特征分别使用满足该特征输入、当日风险状态已知正常、无原型定义的停复牌记录的邻居；至少 10 个才生成该特征，按这些邻居的权重重新归一化。不足时为缺失并保留有效邻居数，不能把缺失邻居贡献记成零。

原脚本只按 r3、ST、停复牌统一建立分母，部分其它缺失特征可能被 nansum 当成零贡献。**字面复现保留该实现；工程修订采用逐特征有效集合，不能混用两种结果。**

### 3.3 T 日基础资格

所有条件同时成立：

- T 有合法日线，收盘至少 3 元；20 日成交额中位数至少 5,000 万元，T 日成交额至少 2,000 万元。
- 当月为合格图节点，ST 和停复牌信息有成功分区证据；按原型口径，T 当日无 ST、无任意停复牌记录。
- 当日上下限已知；价格不在涨停。原脚本仅检查 `C < up_limit - 0.005`，工程版以 0.01 元价格档位检查真实限价，另报修订差异。
- 至少 10 个可用邻居；工程版联动列不满足有效集合要求时记为不可用，不自动切换成无联动模型。
- 学习配方：`r1 ∈ [-0.04,0.04]`（主板）或 `[-0.06,0.06]`（双创）；`r5 <= 0.08/0.12`；`A/MA20 <= 1.08/1.12`。
- 固定规则原型把 r1 下限设为 0。**这是已完成两种实验的明确差异，不能用学习配方的负值下限重算旧规则后覆盖旧成绩。**

没有对 r5 增加下限，也没有新增 PE、股价高低排名、历史涨停次数、市值上限或市场择时门槛。没有资格的行要保留原因；未知与确定不合格分开。

## 4. 25 个模型特征：固定顺序与完整公式

以下顺序就是 float32 模型矩阵列顺序；序号 1—17 是消融组，完整组为 1—25。统计计算先用 float64，进入模型时转 float32。所有特征最早于 T 收盘数据完整后可用；图本身截止月初前一日。

窗口不足、分母不正、非有限值置为缺失并记录原因；不得填 0。LightGBM 使用原生 NaN 处理，无中位数插补、全样本标准化、winsorize 或分类概率转换。数值板块编号按普通数值列输入，不暗中改成 categorical。

| 序号 / 列名 | 公式与精确定义 | 窗口与单位 |
| --- | --- | --- |
| 1 `r1` | `pct_chg(T)/100` | T；小数收益，不强行替换成复权一日收益 |
| 2 `r3` | `A(T)/A(T-3)-1` | 端点到 T；两端有效 |
| 3 `r5` | `A(T)/A(T-5)-1` | 同上，5 日 |
| 4 `r20` | `A(T)/A(T-20)-1` | 同上，20 日 |
| 5 `overnight_gap` | `O(T)/PC(T)-1` | T；小数 |
| 6 `intraday_return` | `C(T)/O(T)-1` | T；小数 |
| 7 `close_location` | `(C(T)-L(T))/(H(T)-L(T))` | T；H=L 时缺失，不能补 0.5 |
| 8 `distance_high20` | `A(T)/max(AH(T-20:T-1))-1` | 前 20 日高点不含 T，20 日须完整 |
| 9 `distance_ma20` | `A(T)/mean_20(A,T)-1` | T-19:T，包含 T |
| 10 `range_ratio` | 令 `V(s)=(H(s)-L(s))/PC(s)`；`prevmean_5(V,T)/prevmean_20(V,T)` | T-5:T-1 对 T-20:T-1，均不含 T |
| 11 `amount_ratio` | `mean_5(amount,T)/mean_20(amount,T)` | 两个窗口均含 T；同单位相除 |
| 12 `turnover_rate` | 原始 daily_basic.turnover_rate | 百分数点，例如 3.2 仍为 3.2 |
| 13 `log_circ_mv` | `ln(circ_mv(T))`，输入单位固定为万元 | circ_mv 必须大于 0；不改成元后沿用旧模型 |
| 14 `volatility20` | `std(r1(T-19:T),ddof=1)` | 连续 20 市场日，小数 |
| 15 `board` | `b(i)` | 0/1/2，数值列 |
| 16 `board_r1` | 同板块当日全部有限 r1 的算术平均 | 包含自身，不是行业收益 |
| 17 `board_breadth` | 同板块有限 r1 中 `r1>0` 的比例 | 零收益计入分母，非有限收益不计 |
| 18 `peer_r3` | 邻居 r3 的相关权重平均 | 排除自身；逐特征有效集合 |
| 19 `peer_r20` | 邻居 r20 的相关权重平均 | 同上 |
| 20 `peer_acceleration` | `peer_r3 - peer_r20×3/20` | 是描述性斜率代理，不是精确复利加速度 |
| 21 `peer_breadth` | 邻居 `1[r1(T)>0]` 的相关权重平均 | 零收益为 0，未知不当 0 |
| 22 `peer_amount_ratio` | 邻居 amount_ratio 的相关权重平均 | 活跃度，不能称为净流入 |
| 23 `peer_minus_self` | `peer_r3-r3(i,T)` | 正值只表示近期落后邻居，不能推断必补涨 |
| 24 `peer_dispersion` | `sqrt(weighted_mean((r1(j,T)-median_all_market_r1(T))²))` | 对全市场中位收益的均方根偏离；不是围绕邻居均值的标准差 |
| 25 `peer_weight_mean` | 冻结的 20 槽位正相关权重之和 / 20 | 原型不足 20 个时空槽权重为 0；不按当天有效邻居重新平均 |

r3/r5/r20 为端点收益，不要求中间日价格前向填充；其它连续滚动窗口必须完整。图资格和各窗口可用性分别判断，不把“有 120 行”解释为“120 个连续市场日”。

### 4.1 手算例子

- T-3 的 A=10，T 的 A=10.5，则 r3=0.05；不能使用明日最高价。
- 前 20 日最高 AH=10，T 日 AH=10.8、A=10.2，则 distance_high20=0.02；把 T 的 10.8 加入箱顶会改变定义。
- 为展示计算，假设两个邻居权重 0.6、0.4，r3 为 0.04、0.01，则加权收益为 0.028。实际业务仍须至少 10 个有效邻居，不能因为这个两邻居例子放宽门槛。
- 若第二个邻居的 amount_ratio 缺失，工程版应排除其权重后重新算该列，并检查有效邻居数；不能直接将其贡献视为 0。
- T 收盘后更改 T+1 的全部 OHLC，T 的这 25 列必须完全不变。

## 5. 固定规则负对照的逐步复现

窗口固定为 2021、2023、2025 年各第一季度，分别 58、59、57 个信号日；每年加载上年 6 月 1 日至本年 4 月 12 日，提供历史和标签右侧数据。不要挑涨势好的月份替换。

令 `D20=distance_high20`，`CLV=close_location`，`VR=range_ratio`：

| 标签 | 冻结条件 |
| --- | --- |
| `box` | `1+D20 ∈ [0.95,1.02]` 主板或 `[0.92,1.03]` 双创，VR<=1，CLV>=0.6 |
| `repair` | `D20 ∈ [-0.25,-0.08]` 主板或 `[-0.35,-0.12]` 双创，`r3(T-1)<0`，`A(T)>AH(T-1)`，CLV>=0.6 |
| `pattern` | 规则基础资格 AND (box OR repair) |
| `context` | pattern AND peer_r3>0 AND peer_breadth>=0.55 |

`P(x)` 为当日 pattern 集合内 pandas `rank(method="average",pct=True)`，缺失仍缺失：

```text
shape = 0.5*P(close_location) + 0.5*P(-range_ratio)
full  = 0.30*P(peer_acceleration)
      + 0.25*P(peer_breadth)
      + 0.15*P(peer_amount_ratio)
      + 0.15*P(peer_minus_self)
      + 0.15*shape
```

`shape_only` 在 pattern 内按 shape 取前 5；`peer_diffusion` 在 context 内按 full 取前 5。所有分位数仍在 pattern 内计算，不能改成各自剩余集合。原脚本先按代码排序，再以稳定分数降序排序，因此分数并列时代码升序。

Top1 是已冻结 Top5 的第一名；开盘未买入、最低股数不足和未知标签不由次名递补。学习配方不使用 pattern/context 硬门控，不能把这里的规则再次塞入学习模型。

## 6. 标签、费用与日线执行代理

### 6.1 本次原脚本的精确语义

以下用于重现已报告数字，不等同于真实 5 万元账户：

1. 对每个候选独立使用 10,000 元名义预算；主板/创业板 `q=floor(10000/O(D1)/100)*100`，科创板 `q=floor(10000/O(D1))` 且 q>=200。
2. q 在应用冲击和费用之前决定，故实际代理支出可超过 10,000 元；两个冲击场景保持同一 q。原脚本不保证现金可支付，也不做逐分或最小价档取整。
3. 先冻结 T 的排名，再检查 D1 gap、限价和状态。拒绝后不递补，不能用 D1 的收盘、高低价或收益重排。
4. 原脚本把 T—D4 任一复权因子变化标为 company action unknown，即使代理退出早于变化日。这是过宽的未知判定，修订须记录受影响键。
5. 对场景 `s∈{0.001,0.0025}`，`E=O(D1)*(1+s)`；止盈 P=E*(1+目标)，止损 S=E*(1-止损比例)。
6. 从 D2 到 D4：若开盘位于跌停则立即标记退出受阻；否则依次判断 O<=S、O>=P、L<=S、H>=P、D4 收盘。若同日高低价同时触及两个条件，先止损。
7. 开盘触发时 `X=O*(1-s)`；盘中触发时 `X=S*(1-s)` 或 `P*(1-s)`；未触发且到 D4 时 `X=C(D4)*(1-s)`。D4 收盘跌停为受阻。
8. 买入支出 `B=qE+max(5,0.0003*qE)+0.00001*qE`；卖出收入 `V=qX-max(5,0.0003*qX)-0.00051*qX`；`net=V/B-1`。
9. 10bp 与 25bp 是**每边**冲击；0.00051=卖方印花税 0.0005+过户费 0.00001。佣金最低 5 元为研究假设，不是用户券商已核实费率。
10. 原脚本只有两个场景均可算时才汇总为 resolved_proxy。因此其两个场景使用共同的已解决样本；不能称为每个场景独立完整账户。
11. `d4net` 是忽略提前退出、在 D4 收盘卖出的另一个描述性代理，不是第二条获准择优的策略。它也没有完整独立处理全部 D4 成交阻塞。
12. 原脚本 `target_touch` 使用 10bp 入场价，检查 D2—D4 任一最高价；可能在止损之后才发生。它不是实际止盈成功率。

### 6.2 工程版必须补齐的状态

保留原脚本的 literal 结果表；工程修订按事件、场景独立保存状态，不能让 25bp 场景的不确定性删除 10bp 场景本可计算的事件。

| 状态 | 数值收益 | 处理 |
| --- | --- | --- |
| `not_bought` | null | gap/限价明确不满足，不是亏损交易 |
| `insufficient_lot_budget` | null | 股数或含费预算不足，保留原因 |
| `entry_unknown` | null | 价格、日历或开盘状态证据不足 |
| `resolved_proxy` | 代理净收益 | 明确填 `fill_kind=ohlc_proxy`，不可写成真实成交 |
| `exit_limit_blocked` | 当前无已实现收益 | 若只做四日标签则受阻；未来账户继续占仓并等待可卖机会 |
| `exit_unknown` | null | 记录缺失价格/执行证据，不补零 |
| `corporate_action_unknown` | null | 缺少股份与现金动作证据，不用调整因子伪造真实数量 |
| `pending_label` | null | 数据自然尾部尚未覆盖 D4 |
| `right_censored` | null | 观察结束时仍未解决，保存最后已知状态与估值质量 |

对原脚本的 `has_suspend` 简化进行修订时，复用现有 [swing_events](../../../src/mystery_quant/selection/swing_events.py) 与 [swing_policy](../../../src/mystery_quant/strategies/swing_policy.py) 的时点/证据思路，而不是把未来日内暂停状态放进 T 日特征。需要的修订列举在配套审计中；禁止就收益结果选择处理方式。

工程版计算费用时价格为分、股数为整数，费用使用 ROUND_HALF_UP 到分。若已通过买卖价格施加冲击，调用既有 fee_breakdown 时 impact 必须为 0，不能再扣一次冲击费。卖出触价本身只能得到代理成交；同日双触价保留 `intraday_order_ambiguous=true`，采用先止损的主代理，同时单独报告另一顺序敏感性，不能称其为严格损失下界。

### 6.3 五个标签必须分别保存

| 标签 | 含义 |
| --- | --- |
| `entry_day_target_touch` | D1 最高价触及目标，当天本次买入不可兑现 |
| `sellable_window_target_touch` | D2—D4 任一最高价触及目标，可能晚于退出 |
| `target_before_stop_proxy` | 冻结代理路径先触发止盈，且处于可卖日 |
| `next_day_close_limit` | D2 收盘在该日实际涨停价；与买入后盈利无等价关系 |
| `net_return_10bp,net_return_25bp` | 按场景、退出原因和费用计算的实际政策代理收益 |

如果没有买入或标签未知，这些标签应为 null，不得把未成交也统计为“未涨”。另报基于全部冻结信号的覆盖率，避免只展示易计算交易。

示例：D1 买入 10 元、收盘 9 元，D2 涨停至 9.90 元，则 next_day_close_limit=true，但买入后毛收益仍为 -1%。D2 开盘 9.20 元穿越 9.60 元止损，不能按 9.60 元成交。D4 被停牌不能按最后已知收盘价释放现金。

## 7. 唯一学习配方、切分与校准

只使用原生 LightGBM；[项目依赖](../../../pyproject.toml)没有 scikit-learn，不能调用 LGBMRegressor 后自行安装新依赖。

```json
{
  "objective": "regression",
  "learning_rate": 0.03,
  "num_leaves": 7,
  "max_depth": 3,
  "min_data_in_leaf": 200,
  "max_bin": 63,
  "lambda_l2": 20,
  "seed": 20260926,
  "num_threads": 4,
  "verbosity": -1,
  "deterministic": true,
  "force_col_wise": true
}
```

`num_boost_round=120` 单独传给 lightgbm.train；不 early stopping，不调参，不特征筛选。除上表外沿用锁定版本的默认参数。两个配方分别为 `own_and_market`（前 17 列）与 `own_market_and_peers`（25 列），都使用有联动资格的同一候选总体。

| 集合 | 精确选择 | 本次观测 |
| --- | --- | --- |
| 拟合 | 2023 年信号日从首日按零起始索引每 5 日取一天，日期 <2023-09-22；仅 resolved_proxy | 36 个日期、67,491 行 |
| 校准 | 2023-10-01 至 2023-12-22 的市场日，每日全部合格候选；与拟合间有空档 | 55 个日期；各配方 Top5 后已解决数量不同 |
| 测试 | 2024-01-01 至 2024-03-29 的市场日，每日全部合格候选 | 58 个日期 |
| 标签 | D1—D4 的 25bp 场景代理净收益 | 不截断坏收益尾部，不把未知当损失 |

原脚本 2023 年源数据加载至 2024-01-12、2024 年加载至 2024-04-12。右侧额外数据仅用于标签/窗口，不得成为预测输入。工程版应显式记录每个训练样本 label_end，要求不跨入校准或测试边界；原脚本的固定日期空档不可省略。

日期等权：一个拟合日期有 n_d 个已解决样本，则每行权重为 1/n_d；再将全部训练权重除以其均值。该方法使采样日期总权重相同，不使板块或股票等权。

校准算法：

```text
对每个配方独立：
  在校准期对所有合格候选预测原始 25bp 净收益
  每天先按 (-prediction, ts_code) 冻结 Top5
  仅在这些 Top5 中取 resolved_proxy 行估计 delta = mean(net25 - prediction)
  校准得分 = 原始预测 + delta
  测试期不重新估计 delta，不按测试结果改变门槛
  分别记录 Top1、Top5 的不筛选结果和 score > 0 结果
```

校准 residual 的平均在原脚本中按已解决事件等权，不是再按日期等权；不得把二者混淆。预测排名必须在获取标签可用性之前完成。校准集为空时停止并报 insufficient_evidence，不得设 delta=0。样本不足须展示数量，不能把两笔正收益当已验证策略。

该模型得分是经过偏移校准的代理收益估计，不是涨停概率或“大涨概率”。8%/12% 命中必须另外检验；只改善均值也不能声称已经实现用户的大涨目标。

## 8. 复现接口、输出与模块边界

任务 1—5 已有独立研究模块和 `python -m mystery_quant.research.surge_replay` 显式入口；没有 surge CLI 子命令、账户或推荐入口。任务 6 的汇总报告已交付；原型逐键差异因原件未保存而登记为证据缺口，不能把完整合同写成已交付。

### 8.1 最小模块安排

| 层 | 当前位置 / 可复用边界 | 责任与进度 |
| --- | --- | --- |
| 数据访问 | 复用 DataRepository 的 get_raw/get_trading_dates/get_partition_observations | 无新增供应商调用；只有数据层连接 DuckDB |
| 合同及数据集 | `selection/surge_contract.py`、`dataset/surge_workflow.py` | 固定列、参数、月度窗口、CSV 与身份，分块编排 |
| 因子 | `factors/surge_features.py` | 合格节点、月度邻居、25 列纯计算 |
| 政策与标签 | `strategies/surge_policy.py`、`dataset/surge_labels.py` | 费用、执行代理、分场景状态；不读取数据库 |
| 模型 | `model/surge_backend.py` | 只消费派生 CSV，两个固定消融拟合及校准 |
| 研究编排/报告 | `research/surge_probe.py`、`research/surge_replay.py`、`research/surge_reporting.py` 已实现 | 冻结规则、显式只读复现和汇总层对账已实现；逐键差异缺原型逐笔证据，禁止发布推荐指针 |
| 账户/推荐 | 第 9 节冻结设计 | 不进入当前开发任务 |

不为这一轮新建通用图框架、自动调参平台、统一插件系统或第二个数据存储。按月处理，前缀覆盖真实月初前 120 日及必要滚动窗口，标签覆盖到信号块末尾+4。不能截取分块内的局部历史替代月度图。

已实现的窄接口如下；统一汇总对账与人可读报告已交付，逐键原型对账仍无原件支持：

```text
build_peer_graph(history_frame, board_map, graph_asof, contract) -> pd.DataFrame
build_surge_features(raw_frames, calendar, graph, contract, input_status=None) -> SurgeFeatureResult
build_surge_labels(frozen_candidates, forward_bars, calendar, contract) -> pd.DataFrame
fit_surge_ablation(features_csv, events_csv, split, contract) -> SurgeAblationResult
summarize_surge_rule_probe(frozen, events) -> SurgeRuleSummary
run_surge_original(output_dir, *, project_root) -> dict
run_surge_revision(repository, output_dir, *, source_file=None) -> dict
build_surge_report(run_dir) -> Path
```

`build_surge_features` 的 `input_status` 类型为 `pd.DataFrame | None`，包含 `signal_date,ts_code,input_status,missing_reason`；显式修订复现传入任务 1 的状态表，`unknown/invalid` 阻止相关行进入合格候选。可选参数用于兼容独立计算调用，不表示正式复现可以省略状态证据。

`build_surge_report` 只读取已完成的原样与修订目录，在不存在的 `report/` 下写汇总与审计；现有原样日志不能支持逐键对账，不为 DataFrame 再建通用表框架。

### 8.2 派生文件合同

现有显式复现写入 `outputs/surge_peer_v1/<run_id>/original/` 和 `revision/`；月度 CSV.gz 位于 `revision/months/YYYY-MM/`。`review-contract-20260927-165515/report/` 与 `status-fix-20260928-194626/report/` 均有统一 `metrics.json`、`audit.md` 和报告 manifest，来自各自已保存产物，不是再次运行原实验。以下保留完整目标合同；逐键 `correction_diff.csv.gz` 尚无证据可生成。不引入 Parquet 依赖或全历史宽表。

| 文件 | 键 / 必备字段 |
| --- | --- |
| `manifest.json` | 第 2.2 节身份字段；输出清单、行数、字节、校验哈希 |
| `calendar.csv` | `session_date,session_index,calendar_source,calendar_quality` |
| `months/YYYY-MM/edges.csv.gz` | `graph_asof,ts_code,peer_code,peer_rank,correlation,window_start,window_end,calculation_revision`；键 graph_asof+ts_code+peer_code |
| `months/YYYY-MM/features.csv.gz` | `signal_date,ts_code,graph_asof,eligibility_status,eligibility_reason,source_quality_flags`、25 个固定特征；键 signal_date+ts_code |
| `months/YYYY-MM/feature_quality.csv.gz` | `signal_date,ts_code,feature_name,valid_peer_count,missing_reason`；模型列不因此增加 |
| `months/YYYY-MM/events.csv.gz` | `signal_date,ts_code,cost_scenario,entry_date,deadline_date,entry_status,exit_status,exit_date,exit_reason,fill_kind,quantity,entry_price,exit_price,buy_cost,sell_proceeds,net_return,intraday_order_ambiguous,corporate_action_status` 及第 6.3 节五类标签的分场景字段 |
| `months/YYYY-MM/rule_metrics.csv.gz`、`model_evaluation.csv.gz` | 已保存的月度规则和模型摘要；不得替代完整的统一报告 |
| `predictions.csv.gz` | `recipe,split,signal_date,ts_code,raw_prediction,calibration_delta,score,rank,positive_selected`；含冻结排名，不按已知收益删行 |
| `calibration.json` | 两配方原生参数、训练日期、样本数、Top5 已解决数、delta、状态 |
| `report/metrics.json` | 已保存产物的分配方/年份/板块/TopK/筛选政策/成本场景汇总；分母、状态计数和原样/修订汇总差异齐全 |
| `correction_diff.csv.gz` | 原始与工程修订按键对齐，记录输入/特征/排名/状态/收益变化及原因；无变化也写表头 |
| `report/audit.md`、`report/manifest.json` | 人可读结论、证据局限、停止决定及所消费 manifest 和报告文件哈希 |

`net_return` 和五类标签均可空；预测 score 不是已实现收益。事件主键为 signal_date+ts_code+cost_scenario；配方通过冻结候选/预测表关联，避免给相同事件复制不同盈亏。CSV 布尔用 true/false，未知为空；JSON 不允许 NaN。

## 9. 账户与人工候选：当前未启动的设计

### 9.1 资金和执行

- 初始现金 50,000 元，不加杠杆、不摊低成本；最多 2 个持仓，每日新增最多 1 个。
- 单只占前一收盘净值最多 25%，新买后总投入最多 50%；已有持仓市值按当时可用标价计入。
- 计划每笔损失（止损价格损失+25bp/边冲击+双边佣金/税费）不得超过前一收盘净值 1%；枚举合法整数股数，取同时满足现金、仓位和风险预算的最大值。
- 主板/创业板买入为 100 股整数倍；科创板至少 200 股，此后可增加 1 股。最低股数也超预算则跳过，不强制买。
- 当日买入预算以隔夜可用现金为限，不把同一开盘假设卖出的资金立即重复使用。
- 冻结 Top1 没有通过开盘条件时当天不递补；Top5 仅供解释及研究观察。人工改买其它股票须标记为策略外交易。
- D2—D4 使用基于实际成交价的条件单/人工执行。D4 在收盘前预定退出，不能看完收盘后再假设以收盘价成交。
- 无真实成交记录只允许 `ohlc_proxy`；人工成交须记录成交时间、价格、股数和费用，不能由日线补造。
- 跌停、停牌、公司行为未知导致未完成退出时，不释放现金或数量；记录延迟。净值不能定价时保留估值质量并暂停新增订单。
- 净值相对历史已知净值高点回撤达到 10% 后暂停新增交易，继续处理已有退出；不自动重置高点或冷却若干日后重启。

它是待验证的风险政策，不是已实现的 10% 损失保证。手算：主板 10 元买入、名义止损 9.60 元、q=1,000 股，价格损失为 400 元；还需计费用和冲击。不能仅以 400<=500 判定通过完整风险预算。

既有 [backtest.engine](../../../src/mystery_quant/backtest/engine.py) 是收盘决策/开盘处理的旧研究引擎；不能把日内 high/low 塞入旧 OpenEvent，借此假装具备盘中成交时点。

### 9.2 候选记录字段与空结果

以下为未来人工候选表的完整最小字段；当前 recommendation_ready=false，只能发布研究说明，不能输出“已验证推荐”。

| 字段 | 类型 / 含义 |
| --- | --- |
| `signal_date,intended_entry_date,deadline_date` | ISO date；后两者日历未知时为空 |
| `ts_code,name,board,rank` | 股票身份与冻结排名；name 仅来自有效快照 |
| `contract_id,run_id,calculation_revision,research_status` | 来源和研究状态 |
| `score,score_kind` | 代理收益估计；固定 score_kind=calibrated_net_return_25bp，不显示为概率 |
| `reference_close,entry_gap_min,entry_gap_max` | T 日参考收盘及 ±2% gap；实际 gap 基准为 D1 的已知 pre_close |
| `indicative_entry_low,indicative_entry_high` | T 收盘×0.98/1.02 的指示区间；除权等情况下不得假定等于明日有效区间 |
| `take_profit_ratio,stop_loss_ratio` | 8%/12%、4%/6%，实际价格随人工成交价确定 |
| `position_cap_fraction,total_exposure_cap_fraction,planned_loss_cap_fraction` | 0.25、0.50、0.01 |
| `minimum_buy_quantity,buy_quantity_step,suggested_quantity` | 主板/创业板 100/100；科创板 200/1；预算或成交价不明时建议数量为空 |
| `pattern_tags,peer_explanation,industry_label,industry_snapshot_date` | 整理/修复解释、联动信息、可用的真实行业快照 |
| `data_quality_flags,missing_evidence,manual_check_required` | 可执行性证据缺口；不伪造当前 ST、停牌或成交状态 |
| `recommendation_ready,execution_mode` | 当前 false、research_only；不是自动交易接口 |

空结果为 `status=no_candidates`、`recommended=null`，候选 CSV 仅有表头；报告 `reason`。不得以旧规则、随机股票、过期候选或另一个消融模型补足名额。若分数全不正，完整排名可保存在研究表，但人工推荐表仍为空。

## 10. 七张实现任务卡

截至 2026-09-29，任务 1—5 的模块及对应离线测试文件已存在；任务 6 的汇总报告与状态对账已验收，逐键差异仍缺原型逐笔证据，任务 7 冻结。下面保留各卡的合同与验收命令；文件存在及真实复现完成不等于本次文档修订重新运行了测试。完成报告仍分别列出工程变更、离线测试、真实复现证据和未完成事项。

### 任务 1：冻结输入与数据合同

**进度：已实现，`tests/test_surge_data.py` 已存在；已保存的修订产物记录了月度输入身份。**

- 前置：阅读协作规范、核对工作树、确认当前研究停止；只做有明确范围的复现审计。
- 允许模块：`selection/surge_contract.py`、`dataset/surge_workflow.py`、`tests/test_surge_data.py`；优先复用 repository，不为了本轮扩大公共 API。
- 输入：repository 的注册 raw 数据、最新分区观测、实际日历。
- 输出：字段/单位校验、输入身份、合格与未知状态；临时 CSV。
- 伪代码：确定月份 → 获取真实月初及前缀 → 读 raw/observations → 主键和价格校验 → 记录内容摘要 → 按键输出。
- 正常例：T 有成功 ST 空分区且无该股记录，可判未标 ST。异常例：ST 分区未知，必须输出 unknown。
- 验收：`uv run --no-sync pytest tests/test_surge_data.py`；临时 DuckDB 验证日历缺行、重复键、单位和源表只读。
- 完成标准：字段全集与注册表匹配，所有未知有原因，相同输入跨块身份一致。
- 停止条件：源身份变动、日期覆盖不足或不能确定分区证据；不自动回补。

### 任务 2：时间轴、费用和执行标签

**进度：已实现，`tests/test_surge_labels.py` 已存在；修订产物保存了双成本场景事件。**

- 前置：任务 1 完成；先标明 literal 与工程修订。
- 允许模块：`strategies/surge_policy.py`、`dataset/surge_labels.py`、`tests/test_surge_labels.py`。
- 输入：冻结候选、D1—D4 的 typed bars/status、日历、费用合同。
- 输出：逐场景 events、五类标签、执行状态和歧义标记。
- 伪代码：冻结意图 → D1 资格 → D2 起检查开盘穿越/双触价/期限 → 计含费盈亏或保留未知。
- 正常例：D2 单独触及止盈，记录止盈代理。异常例：D4 停牌，记录 blocked，不编卖出价。
- 验收：`uv run --no-sync pytest tests/test_surge_labels.py`；覆盖 D1 禁卖、跳空、双触价、尾部、公司行为和两个成本场景不同状态。
- 完成标准：禁止未来价格参与入场排序，费用仅扣一次，未知不参与已解决均值。
- 停止条件：无法解释原脚本与修订标签差异，或算出不可支付的账户交易却称为真实成交。

### 任务 3：联动图与 25 列特征

**进度：已实现，`tests/test_surge_features.py` 已存在；月度图、特征和质量表已保存。**

- 前置：任务 1；无需训练或真实供应商请求。
- 允许模块：`factors/surge_features.py`、`tests/test_surge_features.py`。
- 输入：历史 raw 帧、日历、板块编号、固定参数。
- 输出：edges、25 列特征和 feature_quality；不添加模型列。
- 伪代码：定位真实月初 → 120 日去板块中位数 → 相关性 Top20 → 当日逐列有效集合 → 加权聚合 → 固定列序。
- 正常例：同一月不同分块得到同一图。异常例：某邻居成交额缺失，该列重新归一化并保留计数。
- 验收：`uv run --no-sync pytest tests/test_surge_features.py`；手算、并列邻居、自身排除、未来扰动、月中分块、缺失权重。
- 完成标准：列名/公式/窗口/单位逐项对照第 4 节，工程修订与 literal 差异有清单。
- 停止条件：特征使用未来、历史行业回填或批次改变图；不得调窗口掩盖差异。

### 任务 4：固定规则负对照

**进度：已实现，`tests/test_surge_rule.py` 已存在；原样日志与修订月度规则指标已保存。**

- 前置：任务 2、3 完成；保留审计附录原脚本。
- 允许模块：`research/surge_probe.py`、`tests/test_surge_rule.py`。
- 输入：规则资格、图/特征、冻结日期、事件标签。
- 输出：shape_only 与 peer_diffusion 的冻结 Top5、Top1 和样本漏斗。
- 伪代码：pattern 内分位数 → 两种规则各自筛选 → 稳定 Top5 → 关联标签 → 汇总所有状态。
- 正常例：分数并列按代码升序。异常例：第一名未买入，不能把第二名回填成原 Top1。
- 验收：`uv run --no-sync pytest tests/test_surge_rule.py`；原样真实复现仅在另有明确执行范围时使用审计附录命令。
- 完成标准：日期、资格、shape/full 权重和无递补语义与原型一致；修订数字有独立身份。
- 停止条件：需要改形态、月份或权重才与报告一致；负收益不是修规则的理由。

### 任务 5：固定模型消融与校准

**进度：已实现，`tests/test_surge_model.py` 已存在；多轮同窗口修订评估表一致，经济结果仍为负。**

- 前置：任务 2、3；只对有限窗口复现，不全历史训练。
- 允许模块：`model/surge_backend.py`、`tests/test_surge_model.py`。
- 输入：派生 features/events CSV、固定切分、原生 LightGBM 参数。
- 输出：两个消融配方的校准和预测；不发布权重指针，不从测试集挑赢家。
- 伪代码：先切日期 → 已解决训练行日期等权 → 120 轮拟合 → 校准 Top5 residual → 测试冻结 Top1/5 → 展示两种筛选政策。
- 正常例：训练标签终点早于校准开始。异常例：校准无已解决 Top5，返回证据不足，不以 delta=0 继续。
- 验收：`uv run --no-sync pytest tests/test_surge_model.py`；使用小型合成 CSV 检查列序、切分、日期权重、校准集合和零候选。
- 完成标准：25/17 列严格匹配、恰好两个研究拟合、没有 sklearn、没有额外搜索；原附录另有一次无关收益的微型 native API 冒烟拟合。
- 停止条件：配方不收敛/不可训练、样本不足或真实结果为负；不更换模型。

### 任务 6：报告、差异与停止决定

**2026-09-29 收尾决定：汇总报告已交付；原型逐键差异登记为证据缺口，结束当前追补。** 下段“部分完成”描述原完整合同的履约范围，不是要求继续重跑原实验。逐键产物不标为已交付，也不伪造空表表示无差异；新的执行、成本和校准诊断移至[后续路线图](surge-peer-v1-next-development.md)。

**进度：部分完成。** `research/surge_reporting.py` 已对 9 月 27 日和 28 日的已保存原样日志与修订产物完成哈希、规则状态、模型评估和汇总层对账；两次均生成 `report/metrics.json`、`report/audit.md`、`report/manifest.json`，`tests/test_surge_reporting.py` 提供合成验收。原样脚本只保存汇总 stdout，没有逐笔原型 CSV，故逐键 `correction_diff.csv.gz` 仍不可得；不得凭汇总值伪造逐笔配对。任务 1 的 `input_status` 已接入任务 3 特征资格及规则冻结；9 月 28 日 `status-fix-20260928-194626` 的修复后复现验收见[审计补记](surge-peer-v1-algorithm-audit.md)和[本地报告](../../../outputs/surge_peer_v1/status-fix-20260928-194626/report/audit.md)：6,439 条信号日非 `valid` 特征行均为 `unknown`，无违规进入规则候选；本窗口无 `invalid` 行，其行为仍由离线合成测试覆盖。25bp/边结论仍为负，继续标志仍为 false，不把报告完成视作继续经济研究的授权。

- 前置：已取得对应实验的冻结排名与所有状态，不能只给已解决交易。
- 允许模块：`research/surge_reporting.py`、`tests/test_surge_reporting.py`。
- 输入：候选、标签、预测、校准和来源身份。
- 输出：第 8.2 节证据文件，分母齐全，推荐标志保持 false。
- 伪代码：核对计数守恒 → 分层汇总 → 对齐原/修订键 → 报差异和证据局限 → 输出停止决定。
- 正常例：未买入仍在信号数中，收益均值分母只含已解决。异常例：8 笔亏损不能描述为全市场模型无效；2 笔盈利不能描述为已通过。
- 验收：`uv run --no-sync pytest tests/test_surge_reporting.py`；检查零样本、全未知、负收益及未保存权重时的报告。
- 完成标准：执行完成与研究结论分开，所有推荐/指针发布分支均未启用。
- 停止条件：计数不守恒、产物身份不一致、任何形式的事后择优或静默覆盖。

### 任务 7：账户和人工推荐

**进度：冻结，未实现。**

- 前置：**当前不满足**；本轮负诊断不允许自动启动。需要新的继续依据与明确任务范围。
- 允许模块：当前无；未来边界为 backtest、selection 和 CLI，不能修改根级 run 默认行为。
- 输入：未来已评估的冻结信号、开盘/日内代理事件、资金政策、真实人工成交记录。
- 输出：第 9 节账户和候选；当前只保留设计说明。
- 伪代码：既有持仓退出 → 隔夜现金预算 → 合法股数及风险校验 → 新仓 → 净值与回撤 → 次日暂停状态。
- 正常例：科创板 200 股超过预算则不买。异常例：退出受阻还释放资金，验收失败。
- 未来验收命令：实现后才可用 `uv run --no-sync pytest tests/test_surge_account.py tests/test_surge_candidates.py`；本次不要创建这些文件。
- 完成标准：真实/代理成交分离、净值对账、空池合法、四日计划与延期退出并存。
- 停止条件：本轮继续标志仍为 false；不能以任务 1—6 的工程通过替代经济证据。

## 11. 验收清单、交付格式与停止条件

### 11.1 必须覆盖的行为

本表是完整合同的验收目标，不代表每项已通过；`REPORT-01` 的汇总与状态对账已完成，但逐键差异缺少原型逐笔证据；`BUDGET-01` 的账户风险预算属冻结的任务 7。

| 测试 ID | 场景 / 预期 |
| --- | --- |
| PIT-01 | 扰动 T+1 之后数据，T 的 25 列、图、资格和排名不变 |
| PIT-02 | 相同月在月初/中间分块开始，月度图和窗口结果一致 |
| PIT-03 | 行业未来快照、今天存续股票列表不能影响历史选股 |
| DATA-01 | 缺行不压缩日历；成交额千元转元；ST 无观测为 unknown |
| GRAPH-01 | 排除自身，最多 20 个正相关邻居；并列按代码；少于 10 个为不可用 |
| GRAPH-02 | 逐列缺失权重重归一化；数量不足时不生成零值 |
| LABEL-01 | D1 触及目标不计可卖成功；标签右侧至少覆盖 T+4 |
| LABEL-02 | 次日涨停却仍低于买入价，涨停标志与收益分别正确 |
| EXEC-01 | 跳空穿越止损按更差开盘代理；双触价明确歧义并先止损 |
| EXEC-02 | 停牌/跌停/缺价格/公司行为未知均保留状态，不伪造卖出 |
| COST-01 | 双边最低佣金、单边税费、分取整、冲击不重复、空订单无费用 |
| BUDGET-01 | 两市场股数规则正确；含费现金及 1% 计划风险预算均满足 |
| MODEL-01 | 训练标签不穿越校准/测试；17/25 列、日期权重、120 轮一致 |
| MODEL-02 | 校准为空停止；测试不重估 delta；排名不看标签可用性 |
| REPORT-01 | 信号数=所有状态之和；无已解决样本的收益为 null |
| STOP-01 | 负诊断和证据不足均不发布候选推荐或模型指针 |

### 11.2 验收命令与本次范围

2026-09-29 本次交付为三份文档：新增后续路线图，更新本开发书和配套审计。检查 UTF-8、相对链接、代码引用、嵌入脚本哈希、参数和已报告数字一致性，以及 `git diff --check`。**不因文档校验重新运行真实数据实验**。已有离线测试文件及 9 月 27—28 日的只读复现属于此前交付，本次分别核对其存在与本地产物，不把存在性写成新运行记录。任务 6 原型逐键差异保留为缺口，任务 7 冻结，后续诊断尚未实施。

后续功能修改的标准检查按顺序执行：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

不要将上面的检查标成已经运行。fake/合成验收与活动库只读复现分别记录，不要求为文档修改跑全套测试。

### 11.3 继续/停止的最终约定

- 本次探索只支持“没有继续扩大投入的正面依据”，不支持“所有联动研究必然无效”。
- 现有固定规则为负，加入联动的模型未改善这次测试，正收益筛选后的交易数少且亏损：当前决定保持停止。
- 本轮从未冻结或执行完整账户的统计晋级门槛。不得在看到结果后补一个容易通过的门槛，亦不得称本次通过了正式 OOF/前瞻检验。
- 原样复现不是一次新的独立验证；工程修订后的正收益也只能是同配方回溯结果，不自动打开任务 7。
- 原因是计算错误时，保留原结果并修订、对账；原因是经济结果不佳时，停止。新增真实行业等数据或提出另一经济假设，应另立合同。
- 最终完成报告固定列出“文档/代码交付”“离线验收”“真实证据”“未完成事项”，不把开发完成、训练完成和策略通过写成同一结论。
