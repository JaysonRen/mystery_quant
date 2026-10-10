# 平台数据集与模型开发合同

> **开发前置要求：** 开发者或编程代理修改前必须完整读取最新的 `AGENTS.md`、`docs/coding-standard.md` 和 `docs/architecture.md`，检查工作树与相关实现并保留既有改动。本文是第二阶段唯一开发合同，描述已实现能力及后续修改必须保持的边界；运行快照和验收状态见 [模型验收记录](model-correctness-observation-acceptance.md)。

## 1. 目标、范围与交付顺序

第二阶段实现单一的 CSV 数据集和单一的 LightGBM LambdaRank 模型链路。数据集用信号日 `t` 收盘前已知信息预测 `t+1` 的涨停接近程度，模型输出收盘候选 Top50；未来开盘门控最多保留 Top10。

本阶段不实现交易策略、回测、实时行情、开盘命令、成交、仓位、费用、连板退出和收益目标，也不恢复任何 `limit_up_v1` / `limit_up_v2` 兼容入口。开发顺序固定为：数据合同与 repository 查询 -> 特征与标签 -> CSV 全量/增量工作流 -> 模型训练/预测与产物 -> 独立 CLI -> 离线验收 -> 根级 `run` 接入。

第二阶段独立 `dataset` / `model` 能力和根级 `mystery-quant run` 串联均已完成；平台复用相同公共工作流，不维护第二套实现。

## 2. 模块和依赖边界

- 新业务只通过 `data.repository` 的公共只读接口取得 raw 数据。DuckDB SQL 留在数据层；数据集、模型和 CLI 不直接导入 DuckDB，也不调用 Tushare。
- 数据集模块负责股票池、特征、标签、合同和 CSV 生命周期；模型模块只消费合同一致的 CSV，不复制特征或标签计算。
- CLI 只做参数、配置、工作流装配和展示。公共路径来自 `config/settings.yaml` 与 `config.py`。
- 派生数据只写 `outputs/`，不回写数据库。测试只用 fake repository、合成 DataFrame、临时 CSV 和临时 DuckDB。
- 不新增依赖。直接使用仓库保留的 LightGBM、pandas、numpy 和现有原子文件工具；大表计算优先 SQL 过滤、分块读取和向量化。

现有实现的职责对应如下，不另建 v1/v2 版本树：

| 责任 | 源码边界 |
| --- | --- |
| 股票池、标签、列与价格合同 | `selection.universe`、`selection.labels`、`selection.dataset_contract` |
| 技术特征和截面环境 | `factors.platform_features` |
| 数据集批次和文件生命周期 | `dataset.batch`、`dataset.workflow`、`dataset.artifacts` |
| 配方、缓存、训练 | `model.contract`、`model.data`、`model.backend` |
| 评估、优化、模型和预测产物 | `model.evaluation`、`model.optimization`、`model.workflow`、`model.artifacts` |
| 代码身份和冻结观察 | `model.evidence`、`model.observation` |
| 公共命令、平台编排 | `cli` 各注册模块、`platform_workflow.DailyPlatformWorkflow` |

## 3. 数据集合同

### 3.1 日期边界

所有自动 raw 拉取统一使用北京时间数据可用边界：当前自然日是 SSE 交易日且当前时间严格晚于 `20:00:00` 时，目标为当天；交易日当天未过该时刻时，目标为上一交易日；周末或节假日目标为最近交易日。恰好 `20:00:00` 仍视为未过截止时间。显式 `--end-date` 或 `final_backfill_date` 优先，不应用自动时间判断。归档文档中的固定日期只作为旧产物证据，不参与运行边界；`uv.lock` 中第三方包发布时间也不属于业务边界。

根级 `mystery-quant run`、`sync-daily-all`、默认 `rebuild-raw`、日期型 raw 分区和 `stock_basic` 快照必须复用同一个目标日，20 点前不得请求或记录当天空分区。数据集不访问供应商，直接使用 raw 中最新已获得交易日作为最新信号日，不再次退日；标签可用性由 revision 4 的逐行过滤和逐日统计决定。

### 3.2 行、主键和股票池

一行代表一个 `(signal_date, ts_code)`。`signal_date=t`，特征截止到 `t` 日收盘；标签来自下一 SSE 交易日 `t+1`。

