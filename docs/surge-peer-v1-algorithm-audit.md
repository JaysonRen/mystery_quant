# surge_peer_v1：算法详细审计与先导实验记录

> 审计日期：2026-09-26。配套文件：[开发与复现合同](surge-peer-v1-development.md)。
>
> **结论：当前配方未通过先导诊断，停止扩大构建、训练和推荐开发。**
> 已完成的是活动库只读盘点、固定规则事件诊断和两个固定输入组的模型消融。
> 没有完整 5 万元账户回放，没有独立前瞻观察，没有策略通过、权重晋级或实盘推荐。
>
> 本文件保存本次会话输出中的数字、算法定义和实际执行脚本；不是旧研究产物或本次逐笔成交文件的备份。

## 1. 结论、证据层级与停止决定

用户确认的研究约束为：主板、创业板和科创板均可研究；主板买入后上涨 8%、双创上涨 12% 作为大涨目标；买入当天为 D1，D4 最迟计划退出；可人工盘中执行或使用条件单；5 万元账户从净值高点回撤 10% 暂停新增交易。

在发现没有历史行业成分后，用户选择先用现有数据构造联动群。固定打分诊断为负后，用户又选择“仅一次受控学习实验，固定配方，失败即停止”。本次没有继续搜索模型或门槛。

| 诊断 | 已解决事件 | 平均净收益 | 25bp/边净收益 |
| --- | ---: | ---: | ---: |
| 固定联动规则，2021/2023/2025 一季度 Top5 合计 | 709 | -0.1260% | -0.4178% |
| 个股＋市场模型，2024 一季度 Top1 | 52 | -0.6106% | -0.8401% |
| 个股＋市场＋联动模型，同期 Top1 | 50 | -1.8161% | -2.0424% |
| 联动模型校准得分>0 的同期 Top1 | 8 | -6.8257% | -7.0344% |

基本场景已经含 10bp/边冲击和费用；25bp 是更高冲击场景，不是将 25bp 直接从均值扣掉。收益是按独立事件计算的比率平均，不能与账户总收益或 CAGR 等同。

固定规则与学习模型使用不同资格、时间和样本量，不能从这张表推断模型相对规则的优劣。有效消融是同一学习窗口内的 17 列与 25 列比较；本次结果没有提供联动特征改善最推荐标的的证据。

| 证据层 | 本次具备的内容 | 不具备的内容 |
| --- | --- | --- |
| 数据事实 | 只读 SQL 的表、行数、日期、字段可用性与分区观测 | 历史供应商版本、新闻/行业归属知识时点 |
| 原型运行 | 两份脚本成功完成，原生 LightGBM 两个消融拟合 | 可维护的正式模块、fake SDK/完整回归验收 |
| 经济观察 | 在明确简化下的负代理收益、样本数量、压力结果 | 完整可交易账户、不确定性下界、无偏独立样本外 |
| 人工交易 | 已明确目标和计划边界 | 真实委托、成交、条件单触发、资金曲线 |

当前机器可读决定应为：

```json
{
  "contract_id": "surge_peer_v1",
  "evidence_level": "exploratory_ohlc_proxy",
  "diagnostic_result": "negative",
  "continue_full_build": false,
  "recommendation_ready": false,
  "full_account_status": "not_run",
  "forward_observation_status": "not_run"
}
```

这是投入和证据判断，不是证明所有联动方法无效的统计定理。本轮没有预先注册完整账户晋级阈值；不能事后补一套门槛宣称正式研究通过或正式 OOF 已完成。

## 2. 本次身份与未保存证据

| 项目 | 记录 |
| --- | --- |
| 工作目录 | `D:\Project\mystery_quant` |
| 文档交付前 HEAD | `2f9d5d8ac5df8fc8a31dbbfd427c4077e1695710` |
| 实验前后 Git 状态 | 本轮规划时工作树干净；文档交付新增两份 Markdown |
| 活动库 | `data/market.duckdb`，连接明确 `read_only=True` |
| 数据库文件大小 | 4,374,409,216 字节 |
| 数据库修改时间 | 2026-09-11 07:16:55 UTC（原检查显示到秒） |
| DuckDB / numpy | 1.5.5 / 2.2.6 |
| pandas / LightGBM | 3.0.5 / 4.7.0 |
| Python | 原始实验摘要未记录完整版本；复现应另行记录，不补写为当时已记录 |
| 原始实验产物 | 仅进程 stdout；数据、特征、标签和模型均在内存，退出后未保存 |
| 本次数据库内容哈希 | 未计算完整库 SHA-256；大小和 mtime 不等于内容级不变证明 |
| 原规则脚本耗时 | 58.4 秒，环境相关，不作为验收阈值 |
| 原生模型脚本耗时 | 177.1 秒，包含读数、特征、两个真实拟合和一次微型 API 冒烟 |
| 内存 | DuckDB 设置 768MB、禁临时 spill；不等于 Python/numpy 进程 RSS 限额，未采集峰值 RSS |

本次文档写入时没有重跑两个真实实验。以上收益取自同一会话前一阶段已显示的输出；附录给出当时的完整脚本供后续复现。文件大小、mtime、工作树已复核；不能据此声称做过逐行输入快照或哈希归档。

规划时核对的源文件 SHA-256：

| 文件 | SHA-256 |
| --- | --- |
| `src/mystery_quant/data/schemas.py` | `2924aeccc1d330e19adfa140c3a4ef75accbc5e24782b2a21c8b2fa66c054352` |
| `src/mystery_quant/data/repository.py` | `924dd3ca0e918734bb371d86003ae8f7e7b84383c9dc56bd16e136809975939e` |
| `docs/archive/README.md` | `115a964a14b92667c0c189c8ed6d0c3cb1f92168f133630639942eb9a232b024` |

早期模型调用尝试使用 LGBMRegressor，在建立模型时因缺少 scikit-learn 报错；当时数据准备已完成，但研究模型尚未拟合。之后改用现有依赖的 lightgbm.train，保持同一经济配方。这个错误属于接口/环境问题，与最终负收益是两件事。附录 B 保存成功运行的原生版本；不以安装 scikit-learn 作为后续前置条件。

## 3. 数据库实际边界

### 3.1 表和历史覆盖

以下是在本次规划中对活动库实际查询得到的数值，不是从归档猜测：

| raw 表 | 行数 | 不同股票数 | 起始日期 | 截止日期 |
| --- | ---: | ---: | --- | --- |
| stock_basic | 33,291 | 5,552 | 2026-08-21 | 2026-09-10 |
| stock_daily | 10,803,716 | 5,466 | 2016-01-04 | 2026-09-10 |
| stock_daily_basic | 10,803,703 | 5,466 | 2016-01-04 | 2026-09-10 |
| stock_adj_factor | 11,010,809 | 5,468 | 2016-01-04 | 2026-09-10 |
| stock_st | 338,801 | 779 | 2016-08-09 | 2026-09-10 |
| stock_suspend | 187,273 | 3,811 | 2016-01-04 | 2026-09-10 |
| stock_limit | 10,982,794 | 5,466 | 2016-01-04 | 2026-09-10 |
| stock_factor_pro | 10,802,067 | 5,463 | 2016-01-04 | 2026-09-10 |
| **合计** | **54,962,454** | 不将表间股票数相加 | — | — |

另有三张 meta 表：sync_run、sync_checkpoint、dataset_partition_observation；没有行业历史表或派生业务表。八个 raw checkpoint 均为 2026-09-10。checkpoint 是同步状态，不替代逐字段、逐股票的覆盖检查。

| 年份 | daily 行数 | 不同股票数 | 有行情的市场日期数 | open/close/vol/amount 任一 NULL 行数 |
| --- | ---: | ---: | ---: | ---: |
| 2016 | 642,209 | 3,036 | 244 | 0 |
| 2017 | 743,941 | 3,468 | 244 | 0 |
| 2018 | 817,583 | 3,571 | 243 | 0 |
| 2019 | 885,332 | 3,768 | 244 | 0 |
| 2020 | 946,205 | 4,155 | 243 | 0 |
| 2021 | 1,059,106 | 4,620 | 243 | 0 |
| 2022 | 1,146,505 | 4,948 | 242 | 0 |
| 2023 | 1,209,700 | 5,142 | 242 | 0 |
| 2024 | 1,233,444 | 5,171 | 242 | 0 |
| 2025 | 1,248,134 | 5,212 | 243 | 0 |
| 2026 | 871,557 | 5,237 | 168 | 0 |

“NULL 为 0”不是对停牌缺行、错误价格、所有非键列或整个日历完整性的证明。

### 3.2 行业与其它字段可用性

| stock_basic 快照日 | 行数 | industry 非空 | 不同行业数 |
| --- | ---: | ---: | ---: |
| 2026-08-21 | 5,545 | 5,218 | 110 |
| 2026-09-02 | 5,548 | 5,221 | 110 |
| 2026-09-04 | 5,548 | 5,221 | 110 |
| 2026-09-07 | 5,549 | 5,222 | 110 |
| 2026-09-08 | 5,549 | 5,222 | 110 |
| 2026-09-10 | 5,552 | 5,225 | 110 |

stock_basic 的 L/D 行数跨六个快照合计为 31,293/1,998，**不是** 1,998 只不同退市股票。不能使用这些快照给 2016—2025 每天回填行业或存续资格。

