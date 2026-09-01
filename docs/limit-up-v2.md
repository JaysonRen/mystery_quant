# `limit_up_v2` 次日有效涨停 Top10

`limit_up_v2` 是与 `limit_up_v1` 完全隔离的选股契约。模型只回答：在信号日 `t`
收盘后已知信息下，哪些股票最可能在 `t+1` 同时满足开盘涨幅不超过 3% 且收盘涨停。
收益、交易成本、仓位、持有期和卖出规则不进入标签、特征或模型选择，统一留给后续策略回测。

## 实现边界

v2 将标签和字段合同、固定 Top10 排名、原子 artifact 文件操作与 store/runtime/training/
workflow 编排分开。`limit_up_v2_artifacts.py` 只负责 JSON、CSV、复制和 shadow 分区替换，
`limit_up_v2_ranking.py` 只负责纯排名帧；它们不读取 DuckDB，也不引入收益或交易策略依赖。
这些模块化调整不改变 v2 的列、版本、memmap、内外层年份、随机基线或显式晋级门槛。

## 数据契约

- 行键为 `signal_date, ts_code`，股票池是信号日有日线的沪深主板、创业板、科创板非 ST 股票。
- 唯一标签为 `target_t1_effective_close_limit_up`。
- `t+1` 的 `open`、`pre_close`、`close`、`up_limit` 都必须为有限正数。
- 价格先按分取整；`open_fen * 100 <= pre_close_fen * 103` 且
  `close_fen == up_limit_fen` 时标签为 1，否则为 0。
- 缺下一交易日、日线价格、涨停价，或价格非有限/非正时标签未知；未知行不进入训练。
- 涨停价以 raw `stock_limit.up_limit` 为准，不硬编码 10% 或 20%。IPO 等没有涨跌停价的日期保持未知。
- 最新交易日仅写 `daily.csv`，标签为空。最后一个可观测历史信号日是倒数第二个交易日。

v2 不复制 v1 的约 20GB 历史 CSV。它只读复用
`outputs/models/limit_up_v1/cache/` 中按 `signal_date, ts_code` 排序的 202 列基础特征，
并在 `outputs/datasets/limit_up_v2/` 独立保存：

- `dataset.manifest.json`、`history_dataset.state.json`
- `labels.npy`、`label_status.npy`
- `extra_features.npy`
- `tail_signal_dates.npy`、`tail_ts_codes.npy`、`tail_base_features.npy`
- `daily.csv`
- 数据质量、特征角色、静态分析和相关簇报告

共享缓存最后日期之后的历史行放入小型 tail block。共享缓存、tail 和 daily 在逻辑上连续，
扩展特征按完整日期组流式计算。共享 schema、行前缀、键顺序或特征契约不匹配时 v2 失效，
但不会修改或清理 v1 缓存。

## 特征与降噪

基础 202 列沿用 point-in-time v1 特征，另加 30 列：

- 当日涨停阶段、一字板、距上次涨停、10 日衰减涨停/炸板计数。
- 自由流通换手率相对 5/20 日均值及 20 日 z-score。
- 全市场和板块触板率、炸板率、封板成功率、一字板率，以及封板率变化和 z-score。
- 换手率、10 日最大收益、自由流通股本、连板阶段、近期涨停次数的市场和板块百分位。

不做均值填充、缺失率阈值删除或统一 winsorize。LightGBM 原生处理缺失；重尾截面关系用
百分位补充。`model analyze-v2` 流式扫描 memmap，静态删除常量和全量相等复核后的严格重复列，
并报告绝对 Spearman 相关系数至少 0.995 的簇。相关簇不会静态删列。

训练在 2019-2022 四个内层窗口做特征组和相关冗余消融。只有至少三个窗口不降低 P@10，
且逐日差异的 5 日移动块 bootstrap 5% 下界不小于零，才接受删除；多个删除还需通过联合复核。
2019-2022 之外的数据不能影响特征或参数选择。

## 训练与验证

主候选比较 `lambdarank` 和 `rank_xendcg`。排名标签增益为 `[0, 1]`，早停监控
`NDCG@10`；排名模型不使用正类权重。公共设置包括 `learning_rate=0.03`、最多 1500 轮、
早停 100 轮、`max_bin=255`、`histogram_pool_size=256`、确定性 CPU 和列式直方图。
LambdaRank 的截断层级为 13。

内层固定比较 8 个有界配方，不进行无界网格搜索。胜出的两个配方再比较全历史等权、
4 年半衰期日权重和最近 5 年窗口。快速筛选的训练日保留全部正类及最多
`min(20 * positive_count, 1000)` 个固定随机负类；早停、内层年度、外层年度始终使用
全市场可观测样本。

每个年度用此前数据训练，最后 126 个允许训练日仅用于早停。训练与早停之间、早停与年度
评估之间各剔除一个信号日，避免 t+1 标签跨边界。外层 2023、2024、2025、2026 在内层
锁定后才运行，不能反向改变特征、配方或时间权重。

外层和最终模型固定使用种子 42、2026、3407。三个模型的原始分数先在同一天各自转为
百分位，再取均值并稳定排序，输出恰好 Top10。分数是排名分数，不做概率校准、阈值、仓位
或金额建议。

候选必须同时满足：

- 合并外层 P@10 相对强基线的 20 日移动块 bootstrap 5% 下界大于零。
- 四个外层窗口至少三个增益为正，且窗口中位增益为正。
- 相对同日解析随机 P@10 的 bootstrap 5% 下界大于零。

强基线由 v2 重训的 binary 配方和旧 balanced 排序配方在内层选择。随机 Top10 只作为最低
检查。历史门槛失败时只保存实验报告，不安装 candidate。每个完整试验保存独立模型、逐日
指标和分数；同一数据指纹下可续跑。达到时间预算时仅在当前完整试验后停止，下一次命令复用
已完成试验。

## 预测与晋级

候选预测同时保存候选 Top10 和强基线 Top10，并追加影子观察记录。锁模日之后只有全日标签
完整的交易日计入前瞻审计。累计至少 40 日后，候选前瞻 P@10 必须不低于基线，且特征契约
和共享 schema 未漂移。满足条件仍不会自动晋级，必须显式执行 `promote-v2`。

```text
uv run --no-sync mystery-quant dataset build-v2
uv run --no-sync mystery-quant model analyze-v2
uv run --no-sync mystery-quant model train-v2 --full --max-hours 24
uv run --no-sync mystery-quant model audit-v2 --candidate --random-samples 200
uv run --no-sync mystery-quant model predict-v2 --candidate
uv run --no-sync mystery-quant model audit-forward-v2 --candidate --min-days 40
uv run --no-sync mystery-quant model promote-v2
```

不引入分钟行情、集合竞价、盘口、新闻、行业/概念、指数或新供应商接口。若固定实验在外层
不能稳健超过强基线，应保留失败结论，不继续用外层数据反复调参。