合格股票池必须同时满足：

1. `t` 日存在可识别代码和日期的日线行，证券代码符合仓库沪深 A 股规则，只包括沪深主板、创业板和科创板。股票池入口不额外以日线所有非键字段完整作为入池条件；非法特征输入保留未知。
2. `t` 日代码不出现在同日 `raw.stock_st` 中；实现不读取最新名称判断历史 ST。同时以 `raw.stock_limit` 的实际涨停幅度复核，接近 5% 的记录排除，不能只按代码前缀猜测。`stock_limit.pre_close` 缺失时，可使用同日 `raw.stock_daily.pre_close` 作为该重复字段的回退；两者都缺失才视为价格未知。
3. `t` 日有正常涨跌停制度。上市初期无普通涨跌停限制的日期排除；上市日期和板块规则仅用于识别制度是否适用，实际涨停价仍以 `raw.stock_limit` 为准。
4. 不因后续停牌或缺少 `t+1` 标签而从当日预测池删除。标签未知行可进入 `daily.csv`，但不得进入历史训练集。

股票池和截面统计只能使用同一 `signal_date` 的合格股票。任何 `_rank` 特征都在该截面内按有效值计算百分位，缺失值保持缺失，不参与排序。

### 3.3 时间隔离

- 特征只可读取日期不晚于 `t` 的记录。任何 `shift(-1)` 或 `t+1` join 只能存在于标签构建路径。
- 滚动特征必须先按 `ts_code, trade_date` 排序，以当前日为窗口末端；不得居中，不得反向填充。
- 市场/板块环境只聚合同一个 `t` 日的合格股票，不使用 `t+1` 成分或结果。
- 历史表只保存标签必需字段完整的行。`daily.csv` 只保存最新可预测信号日的股票池，不是所有历史未知标签行的汇总；历史上标签未知的行不因排除训练而被回填到今日 daily。

### 3.4 价格和标签

所有价格边界比较先把供应商价格按人民币分转换为整数，再比较。转换使用十进制定点的四舍五入；不得直接用二进制浮点判断 3% 或涨停价相等。

定义：

```text
normalized_close_gain =
    (close_t1 / pre_close_t1 - 1)
    / (up_limit_t1 / pre_close_t1 - 1)
```

分母不为正、价格非正、字段缺失或非有限数时，该连续标签和相关等级为未知。

`open_eligible` 同时要求：

- `t+1` 未停牌；日线成交量大于 0，且开、高、低、收均为有效正价格；
- `open_t1` 开盘涨幅不高于 3%，含 3% 边界，即以分为单位满足 `open_cents * 100 <= pre_close_cents * 103`。

`close_sealed` 要求 `t+1` 收盘价与供应商 `raw.stock_limit` 的涨停价转换为分后完全相等。触及涨停后回落不是封板。

LambdaRank 四级效用固定为：

| 等级 | 条件 | gain |
| ---: | --- | ---: |
| 3 | `open_eligible` 且 `close_sealed` | 15 |
| 2 | `open_eligible` 且 `normalized_close_gain >= 0.8` | 3 |
| 1 | `open_eligible` 且 `normalized_close_gain >= 0.5` | 1 |
| 0 | 其余标签完整样本 | 0 |

判断按表格从上到下执行，开盘不合格但收盘封板必须为 0；`label_gain=[0,1,3,15]`。数据集同时保存：

- 连续标签 `target_normalized_close_gain`；
- 诊断标签 `target_open_eligible`；
- 诊断标签 `target_close_sealed`；
- 诊断标签 `target_effective_limit_up`，等于前两者同时为真；
- 诊断标签 `target_one_price_limit_up`，表示 T+1 的开、高、低、收均等于涨停价；
- 排序等级 `target_relevance`。

这些列不是特征。缺少 `t+1` 日线、`pre_close`、开收盘、成交/停牌判定或实际涨停价时，相关标签保持未知，整行不进入 `history.csv`，不得强制写 0。

### 3.5 固定 64 个特征

revision 4 特征顺序是合同的一部分，严格固定为以下 64 列。除合同修订外不得增删、自动发现或按 gain 筛列。

**板块 3 个**

1. `is_main_board`
2. `is_chinext`
3. `is_star_market`

**当日形态 10 个**