| 表 / 字段 | 全表行数 | 非空数 | 含义 |
| --- | ---: | ---: | --- |
| daily_basic.turnover_rate | 10,803,703 | 10,803,703 | 本轮消费 |
| daily_basic.turnover_rate_f | 10,803,703 | 10,793,264 | 有缺失，本轮不加列 |
| daily_basic.volume_ratio | 10,803,703 | 10,753,477 | 不能与自算 amount_ratio 混用 |
| daily_basic.circ_mv | 10,803,703 | 10,803,703 | 本轮消费，仍需检查正有限值 |
| daily_basic.free_share | 10,803,703 | 10,792,350 | 本轮不消费 |
| factor_pro.close_hfq | 10,802,067 | 10,802,067 | 本轮不消费 |
| factor_pro.ma_hfq_60 | 10,802,067 | 10,644,727 | 本轮不消费 |
| factor_pro.atr_hfq | 10,802,067 | 10,748,767 | 本轮不消费 |
| stock_limit.pre_close | 10,982,794 | 10,898,389 | 不得假定总有值 |
| stock_limit.up_limit/down_limit | 10,982,794 | 各 10,982,794 | 仍需合法价格校验 |

按每个 dataset/partition_date 最新 observed_at 查询，daily、daily_basic、adj_factor、factor_pro、limit、suspend 各有 2,598 个 rows_observed 分区及 1,302 个 empty_confirmed 分区；stock_st 为 2,426/1,474，stock_basic 有 6 个 rows_observed。这些确认空分区不能被当成股票价格为零。ST 最早实际记录日期为 2016-08-09，不据此单独推断此前每只股票的历史 ST 信息一定完整。

### 3.3 可以计算和不能计算的“深度”

| 可计算的跨股票信息 | 正确解释 | 不能扩张成 |
| --- | --- | --- |
| 联动群收益与趋势变化 | 共同价格行为的描述 | 已证实的真实行业驱动 |
| 群内上涨比例、收益偏离 | 扩散、同步或分化的代理 | 资金从龙头流入跟随股 |
| 成交额活跃度、换手率 | 交易活跃程度 | 主力净买入、筹码归属 |
| 个股相对邻居收益 | 近期领先/落后 | 必然补涨或领先因果关系 |
| 整理振幅、相对高点 | 价格结构与波动压缩 | 未来突破方向已确定 |