4. `return_1d`
5. `open_gap_1d`
6. `intraday_return_1d`
7. `amplitude_1d`
8. `close_location_1d`
9. `candle_body_ratio_1d`
10. `upper_shadow_ratio_1d`
11. `lower_shadow_ratio_1d`
12. `distance_to_up_limit_1d`
13. `distance_to_down_limit_1d`

**流动性与规模 7 个**

14. `turnover_rate`
15. `turnover_rate_free`
16. `volume_ratio`
17. `log_amount`
18. `log_total_mv`
19. `log_circ_mv`
20. `turnover_rate_rank`

**滚动动量与波动 14 个**

21. `return_5d`
22. `return_10d`
23. `return_20d`
24. `return_60d`
25. `volatility_5d`
26. `volatility_10d`
27. `volatility_20d`
28. `volatility_60d`
29. `amplitude_mean_5d`
30. `amplitude_mean_20d`
31. `max_return_10d`
32. `min_return_10d`
33. `drawdown_20d`
34. `up_day_ratio_10d`

**涨停生态 8 个**

35. `is_close_sealed_1d`
36. `is_touched_up_limit_1d`
37. `is_one_price_limit_up_1d`
38. `limit_up_count_5d`
39. `limit_up_count_10d`
40. `limit_up_count_20d`
41. `limit_up_count_60d`
42. `days_since_limit_up`

**标准化技术指标 8 个**

43. `rsi_6`
44. `rsi_12`
45. `bias_5`
46. `bias_10`
47. `bias_20`
48. `macd_dif_ratio`
49. `macd_dea_ratio`
50. `macd_hist_ratio`

**市场与板块环境 12 个**

51. `market_return_1d`
52. `market_return_5d`
53. `market_return_20d`
54. `market_up_ratio`
55. `market_limit_up_ratio`
56. `market_median_turnover`
57. `board_return_1d`
58. `board_return_5d`
59. `board_return_20d`
60. `board_up_ratio`
61. `board_limit_up_ratio`
62. `board_median_turnover`

**源可用性 2 个**

63. `has_factor_snapshot`
64. `has_limit_price`

`is_one_price_limit_up_1d` 只在信号日未复权开、高、低、收和涨停价都为合法正数，且转换为人民币分后完全相等时为 1；信息不完整时保持缺失。不得用涨跌幅为 0 近似一字板。

窗口只允许 5、10、20、60 个交易日，技术指标的 6/12 参数仅属于指标定义，不扩展通用滚动窗口。收益用复权因子一致的可比价格；当日价格形态和涨停边界用未复权交易价格。具体公式在数据集合同代码和测试中一次定义，不得在训练代码重算。

比值分母为零、负数、缺失或非有限数时写空值；对数只接受正值。不得隐式填充、裁剪成任意常数或产生正负无穷。首版不保留 PE、PB 或其他曾产生历史爆炸值且未证明有增量的估值列。LightGBM 原生处理缺失值。

### 3.6 CSV 和状态文件

固定产物：

```text
outputs/datasets/limit_up/history.csv
outputs/datasets/limit_up/daily.csv
outputs/datasets/limit_up/state.json
```

`history.csv` 按 `signal_date, ts_code` 唯一且升序，包含键、64 个特征和标签列；标签未知的行不写入，但同日其余标签完整行继续保留，全日没有完整标签时不造数据。`daily.csv` 是最新可预测信号日，只包含键、64 特征和必要展示字段，不包含伪标签。`state.json` 使用 revision 4，除列顺序、完成日期、最新历史/daily 日期、行数、数据库数据上界、schema 指纹和文件大小外，还记录逐日 `eligible_rows`、`complete_label_rows`、`history_rows`、`usable_label_dates`、逐日内容指纹和 raw 源分区集合指纹。模型只使用 `usable_label_dates`，不增加覆盖率熔断。

没有三个相互兼容的产物时，从最早可计算日期分块流式全量构建。不得把全市场十年数据一次性装入内存。完整结果先写同目录临时文件，校验键、顺序、列合同、有限值和状态后原子替换。

正常增量只处理新获得 `t+1` 标签的信号日：启动时只校验状态、表头、文件大小、尾部日期和新增块，使用逐日摘要及相邻有序键判断，不扫描全量主键或重复计算整个历史文件 SHA。校验后追加 `history.csv`；异常时按追加前原始字节长度截断并恢复旧 `state.json`。无论历史是否增加，都原子重写最新 `daily.csv`。检测到已处理范围内任一 raw 源分区集合变化、内部日期缺口、重复键、状态不匹配或合同变化时，不原地补洞，改走同目录临时文件的完整原子归并；失败保留旧正式文件。逐日内容指纹组成稳定数据集指纹，使全量和增量结果一致。

## 4. 模型合同

### 4.1 基线与默认训练配方

普通训练默认使用 `target_aligned_label_only`。它保留已晋级 `recent_weighted` 的树参数与 252 个可用标签日半衰期，只替换为 revision 4 四级效用；新增的一字板特征通过按 64 列顺序记录的 `feature_contri` 暂时设为 0，因此第一轮只检验标签目标对齐：

```yaml
objective: lambdarank
metric: ndcg
label_gain: [0, 1, 3, 15]
num_leaves: 40
max_depth: 7
min_data_in_leaf: 500
learning_rate: 0.035
lambda_l1: 0.2
lambda_l2: 5.0
feature_fraction: 0.8
eval_at: [50, 10]
lambdarank_truncation_level: 53
num_boost_round: 1500
early_stopping_rounds: 100
date_weight_half_life: 252
```

训练和验证均按 `signal_date` 分组且允许每日组大小不同，组内按 `ts_code` 稳定排序。最新 60 个可用标签交易日固定为外层研究验证集，更早所有可用日期用于最终训练。不设测试集、不随机拆分，也不允许用外层结果返回挑选参数。少于 61 个可用标签日期时明确失败。

模型元数据必须记录数据指纹、64 列特征合同指纹、标签合同、完整配方及参数指纹、训练/验证日期、各组大小、best iteration、LightGBM 版本和生成时间。缺少配方元数据或合同 revision 不一致的旧权重不得加载。

### 4.2 受控时间序列优化

`model train --optimize` 固定顺序比较 12 个配方，不引入自动搜索依赖。外层 60 日不参与候选选择；此前日期的最后 180 日组成三个连续的 60 日验证折，训练窗口逐折扩展且严格早于本折验证。第一阶段只比较 `target_aligned_label_only` 与启用 `is_one_price_limit_up_1d` 的 `one_price_feature`。再以第一阶段优胜者展开 10 个有限候选：24 leaves 的 500/1000 最小叶样本、正则化 32 leaves 的 500/1000、64 leaves 的 500/1000、126/504 日半衰期、按 query bagging 和慢学习率。

所有配方固定 `eval_at=[50,10]`、`lambdarank_truncation_level=53`，仅以 NDCG@50 早停。LightGBM 会重排 `eval_at`，因此 callback 边界必须显式让 @50 控制早停。全部随机种子固定，使用确定性列式直方图。每折仅用训练期数据独立构造分箱，验证引用该训练分箱；禁止从包含内层验证日期的全量分箱 Dataset 切出本折训练数据。两个阶段复用本折二进制缓存，每个 trial 重新加载原生 Dataset，构造后设置或清空权重。试验顺序执行，同时只保留一个折，外层原生 Dataset 延迟到内层选出候选后加载。

正式外层缓存继续使用 v2。严格内层缓存位于相同数据指纹目录下的 `strict_folds_v1/<fold_id>/<identity>/`，包含 `train.bin`、`validation.bin`、`validation_rows.csv`、`strict_metadata.json`。identity 包含输入指纹、日期/分组、特征、LightGBM 版本、分箱参数和训练语义版本。缺失或内容指纹不匹配时在临时目录重新构建，成功后原子安装，不覆盖旧优化报告。构建按折分块扫描历史 CSV，转换后清理本次临时训练文本。

内层以开盘门控 P@10 为主指标，收盘 P@10、Top50 Recall、NDCG@50 依次打破并列。候选必须至少 2/3 折优于标签对齐基线，合并逐日差值的配对 bootstrap 单侧 90% 下界大于 0，T+1 开盘不合格封板 Top10 占比不得上升，且创业板/科创板有效 Top50 召回不得下降。内层只选出一个候选，再在外层 60 日比较一次。自动晋级还要求外层开盘门控 P@10 下界大于 0，收盘 P@10、Top50 Recall、NDCG@50 的绝对退化分别不超过 0.5、0.5、1.0 个百分点，并满足相同的结构约束。内层全部拒绝时仅保存优化报告，不训练外层候选；进入外层后未达标则保留候选运行与报告。两种拒绝均不更新 `current.json`。