外部文献支持把行业/股票网络作为可检验的问题，但不能证明 A 股买入后 3 个可卖日的 8%/12% 收益目标。[行业动量论文](https://onlinelibrary.wiley.com/doi/abs/10.1111/0022-1082.00146)、[联动网络论文](https://arxiv.org/abs/2201.08283)均不构成本项目的盈利证据。

## 4. 历史失败经验与本轮响应

以下是归档记录，本次没有重新计算旧实验的逐笔收益。原 outputs 已删除的事实以[当前实验索引](archive/README.md)为准；旧归档中的“本机保留”只描述当时状态。

| 旧证据 | 已知事实 | 本轮响应 |
| --- | --- | --- |
| [旧涨停研究](archive/limit-up-experiment-history.md) | 分类/排名改善未稳定转成费后账户收益 | 分别报告触价、止盈和费用后收益 |
| [多因子共振](archive/multi-factor-resonance-failure-lessons.md) | 输入缺失、因子筛选拒绝和经济门槛失败不同 | 数据身份、程序状态、经济判断分列 |
| [short_swing_v1](archive/short-swing-rule-research-rejection-20260921.md) | 62 笔，总收益 -2.912380%，25bp -5.854080% | 不用小样本相对排名包装正证据 |
| [Round2 M2](archive/swing-round2-m2-rule-research-20260924.md) | 2,460 笔，基本账户 -75.245280%，25bp -96.683820% | 先小诊断，不先构建全历史复杂账户 |
| [Round2 M3](archive/experiment-consolidation-20260924.md) | 两个模型均未通过校准；求解器修复后仍亏损 | 原生接口修复不等于经济改善 |
| [V3 首折](archive/swing-v3-first-fold-insufficient-evidence-20260925.md) | 校准 B 仅 4 笔、2 个入场日，后续未运行 | 同时查看收益和实际机会数；不调整筛选线制造通过 |

V3-0 对旧 M2 的现金归因记录毛损益 +1,277,980 分、费用及冲击 5,040,244 分、净损益 -3,762,264 分。这解释旧账户的成本侵蚀，不能据此断言本轮所有亏损也都由费用造成。两套研究的样本、政策和账户不同。

## 5. 算法逐项审计

完整公式、列序及窗口以[开发合同](surge-peer-v1-development.md)第 3—7 节为准。下表解释这些公式的假设和可能失效路径，不授予更换公式的权限。

| 公式组 | 经济假设 | 失效可能 | 时点/工程检查 |
| --- | --- | --- | --- |
| 120 日残差相关图 | 去掉交易板块共同波动后，相关股票仍提供背景 | 相关性不稳定、噪声边、去中位数并不等于完整风险中性化 | 月初前冻结、禁止未来重建、排除自身 |
| r1/r3/r5/r20 | 收益路径含有继续或修复信息 | 短期反转、过热、期限不匹配 | r1 为供应商 pct_chg；多日收益为复权端点比值 |
| 隔夜/日内分解 | 市场反应发生在不同交易时段 | 买入前收益不可赚，隔夜缺口吞掉机会 | T 日分解不能换成 D1 日内数据 |
| 高点/均线/收盘位置 | 结构能够描述整理与修复 | 形态只是描述，不保证方向 | 箱顶排除 T；MA20 包含 T；H=L 缺失 |
| 振幅比/波动率 | 收缩可能积累突破机会 | 也可能继续横盘或向下突破 | 振幅比不含 T，波动率含 T 且 ddof=1 |
| 活跃度/换手/市值 | 交易关注度与可成交性有信息 | 成交放大也可能是出货，市值暴露并非 alpha | 单位固定，日线量不是开盘时已知成交量 |
| board_r1/breadth | 当前市场环境影响后续表现 | 训练期状态关系不稳定，危机状态外推失败 | 包含自身但只使用 T；不冒充行业因子 |
| peer_r3/r20/acceleration | 群体趋势可能向相关个股传播 | 同步上涨已充分反映、领先者转弱 | 月度邻居固定、当日收益可用；加速度是线性代理 |
| peer_breadth/amount_ratio | 多股参与比单股拉升更有信息 | 拥挤或耗竭也表现为普涨放量 | 逐列有效邻居及分母，未知不计零 |
| peer_minus_self | 落后群体可能有补涨空间 | 落后可能有基本面原因，越落后越弱 | 不作因果断言；不临时筛“更落后” |
| peer_dispersion/weight_mean | 分化和联动质量有助于辨别背景 | 高相关只是共同风险；偏离高也可能不可控 | dispersion 是相对全市场中位数的 RMS；weight_mean 除固定 20 |
| 浅层 LGBM 净收益回归 | 可学习有限非线性相互作用 | 抽样拟合日期少、市场状态主导、分布变化 | 固定配方、分时间拟合/校准/测试 |
| Top5 residual 偏移 | 修正入选头部的预测偏差 | 校准期与测试期偏差不稳定 | 校准先排候选再看可用标签，测试不重校准 |
| 正收益筛选 | 仅保留具有经济意义的预测 | 预测错误集中于少数极端日期 | 同时显示不筛选结果；不能用预测值当真实收益 |

**归因边界：**本次模型分裂次数主要落在市场收益和广度上，可以说模型大量使用市场状态信息；不能仅凭 feature_importance 断言某个因子导致亏损。原型没有做 SHAP、因果分析或市场状态完整消融。

### 5.1 已识别的原型限制和修订要求

| ID | 原脚本的实际处理 | 对解释的影响 | 审计要求 |
| --- | --- | --- | --- |
| A01 | 日历为 raw daily 日期并集 | 未独立核验官方完整交易日历 | 保留 observed_calendar_only；不以工作日填空 |
| A02 | 当前供应商历史快照，没有完整发布/修订时间 | 日期截断不等于严格知识时点回测 | 输出来源局限，不宣称完整 PIT 证明 |
| A03 | 缺 ST/暂停行直接视为无记录；当次先查询过分区摘要 | 运行脚本未对每个事件逐项验证最新成功分区 | 工程版消费 repository 分区观测，未知单列 |
| A04 | 任何 suspend 记录（包括 R）都排除；未来窗口任意记录均未知 | 可能过度排除正常复牌/可成交窗口 | 原样复现保留；有合成证据后修订，并列差异 |
| A05 | 邻居特征共享 r3 有效集合和分母，nansum 略去部分缺失值 | 缺失可能等价于零贡献，未统计受影响数量 | 工程版逐特征有效集合重归一化；不能假定结果改善 |
| A06 | argpartition 决定并列 Top20 的边界 | 不承诺跨平台并列边完全相同 | 工程版按相关性、代码确定顺序，保存新图 |
| A07 | q 在冲击/费用前按 10,000 元计算 | 含费支出可能超预算，不是实盘现金账 | 原始事件保留；账户版另作整数股与含费预算 |
| A08 | 用未来整个 T—D4 窗口判公司行为或价格完整性 | 即使早已退出也可能被归未知 | 修订按真实事件使用范围处理，保留候选和差异键 |
| A09 | 开盘跌停即整体 unresolved，无后续延期回放 | 没有完整阻塞损失/占仓路径 | 不把其当零收益；账户阶段继续保留持仓 |
| A10 | 10bp/25bp 必须同时可计算才保留事件 | 形成共同已解决样本，不能当场景独立账本 | 工程版逐场景报告并保留共同样本对照 |
| A11 | 止盈止损双触价先止损、成交价另乘冲击 | 只能是日线代理，不能证明成交顺序或严格上下界 | 单列歧义；真实条件单靠人工成交记录 |
| A12 | 目标触价扫描 D2—D4，可能晚于止损 | 触价率会高于可兑现止盈率 | 五种标签分离；原统计不得改名为止盈成功率 |
| A13 | d4net 是另一个简化收盘价格代理 | 未完整独立验证 D4 阻塞，不能择优替换政策 | 仅作描述，不能因其好看而改退出期限 |
| A14 | 不作逐分/价档取整；浮点费用 | 与账户实际扣款有差异 | 工程版金额分取整、冲击只扣一次 |
| A15 | 选股事件重叠、重复股票、每天独立预算 | 事件均值不等于资金利用后的可实现收益 | 不相乘成年化，不作为完整账户 |
| A16 | 市场/联动归一化使用完整当日 raw 横截面 | 是 T 收盘信息，但含新股、ST 等市场成分 | 定义保持固定，不事后改成更有利基准 |
| A17 | 首次 sklearn 包装接口失败，后改原生 API | 是工程故障，不是经济拒绝原因 | 仅保留 native 成功结果，不新增依赖 |
| A18 | 无逐笔 CSV、权重、完整输入指纹和 RSS | 摘要不能完成逐笔审计和资源上限证明 | 后续复现新增身份与逐项产物，不补造原件 |

未对 A05、A08 等问题做反事实收益复算。因此只能确认实现存在相应限制，不能量化它们解释了多少亏损，也不能把技术修订当作策略复活依据。

## 6. 固定规则实验完整摘要

### 6.1 设计与漏斗

固定原型先将 r1 限于 0 至主板 4%/双创 6%，再检查整理或修复形态；学习实验允许负 r1 且不做形态硬门控。两者差异在运行前固定，原脚本全部见附录。

| 年份 / Q1 | 信号日 | 基础资格行 | pattern 行 | peer context 行 | shape 冻结 Top5 | peer 冻结 Top5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 | 58 | 35,299 | 5,699 | 2,835 | 290 | 251 |
| 2023 | 59 | 59,913 | 14,451 | 8,620 | 295 | 284 |
| 2025 | 57 | 74,448 | 17,068 | 9,456 | 285 | 263 |
| 合计 | 174 | 169,660 | 37,218 | 20,911 | 870 | 798 |

peer 的有信号日期为 54、58、54，合计 166；其余日期没有补位。基础资格行是 stock-date 数，不是股票数或独立交易数。

| 年份/月 | 图节点 | Top20 槽位正权重中位数 |
| --- | ---: | ---: |
| 2021-01 / 02 / 03 | 1,965 / 1,984 / 1,833 | 0.3496 / 0.3592 / 0.3704 |
| 2023-01 / 02 / 03 | 2,446 / 2,400 / 2,941 | 0.4482 / 0.4509 / 0.4461 |
| 2025-01 / 02 / 03 | 3,884 / 3,223 / 3,595 | 0.4329 / 0.4361 / 0.4303 |

节点资格本身受连续历史和流动性限制，不能称“覆盖当时所有股票”。图中位数不是相关性显著性检验。

### 6.2 所有状态数量

| 年份 / 配方 | 信号 | resolved_proxy | not_bought | 最低股数不足 | 公司行为未知 | 退出跌停受阻 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 shape | 290 | 245 | 17 | 14 | 13 | 1 |
| 2021 peer | 251 | 201 | 12 | 24 | 14 | 0 |
| 2023 shape | 295 | 273 | 10 | 12 | 0 | 0 |
| 2023 peer | 284 | 264 | 6 | 14 | 0 | 0 |
| 2025 shape | 285 | 262 | 17 | 3 | 2 | 1 |
| 2025 peer | 263 | 244 | 11 | 8 | 0 | 0 |
| 合计 shape | 870 | 780 | 44 | 29 | 15 | 2 |
| 合计 peer | 798 | 709 | 29 | 46 | 14 | 0 |

上述窗口的原输出没有 entry_unknown 或 exit_unknown 事件；不能推广成全库没有这些情形。所有状态列相加等于冻结信号数。

### 6.3 逐年收益与触价

以下收益列单位为 **bp**，100bp=1%；盈利比例、触价比例单位为 **%**。触价只在已解决样本中计算，不是全部信号的成功率。

| 年份 / 配方 | 已解决 | 10bp 净均值 | 25bp 净均值 | d4net 均值 | 净盈利比例 | 可卖窗触价比例 | D1 触价比例 | D2 收盘涨停比例 | 收益 q10 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2021 shape | 245 | -49.88 | -80.63 | -81.46 | 36.33 | 10.61 | 2.04 | 0.82 | -530.37 |
| 2021 peer | 201 | -99.76 | -125.99 | -100.76 | 34.83 | 6.97 | 0.50 | 1.00 | -450.62 |
| 2023 shape | 273 | -37.34 | -67.30 | -28.13 | 39.56 | 6.59 | 1.83 | 0.37 | -425.86 |
| 2023 peer | 264 | 17.29 | -11.42 | 13.70 | 48.48 | 6.44 | 0.38 | 0.00 | -425.20 |
| 2025 shape | 262 | -55.73 | -81.78 | -49.88 | 38.93 | 11.07 | 3.44 | 1.53 | -624.46 |
| 2025 peer | 244 | 26.85 | -5.25 | 75.05 | 44.26 | 11.07 | 2.05 | 1.23 | -426.26 |

所有逐年样本的双触价记录均为 0。2023/2025 peer 基本场景正均值在 25bp 压力下转负，不能挑这两个年份声称稳定盈利。

| 配方 / 排名 | 信号 / 日期 / 已解决 | 10bp 净均值 | 25bp 净均值 | d4net 均值 | 净盈利比例 | 可卖窗触价 | D1 触价 | D2 涨停 | q10 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| shape Top5 | 870 / 174 / 780 | -47.46 | -76.35 | -52.19 | 38.33 | 9.36 | 2.44 | 0.90 | -460.32 |
| shape Top1 | 174 / 174 / 163 | -90.76 | -119.16 | -84.07 | 33.74 | 5.52 | 3.07 | 0.61 | -518.72 |
| peer Top5 | 798 / 166 / 709 | -12.60 | -41.78 | 2.36 | 43.16 | 8.18 | 0.99 | 0.71 | -426.59 |
| peer Top1 | 166 / 166 / 148 | -34.44 | -61.17 | -20.86 | 45.27 | 8.11 | 2.03 | 0.00 | -506.13 |

shape Top1 其余状态为最低股数不足 4、未买入 4、公司行为未知 3；peer Top1 为未买入 8、最低股数不足 7、公司行为未知 3。两个 Top1 均没有比其 Top5 的平均收益更好。不能因为 peer Top5 的 d4net 为 +2.36bp 就事后改用 D4 固定收盘政策；该列既是另一个退出假设，也缺完整可执行性验证。

### 6.4 按交易板块分层

| 配方 / 板块 | 信号 / 日期 / 已解决 | 未买入 / 股数不足 / 公司行为 / 跌停受阻 | 10bp 均值 | 25bp 均值 | d4net | 盈利比例 | 可卖窗触价 | q10 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| shape 主板 | 622 / 173 / 581 | 21 / 7 / 11 / 2 | -31.46 | -60.96 | -27.88 | 38.73 | 9.81 | -425.40 |
| shape 创业板 | 215 / 129 / 187 | 19 / 5 / 4 / 0 | -78.34 | -105.37 | -121.85 | 37.43 | 8.02 | -627.07 |
| shape 科创板 | 33 / 28 / 12 | 4 / 17 / 0 / 0 | -340.64 | -369.57 | -143.17 | 33.33 | 8.33 | -1335.21 |
| peer 主板 | 527 / 159 / 493 | 10 / 17 / 7 / 0 | -17.24 | -45.64 | 8.36 | 41.18 | 9.53 | -425.07 |
| peer 创业板 | 236 / 113 / 206 | 17 / 9 / 4 / 0 | -6.65 | -37.66 | -17.48 | 47.09 | 5.34 | -624.94 |
| peer 科创板 | 35 / 29 / 10 | 2 / 20 / 3 / 0 | 92.97 | 64.13 | 115.28 | 60.00 | 0.00 | -505.00 |

收益单位仍为 bp，比例为 %。peer 科创板只有 10 个已解决事件且没有达到本轮目标的触价，不能据此单独保留科创板版本；其 20 个最低股数不足也显示名义预算与真实可买股票池的差别。未指定的板块比例不能被解释为配额。

## 7. 固定学习实验完整摘要

### 7.1 切分、训练和候选数量

学习实验沿用同一费用、四日窗口和联动图，只将 shape/context 从硬筛选改为特征/解释，并允许 r1 的负值区间。该路线是在固定规则负诊断后明确选择的新受控检验，不能把原规则期间重新描述为未查看数据。

- 训练：2023 年首个市场日开始每 5 日抽一天，日期小于 2023-09-22；36 个日期，67,491 个 resolved_proxy 训练行，按日期等权。
- 校准：2023-10-01 至 2023-12-22，55 个信号日；每天全部合格候选预测后，先固定 Top5，再估计已解决事件的 residual 均值。
- 测试：2024 年一季度至 2024-03-29，58 个信号日。它在本次固定规则小实验中没有被查看，但旧项目研究可能已涉及这些历史日期，因此不是独立前瞻样本。
- 训练目标为 25bp/边成本场景的政策净收益；无分类头，不输出涨停概率。
- 参数：原生 lightgbm.train，120 轮、7 叶、深度 3、学习率 0.03、min_data_in_leaf=200、max_bin=63、lambda_l2=20、seed=20260926、4 线程、deterministic=true、force_col_wise=true。
- 原脚本另在最开始用 100 行合成数据拟合 1 轮确认 native API 可用。这不是第三个经济候选。

| 处理区间 | 原始 joined 行 | 遍历信号日 | 每日资格行合计 | 实际做标签的候选行 |
| --- | ---: | ---: | ---: | ---: |
| 2023：含历史前缀及标签后缀 | 1,955,705 | 242 | 518,699 | 195,846 |
| 2024 Q1：含历史前缀及后缀 | 1,063,131 | 58 | 111,910 | 111,910 |

2023 的 518,699 包含后来未抽样的日期；不能当作拟合行数。原脚本还输出 pattern=54,118、context=28,219；2024 对应 15,930/10,091。这些只是复用计算产生的诊断计数，不是学习候选门控。

| 区间 | 已解决 | 未买入 | 最低股数不足 | 公司行为未知 | 退出跌停受阻 | 入场未知 | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2023 实际做标签部分 | 176,574 | 4,063 | 12,353 | 2,815 | 25 | 16 | 195,846 |
| 2024 Q1 | 103,664 | 3,096 | 5,048 | 57 | 39 | 6 | 111,910 |

未已解决的行不被当作零收益训练；它们仍在预测和排名总体中，因此 TopK 后的可计算数量会减少。由于“是否买入、是否已解决”在未来确定，这个条件目标也有样本选择局限，需要另行报告覆盖率。

学习图补充节点 / 权重中位数如下，2023 一季度与第 6 节一致：

| 月份 | 节点 / 权重中位数 |
| --- | --- |
| 2023-04 / 05 / 06 | 2,749 / 0.4404；2,823 / 0.4490；2,576 / 0.4466 |
| 2023-07 / 08 / 09 | 2,715 / 0.4342；2,640 / 0.4316；2,575 / 0.4493 |
| 2023-10 / 11 / 12 | 2,422 / 0.4501；2,527 / 0.4407；2,833 / 0.4377 |
| 2024-01 / 02 / 03 | 2,680 / 0.4407；2,709 / 0.4350；3,400 / 0.5215 |

### 7.2 校准

| 配方 | 已解决校准 Top5 | 日期 | delta / bp | 校准 Top5 实际 25bp 净均值 / bp |
| --- | ---: | ---: | ---: | ---: |
| own_and_market | 244 | 55 | -143.48 | -65.32 |
| own_market_and_peers | 245 | 55 | -213.46 | -117.73 |

原脚本只输出了四舍五入后的 delta，未保存其完整精度。完整精度必须重跑取得，不得将表中 bp 数字直接写入模型当作精确已保存参数。测试不重新校准，不调筛选线。

### 7.3 测试：所有政策均保留

收益单位为 bp，比例为 %；“正筛选”表示在当天 TopK 中保留校准得分>0 的项，不是根据真实收益选股。

| 输入组 / 排名 / 政策 | 信号 / 日期 / 已解决 | 未买入 / 股数不足 | 10bp 均值 | 25bp 均值 | d4net | 盈利比例 | 可卖窗触价 | D1 触价 | D2 涨停 | 双触价数 | q10 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 17 列 / Top1 / 不筛选 | 58 / 58 / 52 | 3 / 3 | -61.06 | -84.01 | -59.11 | 42.31 | 15.38 | 5.77 | 1.92 | 0 | -624.91 |
| 17 列 / Top1 / 正筛选 | 2 / 2 / 2 | 0 / 0 | 449.70 | 426.45 | -175.68 | 100.00 | 50.00 | 50.00 | 0.00 | 0 | 191.16 |
| 17 列 / Top5 / 不筛选 | 290 / 58 / 259 | 4 / 27 | -56.32 | -85.35 | -73.89 | 41.31 | 16.60 | 3.47 | 1.16 | 1 | -625.29 |
| 17 列 / Top5 / 正筛选 | 2 / 2 / 2 | 0 / 0 | 449.70 | 426.45 | -175.68 | 100.00 | 50.00 | 50.00 | 0.00 | 0 | 191.16 |
| 25 列 / Top1 / 不筛选 | 58 / 58 / 50 | 6 / 2 | -181.61 | -204.24 | -153.06 | 28.00 | 16.00 | 4.00 | 0.00 | 0 | -685.92 |
| 25 列 / Top1 / 正筛选 | 11 / 11 / 8 | 3 / 0 | -682.57 | -703.44 | -537.37 | 0.00 | 0.00 | 0.00 | 0.00 | 0 | -1019.49 |
| 25 列 / Top5 / 不筛选 | 290 / 58 / 250 | 23 / 17 | -73.40 | -100.56 | -100.46 | 40.00 | 14.40 | 3.20 | 0.40 | 0 | -631.89 |
| 25 列 / Top5 / 正筛选 | 41 / 11 / 33 | 7 / 1 | -482.57 | -508.01 | -517.39 | 15.15 | 3.03 | 0.00 | 0.00 | 0 | -1324.56 |

17 列正筛选只有两笔正收益，不能依据它弃用完整配方并宣布赢家。25 列正筛选 Top1 只有八笔且均亏损，不能把这个小样本包装成可靠的全市场效应估计；它与其它负观察一起支持停止扩大本次配方。

### 7.4 模型使用了什么

25 列模型的 split importance：board_r1=225、board_breadth=224、peer_r3=44、peer_acceleration=39、peer_r20=34、peer_amount_ratio=33、board=22、range_ratio=16、peer_dispersion=12、r20=11、distance_high20=10、distance_ma20=9、log_circ_mv=7、close_location=6、amount_ratio=6、volatility20=6、r5=5、intraday_return=5、peer_breadth=4、peer_weight_mean=2；r1、r3、overnight_gap、turnover_rate、peer_minus_self 为 0。

这些是分裂次数，不是收益贡献、方向、因果或重要性置信区间。不得据此在同一测试期删除零次数列、强化市场门控或增加训练年数，再把新成绩称为预先冻结验证。

## 8. 执行、成本与证据风险审计

### 8.1 成交时间和四日退出

- T 日排序不使用 D1 OHLC；D1 开盘仅用于执行检查。历史入场 gap 使用 D1 已知 pre_close，不按 T 的原始收盘无条件替代除权参考价。
- 开盘价代理并不等于人工一定在开盘价买到。涨跌停排队、撤单、部分成交和延时需要真实委托/成交记录。
- D1 上涨到目标却次日回落，不能算可卖大涨成功。
- 同日 high/low 同时越过两条线，日线无法判顺序。“先止损”是预定代理假设，不是实际成交下界。
- D4 只是计划期限；受阻退出应继续占仓。原脚本未模拟后续持仓和现金，因此没有完整账户证据。
- 调整因子只支持经济价格代理，不能恢复真实股数、现金分红、除权委托调整或券商交收。

### 8.2 成本

本次按当前统一费率假设重算所有年份：佣金 0.03%/边、最低 5 元/边，过户费 0.001%/边，卖出印花税 0.05%，冲击为 10bp/边或 25bp/边。佣金假设包含经手/监管类费用，不再叠加；不是对用户券商实际费率的核实。

印花税历史有调整，本次没有按历年费率复算，因此不得把代理成本称为各年真实历史扣费。[税务部门减半征收公告](https://shanxi.chinatax.gov.cn/web/detail/sx-11400-545-1780448)、[券商公开费用说明](https://edu.chinastock.com.cn/yhwz/tzzjy/detail.jsp?id=7848614)仅支持费率背景，用户实际最低佣金和费用包含关系仍需另行核实。

模型目标已经包含 25bp 冲击，不能在预测得分上再次机械减 25bp。真正改变成本场景会改变入场价格、阈值触发和退出路径，不能只从基本场景减一个固定数。

### 8.3 统计与研究选择

这次先规则后学习的顺序属于研究过程；不能把查看过的数据重新命名为锁定测试。2024 Q1 对本次小诊断而言后查看，但项目历史使用污染仍存在。

没有运行区块 bootstrap、置信区间、随机账户、费用归因完整对账或 5 万元真实仓位回放。事件之间共享日期、股票和持有窗口，不能对数百个事件作独立伯努利或独立收益假设后夸大有效样本量。

本轮目标既包括费后价值也包括大涨。可卖窗触价与盈利率可以方向相反；以费用后均值模型替代涨停分类，是一个待检验设计，不证明它最适合用户目标。根据本次结果没有继续证据。

## 9. 当前可做工作与文档验收

本次只新增本文件和开发合同，保存完整脚本和摘要，并检查：

1. 两份 Markdown 为合法 UTF-8，链接、引用路径及字段名称真实存在。
2. 八张 raw 行数合计为 54,962,454；逐年 daily 行数合计为 10,803,716，分别与对应总数一致。
3. 所有事件状态数量与冻结信号数量守恒。
4. 25 个特征顺序、模型参数、日期选择、成本及停止标志与原脚本一致；工程修订明确标注。
5. 两个嵌入脚本可以提取并编译，语义不因换行、Markdown fence 或转义损坏；不执行真实实验。
6. git diff 检查只有这两份文档；不写数据库、模型指针、源码和配置。

这不是功能实现验收。未来正确性修订须使用 fake/合成/临时数据，按开发合同逐卡进行。当前不新增 surge CLI，不建立复杂全历史数据集，也不让 Luna 自动转入账户和日常推荐。

## 10. 外部原始资料与适用边界

这些资料在本次规划中已查阅。接口文档说明字段，不证明本机具备相应数据；论文说明研究动机，不证明本轮有效。

| 资料 | 本次用途 | 边界 |
| --- | --- | --- |
| [Tushare daily](https://tushare.pro/document/2?doc_id=27) | 原始价格、除权参考 pre_close、pct_chg、手/千元单位 | 不提供盘口成交顺序 |
| [Tushare daily_basic](https://tushare.pro/document/2?doc_id=32) | 换手率和市值字段 | 不据此推断资金净流入 |
| [Tushare stock_basic](https://tushare.pro/document/1?doc_id=25) | 行业、市场、上市状态含义 | 当前快照不等于历史成员表 |
| [Tushare adj_factor](https://tushare.pro/document/2?doc_id=28) | 复权因子字段 | 不能恢复券商真实公司行为账 |
| [Tushare index_member_all](https://tushare.pro/document/2?doc_id=335) | 潜在未来行业成分路线含 in_date/out_date | 本轮未采集；有效日期不自动证明历史公告可知时间 |
| [Tushare sw_daily](https://tushare.pro/document/2?doc_id=327) | 潜在未来行业行情 | 本轮没有此表、未验证实际权限或历史覆盖 |
| [上交所 2026 交易规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml) | 主板与科创板股数规则、执行制度 | 不保证任何一笔条件单成交 |
| [深交所 2026 交易规则原文](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf) | 主板/创业板股数、涨跌幅与价格档位 | 历史回放优先用该日 raw 限价 |
| [行业动量原文](https://onlinelibrary.wiley.com/doi/abs/10.1111/0022-1082.00146) | 跨股票信息可能有研究价值 | 不能移植成 A 股四日目标的证据 |
| [Lead-lag networks 原文](https://arxiv.org/abs/2201.08283) | 联动关系的研究动机 | 本轮采用同步相关邻居，并未实现论文的有向领先识别 |

## 11. 一条命令复现两份原脚本

**这是未来明确执行同配方复现时使用的命令；本次文档验收不运行它。** 在仓库根目录的 PowerShell 无配置会话中运行，无需先准备 CSV、模型或外部文件。命令从本文件提取附录 A/B，先作语法检查，再分别通过项目解释器执行；两份脚本均只读活动库、在内存中拟合/汇总、不访问供应商、不发布产物。

```powershell
@'
from pathlib import Path
import hashlib
import re
import subprocess
import sys

document = Path("docs/surge-peer-v1-algorithm-audit.md").read_text(encoding="utf-8")
for name in ("rule-probe", "model-probe"):
    pattern = (
        r"<!-- BEGIN:" + name + r" -->\n"
        r"```python\n(.*?)^```\n"
        r"<!-- END:" + name + r" -->"
    )
    match = re.search(pattern, document, flags=re.MULTILINE | re.DOTALL)
    if match is None:
        raise SystemExit("missing embedded probe: " + name)
    code = match.group(1)
    compile(code, name, "exec")
    print(name, hashlib.sha256(code.encode("utf-8")).hexdigest(), flush=True)
    result = subprocess.run([sys.executable, "-B", "-"], input=code, text=True)
    if result.returncode:
        raise SystemExit(result.returncode)
'@ | uv run --no-sync python -B -
```

运行顺序为 rule-probe 再 model-probe；不会因收益为负中断后者，因为后者是已经明确冻结的第二个诊断，不是自动模型搜索。完成两项即停止，不自动调用新的假设、回测或推荐。输出的 elapsed 随环境变化，不要求与原秒数一致。

首次复现应同时记录解释器版本、依赖版本和输入内容身份；下面源代码身份能够验证保存的算法文本，不能证明当前数据库仍与原读数相同。若数值不同，应先比较输入、依赖、并列顺序及浮点边界，不调参数来追原摘要。

附录是探索脚本原件，不作为生产实现编码样板。它直接连接 DuckDB、用 print 输出、循环遍历事件，并保留已知简化；未来可维护实现仍遵守 data.repository 和分层规则。字面复现与工程修订的结果必须分别保存。

### 11.1 嵌入源代码身份

代码块采用 UTF-8/LF，保留原脚本的起始空行和结尾换行。下面两个 SHA-256 由文档写入后的提取内容计算；它们是当前保存的脚本文本身份，不是原运行时已生成的模型/结果哈希。

| 脚本 | SHA-256 |
| --- | --- |
| rule-probe | `393c3e11ea916f49e18dfc0a406c3f903e85b21ae557abc0b12bb72cc10f6514` |
| model-probe | `287f9c8726b6b0650ec0c3878f90883376ef73ec7f7c3b405ab11839a235d261` |

## 附录 A：实际执行的固定规则原脚本

<!-- BEGIN:rule-probe -->
```python

import gc, json, time, warnings
import duckdb
import numpy as np
import pandas as pd
warnings.filterwarnings('ignore', category=RuntimeWarning)
started=time.monotonic()
con=duckdb.connect('data/market.duckdb',read_only=True,config={'threads':4,'memory_limit':'768MB','max_temp_directory_size':'0B'})
all_results=[]
def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=True,allow_nan=False),flush=True)
def percentile(v,mask):
    return pd.Series(v).where(mask).rank(pct=True).to_numpy()
def describe(rows):
    f=pd.DataFrame(rows)
    if f.empty: return {'signals':0}
    out={'signals':len(f),'signal_dates':int(f['date'].nunique()),'entry_status':f['status'].value_counts().to_dict()}
    ok=f[f['status']=='resolved_proxy']
    if len(ok):
        out.update({'resolved':len(ok),'mean_net_bps':round(float(ok.net.mean()*10000),2),'mean_net_stress25_bps':round(float(ok.net25.mean()*10000),2),'mean_d4_net_bps':round(float(ok.d4net.mean()*10000),2),'positive_fraction':round(float((ok.net>0).mean()),4),'sellable_target_touch':round(float(ok.target_touch.mean()),4),'entry_day_target_touch':round(float(ok.entry_touch.mean()),4),'next_day_close_limit':round(float(ok.next_limit.mean()),4),'double_touch':int(ok.double_touch.sum()),'q10_net_bps':round(float(ok.net.quantile(.1)*10000),2)})
    return out
for year in (2021,2023,2025):
    start=f'{year-1}-06-01'; end=f'{year}-04-12'
    sql="""
    SELECT d.ts_code,d.trade_date,d.open,d.high,d.low,d.close,d.pre_close,d.pct_chg,d.amount,
           a.adj_factor,l.up_limit,l.down_limit,
           b.turnover_rate,b.circ_mv,
           CASE WHEN s.ts_code IS NULL THEN 0 ELSE 1 END AS is_st,
           CASE WHEN u.ts_code IS NULL THEN 0 ELSE 1 END AS has_suspend
    FROM raw.stock_daily d
    LEFT JOIN raw.stock_adj_factor a USING(ts_code,trade_date)
    LEFT JOIN raw.stock_limit l USING(ts_code,trade_date)
    LEFT JOIN raw.stock_daily_basic b USING(ts_code,trade_date)
    LEFT JOIN raw.stock_st s USING(ts_code,trade_date)
    LEFT JOIN (SELECT DISTINCT ts_code,trade_date FROM raw.stock_suspend WHERE trade_date BETWEEN ? AND ?) u USING(ts_code,trade_date)
    WHERE d.trade_date BETWEEN ? AND ? ORDER BY d.trade_date,d.ts_code
    """
    raw=con.execute(sql,[start,end,start,end]).fetchdf()
    emit('loaded',{'year':year,'rows':len(raw),'elapsed':round(time.monotonic()-started,1)})
    dates=pd.DatetimeIndex(sorted(raw.trade_date.unique()))
    codes=sorted(raw.ts_code.unique()); n=len(codes)
    def mat(col):
        return raw.pivot(index='trade_date',columns='ts_code',values=col).reindex(index=dates,columns=codes).to_numpy(dtype='float64')
    data={k:mat(k) for k in ('open','high','low','close','pre_close','pct_chg','amount','adj_factor','up_limit','down_limit','is_st','has_suspend')}
    del raw; gc.collect()
    o,h,l,c,pc,ret,amt,adj,ul,dl,st,susp=(data[k] for k in ('open','high','low','close','pre_close','pct_chg','amount','adj_factor','up_limit','down_limit','is_st','has_suspend'))
    ret=ret/100
    board=np.array([2 if x.startswith('68') else 1 if x.startswith('30') else 0 for x in codes])
    highvol=board!=0
    targets=np.where(highvol,.12,.08); stops=np.where(highvol,.06,.04)
    ac=c*adj; ah=h*adj
    r3=np.full_like(c,np.nan);r5=r3.copy();r20=r3.copy()
    for lag,out in ((3,r3),(5,r5),(20,r20)):
        out[lag:]=ac[lag:]/ac[:-lag]-1
    median20=pd.DataFrame(amt).rolling(20,min_periods=20).median().to_numpy()
    ma20=pd.DataFrame(ac).rolling(20,min_periods=20).mean().to_numpy()
    maxh20=pd.DataFrame(ah).rolling(20,min_periods=20).max().shift(1).to_numpy()
    meanamt5=pd.DataFrame(amt).rolling(5,min_periods=5).mean().to_numpy()
    meanamt20=pd.DataFrame(amt).rolling(20,min_periods=20).mean().to_numpy()
    range1=(h-l)/pc
    rang5=pd.DataFrame(range1).rolling(5,min_periods=5).mean().shift(1).to_numpy()
    rang20=pd.DataFrame(range1).rolling(20,min_periods=20).mean().shift(1).to_numpy()
    clv=(c-l)/np.where(h>l,h-l,np.nan)
    # A graph is fixed for each month using only the preceding 120 market sessions.
    residual=ret.copy()
    for bb in (0,1,2):
        ix=board==bb
        residual[:,ix]-=np.nanmedian(ret[:,ix],axis=1)[:,None]
    monthly={}; all_counts={'eligible':0,'pattern':0,'peer_context':0}
    rows_year=[]
    signal_idxs=np.flatnonzero((dates>=pd.Timestamp(f'{year}-01-01'))&(dates<=pd.Timestamp(f'{year}-03-31')))
    for ti in signal_idxs:
        month=dates[ti].month
        if month not in monthly:
            wi=ti-120
            past=residual[wi:ti]
            active=np.isfinite(past).all(axis=0)&(np.nanstd(past,axis=0)>1e-6)&(median20[ti-1]>=50000)&(c[ti-1]>=3)&(st[ti-1]==0)
            ids=np.flatnonzero(active)
            z=past[:,ids].astype(np.float32)
            z-=z.mean(axis=0); z/=np.sqrt((z*z).sum(axis=0))
            neighbors=np.zeros((n,20),dtype=np.int32); weights=np.zeros((n,20),dtype=np.float32)
            for first in range(0,len(ids),256):
                stop=min(first+256,len(ids)); corr=z[:,first:stop].T@z
                corr[np.arange(stop-first),np.arange(first,stop)]=-1
                take=np.argpartition(-corr,19,axis=1)[:,:20]
                val=np.take_along_axis(corr,take,axis=1)
                order=np.argsort(-val,axis=1,kind='stable')
                take=np.take_along_axis(take,order,axis=1); val=np.take_along_axis(val,order,axis=1)
                neighbors[ids[first:stop]]=ids[take]
                weights[ids[first:stop]]=np.maximum(val,0)
            monthly[month]=(neighbors,weights,active)
            emit('graph',{'year':year,'month':month,'eligible_nodes':len(ids),'median_top20_corr':round(float(np.median(weights[active])),4),'elapsed':round(time.monotonic()-started,1)})
        neighbors,weights,graphactive=monthly[month]
        validpeer=np.isfinite(r3[ti,neighbors])&(st[ti,neighbors]==0)&(susp[ti,neighbors]==0)
        w=weights*validpeer
        denom=w.sum(axis=1); usable=(validpeer&(weights>0)).sum(axis=1)>=10
        def peer_avg(values):
            x=values[neighbors]
            return np.nansum(w*x,axis=1)/np.where(denom>0,denom,np.nan)
        peer3=peer_avg(r3[ti]); peer20=peer_avg(r20[ti])
        breadth=peer_avg((ret[ti]>0).astype(float))
        participation=peer_avg(meanamt5[ti]/meanamt20[ti])
        current_ok=np.isfinite(c[ti])&(c[ti]>=3)&(median20[ti]>=50000)&(amt[ti]>=20000)&(st[ti]==0)&(susp[ti]==0)&np.isfinite(ul[ti])&(c[ti]<ul[ti]-.005)
        nonchase=(ret[ti]>=0)&(ret[ti]<=np.where(highvol,.06,.04))&(r5[ti]<=np.where(highvol,.12,.08))&(ac[ti]/ma20[ti]<=np.where(highvol,1.12,1.08))
        eligible=current_ok&nonchase&graphactive&usable
        box=(ac[ti]/maxh20[ti]>=np.where(highvol,.92,.95))&(ac[ti]/maxh20[ti]<=np.where(highvol,1.03,1.02))&(rang5[ti]<=rang20[ti])&(clv[ti]>=.6)
        repair=(ac[ti]/maxh20[ti]-1<=np.where(highvol,-.12,-.08))&(ac[ti]/maxh20[ti]-1>=np.where(highvol,-.35,-.25))&(r3[ti-1]<0)&(ac[ti]>ah[ti-1])&(clv[ti]>=.6)
        pattern=eligible&(box|repair)
        context=pattern&(peer3>0)&(breadth>=.55)
        all_counts['eligible']+=int(eligible.sum()); all_counts['pattern']+=int(pattern.sum());all_counts['peer_context']+=int(context.sum())
        shape=.5*percentile(clv[ti],pattern)+.5*percentile(-rang5[ti]/rang20[ti],pattern)
        full=(.3*percentile(peer3-peer20*3/20,pattern)+.25*percentile(breadth,pattern)+.15*percentile(participation,pattern)+.15*percentile(peer3-r3[ti],pattern)+.15*shape)
        for recipe,mask,score in (('shape_only',pattern,shape),('peer_diffusion',context,full)):
            picks=np.flatnonzero(mask)
            picks=picks[np.argsort(-score[picks],kind='stable')[:5]]
            for j in picks:
                record={'year':year,'date':str(dates[ti].date()),'recipe':recipe,'rank':int(np.flatnonzero(picks==j)[0]+1),'board':int(board[j]),'status':'resolved_proxy','net':None,'net25':None,'d4net':None,'target_touch':False,'entry_touch':False,'next_limit':False,'double_touch':False}
                entry=ti+1; deadline=ti+4
                if deadline>=len(dates) or not np.isfinite(o[entry,j]):
                    record['status']='entry_unknown'; rows_year.append(record); continue
                if not np.isfinite(pc[entry,j]) or not np.isfinite(ul[entry,j]) or susp[entry,j]!=0 or st[entry,j]!=0:
                    record['status']='entry_unknown';rows_year.append(record);continue
                gap=o[entry,j]/pc[entry,j]-1
                if gap<-.02 or gap>.02 or o[entry,j]>=ul[entry,j]-.005 or o[entry,j]<=dl[entry,j]+.005:
                    record['status']='not_bought';rows_year.append(record);continue
                if not np.isfinite(adj[ti:deadline+1,j]).all() or np.any(adj[ti:deadline+1,j]!=adj[ti,j]):
                    record['status']='corporate_action_unknown';rows_year.append(record);continue
                if not all(np.isfinite(v[entry:deadline+1,j]).all() for v in (o,h,l,c,ul,dl)) or np.any(susp[entry:deadline+1,j]!=0):
                    record['status']='exit_unknown';rows_year.append(record);continue
                quantity=int(10000/o[entry,j]) if board[j]==2 else int(10000/o[entry,j]/100)*100
                if quantity<(200 if board[j]==2 else 100):
                    record['status']='insufficient_lot_budget';rows_year.append(record);continue
                # A conservative OHLC execution proxy, not observed intraday fills.
                def outcome(impact):
                    ep=o[entry,j]*(1+impact); tp=ep*(1+targets[j]); sp=ep*(1-stops[j]); xp=None; both=False
                    for di in range(entry+1,deadline+1):
                        if o[di,j]<=dl[di,j]+.005:
                            return None,False
                        if o[di,j]<=sp: xp=o[di,j]*(1-impact);break
                        if o[di,j]>=tp: xp=o[di,j]*(1-impact);break
                        hitstop=l[di,j]<=sp; hittake=h[di,j]>=tp
                        both=both or (hitstop and hittake)
                        if hitstop: xp=sp*(1-impact);break
                        if hittake: xp=tp*(1-impact);break
                        if di==deadline:
                            if c[di,j]<=dl[di,j]+.005: return None,both
                            xp=c[di,j]*(1-impact)
                    cost=quantity*ep+max(5,quantity*ep*.0003)+quantity*ep*.00001
                    proceeds=quantity*xp-max(5,quantity*xp*.0003)-quantity*xp*.00051
                    return proceeds/cost-1,both
                net,both=outcome(.001); net25,_=outcome(.0025)
                if net is None or net25 is None:
                    record['status']='exit_limit_blocked';rows_year.append(record);continue
                cost=quantity*o[entry,j]*1.001+max(5,quantity*o[entry,j]*1.001*.0003)+quantity*o[entry,j]*1.001*.00001
                dv=quantity*c[deadline,j]*.999
                d4net=(dv-max(5,dv*.0003)-dv*.00051)/cost-1
                record.update({'net':float(net),'net25':float(net25),'d4net':float(d4net),'target_touch':bool(np.max(h[entry+1:deadline+1,j])>=o[entry,j]*1.001*(1+targets[j])),'entry_touch':bool(h[entry,j]>=o[entry,j]*1.001*(1+targets[j])),'next_limit':bool(c[entry+1,j]>=ul[entry+1,j]-.005),'double_touch':bool(both)})
                rows_year.append(record)
    emit('year_funnel',{'year':year,'days':len(signal_idxs),**all_counts})
    for recipe in ('shape_only','peer_diffusion'):
        emit('year_summary',{'year':year,'recipe':recipe,**describe([x for x in rows_year if x['recipe']==recipe])})
    all_results.extend(rows_year)
    del data,o,h,l,c,pc,ret,amt,adj,ul,dl,st,susp,ac,ah,ma20,maxh20,median20,r3,r5,r20,meanamt5,meanamt20,range1,rang5,rang20,clv,residual,monthly
    gc.collect()
    if time.monotonic()-started>300:
        emit('resource_stop',{'elapsed':round(time.monotonic()-started,1)});break
for recipe in ('shape_only','peer_diffusion'):
    for rank in ('all','top1'):
        subset=[r for r in all_results if r['recipe']==recipe and (rank=='all' or r['rank']==1)]
        emit('total_summary',{'recipe':recipe,'rank':rank,**describe(subset)})
    for board_id in (0,1,2):
        emit('board_summary',{'recipe':recipe,'board':board_id,**describe([r for r in all_results if r['recipe']==recipe and r['board']==board_id])})
con.close()
emit('completed',{'elapsed':round(time.monotonic()-started,1),'interpretation':'exploratory_OHLC_event_proxy_not_account_or_independent_validation','files_written':False})
```
<!-- END:rule-probe -->

## 附录 B：实际执行的原生 LightGBM 消融脚本

<!-- BEGIN:model-probe -->
```python

import gc, json, time, warnings
import duckdb
import numpy as np
import pandas as pd
import lightgbm as lgb
from collections import Counter
warnings.filterwarnings('ignore', category=RuntimeWarning)
_smoke=lgb.train({'objective':'regression','num_threads':2,'verbosity':-1},lgb.Dataset(np.arange(100,dtype=float).reshape(-1,1),label=np.arange(100,dtype=float)),num_boost_round=1)
started=time.monotonic()
con=duckdb.connect('data/market.duckdb',read_only=True,config={'threads':4,'memory_limit':'768MB','max_temp_directory_size':'0B'})
all_results=[]
model_rows=[]
feature_names=['r1','r3','r5','r20','overnight_gap','intraday_return','close_location','distance_high20','distance_ma20','range_ratio','amount_ratio','turnover_rate','log_circ_mv','volatility20','board','board_r1','board_breadth','peer_r3','peer_r20','peer_acceleration','peer_breadth','peer_amount_ratio','peer_minus_self','peer_dispersion','peer_weight_mean']
def emit(label,value):
    print(label,json.dumps(value,ensure_ascii=True,allow_nan=False),flush=True)
def percentile(v,mask):
    return pd.Series(v).where(mask).rank(pct=True).to_numpy()
def describe(rows):
    f=pd.DataFrame(rows)
    if f.empty: return {'signals':0}
    out={'signals':len(f),'signal_dates':int(f['date'].nunique()),'entry_status':f['status'].value_counts().to_dict()}
    ok=f[f['status']=='resolved_proxy']
    if len(ok):
        out.update({'resolved':len(ok),'mean_net_bps':round(float(ok.net.mean()*10000),2),'mean_net_stress25_bps':round(float(ok.net25.mean()*10000),2),'mean_d4_net_bps':round(float(ok.d4net.mean()*10000),2),'positive_fraction':round(float((ok.net>0).mean()),4),'sellable_target_touch':round(float(ok.target_touch.mean()),4),'entry_day_target_touch':round(float(ok.entry_touch.mean()),4),'next_day_close_limit':round(float(ok.next_limit.mean()),4),'double_touch':int(ok.double_touch.sum()),'q10_net_bps':round(float(ok.net.quantile(.1)*10000),2)})
    return out
for year in (2023,2024):
    start=f'{year-1}-06-01'; end=f'{year+1}-01-12' if year==2023 else f'{year}-04-12'
    sql="""
    SELECT d.ts_code,d.trade_date,d.open,d.high,d.low,d.close,d.pre_close,d.pct_chg,d.amount,
           a.adj_factor,l.up_limit,l.down_limit,
           b.turnover_rate,b.circ_mv,
           CASE WHEN s.ts_code IS NULL THEN 0 ELSE 1 END AS is_st,
           CASE WHEN u.ts_code IS NULL THEN 0 ELSE 1 END AS has_suspend
    FROM raw.stock_daily d
    LEFT JOIN raw.stock_adj_factor a USING(ts_code,trade_date)
    LEFT JOIN raw.stock_limit l USING(ts_code,trade_date)
    LEFT JOIN raw.stock_daily_basic b USING(ts_code,trade_date)
    LEFT JOIN raw.stock_st s USING(ts_code,trade_date)
    LEFT JOIN (SELECT DISTINCT ts_code,trade_date FROM raw.stock_suspend WHERE trade_date BETWEEN ? AND ?) u USING(ts_code,trade_date)
    WHERE d.trade_date BETWEEN ? AND ? ORDER BY d.trade_date,d.ts_code
    """
    raw=con.execute(sql,[start,end,start,end]).fetchdf()
    emit('loaded',{'year':year,'rows':len(raw),'elapsed':round(time.monotonic()-started,1)})
    dates=pd.DatetimeIndex(sorted(raw.trade_date.unique()))
    codes=sorted(raw.ts_code.unique()); n=len(codes)
    def mat(col):
        return raw.pivot(index='trade_date',columns='ts_code',values=col).reindex(index=dates,columns=codes).to_numpy(dtype='float64')
    data={k:mat(k) for k in ('open','high','low','close','pre_close','pct_chg','amount','adj_factor','up_limit','down_limit','is_st','has_suspend','turnover_rate','circ_mv')}
    del raw; gc.collect()
    o,h,l,c,pc,ret,amt,adj,ul,dl,st,susp=(data[k] for k in ('open','high','low','close','pre_close','pct_chg','amount','adj_factor','up_limit','down_limit','is_st','has_suspend'))
    ret=ret/100
    board=np.array([2 if x.startswith('68') else 1 if x.startswith('30') else 0 for x in codes])
    highvol=board!=0
    targets=np.where(highvol,.12,.08); stops=np.where(highvol,.06,.04)
    ac=c*adj; ah=h*adj
    r3=np.full_like(c,np.nan);r5=r3.copy();r20=r3.copy()
    for lag,out in ((3,r3),(5,r5),(20,r20)):
        out[lag:]=ac[lag:]/ac[:-lag]-1
    median20=pd.DataFrame(amt).rolling(20,min_periods=20).median().to_numpy()
    ma20=pd.DataFrame(ac).rolling(20,min_periods=20).mean().to_numpy()
    maxh20=pd.DataFrame(ah).rolling(20,min_periods=20).max().shift(1).to_numpy()
    meanamt5=pd.DataFrame(amt).rolling(5,min_periods=5).mean().to_numpy()
    meanamt20=pd.DataFrame(amt).rolling(20,min_periods=20).mean().to_numpy()
    range1=(h-l)/pc
    rang5=pd.DataFrame(range1).rolling(5,min_periods=5).mean().shift(1).to_numpy()
    rang20=pd.DataFrame(range1).rolling(20,min_periods=20).mean().shift(1).to_numpy()
    clv=(c-l)/np.where(h>l,h-l,np.nan)
    # A graph is fixed for each month using only the preceding 120 market sessions.
    residual=ret.copy()
    for bb in (0,1,2):
        ix=board==bb
        residual[:,ix]-=np.nanmedian(ret[:,ix],axis=1)[:,None]
    monthly={}; all_counts={'eligible':0,'pattern':0,'peer_context':0}
    rows_year=[]
    signal_idxs=np.flatnonzero((dates>=pd.Timestamp(f'{year}-01-01'))&(dates<=pd.Timestamp(f'{year}-12-29' if year==2023 else f'{year}-03-29')))
    volatility20=pd.DataFrame(ret).rolling(20,min_periods=20).std().to_numpy()
    board_mean=np.full_like(c,np.nan);board_breadth=np.full_like(c,np.nan)
    for bb in (0,1,2):
        bm=board==bb
        board_mean[:,bm]=np.nanmean(ret[:,bm],axis=1)[:,None]
        board_breadth[:,bm]=np.nanmean(np.where(np.isfinite(ret[:,bm]),ret[:,bm]>0,np.nan),axis=1)[:,None]
    for ti in signal_idxs:
        month=dates[ti].month
        if month not in monthly:
            wi=ti-120
            past=residual[wi:ti]
            active=np.isfinite(past).all(axis=0)&(np.nanstd(past,axis=0)>1e-6)&(median20[ti-1]>=50000)&(c[ti-1]>=3)&(st[ti-1]==0)
            ids=np.flatnonzero(active)
            z=past[:,ids].astype(np.float32)
            z-=z.mean(axis=0); z/=np.sqrt((z*z).sum(axis=0))
            neighbors=np.zeros((n,20),dtype=np.int32); weights=np.zeros((n,20),dtype=np.float32)
            for first in range(0,len(ids),256):
                stop=min(first+256,len(ids)); corr=z[:,first:stop].T@z
                corr[np.arange(stop-first),np.arange(first,stop)]=-1
                take=np.argpartition(-corr,19,axis=1)[:,:20]
                val=np.take_along_axis(corr,take,axis=1)
                order=np.argsort(-val,axis=1,kind='stable')
                take=np.take_along_axis(take,order,axis=1); val=np.take_along_axis(val,order,axis=1)
                neighbors[ids[first:stop]]=ids[take]
                weights[ids[first:stop]]=np.maximum(val,0)
            monthly[month]=(neighbors,weights,active)
            emit('graph',{'year':year,'month':month,'eligible_nodes':len(ids),'median_top20_corr':round(float(np.median(weights[active])),4),'elapsed':round(time.monotonic()-started,1)})
        neighbors,weights,graphactive=monthly[month]
        validpeer=np.isfinite(r3[ti,neighbors])&(st[ti,neighbors]==0)&(susp[ti,neighbors]==0)
        w=weights*validpeer
        denom=w.sum(axis=1); usable=(validpeer&(weights>0)).sum(axis=1)>=10
        def peer_avg(values):
            x=values[neighbors]
            return np.nansum(w*x,axis=1)/np.where(denom>0,denom,np.nan)
        peer3=peer_avg(r3[ti]); peer20=peer_avg(r20[ti])
        breadth=peer_avg((ret[ti]>0).astype(float))
        participation=peer_avg(meanamt5[ti]/meanamt20[ti])
        current_ok=np.isfinite(c[ti])&(c[ti]>=3)&(median20[ti]>=50000)&(amt[ti]>=20000)&(st[ti]==0)&(susp[ti]==0)&np.isfinite(ul[ti])&(c[ti]<ul[ti]-.005)
        nonchase=(ret[ti]>=np.where(highvol,-.06,-.04))&(ret[ti]<=np.where(highvol,.06,.04))&(r5[ti]<=np.where(highvol,.12,.08))&(ac[ti]/ma20[ti]<=np.where(highvol,1.12,1.08))
        eligible=current_ok&nonchase&graphactive&usable
        box=(ac[ti]/maxh20[ti]>=np.where(highvol,.92,.95))&(ac[ti]/maxh20[ti]<=np.where(highvol,1.03,1.02))&(rang5[ti]<=rang20[ti])&(clv[ti]>=.6)
        repair=(ac[ti]/maxh20[ti]-1<=np.where(highvol,-.12,-.08))&(ac[ti]/maxh20[ti]-1>=np.where(highvol,-.35,-.25))&(r3[ti-1]<0)&(ac[ti]>ah[ti-1])&(clv[ti]>=.6)
        pattern=eligible&(box|repair)
        context=pattern&(peer3>0)&(breadth>=.55)
        all_counts['eligible']+=int(eligible.sum()); all_counts['pattern']+=int(pattern.sum());all_counts['peer_context']+=int(context.sum())
        shape=.5*percentile(clv[ti],pattern)+.5*percentile(-rang5[ti]/rang20[ti],pattern)
        full=(.3*percentile(peer3-peer20*3/20,pattern)+.25*percentile(breadth,pattern)+.15*percentile(participation,pattern)+.15*percentile(peer3-r3[ti],pattern)+.15*shape)
        # The training split samples every fifth market date; validation uses every date.
        if year==2023 and dates[ti] < pd.Timestamp('2023-10-01') and int(np.searchsorted(signal_idxs,ti))%5!=0:
            continue
        if year==2023 and pd.Timestamp('2023-09-22')<=dates[ti]<pd.Timestamp('2023-10-01'):
            continue
        if year==2023 and dates[ti]>pd.Timestamp('2023-12-22'):
            continue
        peer_disp=peer_avg((ret[ti]-np.nanmedian(ret[ti]))**2)**.5
        fmatrix=np.column_stack([ret[ti],r3[ti],r5[ti],r20[ti],o[ti]/pc[ti]-1,c[ti]/o[ti]-1,clv[ti],ac[ti]/maxh20[ti]-1,ac[ti]/ma20[ti]-1,rang5[ti]/rang20[ti],meanamt5[ti]/meanamt20[ti],data['turnover_rate'][ti],np.log(data['circ_mv'][ti]),volatility20[ti],board,board_mean[ti],board_breadth[ti],peer3,peer20,peer3-peer20*3/20,breadth,participation,peer3-r3[ti],peer_disp,np.mean(weights,axis=1)])
        for recipe,mask,score in (('model_probe',eligible,full),):
            picks=np.flatnonzero(mask)
            for j in picks:
                record={'year':year,'date':str(dates[ti].date()),'recipe':recipe,'rank':1,'board':int(board[j]),'code':codes[j],'status':'resolved_proxy','net':None,'net25':None,'d4net':None,'target_touch':False,'entry_touch':False,'next_limit':False,'double_touch':False,'features':fmatrix[j].astype(np.float32).tolist()}
                entry=ti+1; deadline=ti+4
                if deadline>=len(dates) or not np.isfinite(o[entry,j]):
                    record['status']='entry_unknown'; rows_year.append(record); continue
                if not np.isfinite(pc[entry,j]) or not np.isfinite(ul[entry,j]) or susp[entry,j]!=0 or st[entry,j]!=0:
                    record['status']='entry_unknown';rows_year.append(record);continue
                gap=o[entry,j]/pc[entry,j]-1
                if gap<-.02 or gap>.02 or o[entry,j]>=ul[entry,j]-.005 or o[entry,j]<=dl[entry,j]+.005:
                    record['status']='not_bought';rows_year.append(record);continue
                if not np.isfinite(adj[ti:deadline+1,j]).all() or np.any(adj[ti:deadline+1,j]!=adj[ti,j]):
                    record['status']='corporate_action_unknown';rows_year.append(record);continue
                if not all(np.isfinite(v[entry:deadline+1,j]).all() for v in (o,h,l,c,ul,dl)) or np.any(susp[entry:deadline+1,j]!=0):
                    record['status']='exit_unknown';rows_year.append(record);continue
                quantity=int(10000/o[entry,j]) if board[j]==2 else int(10000/o[entry,j]/100)*100
                if quantity<(200 if board[j]==2 else 100):
                    record['status']='insufficient_lot_budget';rows_year.append(record);continue
                # A conservative OHLC execution proxy, not observed intraday fills.
                def outcome(impact):
                    ep=o[entry,j]*(1+impact); tp=ep*(1+targets[j]); sp=ep*(1-stops[j]); xp=None; both=False
                    for di in range(entry+1,deadline+1):
                        if o[di,j]<=dl[di,j]+.005:
                            return None,False
                        if o[di,j]<=sp: xp=o[di,j]*(1-impact);break
                        if o[di,j]>=tp: xp=o[di,j]*(1-impact);break
                        hitstop=l[di,j]<=sp; hittake=h[di,j]>=tp
                        both=both or (hitstop and hittake)
                        if hitstop: xp=sp*(1-impact);break
                        if hittake: xp=tp*(1-impact);break
                        if di==deadline:
                            if c[di,j]<=dl[di,j]+.005: return None,both
                            xp=c[di,j]*(1-impact)
                    cost=quantity*ep+max(5,quantity*ep*.0003)+quantity*ep*.00001
                    proceeds=quantity*xp-max(5,quantity*xp*.0003)-quantity*xp*.00051
                    return proceeds/cost-1,both
                net,both=outcome(.001); net25,_=outcome(.0025)
                if net is None or net25 is None:
                    record['status']='exit_limit_blocked';rows_year.append(record);continue
                cost=quantity*o[entry,j]*1.001+max(5,quantity*o[entry,j]*1.001*.0003)+quantity*o[entry,j]*1.001*.00001
                dv=quantity*c[deadline,j]*.999
                d4net=(dv-max(5,dv*.0003)-dv*.00051)/cost-1
                record.update({'net':float(net),'net25':float(net25),'d4net':float(d4net),'target_touch':bool(np.max(h[entry+1:deadline+1,j])>=o[entry,j]*1.001*(1+targets[j])),'entry_touch':bool(h[entry,j]>=o[entry,j]*1.001*(1+targets[j])),'next_limit':bool(c[entry+1,j]>=ul[entry+1,j]-.005),'double_touch':bool(both)})
                rows_year.append(record)
    emit('year_funnel',{'year':year,'days':len(signal_idxs),**all_counts})

    model_rows.extend(rows_year)
    emit('learning_rows',{'year':year,'rows':len(rows_year),'status':dict(Counter(r['status'] for r in rows_year)),'elapsed':round(time.monotonic()-started,1)})
    del data,o,h,l,c,pc,ret,amt,adj,ul,dl,st,susp,ac,ah,ma20,maxh20,median20,r3,r5,r20,meanamt5,meanamt20,range1,rang5,rang20,clv,residual,monthly,volatility20,board_mean,board_breadth
    gc.collect()
con.close()
df=pd.DataFrame(model_rows)
xx=np.array(df.features.tolist(),dtype=np.float32)
train=(df.date<'2023-10-01')&(df.status=='resolved_proxy')
cal=(df.date>='2023-10-01')&(df.date<'2024-01-01')
test=df.year==2024
counts=df.loc[train,'date'].value_counts()
weights_train=df.loc[train,'date'].map(lambda d:1/counts[d]).to_numpy()
weights_train=weights_train/weights_train.mean()
emit('model_contract',{'features':feature_names,'train_rows':int(train.sum()),'train_days':int(df[train].date.nunique()),'calibration_days':int(df[cal].date.nunique()),'test_days':int(df[test].date.nunique()),'n_estimators':120,'num_leaves':7,'max_depth':3,'min_child_samples':200,'learning_rate':.03,'reg_lambda':20,'max_bin':63,'target':'25bp_OHLC_policy_net_return','calibration':'single additive residual on ungated top5','entry_budget_yuan':10000})
def top_rows(frame,k):
    return frame.sort_values(['date','prediction','code'],ascending=[True,False,True]).groupby('date',sort=False).head(k)
for recipe,cols in (('own_and_market',17),('own_market_and_peers',25)):
    ds=lgb.Dataset(xx[train,:cols],label=df.loc[train,'net25'].astype(float).to_numpy(),weight=weights_train,feature_name=feature_names[:cols])
    model=lgb.train({'objective':'regression','learning_rate':.03,'num_leaves':7,'max_depth':3,'min_data_in_leaf':200,'max_bin':63,'lambda_l2':20,'seed':20260926,'num_threads':4,'verbosity':-1,'deterministic':True,'force_col_wise':True},ds,num_boost_round=120)
    pred=model.predict(xx[:,:cols])
    work=df.drop(columns=['features']).copy();work['prediction']=pred
    ctop=top_rows(work[cal],5); cres=ctop[ctop.status=='resolved_proxy']
    delta=float((cres.net25-cres.prediction).mean())
    work.prediction+=delta
    emit('calibration',{'recipe':recipe,'resolved_top5':len(cres),'dates':int(cres.date.nunique()),'delta_bps':round(delta*10000,2),'raw_top5_mean_net25_bps':round(float(cres.net25.mean()*10000),2)})
    for k in (1,5):
        chosen=top_rows(work[test],k)
        rows=chosen.to_dict('records')
        emit('learning_test',{'recipe':recipe,'top':k,'policy':'ungated_ranking',**describe(rows)})
        gated=chosen[chosen.prediction>0]
        emit('learning_test',{'recipe':recipe,'top':k,'policy':'calibrated_positive',**describe(gated.to_dict('records'))})
    if recipe=='own_market_and_peers':
        emit('importance',dict(sorted(zip(feature_names,[int(v) for v in model.feature_importance()]),key=lambda q:-q[1])))
emit('completed',{'elapsed':round(time.monotonic()-started,1),'files_written':False,'interpretation':'two_fixed_ablation_fits_small_retrospective_probe_no_search_no_account'})
```
<!-- END:model-probe -->