外层窗口已经参与现有模型观察，因此优化结果只能称为研究验证；真正样本外确认依赖优化完成后新增的可用标签日期。

### 4.3 验证报告

按验证日先按 score 降序、再按 `ts_code` 升序打破并列，报告：

- `target_effective_limit_up` 的 P@1、P@3、P@10；
- Top50 Recall；
- 使用固定业务 gain 的全列表 NDCG 和 NDCG@1/@3/@10/@50；
- Top10 至少命中一个有效封板的交易日比例；
- 信号日封板及一字板在 Top10/Top50 的数量与占比；
- T+1 开盘不合格封板及一字板在 Top10 的数量与占比；
- 主板和创业板/科创板分别在 Top50 的候选数、有效命中数、有效正样本数和召回率；
- 在每个日期股票池内等量随机抽样、使用固定种子的随机基线及精确随机期望；
- 历史开盘门控后的封板 P@10：仅在原 Top50 内按真实 `t+1` 开盘条件过滤，保持原分数顺序取最多 10 个；逐日以实际入选数为分母，零入选日记 0，同时报告零入选日比例。

报告同时保存逐日指标、按交易日重采样的 95% bootstrap 区间、整体和 Top10 标签分布，以及按 gain 和 split 排序的特征重要性。`model.top50_recall` 是 Top50 总命中数/全部有效正样本数，日均召回是逐日召回率的算术平均，两者不可混称；现有置信区间按逐日指标均值抽样，不是总体召回比值的区间。原始 P@k 汇总按总命中/实际候选数，门控 P@10 汇总按逐日精度平均。所有汇总记录有效交易日数、候选数和命中数。分数只表示当日截面相对排序，不校准也不称为概率。本阶段没有收益指标；模型晋级只使用 4.2 的排序指标。

### 4.4 模型产物

每次成功训练写入不可变运行目录，例如：

```text
outputs/models/limit_up/runs/<run_id>/model.txt
outputs/models/limit_up/runs/<run_id>/metadata.json
outputs/models/limit_up/runs/<run_id>/validation.json
outputs/models/limit_up/runs/<run_id>/training_history.json
outputs/models/limit_up/optimizations/<optimization_id>/report.json
outputs/models/limit_up/current.json
```

先在新运行目录完成模型加载、特征顺序、指纹和最小预测验证，再用同目录临时文件原子更新 `current.json`。训练或验证失败时不更新指针，旧权重继续有效。拒绝晋级的候选运行和优化报告仍保留。禁止覆盖不可变运行目录；合同不兼容的旧运行只保留为历史证据，不得加载预测。

预测端只接受元数据中完整记录且参数指纹一致的 revision 2 注册配方。数据集指纹完全相同时直接接受；仅新增模型验证截止日之后的历史日期时，按逐日内容指纹验证原历史前缀后接受；旧日期被修改、删除或回退时拒绝。当全部训练指纹及 `training_semantics_revision` 一致时，普通训练成功跳过并返回 `model_mode=skipped_unchanged`，同时打印已有验证指标。旧语义权重仍可用于兼容预测；语义版本变化本身不触发训练或更新指针。新的训练和优化报告追加有效参数、原生权重摘要、特征 gain/split、分箱身份、源码指纹及分步骤耗时。

代码级默认配方为 `target_aligned_label_only`。正式产物以当前状态和模型元数据为准。旧 `recent_weighted` 运行及其指标仅作为历史证据；训练正确性与观察功能已实现，相关测试已入库；正式产物及可核对证据见 [验收与运行记录](model-correctness-observation-acceptance.md)。不把代码变化表述为模型效果改善。

### 4.5 冻结前瞻观察（独立研究入口）

独立 `model observe freeze` 复制当前兼容模型及元数据，冻结文件指纹、时间、64 特征、规则和统计参数。`capture --observation-id <ID>` 只捕获冻结日之后的当日北京时间 15:00 至自然日结束前排名；保存全股票池、分数、三种方法排名及指标需要的 T 日字段。两条规则固定为距最近涨停天数升序、自由流通换手率降序，缺失值最后、股票代码升序打破并列。不提供历史回填或覆盖参数，重复捕获不替换原记录。

`evaluate --observation-id <ID>` 只匹配后续 history 标签，窗口为冻结日后首 60 个可用标签信号日。缺失捕获单独记录，不为凑满配对日期延长窗口。任何方法原 Top50 必需标签未知，该日期不进入三方门控配对统计；不补负类、不替补排名。Top50 之外未知标签从已知标签分母排除，并注明召回和 NDCG 的覆盖范围。每次评估写独立不可变报告，记录逐日指标、板块结构、覆盖率、配对差值及汇总。

保留按日配对 bootstrap，并增加五日非循环移动块敏感性分析：10,000 次，种子 20260905，单侧 90% 下界，按配对观测序列抽样；不足五日无块区间。完整 60 日配对且模型对两条规则均值差及两种下界均为正，才支持保留模型复杂度；反向比较两条规则都稳定胜过模型则停止当前复杂路线新增投入，其余证据不足。该结论不等于盈利或自动晋级，不改 4.2 门槛。

默认产物为 `outputs/research/model_observations/<ID>/`，通过 `research_output_dir` 配置；包括冻结 manifest/模型、`days/<date>/` 捕获、events 记录和 evaluations 报告。模型指针变化不改变冻结对照。观察不接入根级 `run`，不训练、不实现策略或成交模拟。验收和手动长任务命令见 `model-correctness-observation-acceptance.md`。

## 5. 每日运行合同

### 5.1 平台目标日等于运行日时预测

根级 `DailyPlatformWorkflow` 先解析数据可用目标日，目标日等于北京时间运行日时只加载 `current.json` 指向的兼容权重，对 `daily.csv` 预测；缺少指针、权重、元数据或指纹不兼容时明确失败，禁止临时训练或退回旧合同。

按 score 降序、`ts_code` 升序稳定取 Top50，原子写入：

```text
outputs/predictions/limit_up/YYYYMMDD_watchlist.csv
```

文件至少包含信号日、代码、rank、score 和解释所需的少量原始展示字段。它是收盘候选名单，不是买入清单。

### 5.2 平台目标日不等于运行日时训练

目标日不等于运行日时，基于当前兼容 `history.csv` 普通训练或按相同训练身份跳过，不输出伪造的当日预测。此情况包括非交易日、交易日 20 点及之前，以及显式配置历史结束日；不能简写为仅周末训练。独立 `model train` 按显式请求执行，独立 `model predict` 使用最新 daily。失败保留旧权重和指针，并使模型阶段明确失败。

### 5.3 未来开盘门控

本阶段只定义接口合同，不实现命令或实时采集：未来取得真实 `t+1` 开盘数据后，从前一日 Top50 内过滤开盘涨幅高于 3%、停牌或不可成交的股票，保持原模型排序，最多保留 Top10。门控不得回到全股票池重新排序，也不得把事后开盘字段写回训练特征。

当前数据库只有收盘后日线，无法在开盘时提供该门控。因此 Top10 只用于历史离线指标和未来接口约束，不得在现阶段产出虚构的实时 Top10。

### 5.4 平台接入

根级 `mystery-quant run` 已按以下顺序接入：

```text
数据库成功 -> 数据集 -> 目标日等于运行日：预测；否则：普通训练或跳过
```

结果包含 `dataset_mode`、`model_mode`、模型运行 ID、候选数量和失败阶段。任一阶段失败立即停止后续阶段，已经验证的旧 CSV、权重和预测不得受损。目标数据日等于运行日时预测，否则训练或按相同指纹跳过；平台永不自动运行 `--optimize`。

## 6. CLI 与可观测性

| 独立命令 | 参数和行为 |
| --- | --- |
| `dataset build` | `--fresh`、`--progress/--no-progress`；按合同全量/增量写 CSV |
| `model prepare-cache` | `--include-folds`、`--progress/--no-progress`；默认仅外层，带开关额外准备严格折，不训练 |
| `model train` | `--optimize`、`--progress/--no-progress`；普通训练与受控优化分别执行 |
| `model predict` | 无业务选项，读取最新 daily 并输出 Top50 |
| `model observe freeze` | 无业务选项，冻结当前兼容模型及两条规则 |
| `model observe capture/evaluate` | 必填 `--observation-id`；不提供回填日期或覆盖选项 |

默认路径经 `config.py` 解析：数据集 `outputs/datasets`，模型 `outputs/models`，预测 `outputs/predictions`，观察 `outputs/research`。命令操作说明见 [README](../../README.md)，长任务由用户手动运行。

独立、明确的数据集/模型命令继续用于操作和验收。模型优化入口为 `model train --optimize --progress/--no-progress`，平台入口不调用该模式。训练默认打印数据指纹、配方、fold、训练/验证范围和行数；LightGBM 每 25 轮打印真实 NDCG@50/NDCG@10，早停打印 best iteration；每折打印四项排序指标、两个结构指标和耗时；结束打印当前/候选指标、差值、bootstrap 下界、晋级结论和原因。

长时间数据集工作使用 `tqdm`；模型训练使用 LightGBM 回调和结构化阶段日志，测试默认关闭进度。空数据或缺失非关键源记录提示并前进；会破坏标签、键、合同或现有正式产物的错误必须失败。不得打印绝对秘密路径、供应商 token 或完整数据库连接信息。

## 7. 实现批次与验收

### 批次一：数据合同和纯计算

实现并测试 repository 查询边界、股票池、价格转分、标签等级、64 列注册表及向量化特征。覆盖：

- 主板、创业板、科创板非 ST 纳入；
- ST、实际涨停幅度接近 5% 和无普通涨跌停制度的新股日期排除；
- 开盘涨幅 3% 精确包含边界；
- 实际供应商涨停价、封板和炸板等级；
- 信号日一字板只按开、高、低、收与涨停价的分价完全相等定义；
- 开盘不合格但收盘封板的样本等级为 0；
- 未知标签不变成负类；
- `t+1` 数据不进入任一特征；
- 64 列数量、名称和顺序完全一致；
- 非法分母产生空值，输出无无穷值；
- 截面排名仅使用同日合格池。

### 批次二：CSV 生命周期

使用 fake repository、合成 DataFrame 和临时目录测试首次流式构建、正常追加、最新 daily 原子重写、追加失败按字节恢复、状态失败恢复、内部缺口归并、合同变化重建和原子替换失败保留旧文件。测试不得读取活动历史 CSV。

### 批次三：模型与产物

使用小型临时 CSV 测试严格最新 60 日外层验证、三个无泄漏时间折、两阶段 12 配方展开、确定性选择、配对 bootstrap、结构分层门槛、日志周期、旧合同拒绝、Top50 稳定排序、随机基线、离线开盘门控指标、不可变运行目录、拒绝时保留指针、达标时原子晋级及失败保留旧权重。

### 批次四：日历工作流

用 fake 数据工作流测试根平台目标日等于运行日只预测、目标日不同训练、20 点边界、显式历史结束日、缺权重失败、相同训练身份跳过及失败保留旧指针。`model.workflow.DailyModelWorkflow` 的独立日历辅助逻辑另按其交易日回调测试，不能用该辅助类测试代替根级平台分支测试。不得访问供应商、活动 DuckDB 或真实权重。

### 批次五：平台接入（已完成）

根级入口复用已验收工作流并完成顺序接入。离线测试验证数据库失败阻止数据集、数据集失败阻止模型、目标日等于运行日预测、否则训练或跳过，以及 `dataset_mode` / `model_mode` 和脱敏失败阶段输出。

每个交付批次只保留一组权威最终结果，并依次运行：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

revision 4 迁移和新语义训练已有正式产物，不再安排从 revision 3 迁移。日常新增数据使用普通 `dataset build`；仅当用户明确要求从头重建时使用 `--fresh`。正式同步、缓存构建和训练等长任务由用户手动运行；现有授权涵盖的操作不重复索取确认。完整优化不是默认后续步骤，commit 和 push 仍需明确请求。

## 8. 完成定义

第二阶段代码完成需要同时满足：数据和模型合同均有离线测试；64 特征和标签无未来数据；全量/增量 CSV 失败不破坏旧文件；训练严格使用 60 日验证；平台预测分支绝不临时训练；权重和指针可恢复；Top50 明确是相对排序候选；实时开盘 Top10 尚未实现，历史门控评估已实现；四项质量命令全部通过。收益、交易策略和回测继续留在后续阶段。
